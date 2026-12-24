"""Agent 脚手架生成器 — 在 V2 项目中按统一域拓扑生成新 Agent 骨架。"""

from __future__ import annotations

import re
from pathlib import Path

from rich.console import Console

console = Console()

VALID_AGENT_TYPES = frozenset({"simple", "workflow"})
VALID_QUEUE_NAMES = frozenset({"interactive", "batch"})
_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")

AGENT_SCHEMAS_TEMPLATE = '''"""{agent_snake} 业务域的边界输入、输出与查询模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class {agent_pascal}TaskMetadata(BaseModel):
    """创建边界校验后的 {agent_snake} 任务元数据（同时作为上游能力发现的 input_schema）。"""

    text: str = Field(..., min_length=1, description="待处理的输入内容，不能为空白字符")
    options: dict[str, Any] = Field(default_factory=dict, description="可选业务扩展参数")
    enable_thinking_stream: bool = Field(
        default=True,
        description="是否开启节点思维链 SSE 流式推送",
    )

    @field_validator("text")
    @classmethod
    def _ensure_non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text 不能为空白字符")
        return value


class {agent_pascal}Result(BaseModel):
    """{agent_snake} 任务结构化执行输出（同时作为上游能力发现的 output_schema）。"""

    summary: str = Field(..., description="处理结果摘要")
    details: dict[str, Any] = Field(default_factory=dict, description="结构化结果明细")


class {agent_pascal}QueryDetail(BaseModel):
    """{agent_snake} 统一查询接口响应详情。"""

    task_id: str
    task_status: str
    progress: int = 0
    failed_reason: str = ""
    result: dict[str, Any] = Field(default_factory=dict)
    workflow_nodes: list[dict[str, Any]] = Field(default_factory=list)
    workflow_tree: list[dict[str, Any]] = Field(default_factory=list)
'''

AGENT_GRAPH_SIMPLE_AI_TEMPLATE = '''"""{agent_snake} 单步图（pydantic-graph + LLMClient）。"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_graph import Graph, GraphBuilder, StepContext

from agent.{agent_snake}.schemas import {agent_pascal}Result, {agent_pascal}TaskMetadata
from infrastructure.ai.llm import LLMClient
from infrastructure.ai.trace import StepTracer


@dataclass
class {agent_pascal}State:
    """{agent_snake} 图运行状态。"""

    meta: {agent_pascal}TaskMetadata


@dataclass
class {agent_pascal}Deps:
    """{agent_snake} 图运行时依赖。"""

    llm: LLMClient
    tracer: StepTracer
    use_llm: bool = True


def build_{agent_snake}_graph() -> Graph[
    {agent_pascal}State, {agent_pascal}Deps, None, {agent_pascal}Result
]:
    """构建单步有向图：未配置模型密钥时自动回退本地确定性结果。"""
    g = GraphBuilder(
        state_type={agent_pascal}State,
        deps_type={agent_pascal}Deps,
        output_type={agent_pascal}Result,
    )

    @g.step
    async def run_step(
        ctx: StepContext[{agent_pascal}State, {agent_pascal}Deps, None],
    ) -> {agent_pascal}Result:
        if not ctx.deps.use_llm:
            await ctx.deps.tracer.emit_narrative(
                "local_fallback",
                "本地确定性执行",
                "未配置 LLM_API_KEY，返回占位结构化结果。",
                progress=90,
            )
            return {agent_pascal}Result(
                summary=ctx.state.meta.text[:120],
                details={{"length": len(ctx.state.meta.text), "used_llm": False}},
            )

        async with ctx.deps.tracer.step("execute", "{agent_name}执行", progress=90):
            return await ctx.deps.llm.run(
                "default",
                {{"text": ctx.state.meta.text, "options": ctx.state.meta.options}},
                {agent_pascal}Result,
                thinking=True,
                display_name="{agent_name}",
            )

    g.add(
        g.edge_from(g.start_node).to(run_step),
        g.edge_from(run_step).to(g.end_node),
    )
    return g.build()
'''

