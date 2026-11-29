"""Н40–Н49: HTTP + настоящая SQLite, без изменения рабочего API.

Проверки относятся к текущему /jobs, а не к проектному /bookings.
Ожидаемый провал Н40 явно фиксирует отсутствие аутентификации.
"""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.main import build_dispatcher
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext
from pelmeni.tools import RetryNotificationTool
from storage.jobs import SqliteJobRepository

ROOM = "00000000-0000-0000-0000-0000000000aa"


def payload():
    start = datetime.now(timezone.utc) + timedelta(days=7)
    return dict(room_id=ROOM, start_at=start.isoformat(),
                end_at=(start + timedelta(hours=1)).isoformat(), topic="Проверка Н40–Н49")


def counts(path):
    with sqlite3.connect(path) as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("bookings", "booking_history", "idempotency_keys"))


def assert_error(response, status, code, field=None):
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"] and isinstance(error["details"], list)
    assert error["correlation_id"]
    if field:
        assert field in [detail["field"] for detail in error["details"]]


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "violations.sqlite3"
    app = create_app(build_dispatcher(path))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, path, {"X-Actor-Id": str(uuid4())}, payload()


@pytest.mark.parametrize("suffix", ["", "/result"])
def test_h40_other_actor_cannot_read(service, suffix):
    client, path, headers, body = service
    created = client.post("/jobs", json=body, headers=headers)
    assert created.status_code == 201
    url = f"/jobs/{created.json()['id']}{suffix}"
    assert client.get(url, headers=headers).status_code == 200
    assert_error(client.get(url, headers={"X-Actor-Id": str(uuid4())}), 404, "NOT_FOUND")
    assert counts(path) == (1, 1, 0)


@pytest.mark.xfail(strict=True, reason="Н40 открыт: X-Actor-Id не подтверждается аутентификацией")
def test_h40_spoofed_actor_must_not_grant_access(service):
    client, _, headers, body = service
    created = client.post("/jobs", json=body, headers=headers)
    assert created.status_code == 201
    # Другая сессия без учётных данных, только скопированный идентификатор владельца.
    with TestClient(client.app) as attacker:
        response = attacker.get(f"/jobs/{created.json()['id']}", headers=headers)
    assert response.status_code in (401, 403, 404), response.text


@pytest.mark.parametrize("field,value", [("state", "CONFIRMED"), ("status", "COMPLETED"),
                                         ("owner_id", str(uuid4())), ("price", 0),
                                         ("is_admin", True)])
def test_h41_cannot_inject_server_fields(service, field, value):
    client, path, headers, body = service
    assert_error(client.post("/jobs", json={**body, field: value}, headers=headers),
                 422, "INVALID_PARAMETERS", f"body.{field}")
    assert counts(path) == (0, 0, 0)


def test_h41_patch_cannot_change_state(service):
    client, _, headers, body = service
    created = client.post("/jobs", json=body, headers=headers)
    assert created.status_code == 201
    url = f"/jobs/{created.json()['id']}"
    assert_error(client.patch(url, json={"state": "CONFIRMED"}, headers=headers),
                 405, "METHOD_NOT_ALLOWED")
    assert client.get(url, headers=headers).json() == created.json()


def test_h43_list_is_not_exposed(service):
    client, _, _, _ = service
    assert_error(client.get("/jobs?limit=1001"), 405, "METHOD_NOT_ALLOWED")
    assert_error(client.get("/rooms?limit=1001"), 404, "NOT_FOUND")


def test_h44_retry_is_not_exposed(service):
    client, _, headers, _ = service
    assert_error(client.post(f"/notifications/{uuid4()}/retry", headers=headers),
                 404, "NOT_FOUND")


def test_h44_core_rejects_non_admin_before_external_effect():
    repository, notifier = Mock(), Mock()
    tool = RetryNotificationTool(repository, notifier)
    with pytest.raises(ToolError) as caught:
        tool.execute({"id": uuid4()}, ToolContext(uuid4(), False, uuid4()))
    assert caught.value.code == "FORBIDDEN"
    repository.get.assert_not_called()
    notifier.send.assert_not_called()
    repository.record_attempt.assert_not_called()


