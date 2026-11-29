"""Тесты HTTP-слоя.

Что покрывают:
- обычный путь через API: создать Job → состояние → результат;
- единый формат ошибок (включая ошибки валидации Pydantic) и статусы;
- маппинг ToolError из ядра в HTTP-ответ;
- проброс Idempotency-Key без store (заголовок не ломает запрос);
- безопасность: нельзя прочитать чужую бронь по ID (IDOR);
- сверка контракта: OpenAPI из кода совпадает с api/openapi.yaml.
"""

import uuid
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from api.app import app
import api.app as app_module
from api.main import build_dispatcher
from pelmeni.dispatcher import ToolError


@pytest.fixture(autouse=True)
def reset_dispatcher():
    """Пересобираем dispatcher перед каждым тестом.

    Это очищает in-memory репозиторий, чтобы брони из одного теста
    не вызывали конфликт (409) в другом.
    """
    app_module.dispatcher = build_dispatcher()
    yield


@pytest.fixture
def client():
    """Тестовый клиент для синхронных запросов к FastAPI."""
    return TestClient(app)


@pytest.fixture
def room_id():
    """Возвращает ID существующей комнаты для тестов.
    В in-memory RoomRepository комнат нет, поэтому мы добавляем одну
    для теста, чтобы не падать с NOT_FOUND в happy path.
    """
    if app_module.dispatcher and app_module.dispatcher._registry:
        create_tool = app_module.dispatcher._registry.get("create_booking")
        if hasattr(create_tool, "_rooms"):
            rooms_repo = create_tool._rooms
            rid = uuid.uuid4()
            rooms_repo._rooms[rid] = type("R", (), {
                "id": rid, "capacity": 8, "equipment": (), "is_available": True,
            })()
            return rid
    return uuid.uuid4()


def _valid_body(room_id: uuid.UUID) -> dict:
    """Возвращает корректное тело запроса для создания брони."""
    return {
        "room_id": str(room_id),
        "start_at": "2026-12-01T10:00:00+00:00",
        "end_at": "2026-12-01T11:00:00+00:00",
        "topic": "Встреча",
    }


def test_create_job_returns_201(client, room_id):
    """Обычный путь: POST /jobs с валидным телом создаёт Job.
    Ожидаем статус 201 Created, состояние PENDING_CONFIRMATION
    и наличие id в ответе, чтобы клиент мог дальше опрашивать статус.
    """
    headers = {"X-Actor-Id": str(uuid.uuid4())}
    resp = client.post("/jobs", json=_valid_body(room_id), headers=headers)

    assert resp.status_code == 201
    body = resp.json()
    assert body["state"] == "PENDING_CONFIRMATION"
    assert body["id"]


def test_get_job_state_and_result(client, room_id):
    """Обычный путь: GET /jobs/{id} и GET /jobs/{id}/result.
    После создания Job клиент запрашивает состояние, получает 200
    и те же данные. Затем запрашивает результат — получает структуру
    с полями job и result.
    """
    user_id = str(uuid.uuid4())
    headers = {"X-Actor-Id": user_id}

    job_response = client.post("/jobs", json=_valid_body(room_id), headers=headers)
    assert job_response.status_code == 201
    job = job_response.json()

    state = client.get(f"/jobs/{job['id']}", headers=headers)
    assert state.status_code == 200
    assert state.json()["id"] == job["id"]
    assert state.json()["state"] == job["state"]

    result = client.get(f"/jobs/{job['id']}/result", headers=headers)
    assert result.status_code == 200
    assert result.json()["job"]["id"] == job["id"]


