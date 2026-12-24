"""智能体任务类型注册表与声明式规格定义。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from domain.models import TaskRecord

if TYPE_CHECKING:
    from application.task_runner import TaskExecutionContext

LatencyHint = Literal["realtime", "short", "long"]
DEFAULT_INTERNAL_INPUT_FIELDS: tuple[str, ...] = ("file_path",)


@dataclass(frozen=True)
class FileUploadSpec:
    """支持文件上传的智能体上传约束声明。"""

    description: str
    required: bool = True
    accepted_extensions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.description.strip():
            raise ValueError("file_upload_spec.description must not be empty")


@dataclass(frozen=True)
class AgentExample:
    """供上游主 Agent 参考的典型调用示例。"""

    description: str
    input: dict[str, Any]

    def __post_init__(self) -> None:
        if not self.description.strip():
            raise ValueError("agent example description must not be empty")


def _is_concrete_model(schema: Any) -> bool:
    return isinstance(schema, type) and issubclass(schema, BaseModel) and schema is not BaseModel


def _validate_required_text_fields(spec: AgentSpec) -> None:
    required_fields = (
        ("task_type", spec.task_type),
        ("queue_name", spec.queue_name),
        ("display_name", spec.display_name),
        ("description", spec.description),
        ("version", spec.version),
    )
    for field_name, value in required_fields:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must not be empty")


def _validate_schemas_and_upload(spec: AgentSpec) -> None:
    if not _is_concrete_model(spec.input_schema):
        raise ValueError("input_schema must be a concrete Pydantic BaseModel subclass")
    if not _is_concrete_model(spec.output_schema):
        raise ValueError("output_schema must be a concrete Pydantic BaseModel subclass")
    if spec.supports_file_upload and spec.file_upload_spec is None:
        raise ValueError("supports_file_upload=True requires file_upload_spec")
    if not spec.supports_file_upload and spec.file_upload_spec is not None:
        raise ValueError("file_upload_spec requires supports_file_upload=True")
    # 在注册边界即验证 JSON Schema 可序列化，避免运行时拉取能力目录失败
    spec.input_schema.model_json_schema()
    spec.output_schema.model_json_schema()


@dataclass(frozen=True)
class AgentSpec:
    """单个业务智能体任务类型的声明式契约（执行调度与上游能力发现唯一事实源）。"""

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
    display_name: str = field(kw_only=True)
    description: str = field(kw_only=True)
    input_schema: type[BaseModel] = field(kw_only=True)
    output_schema: type[BaseModel] = field(kw_only=True)
    when_to_use: str = ""
    when_not_to_use: str = ""
    tags: tuple[str, ...] = ()
    examples: tuple[AgentExample, ...] = ()
    file_upload_spec: FileUploadSpec | None = None
    internal_input_fields: tuple[str, ...] = DEFAULT_INTERNAL_INPUT_FIELDS
    latency_hint: LatencyHint = "short"
    exposed_as_tool: bool = True
    version: str = "1.0.0"

    def __post_init__(self) -> None:
        # id_prefix 未显式指定时默认等于 task_type
        if not self.id_prefix:
            object.__setattr__(self, "id_prefix", self.task_type)
        _validate_required_text_fields(self)
        _validate_schemas_and_upload(self)


class AgentRegistry:
    """按 task_type 与 id_prefix 索引的内存智能体规格注册表。"""

    def __init__(self) -> None:
        self._specs: dict[str, AgentSpec] = {}

    def register(self, spec: AgentSpec) -> None:
        if spec.task_type in self._specs:
            raise ValueError(f"duplicate task_type registration: {spec.task_type}")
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

    def list_specs(self, *, include_internal: bool = True) -> list[AgentSpec]:
        if include_internal:
            return list(self._specs.values())
        return [spec for spec in self._specs.values() if spec.exposed_as_tool]
