"""服务就绪健康检查路由。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger

from api.schemas import HealthResponse

health_router = APIRouter(tags=["health"])


async def _check_queue(queue_runtime: Any) -> bool:
    try:
        connector = queue_runtime.app.connector
        queue_pool = getattr(connector, "pool", None)
        if queue_pool is None:
            return False
        async with queue_pool.connection() as conn:
            await conn.execute("SELECT 1")
        return True
    except Exception as exc:  # noqa: BLE001 - 健康检查需汇报任意故障
        logger.warning("Queue health check failed: {}", exc)
        return False


async def evaluate_health(app_state: Any) -> tuple[HealthResponse, int]:
    container = getattr(app_state, "container", None)
    checks: dict[str, Any] = {
        "startup": container is not None,
        "postgres": False,
        "queue": False,
    }
    if container is None:
        return HealthResponse(status="not_ready", checks=checks), 503

    checks["postgres"] = await container.db_pool.ping()
    checks["queue"] = await _check_queue(container.queue_runtime)
    ready = bool(checks["startup"] and checks["postgres"] and checks["queue"])
    status: Literal["ready", "not_ready"] = "ready" if ready else "not_ready"
    return HealthResponse(status=status, checks=checks), (200 if ready else 503)


@health_router.get(
    "/health",
    summary="Service readiness check",
    response_model=HealthResponse,
    responses={503: {"description": "Service not ready", "model": HealthResponse}},
)
async def health(request: Request) -> JSONResponse:
    body, status_code = await evaluate_health(request.app.state)
    return JSONResponse(status_code=status_code, content=body.model_dump())
