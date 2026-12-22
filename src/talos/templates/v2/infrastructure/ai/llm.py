"""统一大模型客户端：基于 pydantic-ai-slim[openai]，兼容多模型思考模式与 ReAct 工具循环。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, TypeAlias, TypeVar, cast

from loguru import logger
from pydantic import WithJsonSchema
from pydantic_ai import (
    Agent,
    AgentRunResultEvent,
    ModelSettings,
    PartDeltaEvent,
    PartStartEvent,
    PromptedOutput,
    RunUsage,
    ThinkingPart,
    ThinkingPartDelta,
)
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from domain.ports import TaskExecutionPort
from infrastructure.ai.prompt import render_prompt
from infrastructure.ai.trace import NodeSpan, StepTracer
from infrastructure.config import AppSettings, get_settings

OutputT = TypeVar("OutputT")

_DEEPSEEK_V4_PREFIXES = ("deepseek-v4",)
_DEEPSEEK_V4_ALIASES = frozenset({"deepseek-reasoner"})
_QWEN_PREFIXES = ("qwen",)

# vLLM Grammar 不支持 Pydantic 默认 Decimal 的 lookahead 正则，线上传输用纯数字字符串正则
_LLM_DECIMAL_JSON_SCHEMA = {
    "type": "string",
    "pattern": r"^-?\d+(\.\d+)?$",
}
LLMDecimal = Annotated[Decimal, WithJsonSchema(_LLM_DECIMAL_JSON_SCHEMA)]

if TYPE_CHECKING:
    SchemaDecimal: TypeAlias = Decimal
else:
    SchemaDecimal = LLMDecimal if get_settings().llm_decimal_vllm_safe else Decimal


def resolve_schema_decimal(vllm_safe: bool) -> Any:
    """根据开关返回兼容 vLLM Grammar 的 LLMDecimal 或原生 Decimal。"""
    return LLMDecimal if vllm_safe else Decimal


def is_deepseek_v4_model(model_name: str) -> bool:
    """判断是否为需显式传 extra_body.thinking 的 DeepSeek V4 / Reasoner 模型。"""
    normalized = model_name.strip().lower()
    if normalized in _DEEPSEEK_V4_ALIASES:
        return True
    return any(normalized.startswith(prefix) for prefix in _DEEPSEEK_V4_PREFIXES)


def is_qwen_model(model_name: str) -> bool:
    """判断是否为需显式传 extra_body.enable_thinking 的 Qwen 混合思考模型。"""
    return any(model_name.strip().lower().startswith(prefix) for prefix in _QWEN_PREFIXES)


def _extra_body_has_thinking(extra_body: dict[str, Any]) -> bool:
    """检测请求扩展体是否已开启模型思考模式。"""
    thinking = extra_body.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "enabled":
        return True
    return bool(extra_body.get("enable_thinking"))


def build_model_settings(
    settings: AppSettings,
    model_name: str,
    *,
    thinking_enabled: bool,
) -> ModelSettings:
    """按模型家族构造兼容的 ModelSettings，显式下发思考开关。"""
    model_settings: ModelSettings = {
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "timeout": float(settings.llm_timeout),
    }
    extra_body: dict[str, Any] = dict(settings.llm_extra_body or {})
    if is_deepseek_v4_model(model_name):
        if thinking_enabled:
            extra_body["thinking"] = {"type": "enabled"}
        else:
            extra_body.setdefault("thinking", {"type": "disabled"})
    elif is_qwen_model(model_name):
        extra_body["enable_thinking"] = bool(thinking_enabled)

    if extra_body:
        model_settings["extra_body"] = extra_body
    return model_settings


def _extract_thinking_delta(event: Any) -> str:
    """从 pydantic-ai 流式事件中提取思考文本增量。"""
    if isinstance(event, PartStartEvent) and isinstance(event.part, ThinkingPart):
        return event.part.content or ""
    if isinstance(event, PartDeltaEvent) and isinstance(event.delta, ThinkingPartDelta):
        return event.delta.content_delta or ""
    return ""


def _resolve_output_type(output_type: Any, *, thinking_mode: bool) -> Any:
    """思考模式下自动切为 PromptedOutput，规避模型拒绝 thinking + tool_choice=required。"""
    if not thinking_mode or output_type is str or isinstance(output_type, PromptedOutput):
        return output_type
    return PromptedOutput(output_type)


class LLMClient:
    """统一 LLM 执行客户端：支持单次结构化调用、流式思考追踪及 ReAct Agent 运行。"""

    def __init__(
        self,
        settings: AppSettings,
        prompt_dir: Path,
        *,
        biz_name: str = "",
        ctx: TaskExecutionPort | None = None,
        tracer: StepTracer | None = None,
        model: Any | None = None,
    ) -> None:
        self._settings = settings
        self._prompt_dir = prompt_dir
        self._biz_name = biz_name
        self._ctx = ctx
        self._tracer = tracer
        self._model_name = settings.resolve_llm_model(biz_name)
        self._model = model if model is not None else self._build_default_model()

    @property
    def model_name(self) -> str:
        """返回当前解析出的模型名称。"""
        return self._model_name

    def _build_default_model(self) -> OpenAIChatModel:
        """基于 OpenAI 兼容协议构建模型，复用共享 http_client。"""
        http_client = self._ctx.http_client if self._ctx is not None else None
        provider = OpenAIProvider(
            api_key=self._settings.llm_api_key or "dummy-key",
            base_url=self._settings.llm_base_url or None,
            http_client=http_client,
        )
        return OpenAIChatModel(self._model_name, provider=provider)

    def _effective_settings(
        self,
        *,
        thinking: bool,
        output_retries: int | None,
    ) -> tuple[ModelSettings, bool, int]:
        """计算单次调用的模型参数、实际思考开关与结构化重试上限。"""
        model_settings = build_model_settings(
            self._settings, self._model_name, thinking_enabled=thinking
        )
        extra_body = model_settings.get("extra_body")
        thinking_mode = isinstance(extra_body, dict) and _extra_body_has_thinking(extra_body)
        if output_retries is not None:
            retries = max(0, int(output_retries))
        else:
            # 思考模式下校验失败整轮重跑成本极高，默认关闭自动结构化重试
            retries = 0 if thinking_mode else self._settings.llm_output_retries
        return model_settings, thinking_mode, retries

    def build_agent(
        self,
        *,
        system_prompt: str,
        output_type: Any = str,
        deps_type: Any = None,
        tools: Sequence[Any] = (),
        thinking: bool = False,
        output_retries: int | None = None,
    ) -> Agent[Any, Any]:
        """构造原生 pydantic-ai Agent（可直接注册 tools 支撑 ReAct 循环）。"""
        model_settings, thinking_mode, retries = self._effective_settings(
            thinking=thinking, output_retries=output_retries
        )
        resolved_output = _resolve_output_type(output_type, thinking_mode=thinking_mode)
        agent_kwargs: dict[str, Any] = {
            "model": self._model,
            "output_type": resolved_output,
            "system_prompt": system_prompt,
            "model_settings": model_settings,
            "retries": {"output": retries},
            "tools": list(tools),
        }
        if deps_type is not None:
            agent_kwargs["deps_type"] = deps_type
        return Agent(**agent_kwargs)

    async def run(
        self,
        prompt_name: str,
        variables: dict[str, Any],
        output_type: type[OutputT],
        *,
        thinking: bool = False,
        output_retries: int | None = None,
        display_name: str | None = None,
    ) -> OutputT:
        """按模板名称渲染提示词并执行一次强类型大模型调用。"""
        sections = render_prompt(self._prompt_dir, prompt_name, variables)
        agent = self.build_agent(
            system_prompt=sections.system,
            output_type=output_type,
            thinking=thinking,
            output_retries=output_retries,
        )
        output = await self.run_agent(
            agent,
            sections.user,
            prompt_name=prompt_name,
            display_name=display_name or prompt_name,
            thinking=thinking,
        )
        return cast(OutputT, output)

    async def run_agent(
        self,
        agent: Agent[Any, OutputT],
        user_prompt: str,
        *,
        deps: Any = None,
        prompt_name: str = "",
        display_name: str = "",
        thinking: bool = False,
    ) -> OutputT:
        """执行任意 pydantic-ai Agent（含 ReAct 工具循环），自动上报思考流与 Token。"""
        stream_active = bool(
            thinking
            and self._ctx is not None
            and self._ctx.thinking_enabled
            and self._tracer is not None
        )
        started = time.perf_counter()
        label = prompt_name or display_name or "llm_call"
        if not stream_active:
            try:
                result = await agent.run(user_prompt, deps=deps)
            except Exception as exc:
                self._log_llm_failed(label, thinking, started, exc)
                raise
            await self._record_usage(result.usage)
            self._log_llm_completed(label, thinking, started, result.usage)
            return result.output

        assert self._tracer is not None
        span = self._tracer.next_span(
            node_name=label,
            display_name=display_name or label,
            prompt_name=prompt_name,
            node_type="llm",
        )
        return await self._run_streamed(
            agent, user_prompt, deps=deps, span=span, thinking=thinking, started=started
        )

    def _log_llm_completed(
        self, prompt: str, thinking: bool, started: float, usage: RunUsage
    ) -> None:
        """记录单次大模型调用的耗时与 token 统计，便于定位慢节点。"""
        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "llm_call_completed prompt={} model={} thinking={} duration_ms={} input_tokens={} output_tokens={}",
            prompt,
            self._model_name,
            thinking,
            duration_ms,
            max(0, int(usage.input_tokens or 0)),
            max(0, int(usage.output_tokens or 0)),
        )

    def _log_llm_failed(
        self, prompt: str, thinking: bool, started: float, exc: Exception
    ) -> None:
        """记录单次大模型调用失败原因与耗时。"""
        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "llm_call_failed prompt={} model={} thinking={} duration_ms={} error={}",
            prompt,
            self._model_name,
            thinking,
            duration_ms,
            exc,
        )

    async def _run_streamed(
        self,
        agent: Agent[Any, OutputT],
        user_prompt: str,
        *,
        deps: Any,
        span: NodeSpan,
        thinking: bool,
        started: float,
    ) -> OutputT:
        """流式消费 Agent 事件：实时推送 ThinkingPartDelta 并在结束时上报 Token。"""
        assert self._tracer is not None
        timeout_seconds = max(int(self._settings.llm_timeout) + 15, 60)
        await self._tracer.emit_span_event(span, "node_start")
        try:
            output, usage = await asyncio.wait_for(
                self._collect_stream(agent, user_prompt, deps=deps, span=span),
                timeout=timeout_seconds,
            )
        except Exception as exc:
            self._log_llm_failed(span.node_name, thinking, started, exc)
            await self._tracer.emit_span_event(span, "node_error", {"message": str(exc)})
            raise
        await self._tracer.emit_span_event(span, "node_end")
        await self._record_usage(usage)
        self._log_llm_completed(span.node_name, thinking, started, usage)
        return output

    async def _collect_stream(
        self,
        agent: Agent[Any, OutputT],
        user_prompt: str,
        *,
        deps: Any,
        span: NodeSpan,
    ) -> tuple[OutputT, RunUsage]:
        """迭代事件流，提取思考增量并捕获最终运行结果与 Token 用量。"""
        assert self._tracer is not None
        async with agent.run_stream_events(user_prompt, deps=deps) as events:
            async for event in events:
                if isinstance(event, AgentRunResultEvent):
                    return cast(OutputT, event.result.output), event.result.usage
                delta = _extract_thinking_delta(event)
                if delta:
                    await self._tracer.emit_span_event(
                        span, "node_thinking_delta", {"delta": delta}
                    )
        raise RuntimeError("No AgentRunResultEvent received from run_stream_events")

    async def _record_usage(self, usage: RunUsage) -> None:
        """原子累加本次大模型调用的输入/输出 Token；上报失败不中断主链路。"""
        if self._ctx is None:
            return
        input_tokens = max(0, int(usage.input_tokens or 0))
        output_tokens = max(0, int(usage.output_tokens or 0))
        if input_tokens == 0 and output_tokens == 0:
            return
        try:
            await self._ctx.record_tokens(input_tokens, output_tokens)
        except Exception as exc:  # noqa: BLE001 - Token 统计失败仅记录告警
            logger.warning("record llm token usage failed error={}", exc)
