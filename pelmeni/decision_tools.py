"""Tool'ы для чтения предложения и записи решения оператора (пункт 8.4)."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from pelmeni.dispatcher import ToolError
from pelmeni.job import JobState
from pelmeni.suggestion import Decision, Suggestion, SuggestionError
from pelmeni.tool import ToolContext, ToolResult

TERMINAL_STATES = {JobState.COMPLETED, JobState.CANCELLED}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class GetSuggestionTool:
    """GET /jobs/{id}/suggestion — читает предложение и решение."""
    def __init__(self, jobs, suggestions):
        self._jobs = jobs
        self._suggestions = suggestions

    def execute(self, request: dict, context: ToolContext) -> ToolResult:
        job_id = UUID(str(request["job_id"]))
        job = self._jobs.get(job_id)
        if job is None or job.owner_id != context.actor_id and not context.is_admin:
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)
        suggestion = self._suggestions.get_by_job(job_id, attempt=1)
        if suggestion is None:
            raise ToolError("SUGGESTION_NOT_FOUND", "Для задания ещё нет предложения.",
                            correlation_id=context.correlation_id)
        decision = self._suggestions.get_decision(suggestion.id)
        return ToolResult(data={
            "suggestion": {
                "id": str(suggestion.id),
                "job_id": str(suggestion.job_id),
                "attempt": suggestion.attempt,
                "action": suggestion.action,
                "reason": suggestion.reason,
                "evidence": [{"field": e.field, "value": e.value}
                             for e in suggestion.evidence],
                "confidence": suggestion.confidence,
                "status": suggestion.status,
                "created_at": suggestion.created_at.isoformat(),
            },
            "decision": None if decision is None else {
                "id": str(decision.id),
                "suggestion_id": str(decision.suggestion_id),
                "decision": decision.decision,
                "comment": decision.comment,
                "decided_at": decision.decided_at.isoformat(),
                "correlation_id": str(decision.correlation_id)
                if decision.correlation_id else None,
            },
        })


class DecideSuggestionTool:
    """POST /suggestions/{id}/decision — первое решение окончательно."""
    def __init__(self, jobs, suggestions):
        self._jobs = jobs
        self._suggestions = suggestions

    def execute(self, request: dict, context: ToolContext) -> ToolResult:
        suggestion_id = UUID(str(request["suggestion_id"]))
        choice = str(request["decision"]).upper()
        comment = request["comment"]

        suggestion = self._suggestions.get(suggestion_id)
        if suggestion is None:
            raise ToolError("SUGGESTION_NOT_FOUND", "Предложение не найдено.",
                            correlation_id=context.correlation_id)

        job = self._jobs.get(suggestion.job_id)
        if job is None:
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)
        if job.owner_id != context.actor_id and not context.is_admin:
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)

        existing = self._suggestions.get_decision(suggestion_id)
        if existing is not None:
            # Идемпотентный повтор с тем же выбором и комментарием
            if existing.decision == choice and existing.comment == comment:
                return ToolResult(data={
                    "id": str(existing.id),
                    "suggestion_id": str(existing.suggestion_id),
                    "decision": existing.decision,
                    "comment": existing.comment,
                    "decided_at": existing.decided_at.isoformat(),
                    "correlation_id": str(existing.correlation_id)
                    if existing.correlation_id else None,
                })
            # Иначе — конфликт: первое решение окончательно
            raise ToolError(
                "DECISION_CONFLICT",
                "Решение уже сохранено; изменение выбора или комментария запрещено.",
                correlation_id=context.correlation_id,
            )

        try:
            decision = Decision.create(
                suggestion_id=suggestion_id,
                decision=choice,
                comment=comment,
                now=_now(),
                correlation_id=context.correlation_id,
            )
        except SuggestionError as exc:
            raise ToolError(exc.code, exc.message,
                            correlation_id=context.correlation_id) from None

        self._suggestions.add_decision(decision)
        self._suggestions.mark_decided(suggestion_id)

        return ToolResult(data={
            "id": str(decision.id),
            "suggestion_id": str(decision.suggestion_id),
            "decision": decision.decision,
            "comment": decision.comment,
            "decided_at": decision.decided_at.isoformat(),
            "correlation_id": str(decision.correlation_id)
            if decision.correlation_id else None,
        })
