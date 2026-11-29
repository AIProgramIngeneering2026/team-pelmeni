import contextvars

_current_uow: contextvars.ContextVar = contextvars.ContextVar(
    "current_uow", default=None
)

def set_current(uow):
    return _current_uow.set(uow)

def reset_current(token):
    _current_uow.reset(token)

def current():
    uow = _current_uow.get()
    if uow is None:
        raise RuntimeError("No active UnitOfWork")
    return uow