AGENT_GRAPH_WORKFLOW_AI_TEMPLATE = '''"""{agent_snake} 多阶段 DAG 工作流图。"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_graph import Graph, GraphBuilder, StepContext

from agent.{agent_snake}.schemas import {agent_pascal}Result, {agent_pascal}TaskMetadata
from infrastructure.ai.llm import LLMClient
from infrastructure.ai.trace import StepTracer


@dataclass
class {agent_pascal}State:
    """{agent_snake} 工作流图运行状态。"""

    meta: {agent_pascal}TaskMetadata
    cleaned_text: str = ""
    char_count: int = 0


@dataclass
class {agent_pascal}Deps:
    """{agent_snake} 工作流图运行时依赖。"""

    llm: LLMClient
    tracer: StepTracer
    use_llm: bool = True


def build_{agent_snake}_graph() -> Graph[
    {agent_pascal}State, {agent_pascal}Deps, None, {agent_pascal}Result
]:
    """构建两阶段有向图：确定性预处理 -> LLM 分析与汇总。"""
    g = GraphBuilder(
        state_type={agent_pascal}State,
        deps_type={agent_pascal}Deps,
        output_type={agent_pascal}Result,
    )

    @g.step
    async def prepare(
        ctx: StepContext[{agent_pascal}State, {agent_pascal}Deps, None],
    ) -> None:
        async with ctx.deps.tracer.step("prepare", "输入预处理", progress=30):
            cleaned = " ".join(ctx.state.meta.text.split())
            ctx.state.cleaned_text = cleaned
            ctx.state.char_count = len(cleaned)

    @g.step
    async def analyze(
        ctx: StepContext[{agent_pascal}State, {agent_pascal}Deps, None],
    ) -> {agent_pascal}Result:
        if not ctx.deps.use_llm:
            await ctx.deps.tracer.emit_narrative(
                "local_fallback",
                "本地确定性分析",
                "未配置 LLM_API_KEY，已使用本地确定性逻辑完成汇总。",
                progress=90,
            )
            return {agent_pascal}Result(
                summary=ctx.state.cleaned_text[:120],
                details={{"char_count": ctx.state.char_count, "used_llm": False}},
            )

        async with ctx.deps.tracer.step("analyze", "{agent_name}分析", progress=90):
            return await ctx.deps.llm.run(
                "default",
                {{"text": ctx.state.cleaned_text, "options": ctx.state.meta.options}},
                {agent_pascal}Result,
                thinking=True,
                display_name="{agent_name}分析",
            )

    g.add(
        g.edge_from(g.start_node).to(prepare),
        g.edge_from(prepare).to(analyze),
        g.edge_from(analyze).to(g.end_node),
    )
    return g.build()
'''

AGENT_GRAPH_MINIMAL_TEMPLATE = '''"""{agent_snake} 纯确定性执行模块（适用于 Minimal 模板）。"""

from __future__ import annotations

from agent.{agent_snake}.schemas import {agent_pascal}Result, {agent_pascal}TaskMetadata


def run_{agent_snake}(meta: {agent_pascal}TaskMetadata) -> {agent_pascal}Result:
    """执行 {agent_snake} 确定性业务逻辑。"""
    cleaned = " ".join(meta.text.split())
    return {agent_pascal}Result(
        summary=cleaned[:120],
        details={{"char_count": len(cleaned), "options": meta.options}},
    )
'''

