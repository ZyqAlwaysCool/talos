"""智能体能力目录应用服务：基于 AgentRegistry 自动聚合上游工具发现契约。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from application.registry import AgentRegistry, AgentSpec
from domain.models import (
    AgentCapabilityDescriptor,
    AgentCatalog,
    AgentExampleItem,
    AgentExecutionCapability,
    EndpointSpec,
    FileUploadCapability,
    ServiceCatalogInfo,
    ServiceInvocationContract,
)
from infrastructure.config import AppSettings

CATALOG_PROTOCOL_VERSION = "1.0"
_REF_PREFIX = "#/$defs/"


def _resolve_ref(
    node: dict[str, Any],
    defs: dict[str, Any],
    seen: frozenset[str],
) -> dict[str, Any]:
    """将局部 `$ref` 内联展开，避免上游大模型工具调用因不兼容 `$defs` 失败。"""
    ref = str(node.get("$ref") or "")
    if not ref.startswith(_REF_PREFIX):
        return node
    def_name = ref[len(_REF_PREFIX) :]
    if def_name in seen or def_name not in defs:
        return node
    resolved = _resolve_node(defs[def_name], defs, seen | {def_name})
    if not isinstance(resolved, dict):
        return node
    merged = dict(resolved)
    for key, value in node.items():
        if key != "$ref":
            merged[key] = _resolve_node(value, defs, seen)
    return merged


def _resolve_node(
    node: Any,
    defs: dict[str, Any],
    seen: frozenset[str],
) -> Any:
    """递归展开 JSON Schema 节点中的 `$ref` 引用。"""
    if isinstance(node, list):
        return [_resolve_node(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _resolve_ref(node, defs, seen)
    return {
        key: _resolve_node(value, defs, seen)
        for key, value in node.items()
        if key != "$defs"
    }


def _strip_hidden_fields(
    schema: dict[str, Any], hidden_fields: Sequence[str]
) -> dict[str, Any]:
    """剔除服务端注入或显式标记 x-internal 的顶层属性，避免上游误传内部字段。"""
    hidden = set(hidden_fields)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return schema

    cleaned_props: dict[str, Any] = {}
    removed_names: set[str] = set()
    for name, prop_schema in properties.items():
        is_internal = isinstance(prop_schema, dict) and bool(prop_schema.get("x-internal"))
        if name in hidden or is_internal:
            removed_names.add(name)
            continue
        cleaned_props[name] = prop_schema

    result = dict(schema)
    result["properties"] = cleaned_props
    raw_required = result.get("required")
    if isinstance(raw_required, list):
        kept = [item for item in raw_required if item not in removed_names]
        if kept:
            result["required"] = kept
        else:
            result.pop("required", None)
    return result


def export_json_schema(
    model_cls: type[BaseModel], *, hidden_fields: Sequence[str] = ()
) -> dict[str, Any]:
    """将 Pydantic 模型导出为 `$ref` 已展开、内部字段已清理的标准 JSON Schema。"""
    raw = model_cls.model_json_schema()
    raw_defs = raw.pop("$defs", None)
    defs = raw_defs if isinstance(raw_defs, dict) else {}
    resolved = _resolve_node(raw, defs, frozenset())
    schema = dict(resolved) if isinstance(resolved, dict) else {}
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return _strip_hidden_fields(schema, hidden_fields)


def _compute_catalog_hash(payload: dict[str, Any]) -> str:
    """对目录内容计算稳定短哈希，供上游 ETag 与工具清单热刷新感知使用。"""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


class CatalogService:
    """对外提供编排引擎服务元信息、调用契约与全量/单条智能体能力目录。"""

    def __init__(self, registry: AgentRegistry, settings: AppSettings) -> None:
        self._registry = registry
        self._settings = settings

    def _build_service_info(self) -> ServiceCatalogInfo:
        return ServiceCatalogInfo(
            name=self._settings.service_name,
            version=self._settings.service_version,
            description=self._settings.service_description,
            auth_required=self._settings.auth_enabled,
            thinking_stream_enabled=self._settings.thinking_stream_enabled,
            max_upload_size_mb=self._settings.max_upload_size_mb,
        )

    def _build_invocation_contract(self) -> ServiceInvocationContract:
        thinking_endpoint = (
            EndpointSpec(
                method="GET",
                path="/agents/thinking/stream",
                query_param="task_id",
            )
            if self._settings.thinking_stream_enabled
            else None
        )
        return ServiceInvocationContract(
            create=EndpointSpec(method="POST", path="/agents/task/create"),
            create_with_file=EndpointSpec(method="POST", path="/agents/task/create/upload"),
            query=EndpointSpec(
                method="GET", path="/agents/task/query", query_param="task_id"
            ),
            cancel=EndpointSpec(method="POST", path="/agents/task/cancel"),
            thinking_stream=thinking_endpoint,
        )

    def _build_descriptor(self, spec: AgentSpec) -> AgentCapabilityDescriptor:
        file_upload = (
            FileUploadCapability(
                required=spec.file_upload_spec.required,
                description=spec.file_upload_spec.description,
                accepted_extensions=list(spec.file_upload_spec.accepted_extensions),
            )
            if spec.supports_file_upload and spec.file_upload_spec is not None
            else None
        )
        input_mode = "multipart_file" if spec.supports_file_upload else "json"
        return AgentCapabilityDescriptor(
            task_type=spec.task_type,
            display_name=spec.display_name,
            version=spec.version,
            description=spec.description,
            when_to_use=spec.when_to_use,
            when_not_to_use=spec.when_not_to_use,
            tags=list(spec.tags),
            input_mode=input_mode,
            file_upload=file_upload,
            execution=AgentExecutionCapability(
                queue_name=spec.queue_name,
                latency_hint=spec.latency_hint,
            ),
            input_schema=export_json_schema(
                spec.input_schema, hidden_fields=spec.internal_input_fields
            ),
            output_schema=export_json_schema(spec.output_schema),
            examples=[
                AgentExampleItem(description=item.description, input=dict(item.input))
                for item in spec.examples
            ],
            exposed_as_tool=spec.exposed_as_tool,
        )

    def build_catalog(
        self,
        *,
        tag: str | None = None,
        include_internal: bool = False,
    ) -> AgentCatalog:
        """构建完整能力目录并附带稳定 catalog_hash。"""
        normalized_tag = (tag or "").strip()
        specs = sorted(
            self._registry.list_specs(include_internal=include_internal),
            key=lambda item: item.task_type,
        )
        if normalized_tag:
            specs = [spec for spec in specs if normalized_tag in spec.tags]

        service_info = self._build_service_info()
        invocation = self._build_invocation_contract()
        agents = [self._build_descriptor(spec) for spec in specs]
        hash_payload = {
            "protocol_version": CATALOG_PROTOCOL_VERSION,
            "service": service_info.model_dump(),
            "invocation": invocation.model_dump(),
            "agents": [agent.model_dump() for agent in agents],
        }
        return AgentCatalog(
            protocol_version=CATALOG_PROTOCOL_VERSION,
            catalog_hash=_compute_catalog_hash(hash_payload),
            service=service_info,
            invocation=invocation,
            agents=agents,
        )

    def get_agent_capability(
        self,
        task_type: str,
        *,
        include_internal: bool = False,
    ) -> AgentCapabilityDescriptor | None:
        """按 task_type 查询单个智能体的对外能力描述。"""
        spec = self._registry.get(task_type)
        if spec is None:
            return None
        if not include_internal and not spec.exposed_as_tool:
            return None
        return self._build_descriptor(spec)
