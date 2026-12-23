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
        from storage.suggestions import SuggestionRepository

        self.jobs = SqliteJobRepository(self._conn)
        self.rooms = SqliteRoomRepository(self._conn)
        self.idempotency = SqliteIdempotencyStore(self._conn)
        self.notifications = SqliteNotificationRepository(self._conn)
        self.suggestions = SuggestionRepository(self)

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


class SqlAlchemyConnection:
    """Adapter for the repositories' positional SQL and mapping rows.

    Only application-owned SQL is translated; values remain bound parameters.
    """
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=()):
        from sqlalchemy import text
        parts = sql.split("?")
        if len(parts) - 1 != len(params):
            raise ValueError("SQL parameter count mismatch")
        statement = parts[0] + "".join(
            f":p{i}" + part for i, part in enumerate(parts[1:]))
        if statement.lstrip().startswith("INSERT OR IGNORE INTO"):
            statement = statement.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1)
            statement += " ON CONFLICT (scope, key) DO NOTHING"
        result = self.connection.execute(text(statement),
                                         {f"p{i}": value for i, value in enumerate(params)})
        return _MappingResult(result)


class _MappingResult:
    def __init__(self, result):
        self.rowcount = result.rowcount
        self.rows = result.mappings() if result.returns_rows else None

    def fetchone(self):
        return self.rows.fetchone()

    def fetchall(self):
        return self.rows.fetchall()

    def __iter__(self):
        return iter(self.rows)


class PostgresUnitOfWork:
    def __init__(self, engine):
        self._engine = engine

    def __enter__(self):
        from sqlalchemy import text
        from storage.jobs import SqliteJobRepository
        from storage.rooms import SqliteRoomRepository
        from storage.idempotency import SqliteIdempotencyStore
        from storage.notifications import SqliteNotificationRepository
        from storage.suggestions import SuggestionRepository
        self._raw = self._engine.connect()
        try:
            self._tx = self._raw.begin()
            # Serialize booking conflict checks across all app processes.
            self._raw.execute(text("SET LOCAL lock_timeout = '2s'"))
            self._raw.execute(text("SET LOCAL statement_timeout = '3s'"))
            self._raw.execute(text("SELECT pg_advisory_xact_lock(74001)"))
            self._conn = SqlAlchemyConnection(self._raw)
            # Legacy class names are retained for existing SQLite callers.
            self.jobs = SqliteJobRepository(self._conn)
            self.rooms = SqliteRoomRepository(self._conn)
            self.idempotency = SqliteIdempotencyStore(self._conn)
            self.notifications = SqliteNotificationRepository(self._conn)
            self._token = set_current(self)
            self.suggestions = SuggestionRepository(self)
            return self
        except BaseException:
            self._raw.close()
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            self.rollback()
        finally:
            reset_current(self._token)
            self._raw.close()

    def commit(self):
        if self._tx.is_active:
            self._tx.commit()

    def rollback(self):
        if self._tx.is_active:
            self._tx.rollback()


def make_uow_factory(raw):
    from sqlalchemy import create_engine
    if str(raw).startswith(("postgresql", "postgres")):
        engine = create_engine(str(raw), pool_pre_ping=True,
                               connect_args={"connect_timeout": 2})
        return lambda: PostgresUnitOfWork(engine)
    return lambda: SqliteUnitOfWork(raw)
