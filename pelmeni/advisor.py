"""8.3: минимальный контекст и проверяемый совет за контрактом Tool.

Хранение/HTTP подключает владелец 8.4. Только результат этого Tool допускается
к сохранению; сырые ответы mock не являются предложениями оператора.
"""
from concurrent.futures import Future, TimeoutError
import math
from threading import BoundedSemaphore, Thread
from types import MappingProxyType
from typing import Any, Mapping, Protocol
from uuid import UUID

from .dispatcher import ErrorDetail, ToolError
from .job import Job, JobState
from .tool import Tool, ToolContext, ToolResult

ACTIONS = {"CANCELLED": "check_rebooking_need", "COMPLETED": "close_review"}


class BookingReader(Protocol):
    def get(self, job_id: UUID) -> Job | None: ...


def _error(code: str, context: ToolContext, field: str | None = None) -> ToolError:
    messages = {"INVALID_ADVICE": "Агент вернул недопустимый совет.",
                "ADVISOR_TIMEOUT": "Истекло время ожидания агента.",
                "INTERNAL_ERROR": "Не удалось выполнить анализ.",
                "NOT_FOUND": "Бронь не найдена.",
                "INVALID_STATE": "Анализ доступен только для завершённой брони.",
                "INVALID_PARAMETERS": "Нужен только UUID брони в поле id."}
    return ToolError(code, messages[code], [ErrorDetail(field, code, messages[code])],
                     correlation_id=context.correlation_id)


def build_advisor_context(job: Job | None, context: ToolContext) -> dict[str, str]:
    """Allowlist: создаём новый снимок, не копируем объект Job/запрос/заголовки."""
    if job is None or job.owner_id != context.actor_id:
        raise _error("NOT_FOUND", context, "id")
    if job.state not in (JobState.CANCELLED, JobState.COMPLETED):
        raise _error("INVALID_STATE", context, "state")
    return {"state": job.state.value}


def validate_advice(data: Any, inputs: Mapping[str, str], context: ToolContext) -> dict:
    """Закрытая JSON-схема и сравнение каждого факта по типу и значению."""
    def invalid(field):
        raise _error("INVALID_ADVICE", context, field)

    if type(data) is not dict or set(data) != {"action", "reason", "evidence", "confidence"}:
        invalid(None)
    action, reason, facts, confidence = (data[k] for k in ("action", "reason", "evidence", "confidence"))
    if type(action) is not str or action != ACTIONS.get(inputs.get("state")):
        invalid("action")
    if type(reason) is not str or not reason.strip():
        invalid("reason")
    if (type(confidence) not in (int, float) or not 0 <= confidence <= 1
            or not math.isfinite(confidence)):
        invalid("confidence")
    if type(facts) is not list or not facts:
        invalid("evidence")
    checked = []
    for fact in facts:
        if type(fact) is not dict or set(fact) != {"field", "value"}:
            invalid("evidence")
        field, value = fact["field"], fact["value"]
        if type(field) is not str or field not in inputs:
            invalid("evidence.field")
        if type(value) is not type(inputs[field]) or value != inputs[field]:
            invalid("evidence.value")
        checked.append({"field": field, "value": value})
    return {"action": action, "reason": reason, "evidence": checked, "confidence": confidence}


class AdviseBookingTool:
    """Доверенный адаптер над mock Tool. Не пишет БД и не меняет бронь.

    Один экземпляр на процесс: максимум один выполняющийся вызов mock.
    После timeout поздний ответ не проверяется/не выдаётся для сохранения.
    Python-поток нельзя принудительно остановить: до его окончания новые
    вызовы отклоняются ADVISOR_TIMEOUT без очереди и без новых потоков.
    """
    def __init__(self, jobs: BookingReader, agent: Tool, *, timeout: float = 1.0):
        if type(timeout) not in (int, float) or not 0 < timeout <= 60:
            raise ValueError("timeout must be a finite number in (0, 60]")
        self._jobs, self._agent, self._timeout = jobs, agent, timeout
        self._busy = BoundedSemaphore(1)

    def execute(self, request: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if set(request) != {"id"} or not isinstance(request["id"], UUID):
            raise _error("INVALID_PARAMETERS", context, "id")
        inputs = build_advisor_context(self._jobs.get(request["id"]), context)
        if not self._busy.acquire(blocking=False):
            raise _error("ADVISOR_TIMEOUT", context)
        future = Future()

        def invoke():
            try:
                # Нельзя изменить исходный снимок и затем подменить эталон.
                result = self._agent.execute(MappingProxyType(inputs.copy()), context)
            except Exception as exc:
                self._busy.release()
                future.set_exception(exc)
            else:
                self._busy.release()
                future.set_result(result)

        worker = Thread(target=invoke, daemon=True)
        try:
            worker.start()
        except Exception:
            self._busy.release()
            raise _error("INTERNAL_ERROR", context) from None
        try:
            result = future.result(timeout=self._timeout)
        except TimeoutError:
            raise _error("ADVISOR_TIMEOUT", context) from None
        except Exception:
            raise _error("INTERNAL_ERROR", context) from None
        if not isinstance(result, ToolResult):
            raise _error("INVALID_ADVICE", context)
        return ToolResult(validate_advice(result.data, inputs, context))
