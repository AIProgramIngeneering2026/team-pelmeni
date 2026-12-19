"""Проверка текущего SQLite-хранилища; серверный адаптер добавляется в 7.4."""
from contextlib import closing
from pathlib import Path
import sqlite3


class SqliteReadinessCheck:
    def __init__(self, path: str | Path):
        # mode=rw не позволяет healthcheck создать пустую БД вместо пропавшей.
        self.uri = Path(path).resolve().as_uri() + "?mode=rw"

    def __call__(self) -> None:
        with closing(sqlite3.connect(self.uri, uri=True, timeout=0.2,
                                     isolation_level=None)) as connection:
            # Приём работы требует записи. Проверяем блокировку и схему,
            # не создавая Job и не изменяя пользовательские данные.
            connection.execute("BEGIN IMMEDIATE")
            try:
                for table in ("bookings", "rooms", "booking_history",
                              "idempotency_keys", "notifications"):
                    connection.execute(f"SELECT 1 FROM {table} LIMIT 0")
            finally:
                connection.rollback()


class PostgresReadinessCheck:
    def __init__(self, url):
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool
        self.engine = create_engine(url, poolclass=NullPool,
                                    connect_args={"connect_timeout": 2})

    def __call__(self):
        from sqlalchemy import text
        with self.engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET LOCAL statement_timeout = '1s'"))
                connection.execute(text("SET LOCAL lock_timeout = '500ms'"))
                # Acquire write-capable locks without changing rows.
                connection.execute(text("LOCK TABLE bookings, rooms, booking_history, "
                                        "idempotency_keys, notifications IN ROW EXCLUSIVE MODE NOWAIT"))
