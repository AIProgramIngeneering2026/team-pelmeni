"""Интеграционные тесты адаптера против управляемого fake (п. 6.6)."""
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from adapters.retry_notification import retry_notification
from pelmeni.dispatcher import ToolError
from pelmeni.job import Job
from pelmeni.tool import ToolContext
from storage.db import SqliteUnitOfWork, connect
from storage.migrations import upgrade
from tests.fake_sms_provider import FakeSmsProvider

ROOM = UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture
def fake():
    provider = FakeSmsProvider().start()
    try:
        yield provider
    finally:
        provider.stop()


@pytest.fixture
def delivery(tmp_path, fake):
    path = tmp_path / "sms.sqlite3"
    upgrade(path)
    now = datetime.now(timezone.utc)
    job = Job(owner_id=uuid4(), room_id=ROOM, topic="P6", now=now,
              start_at=now + timedelta(hours=1), end_at=now + timedelta(hours=2))
    nid = uuid4()
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job)
        uow.commit()
    with closing(connect(path)) as db:
        db.execute(
            """INSERT INTO notifications (id, booking_id, kind, status, attempts, created_at)
               VALUES (?, ?, 'created', 'FAILED', 1, ?)""",
            (str(nid), str(job.id), now.isoformat()),
        )
    run = lambda: retry_notification(path, nid, ToolContext(uuid4(), True, uuid4()),
                                     base_url=fake.url)
    return run, nid, fake


def test_fake_success(delivery):
    run, nid, fake = delivery
    result = run()
    assert result.data == {"notification_id": str(nid), "status": "SENT"}
    assert fake.state.calls[0]["path"] == "/sms/send"
    assert fake.state.calls[0]["idempotency_key"] == str(nid)


def test_fake_5xx(delivery):
    run, _, fake = delivery
    fake.state.mode = "error_5xx"
    with pytest.raises(ToolError) as e:
        run()
    assert e.value.code == "NOTIFICATION_PROVIDER_ERROR"


def test_fake_bad_contract(delivery):
    run, _, fake = delivery
    fake.state.mode = "bad_contract"
    with pytest.raises(ToolError) as e:
        run()
    assert e.value.code == "NOTIFICATION_PROVIDER_ERROR"


def test_fake_timeout(delivery, monkeypatch):
    run, _, fake = delivery
    fake.state.mode = "timeout"
    fake.state.delay = 2.0
    # адаптер использует timeout=5 по умолчанию — уменьшаем для скорости
    from adapters import sms
    orig = sms.HttpSmsNotifier.__init__
    def fast_init(self, base_url, *, timeout=0.1, **kwargs):
        orig(self, base_url, timeout=timeout, **kwargs)
    monkeypatch.setattr(sms.HttpSmsNotifier, "__init__", fast_init)
    with pytest.raises(ToolError) as e:
        run()
    assert e.value.code == "NOTIFICATION_TIMEOUT"
