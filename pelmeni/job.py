"""Job — бронь по диаграмме из docs/architecture.md, без HTTP и БД."""

from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4


class JobState(str, Enum):
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"


class JobError(ValueError):
    """Явная доменная ошибка; транспортный слой сам выбирает HTTP-ответ."""

    def __init__(self, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.field = field


def _check_time(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise JobError("INVALID_PARAMETERS", "Нужно время с часовым поясом.", field)


class Job:
    """Изменяет статус только через доменные команды.

    now передаёт доверенный вызывающий код, а не пользовательский запрос.
    Проверка доступности комнаты и пересечений — ответственность будущих Tool.
    """

    __slots__ = ("__id", "__owner_id", "__start_at", "__end_at", "__state", "__room_id", "__topic")

    def __init__(
        self, *, owner_id: UUID, start_at: datetime, end_at: datetime,
        now: datetime, job_id: UUID | None = None,
        room_id: UUID | None = None, topic: str = "",
    ):
        for field, value in (("start_at", start_at), ("end_at", end_at), ("now", now)):
            _check_time(value, field)
        if not isinstance(owner_id, UUID):
            raise JobError("INVALID_PARAMETERS", "Нужен UUID автора.", "owner_id")
        if job_id is not None and not isinstance(job_id, UUID):
            raise JobError("INVALID_PARAMETERS", "Нужен UUID брони.", "job_id")
        if end_at <= start_at:
            raise JobError("INVALID_INTERVAL", "Конец должен быть позже начала.", "end_at")
        if start_at < now:
            raise JobError("START_IN_PAST", "Начало бронирования в прошлом.", "start_at")
        self.__id = job_id if job_id is not None else uuid4()
        self.__owner_id = owner_id
        self.__start_at = start_at
        self.__end_at = end_at
        self.__state = JobState.PENDING_CONFIRMATION
        self.__room_id = room_id
        self.__topic = topic

    @property
    def room_id(self) -> UUID | None:
        return self.__room_id

    @property
    def topic(self) -> str:
        return self.__topic

    @property
    def id(self) -> UUID:
        return self.__id

    @property
    def owner_id(self) -> UUID:
        return self.__owner_id

    @property
    def start_at(self) -> datetime:
        return self.__start_at

    @property
    def end_at(self) -> datetime:
        return self.__end_at

    @property
    def state(self) -> JobState:
        return self.__state

    def _require_state(self, *allowed: JobState) -> None:
        if self.__state not in allowed:
            raise JobError("INVALID_STATE", f"Операция невозможна из {self.__state.value}.")

    def _require_owner(self, actor_id: UUID) -> None:
        if actor_id != self.__owner_id:
            raise JobError("FORBIDDEN", "Изменять бронь может только её автор.")

    def confirm(self, *, actor_id: UUID, now: datetime) -> None:
        self._require_owner(actor_id)
        self._require_state(JobState.PENDING_CONFIRMATION)
        _check_time(now, "now")
        if now >= self.__start_at:
            raise JobError("CONFIRMATION_EXPIRED", "Время подтверждения истекло.")
        self.__state = JobState.CONFIRMED

    def cancel(self, *, actor_id: UUID, now: datetime) -> None:
        self._require_owner(actor_id)
        if self.__state == JobState.CANCELLED:
            raise JobError("ALREADY_CANCELLED", "Бронь уже отменена.")
        self._require_state(JobState.PENDING_CONFIRMATION, JobState.CONFIRMED)
        _check_time(now, "now")
        if self.__state == JobState.CONFIRMED and now >= self.__start_at:
            raise JobError("MEETING_STARTED", "Встреча уже началась, отмена невозможна.")
        self.__state = JobState.CANCELLED

    def expire(self, *, now: datetime) -> None:
        """Команда Scheduler: отменить неподтверждённую бронь при начале."""
        self._require_state(JobState.PENDING_CONFIRMATION)
        _check_time(now, "now")
        if now < self.__start_at:
            raise JobError("INVALID_STATE", "Время начала ещё не наступило.")
        self.__state = JobState.CANCELLED

    def complete(self, *, now: datetime) -> None:
        """Команда Scheduler: завершить подтверждённую бронь по окончании."""
        self._require_state(JobState.CONFIRMED)
        _check_time(now, "now")
        if now < self.__end_at:
            raise JobError("INVALID_STATE", "Встреча ещё не закончилась.")
        self.__state = JobState.COMPLETED

    def reschedule(self, *, new_start_at: datetime, new_end_at: datetime,
                   now: datetime, room_id: UUID | None = None) -> None:
        """Перенос: только из PENDING_CONFIRMATION или CONFIRMED.

        Валидация интервала и «не в прошлом» уже сделана Tool'ом;
        здесь — доменный инвариант состояния.
        """
        self._require_state(JobState.PENDING_CONFIRMATION, JobState.CONFIRMED)
        _check_time(new_start_at, "start_at")
        _check_time(new_end_at, "end_at")
        _check_time(now, "now")
        if new_end_at <= new_start_at:
            raise JobError("INVALID_INTERVAL", "Конец должен быть позже начала.",
                           "end_at")
        if new_start_at < now:
            raise JobError("START_IN_PAST", "Начало бронирования в прошлом.",
                           "start_at")
        if room_id is not None and not isinstance(room_id, UUID):
            raise JobError("INVALID_PARAMETERS", "Нужен UUID комнаты.", "room_id")
        self.__start_at = new_start_at
        self.__end_at = new_end_at
        if room_id is not None:
            self.__room_id = room_id

    @classmethod
    def rehydrate(cls, *, job_id: UUID, owner_id: UUID,
                  start_at: datetime, end_at: datetime,
                  state: JobState, room_id: UUID | None = None,
                  topic: str = "") -> "Job":
        """Восстановить бронь из хранилища без проверок «создания».

        Инварианты, не зависящие от now, сохраняются; now-зависимые
        проверки (start_at < now, start_at = now) при чтении не применяются.
        """
        _check_time(start_at, "start_at")
        _check_time(end_at, "end_at")
        if not isinstance(job_id, UUID) or not isinstance(owner_id, UUID):
            raise JobError("INVALID_PARAMETERS", "Некорректный идентификатор.")
        if not isinstance(state, JobState):
            raise JobError("INVALID_STATE", "Неизвестное состояние брони.")
        if end_at <= start_at:
            raise JobError("INVALID_INTERVAL",
                           "Конец должен быть позже начала.", "end_at")
        obj = cls.__new__(cls)
        obj._Job__id = job_id
        obj._Job__owner_id = owner_id
        obj._Job__start_at = start_at
        obj._Job__end_at = end_at
        obj._Job__state = state
        obj._Job__room_id = room_id
        obj._Job__topic = topic
        return obj
