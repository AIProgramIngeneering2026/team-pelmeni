"""Регрессии интеграции SQLite, Tool и Dispatcher из review PR #27."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from api.main import build_dispatcher
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext
from storage.db import SqliteUnitOfWork
from storage.migrations import upgrade

ROOM = UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "bookings.sqlite3"
    dispatcher = build_dispatcher(path)
    context = ToolContext(uuid4(), False, uuid4())
    start = datetime.now(timezone.utc) + timedelta(days=7)
    body = dict(room_id=ROOM, start_at=start, end_at=start + timedelta(hours=1), topic="Review")
    return path, dispatcher, context, body


def count(path, table):
    with sqlite3.connect(path) as connection:
        return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_key_is_persisted_and_compared_before_done_replay(setup):
    path, dispatcher, context, body = setup
    first = dispatcher.dispatch("create_booking", body, context, idempotency_key="same")
    restarted = build_dispatcher(path)
    replay = restarted.dispatch("create_booking", body, context, idempotency_key="same")
    assert replay.replayed and replay.data == first.data
    with pytest.raises(ToolError) as caught:
        restarted.dispatch("create_booking", {**body, "topic": "Changed"}, context, idempotency_key="same")
    assert caught.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert count(path, "bookings") == count(path, "idempotency_keys") == 1


def test_confirm_and_reschedule_survive_new_unit_of_work(setup):
    path, dispatcher, context, body = setup
    job_id = UUID(dispatcher.dispatch("create_booking", body, context).data["id"])
    dispatcher.dispatch("confirm_booking", {"id": job_id}, context)
    new_start = body["start_at"] + timedelta(days=1)
    dispatcher.dispatch("reschedule_booking", {"id": job_id, "start_at": new_start,
                                               "end_at": new_start + timedelta(hours=1)}, context)
    restarted = build_dispatcher(path)
    result = restarted.dispatch("list_own_bookings", {}, context).data["items"][0]
    assert result["state"] == "CONFIRMED"
    assert datetime.fromisoformat(result["start_at"]) == new_start
    assert result["room_id"] == str(ROOM)
    assert count(path, "booking_history") == 3


def test_history_failure_after_state_update_rolls_back_both(setup, monkeypatch):
    path, dispatcher, context, body = setup
    job_id = UUID(dispatcher.dispatch("create_booking", body, context).data["id"])
    from storage.jobs import SqliteJobRepository
    def fail_history(*args):
        raise sqlite3.OperationalError("secret SQL SELECT bookings C:/private.sqlite3")
    monkeypatch.setattr(SqliteJobRepository, "_history", fail_history)
    with pytest.raises(ToolError) as caught:
        dispatcher.dispatch("confirm_booking", {"id": job_id}, context)
    assert caught.value.code == "INTERNAL_ERROR"
    assert "SELECT" not in str(caught.value.details)
    with SqliteUnitOfWork(path) as uow:
        assert uow.jobs.get(job_id).state.value == "PENDING_CONFIRMATION"
        assert uow.jobs.get_version(job_id) == 1
    assert count(path, "booking_history") == 1


def test_creation_history_failure_does_not_leave_booking_or_key(setup, monkeypatch):
    path, dispatcher, context, body = setup
    from storage.jobs import SqliteJobRepository
    def fail_history(*args):
        raise RuntimeError("history failed")
    with monkeypatch.context() as patch:
        patch.setattr(SqliteJobRepository, "_history", fail_history)
        with pytest.raises(ToolError):
            dispatcher.dispatch("create_booking", body, context, idempotency_key="retry")
    assert count(path, "bookings") == count(path, "booking_history") == count(path, "idempotency_keys") == 0
    assert not dispatcher.dispatch("create_booking", body, context, idempotency_key="retry").replayed


def test_conflicts_are_scoped_to_room_and_room_change_is_saved(setup):
    path, dispatcher, context, body = setup
    second_room = uuid4()
    with SqliteUnitOfWork(path) as uow:
        uow._conn.execute("INSERT INTO rooms(id,name,capacity,is_available) VALUES (?,?,1,1)",
                          (str(second_room), "Second"))
        uow.commit()
    first_id = UUID(dispatcher.dispatch("create_booking", body, context).data["id"])
    second_id = UUID(dispatcher.dispatch("create_booking", {**body, "room_id": second_room}, context).data["id"])
    with pytest.raises(ToolError) as caught:
        dispatcher.dispatch("reschedule_booking", {"id": second_id, "room_id": ROOM}, context)
    assert caught.value.code == "BOOKING_CONFLICT"
    dispatcher.dispatch("cancel_booking", {"id": first_id}, context)
    dispatcher.dispatch("reschedule_booking", {"id": second_id, "room_id": ROOM}, context)
    with SqliteUnitOfWork(path) as uow:
        assert uow.jobs.get(second_id).room_id == ROOM


def test_two_concurrent_requests_with_same_key_create_one_booking(setup):
    path, dispatcher, context, body = setup
    def call(_):
        return dispatcher.dispatch("create_booking", body, context, idempotency_key="concurrent")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(call, range(2)))
    assert results[0].data == results[1].data
    assert sorted(result.replayed for result in results) == [False, True]
    assert count(path, "bookings") == count(path, "booking_history") == 1


def test_migrations_create_empty_database_and_are_repeatable_from_other_cwd(tmp_path, monkeypatch):
    path = tmp_path / "empty.sqlite3"
    monkeypatch.chdir(tmp_path)
    upgrade(path)
    upgrade(path)
    with sqlite3.connect(path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"bookings", "booking_history", "idempotency_keys", "rooms", "notifications", "alembic_version"} <= tables
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002"


def test_same_key_is_scoped_to_actor(setup):
    path, dispatcher, context, body = setup
    dispatcher.dispatch("create_booking", body, context, idempotency_key="local")
    other_context = ToolContext(uuid4(), False, uuid4())
    next_day = body["start_at"] + timedelta(days=1)
    dispatcher.dispatch("create_booking", {**body, "start_at": next_day,
                         "end_at": next_day + timedelta(hours=1)}, other_context, idempotency_key="local")
    assert count(path, "bookings") == count(path, "idempotency_keys") == 2
