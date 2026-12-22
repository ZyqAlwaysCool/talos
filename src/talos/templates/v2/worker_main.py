"""Worker 进程入口：装配执行器并按配置并发消费多个逻辑队列。"""

from __future__ import annotations

import asyncio

from loguru import logger

from agent import register_all_agents
from application.registry import AgentRegistry
from application.task_runner import TaskRunner
from infrastructure.config import AppSettings, get_settings
from infrastructure.database.checkpoint_repo import PgCheckpointRepository
from infrastructure.database.task_repo import PgTaskRepository
from infrastructure.logging import setup_logging
from infrastructure.queue.maintenance import register_maintenance_tasks
from infrastructure.queue.worker import MultiQueueWorker
from infrastructure.runtime import open_shared_infra


async def run_worker(settings: AppSettings) -> None:
    """启动并运行多队列 Worker 直到收到退出信号。"""
    settings.validate_runtime_configs()
    registry = AgentRegistry()
    register_all_agents(registry)
    async with open_shared_infra(settings) as infra:
        task_repo = PgTaskRepository(infra.db_pool)
        checkpoint_repo = PgCheckpointRepository(infra.db_pool)
        register_maintenance_tasks(
            infra.queue_runtime,
            task_repo,
            stalled_seconds=settings.worker_stalled_seconds,
            retention_days=settings.data_retention_days,
        )
        runner = TaskRunner(
            settings,
            registry,
            task_repo,
            checkpoint_repo,
            infra.file_storage,
            infra.thinking_store,
            infra.http_client,
        )
        infra.queue_runtime.set_executor(runner.execute)
        worker = MultiQueueWorker(
            infra.queue_runtime,
            settings.parse_worker_queues(),
            include_maintenance=True,
        )
        worker.install_signal_handlers()
        logger.info(
            "Worker startup complete queues={} max_attempts={}",
            settings.worker_queues,
            settings.worker_max_attempts,
        )
        try:
            await worker.run()
        finally:
            logger.info("Worker shutdown begin")
    logger.info("Worker shutdown complete")


def main() -> None:
    settings = get_settings()
    setup_logging(
        level=settings.log_level,
        log_dir=settings.log_dir,
        file_suffix="_worker",
        console=settings.log_console_enabled,
    )
    asyncio.run(run_worker(settings))


if __name__ == "__main__":
    main()
