"""任务执行编排器：负责上下文装配、状态流转与可重试感知的失败处理。"""

from __future__ import annotations

import asyncio
import time
from contextvars import Token
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
from loguru import logger

from application.registry import AgentRegistry, AgentSpec
from domain.errors import NonRetryableError
from domain.models import TaskRecord, TaskStatus, ThinkingEvent
from domain.ports import FileStorage
from infrastructure.config import AppSettings, get_settings
from infrastructure.database.checkpoint_repo import PgCheckpointRepository
from infrastructure.database.task_repo import PgTaskRepository
from infrastructure.logging import (
    reset_task_id,
    reset_trace_id,
    set_task_id,
    set_trace_id,
)
from infrastructure.streaming.pg_event_store import PgThinkingEventStore

_TERMINAL_STATUSES = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.NOTFOUND}
)


def _format_exception(exc: BaseException) -> str:
    """格式化异常摘要，避免 str(exc) 为空（如 httpx.PoolTimeout）导致日志和失败原因缺失。"""
    detail = str(exc).strip()
    return detail or type(exc).__name__


@dataclass
class TaskExecutionContext:
    """传递给智能体 execute 回调的可变执行上下文。"""

    task: TaskRecord
    attempt: int
    max_attempts: int
    task_repo: PgTaskRepository
    checkpoint_repo: PgCheckpointRepository
    file_storage: FileStorage
    thinking_store: PgThinkingEventStore | None
    http_client: httpx.AsyncClient
    run_id: str
    trace_id: str
    thinking_enabled: bool
    settings: AppSettings = field(default_factory=get_settings)

    async def update_progress(self, progress: int) -> None:
        self.task.progress = progress
        await self.task_repo.merge_metadata(self.task.task_id, {}, progress=progress)

    async def merge_metadata(self, fields: dict[str, Any]) -> None:
        await self.task_repo.merge_metadata(self.task.task_id, fields)
        self.task.metadata.update(fields)

    async def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        await self.task_repo.increment_tokens(
            self.task.task_id,
            input_delta=int(input_tokens),
            output_delta=int(output_tokens),
        )
        self.task.input_tokens += int(input_tokens)
        self.task.output_tokens += int(output_tokens)

    async def emit_event(self, event: ThinkingEvent) -> None:
        if not self.thinking_enabled or self.thinking_store is None:
            return
        updates: dict[str, object] = {}
        if not event.task_id:
            updates["task_id"] = self.task.task_id
        if not event.trace_id:
            updates["trace_id"] = self.trace_id
        if not event.run_id:
            updates["run_id"] = self.run_id
        updates["attempt"] = self.attempt
        resolved = event.model_copy(update=updates)
        await self.thinking_store.write(resolved)


