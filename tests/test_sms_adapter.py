"""Контракт 6.1–6.2: HTTP по loopback, реальные Tool, миграции и SQLite."""
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from adapters.retry_notification import retry_notification
from pelmeni.dispatcher import ToolError
from pelmeni.job import Job
from pelmeni.tool import ToolContext
from storage.db import SqliteUnitOfWork, connect
from storage.migrations import upgrade

ROOM = UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture
def provider():
    state = SimpleNamespace(calls=[], status=200, types=["application/json"],
                            body=b'{"success":true,"message_id":"sms-12345"}')

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.calls.append((self.path, self.headers["Idempotency-Key"],
                                self.headers["Content-Type"], json.loads(body)))
            if hasattr(state, "during_send"):
                state.during_send()
            self.send_response(state.status)
            for value in state.types:
                self.send_header("Content-Type", value)
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def delivery(tmp_path, provider):
    path = tmp_path / "sms.sqlite3"
    upgrade(path)
    now = datetime.now(timezone.utc)
    job = Job(owner_id=uuid4(), room_id=ROOM, topic="P6", now=now,
              start_at=now + timedelta(hours=1), end_at=now + timedelta(hours=2))
    notification_id = uuid4()
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job)
        uow.commit()
    with closing(connect(path)) as db:
        db.execute(
            """INSERT INTO notifications (id, booking_id, kind, status, attempts, created_at)
               VALUES (?, ?, 'created', 'FAILED', 1, ?)""",
            (str(notification_id), str(job.id), now.isoformat()),
        )

    def run(admin=True):
        return retry_notification(path, notification_id, ToolContext(uuid4(), admin, uuid4()),
                                  base_url=provider.url)

    def read():
        with closing(connect(path)) as db:
            assert db.execute("SELECT state FROM bookings").fetchone()[0] == job.state.value
            return tuple(db.execute("SELECT status, attempts, last_error FROM notifications").fetchone())

    return SimpleNamespace(run=run, read=read, id=str(notification_id), booking=str(job.id))


@pytest.mark.parametrize("media", ["application/json", "Application/JSON; charset=utf-8"])
def test_retry_when_provider_accepts_persists_sent(delivery, provider, media):
    provider.types = [media]
    result = delivery.run()
    assert result.data == {"notification_id": delivery.id, "status": "SENT"}
    assert delivery.read() == ("SENT", 2, None)
    assert provider.calls == [("/sms/send", delivery.id, "application/json",
                               {"notification_id": delivery.id, "booking_id": delivery.booking})]
    with pytest.raises(ToolError) as error:
        delivery.run()
    assert error.value.code == "INVALID_STATE"
    assert len(provider.calls) == 1


@pytest.mark.parametrize("status,types", [
    (201, ["application/json"]),
    (503, ["application/json"]),
    (200, []),
    (200, ["text/plain"]),
    (200, ["application/jsonp"]),
    (200, ["application/json", "text/plain"]),
])
def test_retry_when_http_contract_broken_rejects_readable_json(delivery, provider, status, types):
    provider.status, provider.types = status, types
    assert json.loads(provider.body)["success"] is True
    with pytest.raises(ToolError) as error:
        delivery.run()
    assert error.value.code == "NOTIFICATION_PROVIDER_ERROR"
    assert error.value.details[0].field is None
    assert delivery.read() == ("FAILED", 2, error.value.code)
    assert len(provider.calls) == 1


def test_retry_when_non_admin_never_contacts_provider(delivery, provider):
    with pytest.raises(ToolError) as error:
        delivery.run(admin=False)
    assert error.value.code == "FORBIDDEN"
    assert delivery.read() == ("FAILED", 1, None)
    assert not provider.calls


def test_retry_when_already_sending_prevents_duplicate(delivery, provider):
    observed = []

    def check_parallel_request():
        observed.append(delivery.read())
        try:
            delivery.run()
        except ToolError as error:
            observed.append(error.code)

    provider.during_send = check_parallel_request
    delivery.run()
    assert observed == [("SENDING", 2, None), "INVALID_STATE"]
    assert delivery.read() == ("SENT", 2, None)
    assert len(provider.calls) == 1
