"""共享运行时基础设施装配器：按创建逆序统一释放资源。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

import httpx

from infrastructure.config import AppSettings
from infrastructure.database.pool import DatabasePool
from infrastructure.queue.procrastinate_app import ProcrastinateQueueRuntime
from infrastructure.storage.local_file_storage import LocalFileStorage
from infrastructure.streaming.pg_event_store import PgThinkingEventStore


@dataclass
class SharedInfra:
    settings: AppSettings
    db_pool: DatabasePool
    queue_runtime: ProcrastinateQueueRuntime
    file_storage: LocalFileStorage
    thinking_store: PgThinkingEventStore
    http_client: httpx.AsyncClient


@asynccontextmanager
async def open_shared_infra(settings: AppSettings) -> AsyncGenerator[SharedInfra, None]:
    database_url = settings.resolved_database_url
    db_pool = DatabasePool(
        database_url,
        min_size=settings.pg_pool_min_size,
        max_size=settings.pg_pool_max_size,
    )
    queue_runtime = ProcrastinateQueueRuntime(
        database_url,
        max_attempts=settings.worker_max_attempts,
        retry_base_seconds=float(settings.worker_retry_base_seconds),
        job_timeout_seconds=settings.worker_job_timeout,
        pool_min_size=settings.pg_pool_min_size,
        pool_max_size=settings.pg_pool_max_size,
    )
    file_storage = LocalFileStorage(
        settings.local_storage_dir,
        max_size_bytes=settings.max_upload_size_mb * 1024 * 1024,
    )
    thinking_store = PgThinkingEventStore(
        db_pool,
        batch_interval_ms=settings.thinking_batch_interval_ms,
        batch_max_chars=settings.thinking_batch_max_chars,
    )
    http_client = httpx.AsyncClient(timeout=float(settings.llm_timeout))

    async with AsyncExitStack() as stack:
        await db_pool.open()
        stack.push_async_callback(db_pool.close)
        await queue_runtime.open()
        stack.push_async_callback(queue_runtime.close)
        stack.push_async_callback(thinking_store.close)
        stack.push_async_callback(http_client.aclose)
        yield SharedInfra(
            settings=settings,
            db_pool=db_pool,
            queue_runtime=queue_runtime,
            file_storage=file_storage,
            thinking_store=thinking_store,
            http_client=http_client,
        )
