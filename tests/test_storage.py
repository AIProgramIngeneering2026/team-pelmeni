"""Проверка транзакционной целостности и переживания перезапуска."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from api.main import build_dispatcher
from storage.db import SqliteUnitOfWork
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "test.sqlite3"
    dispatcher = build_dispatcher(db_path=path)
    return path, dispatcher


def _ctx(actor=None):
    return ToolContext(actor or uuid.uuid4(), False, uuid.uuid4())


def _body(room_id):
    start = datetime.now(timezone.utc) + timedelta(days=7)
    return {
        "room_id": uuid.UUID(str(room_id)),
        "start_at": start,
        "end_at": start + timedelta(hours=1),
        "topic": "Встреча",
    }


FIXED_ROOM = "00000000-0000-0000-0000-0000000000aa"


def test_job_survives_restart(db):
    path, dispatcher = db
    actor = uuid.uuid4()
    body = _body(FIXED_ROOM)
    out = dispatcher.dispatch("create_booking", body, _ctx(actor))
    job_id = out.data["id"]

    # «перезапуск»: новый dispatcher над тем же файлом
    dispatcher2 = build_dispatcher(db_path=path)
    listed = dispatcher2.dispatch("list_own_bookings", {}, _ctx(actor))
    assert any(item["id"] == job_id for item in listed.data["items"])


def test_state_and_history_atomic_on_failure(db, monkeypatch):
    """Если update_state упадёт — не должно остаться ни нового статуса, ни истории."""
    path, dispatcher = db
    actor = uuid.uuid4()
    body = _body(FIXED_ROOM)

    # 1. Создаем реальную бронь
    out = dispatcher.dispatch("create_booking", body, _ctx(actor))
    job_id = out.data["id"]

    # В истории уже есть 1 запись: "created"

    # 2. Заставляем update_state упасть
    from storage import jobs as jobs_module
    def boom(*a, **kw):
        raise RuntimeError("simulated failure")
    monkeypatch.setattr(jobs_module.SqliteJobRepository, "update_state", boom)

    # 3. Пытаемся отменить (ожидаем ошибку INTERNAL_ERROR, так как boom бросает RuntimeError)
    with pytest.raises(ToolError) as exc_info:
        dispatcher.dispatch("cancel_booking", {"id": uuid.UUID(job_id)}, _ctx(actor))
    assert exc_info.value.code == "INTERNAL_ERROR"

    # 4. Проверяем БД
    with SqliteUnitOfWork(path) as uow:
        # Статус брони должен остаться прежним (откатилось)
        row = uow._conn.execute("SELECT state FROM bookings WHERE id=?", (job_id,)).fetchone()
        assert row["state"] == "PENDING_CONFIRMATION", "Статус не должен измениться при ошибке"

        # История должна содержать только 1 запись (создание), отмены там быть не должно
        count = uow._conn.execute("SELECT COUNT(*) FROM booking_history").fetchone()[0]
        assert count == 1, "Запись об отмене не должна появиться при ошибке"


def test_idempotency_replay_after_restart(db):
    path, dispatcher = db
    actor = uuid.uuid4()
    body = _body(FIXED_ROOM)

    first = dispatcher.dispatch("create_booking", body, _ctx(actor),
                                idempotency_key="k1")
    dispatcher2 = build_dispatcher(db_path=path)
    second = dispatcher2.dispatch("create_booking", body, _ctx(actor),
                                  idempotency_key="k1")
    assert second.replayed
    assert second.data["id"] == first.data["id"]
