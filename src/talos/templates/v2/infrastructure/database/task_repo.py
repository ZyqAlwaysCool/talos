"""基于原生 psycopg3 的 PostgreSQL 任务仓储实现。"""

from __future__ import annotations

from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from domain.models import TaskListQuery, TaskRecord, TaskStatistics, TaskStatus
from infrastructure.database.pool import DatabasePool, as_sql, use_connection

_TASK_COLUMNS = (
    "task_id, task_type, status, queue_name, job_id, trace_id, progress, "
    "input_tokens, output_tokens, failed_reason, error_message, error_details, "
    "metadata, created_at, started_at, completed_at, updated_at"
)

_TERMINAL_STATUSES = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.NOTFOUND}
)


def _row_to_task(row: Any) -> TaskRecord:
    return TaskRecord.model_validate(dict(row))


def _statistics_query(task_type: str | None, days: int) -> tuple[str, list[Any]]:
    conditions = ["created_at >= NOW() - make_interval(days => %s::integer)"]
    params: list[Any] = [days]
    if task_type is not None:
        conditions.append("task_type = %s")
        params.append(task_type)
    sql = (
        "SELECT "
        "COUNT(*)::int AS total_tasks, "
        "COUNT(*) FILTER (WHERE status = 'pending')::int AS pending_tasks, "
        "COUNT(*) FILTER (WHERE status = 'processing')::int AS processing_tasks, "
        "COUNT(*) FILTER (WHERE status = 'completed')::int AS completed_tasks, "
        "COUNT(*) FILTER (WHERE status = 'failed')::int AS failed_tasks, "
        "COUNT(*) FILTER (WHERE status = 'cancelled')::int AS cancelled_tasks, "
        "COALESCE(AVG(EXTRACT(EPOCH FROM (completed_at - started_at))) "
        "FILTER (WHERE started_at IS NOT NULL AND completed_at IS NOT NULL), 0.0)::float8 "
        "AS avg_execution_time, "
        "CASE WHEN COUNT(*) FILTER (WHERE status IN ('completed', 'failed')) > 0 "
        "THEN COUNT(*) FILTER (WHERE status = 'completed')::float8 "
        "/ COUNT(*) FILTER (WHERE status IN ('completed', 'failed'))::float8 * 100.0 "
        "ELSE 0.0 END::float8 AS success_rate "
        f"FROM tasks WHERE {' AND '.join(conditions)}"
    )
    return sql, params


def _row_to_statistics(row: dict[str, Any]) -> TaskStatistics:
    return TaskStatistics(
        total_tasks=int(row["total_tasks"] or 0),
        pending_tasks=int(row["pending_tasks"] or 0),
        processing_tasks=int(row["processing_tasks"] or 0),
        completed_tasks=int(row["completed_tasks"] or 0),
        failed_tasks=int(row["failed_tasks"] or 0),
        cancelled_tasks=int(row["cancelled_tasks"] or 0),
        avg_execution_time=float(row["avg_execution_time"] or 0.0),
        success_rate=float(row["success_rate"] or 0.0),
    )


