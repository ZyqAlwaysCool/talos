"""兼容 V1 协议结构的统一 API 请求与响应模型。"""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field


class BaseResponse(BaseModel):
    code: int = Field(default=0, description="响应状态码，0表示成功，非0表示失败")
    msg: str = Field(default="success", description="响应信息")
    data: str | dict[str, Any] | list[Any] = Field(default="", description="响应数据")
    trace_id: str | None = Field(default=None, description="请求追踪ID")
    timestamp: float = Field(default_factory=time.time, description="响应时间戳")

    @classmethod
    def success(
        cls,
        data: str | dict[str, Any] | list[Any] = "",
        trace_id: str | None = None,
    ) -> BaseResponse:
        return cls(data=data, trace_id=trace_id)

    @classmethod
    def error(
        cls,
        code: int,
        msg: str,
        trace_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> BaseResponse:
        response_data: str | dict[str, Any] = (
            {"error_details": details} if details else ""
        )
        return cls(code=code, msg=msg, data=response_data, trace_id=trace_id)


class UnifiedTaskCreateRequest(BaseModel):
    task_type: str = Field(..., description="任务类型标识，与注册表 key 一致")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="业务域自定义元数据"
    )


class CancelTaskRequest(BaseModel):
    task_id: str = Field(..., description="任务 ID")


class HealthResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, Any] = Field(default_factory=dict)