AGENT_INIT_AI_TEMPLATE = '''"""{agent_snake} 业务域入口：能力契约声明、图执行与注册表挂载。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.{agent_snake}.graph import (
    {agent_pascal}Deps,
    {agent_pascal}State,
    build_{agent_snake}_graph,
)
from agent.{agent_snake}.schemas import (
    {agent_pascal}QueryDetail,
    {agent_pascal}Result,
    {agent_pascal}TaskMetadata,
)
from application.registry import AgentExample, AgentRegistry, AgentSpec
from application.task_runner import TaskExecutionContext
from domain.models import TaskRecord
from infrastructure.ai.llm import LLMClient
from infrastructure.ai.trace import StepTracer

_PROMPT_DIR = Path(__file__).resolve().parents[2] / "prompts" / "{agent_snake}"
{agent_upper}_TASK_TYPE = "{agent_snake}"


def build_{agent_snake}_detail(
    task: TaskRecord,
    workflow_nodes: list[dict[str, Any]],
    workflow_tree: list[dict[str, Any]],
) -> dict[str, Any]:
    """组装统一查询接口返回的业务详情结构。"""
    raw_result = task.metadata.get("result")
    result = dict(raw_result) if isinstance(raw_result, dict) else {{}}
    detail = {agent_pascal}QueryDetail(
        task_id=task.task_id,
        task_status=task.status.value,
        progress=task.progress,
        failed_reason=task.failed_reason or task.error_message,
        result=result,
        workflow_nodes=workflow_nodes,
        workflow_tree=workflow_tree,
    )
    return detail.model_dump()


async def execute_{agent_snake}(ctx: TaskExecutionContext) -> dict[str, Any]:
    """执行 {agent_snake} 工作流并返回需合并到任务 metadata 的结果字段。"""
    meta = {agent_pascal}TaskMetadata.model_validate(ctx.task.metadata)
    tracer = StepTracer(
        ctx,
        agent_name={agent_upper}_TASK_TYPE,
        workflow_name="{agent_snake}_graph",
    )
    llm = LLMClient(
        ctx.settings,
        _PROMPT_DIR,
        biz_name={agent_upper}_TASK_TYPE,
        ctx=ctx,
        tracer=tracer,
    )
    graph = build_{agent_snake}_graph()
    state = {agent_pascal}State(meta=meta)
    deps = {agent_pascal}Deps(
        llm=llm,
        tracer=tracer,
        use_llm=bool(ctx.settings.llm_api_key.strip()),
    )
    output = await graph.run(inputs=None, state=state, deps=deps)
    return {{"result": output.model_dump()}}


def register_{agent_snake}_agent(registry: AgentRegistry) -> None:
    """将 {agent_snake} 业务规格注册到全局 AgentRegistry。"""
    registry.register(
        AgentSpec(
            task_type={agent_upper}_TASK_TYPE,
            queue_name="{queue_name}",
            id_prefix={agent_upper}_TASK_TYPE,
            supports_file_upload=False,
            display_name="{agent_name}",
            description={agent_description_literal},
            when_to_use="",
            when_not_to_use="",
            tags=("{agent_snake}",),
            examples=(
                AgentExample(
                    description="{agent_name} 基础调用示例",
                    input={{"text": "sample payload"}},
                ),
            ),
            input_schema={agent_pascal}TaskMetadata,
            output_schema={agent_pascal}Result,
            latency_hint="{latency_hint}",
            exposed_as_tool=True,
            version="1.0.0",
            build_query_detail=build_{agent_snake}_detail,
            execute=execute_{agent_snake},
        )
    )
'''