@pytest.mark.parametrize("case,code,field", [
    ("zero", "INVALID_INTERVAL", "end_at"),
    ("negative", "INVALID_INTERVAL", "end_at"),
    ("past", "START_IN_PAST", "start_at"),
    ("empty_topic", "INVALID_PARAMETERS", "topic"),
    ("no_timezone", "INVALID_PARAMETERS", "start_at"),
])
def test_h45_invalid_values_leave_no_booking(service, case, code, field):
    client, path, headers, body = service
    start = datetime.fromisoformat(body["start_at"])
    if case == "zero": body["end_at"] = body["start_at"]
    if case == "negative": body["end_at"] = (start - timedelta(minutes=1)).isoformat()
    if case == "past":
        start = datetime.now(timezone.utc) - timedelta(days=1)
        body.update(start_at=start.isoformat(), end_at=(start + timedelta(hours=1)).isoformat())
    if case == "empty_topic": body["topic"] = "  "
    if case == "no_timezone": body["start_at"] = start.replace(tzinfo=None).isoformat()
    assert_error(client.post("/jobs", json=body, headers=headers), 422, code, field)
    assert counts(path) == (0, 0, 0)


def test_h46_history_failure_rolls_back_and_same_key_can_retry(service, monkeypatch):
    client, path, headers, body = service
    headers = {**headers, "Idempotency-Key": "h46"}
    def fail(*args, **kwargs):
        raise RuntimeError("SELECT secret FROM /private/db.sqlite3; Traceback")
    with monkeypatch.context() as patch:
        patch.setattr(SqliteJobRepository, "_history", fail)
        response = client.post("/jobs", json=body, headers=headers)
    assert_error(response, 500, "INTERNAL_ERROR")
    for secret in ("SELECT", "secret", "/private", "Traceback"):
        assert secret not in response.text
    assert counts(path) == (0, 0, 0)
    assert client.post("/jobs", json=body, headers=headers).status_code == 201
    assert counts(path) == (1, 1, 1)


def test_h47_double_click_without_key_is_booking_conflict(service):
    client, path, headers, body = service
    first = client.post("/jobs", json=body, headers=headers)
    assert first.status_code == 201
    assert_error(client.post("/jobs", json=body, headers=headers), 409, "BOOKING_CONFLICT")
    assert counts(path) == (1, 1, 0)


def test_h47_concurrent_http_requests_share_one_booking(service):
    client, path, headers, body = service
    headers = {**headers, "Idempotency-Key": "h47"}
    def post(_):
        with TestClient(client.app, raise_server_exceptions=False) as caller:
            return caller.post("/jobs", json=body, headers=headers)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, range(2)))
    assert sorted(r.status_code for r in responses) == [200, 201]
    assert responses[0].json() == responses[1].json()
    assert counts(path) == (1, 1, 1)


def test_h48_replay_after_restart_does_not_repeat_history(service):
    client, path, headers, body = service
    headers = {**headers, "Idempotency-Key": "h48"}
    first = client.post("/jobs", json=body, headers=headers)
    assert first.status_code == 201
    with TestClient(create_app(build_dispatcher(path))) as restarted:
        for _ in range(2):
            repeated = restarted.post("/jobs", json=body, headers=headers)
            assert repeated.status_code == 200
            assert repeated.json() == first.json()
    assert counts(path) == (1, 1, 1)


def test_h49_changed_body_is_rejected_original_response_survives(service):
    client, path, headers, body = service
    headers = {**headers, "Idempotency-Key": "h49"}
    first = client.post("/jobs", json=body, headers=headers)
    assert first.status_code == 201
    with TestClient(create_app(build_dispatcher(path))) as restarted:
        assert_error(restarted.post("/jobs", json={**body, "topic": "Другая встреча"},
                                    headers=headers), 409, "IDEMPOTENCY_KEY_REUSED")
        replay = restarted.post("/jobs", json=body, headers=headers)
        assert replay.status_code == 200
        assert replay.json() == first.json()
    assert counts(path) == (1, 1, 1)
