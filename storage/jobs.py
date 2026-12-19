"""SQLite-репозиторий: состояние и история пишутся в активной транзакции."""
from datetime import datetime, timezone
from uuid import UUID

from pelmeni.job import Job, JobState


def _iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _restore(row):
    return Job.rehydrate(
        job_id=UUID(row["id"]), owner_id=UUID(row["owner_id"]),
        start_at=datetime.fromisoformat(row["start_at"]),
        end_at=datetime.fromisoformat(row["end_at"]), state=JobState(row["state"]),
        room_id=UUID(row["room_id"]), topic=row["topic"],
    )


class SqliteJobRepository:
    def __init__(self, conn):
        self._c = conn

    def add(self, job, *, room_id=None, topic=None, correlation_id=None):
        now = _iso(datetime.now(timezone.utc))
        self._c.execute(
            """INSERT INTO bookings
               (id, owner_id, room_id, topic, start_at, end_at, state,
                version, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (str(job.id), str(job.owner_id), str(room_id or job.room_id),
             job.topic if topic is None else topic, _iso(job.start_at), _iso(job.end_at),
             job.state.value, 1, now, now),
        )
        self._history(job.id, None, job.state.value, "created", correlation_id)

    def get(self, job_id):
        row = self._c.execute("SELECT * FROM bookings WHERE id=?", (str(job_id),)).fetchone()
        return _restore(row) if row else None

    def get_version(self, job_id):
        row = self._c.execute("SELECT version FROM bookings WHERE id=?", (str(job_id),)).fetchone()
        return row["version"] if row else 0

    def list_by_owner(self, owner_id):
        rows = self._c.execute("SELECT * FROM bookings WHERE owner_id=? ORDER BY start_at", (str(owner_id),))
        return [_restore(row) for row in rows]

    def find_conflict(self, start_at, end_at, *, exclude=None, room_id=None):
        query = "SELECT * FROM bookings WHERE state IN ('PENDING_CONFIRMATION','CONFIRMED')"
        args = []
        if room_id is not None:
            query += " AND room_id=?"
            args.append(str(room_id))
        if exclude is not None:
            query += " AND id<>?"
            args.append(str(exclude))
        # datetime сохраняет микросекунды и поддерживает старые ISO-строки;
        # julianday округляет доли секунды и ломает полуоткрытые границы.
        for row in self._c.execute(query, args):
            if datetime.fromisoformat(row["start_at"]) < end_at and start_at < datetime.fromisoformat(row["end_at"]):
                return _restore(row)
        return None

    def update_state(self, job, *, expected_version, reason, correlation_id):
        previous = self._c.execute("SELECT state FROM bookings WHERE id=?", (str(job.id),)).fetchone()
        updated = self._c.execute(
            "UPDATE bookings SET state=?, version=version+1, updated_at=? WHERE id=? AND version=?",
            (job.state.value, _iso(datetime.now(timezone.utc)), str(job.id), expected_version),
        )
        if updated.rowcount != 1:
            raise RuntimeError("optimistic lock failed")
        self._history(job.id, previous["state"], job.state.value, reason, correlation_id)

    def reschedule(self, job, *, start_at, end_at, correlation_id=None):
        self._c.execute(
            "UPDATE bookings SET start_at=?, end_at=?, room_id=?, version=version+1, updated_at=? WHERE id=?",
            (_iso(start_at), _iso(end_at), str(job.room_id),
             _iso(datetime.now(timezone.utc)), str(job.id)),
        )
        self._history(job.id, job.state.value, job.state.value, "rescheduled", correlation_id)

    def _history(self, job_id, from_state, to_state, reason, correlation_id):
        self._c.execute(
            "INSERT INTO booking_history (booking_id, from_state, to_state, reason, at, correlation_id) VALUES (?,?,?,?,?,?)",
            (str(job_id), from_state, to_state, reason, _iso(datetime.now(timezone.utc)),
             str(correlation_id) if correlation_id else None),
        )
