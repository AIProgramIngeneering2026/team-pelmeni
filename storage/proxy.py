"""Репозитории, читающие активный UoW из contextvar на каждом вызове."""
from storage.current import current


class JobsProxy:
    def add(self, job, *, room_id=None, topic=None, correlation_id=None):
        return current().jobs.add(job, room_id=room_id, topic=topic, correlation_id=correlation_id)

    def get(self, job_id):
        return current().jobs.get(job_id)

    def list_by_owner(self, owner_id):
        return current().jobs.list_by_owner(owner_id)

    def find_conflict(self, start_at, end_at, *, exclude=None, room_id=None):
        return current().jobs.find_conflict(start_at, end_at, exclude=exclude, room_id=room_id)

    def reschedule(self, job, *, start_at, end_at, correlation_id=None):
        return current().jobs.reschedule(job, start_at=start_at, end_at=end_at,
                                         correlation_id=correlation_id)

    def update_state(self, job, **kw):
        return current().jobs.update_state(job, **kw)

    def get_version(self, job_id):
        return current().jobs.get_version(job_id)


class RoomsProxy:
    def get(self, room_id):
        return current().rooms.get(room_id)

    def list_available(self):
        return current().rooms.list_available()
        
class SuggestionsProxy:
    def __init__(self):
        pass
    def add(self, s):
        from storage.current import current
        return current().suggestions.add(s)
    def get(self, sid):
        from storage.current import current
        return current().suggestions.get(sid)
    def get_by_job(self, job_id, attempt=1):
        from storage.current import current
        return current().suggestions.get_by_job(job_id, attempt)
    def add_decision(self, d):
        from storage.current import current
        return current().suggestions.add_decision(d)
    def get_decision(self, sid):
        from storage.current import current
        return current().suggestions.get_decision(sid)
    def mark_decided(self, sid):
        from storage.current import current
        return current().suggestions.mark_decided(sid)
