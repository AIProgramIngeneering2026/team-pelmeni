"""Проверки пункта 8.4: хранение решения оператора, идемпотентность, конфликт."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from storage.db import SqliteUnitOfWork
from storage.migrations import upgrade
from pelmeni.job import Job
from pelmeni.suggestion import Suggestion
from storage.suggestions import SuggestionRepository

ROOM = "00000000-0000-0000-0000-0000000000aa"


def _client(tmp_path):
    path = tmp_path / "decision.sqlite3"
    return path, TestClient(create_app(build_dispatcher(path)), raise_server_exceptions=False)


def _make_completed_job(path, actor):
    now = datetime.now(timezone.utc)
    job = Job(owner_id=actor, start_at=now + timedelta(hours=1),
              end_at=now + timedelta(hours=2), now=now,
              room_id=__import__("uuid").UUID(ROOM), topic="t")
    job.confirm(actor_id=actor, now=now)
    job.complete(now=job.end_at)
    with SqliteUnitOfWork(path) as uow:
        uow.jobs.add(job, room_id=ROOM, topic="t")
        uow.commit()
    return job.id


def _insert_suggestion(path, job_id):
    now = datetime.now(timezone.utc)
    s = Suggestion.create(
        job_id=job_id, attempt=1, action="manual_review",
        reason="Нужно проверить вручную",
        evidence=[{"field": "state", "value": "COMPLETED"}],
        confidence=0.7, now=now,
    )
    with SqliteUnitOfWork(path) as uow:
        uow.suggestions.add(s)
        uow.commit()
    return s.id


def test_decision_requires_suggestion(tmp_path):
    path, client = _client(tmp_path)
    actor = uuid4()
    job_id = _make_completed_job(path, actor)
    r = client.post(f"/jobs/{job_id}/suggestion", headers={"X-Actor-Id": str(actor)})
    # suggestion ещё не создано (8.4)
    r = client.post("/suggestions/%s/decision" % uuid4(),
                    json={"decision": "ACCEPT", "comment": "ok"},
                    headers={"X-Actor-Id": str(actor)})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SUGGESTION_NOT_FOUND"


def test_decision_first_is_final_and_idempotent(tmp_path):
    path, client = _client(tmp_path)
    actor = uuid4()
    job_id = _make_completed_job(path, actor)
    sid = _insert_suggestion(path, job_id)

    body = {"decision": "ACCEPT", "comment": "Сверю с журналом провайдера"}
    r1 = client.post(f"/suggestions/{sid}/decision", json=body,
                     headers={"X-Actor-Id": str(actor)})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["decision"] == "ACCEPT"
    assert d1["comment"] == body["comment"]

    # повтор с тем же выбором и комментарием — те же данные
    r2 = client.post(f"/suggestions/{sid}/decision", json=body,
                     headers={"X-Actor-Id": str(actor)})
    assert r2.status_code == 200
    assert r2.json() == d1

    # изменение выбора — конфликт
    r3 = client.post(f"/suggestions/{sid}/decision",
                     json={"decision": "REJECT", "comment": "Передумал"},
                     headers={"X-Actor-Id": str(actor)})
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "DECISION_CONFLICT"

    # изменение комментария — тоже конфликт
    r4 = client.post(f"/suggestions/{sid}/decision",
                     json={"decision": "ACCEPT", "comment": "Другой комментарий"},
                     headers={"X-Actor-Id": str(actor)})
    assert r4.status_code == 409


def test_comment_must_be_nonempty(tmp_path):
    path, client = _client(tmp_path)
    actor = uuid4()
    job_id = _make_completed_job(path, actor)
    sid = _insert_suggestion(path, job_id)
    for bad in ("", "   "):
        r = client.post(f"/suggestions/{sid}/decision",
                        json={"decision": "ACCEPT", "comment": bad},
                        headers={"X-Actor-Id": str(actor)})
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "EMPTY_COMMENT"


def test_decision_survives_restart(tmp_path):
    path = tmp_path / "restart.sqlite3"
    upgrade(path)
    actor = uuid4()
    job_id = _make_completed_job(path, actor)
    sid = _insert_suggestion(path, job_id)

    with TestClient(create_app(build_dispatcher(path)),
                    raise_server_exceptions=False) as c1:
        r = c1.post(f"/suggestions/{sid}/decision",
                    json={"decision": "REJECT", "comment": "Не согласен"},
                    headers={"X-Actor-Id": str(actor)})
        assert r.status_code == 200
        saved = r.json()

    with TestClient(create_app(build_dispatcher(path)),
                    raise_server_exceptions=False) as c2:
        g = c2.get(f"/jobs/{job_id}/suggestion",
                   headers={"X-Actor-Id": str(actor)})
        assert g.status_code == 200
        data = g.json()
        assert data["suggestion"]["id"] == str(sid)
        assert data["decision"]["decision"] == "REJECT"
        assert data["decision"]["comment"] == "Не согласен"
        assert data["decision"]["decided_at"] == saved["decided_at"]


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_suggestion_repository_works_with_shared_uow_adapter(tmp_path, backend):
    import os
    from uuid import UUID
    from storage.db import make_uow_factory
    if backend == 'postgres':
        target = os.environ.get('ROOMBOOK_TEST_DB_URL')
        if not target:
            pytest.skip('PostgreSQL test database is not configured')
    else:
        target = tmp_path / 'compatible.sqlite3'
    dispatcher = build_dispatcher(target)
    owner = uuid4()
    from pelmeni.tool import ToolContext
    context = ToolContext(owner, False, uuid4())
    now = datetime.now(timezone.utc)
    start = now + timedelta(days=1000, seconds=uuid4().int % 100000000)
    booking = dispatcher.dispatch('create_booking', {
        'room_id': UUID(ROOM), 'start_at': start, 'end_at': start + timedelta(hours=1), 'topic': '8.4 integration'
    }, context).data
    job_id = UUID(booking['id'])
    dispatcher.dispatch('cancel_booking', {'id': job_id}, context)
    factory = make_uow_factory(target)
    with factory() as uow:
        before = uow.jobs.get(job_id)
        # Same action and evidence format returned by the Tool in PR #43.
        suggestion = Suggestion.create(job_id=job_id, attempt=1,
            action='check_rebooking_need', reason='Check whether rebooking is needed',
            evidence=[{'field':'state','value':'CANCELLED'}], confidence=0.9, now=now)
        uow.suggestions.add(suggestion)
        assert uow.suggestions.get_by_job(job_id).action == suggestion.action
        uow.commit()
    fresh = build_dispatcher(target)
    first = fresh.dispatch('decide_suggestion', {'suggestion_id': suggestion.id,
        'decision': 'ACCEPT', 'comment': 'Reviewed'}, context).data
    replay = fresh.dispatch('decide_suggestion', {'suggestion_id': suggestion.id,
        'decision': 'ACCEPT', 'comment': 'Reviewed'}, context).data
    assert replay == first
    with factory() as uow:
        assert uow.jobs.get(job_id).state == before.state
        assert uow.suggestions.get(suggestion.id).status == 'DECIDED'
        assert uow.suggestions.get_decision(suggestion.id).comment == 'Reviewed'


def test_validated_pr43_answer_can_be_saved_without_changing_job(tmp_path):
    advisor_module = pytest.importorskip('pelmeni.advisor')
    mock_module = pytest.importorskip('adapters.mock_advisor')
    from pelmeni.tool import ToolContext
    path = tmp_path / 'advisor-compat.sqlite3'
    build_dispatcher(path)
    owner = uuid4()
    job_id = _make_completed_job(path, owner)
    context = ToolContext(owner, False, uuid4())
    with SqliteUnitOfWork(path) as uow:
        validated = advisor_module.AdviseBookingTool(uow.jobs,
            mock_module.MockAdviseBookingTool()).execute({'id': job_id}, context).data
        suggestion = Suggestion.create(job_id=job_id, attempt=1,
            now=datetime.now(timezone.utc), **validated)
        uow.suggestions.add(suggestion)
        uow.commit()
    with SqliteUnitOfWork(path) as uow:
        assert uow.suggestions.get_by_job(job_id).action == 'close_review'
        assert uow.jobs.get(job_id).state.value == 'COMPLETED'
