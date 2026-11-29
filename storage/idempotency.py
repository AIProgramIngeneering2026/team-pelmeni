class SqliteIdempotencyStore:
    def __init__(self, conn) -> None: self._c = conn

    def begin(self, *, scope, key, request_fingerprint):
        self._c.execute(
            """INSERT OR IGNORE INTO idempotency_keys
               (scope, key, request_fingerprint, state, created_at)
               VALUES (?,?,?,?,?)""",
            (scope, key, request_fingerprint, "IN_PROGRESS",
             datetime.now(timezone.utc).isoformat()),
        )
        row = self._c.execute(
            "SELECT * FROM idempotency_keys WHERE scope=? AND key=?",
            (scope, key),
        ).fetchone()
        return _IdemRecord(row, request_fingerprint)

    def complete(self, record, result_data):
        self._c.execute(
            "UPDATE idempotency_keys SET state='DONE', result_json=? "
            "WHERE scope=? AND key=?",
            (json.dumps(result_data), record.scope, record.key),
        )

    def fail(self, record):
        # Неуспех не резервирует ключ навсегда: удаляем запись
        self._c.execute(
            "DELETE FROM idempotency_keys WHERE scope=? AND key=? AND state='IN_PROGRESS'",
            (record.scope, record.key),
        )
