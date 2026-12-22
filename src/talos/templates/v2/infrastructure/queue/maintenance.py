"""队列维护任务：僵尸任务恢复与过期数据清理。"""

from __future__ import annotations

from typing import Any

import procrastinate

from infrastructure.database.pool import DatabasePool, as_sql
from infrastructure.database.task_repo import PgTaskRepository
from infrastructure.queue.procrastinate_app import ProcrastinateQueueRuntime

MAINTENANCE_QUEUE_NAME = "maintenance"


async def recover_stalled_jobs_once(
    app: procrastinate.App, *, seconds_since_heartbeat: float = 120.0
) -> int:
    """按 Worker 心跳超时判定僵死任务（避免误杀合法长耗时任务）并重新入队。"""
    stalled_jobs = await app.job_manager.get_stalled_jobs(
        seconds_since_heartbeat=seconds_since_heartbeat
    )
    recovered = 0
    for job in stalled_jobs:
        # 重新置为 todo 并递增 attempts，由存活 worker 重新领取
        await app.job_manager.retry_job(job)
        recovered += 1
    return recovered


async def cleanup_expired_data_once(
    pool: DatabasePool,
    task_repo: PgTaskRepository,
    *,
    retention_days: int,
) -> dict[str, int]:
    tasks_deleted = await task_repo.delete_expired_tasks(retention_days)
    sql = (
        "DELETE FROM procrastinate_jobs j "
        "WHERE j.status IN ('succeeded', 'failed', 'cancelled', 'aborted') "
        "AND COALESCE(("
        "SELECT MAX(e.at) FROM procrastinate_events e WHERE e.job_id = j.id"
        "), NOW()) < NOW() - make_interval(days => %s::integer)"
    )
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(as_sql(sql), [retention_days])
        jobs_deleted = max(cur.rowcount, 0)
    return {"tasks_deleted": tasks_deleted, "jobs_deleted": jobs_deleted}


def register_maintenance_tasks(
    queue_runtime: ProcrastinateQueueRuntime,
    task_repo: PgTaskRepository,
    *,
    stalled_seconds: int,
    retention_days: int,
) -> None:
    """注册 Procrastinate 周期维护任务（独立 maintenance 队列 + queueing_lock 防多副本重跑）。"""

    app = queue_runtime.app
    recover_name = "maintenance_recover_stalled_jobs"
    cleanup_name = "maintenance_cleanup_expired_data"
    if recover_name in app.tasks or cleanup_name in app.tasks:
        return

    @app.periodic(cron="*/2 * * * *", periodic_id="recover_stalled_jobs")
    @app.task(
        name=recover_name,
        queue=MAINTENANCE_QUEUE_NAME,
        queueing_lock="maintenance:recover_stalled_jobs",
    )
    async def _recover_stalled(timestamp: int) -> None:
        del timestamp
        await recover_stalled_jobs_once(
            app, seconds_since_heartbeat=float(stalled_seconds)
        )

    @app.periodic(cron="0 3 * * *", periodic_id="cleanup_expired_data")
    @app.task(
        name=cleanup_name,
        queue=MAINTENANCE_QUEUE_NAME,
        queueing_lock="maintenance:cleanup_expired_data",
    )
    async def _cleanup_expired(timestamp: int) -> None:
        del timestamp
        await cleanup_expired_data_once(
            task_repo.pool,
            task_repo,
            retention_days=retention_days,
        )

    # 显式引用闭包，避免静态检查认为任务函数未使用
    _: tuple[Any, ...] = (_recover_stalled, _cleanup_expired)
