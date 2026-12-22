"""单连接 PostgreSQL LISTEN 扇出，用于唤醒按 task_id 分组的订阅者。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from loguru import logger
from psycopg import AsyncConnection, sql


class PgThinkingEventListener:
    def __init__(
        self,
        database_url: str,
        channel_name: str = "thinking_events",
        *,
        reconnect_initial_seconds: float = 0.2,
        reconnect_max_seconds: float = 5.0,
        startup_timeout_seconds: float = 5.0,
    ) -> None:
        self._database_url = database_url
        self._channel_name = channel_name
        self._reconnect_initial_seconds = reconnect_initial_seconds
        self._reconnect_max_seconds = reconnect_max_seconds
        self._startup_timeout_seconds = startup_timeout_seconds
        self._subscribers: dict[str, set[asyncio.Event]] = {}
        self._task: asyncio.Task[None] | None = None
        self._conn: AsyncConnection | None = None
        self._stopping = False
        self._ready = asyncio.Event()

    @property
    def active_subscriber_count(self) -> int:
        return sum(len(events) for events in self._subscribers.values())

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            return
        self._stopping = False
        self._ready = asyncio.Event()
        self._task = asyncio.create_task(
            self._listen_loop(), name="pg-thinking-listener"
        )
        try:
            await asyncio.wait_for(
                self._ready.wait(), timeout=self._startup_timeout_seconds
            )
        except asyncio.TimeoutError:
            # 首次连接未就绪时保持后台退避重连，不阻塞调用方启动
            logger.warning("thinking listener startup timed out, retrying in background")

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001 - 停机阶段记录并继续清理
                logger.warning("thinking listener stop error: {}", exc)
        conn = self._conn
        self._conn = None
        if conn is not None and not conn.closed:
            try:
                await conn.close()
            except Exception as exc:  # noqa: BLE001 - 连接可能已断开
                logger.debug("thinking listener close error: {}", exc)
        self._ready.clear()

    def _dispatch_notification(self, task_id: str) -> None:
        events = self._subscribers.get(task_id)
        if not events:
            return
        for event in list(events):
            event.set()

    async def _listen_loop(self) -> None:
        backoff = self._reconnect_initial_seconds
        while not self._stopping:
            connected = await self._listen_once()
            if connected:
                backoff = self._reconnect_initial_seconds
            if self._stopping:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self._reconnect_max_seconds)

    async def _listen_once(self) -> bool:
        conn: AsyncConnection | None = None
        connected = False
        try:
            conn = await AsyncConnection.connect(self._database_url, autocommit=True)
            self._conn = conn
            listen_sql = sql.SQL("LISTEN {}").format(
                sql.Identifier(self._channel_name)
            )
            await conn.execute(listen_sql)
            connected = True
            self._ready.set()
            await self._consume_notifications(conn)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 任意连接异常触发退避重连
            if not self._stopping:
                logger.warning("thinking listener connection lost: {}", exc)
        finally:
            await self._close_connection(conn)
        return connected

    async def _consume_notifications(self, conn: AsyncConnection) -> None:
        async for notification in conn.notifies():
            if self._stopping:
                break
            self._dispatch_notification(notification.payload)

    async def _close_connection(self, conn: AsyncConnection | None) -> None:
        self._conn = None
        if conn is None or conn.closed:
            return
        try:
            await conn.close()
        except Exception as exc:  # noqa: BLE001 - 连接可能已断开
            logger.debug("thinking listener close error: {}", exc)

    @asynccontextmanager
    async def subscribe(self, task_id: str) -> AsyncIterator[asyncio.Event]:
        event = asyncio.Event()
        subscribers = self._subscribers.setdefault(task_id, set())
        subscribers.add(event)
        try:
            yield event
        finally:
            current = self._subscribers.get(task_id)
            if current is not None:
                current.discard(event)
                if not current:
                    self._subscribers.pop(task_id, None)
