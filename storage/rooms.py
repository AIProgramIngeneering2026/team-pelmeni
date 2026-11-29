from uuid import UUID


class _Room:
    """Внутренний класс, который превращает строку из БД в объект комнаты.
    
    Он нужен, чтобы Tool'ы могли обращаться к room.capacity и room.equipment,
    как того требует контракт (Protocol Room в tools.py).
    """
    def __init__(self, row):
        self.id = UUID(row["id"])
        self.name = row["name"]
        self.capacity = row["capacity"]
        self.is_available = bool(row["is_available"])
        # В нашей миграции 0001 нет колонки equipment, поэтому возвращаем пустой кортеж.
        # Если в будущем добавишь колонку, здесь можно будет сделать json.loads(row["equipment"])
        self.equipment = ()


class SqliteRoomRepository:
    def __init__(self, conn) -> None:
        self._c = conn

    def get(self, room_id: UUID) -> _Room | None:
        row = self._c.execute(
            "SELECT * FROM rooms WHERE id=?", (str(room_id),)
        ).fetchone()
        return _Room(row) if row else None

    def list_available(self) -> list[_Room]:
        rows = self._c.execute(
            "SELECT * FROM rooms WHERE is_available=1"
        ).fetchall()
        return [_Room(r) for r in rows]
