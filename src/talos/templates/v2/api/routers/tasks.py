"""统一任务创建、文件上传创建与状态查询路由。"""

from __future__ import annotations

import json
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile

from api.deps import get_container, get_trace_id
from api.middleware import require_auth
from api.schemas import BaseResponse, UnifiedTaskCreateRequest
from domain.errors import FILE_ERROR_TOO_LARGE, BusinessError, invalid_param_error

_UPLOAD_CHUNK_SIZE = 64 * 1024

task_router = APIRouter(
    prefix="/agents/task",
    tags=["agents-task"],
    dependencies=[Depends(require_auth)],
)


async def read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        # max_bytes <= 0 表示不限制大小
        if max_bytes > 0 and total > max_bytes:
            raise BusinessError(FILE_ERROR_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_metadata(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise invalid_param_error("metadata 解析失败") from exc
    if not isinstance(parsed, dict):
        raise invalid_param_error("metadata 必须为 JSON 对象")
    return cast(dict[str, Any], parsed)


@task_router.post("/create", response_model=BaseResponse)
async def create_task(
    request: Request, payload: UnifiedTaskCreateRequest
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    task_id = await container.task_service.create_task(
        payload.task_type, payload.metadata, trace_id=trace_id
    )
    return BaseResponse.success({"task_id": task_id}, trace_id=trace_id)


@task_router.post("/create/upload", response_model=BaseResponse)
async def create_task_with_file(
    request: Request,
    task_type: Annotated[str, Form(description="任务类型标识")],
    file: Annotated[UploadFile, File(description="上传文件")],
    metadata: Annotated[str, Form(description="业务参数 JSON 字符串")] = "{}",
) -> BaseResponse:
    trace_id = get_trace_id(request)
    parsed = _parse_metadata(metadata)
    container = get_container(request)
    max_bytes = container.settings.max_upload_size_mb * 1024 * 1024
    content = await read_upload_limited(file, max_bytes)
    task_id = await container.task_service.create_task_with_file(
        task_type,
        parsed,
        filename=file.filename or "",
        content=content,
        trace_id=trace_id,
    )
    return BaseResponse.success({"task_id": task_id}, trace_id=trace_id)


@task_router.get("/query", response_model=BaseResponse)
async def query_task(
    request: Request,
    task_id: Annotated[str, Query(description="任务 ID")],
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    code, msg, data = await container.task_service.query_task(task_id)
    return BaseResponse(code=code, msg=msg, data=data, trace_id=trace_id)
