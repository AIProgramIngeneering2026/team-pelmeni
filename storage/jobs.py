from datetime import datetime, timezone
from uuid import UUID
from pelmeni.job import Job, JobState

def _iso(dt): return dt.astimezone(timezone.utc).isoformat()
def _parse(s): return datetime.fromisoformat(s)

class SqliteJobRepository:
    def __init__(self, conn) -> None:
        self._c = conn

    def add(self, job, *, room_id=None, topic=None, correlation_id=None):
        now = _iso(datetime.now(timezone.utc))
        self._c.execute(
            """INSERT INTO bookings
               (id, owner_id, room_id, topic, start_at, end_at, state,
                version, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (str(job.id), str(job.owner_id), str(room_id or ""), topic or "",
             _iso(job.start_at), _iso(job.end_at), job.state.value,
             1, now, now),
        )
        self._history(job.id, None, job.state.value, "created", correlation_id)

    def get(self, job_id: UUID) -> Job | None:
        row = self._c.execute("SELECT * FROM bookings WHERE id=?", (str(job_id),)).fetchone()
        if not row: return None
        return Job.rehydrate(
            job_id=UUID(row["id"]), owner_id=UUID(row["owner_id"]),
            start_at=_parse(row["start_at"]), end_at=_parse(row["end_at"]),
            state=JobState(row["state"])
        )
        
    def get_version(self, job_id: UUID) -> int:
        row = self._c.execute("SELECT version FROM bookings WHERE id=?", (str(job_id),)).fetchone()
        return row["version"] if row else 0

    def list_by_owner(self, owner_id: UUID) -> list[Job]:
        rows = self._c.execute("SELECT * FROM bookings WHERE owner_id=? ORDER BY start_at", (str(owner_id),)).fetchall()
        return [Job.rehydrate(job_id=UUID(r["id"]), owner_id=UUID(r["owner_id"]),
                start_at=_parse(r["start_at"]), end_at=_parse(r["end_at"]), state=JobState(r["state"])) for r in rows]

    def find_conflict(self, start_at, end_at, *, exclude=None):
        q = """SELECT * FROM bookings WHERE state IN ('PENDING_CONFIRMATION','CONFIRMED') 
               AND start_at < ? AND ? < end_at"""
        args = [_iso(end_at), _iso(start_at)]
        if exclude:
            q += " AND id <> ?"
            args.append(str(exclude))
        row = self._c.execute(q, args).fetchone()
        if row:
            return Job.rehydrate(job_id=UUID(row["id"]), owner_id=UUID(row["owner_id"]),
                start_at=_parse(row["start_at"]), end_at=_parse(row["end_at"]), state=JobState(row["state"]))
        return None

    def update_state(self, job, *, expected_version, reason, correlation_id):
        prev = self._c.execute("SELECT state FROM bookings WHERE id=?", (str(job.id),)).fetchone()
        cur = self._c.execute(
            "UPDATE bookings SET state=?, version=version+1, updated_at=? WHERE id=? AND version=?",
            (job.state.value, _iso(datetime.now(timezone.utc)), str(job.id), expected_version),
        )
        if cur.rowcount != 1:
            raise RuntimeError("optimistic lock failed")
        self._history(job.id, prev["state"], job.state.value, reason, correlation_id)

    def reschedule(self, job, *, start_at, end_at):
        self._c.execute(
            "UPDATE bookings SET start_at=?, end_at=?, version=version+1, updated_at=? WHERE id=?",
            (_iso(start_at), _iso(end_at), _iso(datetime.now(timezone.utc)), str(job.id)),
        )
        self._history(job.id, job.state.value, job.state.value, "rescheduled", None)

    def _history(self, job_id, from_state, to_state, reason, correlation_id):
        self._c.execute(
            "INSERT INTO booking_history (booking_id, from_state, to_state, reason, at, correlation_id) VALUES (?,?,?,?,?,?)",
            (str(job_id), from_state, to_state, reason, _iso(datetime.now(timezone.utc)), str(correlation_id) if correlation_id else None),
        )
