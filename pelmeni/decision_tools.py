"""Tool'ы для анализа, чтения предложения и записи решения (8.4–8.5)."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from pelmeni.advisor import AdviseBookingTool
from pelmeni.dispatcher import ToolError
from pelmeni.job import JobState
from pelmeni.suggestion import Decision, Suggestion, SuggestionError
from pelmeni.tool import ToolContext, ToolResult

TERMINAL_STATES = {JobState.COMPLETED, JobState.CANCELLED}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _card(suggestion: Suggestion | None, decision: Decision | None) -> dict:
    if suggestion is None:
        return {"suggestion": None, "decision": None}
    return {
        "suggestion": {
            "id": str(suggestion.id),
            "job_id": str(suggestion.job_id),
            "attempt": suggestion.attempt,
            "action": suggestion.action,
            "reason": suggestion.reason,
            "evidence": [{"field": e.field, "value": e.value} for e in suggestion.evidence],
            "confidence": suggestion.confidence,
            "status": suggestion.status,
            "created_at": suggestion.created_at.isoformat(),
        },
        "decision": None if decision is None else _decision_card(decision, suggestion.job_id),
    }


def _decision_card(d: Decision, job_id: UUID | None = None) -> dict:
    return {
        "id": str(d.id),
        "suggestion_id": str(d.suggestion_id),
        "job_id": str(job_id) if job_id is not None else None,
        "decision": d.decision,
        "comment": d.comment,
        "decided_at": d.decided_at.isoformat(),
        "correlation_id": str(d.correlation_id) if d.correlation_id else None,
    }


class RequestSuggestionTool:
    """POST /jobs/{id}/suggestion: анализ завершённой брони и сохранение совета."""

    def __init__(self, jobs, suggestions, advisor: AdviseBookingTool):
        self._jobs = jobs
        self._suggestions = suggestions
        self._advisor = advisor

    def execute(self, request: dict, context: ToolContext) -> ToolResult:
        job_id = UUID(str(request["job_id"]))
        job = self._jobs.get(job_id)
        if job is None or (job.owner_id != context.actor_id and not context.is_admin):
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)
        if job.state not in TERMINAL_STATES:
            raise ToolError("INVALID_STATE",
                            "Анализ доступен только для завершённой брони.",
                            correlation_id=context.correlation_id)

        existing = self._suggestions.get_by_job(job_id, attempt=1)
        if existing is not None:
            return ToolResult(data=_card(existing,
                                         self._suggestions.get_decision(existing.id)))

        data = self._advisor.execute({"id": job_id}, context).data
        try:
            suggestion = Suggestion.create(
                job_id=job_id, attempt=1, now=_now(),
                correlation_id=context.correlation_id, **data,
            )
        except SuggestionError as exc:
            raise ToolError("INVALID_ADVICE", exc.message,
                            correlation_id=context.correlation_id) from None
        try:
            self._suggestions.add(suggestion)
        except Exception:
            existing = self._suggestions.get_by_job(job_id, attempt=1)
            if existing is None:
                raise
            return ToolResult(data=_card(existing,
                                         self._suggestions.get_decision(existing.id)))
        return ToolResult(data=_card(suggestion, None))


class GetSuggestionTool:
    """GET /jobs/{id}/suggestion — читает предложение и решение; без совета — 200 с null."""

    def __init__(self, jobs, suggestions):
        self._jobs = jobs
        self._suggestions = suggestions

    def execute(self, request: dict, context: ToolContext) -> ToolResult:
        job_id = UUID(str(request["job_id"]))
        job = self._jobs.get(job_id)
        if job is None or (job.owner_id != context.actor_id and not context.is_admin):
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)
        suggestion = self._suggestions.get_by_job(job_id, attempt=1)
        if suggestion is None:
            return ToolResult(data={"suggestion": None, "decision": None})
        decision = self._suggestions.get_decision(suggestion.id)
        return ToolResult(data=_card(suggestion, decision))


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
        if job is None or (job.owner_id != context.actor_id and not context.is_admin):
            raise ToolError("NOT_FOUND", "Job не найдена.",
                            correlation_id=context.correlation_id)
        if job.state not in TERMINAL_STATES:
            raise ToolError("INVALID_STATE",
                            "Решение доступно только для завершённой брони.",
                            correlation_id=context.correlation_id)

        existing = self._suggestions.get_decision(suggestion_id)
        if existing is not None:
            if existing.decision == choice and existing.comment == comment:
                return ToolResult(data=_decision_card(existing, suggestion.job_id))
            raise ToolError("DECISION_CONFLICT",
                            "Решение уже сохранено; изменение выбора или комментария запрещено.",
                            correlation_id=context.correlation_id)

        try:
            decision = Decision.create(
                suggestion_id=suggestion_id, decision=choice,
                comment=comment, now=_now(),
                correlation_id=context.correlation_id,
            )
        except SuggestionError as exc:
            raise ToolError(exc.code, exc.message,
                            correlation_id=context.correlation_id) from None

        try:
            self._suggestions.add_decision(decision)
        except Exception:
            existing = self._suggestions.get_decision(suggestion_id)
            if existing is None:
                raise
            if existing.decision == choice and existing.comment == comment:
                return ToolResult(data=_decision_card(existing, suggestion.job_id))
            raise ToolError("DECISION_CONFLICT",
                            "Решение уже сохранено; изменение выбора или комментария запрещено.",
                            correlation_id=context.correlation_id) from None
        self._suggestions.mark_decided(suggestion_id)
        return ToolResult(data=_decision_card(decision, suggestion.job_id))