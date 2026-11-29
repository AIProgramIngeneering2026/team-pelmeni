class SqliteRoomRepository:
    def __init__(self, conn) -> None:
        self._c = conn

    def get(self, room_id):
        row = self._c.execute("SELECT * FROM rooms WHERE id=?", (str(room_id),)).fetchone()
        return _row_to_room(row) if row else None

    def list_available(self):
        rows = self._c.execute("SELECT * FROM rooms WHERE is_available=1").fetchall()
        return [_row_to_room(r) for r in rows]
