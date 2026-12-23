"""Application composition for SQLite and PostgreSQL."""
import os
from datetime import datetime, timezone
from pathlib import Path

from api.app import create_app
from pelmeni.dispatcher import Dispatcher
from pelmeni.registry import Registry
from pelmeni.tools import (CancelBookingTool, ConfirmBookingTool, CreateBookingTool,
                           ListOwnBookingsTool, GetOwnBookingTool, RescheduleBookingTool)

from storage.db import make_uow_factory
from storage.health import SqliteReadinessCheck, PostgresReadinessCheck
from storage.migrations import upgrade

from adapters.mock_advisor import MockAdviseBookingTool
from pelmeni.advisor import AdviseBookingTool
from pelmeni.decision_tools import (GetSuggestionTool, DecideSuggestionTool,
                                    RequestSuggestionTool)

def _raw_db(db_path=None):
    # Explicit arguments take precedence so tests never use an environment DB.
    return str(db_path) if db_path is not None else (
        os.environ.get("ROOMBOOK_DB_URL") or os.environ.get("ROOMBOOK_DB", "roombook.sqlite3"))


def build_dispatcher(db_path: str | Path | None = None) -> Dispatcher:
    from storage.proxy import JobsProxy, RoomsProxy, SuggestionsProxy
    raw = _raw_db(db_path)
    upgrade(raw)
    uow_factory = make_uow_factory(raw)
    clock = lambda: datetime.now(timezone.utc)
    registry = Registry()
    jobs_proxy, rooms_proxy = JobsProxy(), RoomsProxy()
    suggestions_proxy = SuggestionsProxy()
    advisor = AdviseBookingTool(jobs_proxy, MockAdviseBookingTool(), timeout=1.0)
    registry.register("create_booking", CreateBookingTool(jobs_proxy, rooms_proxy, clock))
    registry.register("confirm_booking", ConfirmBookingTool(jobs_proxy, clock))
    registry.register("cancel_booking", CancelBookingTool(jobs_proxy, clock))
    registry.register("get_own_booking", GetOwnBookingTool(jobs_proxy))
    registry.register("list_own_bookings", ListOwnBookingsTool(jobs_proxy))
    registry.register("reschedule_booking", RescheduleBookingTool(jobs_proxy, rooms_proxy, clock))
    registry.register("get_suggestion", GetSuggestionTool(jobs_proxy, SuggestionsProxy()))
    registry.register("decide_suggestion", DecideSuggestionTool(jobs_proxy, SuggestionsProxy()))
    registry.register("request_suggestion", RequestSuggestionTool(jobs_proxy, suggestions_proxy, advisor))
    return Dispatcher(registry=registry, uow_factory=uow_factory)


def build_app():
    raw = _raw_db()
    check = PostgresReadinessCheck(raw) if raw.startswith(("postgresql", "postgres")) else SqliteReadinessCheck(raw)
    return create_app(build_dispatcher(raw), readiness_check=check)
