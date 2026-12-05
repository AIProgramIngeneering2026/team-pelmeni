import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pelmeni.job import Job, JobError, JobState


class JobTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 22, 9, tzinfo=timezone.utc)
        self.start = self.now + timedelta(hours=1)
        self.end = self.start + timedelta(hours=1)
        self.owner = uuid4()
        self.job = self.make_job()

    def make_job(self, **overrides):
        fields = dict(owner_id=self.owner, start_at=self.start, end_at=self.end, now=self.now)
        fields.update(overrides)
        return Job(**fields)

    def command(self, name, *, job=None, now=None, actor=None):
        job = self.job if job is None else job
        kwargs = {"now": self.now if now is None else now}
        if name in ("confirm", "cancel"):
            kwargs["actor_id"] = self.owner if actor is None else actor
        getattr(job, name)(**kwargs)

    def assert_transition_rejected(self, state, command, code):
        """Параметризованная проверка недопустимых переходов."""
        job = self.make_job()
        if state == JobState.CONFIRMED:
            job.confirm(actor_id=self.owner, now=self.now)
        elif state == JobState.CANCELLED:
            job.cancel(actor_id=self.owner, now=self.now)
        elif state == JobState.COMPLETED:
            job.confirm(actor_id=self.owner, now=self.now)
            job.complete(now=self.end)

        with self.assertRaises(JobError) as caught:
            if command == "confirm":
                job.confirm(actor_id=self.owner, now=self.now)
            elif command == "cancel":
                job.cancel(actor_id=self.owner, now=self.now)
            elif command == "complete":
                job.complete(now=self.end)
            elif command == "expire":
                job.expire(now=self.start - timedelta(minutes=1))

        self.assertEqual(caught.exception.code, code)

    def test_invalid_transitions_are_rejected(self):
        """Параметризованная проверка всех запрещенных переходов.
        Проверяем, что из терминальных состояний (COMPLETED, CANCELLED)
        нельзя перейти ни в какое другое, а также нельзя нарушить порядок.
        """
        cases = [
            (JobState.PENDING_CONFIRMATION, "complete", "INVALID_STATE"),
            (JobState.PENDING_CONFIRMATION, "expire", "INVALID_STATE"),
            (JobState.CONFIRMED, "confirm", "INVALID_STATE"),
            (JobState.CONFIRMED, "expire", "INVALID_STATE"),
            (JobState.CANCELLED, "confirm", "INVALID_STATE"),
            (JobState.CANCELLED, "complete", "INVALID_STATE"),
            (JobState.CANCELLED, "expire", "INVALID_STATE"),
            (JobState.CANCELLED, "cancel", "ALREADY_CANCELLED"),
            (JobState.COMPLETED, "confirm", "INVALID_STATE"),
            (JobState.COMPLETED, "cancel", "INVALID_STATE"),
            (JobState.COMPLETED, "complete", "INVALID_STATE"),
            (JobState.COMPLETED, "expire", "INVALID_STATE"),
        ]

        for state, command, code in cases:
            with self.subTest(state=state, command=command):
                self.assert_transition_rejected(state, command, code)

    def test_normal_lifecycle(self):
        """Обычный путь: создание → подтверждение → завершение."""
        identity = self.job.id
        self.assertEqual(JobState.PENDING_CONFIRMATION, self.job.state)
        self.command("confirm")
        self.assertEqual(JobState.CONFIRMED, self.job.state)
        self.command("complete", now=self.end)
        self.assertEqual(JobState.COMPLETED, self.job.state)
        self.assertEqual(identity, self.job.id)

    def test_author_can_cancel_pending(self):
        self.command("cancel")
        self.assertEqual(JobState.CANCELLED, self.job.state)

    def test_cannot_confirm_at_or_after_start(self):
        """Граничные значения времени: ровно в start_at подтверждать нельзя."""
        for moment in (self.start, self.end):
            with self.subTest(moment=moment):
                self.job = self.make_job()
                with self.assertRaises(JobError) as caught:
                    self.command("confirm", now=moment)
                self.assertEqual("CONFIRMATION_EXPIRED", caught.exception.code)

    def test_naive_time_is_rejected(self):
        """Время без TZ отклоняется на уровне Job (INVALID_PARAMETERS)."""
        for field in ("start_at", "end_at", "now"):
            with self.subTest(field=field), self.assertRaises(JobError) as caught:
                self.make_job(**{field: self.now.replace(tzinfo=None)})
            self.assertEqual("INVALID_PARAMETERS", caught.exception.code)
            self.assertEqual(field, caught.exception.field)


if __name__ == "__main__":
    unittest.main()