"""Одна HTTP-попытка отправки сохранённого уведомления."""
from dataclasses import dataclass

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
    def __init__(self, base_url: str, *, timeout: float = 5.0):
        self.url = base_url.rstrip("/") + "/sms/send"
        self.timeout = timeout

    def send(self, notification: Notification) -> SmsAttempt:
        payload = {"notification_id": str(notification.id),
                   "booking_id": str(notification.booking_id)}
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False,
                              follow_redirects=False) as client:
                response = client.post(
                    self.url, json=payload,
                    headers={"Idempotency-Key": str(notification.id)},
                )
        except httpx.TimeoutException:
            code = "NOTIFICATION_TIMEOUT"
            message = "Истекло время ожидания SMS-провайдера."
            raise ToolError(code, message, [ErrorDetail(None, code, message)]) from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise provider_error() from None
        check_response(response)
        return parse_receipt(response)
