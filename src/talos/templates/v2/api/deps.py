"""FastAPI 共享请求依赖与容器状态访问函数。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fastapi import Request

if TYPE_CHECKING:
    from api.app import AppContainer


def get_container(request: Request) -> AppContainer:
    return cast("AppContainer", request.app.state.container)


def get_trace_id(request: Request) -> str:
    return str(getattr(request.state, "trace_id", "") or "")
