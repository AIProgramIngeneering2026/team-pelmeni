import time
import pytest
from unittest.mock import patch
import httpx

from adapters.sms import HttpSmsNotifier
from pelmeni.dispatcher import ToolError


class FakeNotification:
    id = "00000000-0000-0000-0000-000000000001"
    booking_id = "00000000-0000-0000-0000-000000000002"


def test_timeout_returns_notification_timeout():
    """
    Пункт 6.4: Проверка срабатывания таймаута при зависшем ответе.
    """
    notifier = HttpSmsNotifier("http://fake-provider", timeout=0.1)

    # подменяем метод post, чтобы он выбросил ошибку таймаута
    def timeout_side_effect(*args, **kwargs):
        raise httpx.TimeoutException("Request timed out")

    with patch("httpx.Client.post", side_effect=timeout_side_effect):
        start = time.monotonic()

        with pytest.raises(ToolError) as exc_info:
            notifier.send(FakeNotification())

        duration = time.monotonic() - start

        # проверяем код ошибки и то, что операция не зависла
        assert exc_info.value.code == "NOTIFICATION_TIMEOUT"
        assert duration < 1.0