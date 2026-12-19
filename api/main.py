"""Сборка приложения: регистрация Tool и Dispatcher."""

import os
from datetime import datetime, timezone
from pathlib import Path

from pelmeni.dispatcher import Dispatcher
from pelmeni.registry import Registry
from pelmeni.tools import (
    CancelBookingTool,
    ConfirmBookingTool,
    CreateBookingTool,
    ListOwnBookingsTool,
    GetOwnBookingTool,
    RescheduleBookingTool,
)

# Импортируем то, что реально существует
from storage.db import SqliteUnitOfWork
from storage.health import SqliteReadinessCheck
from storage.migrations import upgrade
from storage.proxy import JobsProxy, RoomsProxy

from api.app import create_app

def _raw_db(db_path: str | Path | None) -> str:
    return (
        os.environ.get("ROOMBOOK_DB_URL")
        or (str(db_path) if db_path else None)
        or os.environ.get("ROOMBOOK_DB", "roombook.sqlite3")
    )

def build_dispatcher(db_path: str | Path | None = None) -> Dispatcher:
    raw = _raw_db(db_path)
    if raw.startswith(("postgresql", "postgres", "mysql", "mssql")):
        upgrade(None)
    else:
        upgrade(raw)

    uow_factory = make_uow_factory(raw)
    clock = lambda: datetime.now(timezone.utc)
    jobs_proxy = JobsProxy()
    rooms_proxy = RoomsProxy()

    registry = Registry()
    registry.register("create_booking",
                      CreateBookingTool(jobs_proxy, rooms_proxy, clock))
    registry.register("confirm_booking",
                      ConfirmBookingTool(jobs_proxy, clock))
    registry.register("cancel_booking",
                      CancelBookingTool(jobs_proxy, clock))
    registry.register("get_own_booking", GetOwnBookingTool(jobs_proxy))
    registry.register("list_own_bookings",
                      ListOwnBookingsTool(jobs_proxy))
    registry.register("reschedule_booking",
                      RescheduleBookingTool(jobs_proxy, rooms_proxy, clock))

    return Dispatcher(registry=registry, uow_factory=uow_factory)


def build_app():
    """Миграции и сборка выполняются при запуске, а не при импорте."""
    path = Path(os.environ.get("ROOMBOOK_DB", "roombook.sqlite3")).resolve()
    return create_app(build_dispatcher(path), readiness_check=SqliteReadinessCheck(path))