class PgTaskRepository:
    def __init__(self, pool: DatabasePool) -> None:
        self._pool = pool

    @property
    def pool(self) -> DatabasePool:
        return self._pool

    async def create(
        self, task: TaskRecord, *, conn: AsyncConnection | None = None
    ) -> TaskRecord:
        sql = (
            f"INSERT INTO tasks ({_TASK_COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING *"
        )
        params: list[Any] = [
            task.task_id,
            task.task_type,
            task.status.value,
            task.queue_name,
            task.job_id,
            task.trace_id,
            task.progress,
            task.input_tokens,
            task.output_tokens,
            task.failed_reason,
            task.error_message,
            Jsonb(task.error_details) if task.error_details is not None else None,
            Jsonb(task.metadata),
            task.created_at,
            task.started_at,
            task.completed_at,
            task.updated_at,
        ]
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), params)
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("create task returned no row")
        return _row_to_task(row)

    async def bind_job_id(
        self,
        task_id: str,
        job_id: int,
        *,
        conn: AsyncConnection | None = None,
    ) -> bool:
        sql = "UPDATE tasks SET job_id = %s, updated_at = NOW() WHERE task_id = %s"
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), [job_id, task_id])
            return cur.rowcount > 0

    async def get(
        self, task_id: str, *, conn: AsyncConnection | None = None
    ) -> TaskRecord | None:
        sql = f"SELECT {_TASK_COLUMNS} FROM tasks WHERE task_id = %s"
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), [task_id])
            row = await cur.fetchone()
        return _row_to_task(row) if row is not None else None

    async def get_thinking_meta(
        self, task_id: str
    ) -> tuple[TaskStatus, str, bool] | None:
        """仅查询思维链 SSE 预检与终态兜底所需字段，避免拉取整列大体积 metadata。"""
        sql = (
            "SELECT status, failed_reason, "
            "metadata->'enable_thinking_stream' AS enable_thinking_stream "
            "FROM tasks WHERE task_id = %s"
        )
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), [task_id])
            row = await cur.fetchone()
        if row is None:
            return None
        typed = cast(dict[str, Any], row)
        raw_enabled = typed.get("enable_thinking_stream")
        enabled = True if raw_enabled is None else bool(raw_enabled)
        return TaskStatus(typed["status"]), str(typed.get("failed_reason") or ""), enabled

    async def update_status(
        self,
        task_id: str,
        status: TaskStatus,
        *,
        error_message: str | None = None,
        failed_reason: str | None = None,
        error_details: dict[str, Any] | None = None,
        conn: AsyncConnection | None = None,
    ) -> bool:
        sets: list[str] = ["status = %s", "updated_at = NOW()"]
        params: list[Any] = [status.value]

        if error_message is not None:
            sets.append("error_message = %s")
            params.append(error_message)
        if failed_reason is not None:
            sets.append("failed_reason = %s")
            params.append(failed_reason)
        if error_details is not None:
            sets.append("error_details = %s")
            params.append(Jsonb(error_details))
        if status == TaskStatus.PROCESSING:
            # 处理中仅首次写入 started_at，重试不覆盖首次开始时间
            sets.append("started_at = COALESCE(started_at, NOW())")
        if status in _TERMINAL_STATUSES:
            sets.append("completed_at = NOW()")

        sql = f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = %s"
        params.append(task_id)
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), params)
            return cur.rowcount > 0

    async def merge_metadata(
        self,
        task_id: str,
        fields: dict[str, Any],
        *,
        status: TaskStatus | None = None,
        progress: int | None = None,
        failed_reason: str | None = None,
        error_message: str | None = None,
        conn: AsyncConnection | None = None,
    ) -> bool:
        # 使用 jsonb || 原子局部合并，避免先读后写造成并发覆盖
        sets: list[str] = ["metadata = metadata || %s::jsonb", "updated_at = NOW()"]
        params: list[Any] = [Jsonb(fields)]

        if status is not None:
            sets.append("status = %s")
            params.append(status.value)
            if status == TaskStatus.PROCESSING:
                sets.append("started_at = COALESCE(started_at, NOW())")
            if status in _TERMINAL_STATUSES:
                sets.append("completed_at = NOW()")
        if progress is not None:
            sets.append("progress = %s")
            params.append(progress)
        if failed_reason is not None:
            sets.append("failed_reason = %s")
            params.append(failed_reason)
        if error_message is not None:
            sets.append("error_message = %s")
            params.append(error_message)

        sql = f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = %s"
        params.append(task_id)
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), params)
            return cur.rowcount > 0

    async def increment_tokens(
        self,
        task_id: str,
        *,
        input_delta: int,
        output_delta: int,
        conn: AsyncConnection | None = None,
    ) -> bool:
        sql = (
            "UPDATE tasks "
            "SET input_tokens = input_tokens + %s, "
            "output_tokens = output_tokens + %s, "
            "updated_at = NOW() "
            "WHERE task_id = %s"
        )
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), [input_delta, output_delta, task_id])
            return cur.rowcount > 0

    async def list_tasks(self, query: TaskListQuery) -> list[TaskRecord]:
        conditions: list[str] = []
        params: list[Any] = []
        if query.task_type is not None:
            conditions.append("task_type = %s")
            params.append(query.task_type)
        if query.status is not None:
            conditions.append("status = %s")
            params.append(query.status.value)

        where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = (
            f"SELECT {_TASK_COLUMNS} FROM tasks{where_clause} "
            "ORDER BY created_at DESC, task_id DESC LIMIT %s OFFSET %s"
        )
        params.extend([query.limit, query.offset])
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), params)
            rows = await cur.fetchall()
        return [_row_to_task(row) for row in rows]

    async def get_statistics(
        self, task_type: str | None = None, days: int = 7
    ) -> TaskStatistics:
        if days < 0:
            raise ValueError("days must be >= 0")
        sql, params = _statistics_query(task_type, days)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), params)
            row = await cur.fetchone()
        if row is None:
            return TaskStatistics()
        return _row_to_statistics(cast(dict[str, Any], row))

    async def delete_expired_tasks(self, retention_days: int) -> int:
        if retention_days < 0:
            raise ValueError("retention_days must be >= 0")
        # 仅清理终态且超过保留期的任务，级联删除关联 checkpoint 与 thinking 事件
        sql = (
            "DELETE FROM tasks "
            "WHERE status IN ('completed', 'failed', 'cancelled', 'not_found') "
            "AND created_at < NOW() - make_interval(days => %s::integer)"
        )
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), [retention_days])
            return max(cur.rowcount, 0)
