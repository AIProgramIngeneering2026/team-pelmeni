"""Репозиторий предложений и решений: SQLite и PostgreSQL."""
import json
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import text

from pelmeni.suggestion import Decision, Evidence, Suggestion


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _restore_suggestion(row) -> Suggestion:
    return Suggestion(
        id=UUID(str(row["id"])),
        job_id=UUID(str(row["job_id"])),
        attempt=int(row["attempt"]),
        action=row["action"],
        reason=row["reason"],
        evidence=tuple(
            Evidence(e["field"], e["value"])
            for e in json.loads(row["evidence_json"])
        ),
        confidence=float(row["confidence"]),
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
        correlation_id=UUID(str(row["correlation_id"])) if row["correlation_id"] else None,
    )


def _restore_decision(row) -> Decision:
    return Decision(
        id=UUID(str(row["id"])),
        suggestion_id=UUID(str(row["suggestion_id"])),
        decision=row["decision"],
        comment=row["comment"],
        decided_at=datetime.fromisoformat(row["decided_at"]),
        correlation_id=UUID(str(row["correlation_id"])) if row["correlation_id"] else None,
    )


class SuggestionRepository:
    def __init__(self, uow):
        self._uow = uow

    @property
    def _c(self):
        return self._uow._conn

    def _exec(self, sql: str, params: dict):
        # SQLite accepts named parameters directly. PostgreSQL repositories
        # use the SQLAlchemy connection wrapped by the shared UoW adapter.
        from storage.db import SqlAlchemyConnection
        if isinstance(self._c, SqlAlchemyConnection):
            return self._c.connection.execute(text(sql), params).mappings()
        return self._c.execute(sql, params)

    def add(self, s: Suggestion) -> None:
        self._exec(
            """INSERT INTO job_suggestions
               (id, job_id, attempt, action, reason, evidence_json,
                confidence, status, created_at, correlation_id)
               VALUES (:id, :job_id, :attempt, :action, :reason, :evidence_json,
                       :confidence, :status, :created_at, :correlation_id)
               ON CONFLICT (job_id, attempt) DO NOTHING""",
            dict(
                id=str(s.id),
                job_id=str(s.job_id),
                attempt=s.attempt,
                action=s.action,
                reason=s.reason,
                evidence_json=json.dumps(
                    [{"field": e.field, "value": e.value} for e in s.evidence],
                    ensure_ascii=False,
                ),
                confidence=s.confidence,
                status=s.status,
                created_at=_iso(s.created_at),
                correlation_id=str(s.correlation_id) if s.correlation_id else None,
            ),
        )

    def get(self, suggestion_id: UUID) -> Suggestion | None:
        row = self._exec(
            "SELECT * FROM job_suggestions WHERE id=:id",
            {"id": str(suggestion_id)},
        ).fetchone()
        return _restore_suggestion(row) if row else None

    def get_by_job(self, job_id: UUID, attempt: int = 1) -> Suggestion | None:
        row = self._exec(
            "SELECT * FROM job_suggestions WHERE job_id=:job AND attempt=:attempt",
            {"job": str(job_id), "attempt": attempt},
        ).fetchone()
        return _restore_suggestion(row) if row else None

    def mark_decided(self, suggestion_id: UUID) -> None:
        self._exec(
            "UPDATE job_suggestions SET status='DECIDED' WHERE id=:id",
            {"id": str(suggestion_id)},
        )

    # --- решения ---

    def add_decision(self, d: Decision) -> None:
        self._exec(
            """INSERT INTO job_decisions
               (id, suggestion_id, decision, comment, decided_at, correlation_id)
               VALUES (:id, :suggestion_id, :decision, :comment,
                       :decided_at, :correlation_id)""",
            dict(
                id=str(d.id),
                suggestion_id=str(d.suggestion_id),
                decision=d.decision,
                comment=d.comment,
                decided_at=_iso(d.decided_at),
                correlation_id=str(d.correlation_id) if d.correlation_id else None,
            ),
        )

    def get_decision(self, suggestion_id: UUID) -> Decision | None:
        row = self._exec(
            "SELECT * FROM job_decisions WHERE suggestion_id=:s",
            {"s": str(suggestion_id)},
        ).fetchone()
        return _restore_decision(row) if row else None
