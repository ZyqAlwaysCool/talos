"""智能体能力目录与默认入参校验离线契约门禁（无需 PostgreSQL）。"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from agent import register_all_agents
from api.middleware import global_exception_handler
from api.routers.catalog import catalog_router
from application.catalog_service import CATALOG_PROTOCOL_VERSION, CatalogService, export_json_schema
from application.registry import AgentRegistry, AgentSpec, FileUploadSpec
from application.task_service import TaskService
from domain.errors import COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR, BusinessError
from domain.models import TaskRecord
from infrastructure.config import AppSettings

_PLACEHOLDER_PATTERNS = (
    re.compile(r"\btodo\b", re.IGNORECASE),
    re.compile(r"\btbd\b", re.IGNORECASE),
    re.compile(r"\bfixme\b", re.IGNORECASE),
    re.compile(r"\bplaceholder\b", re.IGNORECASE),
    re.compile(r"待补充|请填写|请补充"),
)
_MIN_DESCRIPTION_LENGTH = 10


def _contains_placeholder(text: str) -> bool:
    return any(pattern.search(text) for pattern in _PLACEHOLDER_PATTERNS)


def _contains_unresolved_ref(node: Any) -> bool:
    if isinstance(node, dict):
        if "$ref" in node:
            return True
        return any(_contains_unresolved_ref(v) for v in node.values())
    if isinstance(node, list):
        return any(_contains_unresolved_ref(item) for item in node)
    return False


def _assert_properties_described(schema: dict[str, Any], *, label: str) -> None:
    assert schema.get("type") == "object", f"{label} top-level schema must be object"
    assert not _contains_unresolved_ref(schema), f"{label} contains unresolved $ref"
    properties = schema.get("properties")
    assert isinstance(properties, dict), f"{label} missing properties dict"
    for field_name, prop_schema in properties.items():
        assert isinstance(prop_schema, dict), f"{label}.{field_name} schema must be dict"
        desc = str(prop_schema.get("description") or "").strip()
        assert desc, f"{label}.{field_name} must declare non-empty Field(description=...)"
        assert not _contains_placeholder(desc), (
            f"{label}.{field_name} description contains placeholder: {desc!r}"
        )


def test_all_registered_agents_satisfy_capability_contract() -> None:
    """强制门禁：全部已注册智能体必须具备完整能力说明、字段描述与可执行示例。"""
    registry = AgentRegistry()
    register_all_agents(registry)
    specs = registry.list_specs()
    assert specs, "at least one agent must be registered in register_all_agents"

    for spec in specs:
        assert spec.display_name.strip(), f"{spec.task_type}: display_name must not be empty"
        assert not _contains_placeholder(spec.display_name), (
            f"{spec.task_type}: display_name contains placeholder"
        )
        assert len(spec.description.strip()) >= _MIN_DESCRIPTION_LENGTH, (
            f"{spec.task_type}: description must be at least {_MIN_DESCRIPTION_LENGTH} chars"
        )
        for text_field in (spec.description, spec.when_to_use, spec.when_not_to_use):
            assert not _contains_placeholder(text_field), (
                f"{spec.task_type}: capability text contains placeholder: {text_field!r}"
            )

        exported_input = export_json_schema(
            spec.input_schema, hidden_fields=spec.internal_input_fields
        )
        exported_output = export_json_schema(spec.output_schema)
        _assert_properties_described(exported_input, label=f"{spec.task_type}.input_schema")
        _assert_properties_described(exported_output, label=f"{spec.task_type}.output_schema")

        exported_props = exported_input.get("properties", {})
        exported_required = exported_input.get("required", [])
        for internal_field in spec.internal_input_fields:
            assert internal_field not in exported_props, (
                f"{spec.task_type}: internal field {internal_field!r} leaked into input_schema"
            )
            assert internal_field not in exported_required, (
                f"{spec.task_type}: internal field {internal_field!r} leaked into required"
            )

        if not spec.supports_file_upload:
            for example in spec.examples:
                spec.input_schema.model_validate(example.input)


def test_catalog_service_hides_internal_fields_and_respects_visibility() -> None:
    """验证内部字段剥离、嵌套 $ref 内联展开、文件上传描述与内部智能体隐藏。"""

    class _NestedOption(BaseModel):
        strict: bool = Field(default=True, description="是否严格模式")

    class _UploadInput(BaseModel):
        file_path: str = Field(
            ...,
            description="服务端保存的本地文件路径",
            json_schema_extra={"x-internal": True},
        )
        custom_secret: str = Field(
            default="",
            description="内部透传标记",
            json_schema_extra={"x-internal": True},
        )
        option: _NestedOption = Field(default_factory=_NestedOption, description="解析选项")

    class _UploadOutput(BaseModel):
        pages: int = Field(..., description="解析总页数")

    async def _noop_execute(_ctx: Any) -> dict[str, Any]:
        return {}

    def _noop_detail(
        _task: TaskRecord, _nodes: list[dict[str, Any]], _tree: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {}

    registry = AgentRegistry()
    registry.register(
        AgentSpec(
            task_type="doc_parser",
            queue_name="batch",
            supports_file_upload=True,
            file_upload_spec=FileUploadSpec(
                description="上传待解析的 PDF 文档",
                required=True,
                accepted_extensions=(".pdf",),
            ),
            display_name="文档解析智能体",
            description="解析上传的 PDF 文档并输出页数与结构化内容。",
            tags=("doc",),
            input_schema=_UploadInput,
            output_schema=_UploadOutput,
            latency_hint="long",
            exposed_as_tool=True,
            build_query_detail=_noop_detail,
            execute=_noop_execute,
        )
    )
    registry.register(
        AgentSpec(
            task_type="internal_sync",
            queue_name="batch",
            display_name="内部同步任务",
            description="仅供内部运维触发的数据同步任务，不对外暴露。",
            input_schema=_UploadOutput,
            output_schema=_UploadOutput,
            exposed_as_tool=False,
            build_query_detail=_noop_detail,
            execute=_noop_execute,
        )
    )

    service = CatalogService(registry=registry, settings=AppSettings())
    public_catalog = service.build_catalog()
    assert public_catalog.protocol_version == CATALOG_PROTOCOL_VERSION
    assert [agent.task_type for agent in public_catalog.agents] == ["doc_parser"]
    # 相同状态二次构建应产生完全一致的稳定哈希
    assert public_catalog.catalog_hash == service.build_catalog().catalog_hash

    doc_agent = public_catalog.agents[0]
    assert doc_agent.input_mode == "multipart_file"
    assert doc_agent.file_upload is not None
    assert doc_agent.file_upload.accepted_extensions == [".pdf"]
    assert "file_path" not in doc_agent.input_schema["properties"]
    assert "custom_secret" not in doc_agent.input_schema["properties"]
    assert not _contains_unresolved_ref(doc_agent.input_schema)
    assert doc_agent.input_schema["properties"]["option"]["type"] == "object"

    assert service.get_agent_capability("internal_sync") is None
    assert service.get_agent_capability("internal_sync", include_internal=True) is not None


async def test_task_service_default_schema_validation() -> None:
    """验证 TaskService 自动使用 AgentSpec.input_schema 做边界强类型校验。"""
    registry = AgentRegistry()
    register_all_agents(registry)
    spec = registry.get("text_processor")
    assert spec is not None

    task_service = TaskService(
        registry=registry,
        pool=cast(Any, None),
        task_repo=cast(Any, None),
        queue_runtime=cast(Any, None),
        file_storage=cast(Any, None),
    )
    normalized = await task_service._validate_metadata(
        spec, {"text": "Hello catalog validation", "mode": "summary"}
    )
    assert normalized["text"] == "Hello catalog validation"
    assert normalized["mode"] == "summary"

    with pytest.raises(BusinessError) as exc_info:
        await task_service._validate_metadata(spec, {"text": "   "})
    assert exc_info.value.code == COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR


def test_catalog_http_endpoints_return_unified_response() -> None:
    """验证 GET /agents/catalog 与 GET /agents/catalog/{task_type} 契约与 ETag 响应头。"""
    registry = AgentRegistry()
    register_all_agents(registry)
    settings = AppSettings(auth_enabled=False)
    catalog_service = CatalogService(registry=registry, settings=settings)

    app = FastAPI()
    app.add_exception_handler(BusinessError, global_exception_handler)  # type: ignore[arg-type]
    app.include_router(catalog_router)
    app.state.settings = settings
    app.state.container = SimpleNamespace(
        settings=settings,
        catalog_service=catalog_service,
    )

    client = TestClient(app)
    resp = client.get("/agents/catalog")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert resp.headers.get("etag") == f'"{body["data"]["catalog_hash"]}"'
    assert body["data"]["protocol_version"] == CATALOG_PROTOCOL_VERSION
    assert body["data"]["invocation"]["create"]["path"] == "/agents/task/create"
    task_types = [item["task_type"] for item in body["data"]["agents"]]
    assert "text_processor" in task_types

    single = client.get("/agents/catalog/text_processor")
    assert single.status_code == 200
    single_body = single.json()
    assert single_body["code"] == 0
    assert single_body["data"]["task_type"] == "text_processor"
    assert "text" in single_body["data"]["input_schema"]["properties"]
    assert "summary" in single_body["data"]["output_schema"]["properties"]

    missing = client.get("/agents/catalog/unknown_agent")
    assert missing.status_code == 200
    assert missing.json()["code"] == COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR
