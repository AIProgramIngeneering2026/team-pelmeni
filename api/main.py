# api/main.py
import os
import tempfile
from pathlib import Path

from pelmeni.dispatcher import Dispatcher
from pelmeni.registry import Registry
from pelmeni.tools import (
    CancelBookingTool, ConfirmBookingTool, CreateBookingTool,
    ListOwnBookingsTool,
)

from storage.db import SqliteUnitOfWork, init_schema
import api.app as app_module


def build_dispatcher(db_path: str | Path | None = None) -> Dispatcher:
    path = Path(db_path or os.environ.get("ROOMBOOK_DB", "roombook.sqlite3"))
    init_schema(path)   # alembic upgrade head, см. ниже

    # Один UoW на dispatch — фабрика создаёт новое соединение.
    uow_factory = lambda: SqliteUnitOfWork(path)

    # Tool'ы получают репозитории через ProxyUoW: реальные репозитории
    # создаются в момент execute() и привязаны к транзакции.
    registry = Registry()
    clock = lambda: __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc)

    # Для Tool'ов передаём uow-aware прокси (см. storage/proxy.py).
    proxy = _build_tool_deps(path)
    registry.register("create_booking", CreateBookingTool(
        proxy.jobs, proxy.rooms, clock))
    registry.register("confirm_booking", ConfirmBookingTool(
        proxy.jobs, clock))
    registry.register("cancel_booking", CancelBookingTool(
        proxy.jobs, clock))
    registry.register("list_own_bookings", ListOwnBookingsTool(proxy.jobs))

    return Dispatcher(registry=registry, uow_factory=uow_factory)


app_module.dispatcher = build_dispatcher()
