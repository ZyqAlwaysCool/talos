"""统一思维链 SSE 流式推送路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from api.deps import get_container, get_trace_id
from api.middleware import require_auth

thinking_router = APIRouter(
    prefix="/agents",
    tags=["agents-thinking"],
    dependencies=[Depends(require_auth)],
)


@thinking_router.get(
    "/thinking/stream",
    summary="订阅任务思维链流（通用）",
    description="按任务 ID 实时订阅各业务 agent 的 LLM 思维链事件",
)
async def stream_task_thinking(
    request: Request,
    task_id: Annotated[str, Query(description="任务 ID")],
) -> StreamingResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    event_generator = container.thinking_service.stream_task_thinking(
        task_id, trace_id=trace_id
    )
    return StreamingResponse(
        event_generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
