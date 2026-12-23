"""Тонкий HTTP-слой над Dispatcher. Правил переходов здесь нет."""
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException

from api.health import ReadinessCheck, router as health_router
from pelmeni.dispatcher import Dispatcher, ErrorDetail as DomainDetail, ToolError
from pelmeni.events import event
from pelmeni.job import JobState  # Импортируем статусы из вашего домена
from pelmeni.tool import ToolContext


router = APIRouter()

# Заполняется при сборке приложения (см. api/main.py)
dispatcher: Dispatcher | None = None


class CreateBookingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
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
    result: Job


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
    "SUGGESTION_NOT_FOUND": 404,
    "DECISION_NOT_FOUND": 404,
    "JOB_NOT_FINISHED": 409,
    "DECISION_CONFLICT": 409,
    "SUGGESTION_REQUIRED": 409,
    "EMPTY_COMMENT": 422,
    "INVALID_DECISION": 422,
    "INVALID_ADVICE": 502,
    "ADVISOR_TIMEOUT": 504,
}


def _error_response(request: Request, exc: ToolError, status: int) -> JSONResponse:
    if status >= 500 and exc.code not in ("INVALID_ADVICE", "ADVISOR_TIMEOUT"):
        exc = ToolError("INTERNAL_ERROR", "Внутренняя ошибка сервиса.",
                        correlation_id=request.state.correlation_id)
    request.state.error_code = exc.code
    return JSONResponse(status_code=status, content={"error": {
        "code": exc.code, "message": exc.message,
        "details": [{"field": d.field, "code": d.code, "message": d.message}
                    for d in exc.details],
        "conflicting_booking_id": str(exc.conflicting_booking_id)
        if exc.conflicting_booking_id else None,
        "correlation_id": str(request.state.correlation_id),
    }})


def _context(request: Request) -> ToolContext:
    raw = request.headers.get("X-Actor-Id")
    try:
        actor = UUID(raw) if raw is not None else uuid4()
    except ValueError:
        raise ToolError("INVALID_PARAMETERS", "Некорректный X-Actor-Id.",
                        [DomainDetail("header.X-Actor-Id", "INVALID_PARAMETERS", "Нужен UUID.")]) from None
    return ToolContext(actor_id=actor, is_admin=False, correlation_id=request.state.correlation_id)


def _dispatch(request: Request, operation, data, ctx, **kwargs):
    runner = getattr(request.app.state, "dispatcher", None) or dispatcher
    request.state.operation = operation
    request.state.job_id = data.get("id") or data.get("job_id")
    if runner is None:
        raise ToolError("INTERNAL_ERROR", "Dispatcher не настроен.")
    return runner.dispatch(operation, data, ctx, **kwargs)


async def tool_error_handler(request: Request, exc: ToolError):
    return _error_response(request, exc, _STATUS.get(exc.code, 500))


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    malformed = any(e["type"] == "json_invalid" for e in exc.errors())
    code = "BAD_REQUEST" if malformed else "INVALID_PARAMETERS"
    details = [DomainDetail(".".join(str(loc) for loc in e["loc"]), code,
                           "Некорректное значение поля.") for e in exc.errors()]
    return _error_response(request, ToolError(code, "Некорректные параметры запроса.", details),
                           400 if malformed else 422)


async def http_error_handler(request: Request, exc: HTTPException):
    codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}
    response = _error_response(request, ToolError(codes.get(exc.status_code, "HTTP_ERROR"),
                                         "HTTP-запрос отклонён."), exc.status_code)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def internal_error_handler(request: Request, exc: Exception):
    return _error_response(request, ToolError("INTERNAL_ERROR", "Внутренняя ошибка сервиса."), 500)


ERROR_RESPONSES = {status: {"model": Error} for status in (400, 403, 404, 405, 409, 422, 500)}


@router.post("/jobs", response_model=Job, status_code=201,
          responses={**ERROR_RESPONSES, 200: {"model": Job}})
