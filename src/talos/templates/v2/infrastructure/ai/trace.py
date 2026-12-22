"""工作流步骤与 LLM 节点的父子追踪桥接器（基于 ContextVar 维护树形层级）。"""

from __future__ import annotations

import itertools
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from loguru import logger

from domain.models import ThinkingEvent
from domain.ports import TaskExecutionPort

# 维护当前协程内活跃的父节点 ID，供嵌套步骤和并发 LLM 调用自动挂载成树
_ACTIVE_PARENT_NODE_ID: ContextVar[str] = ContextVar("active_parent_node_id", default="")


@dataclass(frozen=True, slots=True)
class NodeSpan:
    """单次步骤或 LLM 执行节点标识。"""

    node_exec_id: str
    parent_node_exec_id: str
    node_seq: int
    node_name: str
    node_display_name: str
    prompt_name: str
    node_type: str


class StepTracer:
    """为 pydantic-graph 步骤与 LLMClient 统一发射思考链事件并维护进度。"""

    def __init__(
        self,
        ctx: TaskExecutionPort,
        *,
        agent_name: str,
        workflow_name: str,
    ) -> None:
        self._ctx = ctx
        self._agent_name = agent_name
        self._workflow_name = workflow_name
        self._root_id = f"{ctx.run_id}:root"
        self._seq_counter = itertools.count(start=1)

    @property
    def root_node_id(self) -> str:
        """返回当前执行轮次的根节点 ID。"""
        return self._root_id

    def active_parent_id(self) -> str:
        """获取当前协程活跃的父节点 ID，未在步骤内时回退根节点。"""
        return _ACTIVE_PARENT_NODE_ID.get() or self._root_id

    def next_span(
        self,
        *,
        node_name: str,
        display_name: str = "",
        prompt_name: str = "",
        node_type: str = "workflow",
        parent_id: str = "",
    ) -> NodeSpan:
        """分配一个新的单调递增节点 Span。"""
        seq = next(self._seq_counter)
        resolved_parent = parent_id or self.active_parent_id()
        return NodeSpan(
            node_exec_id=f"{self._ctx.run_id}:node:{seq}",
            parent_node_exec_id=resolved_parent,
            node_seq=seq,
            node_name=node_name,
            node_display_name=display_name or node_name,
            prompt_name=prompt_name,
            node_type=node_type,
        )

    def build_event(
        self,
        span: NodeSpan,
        event_name: str,
        payload: dict[str, Any] | None = None,
    ) -> ThinkingEvent:
        """基于节点 Span 构造兼容 V1 16 字段协议的 ThinkingEvent。"""
        return ThinkingEvent(
            event=event_name,
            task_id=self._ctx.task.task_id,
            agent_name=self._agent_name,
            workflow_name=self._workflow_name,
            node_name=span.node_name,
            node_display_name=span.node_display_name,
            prompt_name=span.prompt_name,
            trace_id=self._ctx.trace_id,
            run_id=self._ctx.run_id,
            attempt=self._ctx.attempt,
            node_exec_id=span.node_exec_id,
            parent_node_exec_id=span.parent_node_exec_id,
            node_seq=span.node_seq,
            node_type=span.node_type,
            payload=payload or {},
        )

    async def emit_span_event(
        self,
        span: NodeSpan,
        event_name: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """发射单条节点事件至任务思考流。"""
        await self._ctx.emit_event(self.build_event(span, event_name, payload))

    @asynccontextmanager
    async def step(
        self,
        name: str,
        display_name: str = "",
        *,
        progress: int | None = None,
        node_type: str = "workflow",
    ) -> AsyncIterator[NodeSpan]:
        """包裹业务步骤：自动发送 start/end/error、绑定父子上下文并更新进度。"""
        span = self.next_span(
            node_name=name,
            display_name=display_name or name,
            node_type=node_type,
        )
        token = _ACTIVE_PARENT_NODE_ID.set(span.node_exec_id)
        started = time.perf_counter()
        logger.info(
            "step_started workflow={} node={} display_name={}",
            self._workflow_name,
            span.node_name,
            span.node_display_name,
        )
        await self.emit_span_event(span, "node_start")
        try:
            yield span
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            logger.warning(
                "step_failed workflow={} node={} duration_ms={} error={}",
                self._workflow_name,
                span.node_name,
                duration_ms,
                exc,
            )
            await self.emit_span_event(span, "node_error", {"message": str(exc)})
            raise
        else:
            duration_ms = int((time.perf_counter() - started) * 1000)
            logger.info(
                "step_completed workflow={} node={} duration_ms={}",
                self._workflow_name,
                span.node_name,
                duration_ms,
            )
            await self.emit_span_event(span, "node_end")
            if progress is not None:
                await self._ctx.update_progress(progress)
        finally:
            _ACTIVE_PARENT_NODE_ID.reset(token)

    async def emit_narrative(
        self,
        name: str,
        display_name: str,
        content: str,
        *,
        progress: int | None = None,
    ) -> None:
        """发射静态叙述步骤的完整 start -> delta -> end 事件并可选更新进度。"""
        async with self.step(name, display_name, progress=progress) as span:
            if content:
                await self.emit_span_event(span, "node_thinking_delta", {"delta": content})
