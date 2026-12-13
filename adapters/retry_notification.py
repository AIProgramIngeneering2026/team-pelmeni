"""Внутренняя операция для доверенного административного контекста."""
from contextlib import closing
from pathlib import Path
from uuid import UUID

from adapters.sms import HttpSmsNotifier, SmsAttempt
from pelmeni.dispatcher import ToolError
from pelmeni.tool import ToolContext, ToolResult
from pelmeni.tools import RetryNotificationTool
from storage.db import connect
from storage.notifications import SqliteNotificationRepository


def retry_notification(db_path: str | Path, notification_id: UUID,
                       context: ToolContext, *, base_url: str,
                       provider_deduplicates: bool = False) -> ToolResult:
    """Работает с уже созданной БД. Не держит транзакцию брони во время HTTP."""
    with closing(connect(db_path)) as connection:
        repository = SqliteNotificationRepository(connection)
        tool = RetryNotificationTool(
            repository, HttpSmsNotifier(base_url, provider_deduplicates=provider_deduplicates))
        try:
            return tool.execute({"id": notification_id}, context)
        except ToolError as exc:
            exc.correlation_id = context.correlation_id
            if exc.code in ("NOTIFICATION_TIMEOUT", "NOTIFICATION_PROVIDER_ERROR"):
                status = "UNKNOWN" if exc.code == "NOTIFICATION_TIMEOUT" else "FAILED"
                repository.record_attempt(notification_id, SmsAttempt(status, exc.code))
            raise
