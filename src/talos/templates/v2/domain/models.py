"""跨 API、应用层与基础设施层共享的核心领域模型。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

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
