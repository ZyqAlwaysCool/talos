"""PostgreSQL 认证用户仓储实现。"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from domain.errors import AUTH_ERROR_USER_ALREADY_EXISTS, BusinessError
from domain.models import AuthUser
from infrastructure.database.pool import DatabasePool, as_sql, use_connection

_USER_COLUMNS = "user_id, username, password_hash, is_active, created_at, updated_at"


def _row_to_user(row: Any) -> AuthUser:
    return AuthUser.model_validate(dict(row))


class PgAuthUserRepository:
    def __init__(self, pool: DatabasePool) -> None:
        self._pool = pool

    async def create_user(
        self, user: AuthUser, *, conn: AsyncConnection | None = None
    ) -> AuthUser:
        sql = (
            f"INSERT INTO auth_users ({_USER_COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *"
        )
        params = [
            user.user_id,
            user.username,
            user.password_hash,
            user.is_active,
            user.created_at,
            user.updated_at,
        ]
        try:
            async with use_connection(self._pool, conn) as active, active.cursor() as cur:
                await cur.execute(as_sql(sql), params)
                row = await cur.fetchone()
        except UniqueViolation as exc:
            raise BusinessError(AUTH_ERROR_USER_ALREADY_EXISTS) from exc
        if row is None:
            raise RuntimeError("create user returned no row")
        return _row_to_user(row)

    async def get_by_username(
        self, username: str, *, conn: AsyncConnection | None = None
    ) -> AuthUser | None:
        sql = f"SELECT {_USER_COLUMNS} FROM auth_users WHERE username = %s"
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), [username])
            row = await cur.fetchone()
        return _row_to_user(row) if row is not None else None

    async def get_by_id(
        self, user_id: str, *, conn: AsyncConnection | None = None
    ) -> AuthUser | None:
        sql = f"SELECT {_USER_COLUMNS} FROM auth_users WHERE user_id = %s"
        async with use_connection(self._pool, conn) as active, active.cursor() as cur:
            await cur.execute(as_sql(sql), [user_id])
            row = await cur.fetchone()
        return _row_to_user(row) if row is not None else None
