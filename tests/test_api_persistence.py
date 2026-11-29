"""Интеграционные проверки пунктов 3–6 практики 4."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import sqlite3

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext
from storage.jobs import SqliteJobRepository

ROOM = "00000000-0000-0000-0000-0000000000aa"


def body(day=2):
    start = (datetime.now(timezone.utc) + timedelta(days=day)).replace(microsecond=0)
    return {"room_id": ROOM, "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=1)).isoformat(), "topic": "Встреча"}


def client_for(path):
    return TestClient(create_app(build_dispatcher(path)), raise_server_exceptions=False)


def error(response, status, code):
    assert response.status_code == status
    data = response.json()["error"]
    assert data["code"] == code
    assert isinstance(data["message"], str) and data["message"]
    assert isinstance(data["details"], list)
    assert data["correlation_id"]
    return data


def test_api_restart_replay_and_conflict(tmp_path):
    path = tmp_path / "restart.sqlite3"
    headers = {"X-Actor-Id": str(uuid4()), "Idempotency-Key": "durable-key"}
    payload = body()
    with client_for(path) as first:
        created = first.post("/jobs", json=payload, headers=headers)
        assert created.status_code == 201
        job = created.json()
    with client_for(path) as restarted:
        assert restarted.get(f"/jobs/{job['id']}", headers=headers).json() == job
        result = restarted.get(f"/jobs/{job['id']}/result", headers=headers)
        assert result.status_code == 200
        assert result.json() == {"job": job, "result": job}
        replay = restarted.post("/jobs", json=payload, headers=headers)
        assert replay.status_code == 200
        assert replay.json() == job
        changed = restarted.post("/jobs", json={**payload, "topic": "Другое"}, headers=headers)
        error(changed, 409, "IDEMPOTENCY_KEY_REUSED")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM bookings").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM idempotency_keys").fetchone()[0] == 1


@pytest.mark.parametrize("case,status,code,field", [
    ("missing", 422, "INVALID_PARAMETERS", "body.room_id"),
    ("topic", 422, "INVALID_PARAMETERS", "topic"),
    ("timezone", 422, "INVALID_PARAMETERS", "start_at"),
    ("interval", 422, "INVALID_INTERVAL", "end_at"),
    ("past", 422, "START_IN_PAST", "start_at"),
    ("actor", 422, "INVALID_PARAMETERS", "header.X-Actor-Id"),
    ("key", 422, "INVALID_PARAMETERS", "header.Idempotency-Key"),
    ("extra", 422, "INVALID_PARAMETERS", "body.owner_id"),
])
def test_field_errors(tmp_path, case, status, code, field):
    payload = body()
    headers = {"X-Actor-Id": str(uuid4())}
    if case == "missing": payload.pop("room_id")
    if case == "topic": payload["topic"] = "  "
    if case == "timezone": payload["start_at"] = "2099-01-01T10:00:00"
    if case == "interval": payload["end_at"] = payload["start_at"]
    if case == "past": payload = body(-2)
    if case == "actor": headers["X-Actor-Id"] = "invalid"
    if case == "key": headers["Idempotency-Key"] = " "
    if case == "extra": payload["owner_id"] = str(uuid4())
    with client_for(tmp_path / "errors.sqlite3") as client:
        data = error(client.post("/jobs", json=payload, headers=headers), status, code)
        assert field in [d["field"] for d in data["details"]]


def test_framework_errors_and_conflict(tmp_path):
    with client_for(tmp_path / "framework.sqlite3") as client:
        error(client.get("/missing"), 404, "NOT_FOUND")
        response = client.delete("/jobs")
        error(response, 405, "METHOD_NOT_ALLOWED")
        assert "POST" in response.headers["allow"]
        error(client.post("/jobs", content='{"topic":',
                          headers={"Content-Type": "application/json"}), 400, "BAD_REQUEST")
        payload = body()
        assert client.post("/jobs", json=payload).status_code == 201
        error(client.post("/jobs", json=payload), 409, "BOOKING_CONFLICT")


@pytest.mark.parametrize("failure", [RuntimeError("SELECT secret FROM /private/db.sqlite3"),
                                     ToolError("INTERNAL_ERROR", "Traceback /private/db.sqlite3"),
                                     ToolError("UNEXPECTED", "SELECT * FROM secret")])
def test_internal_errors_do_not_leak(tmp_path, monkeypatch, failure):
    runner = build_dispatcher(tmp_path / "internal.sqlite3")
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(runner, "dispatch", fail)
    with TestClient(create_app(runner), raise_server_exceptions=False) as client:
        response = client.post("/jobs", json=body())
        error(response, 500, "INTERNAL_ERROR")
        for secret in ("SELECT", "Traceback", "/private", "secret"):
            assert secret not in response.text


def test_tool_crash_rolls_back_and_returns_safe_500(tmp_path, monkeypatch):
    path = tmp_path / "rollback.sqlite3"
    original = SqliteJobRepository.add
    def failing_add(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("SELECT * FROM secret; /private/database.sqlite3")
    with client_for(path) as client:
        with monkeypatch.context() as patch:
            patch.setattr(SqliteJobRepository, "add", failing_add)
            response = client.post("/jobs", json=body(), headers={"Idempotency-Key": "retry"})
            error(response, 500, "INTERNAL_ERROR")
            assert "secret" not in response.text
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM bookings").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM booking_history").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM idempotency_keys").fetchone()[0] == 0


def test_get_job_beyond_first_page_and_foreign_result(tmp_path):
    headers = {"X-Actor-Id": str(uuid4())}
    with client_for(tmp_path / "pagination.sqlite3") as client:
        for index in range(51):
            response = client.post("/jobs", json=body(index+2), headers=headers)
            assert response.status_code == 201
        job_id = response.json()["id"]
        assert client.get(f"/jobs/{job_id}", headers=headers).status_code == 200
        assert client.get(f"/jobs/{job_id}/result", headers=headers).status_code == 200
        error(client.get(f"/jobs/{job_id}/result",
                         headers={"X-Actor-Id": str(uuid4())}), 404, "NOT_FOUND")


@pytest.mark.parametrize("operation,expected", [("confirm_booking", "INVALID_STATE"),
                                                ("unknown", "UNKNOWN_OPERATION")])
def test_real_core_errors_mapped_to_http(tmp_path, monkeypatch, operation, expected):
    runner = build_dispatcher(tmp_path / "domain.sqlite3")
    actor = uuid4()
    ctx = ToolContext(actor_id=actor, is_admin=False, correlation_id=uuid4())
    payload = body()
    from uuid import UUID
    typed = {**payload, "room_id": UUID(ROOM),
             "start_at": datetime.fromisoformat(payload["start_at"]),
             "end_at": datetime.fromisoformat(payload["end_at"])}
    job = runner.dispatch("create_booking", typed, ctx).data
    runner.dispatch("cancel_booking", {"id": UUID(job["id"])}, ctx)
    real_dispatch = runner.dispatch
    def invoke(*args, **kwargs):
        return real_dispatch(operation, {"id": UUID(job["id"])}, ctx)
    monkeypatch.setattr(runner, "dispatch", invoke)
    with TestClient(create_app(runner)) as client:
        error(client.post("/jobs", json=payload),
              409 if expected == "INVALID_STATE" else 422, expected)
