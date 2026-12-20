"""Доменные модели предложения агента и решения оператора."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

ALLOWED_ACTIONS = frozenset({
    "suggest_alternative_room",
    "check_external_status",
    "manual_review",
    "check_rebooking_need",
    "close_review",
})

ALLOWED_DECISIONS = frozenset({"ACCEPT", "REJECT"})


class SuggestionError(Exception):
    def __init__(self, code: str, message: str, *, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True)
class Evidence:
    field: str
    value: object


@dataclass(frozen=True)
class Suggestion:
    id: UUID
    job_id: UUID
    attempt: int
    action: str
    reason: str
    evidence: tuple[Evidence, ...]
    confidence: float
    status: str  # PENDING | DECIDED
    created_at: datetime
    correlation_id: UUID | None = None

    @classmethod
    def create(
        cls,
        *,
        job_id: UUID,
        attempt: int,
        action: str,
        reason: str,
        evidence: list[dict],
        confidence: float,
        now: datetime,
        correlation_id: UUID | None = None,
    ) -> "Suggestion":
        if action not in ALLOWED_ACTIONS:
            raise SuggestionError("INVALID_ACTION", f"Недопустимое действие: {action}", field="action")
        if not reason or not reason.strip():
            raise SuggestionError("EMPTY_REASON", "Обоснование не может быть пустым.", field="reason")
        if not (0.0 <= float(confidence) <= 1.0):
            raise SuggestionError("INVALID_CONFIDENCE", "confidence должен быть в [0, 1].", field="confidence")
        if not evidence:
            raise SuggestionError("EMPTY_EVIDENCE", "Нужен хотя бы один факт.", field="evidence")
        return cls(
            id=uuid4(),
            job_id=job_id,
            attempt=attempt,
            action=action,
            reason=reason.strip(),
            evidence=tuple(Evidence(e["field"], e["value"]) for e in evidence),
            confidence=float(confidence),
            status="PENDING",
            created_at=now,
            correlation_id=correlation_id,
        )


@dataclass(frozen=True)
class Decision:
    id: UUID
    suggestion_id: UUID
    decision: str
    comment: str
    decided_at: datetime
    correlation_id: UUID | None = None

    @classmethod
    def create(
        cls,
        *,
        suggestion_id: UUID,
        decision: str,
        comment: str,
        now: datetime,
        correlation_id: UUID | None = None,
    ) -> "Decision":
        if decision not in ALLOWED_DECISIONS:
            raise SuggestionError("INVALID_DECISION", "decision должен быть ACCEPT или REJECT.", field="decision")
        if not comment or not comment.strip():
            raise SuggestionError("EMPTY_COMMENT", "Комментарий оператора обязателен.", field="comment")
        return cls(
            id=uuid4(),
            suggestion_id=suggestion_id,
            decision=decision,
            comment=comment.strip(),
            decided_at=now,
            correlation_id=correlation_id,
        )
