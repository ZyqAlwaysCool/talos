"""任务应用服务：负责事务化创建、统一查询、取消、统计与分页列表。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import ValidationError

from application.registry import AgentRegistry, AgentSpec
from application.thinking_service import build_workflow_views
from domain.errors import (
    COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR,
    get_error_message,
    invalid_param_error,
)
from domain.models import (
    TaskListQuery,
    TaskRecord,
    TaskStatistics,
    TaskStatus,
    generate_task_id,
)
from domain.ports import FileStorage
from infrastructure.database.pool import DatabasePool
from infrastructure.database.task_repo import PgTaskRepository
from infrastructure.queue.procrastinate_app import ProcrastinateQueueRuntime
from infrastructure.streaming.pg_event_store import PgThinkingEventStore

_TERMINAL_STATUSES = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.NOTFOUND}
)


class TaskService:
    """编排任务的事务创建与统一查询、取消等管理操作。"""

    def __init__(
        self,
        registry: AgentRegistry,
        pool: DatabasePool,
        task_repo: PgTaskRepository,
        queue_runtime: ProcrastinateQueueRuntime,
        file_storage: FileStorage,
        thinking_store: PgThinkingEventStore | None = None,
    ) -> None:
        self._registry = registry
        self._pool = pool
        self._task_repo = task_repo
        self._queue_runtime = queue_runtime
        self._file_storage = file_storage
        self._thinking_store = thinking_store

    def _require_spec(self, task_type: str) -> AgentSpec:
        spec = self._registry.get(task_type)
        if spec is None:
            raise invalid_param_error(f"未注册的 task_type: {task_type}")
        return spec

    def _validate_with_schema(
        self, spec: AgentSpec, metadata: dict[str, Any]
    ) -> dict[str, Any]:
        """基于 AgentSpec.input_schema 执行默认强类型边界校验。"""
        try:
            parsed = spec.input_schema.model_validate(metadata)
        except ValidationError as exc:
            first_error = exc.errors()[0]
            loc = ".".join(str(part) for part in first_error.get("loc", ()))
            msg = str(first_error.get("msg", "参数校验失败"))
            detail = f"{spec.task_type} 参数校验失败 ({loc}): {msg}" if loc else (
                f"{spec.task_type} 参数校验失败: {msg}"
            )
            raise invalid_param_error(detail) from exc
        return parsed.model_dump()

    async def _validate_metadata(
        self, spec: AgentSpec, metadata: dict[str, Any]
    ) -> dict[str, Any]:
        """执行默认 Schema 校验、可选同步补充校验与可选异步预处理钩子。"""
        normalized = self._validate_with_schema(spec, dict(metadata))
        if spec.validate_input is not None:
            normalized = spec.validate_input(normalized)
        if spec.prepare_input is not None:
            normalized = await spec.prepare_input(normalized, self._task_repo)
        return normalized

    async def _persist_task(
        self,
        *,
        task_id: str,
        task_type: str,
        spec: AgentSpec,
        metadata: dict[str, Any],
        trace_id: str,
    ) -> int:
        task = TaskRecord(
            task_id=task_id,
            task_type=task_type,
            status=TaskStatus.PENDING,
            queue_name=spec.queue_name,
            trace_id=trace_id,
            metadata=metadata,
        )
        # 任务记录、队列 job 与 job_id 绑定必须在同一数据库事务中原子提交
        async with self._pool.transaction() as conn:
            await self._task_repo.create(task, conn=conn)
            job_id = await self._queue_runtime.enqueue(
                task_id, task_type, spec.queue_name, conn=conn
            )
            bound = await self._task_repo.bind_job_id(task_id, job_id, conn=conn)
            if not bound:
                raise RuntimeError(f"failed to bind job id for task {task_id}")
        logger.bind(task_id=task_id).info(
            "task_created task_type={} queue={} job_id={}",
            task_type,
            spec.queue_name,
            job_id,
        )
        return job_id

    async def _delete_saved_file_safe(self, saved_path: str) -> None:
        try:
            await self._file_storage.delete(saved_path)
        except Exception as cleanup_exc:  # noqa: BLE001 - 清理失败仅告警
            logger.warning(
                "delete uploaded file failed path={} error={}",
                saved_path,
                cleanup_exc,
            )

    async def create_task(
        self,
        task_type: str,
        metadata: dict[str, Any],
        *,
        trace_id: str = "",
    ) -> str:
        spec = self._require_spec(task_type)
        normalized = await self._validate_metadata(spec, metadata)
        task_id = generate_task_id(spec.id_prefix)
        await self._persist_task(
            task_id=task_id,
            task_type=task_type,
            spec=spec,
            metadata=normalized,
            trace_id=trace_id,
        )
        return task_id

    async def create_task_with_file(
        self,
        task_type: str,
        metadata: dict[str, Any],
        *,
        filename: str,
        content: bytes,
        trace_id: str = "",
    ) -> str:
        if not filename or not filename.strip():
            raise invalid_param_error("文件名为空")
        spec = self._require_spec(task_type)
        if not spec.supports_file_upload:
            raise invalid_param_error(f"task_type 不支持文件上传: {task_type}")
        task_id = generate_task_id(spec.id_prefix)
        ext = Path(filename).suffix or ""
        relative_path = f"{task_type}/{task_id}{ext}"
        saved_path = await self._file_storage.save(relative_path, content)
        meta = {**metadata, "file_path": saved_path}
        try:
            normalized = await self._validate_metadata(spec, meta)
            # 若业务输入模型未显式声明 file_path，保留服务端落盘路径供 Worker 执行读取
            normalized.setdefault("file_path", saved_path)
            await self._persist_task(
                task_id=task_id,
                task_type=task_type,
                spec=spec,
                metadata=normalized,
                trace_id=trace_id,
            )
        except Exception:
            # 入库/入队或校验失败时清理已落盘文件，避免孤儿文件
            await self._delete_saved_file_safe(saved_path)
            raise
        return task_id

    async def query_task(self, task_id: str) -> tuple[int, str, dict[str, Any]]:
        resolved = self._registry.resolve_by_task_id(task_id)
        if resolved is None:
            payload = {"task_id": task_id, "task_type": "", "detail": {}}
            return (
                COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR,
                f"{get_error_message(COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR)}：不支持的 task_id 前缀",
                payload,
            )
        matched_prefix, spec = resolved
        task = await self._task_repo.get(task_id)
        if task is None:
            payload = {"task_id": task_id, "task_type": matched_prefix, "detail": {}}
            return (
                COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR,
                f"{get_error_message(COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR)}：任务不存在: {task_id}",
                payload,
            )
        records = (
            await self._thinking_store.fetch_events(task_id, limit=5000)
            if self._thinking_store is not None
            else []
        )
        workflow_nodes, workflow_tree = build_workflow_views(records)
        detail = spec.build_query_detail(task, workflow_nodes, workflow_tree)
        return (
            0,
            "success",
            {"task_id": task_id, "task_type": matched_prefix, "detail": detail},
        )

    async def cancel_task(self, task_id: str) -> bool:
        task = await self._task_repo.get(task_id)
        if task is None:
            return False
        if task.status in _TERMINAL_STATUSES:
            return False
        if task.job_id is not None:
            try:
                await self._queue_runtime.cancel_job(task.job_id, abort=True)
            except Exception as exc:  # noqa: BLE001 - 队列取消失败仍落库取消状态
                logger.warning(
                    "cancel queue job failed task_id={} job_id={} error={}",
                    task_id,
                    task.job_id,
                    exc,
                )
        await self._task_repo.update_status(task_id, TaskStatus.CANCELLED)
        logger.bind(task_id=task_id).info("task_cancelled_by_api task_type={}", task.task_type)
        return True

    async def list_tasks(self, query: TaskListQuery) -> list[TaskRecord]:
        return await self._task_repo.list_tasks(query)

    async def get_statistics(
        self, task_type: str | None = None, days: int = 7
    ) -> TaskStatistics:
        return await self._task_repo.get_statistics(task_type=task_type, days=days)

    async def get_queue_stats(self) -> list[dict[str, Any]]:
        return await self._queue_runtime.get_queue_stats(self._pool)
