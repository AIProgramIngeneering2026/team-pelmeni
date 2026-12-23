"""8.5: анализ, гонки, повторы и неизменность Job."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from storage.db import SqliteUnitOfWork
from storage.migrations import upgrade

ROOM = "00000000-0000-0000-0000-0000000000aa"


def _client(path):
    return TestClient(create_app(build_dispatcher(path)), raise_server_exceptions=False)


def _headers(actor):
    return {"X-Actor-Id": str(actor)}


def _completed_job(path, actor):
    from pelmeni.job import Job
    upgrade(path)
    now = datetime.now(timezone.utc)
    job = Job(owner_id=actor, start_at=now + timedelta(hours=1),
              end_at=now + timedelta(hours=2), now=now,
              room_id=UUID(ROOM), topic="t")
    job.confirm(actor_id=actor, now=now)
    job.complete(now=job.end_at)
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job, room_id=ROOM, topic="t")
        uow.commit()
    return job.id


def _cancelled_job(path, actor):
    from pelmeni.job import Job
    upgrade(path)
    now = datetime.now(timezone.utc)
    job = Job(owner_id=actor, start_at=now + timedelta(hours=1),
              end_at=now + timedelta(hours=2), now=now,
              room_id=UUID(ROOM), topic="t")
    job.cancel(actor_id=actor, now=now)
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job, room_id=ROOM, topic="t")
        uow.commit()
    return job.id


@pytest.mark.parametrize("make,action", [(_completed_job, "close_review"),
                                         (_cancelled_job, "check_rebooking_need")])
def test_analysis_and_decision_for_terminal_states(tmp_path, make, action):
    path = tmp_path / "flow.sqlite3"
    actor = uuid4()
    job_id = make(path, actor)
    with _client(path) as client:
        r = client.post(f"/jobs/{job_id}/suggestion", headers=_headers(actor))
        assert r.status_code in (200, 201)
        s = r.json()["suggestion"]
        assert s["action"] == action
        assert r.json()["decision"] is None
        choice = "ACCEPT" if action == "close_review" else "REJECT"
        d = client.post(f"/suggestions/{s['id']}/decision",
                        json={"decision": choice, "comment": "ok"},
                        headers=_headers(actor))
        assert d.status_code == 200
        g = client.get(f"/jobs/{job_id}/suggestion", headers=_headers(actor))
        assert g.json()["decision"]["decision"] == choice


def test_analysis_rejected_before_agent(tmp_path):
    path = tmp_path / "before.sqlite3"
    upgrade(path)
    actor = uuid4()
    from pelmeni.job import Job
    now = datetime.now(timezone.utc)
    active = Job(owner_id=actor, start_at=now + timedelta(hours=1),
                 end_at=now + timedelta(hours=2), now=now,
                 room_id=UUID(ROOM), topic="t")
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(active, room_id=ROOM, topic="t")
        uow.commit()
    with _client(path) as client:
        r = client.post(f"/jobs/{active.id}/suggestion", headers=_headers(actor))
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "INVALID_STATE"
        u = client.post(f"/jobs/{uuid4()}/suggestion", headers=_headers(actor))
        assert u.status_code == 404
        assert u.json()["error"]["code"] == "NOT_FOUND"


def test_concurrent_analysis_returns_one_suggestion(tmp_path):
    path = tmp_path / "race.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)
    application = create_app(build_dispatcher(path))

    def post(_):
        with TestClient(application, raise_server_exceptions=False) as c:
            return c.post(f"/jobs/{job_id}/suggestion", headers=_headers(actor))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, range(2)))
    assert all(r.status_code in (200, 201) for r in responses)
    ids = {r.json()["suggestion"]["id"] for r in responses}
    assert len(ids) == 1
    with SqliteUnitOfWork(path) as uow:
        rows = uow._conn.execute(
            "SELECT count(*) FROM job_suggestions WHERE job_id=?", (str(job_id),)
        ).fetchone()[0]
        assert rows == 1


def test_decision_replay_returns_saved(tmp_path):
    path = tmp_path / "replay.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)
    with _client(path) as client:
        s = client.post(f"/jobs/{job_id}/suggestion", headers=_headers(actor)).json()["suggestion"]
        body = {"decision": "ACCEPT", "comment": "ok"}
        first = client.post(f"/suggestions/{s['id']}/decision", json=body, headers=_headers(actor))
        second = client.post(f"/suggestions/{s['id']}/decision", json=body, headers=_headers(actor))
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()


def test_concurrent_opposite_decisions_one_wins(tmp_path):
    path = tmp_path / "opposite.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)
    application = create_app(build_dispatcher(path))
    with TestClient(application, raise_server_exceptions=False) as client:
        s = client.post(f"/jobs/{job_id}/suggestion",
                        headers=_headers(actor)).json()["suggestion"]

    def decide(choice):
        with TestClient(application, raise_server_exceptions=False) as c:
            return c.post(f"/suggestions/{s['id']}/decision",
                          json={"decision": choice, "comment": choice},
                          headers=_headers(actor))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(decide, ["ACCEPT", "REJECT"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    conflict = [r for r in responses if r.status_code == 409][0]
    assert conflict.json()["error"]["code"] == "DECISION_CONFLICT"
    with _client(path) as client:
        g = client.get(f"/jobs/{job_id}/suggestion", headers=_headers(actor))
        assert g.json()["decision"]["decision"] in ("ACCEPT", "REJECT")


def test_analysis_and_decision_do_not_change_job_or_sms_counter(tmp_path):
    path = tmp_path / "unchanged.sqlite3"
    actor = uuid4()
    job_id = _completed_job(path, actor)
    with SqliteUnitOfWork(path) as uow:
        before_state = uow.jobs.get(job_id).state.value
        before_history = uow._conn.execute("SELECT count(*) FROM booking_history").fetchone()[0]
        before_notifications = uow._conn.execute("SELECT count(*) FROM notifications").fetchone()[0]
    with _client(path) as client:
        s = client.post(f"/jobs/{job_id}/suggestion", headers=_headers(actor)).json()["suggestion"]
        client.post(f"/suggestions/{s['id']}/decision",
                    json={"decision": "ACCEPT", "comment": "ok"},
                    headers=_headers(actor))
    with SqliteUnitOfWork(path) as uow:
        assert uow.jobs.get(job_id).state.value == before_state
        assert uow._conn.execute("SELECT count(*) FROM booking_history").fetchone()[0] == before_history
        assert uow._conn.execute("SELECT count(*) FROM notifications").fetchone()[0] == before_notifications