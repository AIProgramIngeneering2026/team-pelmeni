"""Реализация хранилища идемпотентности для SQLite."""
import json
from datetime import datetime, timezone


class _IdemRecord:
    """Внутренний объект, представляющий запись идемпотентности.

    Dispatcher ожидает от объекта свойства state и result_data.
    """
    def __init__(self, row, request_fingerprint, *, created=False):
        self.scope = row["scope"]
        self.key = row["key"]

        # Восстанавливаем сохраненный результат, если он есть
        self.result_data = json.loads(row["result_json"]) if row["result_json"] else None

        # Определяем состояние для Dispatcher
        if row["request_fingerprint"] != request_fingerprint:
            # Запись есть, но параметры запроса другие
            self.state = "REUSED"
        elif created:
            self.state = "NEW"
        elif row["state"] == "DONE":
            self.state = "DONE"
        else:
            # Запись есть, параметры те же, но операция еще не завершена
            self.state = "IN_PROGRESS"


class SqliteIdempotencyStore:
    def __init__(self, conn) -> None:
        self._c = conn

    def begin(self, *, scope: str, key: str, request_fingerprint: str) -> _IdemRecord:
        """Пытается создать запись о начале операции.

        Если запись уже существует, возвращает её текущее состояние.
        """
        # INSERT OR IGNORE не упадет, если запись уже есть
        inserted = self._c.execute(
            """INSERT OR IGNORE INTO idempotency_keys
               (scope, key, request_fingerprint, state, created_at)
               VALUES (?,?,?,?,?)""",
            (scope, key, request_fingerprint, "IN_PROGRESS",
             datetime.now(timezone.utc).isoformat()),
        )
        # Читаем актуальное состояние (только что созданное или старое)
        row = self._c.execute(
            "SELECT * FROM idempotency_keys WHERE scope=? AND key=?",
            (scope, key),
        ).fetchone()

        return _IdemRecord(row, request_fingerprint, created=inserted.rowcount == 1)

    def complete(self, record: _IdemRecord, result_data: dict) -> None:
        """Сохраняет успешный результат операции."""
        self._c.execute(
            "UPDATE idempotency_keys SET state='DONE', result_json=? "
            "WHERE scope=? AND key=?",
            (json.dumps(result_data), record.scope, record.key),
        )

    def fail(self, record: _IdemRecord) -> None:
        """Удаляет неуспешную запись, чтобы клиент мог повторить попытку."""
        self._c.execute(
            "DELETE FROM idempotency_keys WHERE scope=? AND key=? AND state='IN_PROGRESS'",
            (record.scope, record.key),
        )