async def create_job(
        payload: CreateBookingRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    ctx = _context(request)
    req_data = payload.model_dump()

    if idempotency_key is not None and not idempotency_key.strip():
        raise ToolError("INVALID_PARAMETERS", "Нужен непустой ключ.",
                        [DomainDetail("header.Idempotency-Key", "INVALID_PARAMETERS", "Пустой ключ.")])
    result = _dispatch(request, "create_booking", req_data, ctx,
                                 idempotency_key=idempotency_key)

    booking = Job.model_validate(result.data)
    request.state.job_id = booking.id
    status = 200 if result.replayed else 201
    return JSONResponse(status_code=status, content=booking.model_dump(mode="json"))


@router.get("/jobs/{job_id}", response_model=Job,
         responses=ERROR_RESPONSES)
async def get_job(job_id: UUID, request: Request):
    ctx = _context(request)
    return _dispatch(request, "get_own_booking", {"id": job_id}, ctx).data


@router.get("/jobs/{job_id}/result", response_model=JobResult,
         responses=ERROR_RESPONSES)
async def get_job_result(job_id: UUID, request: Request):
    ctx = _context(request)
    item = _dispatch(request, "get_own_booking", {"id": job_id}, ctx).data
    return {"job": item, "result": item}
    
class SuggestionOut(BaseModel):
    id: UUID
    job_id: UUID
    attempt: int
    action: str
    reason: str
    evidence: list[dict]
    confidence: float
    status: str
    created_at: datetime

class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str
    comment: str

class DecisionOut(BaseModel):
    id: UUID
    suggestion_id: UUID
    job_id: Optional[UUID] = None
    decision: str
    comment: str
    decided_at: datetime
    correlation_id: Optional[UUID] = None

class SuggestionWithDecision(BaseModel):
    suggestion: SuggestionOut
    decision: Optional[DecisionOut] = None


@router.post("/jobs/{job_id}/suggestion", response_model=SuggestionWithDecision,
             responses=ERROR_RESPONSES)
async def request_suggestion(job_id: UUID, request: Request):
    ctx = _context(request)
    request.state.job_id = job_id
    result = _dispatch(request, "request_suggestion", {"job_id": job_id}, ctx)
    return result.data


@router.get("/jobs/{job_id}/suggestion", response_model=SuggestionWithDecision,
            responses=ERROR_RESPONSES)
async def read_suggestion(job_id: UUID, request: Request):
    """Прочитать предложение и (если есть) решение по ID задания."""
    ctx = _context(request)
    result = _dispatch(request, "get_suggestion", {"job_id": job_id}, ctx)
    return result.data


@router.post("/suggestions/{suggestion_id}/decision", response_model=DecisionOut,
             responses=ERROR_RESPONSES)
async def decide(suggestion_id: UUID, payload: DecisionIn, request: Request):
    ctx = _context(request)
    request.state.suggestion_id = suggestion_id
    result = _dispatch(
        request, "decide_suggestion",
        {"suggestion_id": suggestion_id,
         "decision": payload.decision,
         "comment": payload.comment},
        ctx,
    )
    request.state.job_id = result.data.get("job_id")
    return result.data


def create_app(runner: Dispatcher | None = None, *,
               readiness_check: ReadinessCheck | None = None) -> FastAPI:
    """Отдельный экземпляр приложения и зависимостей для каждого запуска."""
    application = FastAPI(title="RoomBook API", version="1.0.0")
    application.state.readiness_check = readiness_check
    if runner is not None:
        application.state.dispatcher = runner

    @application.middleware("http")
    async def trace_request(request: Request, call_next):
        # До разбора тела и заголовков, в том числе для 404, 405 и 422.
        request.state.correlation_id = uuid4()
        try:
            response = await call_next(request)
        except Exception as exc:
            response = await internal_error_handler(request, exc)
        cid = request.state.correlation_id
        response.headers["X-Correlation-ID"] = str(cid)
        event("http.finished", getattr(request.state, "operation", "http"), cid,
              job_id=getattr(request.state, "job_id", None),
              suggestion_id=getattr(request.state, "suggestion_id", None),
              outcome="failed" if response.status_code >= 400 else "success",
              error_code=getattr(request.state, "error_code", None),
              status=response.status_code)
        return response

    application.add_exception_handler(ToolError, tool_error_handler)
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    application.add_exception_handler(HTTPException, http_error_handler)
    application.add_exception_handler(Exception, internal_error_handler)
    application.include_router(router)
    application.include_router(health_router)
    return application


app = create_app()
