"""Сборка приложения: регистрация Tool и Dispatcher."""

from datetime import datetime, timezone

from pelmeni.dispatcher import Dispatcher
from pelmeni.job import JobState
from pelmeni.registry import Registry
from pelmeni.tools import (
    CancelBookingTool,
    ConfirmBookingTool,
    CreateBookingTool,
    ListOwnBookingsTool,
)

import api.app as app_module
from api.app import app


class InMemoryJobRepository:
    def __init__(self):
        self._items = {}

    def add(self, job):
        self._items[job.id] = job

    def get(self, job_id):
        return self._items.get(job_id)

    def list_by_owner(self, owner_id):
        return [j for j in self._items.values() if j.owner_id == owner_id]

    def find_conflict(self, start_at, end_at, *, exclude=None):
        for j in self._items.values():
            if exclude is not None and j.id == exclude:
                continue
            if j.state in (JobState.CANCELLED, JobState.COMPLETED):
                continue
            if j.start_at < end_at and start_at < j.end_at:
                return j
        return None

    def reschedule(self, job, *, start_at, end_at):
        pass


class InMemoryRoomRepository:
    def __init__(self):
        self._rooms = {}

    def get(self, room_id):
        return self._rooms.get(room_id)

    def list_available(self):
        return [r for r in self._rooms.values() if r.is_available]


class NoopUoW:
    """Заглушка транзакции"""
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass


def build_dispatcher() -> Dispatcher:
    clock = lambda: datetime.now(timezone.utc)
    jobs = InMemoryJobRepository()
    rooms = InMemoryRoomRepository()
    registry = Registry()
    registry.register("create_booking", CreateBookingTool(jobs, rooms, clock))
    registry.register("confirm_booking", ConfirmBookingTool(jobs, clock))
    registry.register("cancel_booking", CancelBookingTool(jobs, clock))
    registry.register("list_own_bookings", ListOwnBookingsTool(jobs))
    return Dispatcher(registry=registry, uow_factory=NoopUoW)


app_module.dispatcher = build_dispatcher()