AGENT_INIT_MINIMAL_TEMPLATE = (
    '"""{agent_snake} 业务域入口：能力契约声明、确定性执行与注册表挂载。"""'
    '''

from __future__ import annotations

from typing import Any

from agent.{agent_snake}.graph import run_{agent_snake}
from agent.{agent_snake}.schemas import (
    {agent_pascal}QueryDetail,
    {agent_pascal}Result,
    {agent_pascal}TaskMetadata,
)
from application.registry import AgentExample, AgentRegistry, AgentSpec
from application.task_runner import TaskExecutionContext
from domain.models import TaskRecord

{agent_upper}_TASK_TYPE = "{agent_snake}"


def build_{agent_snake}_detail(
    task: TaskRecord,
    workflow_nodes: list[dict[str, Any]],
    workflow_tree: list[dict[str, Any]],
) -> dict[str, Any]:
    """组装统一查询接口返回的业务详情结构。"""
    raw_result = task.metadata.get("result")
    result = dict(raw_result) if isinstance(raw_result, dict) else {{}}
    detail = {agent_pascal}QueryDetail(
        task_id=task.task_id,
        task_status=task.status.value,
        progress=task.progress,
        failed_reason=task.failed_reason or task.error_message,
        result=result,
        workflow_nodes=workflow_nodes,
        workflow_tree=workflow_tree,
    )
    return detail.model_dump()


async def execute_{agent_snake}(ctx: TaskExecutionContext) -> dict[str, Any]:
    """执行 {agent_snake} 任务并返回需合并到任务 metadata 的结果字段。"""
    meta = {agent_pascal}TaskMetadata.model_validate(ctx.task.metadata)
    await ctx.update_progress(30)
    output = run_{agent_snake}(meta)
    await ctx.update_progress(90)
    return {{"result": output.model_dump()}}


def register_{agent_snake}_agent(registry: AgentRegistry) -> None:
    """将 {agent_snake} 业务规格注册到全局 AgentRegistry。"""
    registry.register(
        AgentSpec(
            task_type={agent_upper}_TASK_TYPE,
            queue_name="{queue_name}",
            id_prefix={agent_upper}_TASK_TYPE,
            supports_file_upload=False,
            display_name="{agent_name}",
            description={agent_description_literal},
            when_to_use="",
            when_not_to_use="",
            tags=("{agent_snake}",),
            examples=(
                AgentExample(
                    description="{agent_name} 基础调用示例",
                    input={{"text": "sample payload"}},
                ),
            ),
            input_schema={agent_pascal}TaskMetadata,
            output_schema={agent_pascal}Result,
            latency_hint="{latency_hint}",
            exposed_as_tool=True,
            version="1.0.0",
            build_query_detail=build_{agent_snake}_detail,
            execute=execute_{agent_snake},
        )
    )
'''
)

AGENT_PROMPT_TEMPLATE = """# system
You are a domain specialist assistant for {agent_name}.
Process the input carefully and return a concise structured result.

# user
Input:
{{{{text}}}}

Options:
{{{{options}}}}
"""

AGENT_UNIT_TEST_TEMPLATE = '''"""{agent_snake} 业务域离线单元测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.{agent_snake} import (
    {agent_upper}_TASK_TYPE,
    build_{agent_snake}_detail,
    register_{agent_snake}_agent,
)
from agent.{agent_snake}.schemas import {agent_pascal}Result, {agent_pascal}TaskMetadata
from application.registry import AgentRegistry
from domain.models import TaskRecord, TaskStatus


def test_{agent_snake}_input_schema_ok() -> None:
    parsed = {agent_pascal}TaskMetadata.model_validate({{"text": "sample payload"}})
    assert parsed.text == "sample payload"


def test_{agent_snake}_input_schema_rejects_blank() -> None:
    with pytest.raises(ValidationError):
        {agent_pascal}TaskMetadata.model_validate({{"text": "   "}})


def test_register_{agent_snake}_and_detail() -> None:
    registry = AgentRegistry()
    register_{agent_snake}_agent(registry)
    spec = registry.get({agent_upper}_TASK_TYPE)
    assert spec is not None
    assert spec.queue_name == "{queue_name}"
    assert spec.input_schema is {agent_pascal}TaskMetadata
    assert spec.output_schema is {agent_pascal}Result

    task = TaskRecord(
        task_id="{agent_snake}_20260101_000000_abcd1234",
        task_type={agent_upper}_TASK_TYPE,
        status=TaskStatus.COMPLETED,
        progress=100,
        metadata={{"result": {{"summary": "ok"}}}},
    )
    detail = build_{agent_snake}_detail(task, [], [])
    assert detail["task_status"] == "completed"
    assert detail["result"] == {{"summary": "ok"}}
'''


def _to_agent_snake(name: str) -> str:
    cleaned = _NON_ALNUM_RE.sub("_", name.strip()).strip("_").lower()
    if not cleaned:
        console.print("[red]无效的 Agent 名称[/red]")
        raise SystemExit(1)
    return cleaned


