"""Практика 7.1–7.2. Проверяем JSON-события реального API и БД."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from pelmeni.events import logger
from pelmeni.tool import ToolContext
from storage.db import SqliteUnitOfWork

SECRET = "private-7-no-log"
ROOM = "00000000-0000-0000-0000-0000000000aa"


@pytest.fixture
def service(tmp_path, caplog):
    path = tmp_path / "events.sqlite3"
    runner = build_dispatcher(path)
    logger.addHandler(caplog.handler)
    try:
        with TestClient(create_app(runner), headers={"X-Actor-Id": str(uuid4())}) as client:
            yield client, path, runner
    finally:
        logger.removeHandler(caplog.handler)


def payload():
    start = datetime.now(timezone.utc) + timedelta(days=7)
    return {"room_id": ROOM, "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=1)).isoformat(), "topic": SECRET}


def events(caplog, response):
    cid = response.headers["X-Correlation-ID"]
    UUID(cid)
    rows = [json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name]
    return [row for row in rows if row["correlation_id"] == cid]


def test_create_and_read_share_job_but_not_request_id(service, caplog):
    client, path, _ = service
    body = payload()
    headers = {"Authorization": "Bearer " + SECRET, "Idempotency-Key": SECRET,
               "X-Correlation-ID": SECRET}
    created = client.post("/jobs", json=body, headers=headers)
    assert created.status_code == 201
    job_id = created.json()["id"]
    replay = client.post("/jobs", json=body, headers=headers)
    read = client.get(f"/jobs/{job_id}")
    result = client.get(f"/jobs/{job_id}/result")

    assert replay.status_code == read.status_code == result.status_code == 200
    responses = (created, replay, read, result)
    assert len({r.headers["X-Correlation-ID"] for r in responses}) == 4
    for response in responses:
        rows = events(caplog, response)
        assert all(e["job_id"] == job_id for e in rows)
        assert rows[-1]["event"] == "http.finished"
        assert rows[-1]["status"] == response.status_code
        if response is replay:
            assert [e["event"] for e in rows] == ["operation.replayed", "http.finished"]
            continue
        assert [e["event"] for e in rows] == ["job.started", "job.finished", "http.finished"]
        assert rows[1]["outcome"] == "success"
        for row in rows:
            assert row["operation"] == ("create_booking" if response is created else "get_own_booking")
            assert row["level"] == "INFO"
            assert datetime.fromisoformat(row["timestamp"]).tzinfo is not None
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT booking_id, correlation_id FROM booking_history").fetchall() == [
            (job_id, created.headers["X-Correlation-ID"])]
    assert SECRET not in caplog.text


def test_background_dispatch_uses_persisted_creation_id(service, caplog):
    # Моделируем передачу задания в другой поток после завершения HTTP-запроса.
    client, path, runner = service
    created = client.post("/jobs", json=payload())
    with sqlite3.connect(path) as db:
        job_id, cid = db.execute(
            "SELECT booking_id, correlation_id FROM booking_history WHERE reason='created'"
        ).fetchone()
    context = ToolContext(UUID(client.headers["X-Actor-Id"]), False, UUID(cid))
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(runner.dispatch, "confirm_booking", {"id": UUID(job_id)}, context).result()
    rows = [e for e in events(caplog, created) if e["operation"] == "confirm_booking"]
    assert [e["event"] for e in rows] == ["job.started", "job.finished"]
    assert all(e["job_id"] == created.json()["id"] for e in rows)
    assert rows[-1]["outcome"] == "success"


def test_booking_conflict_reports_failure_without_saving_job(service, caplog):
    client, path, _ = service
    body = payload()
    original = client.post("/jobs", json=body)
    refused = client.post("/jobs", json=body)
    assert refused.status_code == 409
    start, end, http = events(caplog, refused)
    assert start["event"] == "job.started" and end["event"] == "job.finished"
    assert start["job_id"] == end["job_id"] != original.json()["id"]
    UUID(end["job_id"])
    assert end["level"] == "WARNING" and end["outcome"] == "failed"
    assert end["error_code"] == http["error_code"] == "BOOKING_CONFLICT"
    assert refused.json()["error"]["correlation_id"] == end["correlation_id"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT id FROM bookings").fetchall() == [(original.json()["id"],)]
    assert SECRET not in caplog.text


def test_commit_failure_never_reports_success_or_exception_text(service, caplog, monkeypatch):
    client, path, _ = service

    def fail_commit(self):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(SqliteUnitOfWork, "commit", fail_commit)
    response = client.post("/jobs", json=payload())
    assert response.status_code == 500
    start, end, http = events(caplog, response)
    assert start["job_id"] == end["job_id"]
    assert end["event"] == "job.finished" and end["outcome"] == "failed"
    assert end["level"] == "ERROR"
    assert end["error_code"] == http["error_code"] == "INTERNAL_ERROR"
    assert SECRET not in caplog.text + response.text
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM bookings").fetchone()[0] == 0


@pytest.mark.parametrize("method,path,status", [
    ("GET", "/unknown", 404), ("PUT", "/jobs", 405), ("POST", "/jobs", 422),
])
def test_early_http_error_uses_one_id(service, caplog, method, path, status):
    client, _, _ = service
    response = client.request(method, path, json={"private": SECRET})
    assert response.status_code == status
    row, = events(caplog, response)
    assert row["correlation_id"] == response.json()["error"]["correlation_id"]
    assert row["status"] == status and row["outcome"] == "failed"
    assert SECRET not in caplog.text
