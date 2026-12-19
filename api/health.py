"""HTTP-пробы процесса и обязательного хранилища."""
from typing import Callable, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])
# Проверка обязана завершаться за ограниченное время и освобождать соединение.
ReadinessCheck = Callable[[], None]


class HealthStatus(BaseModel):
    status: Literal["alive", "ready", "not_ready"]


@router.get("/live", response_model=HealthStatus)
def liveness():
    """Процесс обслуживает HTTP. БД и внешние поставщики не вызываются."""
    return {"status": "alive"}


@router.get("/ready", response_model=HealthStatus,
            responses={503: {"model": HealthStatus, "description": "Хранилище недоступно"}})
def readiness(request: Request):
    """Проверяем обязательную БД заново на каждом запросе, без кеша отказов."""
    request.state.operation = "health.readiness"
    check = getattr(request.app.state, "readiness_check", None)
    if check is None:
        request.state.error_code = "READINESS_NOT_CONFIGURED"
        return JSONResponse(status_code=503, content={"status": "not_ready"},
                            headers={"Cache-Control": "no-store"})
    try:
        check()
    except Exception:
        # Не раскрываем DSN, путь, SQL или текст исключения в HTTP и журнале.
        request.state.error_code = "DATABASE_UNAVAILABLE"
        return JSONResponse(status_code=503, content={"status": "not_ready"},
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(content={"status": "ready"}, headers={"Cache-Control": "no-store"})
