"""SQLite-движок, Unit of Work, contextvar активного UoW."""
from __future__ import annotations
import contextvars
import sqlite3
from pathlib import Path

_current_uow: contextvars.ContextVar = contextvars.ContextVar(
    "current_uow", default=None
)


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


class SqliteUnitOfWork:
    def __init__(self, path: str | Path) -> None:
        self._conn = connect(path)
        from storage.jobs import SqliteJobRepository
        from storage.rooms import SqliteRoomRepository
        from storage.idempotency import SqliteIdempotencyStore
        from storage.notifications import SqliteNotificationRepository

        self.jobs = SqliteJobRepository(self._conn)
        self.rooms = SqliteRoomRepository(self._conn)
        self.idempotency = SqliteIdempotencyStore(self._conn)
        self.notifications = SqliteNotificationRepository(self._conn)

    def __enter__(self) -> "SqliteUnitOfWork":
        self._conn.execute("BEGIN IMMEDIATE")
        self._token = _current_uow.set(self)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        _current_uow.reset(self._token)
        if exc_type is not None:
            self._conn.execute("ROLLBACK")
        self._conn.close()

    def commit(self) -> None:
        self._conn.execute("COMMIT")

    def rollback(self) -> None:
        self._conn.execute("ROLLBACK")
