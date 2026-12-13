"""Отправка SMS с ограниченными повторами для идемпотентного провайдера."""
from dataclasses import dataclass
import math
import time

import httpx

from pelmeni.dispatcher import ErrorDetail, ToolError
from pelmeni.tools import Notification


@dataclass(frozen=True)
class SmsAttempt:
    status: str
    error: str | None = None


def provider_error() -> ToolError:
    code = "NOTIFICATION_PROVIDER_ERROR"
    message = "SMS-провайдер не подтвердил отправку."
    return ToolError(code, message, [ErrorDetail(None, code, message)])


def check_response(response: httpx.Response) -> None:
    # Дубли Content-Type неоднозначны, даже если первый заголовок корректен.
    values = response.headers.get_list("content-type")
    if response.status_code != 200 or len(values) != 1 or "," in values[0]:
        raise provider_error()
    if values[0].partition(";")[0].strip().lower() != "application/json":
        raise provider_error()


def parse_receipt(response: httpx.Response) -> SmsAttempt:
    try:
        data = response.json()
    except (ValueError, RecursionError):
        raise provider_error() from None
    if not isinstance(data, dict) or data.get("success") is not True:
        raise provider_error()
    message_id = data.get("message_id")
    if not isinstance(message_id, str) or not message_id.strip():
        raise provider_error()
    return SmsAttempt("SENT")


class HttpSmsNotifier:
    def __init__(self, base_url: str, *, timeout: float = 5.0,
                 total_timeout: float = 5.0, max_attempts: int = 3,
                 retry_delay: float = 0.1, provider_deduplicates: bool = False,
                 clock=time.monotonic, sleep=time.sleep):
        for name, value in (("timeout", timeout), ("total_timeout", total_timeout),
                            ("retry_delay", retry_delay)):
            if not math.isfinite(value) or value < 0 or (name != "retry_delay" and value == 0):
                raise ValueError(f"{name} must be finite and positive (delay may be zero)")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if not isinstance(provider_deduplicates, bool):
            raise ValueError("provider_deduplicates must be boolean")
        self.url = base_url.rstrip("/") + "/sms/send"
        self.timeout, self.total_timeout = timeout, total_timeout
        self.max_attempts, self.retry_delay = max_attempts, retry_delay
        self.provider_deduplicates = provider_deduplicates
        self.clock, self.sleep = clock, sleep

    @staticmethod
    def _timeout_error():
        code = "NOTIFICATION_TIMEOUT"
        message = "Истекло время ожидания SMS-провайдера."
        return ToolError(code, message, [ErrorDetail(None, code, message)])

    def send(self, notification: Notification) -> SmsAttempt:
        payload = {"notification_id": str(notification.id),
                   "booking_id": str(notification.booking_id)}
        headers = {"Idempotency-Key": str(notification.id)}
        deadline = self.clock() + self.total_timeout
        limit = self.max_attempts if self.provider_deduplicates else 1
        # HTTPX transport retries остаются выключенными: единственный цикл здесь.
        with httpx.Client(timeout=self.timeout, trust_env=False,
                          follow_redirects=False) as client:
            for attempt in range(limit):
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise self._timeout_error()
                try:
                    response = client.post(self.url, json=payload, headers=headers,
                                           timeout=min(self.timeout, remaining))
                except httpx.TimeoutException:
                    failure = self._timeout_error()
                except (httpx.NetworkError, httpx.RemoteProtocolError):
                    failure = provider_error()
                except (httpx.HTTPError, httpx.InvalidURL):
                    raise provider_error() from None
                else:
                    if self.clock() >= deadline:
                        raise self._timeout_error()
                    if response.status_code not in (502, 503, 504):
                        check_response(response)
                        return parse_receipt(response)
                    failure = provider_error()
                # Повтор после возможной отправки разрешён только при внешней
                # дедупликации. Тот же ключ и тело сохраняются во всех попытках.
                if attempt + 1 == limit:
                    raise failure from None
                if deadline - self.clock() <= self.retry_delay:
                    raise self._timeout_error() from None
                self.sleep(self.retry_delay)
        raise AssertionError("unreachable")
