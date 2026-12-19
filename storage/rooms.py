from uuid import UUID

from sqlalchemy import text


class _Room:
    def __init__(self, row):
        self.id = UUID(str(row["id"]))
        self.name = row["name"]
        self.capacity = row["capacity"]
        self.is_available = bool(row["is_available"])
        self.equipment = ()


class RoomRepository:
    def __init__(self, uow):
        self._uow = uow

    @property
    def _c(self):
        return self._uow._conn

    def _exec(self, sql: str, params: dict):
        if hasattr(self._c, "execute") and not hasattr(self._c, "cursor"):
            return self._c.execute(text(sql), params)
        sql_q = sql
        for name in params:
            sql_q = sql_q.replace(f":{name}", "?")
        return self._c.execute(sql_q, tuple(params.values()))

    def get(self, room_id: UUID) -> _Room | None:
        row = self._exec("SELECT * FROM rooms WHERE id=:id",
                         {"id": str(room_id)}).fetchone()
        return _Room(row) if row else None

    def list_available(self) -> list[_Room]:
        rows = self._exec(
            "SELECT * FROM rooms WHERE is_available=1", {}
        ).fetchall()
        return [_Room(r) for r in rows]