@pytest.mark.parametrize(
    "method, url, json_body, expected_status, expected_code",
    [
        # нет обязательного room_id (Pydantic блокирует до вызова Tool)
        ("post", "/jobs", {
            "start_at": "2026-12-01T10:00:00+00:00",
            "end_at": "2026-12-01T11:00:00+00:00",
            "topic": "x"
        }, 422, "INVALID_PARAMETERS"),
        # несуществующий UUID → 404 NOT_FOUND
        ("get", "/jobs/00000000-0000-0000-0000-000000000000", None,
         404, "NOT_FOUND"),
        # невалидный UUID в пути → 422 INVALID_PARAMETERS
        ("get", "/jobs/not-a-uuid", None, 422, "INVALID_PARAMETERS"),
    ],
)
def test_error_format_and_statuses(
        client, method, url, json_body, expected_status, expected_code
):
    """Единый формат ошибок для разных типов сбоев.
    Проверяем, что при любом сбое (включая ошибки валидации Pydantic)
    API возвращает {"error": {...}} с обязательными полями и статус.
    """
    request_kwargs = {"json": json_body} if json_body is not None else {}
    resp = getattr(client, method)(url, **request_kwargs)
    assert resp.status_code == expected_status

    body = resp.json()
    assert "error" in body, f"Ожидался единый формат ошибки, получено: {body}"

    err = body["error"]
    assert set(err) >= {"code", "message", "details", "correlation_id"}
    assert err["code"] == expected_code
    assert isinstance(err["details"], list)
    assert err["correlation_id"]


def test_tool_error_maps_to_http(client, monkeypatch):
    """Ошибка ядра ToolError превращается в корректный HTTP-ответ.

    Если Tool или Dispatcher бросают ToolError("INVALID_STATE"),
    HTTP-слой не отдаёт 500, а транслирует доменный код в 409.
    """

    def boom(*args, **kwargs):
        raise ToolError(
            code="INVALID_STATE",
            message="Операция невозможна.",
            details=[],
            correlation_id=uuid.uuid4(),
        )

    monkeypatch.setattr("api.app.dispatcher.dispatch", boom)

    resp = client.post("/jobs", json={
        "room_id": str(uuid.uuid4()),
        "start_at": "2026-12-01T10:00:00+00:00",
        "end_at": "2026-12-01T11:00:00+00:00",
        "topic": "x",
    })
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "INVALID_STATE"


def test_idempotency_header_is_passed_through(client, room_id):
    """Заголовок Idempotency-Key не ломает запрос.
    Проверяем только, что наличие заголовка не вызывает 500 или 422.
    """
    resp = client.post(
        "/jobs",
        json=_valid_body(room_id),
        headers={
            "Idempotency-Key": "test-key-123",
            "X-Actor-Id": str(uuid.uuid4())
        }
    )
    assert resp.status_code == 201


def test_cannot_read_foreign_job(client, room_id):
    """Безопасность: нельзя прочитать чужую бронь по ID (IDOR).
    Создаем бронь от имени user_a. Затем пытаемся прочитать её
    от имени user_b. Сервис должен вернуть 404 (неотличимо от
    несуществующей брони), чтобы не раскрывать факт её существования.
    """
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())

    job = client.post(
        "/jobs",
        json=_valid_body(room_id),
        headers={"X-Actor-Id": user_a}
    ).json()

    resp = client.get(f"/jobs/{job['id']}", headers={"X-Actor-Id": user_b})

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"



def test_openapi_matches_file():
    """OpenAPI, сгенерированный FastAPI, совпадает с api/openapi.yaml.
    Контракт из практики 2 должен быть зафиксирован в YAML и совпадать
    с кодом (пункт 1 задания).
    """
    API_DIR = Path(__file__).resolve().parent.parent / "api"
    spec_path = API_DIR / "openapi.yaml"
    assert spec_path.exists(), f"Нет файла контракта: {spec_path}"

    with spec_path.open(encoding="utf-8") as f:
        file_spec = yaml.safe_load(f)
    code_spec = app.openapi()

    assert set(code_spec["paths"]) == set(file_spec["paths"])
    for path, methods in file_spec["paths"].items():
        for method in methods:
            assert method in code_spec["paths"][path], f"{method} {path}"

    for schema in ("Job", "JobResult", "Error", "ErrorDetail",
                   "CreateBookingRequest", "JobState"):
        assert schema in code_spec["components"]["schemas"]