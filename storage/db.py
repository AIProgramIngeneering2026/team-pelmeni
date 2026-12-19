"""Фабрика Unit of Work: SQLite для тестов, PostgreSQL для 7.4."""
from __future__ import annotations

import os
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
        from storage.jobs import JobRepository
        from storage.rooms import RoomRepository
        from storage.idempotency import IdempotencyStore
        from storage.notifications import NotificationRepository

        self.jobs = JobRepository(self)
        self.rooms = RoomRepository(self)
        self.idempotency = IdempotencyStore(self)
        self.notifications = NotificationRepository(self)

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


class PostgresUnitOfWork:
    def __init__(self, url: str) -> None:
        from sqlalchemy import create_engine

        self._engine = create_engine(url, pool_pre_ping=True)
        self._conn = None
        self._tx = None

        from storage.jobs import JobRepository
        from storage.rooms import RoomRepository
        from storage.idempotency import IdempotencyStore
        from storage.notifications import NotificationRepository

        self.jobs = JobRepository(self)
        self.rooms = RoomRepository(self)
        self.idempotency = IdempotencyStore(self)
        self.notifications = NotificationRepository(self)

    def __enter__(self) -> "PostgresUnitOfWork":
        self._conn = self._engine.connect()
        self._tx = self._conn.begin()
        self._token = set_current(self)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._tx.commit()
            else:
                self._tx.rollback()
        finally:
            reset_current(self._token)
            self._conn.close()

    def commit(self) -> None:
        self._tx.commit()

    def rollback(self) -> None:
        self._tx.rollback()


def make_uow_factory(raw: str | Path):
    """Возвращает фабрику UoW по URL или пути."""
    text = str(raw)
    if text.startswith(("postgresql", "postgres", "mysql", "mssql")):
        return lambda: PostgresUnitOfWork(text)
    return lambda: SqliteUnitOfWork(raw)
