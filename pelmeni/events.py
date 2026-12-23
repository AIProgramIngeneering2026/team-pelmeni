"""События RoomBook. В журнал попадают только служебные поля."""
import json
import logging
from datetime import datetime, timezone
from uuid import UUID

logger = logging.getLogger("roombook.events")
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())


def event(name: str, operation: str, correlation_id: UUID, *,
          job_id: UUID | None = None, suggestion_id: UUID | None = None,
          outcome: str, error_code: str | None = None,
          status: int | None = None) -> None:
    level = logging.INFO
    if error_code or (status and status >= 400):
        level = logging.WARNING
    if error_code == "INTERNAL_ERROR" or (status and status >= 500):
        level = logging.ERROR

    row = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": logging.getLevelName(level),
        "event": name,
        "operation": operation,
        "correlation_id": str(correlation_id),
        "job_id": str(job_id) if isinstance(job_id, UUID) else (str(job_id) if isinstance(job_id, str) else None),
        "suggestion_id": str(suggestion_id) if isinstance(suggestion_id, UUID) else (
            str(suggestion_id) if isinstance(suggestion_id, str) else None),
        "outcome": outcome,
    }
    if error_code:
        row["error_code"] = error_code
    if status is not None:
        row["status"] = status
    logger.log(level, json.dumps(row, ensure_ascii=False))