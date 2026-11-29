"""SQLite-уведомления (пока только для RetryNotificationTool)."""
import json
from uuid import UUID

from pelmeni.tools import Notification


class _RowNotification:
    def __init__(self, row): self._row = row
    @property
    def id(self): return UUID(self._row["id"])
    @property
    def booking_id(self): return UUID(self._row["booking_id"])
    @property
    def status(self): return self._row["status"]


class SqliteNotificationRepository:
    def __init__(self, conn): self._c = conn

    def get(self, notification_id: UUID):
        row = self._c.execute("SELECT * FROM notifications WHERE id=?",
                              (str(notification_id),)).fetchone()
        return _RowNotification(row) if row else None

    def record_attempt(self, notification_id: UUID, attempt) -> None:
        self._c.execute(
            "UPDATE notifications SET attempts=attempts+1, "
            "status=?, last_error=? WHERE id=?",
            (getattr(attempt, "status", "UNKNOWN"),
             getattr(attempt, "error", None), str(notification_id)),
        )
