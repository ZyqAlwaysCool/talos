"""基于 psycopg3 的异步 PostgreSQL 连接池封装。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def as_sql(sql: str) -> Any:
    """将内部构造的 SQL 字符串断言为 psycopg3 静态类型检查认可的字面量。"""
    return cast(Any, sql)


class DatabasePool:
    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 2,
        max_size: int = 20,
    ) -> None:
        if min_size > max_size:
            raise ValueError("min_size must be <= max_size")
        self._pool: AsyncConnectionPool[AsyncConnection] = AsyncConnectionPool(
            conninfo=database_url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={"row_factory": dict_row},
        )

    async def open(self) -> None:
        await self._pool.open(wait=True)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        async with self._pool.connection() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self._pool.connection() as conn, conn.transaction():
            yield conn

    async def ping(self) -> bool:
        try:
            async with self.connection() as conn:
                await conn.execute("SELECT 1")
            return True
        except Exception:  # noqa: BLE001 - ping must report any connectivity failure
            return False


@asynccontextmanager
async def use_connection(
    pool: DatabasePool,
    conn: AsyncConnection | None = None,
) -> AsyncIterator[AsyncConnection]:
    """复用已有事务连接，或在未提供连接时从连接池获取新连接。"""
    if conn is not None:
        yield conn
        return
    async with pool.connection() as acquired:
        yield acquired
