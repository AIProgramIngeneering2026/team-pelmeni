class SqliteUnitOfWork:
    def __enter__(self):
        self._conn.execute("BEGIN IMMEDIATE")
        self._token = _current_uow.set(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        _current_uow.reset(self._token)
        if exc_type is not None:
            self._conn.execute("ROLLBACK")
        self._conn.close()
