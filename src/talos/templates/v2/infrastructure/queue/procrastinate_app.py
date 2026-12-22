"""基于 psycopg3 的 Procrastinate 3.x 事务队列运行时。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from types import TracebackType
from typing import Any, cast

import procrastinate
from loguru import logger
from procrastinate import JobContext, RetryDecision
from procrastinate.jobs import Job
from psycopg import AsyncConnection
from typing_extensions import Self

from domain.errors import NonRetryableError
from infrastructure.database.pool import DatabasePool, as_sql

TaskExecutorFn = Callable[[str, str, int], Awaitable[None]]


class ExponentialBackoffRetryStrategy(procrastinate.BaseRetryStrategy):
    """可重试异常指数退避，NonRetryableError 立即终止。"""

    def __init__(self, max_attempts: int = 3, base_seconds: float = 5.0) -> None:
        self.max_attempts = max_attempts
        self.base_seconds = base_seconds

    def get_retry_decision(
        self, *, exception: BaseException, job: Job
    ) -> RetryDecision | None:
        if isinstance(exception, NonRetryableError):
            return None
        # Procrastinate 中 job.attempts 为已尝试次数（首次执行为 0），总尝试达 max_attempts 即停止
        if job.attempts + 1 >= self.max_attempts:
            return None
        delay_seconds = self.base_seconds * (2 ** max(job.attempts, 0))
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
        return RetryDecision(retry_at=retry_at)


class ProcrastinateQueueRuntime:
    """封装 Procrastinate App、通用派发任务与外部事务入队能力。"""

    def __init__(
        self,
        database_url: str,
        max_attempts: int = 3,
        retry_base_seconds: float = 5.0,
        job_timeout_seconds: int = 3600,
        pool_min_size: int = 2,
        pool_max_size: int = 20,
    ) -> None:
        self._retry_strategy = ExponentialBackoffRetryStrategy(
            max_attempts=max_attempts,
            base_seconds=retry_base_seconds,
        )
        self._job_timeout_seconds = job_timeout_seconds
        self._executor: TaskExecutorFn | None = None

        self.app = procrastinate.App(
            connector=procrastinate.PsycopgConnector(
                conninfo=database_url,
                min_size=pool_min_size,
                max_size=pool_max_size,
            )
        )
        # 队列消息只携带轻量指针 (task_id, task_type)
        self._dispatch_task = self.app.task(
            name="dispatch_agent_task",
            pass_context=True,
            retry=self._retry_strategy,
        )(self._run_dispatch)

    async def _run_dispatch(
        self, context: JobContext, task_id: str, task_type: str
    ) -> None:
        executor = self._executor
        if executor is None:
            raise NonRetryableError("Task executor is not registered")
        # 统一对外暴露 1-based 执行轮次（首次执行为 1），与 V1 job_try / ThinkingEvent.attempt 对齐
        attempt = context.job.attempts + 1
        await asyncio.wait_for(
            executor(task_id, task_type, attempt),
            timeout=self._job_timeout_seconds,
        )

    def set_executor(self, executor: TaskExecutorFn) -> None:
        self._executor = executor

    async def open(self) -> None:
        await self.app.open_async()

    async def close(self) -> None:
        await self.app.close_async()

    async def __aenter__(self) -> Self:
        await self.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def enqueue(
        self,
        task_id: str,
        task_type: str,
        queue: str,
        *,
        conn: AsyncConnection | None = None,
    ) -> int:
        deferrer = self._dispatch_task.configure(
            connection=conn,
            queue=queue,
            queueing_lock=task_id,
        )
        return await deferrer.defer_async(task_id=task_id, task_type=task_type)

    async def cancel_job(self, job_id: int, *, abort: bool = True) -> bool:
        try:
            return await self.app.job_manager.cancel_job_by_id_async(
                job_id, abort=abort
            )
        except Exception as exc:  # noqa: BLE001 - 不存在/已终态统一返回 False
            logger.warning("cancel_job failed job_id={} error={}", job_id, exc)
            return False

    async def get_queue_stats(self, pool: DatabasePool) -> list[dict[str, Any]]:
        # 动态按 queue_name 分组，不依赖任何固定队列名
        sql = (
            "SELECT queue_name, "
            "COUNT(*) FILTER (WHERE status = 'todo')::int AS todo, "
            "COUNT(*) FILTER (WHERE status = 'doing')::int AS doing, "
            "COUNT(*) FILTER (WHERE status = 'succeeded')::int AS succeeded, "
            "COUNT(*) FILTER (WHERE status = 'failed')::int AS failed, "
            "COUNT(*) FILTER (WHERE status = 'cancelled')::int AS cancelled, "
            "COUNT(*) FILTER (WHERE status IN ('aborting', 'aborted'))::int AS aborting "
            "FROM procrastinate_jobs "
            "GROUP BY queue_name "
            "ORDER BY queue_name ASC"
        )
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql))
            rows = await cur.fetchall()
        typed_rows = cast(list[dict[str, Any]], rows)
        return [
            {
                "queue_name": str(row["queue_name"]),
                "todo": int(row["todo"] or 0),
                "doing": int(row["doing"] or 0),
                "succeeded": int(row["succeeded"] or 0),
                "failed": int(row["failed"] or 0),
                "cancelled": int(row["cancelled"] or 0),
                "aborting": int(row["aborting"] or 0),
            }
            for row in typed_rows
        ]
