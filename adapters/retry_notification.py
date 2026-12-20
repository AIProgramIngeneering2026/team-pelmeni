"""Внутренняя операция для доверенного административного контекста."""
from contextlib import closing
from pathlib import Path
from uuid import UUID

from adapters.sms import HttpSmsNotifier, SmsAttempt
from pelmeni.dispatcher import ToolError
from pelmeni.events import event
from pelmeni.tool import ToolContext, ToolResult
from pelmeni.tools import RetryNotificationTool
from storage.db import connect
from storage.notifications import SqliteNotificationRepository


def retry_notification(db_path, notification_id, context, *, base_url,
                       provider_deduplicates=False):
    with closing(connect(db_path)) as connection:
        repository = SqliteNotificationRepository(connection)
        tool = RetryNotificationTool(
            repository, HttpSmsNotifier(base_url, provider_deduplicates=provider_deduplicates))
        try:
            result = tool.execute({"id": notification_id}, context)
            event("notification.retry.finished", "retry_notification",
                  context.correlation_id, job_id=None, outcome="success")
            return result
        except ToolError as exc:
            exc.correlation_id = context.correlation_id
            if exc.code in ("NOTIFICATION_TIMEOUT", "NOTIFICATION_PROVIDER_ERROR"):
                status = "UNKNOWN" if exc.code == "NOTIFICATION_TIMEOUT" else "FAILED"
                repository.record_attempt(notification_id, SmsAttempt(status, exc.code))
            event("notification.retry.finished", "retry_notification",
                  context.correlation_id, job_id=None, outcome="failed",
                  error_code=exc.code)
            raise
