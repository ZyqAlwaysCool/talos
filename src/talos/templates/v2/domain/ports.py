"""基础设施与运行时端口协议定义（纯领域层，不导入外层模块）。"""

from __future__ import annotations

from typing import Any, Protocol

from domain.models import TaskRecord, ThinkingEvent


class FileStorage(Protocol):
    async def save(self, filename: str, content: bytes) -> str: ...

    async def read(self, path: str) -> bytes: ...

    async def delete(self, path: str) -> bool: ...

    async def exists(self, path: str) -> bool: ...


class TaskExecutionPort(Protocol):
    """供基础设施 AI 组件（LLMClient/StepTracer）消费的最小任务执行上下文协议。"""

    task: TaskRecord
    attempt: int
    run_id: str
    trace_id: str
    thinking_enabled: bool
    http_client: Any

    async def update_progress(self, progress: int) -> None: ...

    async def record_tokens(self, input_tokens: int, output_tokens: int) -> None: ...

    async def emit_event(self, event: ThinkingEvent) -> None: ...
