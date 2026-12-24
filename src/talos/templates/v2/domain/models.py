"""跨 API、应用层与基础设施层共享的核心领域模型。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_timestamp() -> int:
    return int(time.time())


class TaskStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NOTFOUND = "not_found"


class TaskRecord(BaseModel):
    task_id: str
    task_type: str
    status: TaskStatus = TaskStatus.PENDING
    queue_name: str = "interactive"
    job_id: int | None = None
    trace_id: str = ""
    progress: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    failed_reason: str = ""
    error_message: str = ""
    error_details: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime = Field(default_factory=_utc_now)


class TaskListQuery(BaseModel):
    task_type: str | None = None
    status: TaskStatus | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=100)


class TaskStatistics(BaseModel):
    total_tasks: int = 0
    pending_tasks: int = 0
    processing_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    cancelled_tasks: int = 0
    avg_execution_time: float = 0.0
    success_rate: float = 0.0


class ThinkingEvent(BaseModel):
    """兼容 V1 SSE 协议的 16 字段思维链事件模型。"""

    event: str
    task_id: str = ""
    agent_name: str = ""
    workflow_name: str = ""
    node_name: str = ""
    node_display_name: str = ""
    prompt_name: str = ""
    trace_id: str = ""
    run_id: str = ""
    attempt: int = 1
    node_exec_id: str = ""
    parent_node_exec_id: str = ""
    node_seq: int = 0
    node_type: str = ""
    ts: int = Field(default_factory=_utc_timestamp)
    payload: dict[str, Any] = Field(default_factory=dict)


class ThinkingEventRecord(BaseModel):
    seq: int
    task_id: str
    run_id: str = ""
    attempt: int = 1
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)


class AuthUser(BaseModel):
    user_id: str
    username: str
    password_hash: str
    is_active: bool = True
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


def generate_task_id(prefix: str = "task") -> str:
    """按 UTC 时间生成 `{prefix}_{YYYYMMDD}_{HHMMSS}_{uuid8}` 格式的任务 ID。"""
    now = datetime.now(timezone.utc)
    suffix = uuid.uuid4().hex[:8]
    return f"{prefix}_{now:%Y%m%d}_{now:%H%M%S}_{suffix}"


class EndpointSpec(BaseModel):
    """通用任务调用端点描述。"""

    method: Literal["GET", "POST"]
    path: str
    query_param: str | None = None


class ServiceInvocationContract(BaseModel):
    """上游调度本编排引擎的通用异步调用契约。"""

    mode: Literal["async_task"] = "async_task"
    create: EndpointSpec
    create_with_file: EndpointSpec
    query: EndpointSpec
    cancel: EndpointSpec
    thinking_stream: EndpointSpec | None = None


class ServiceCatalogInfo(BaseModel):
    """编排引擎服务级元信息。"""

    name: str
    version: str
    description: str = ""
    auth_required: bool = False
    thinking_stream_enabled: bool = False
    max_upload_size_mb: int = 0


class FileUploadCapability(BaseModel):
    """支持文件上传的智能体上传能力声明。"""

    required: bool = True
    description: str
    accepted_extensions: list[str] = Field(default_factory=list)


class AgentExecutionCapability(BaseModel):
    """智能体运行调度特征。"""

    queue_name: str
    latency_hint: Literal["realtime", "short", "long"] = "short"


class AgentExampleItem(BaseModel):
    """上游主 Agent 参考的典型入参示例。"""

    description: str
    input: dict[str, Any] = Field(default_factory=dict)


class AgentCapabilityDescriptor(BaseModel):
    """单个业务智能体的对外能力描述（供上游封装为工具调用）。"""

    task_type: str
    display_name: str
    version: str = "1.0.0"
    description: str
    when_to_use: str = ""
    when_not_to_use: str = ""
    tags: list[str] = Field(default_factory=list)
    input_mode: Literal["json", "multipart_file"] = "json"
    file_upload: FileUploadCapability | None = None
    execution: AgentExecutionCapability
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    examples: list[AgentExampleItem] = Field(default_factory=list)
    exposed_as_tool: bool = True


class AgentCatalog(BaseModel):
    """编排引擎完整智能体能力目录响应模型。"""

    protocol_version: str = "1.0"
    catalog_hash: str
    service: ServiceCatalogInfo
    invocation: ServiceInvocationContract
    agents: list[AgentCapabilityDescriptor] = Field(default_factory=list)
