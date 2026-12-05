"""5.3: реальный HTTP-слой и отдельный SQLite-файл для каждого теста."""
import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from storage.migrations import upgrade

ROOM = "00000000-0000-0000-0000-0000000000aa"
ACTOR = "00000000-0000-0000-0000-000000000001"


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "integration.sqlite3"
    application = create_app(build_dispatcher(path))
    with TestClient(application, raise_server_exceptions=False) as client:
        yield client, path


def body():
    start = (datetime.now(timezone.utc) + timedelta(days=7)).replace(microsecond=0)
    return {"room_id": ROOM, "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=1)).isoformat(), "topic": "P5"}


def headers(key="p5"):
    return {"X-Actor-Id": ACTOR, "Idempotency-Key": key}


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert set(response.json()) == {"error"}
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "correlation_id", "conflicting_booking_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    UUID(error["correlation_id"])
    assert isinstance(error["details"], list)
    for detail in error["details"]:
        assert set(detail) == {"field", "code", "message"}
        assert isinstance(detail["code"], str)
        assert isinstance(detail["message"], str)
        assert detail["field"] is None or isinstance(detail["field"], str)
    for secret in ("Traceback", "SELECT ", "sqlite3.", "OperationalError"):
        assert secret not in response.text


def test_booking_after_creation_and_reopening_matches_persisted_result(service):
    # Arrange
    client, path = service
    payload = body()
    # Act
    created = client.post("/jobs", json=payload, headers=headers())
    # Assert: HTTP-ответ сопоставлен с фактической записью, а не только с другим GET.
    assert created.status_code == 201
    booking = created.json()
    UUID(booking["id"])
    with sqlite3.connect(path) as db:
        row = db.execute("SELECT id, owner_id, room_id, topic, state FROM bookings").fetchone()
        assert row == (booking["id"], ACTOR, ROOM, "P5", "PENDING_CONFIRMATION")
        assert db.execute("SELECT count(*) FROM booking_history").fetchone()[0] == 1
    with TestClient(create_app(build_dispatcher(path))) as reopened:
        state = reopened.get(f"/jobs/{booking['id']}", headers=headers())
        result = reopened.get(f"/jobs/{booking['id']}/result", headers=headers())
        assert state.status_code == result.status_code == 200
        assert state.json() == booking
        assert result.json() == {"job": booking, "result": booking}


@pytest.mark.parametrize("change", ["topic", "room_id", "start_at", "end_at"])
def test_creation_when_key_reused_with_changed_field_rejects_without_mutation(service, change):
    # Arrange
    client, path = service
    payload = body()
    first = client.post("/jobs", json=payload, headers=headers())
    assert first.status_code == 201
    altered = dict(payload)
    if change == "topic": altered[change] = "Changed"
    elif change == "room_id": altered[change] = "00000000-0000-0000-0000-0000000000bb"
    else: altered[change] = (datetime.fromisoformat(payload[change]) + timedelta(minutes=5)).isoformat()
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT * FROM bookings").fetchall()
        key_before = db.execute("SELECT * FROM idempotency_keys").fetchall()
        history_before = db.execute("SELECT * FROM booking_history").fetchall()
    # Act: другой порядок ключей JSON также не должен создавать новый Job.
    replay = client.post("/jobs", json=dict(reversed(list(payload.items()))), headers=headers())
    rejected = client.post("/jobs", json=altered, headers=headers())
    # Assert
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert_error(rejected, 409, "IDEMPOTENCY_KEY_REUSED")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM bookings").fetchall() == before
        assert db.execute("SELECT * FROM idempotency_keys").fetchall() == key_before
        assert db.execute("SELECT * FROM booking_history").fetchall() == history_before


@pytest.mark.parametrize("case,status,code", [
    ("json", 400, "BAD_REQUEST"),
    ("missing", 404, "NOT_FOUND"),
    ("interval", 422, "INVALID_INTERVAL"),
    ("occupied", 409, "BOOKING_CONFLICT"),
    ("unavailable", 409, "ROOM_UNAVAILABLE"),
])
def test_api_when_request_rejected_returns_uniform_error_and_preserves_database(service, case, status, code):
    # Arrange
    client, path = service
    payload = body()
    if case == "occupied":
        assert client.post("/jobs", json=payload, headers=headers("first")).status_code == 201
    if case == "unavailable":
        with sqlite3.connect(path) as db:
            db.execute("UPDATE rooms SET is_available=0 WHERE id=?", (ROOM,))
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT * FROM bookings").fetchall()
    # Act
    if case == "json":
        response = client.post("/jobs", content='{"broken":', headers={**headers(), "Content-Type": "application/json"})
    elif case == "missing":
        response = client.get("/jobs/00000000-0000-0000-0000-000000000099", headers=headers())
    else:
        if case == "interval": payload["end_at"] = payload["start_at"]
        response = client.post("/jobs", json=payload, headers=headers("rejected"))
    # Assert
    assert_error(response, status, code)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM bookings").fetchall() == before
        assert db.execute("SELECT count(*) FROM idempotency_keys WHERE key='rejected'").fetchone()[0] == 0


def test_creation_when_sqlite_history_write_fails_rolls_back_then_retries(service):
    # Arrange: настоящий сбой БД через SQLite trigger; Tool/Dispatcher не подменяются.
    client, path = service
    payload = body()
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TRIGGER reject_history BEFORE INSERT ON booking_history
                      BEGIN SELECT RAISE(ABORT, 'private SQL storage failure'); END""")
    # Act
    response = client.post("/jobs", json=payload, headers=headers())
    # Assert
    assert_error(response, 500, "INTERNAL_ERROR")
    assert "private SQL storage failure" not in response.text
    with sqlite3.connect(path) as db:
        for table in ("bookings", "booking_history", "idempotency_keys"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_history")
    retry = client.post("/jobs", json=payload, headers=headers())
    assert retry.status_code == 201
    with sqlite3.connect(path) as db:
        for table in ("bookings", "booking_history", "idempotency_keys"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1


def test_migrations_when_database_empty_create_schema_seed_and_preserve_booking(tmp_path):
    # Arrange
    path = tmp_path / "migration.sqlite3"
    assert not path.exists()
    # Act
    upgrade(path)
    # Assert
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002"
        assert db.execute("SELECT id, capacity, is_available FROM rooms").fetchall() == [(ROOM, 8, 1)]
        assert db.execute("SELECT count(*) FROM bookings").fetchone()[0] == 0
    with TestClient(create_app(build_dispatcher(path))) as client:
        response = client.post("/jobs", json=body(), headers=headers())
        assert response.status_code == 201
    upgrade(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT id FROM bookings").fetchall() == [(response.json()["id"],)]
        assert db.execute("SELECT count(*) FROM rooms").fetchone()[0] == 1

