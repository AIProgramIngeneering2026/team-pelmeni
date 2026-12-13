"""6.5: политика повторов, внешний эффект и результат в SQLite."""
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from adapters.sms import HttpSmsNotifier
from pelmeni.dispatcher import ToolError
from tests.test_sms_adapter import delivery, provider  # существующий loopback fake и БД


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


NOTIFICATION = SimpleNamespace(id="notification-1", booking_id="booking-1")


def receipt(status=200, **body):
    return httpx.Response(status, json=body or {"success": True, "message_id": "sms-1"})


def enable_retries(monkeypatch):
    # Это доверенная настройка интеграции, а не поле запроса пользователя.
    def factory(url, **kwargs):
        kwargs["provider_deduplicates"] = True
        return HttpSmsNotifier(url, **kwargs)
    monkeypatch.setattr("adapters.retry_notification.HttpSmsNotifier", factory)


def test_temporary_failure_after_effect_then_success_is_deduplicated(delivery, provider, monkeypatch):
    enable_retries(monkeypatch)
    receipts = {}
    effects = []

    def deduplicating_service():
        _, key, _, payload = provider.calls[-1]
        if key in receipts:
            assert receipts[key] == payload
            provider.status = 200
        else:
            receipts[key] = payload
            effects.append(payload)
            # SMS принято, но вместо подтверждения клиент увидел временный сбой.
            provider.status = 503

    provider.during_send = deduplicating_service
    result = delivery.run()
    assert result.data == {"notification_id": delivery.id, "status": "SENT"}
    assert delivery.read() == ("SENT", 2, None)
    assert len(provider.calls) == 2
    assert provider.calls[0] == provider.calls[1]
    assert len(effects) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422, 429, 500])
def test_permanent_rejection_is_not_retried(delivery, provider, monkeypatch, status):
    enable_retries(monkeypatch)
    provider.status = status
    with pytest.raises(ToolError) as error:
        delivery.run()
    assert error.value.code == "NOTIFICATION_PROVIDER_ERROR"
    assert delivery.read() == ("FAILED", 2, error.value.code)
    assert len(provider.calls) == 1


def test_without_provider_guarantee_ambiguous_failure_is_not_retried(delivery, provider):
    provider.status = 503
    with pytest.raises(ToolError):
        delivery.run()
    assert len(provider.calls) == 1
    assert delivery.read() == ("FAILED", 2, "NOTIFICATION_PROVIDER_ERROR")


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("lost"), httpx.ConnectError("offline"),
                                     httpx.RemoteProtocolError("closed"), receipt(502), receipt(503), receipt(504)])
def test_transient_failure_retries_with_same_key_and_body(failure):
    clock = Clock()
    notifier = HttpSmsNotifier("http://fake", provider_deduplicates=True, clock=clock, sleep=clock.sleep)
    with patch("httpx.Client.post", side_effect=[failure, receipt()]) as post:
        assert notifier.send(NOTIFICATION).status == "SENT"
    assert post.call_count == 2
    first, second = post.call_args_list
    assert first.args == second.args
    assert first.kwargs["json"] == second.kwargs["json"]
    assert first.kwargs["headers"] == second.kwargs["headers"]
    assert clock.waits == [0.1]


def test_attempt_limit_includes_first_attempt():
    clock = Clock()
    notifier = HttpSmsNotifier("http://fake", provider_deduplicates=True, clock=clock, sleep=clock.sleep)
    with patch("httpx.Client.post", side_effect=httpx.ReadTimeout("slow")) as post:
        with pytest.raises(ToolError) as error:
            notifier.send(NOTIFICATION)
    assert error.value.code == "NOTIFICATION_TIMEOUT"
    assert post.call_count == 3
    assert clock.waits == [0.1, 0.1]


def test_time_budget_prevents_retry_and_wait():
    clock = Clock()
    notifier = HttpSmsNotifier("http://fake", total_timeout=1, retry_delay=0.1,
                              provider_deduplicates=True, clock=clock, sleep=clock.sleep)

    def fail(*args, **kwargs):
        clock.now += 0.95
        raise httpx.ReadTimeout("slow")

    with patch("httpx.Client.post", side_effect=fail) as post:
        with pytest.raises(ToolError) as error:
            notifier.send(NOTIFICATION)
    assert error.value.code == "NOTIFICATION_TIMEOUT"
    assert post.call_count == 1
    assert not clock.waits


def test_next_attempt_timeout_uses_remaining_budget():
    clock = Clock()
    notifier = HttpSmsNotifier("http://fake", total_timeout=1, provider_deduplicates=True,
                              clock=clock, sleep=clock.sleep)
    observed = []

    def respond(*args, **kwargs):
        observed.append(kwargs["timeout"])
        if len(observed) == 1:
            clock.now += 0.6
            raise httpx.ReadTimeout("slow")
        return receipt()

    with patch("httpx.Client.post", side_effect=respond):
        assert notifier.send(NOTIFICATION).status == "SENT"
    assert observed == pytest.approx([1.0, 0.3])


@pytest.mark.parametrize("response", [receipt(200, success=False), httpx.Response(200, text="broken"),
                                     httpx.Response(200, json={"success": True, "message_id": ""})])
def test_broken_contract_is_never_retried(response):
    notifier = HttpSmsNotifier("http://fake", provider_deduplicates=True)
    with patch("httpx.Client.post", return_value=response) as post:
        with pytest.raises(ToolError) as error:
            notifier.send(NOTIFICATION)
    assert error.value.code == "NOTIFICATION_PROVIDER_ERROR"
    assert post.call_count == 1


@pytest.mark.parametrize("kwargs", [{"max_attempts": 0}, {"max_attempts": True}, {"timeout": 0},
                                    {"total_timeout": float("inf")}, {"retry_delay": -1},
                                    {"provider_deduplicates": "yes"}])
def test_invalid_policy_rejected(kwargs):
    with pytest.raises(ValueError):
        HttpSmsNotifier("http://fake", **kwargs)
