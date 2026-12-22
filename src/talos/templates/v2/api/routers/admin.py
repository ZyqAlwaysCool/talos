"""任务管理与统计路由（全仓统一成功返回 code=0）。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from api.deps import get_container, get_trace_id
from api.middleware import require_auth
from api.schemas import BaseResponse, CancelTaskRequest
from domain.errors import invalid_param_error
from domain.models import TaskListQuery, TaskRecord, TaskStatus

admin_router = APIRouter(
    prefix="/agents/task",
    tags=["agents-admin"],
    dependencies=[Depends(require_auth)],
)


def _resolve_status(status: str | None) -> TaskStatus | None:
    if not status:
        return None
    try:
        return TaskStatus(status)
    except ValueError as exc:
        raise invalid_param_error(f"无效的任务状态: {status}") from exc


def _serialize_task(task: TaskRecord) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "status": task.status.value,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


@admin_router.get("/statistics", response_model=BaseResponse)
async def get_task_statistics(
    request: Request,
    task_type: Annotated[str | None, Query(description="任务类型")] = None,
    days: Annotated[int, Query(description="统计天数范围", ge=1, le=365)] = 7,
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    stats = await container.task_service.get_statistics(task_type or None, days)
    return BaseResponse.success(stats.model_dump(), trace_id=trace_id)


@admin_router.get("/queue-stats", response_model=BaseResponse)
async def get_queue_stats(request: Request) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    queues = await container.task_service.get_queue_stats()
    return BaseResponse.success({"queues": queues}, trace_id=trace_id)


@admin_router.get("/list", response_model=BaseResponse)
async def list_tasks(
    request: Request,
    task_type: Annotated[str | None, Query(description="任务类型")] = None,
    status: Annotated[str | None, Query(description="任务状态")] = None,
    offset: Annotated[int, Query(ge=0, description="分页偏移")] = 0,
    limit: Annotated[int, Query(ge=1, le=100, description="每页条数")] = 10,
) -> BaseResponse:
    trace_id = get_trace_id(request)
    status_enum = _resolve_status(status)
    container = get_container(request)
    query = TaskListQuery(
        task_type=task_type or None,
        status=status_enum,
        offset=offset,
        limit=limit,
    )
    tasks = await container.task_service.list_tasks(query)
    items = [_serialize_task(task) for task in tasks]
    return BaseResponse.success(
        {"items": items, "offset": offset, "limit": limit},
        trace_id=trace_id,
    )


@admin_router.post("/cancel", response_model=BaseResponse)
async def cancel_task(
    request: Request,
    body: CancelTaskRequest,
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    cancelled = await container.task_service.cancel_task(body.task_id)
    return BaseResponse.success({"cancelled": cancelled}, trace_id=trace_id)