def generate_agent(
    name: str,
    *,
    agent_type: str = "workflow",
    queue_name: str = "interactive",
    description: str = "",
) -> None:
    """在已有 V2 项目中生成 `agent/<name>/` 固定域拓扑骨架。"""
    resolved_type = agent_type.strip().lower()
    if resolved_type not in VALID_AGENT_TYPES:
        console.print(f"[red]无效的 Agent 类型: {agent_type}（仅支持 simple / workflow）[/red]")
        raise SystemExit(1)

    cwd = Path.cwd()
    agent_snake = _to_agent_snake(name)
    agent_dir = cwd / "agent" / agent_snake

    if agent_dir.exists():
        console.print(f"[red]Agent 目录已存在: {agent_dir}[/red]")
        raise SystemExit(1)

    # 检测当前工程是否包含 AI 基础设施（Standard / Full 模板）
    has_ai_infra = (cwd / "infrastructure" / "ai" / "llm.py").is_file()

    agent_pascal = "".join(word.capitalize() for word in agent_snake.split("_"))
    agent_upper = agent_snake.upper()
    agent_name = agent_snake.replace("_", " ").title()
    resolved_queue = queue_name.strip() or "interactive"
    resolved_description = (
        description.strip()
        or f"TODO: 请补充 {agent_name} 的核心能力、适用场景与输出说明（供上游主 Agent 调度使用）"
    )
    latency_hint = "long" if resolved_queue == "batch" else "short"

    namespace = {
        "agent_snake": agent_snake,
        "agent_pascal": agent_pascal,
        "agent_upper": agent_upper,
        "agent_name": agent_name,
        "queue_name": resolved_queue,
        "latency_hint": latency_hint,
        "agent_description_literal": repr(resolved_description),
    }

    agent_dir.mkdir(parents=True, exist_ok=True)
    if has_ai_infra:
        graph_template = (
            AGENT_GRAPH_WORKFLOW_AI_TEMPLATE
            if resolved_type == "workflow"
            else AGENT_GRAPH_SIMPLE_AI_TEMPLATE
        )
        init_template = AGENT_INIT_AI_TEMPLATE
    else:
        graph_template = AGENT_GRAPH_MINIMAL_TEMPLATE
        init_template = AGENT_INIT_MINIMAL_TEMPLATE

    files: dict[Path, str] = {
        agent_dir / "__init__.py": init_template.format(**namespace),
        agent_dir / "schemas.py": AGENT_SCHEMAS_TEMPLATE.format(**namespace),
        agent_dir / "graph.py": graph_template.format(**namespace),
    }

    if has_ai_infra:
        prompt_path = cwd / "prompts" / agent_snake / "default.md"
        prompt_path.parent.mkdir(parents=True, exist_ok=True)
        files[prompt_path] = AGENT_PROMPT_TEMPLATE.format(**namespace)

    if (cwd / "tests").is_dir():
        test_path = cwd / "tests" / "unit" / f"test_{agent_snake}.py"
        test_path.parent.mkdir(parents=True, exist_ok=True)
        files[test_path] = AGENT_UNIT_TEST_TEMPLATE.format(**namespace)

    for filepath, content in files.items():
        filepath.write_text(content, encoding="utf-8")
        console.print(f"  [green]✓[/green] {filepath.relative_to(cwd)}")

    console.print(f"\n[green]✔ Agent {agent_pascal} 已创建在 {agent_dir.relative_to(cwd)}[/green]")
    console.print("[dim]请在 agent/__init__.py 的 register_all_agents 中添加两行注册:[/dim]")
    console.print(f"  from agent.{agent_snake} import register_{agent_snake}_agent")
    console.print(f"  register_{agent_snake}_agent(registry)")
    if not description.strip():
        console.print(
            "[yellow]提示: 请在注册前补全 AgentSpec.description 与各 Schema 字段描述，"
            "否则契约门禁将拒绝通过。[/yellow]"
        )
