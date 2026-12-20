import time
from uuid import uuid4

import pytest
from unittest.mock import patch
import httpx

from adapters.sms import HttpSmsNotifier
from pelmeni.dispatcher import ToolError

from adapters.retry_notification import retry_notification
from pelmeni.dispatcher import ErrorDetail, ToolError
from pelmeni.tool import ToolContext
from storage.db import connect
from storage.migrations import upgrade


class TimeoutNotifier:
    def send(self, notification):
        raise ToolError(
            "NOTIFICATION_TIMEOUT",
            "Истекло время ожидания SMS-провайдера.",
            [ErrorDetail(None, "NOTIFICATION_TIMEOUT", "timeout")],
        )


class FakeNotification:
    id = "00000000-0000-0000-0000-000000000001"
    booking_id = "00000000-0000-0000-0000-000000000002"


import time
from uuid import uuid4

import httpx
import pytest
from unittest.mock import patch

from adapters.retry_notification import retry_notification
from adapters.sms import HttpSmsNotifier
from pelmeni.dispatcher import ErrorDetail, ToolError
from pelmeni.tool import ToolContext
from storage.db import connect
from storage.migrations import upgrade


class FakeNotification:
    id = "00000000-0000-0000-0000-000000000001"
    booking_id = "00000000-0000-0000-0000-000000000002"


def test_retry_timeout_marks_unknown_and_keeps_booking(tmp_path, caplog):
    db = tmp_path / "db.sqlite3"
    upgrade(db)

    booking_id = uuid4()
    notification_id = uuid4()
    with connect(db) as conn:
        # Комната 00000000-0000-0000-0000-0000000000aa уже создана миграцией 0002.
        conn.execute(
            "INSERT INTO bookings (id, owner_id, room_id, topic, start_at, end_at, "
            "state, version, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (str(booking_id), str(uuid4()), "00000000-0000-0000-0000-0000000000aa",
             "topic", "2026-12-21T10:00:00+00:00", "2026-12-21T11:00:00+00:00",
             "CONFIRMED", 1, "2026-12-20T10:00:00+00:00", "2026-12-20T10:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO notifications (id, booking_id, kind, status, attempts, "
            "last_error, created_at) VALUES (?,?,?,?,?,?,?)",
            (str(notification_id), str(booking_id), "created", "FAILED", 1, "err",
             "2026-12-20T10:00:00+00:00"),
        )
        conn.commit()

    context = ToolContext(actor_id=uuid4(), is_admin=True,
                          correlation_id=uuid4())

    with caplog.at_level("INFO", logger="roombook.events"), \
         patch("httpx.Client.post", side_effect=httpx.TimeoutException("timeout")):
        with pytest.raises(ToolError) as exc_info:
            retry_notification(db, notification_id, context,
                               base_url="http://fake-provider",
                               provider_deduplicates=False)

    assert exc_info.value.code == "NOTIFICATION_TIMEOUT"

    with connect(db) as conn:
        notif = conn.execute(
            "SELECT status FROM notifications WHERE id=?", (str(notification_id),)
        ).fetchone()
        booking = conn.execute(
            "SELECT state FROM bookings WHERE id=?", (str(booking_id),)
        ).fetchone()

    assert notif["status"] == "UNKNOWN"
    assert booking["state"] == "CONFIRMED"

    messages = [r.message for r in caplog.records]
    assert any(
        str(context.correlation_id) in m and "NOTIFICATION_TIMEOUT" in m
        for m in messages
    ), f"нет события с correlation_id/NOTIFICATION_TIMEOUT: {messages}"


def test_timeout_returns_notification_timeout():
    """Пункт 6.4: проверка таймаута при зависшем ответе."""
    notifier = HttpSmsNotifier("http://fake-provider", timeout=0.1)

    def timeout_side_effect(*args, **kwargs):
        raise httpx.TimeoutException("Request timed out")

    with patch("httpx.Client.post", side_effect=timeout_side_effect):
        start = time.monotonic()
        with pytest.raises(ToolError) as exc_info:
            notifier.send(FakeNotification())
        duration = time.monotonic() - start

    assert exc_info.value.code == "NOTIFICATION_TIMEOUT"
    assert duration < 1.0
