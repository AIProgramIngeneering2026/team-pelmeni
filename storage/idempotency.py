"""Хранилище идемпотентности для SQLite и PostgreSQL."""
import json
from datetime import datetime, timezone

from sqlalchemy import text


class _IdemRecord:
    def __init__(self, row, request_fingerprint, *, created=False):
        self.scope = row["scope"]
        self.key = row["key"]
        self.result_data = (
            json.loads(row["result_json"]) if row["result_json"] else None
        )
        if row["request_fingerprint"] != request_fingerprint:
            self.state = "REUSED"
        elif created:
            self.state = "NEW"
        elif row["state"] == "DONE":
            self.state = "DONE"
        else:
            self.state = "IN_PROGRESS"


class IdempotencyStore:
    def __init__(self, uow):
        self._uow = uow

    @property
    def _c(self):
        return self._uow._conn

    def _is_pg(self):
        return hasattr(self._c, "execute") and not hasattr(self._c, "cursor")

    def _exec(self, sql: str, params: dict):
        if self._is_pg():
            return self._c.execute(text(sql), params)
        sql_q = sql
        for name in params:
            sql_q = sql_q.replace(f":{name}", "?")
        return self._c.execute(sql_q, tuple(params.values()))

    def begin(self, *, scope: str, key: str, request_fingerprint: str):
        now = datetime.now(timezone.utc).isoformat()
        if self._is_pg():
            inserted = self._exec(
                """INSERT INTO idempotency_keys
                   (scope, key, request_fingerprint, state, created_at)
                   VALUES (:scope, :key, :fp, 'IN_PROGRESS', :now)
                   ON CONFLICT (scope, key) DO NOTHING""",
                dict(scope=scope, key=key, fp=request_fingerprint, now=now),
            )
        else:
            inserted = self._exec(
                """INSERT OR IGNORE INTO idempotency_keys
                   (scope, key, request_fingerprint, state, created_at)
                   VALUES (:scope, :key, :fp, 'IN_PROGRESS', :now)""",
                dict(scope=scope, key=key, fp=request_fingerprint, now=now),
            )
        row = self._exec(
            "SELECT * FROM idempotency_keys WHERE scope=:scope AND key=:key",
            {"scope": scope, "key": key},
        ).fetchone()
        return _IdemRecord(row, request_fingerprint,
                           created=inserted.rowcount == 1)

    def complete(self, record, result_data: dict) -> None:
        self._exec(
            "UPDATE idempotency_keys SET state='DONE', result_json=:data "
            "WHERE scope=:scope AND key=:key",
            dict(data=json.dumps(result_data), scope=record.scope,
                 key=record.key),
        )

    def fail(self, record) -> None:
        self._exec(
            "DELETE FROM idempotency_keys "
            "WHERE scope=:scope AND key=:key AND state='IN_PROGRESS'",
            {"scope": record.scope, "key": record.key},
        )
