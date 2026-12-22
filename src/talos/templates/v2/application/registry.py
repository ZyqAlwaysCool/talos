"""智能体任务类型注册表与声明式规格定义。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from domain.models import TaskRecord

if TYPE_CHECKING:
    from application.task_runner import TaskExecutionContext


@dataclass(frozen=True)
class AgentSpec:
    """单个业务智能体任务类型的声明式契约。"""

    task_type: str
    queue_name: str
    id_prefix: str = ""
    supports_file_upload: bool = False
    validate_input: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    prepare_input: Callable[[dict[str, Any], Any], Awaitable[dict[str, Any]]] | None = None
    build_query_detail: Callable[
        [TaskRecord, list[dict[str, Any]], list[dict[str, Any]]],
        dict[str, Any],
    ] = field(kw_only=True)
    execute: Callable[[TaskExecutionContext], Awaitable[dict[str, Any]]] = field(
        kw_only=True
    )

    def __post_init__(self) -> None:
        # id_prefix 未显式指定时默认等于 task_type
        if not self.id_prefix:
            object.__setattr__(self, "id_prefix", self.task_type)


class AgentRegistry:
    """按 task_type 与 id_prefix 索引的内存智能体规格注册表。"""

    def __init__(self) -> None:
        self._specs: dict[str, AgentSpec] = {}

    def register(self, spec: AgentSpec) -> None:
        if not spec.task_type:
            raise ValueError("task_type must not be empty")
        if not spec.queue_name:
            raise ValueError("queue_name must not be empty")
        self._specs[spec.task_type] = spec

    def get(self, task_type: str) -> AgentSpec | None:
        return self._specs.get(task_type)

    def resolve_by_task_id(self, task_id: str) -> tuple[str, AgentSpec] | None:
        """按最长 id_prefix 前缀匹配解析 task_id（前缀需完全匹配或紧跟 '_'）。"""
        if not task_id:
            return None
        best_prefix: str | None = None
        best_spec: AgentSpec | None = None
        best_len = -1
        for spec in self._specs.values():
            prefix = spec.id_prefix
            if (task_id == prefix or task_id.startswith(f"{prefix}_")) and len(prefix) > best_len:
                best_len = len(prefix)
                best_prefix = prefix
                best_spec = spec
        if best_prefix is None or best_spec is None:
            return None
        return best_prefix, best_spec

    def list_specs(self) -> list[AgentSpec]:
        return list(self._specs.values())
