"""Тонкий HTTP-слой над Dispatcher. Правил переходов здесь нет."""
import uuid
from datetime import datetime
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

from pelmeni.dispatcher import Dispatcher, ToolError
from pelmeni.job import JobState  # Импортируем статусы из вашего домена
from pelmeni.tool import ToolContext


app = FastAPI(title="RoomBook API", version="1.0.0")

# Заполняется при сборке приложения (см. api/main.py)
dispatcher: Dispatcher | None = None


class CreateBookingRequest(BaseModel):
    room_id: UUID
    start_at: datetime
    end_at: datetime
    topic: str


class Job(BaseModel):
    """Схема ответа API, соответствующая доменному классу Job."""
    id: UUID
    state: JobState
    start_at: datetime
    end_at: datetime
    room_id: Optional[UUID] = None


class JobResult(BaseModel):
    job: Job
    result: dict[str, Any]


class ErrorDetail(BaseModel):
    field: Optional[str] = None
    code: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail]
    conflicting_booking_id: Optional[UUID] = None
    correlation_id: Optional[UUID] = None


class Error(BaseModel):
    error: ErrorBody


_STATUS = {
    "INVALID_PARAMETERS": 422,
    "INVALID_INTERVAL": 422,
    "START_IN_PAST": 422,
    "UNKNOWN_OPERATION": 422,
    "BOOKING_CONFLICT": 409,
    "ROOM_UNAVAILABLE": 409,
    "INVALID_STATE": 409,
    "ALREADY_CANCELLED": 409,
    "MEETING_STARTED": 409,
    "CONFIRMATION_EXPIRED": 409,
    "IDEMPOTENCY_KEY_REUSED": 409,
    "REQUEST_IN_PROGRESS": 409,
    "NOT_FOUND": 404,
    "FORBIDDEN": 403,
    "INTERNAL_ERROR": 500,
}


def _error_response(exc: ToolError, status: int) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {
        "code": exc.code,
        "message": exc.message,
        "details": [{"field": d.field, "code": d.code, "message": d.message}
                    for d in exc.details],
        "conflicting_booking_id": str(exc.conflicting_booking_id)
        if exc.conflicting_booking_id else None,
        "correlation_id": str(exc.correlation_id) if exc.correlation_id else None,
    }})


def _context(request: Request) -> ToolContext:
    raw = request.headers.get("X-Actor-Id")
    actor = UUID(raw) if raw else uuid4()
    return ToolContext(actor_id=actor, is_admin=False,
                       correlation_id=uuid4())


@app.exception_handler(ToolError)
async def tool_error_handler(request: Request, exc: ToolError):
    return _error_response(exc, _STATUS.get(exc.code, 500))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Приводим ошибки валидации Pydantic к единому формату {"error": {...}}."""
    # Берем первую ошибку для details
    first_error = exc.errors()[0]
    field = ".".join(str(loc) for loc in first_error["loc"])

    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "INVALID_PARAMETERS",
                "message": "Некорректные параметры запроса.",
                "details": [
                    {
                        "field": field,
                        "code": "INVALID_PARAMETERS",
                        "message": first_error["msg"]
                    }
                ],
                "correlation_id": str(uuid.uuid4()),
            }
        }
    )


@app.post("/jobs", response_model=Job, status_code=201,
          responses={200: {"model": Job}, 409: {"model": Error}, 422: {"model": Error}})
async def create_job(
        payload: CreateBookingRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    ctx = _context(request)
    # Превращаем Pydantic-модель в обычный dict для Dispatcher
    # Используем mode="json", чтобы UUID и datetime стали строками
    req_data = payload.model_dump()

    result = dispatcher.dispatch("create_booking", req_data, ctx,
                                 idempotency_key=idempotency_key)

    status = 200 if result.replayed else 201
    return JSONResponse(status_code=status, content=result.data)


@app.get("/jobs/{job_id}", response_model=Job,
         responses={404: {"model": Error}, 422: {"model": Error}})
async def get_job(job_id: UUID, request: Request):
    ctx = _context(request)
    result = dispatcher.dispatch("list_own_bookings", {}, ctx)
    for item in result.data["items"]:
        if item["id"] == str(job_id):
            return item
    raise ToolError("NOT_FOUND", "Бронь не найдена.",
                    details=[], correlation_id=ctx.correlation_id)


@app.get("/jobs/{job_id}/result", response_model=JobResult,
         responses={404: {"model": Error}, 409: {"model": Error}, 422: {"model": Error}})
async def get_job_result(job_id: UUID, request: Request):
    ctx = _context(request)
    result = dispatcher.dispatch("list_own_bookings", {}, ctx)
    for item in result.data["items"]:
        if item["id"] == str(job_id):
            return {"job": item, "result": item}
    raise ToolError("NOT_FOUND", "Бронь не найдена.",
                    details=[], correlation_id=ctx.correlation_id)