"""上游智能体能力发现目录路由（基于 AgentRegistry 自动聚合）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from api.deps import get_container, get_trace_id
from api.middleware import require_auth
from api.schemas import BaseResponse
from domain.errors import invalid_param_error

catalog_router = APIRouter(
    prefix="/agents",
    tags=["agents-catalog"],
    dependencies=[Depends(require_auth)],
)


@catalog_router.get(
    "/catalog",
    response_model=BaseResponse,
    summary="获取智能体能力目录",
    description="拉取当前服务已注册智能体的能力说明、输入输出 JSON Schema 与通用异步调用契约",
)
async def get_agent_catalog(
    request: Request,
    response: Response,
    tag: Annotated[str | None, Query(description="按能力标签过滤")] = None,
    include_internal: Annotated[
        bool, Query(description="是否包含未对外暴露为工具的内部智能体")
    ] = False,
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    catalog = container.catalog_service.build_catalog(
        tag=tag,
        include_internal=include_internal,
    )
    response.headers["ETag"] = f'"{catalog.catalog_hash}"'
    return BaseResponse.success(catalog.model_dump(), trace_id=trace_id)


@catalog_router.get(
    "/catalog/{task_type}",
    response_model=BaseResponse,
    summary="获取单个智能体能力描述",
    description="按 task_type 拉取单个智能体的完整能力契约与输入输出 JSON Schema",
)
async def get_agent_capability(
    request: Request,
    task_type: str,
    include_internal: Annotated[
        bool, Query(description="是否允许查询未对外暴露的内部智能体")
    ] = False,
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    descriptor = container.catalog_service.get_agent_capability(
        task_type,
        include_internal=include_internal,
    )
    if descriptor is None:
        raise invalid_param_error(f"未注册或未对外暴露的 task_type: {task_type}")
    return BaseResponse.success(descriptor.model_dump(), trace_id=trace_id)
