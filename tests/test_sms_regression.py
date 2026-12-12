import pytest
from unittest.mock import patch, MagicMock
import httpx

from adapters.sms import HttpSmsNotifier
from pelmeni.dispatcher import ToolError


class FakeNotification:
    id = "00000000-0000-0000-0000-000000000001"
    booking_id = "00000000-0000-0000-0000-000000000002"


def test_200_ok_with_invalid_content_returns_provider_error():
    """
    Регрессия (Пункт 6.3): 200 OK с валидным JSON, но ошибочным содержимым.
    Без проверки content-полей адаптер вернул бы SENT.
    """
    notifier = HttpSmsNotifier("http://fake-provider")

    # cоздаем фейковый ответ, который имитирует 200 OK с ошибкой в теле
    fake_response = MagicMock(spec=httpx.Response)
    fake_response.status_code = 200
    fake_response.headers = httpx.Headers({"Content-Type": "application/json"})
    fake_response.json.return_value = {"success": False, "message_id": ""}

    with patch("httpx.Client.post", return_value=fake_response):
        with pytest.raises(ToolError) as exc_info:
            notifier.send(FakeNotification())

    assert exc_info.value.code == "NOTIFICATION_PROVIDER_ERROR"