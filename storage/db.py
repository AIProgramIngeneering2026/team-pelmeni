"""SQLite-движок, Unit of Work, contextvar активного UoW."""
from __future__ import annotations
import sqlite3
from pathlib import Path
from storage.current import set_current, reset_current


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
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
        try:
            self._conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._conn.close()
            raise
        self._token = set_current(self)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
        finally:
            reset_current(self._token)
            self._conn.close()

    def commit(self) -> None:
        self._conn.execute("COMMIT")

    def rollback(self) -> None:
        if self._conn.in_transaction:
            self._conn.rollback()