class TaskRunner:
    """执行单次队列尝试，统一管理状态、元数据、token 统计与思维链事件。"""

    def __init__(
        self,
        settings: AppSettings,
        registry: AgentRegistry,
        task_repo: PgTaskRepository,
        checkpoint_repo: PgCheckpointRepository,
        file_storage: FileStorage,
        thinking_store: PgThinkingEventStore | None,
        http_client: httpx.AsyncClient,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._task_repo = task_repo
        self._checkpoint_repo = checkpoint_repo
        self._file_storage = file_storage
        self._thinking_store = thinking_store
        self._http_client = http_client

    async def execute(self, task_id: str, task_type: str, attempt: int) -> None:
        task_token = set_task_id(task_id)
        trace_token: Token[str] | None = None
        started = time.perf_counter()
        ctx: TaskExecutionContext | None = None
        try:
            prepared = await self._start_execution(task_id, task_type, attempt)
            if prepared is not None:
                ctx, spec = prepared
                # Worker 侧绑定创建期透传的 trace_id，使单次请求全周期日志可串联检索
                trace_token = set_trace_id(ctx.trace_id)
                logger.info(
                    "task_started task_type={} attempt={}/{} run_id={}",
                    task_type,
                    attempt,
                    ctx.max_attempts,
                    ctx.run_id,
                )
                await self._finish_execution(ctx, spec, started)
        except asyncio.CancelledError:
            duration_ms = int((time.perf_counter() - started) * 1000)
            logger.warning("task_cancelled task_type={} duration_ms={}", task_type, duration_ms)
            await self._handle_cancel(task_id, ctx)
            raise
        except Exception as exc:
            await self._handle_failure(task_id, task_type, attempt, started, exc, ctx)
            raise
        finally:
            if trace_token is not None:
                reset_trace_id(trace_token)
            reset_task_id(task_token)

    async def _start_execution(
        self, task_id: str, task_type: str, attempt: int
    ) -> tuple[TaskExecutionContext, AgentSpec] | None:
        task = await self._task_repo.get(task_id)
        if task is None:
            raise NonRetryableError(f"task not found: {task_id}")
        # 已取消任务直接跳过，避免重复执行
        if task.status == TaskStatus.CANCELLED:
            return None
        spec = self._registry.get(task_type)
        if spec is None:
            raise NonRetryableError(f"task_type not registered: {task_type}")

        await self._task_repo.update_status(task_id, TaskStatus.PROCESSING)
        run_id = f"{task_id}:attempt:{attempt}:{uuid4().hex[:8]}"
        thinking_enabled = bool(
            self._settings.thinking_stream_enabled
            and task.metadata.get("enable_thinking_stream", True)
        )
        ctx = TaskExecutionContext(
            task=task,
            attempt=attempt,
            max_attempts=self._settings.worker_max_attempts,
            task_repo=self._task_repo,
            checkpoint_repo=self._checkpoint_repo,
            file_storage=self._file_storage,
            thinking_store=self._thinking_store,
            http_client=self._http_client,
            run_id=run_id,
            trace_id=task.trace_id,
            thinking_enabled=thinking_enabled,
            settings=self._settings,
        )
        return ctx, spec

    async def _finish_execution(
        self, ctx: TaskExecutionContext, spec: AgentSpec, started: float
    ) -> None:
        result_fields = await spec.execute(ctx)
        task_id = ctx.task.task_id
        duration_ms = int((time.perf_counter() - started) * 1000)
        # 执行期间可能被取消：取消状态优先，不能覆盖为 completed
        latest = await self._task_repo.get(task_id)
        if latest is not None and latest.status == TaskStatus.CANCELLED:
            await self._emit_task_done(ctx, "cancelled", "")
            await self._flush(task_id)
            logger.info(
                "task_completed_after_cancel task_type={} duration_ms={}",
                ctx.task.task_type,
                duration_ms,
            )
            return
        await self._task_repo.merge_metadata(
            task_id,
            result_fields,
            status=TaskStatus.COMPLETED,
            progress=100,
            failed_reason="",
            error_message="",
        )
        await self._emit_task_done(ctx, "completed", "")
        await self._flush(task_id)
        logger.info(
            "task_completed task_type={} duration_ms={} input_tokens={} output_tokens={}",
            ctx.task.task_type,
            duration_ms,
            ctx.task.input_tokens,
            ctx.task.output_tokens,
        )

    async def _handle_cancel(
        self, task_id: str, ctx: TaskExecutionContext | None
    ) -> None:
        if ctx is not None:
            try:
                await self._emit_task_done(ctx, "cancelled", "")
            except Exception as exc:  # noqa: BLE001 - 取消收尾阶段不让写入异常掩盖取消
                logger.warning(
                    "emit task_done on cancel failed task_id={} error={}",
                    task_id,
                    _format_exception(exc),
                )
        await self._flush_safe(task_id)
        try:
            latest = await self._task_repo.get(task_id)
            if latest is not None and latest.status not in _TERMINAL_STATUSES:
                await self._task_repo.update_status(task_id, TaskStatus.CANCELLED)
        except Exception as exc:  # noqa: BLE001 - 取消收尾尽力而为
            logger.warning(
                "mark cancelled failed task_id={} error={}",
                task_id,
                _format_exception(exc),
            )

    async def _handle_failure(
        self,
        task_id: str,
        task_type: str,
        attempt: int,
        started: float,
        exc: Exception,
        ctx: TaskExecutionContext | None,
    ) -> None:
        duration_ms = int((time.perf_counter() - started) * 1000)
        max_attempts = self._settings.worker_max_attempts
        error_summary = _format_exception(exc)
        terminal = isinstance(exc, NonRetryableError) or attempt >= max_attempts
        if terminal:
            logger.error(
                "task_failed_terminal task_type={} attempt={}/{} duration_ms={} error={}",
                task_type,
                attempt,
                max_attempts,
                duration_ms,
                error_summary,
            )
            await self._mark_failed(task_id, attempt, error_summary, ctx)
        else:
            logger.warning(
                "task_retry_scheduled task_type={} attempt={}/{} duration_ms={} error={}",
                task_type,
                attempt,
                max_attempts,
                duration_ms,
                error_summary,
            )
        # 瞬态失败：仅刷出已写思维链，保留当前状态交由队列指数退避重试
        await self._flush_safe(task_id)

    async def _mark_failed(
        self,
        task_id: str,
        attempt: int,
        error_summary: str,
        ctx: TaskExecutionContext | None,
    ) -> None:
        try:
            await self._task_repo.update_status(
                task_id,
                TaskStatus.FAILED,
                failed_reason=error_summary,
                error_message=error_summary,
            )
            if ctx is not None:
                await self._emit_task_done(ctx, "failed", error_summary)
        except Exception as cleanup_exc:  # noqa: BLE001 - 不掩盖原始业务异常
            logger.warning(
                "mark failed task_id={} attempt={} error={}",
                task_id,
                attempt,
                _format_exception(cleanup_exc),
            )

    async def _emit_task_done(
        self,
        ctx: TaskExecutionContext,
        task_status: str,
        failed_reason: str,
    ) -> None:
        event = ThinkingEvent(
            event="task_done",
            task_id=ctx.task.task_id,
            agent_name="",
            workflow_name="",
            node_name="",
            node_display_name="",
            prompt_name="",
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            attempt=ctx.attempt,
            node_exec_id=f"{ctx.run_id}:done",
            parent_node_exec_id=f"{ctx.run_id}:root",
            node_seq=0,
            node_type="",
            payload={"task_status": task_status, "failed_reason": failed_reason},
        )
        await ctx.emit_event(event)

    async def _flush(self, task_id: str) -> None:
        if self._thinking_store is not None:
            await self._thinking_store.flush(task_id)

    async def _flush_safe(self, task_id: str) -> None:
        try:
            await self._flush(task_id)
        except Exception as exc:  # noqa: BLE001 - 收尾 flush 失败不掩盖主异常
            logger.warning(
                "flush thinking events failed task_id={} error={}",
                task_id,
                _format_exception(exc),
            )
