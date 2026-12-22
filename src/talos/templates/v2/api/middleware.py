"""请求链路追踪中间件、全局异常处理器与 Bearer 鉴权依赖。"""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request
from loguru import logger
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from api.deps import get_trace_id
from api.schemas import BaseResponse
from domain.errors import (
    AUTH_ERROR_AUTH_FAILED,
    AUTH_ERROR_INVALID_TOKEN,
    COMMON_ERROR_INTERNAL_ERROR,
    COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR,
    COMMON_ERROR_SERVICE_INIT_FAILED,
    BusinessError,
    get_error_message,
)
from infrastructure.logging import reset_trace_id, set_trace_id


class RequestTraceMiddleware(BaseHTTPMiddleware):
    """为请求绑定 trace_id 到状态、日志上下文与响应头。"""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        incoming = (request.headers.get("X-Trace-ID") or "").strip()
        trace_id = incoming or str(uuid4())
        request.state.trace_id = trace_id
        token = set_trace_id(trace_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            response.headers["X-Trace-ID"] = trace_id
            duration_ms = int((time.perf_counter() - started) * 1000)
            log_fn = logger.debug if request.url.path == "/health" else logger.info
            log_fn(
                "http_request_completed method={} path={} status={} duration_ms={}",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
            return response
        finally:
            reset_trace_id(token)


async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = get_trace_id(request)
    if isinstance(exc, BusinessError):
        body = BaseResponse.error(
            exc.code, exc.message, trace_id=trace_id, details=exc.details or None
        ).model_dump()
        return JSONResponse(status_code=200, content=body)
    if isinstance(exc, ValueError):
        code = COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR
        message = str(exc) or get_error_message(code)
        body = BaseResponse.error(code, message, trace_id=trace_id).model_dump()
        return JSONResponse(status_code=200, content=body)
    if isinstance(exc, HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=dict(exc.headers) if exc.headers else None,
        )
    logger.opt(exception=exc).error(
        "Unhandled exception occurred trace_id={} path={}", trace_id, request.url.path
    )
    body = BaseResponse.error(
        COMMON_ERROR_INTERNAL_ERROR,
        get_error_message(COMMON_ERROR_INTERNAL_ERROR),
        trace_id=trace_id,
    ).model_dump()
    return JSONResponse(status_code=500, content=body)


def _resolve_auth_components(state: Any) -> tuple[Any, Any]:
    settings = getattr(state, "settings", None)
    container = getattr(state, "container", None)
    if settings is None and container is not None:
        settings = getattr(container, "settings", None)
    auth_service = getattr(state, "auth_service", None)
    if auth_service is None and container is not None:
        auth_service = getattr(container, "auth_service", None)
    return settings, auth_service


def _extract_bearer_token(auth_header: str) -> str:
    if not auth_header.startswith("Bearer "):
        return ""
    return auth_header.split(" ", 1)[1].strip()


async def require_auth(request: Request) -> None:
    """在 AUTH_ENABLED=true 时强制校验 Bearer 令牌的 FastAPI 依赖。"""
    settings, auth_service = _resolve_auth_components(request.app.state)
    if settings is None or not bool(getattr(settings, "auth_enabled", False)):
        return

    if auth_service is None:
        raise HTTPException(
            status_code=500,
            detail=get_error_message(COMMON_ERROR_SERVICE_INIT_FAILED),
        )

    token = _extract_bearer_token(request.headers.get("Authorization") or "")
    if not token:
        raise HTTPException(
            status_code=401,
            detail=get_error_message(AUTH_ERROR_AUTH_FAILED),
        )
    payload = auth_service.verify_token(token)
    if payload is None:
        raise HTTPException(
            status_code=401,
            detail=get_error_message(AUTH_ERROR_INVALID_TOKEN),
        )
    request.state.user_id = payload.user_id
    request.state.username = payload.username
    request.state.permissions = payload.permissions
