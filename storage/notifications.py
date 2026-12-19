"""Уведомления для SQLite и PostgreSQL."""
from uuid import UUID

from sqlalchemy import text


class _RowNotification:
    def __init__(self, row):
        self._row = row

    @property
    def id(self):
        return UUID(str(self._row["id"]))

    @property
    def booking_id(self):
        return UUID(str(self._row["booking_id"]))

    @property
    def status(self):
        return self._row["status"]


class NotificationRepository:
    def __init__(self, uow):
        self._uow = uow

    @property
    def _c(self):
        return self._uow._conn

    def _is_pg(self):
        return hasattr(self._c, "execute") and not hasattr(self._c, "cursor")

    def _exec(self, sql: str, params: dict):
        if self._is_pg():
            return self._c.execute(text(sql), params)
        sql_q = sql
        for name in params:
            sql_q = sql_q.replace(f":{name}", "?")
        return self._c.execute(sql_q, tuple(params.values()))

    def get(self, notification_id: UUID):
        row = self._exec("SELECT * FROM notifications WHERE id=:id",
                         {"id": str(notification_id)}).fetchone()
        return _RowNotification(row) if row else None

    def begin_attempt(self, notification_id: UUID) -> bool:
        result = self._exec(
            "UPDATE notifications SET attempts=attempts+1, status='SENDING', "
            "last_error=NULL WHERE id=:id "
            "AND status IN ('FAILED','UNKNOWN')",
            {"id": str(notification_id)},
        )
        return result.rowcount == 1

    def record_attempt(self, notification_id: UUID, attempt) -> None:
        result = self._exec(
            "UPDATE notifications SET status=:status, last_error=:error "
            "WHERE id=:id AND status='SENDING'",
            dict(
                status=getattr(attempt, "status", "UNKNOWN"),
                error=getattr(attempt, "error", None),
                id=str(notification_id),
            ),
        )
        if result.rowcount != 1:
            raise RuntimeError("Нет активной попытки отправки")
