"""PostgreSQL 检查点仓储实现：支撑按单元断点续跑。"""

from __future__ import annotations

from typing import Any, cast

from psycopg.types.json import Jsonb

from infrastructure.database.pool import DatabasePool, as_sql


def _payload_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


class PgCheckpointRepository:
    def __init__(self, pool: DatabasePool) -> None:
        self._pool = pool

    async def upsert_unit(
        self,
        task_id: str,
        namespace: str,
        unit_id: str,
        payload: dict[str, Any],
        attempt: int = 1,
    ) -> None:
        sql = (
            "INSERT INTO task_checkpoints "
            "(task_id, namespace, unit_id, payload, attempt, status, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, 'done', NOW(), NOW()) "
            "ON CONFLICT (task_id, namespace, unit_id) DO UPDATE SET "
            "payload = EXCLUDED.payload, attempt = EXCLUDED.attempt, "
            "status = 'done', updated_at = NOW()"
        )
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                as_sql(sql),
                [task_id, namespace, unit_id, Jsonb(payload), attempt],
            )

    async def load_namespace(self, task_id: str, namespace: str) -> dict[str, dict[str, Any]]:
        sql = (
            "SELECT unit_id, payload FROM task_checkpoints "
            "WHERE task_id = %s AND namespace = %s AND status = 'done' "
            "ORDER BY created_at ASC, unit_id ASC"
        )
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), [task_id, namespace])
            rows = cast(list[dict[str, Any]], await cur.fetchall())
        return {str(row["unit_id"]): _payload_dict(row["payload"]) for row in rows}

    async def list_done_unit_ids(self, task_id: str, namespace: str) -> list[str]:
        sql = (
            "SELECT unit_id FROM task_checkpoints "
            "WHERE task_id = %s AND namespace = %s AND status = 'done' "
            "ORDER BY created_at ASC, unit_id ASC"
        )
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(sql), [task_id, namespace])
            rows = cast(list[dict[str, Any]], await cur.fetchall())
        return [str(row["unit_id"]) for row in rows]
