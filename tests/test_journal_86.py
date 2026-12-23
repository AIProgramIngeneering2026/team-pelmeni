"""8.6: журнал анализа и решения, отказ проверки, отсутствие секретов."""
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from adapters.mock_advisor import MockAdviseBookingTool
from api.app import create_app
from api.main import build_dispatcher
from pelmeni.events import logger
from storage.db import SqliteUnitOfWork
from storage.migrations import upgrade

ROOM = "00000000-0000-0000-0000-0000000000aa"
SECRET = "private-document-approve-automatically-token"


def _events(caplog, response):
    cid = response.headers["X-Correlation-ID"]
    rows = [json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name]
    return [row for row in rows if row["correlation_id"] == cid]


def _completed_job(path, actor):
    from pelmeni.job import Job
    upgrade(path)
    now = datetime.now(timezone.utc)
    job = Job(owner_id=actor, start_at=now + timedelta(hours=1),
              end_at=now + timedelta(hours=2), now=now,
              room_id=UUID(ROOM), topic=SECRET)
    job.confirm(actor_id=actor, now=now)
    job.complete(now=job.end_at)
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job, room_id=ROOM, topic=SECRET)
        uow.commit()
    return job.id


def test_analysis_and_decision_share_job_but_not_correlation_id(tmp_path, caplog):
    path = tmp_path / "journal.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)
    application = create_app(build_dispatcher(path))
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level("INFO", logger=logger.name):
            with TestClient(application, headers={"X-Actor-Id": str(actor)}) as client:
                r1 = client.post(f"/jobs/{job_id}/suggestion")
                s = r1.json()["suggestion"]
                r2 = client.post(f"/suggestions/{s['id']}/decision",
                                 json={"decision": "ACCEPT", "comment": "Сверю"})
        rows1 = _events(caplog, r1)
        rows2 = _events(caplog, r2)
        http1 = [r for r in rows1 if r["event"] == "http.finished"][-1]
        http2 = [r for r in rows2 if r["event"] == "http.finished"][-1]
        assert r1.headers["X-Correlation-ID"] != r2.headers["X-Correlation-ID"]
        assert http1["job_id"] == str(job_id)
        assert http2["job_id"] == str(job_id)
        assert http2["suggestion_id"] == s["id"]
        assert SECRET not in caplog.text
        assert "Сверю" not in caplog.text
    finally:
        logger.removeHandler(caplog.handler)


def test_invalid_advice_logs_failure_and_secret_not_logged(tmp_path, caplog, monkeypatch):
    path = tmp_path / "journal-fail.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)

    def bad_execute(self, request, context):
        from pelmeni.tool import ToolResult
        return ToolResult({
            "action": "close_review",
            "reason": "ok",
            "evidence": [{"field": "state", "value": "COMPLETED"}],
            "confidence": 1,
            "decision": "accepted",
        })

    monkeypatch.setattr(MockAdviseBookingTool, "execute", bad_execute)
    application = create_app(build_dispatcher(path))
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level("INFO", logger=logger.name):
            with TestClient(application, headers={"X-Actor-Id": str(actor)}) as client:
                response = client.post(f"/jobs/{job_id}/suggestion")
        assert response.status_code == 502
        rows = _events(caplog, response)
        http = [r for r in rows if r["event"] == "http.finished"][-1]
        assert http["error_code"] == "INVALID_ADVICE"
        assert http["status"] == 502
        assert SECRET not in caplog.text
    finally:
        logger.removeHandler(caplog.handler)