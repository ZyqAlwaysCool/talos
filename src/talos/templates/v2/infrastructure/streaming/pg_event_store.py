"""PostgreSQL 思维链事件存储：微批写入与增量游标读取。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, cast

from loguru import logger
from psycopg.types.json import Jsonb

from domain.models import ThinkingEvent, ThinkingEventRecord
from infrastructure.database.pool import DatabasePool, as_sql

_INSERT_EVENT_SQL = (
    "INSERT INTO task_thinking_events "
    "(task_id, run_id, attempt, event_type, payload) "
    "VALUES (%s, %s, %s, %s, %s)"
)

_FETCH_EVENTS_SQL = (
    "SELECT seq, task_id, run_id, attempt, event_type, payload, created_at "
    "FROM task_thinking_events "
    "WHERE task_id = %s AND seq > %s "
    "ORDER BY seq ASC LIMIT %s"
)

_DELTA_EVENT = "node_thinking_delta"


@dataclass
class _DeltaBuffer:
    task_id: str
    node_exec_id: str
    run_id: str
    attempt: int
    event_data: dict[str, Any]
    order: int
    first_ts: float
    parts: list[str] = field(default_factory=list)
    chars: int = 0


@dataclass
class _EventRow:
    task_id: str
    run_id: str
    attempt: int
    event_type: str
    payload: dict[str, Any]


class PgThinkingEventStore:
    def __init__(
        self,
        pool: DatabasePool,
        batch_interval_ms: int = 150,
        batch_max_chars: int = 128,
        channel_name: str = "thinking_events",
    ) -> None:
        self._pool = pool
        self._batch_interval_ms = batch_interval_ms
        self._batch_max_chars = batch_max_chars
        self._channel_name = channel_name
        self._buffers: dict[tuple[str, str], _DeltaBuffer] = {}
        self._next_order = 0
        self._lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None

    def _buffer_to_row(self, buffer: _DeltaBuffer) -> _EventRow:
        # 完整保留 16 字段 SSE/归档协议信封，只合并内层 payload.delta
        envelope = dict(buffer.event_data)
        inner_payload = dict(envelope.get("payload") or {})
        inner_payload["delta"] = "".join(buffer.parts)
        envelope["payload"] = inner_payload
        return _EventRow(
            task_id=buffer.task_id,
            run_id=buffer.run_id,
            attempt=buffer.attempt,
            event_type=_DELTA_EVENT,
            payload=envelope,
        )

    async def _insert_rows_locked(self, rows: list[_EventRow]) -> None:
        if not rows:
            return
        notify_tasks: list[str] = []
        seen_tasks: set[str] = set()
        async with self._pool.transaction() as conn, conn.cursor() as cur:
            for row in rows:
                await cur.execute(
                    as_sql(_INSERT_EVENT_SQL),
                    [
                        row.task_id,
                        row.run_id,
                        row.attempt,
                        row.event_type,
                        Jsonb(row.payload),
                    ],
                )
                if row.task_id not in seen_tasks:
                    seen_tasks.add(row.task_id)
                    notify_tasks.append(row.task_id)
            for task_id in notify_tasks:
                # 通知仅携带 task_id，避免 8KB payload 限制
                await cur.execute(
                    as_sql("SELECT pg_notify(%s, %s)"),
                    [self._channel_name, task_id],
                )

    async def _flush_expired_locked(self, now: float) -> None:
        expired_keys = [
            key
            for key, buffer in self._buffers.items()
            if (now - buffer.first_ts) * 1000.0 >= self._batch_interval_ms
        ]
        if not expired_keys:
            return
        expired = sorted(
            (self._buffers.pop(key) for key in expired_keys),
            key=lambda item: item.order,
        )
        await self._insert_rows_locked([self._buffer_to_row(item) for item in expired])

    async def write(self, event: ThinkingEvent) -> None:
        async with self._lock:
            now = time.monotonic()
            await self._flush_expired_locked(now)
            if event.event == _DELTA_EVENT:
                await self._write_delta_locked(event, now)
                return
            await self._write_non_delta_locked(event)

    async def _write_delta_locked(self, event: ThinkingEvent, now: float) -> None:
        delta = event.payload.get("delta", "")
        if not isinstance(delta, str) or not delta:
            return
        key = (event.task_id, event.node_exec_id)
        buffer = self._buffers.get(key)
        if buffer is None:
            buffer = self._create_delta_buffer_locked(event, now)
            self._buffers[key] = buffer
        else:
            self._update_delta_buffer(buffer, event)
        buffer.parts.append(delta)
        buffer.chars += len(delta)
        await self._maybe_flush_buffer_locked(key, buffer)

    def _create_delta_buffer_locked(
        self, event: ThinkingEvent, now: float
    ) -> _DeltaBuffer:
        event_data = event.model_dump(mode="json")
        event_data["payload"] = {
            key: value for key, value in event.payload.items() if key != "delta"
        }
        buffer = _DeltaBuffer(
            task_id=event.task_id,
            node_exec_id=event.node_exec_id,
            run_id=event.run_id,
            attempt=event.attempt,
            event_data=event_data,
            order=self._next_order,
            first_ts=now,
        )
        self._next_order += 1
        return buffer

    @staticmethod
    def _update_delta_buffer(buffer: _DeltaBuffer, event: ThinkingEvent) -> None:
        extra_payload = {
            key: value for key, value in event.payload.items() if key != "delta"
        }
        buffer.run_id = event.run_id
        buffer.attempt = event.attempt
        buffer.event_data["run_id"] = event.run_id
        buffer.event_data["attempt"] = event.attempt
        buffer.event_data["ts"] = event.ts
        inner = dict(buffer.event_data.get("payload") or {})
        inner.update(extra_payload)
        buffer.event_data["payload"] = inner

    async def _maybe_flush_buffer_locked(
        self, key: tuple[str, str], buffer: _DeltaBuffer
    ) -> None:
        elapsed_ms = (time.monotonic() - buffer.first_ts) * 1000.0
        if buffer.chars < self._batch_max_chars and elapsed_ms < self._batch_interval_ms:
            self._schedule_flush_timer_locked()
            return
        del self._buffers[key]
        await self._insert_rows_locked([self._buffer_to_row(buffer)])

    def _schedule_flush_timer_locked(self) -> None:
        """存在未刷盘缓冲且设置了时间窗口时，按需挂起一次性后台定时刷盘任务。"""
        if self._batch_interval_ms <= 0:
            return
        if self._flush_task is not None and not self._flush_task.done():
            return
        self._flush_task = asyncio.create_task(
            self._delayed_flush_loop(), name="pg-thinking-flush-timer"
        )

    def _next_flush_delay_locked(self, now: float) -> float | None:
        if not self._buffers:
            return None
        earliest_ts = min(buf.first_ts for buf in self._buffers.values())
        remaining_ms = self._batch_interval_ms - (now - earliest_ts) * 1000.0
        return max(0.005, remaining_ms / 1000.0)

    async def _delayed_flush_loop(self) -> None:
        """在无后续 delta 写入时按时间窗口自动刷盘，避免尾部思考文本滞留 Worker 内存。"""
        try:
            while True:
                async with self._lock:
                    delay = self._next_flush_delay_locked(time.monotonic())
                if delay is None:
                    return
                await asyncio.sleep(delay)
                async with self._lock:
                    await self._flush_expired_locked(time.monotonic())
                    if not self._buffers:
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台定时刷盘异常仅告警，不影响主流程
            logger.warning("thinking delayed flush failed error={}", exc)

    async def _write_non_delta_locked(self, event: ThinkingEvent) -> None:
        buffers = self._pop_buffers_locked(event.task_id)
        rows = [self._buffer_to_row(item) for item in buffers]
        rows.append(
            _EventRow(
                task_id=event.task_id,
                run_id=event.run_id,
                attempt=event.attempt,
                event_type=event.event,
                payload=event.model_dump(mode="json"),
            )
        )
        await self._insert_rows_locked(rows)

    def _pop_buffers_locked(self, task_id: str | None) -> list[_DeltaBuffer]:
        if task_id is None:
            keys = list(self._buffers)
        else:
            keys = [key for key in self._buffers if key[0] == task_id]
        return sorted(
            (self._buffers.pop(key) for key in keys),
            key=lambda item: item.order,
        )

    async def flush(self, task_id: str | None = None) -> int:
        async with self._lock:
            buffers = self._pop_buffers_locked(task_id)
            if not buffers:
                return 0
            await self._insert_rows_locked(
                [self._buffer_to_row(item) for item in buffers]
            )
            return len(buffers)

    async def close(self) -> None:
        task = self._flush_task
        self._flush_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.flush(None)

    async def fetch_events(
        self,
        task_id: str,
        *,
        after_seq: int = 0,
        limit: int = 100,
    ) -> list[ThinkingEventRecord]:
        if limit < 1:
            return []
        # 仅本地存在未刷盘缓冲时才加锁刷新（API 只读进程免锁直查）
        if self._buffers:
            async with self._lock:
                await self._flush_expired_locked(time.monotonic())
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(as_sql(_FETCH_EVENTS_SQL), [task_id, after_seq, limit])
            rows = await cur.fetchall()
        typed_rows = cast(list[dict[str, Any]], rows)
        # PG 表结构为可信内部边界，直接构造模型避免回放路径逐行 Pydantic 校验开销
        return [
            ThinkingEventRecord.model_construct(
                seq=int(row["seq"]),
                task_id=str(row["task_id"]),
                run_id=str(row.get("run_id") or ""),
                attempt=int(row.get("attempt") or 1),
                event_type=str(row["event_type"]),
                payload=row["payload"] if isinstance(row.get("payload"), dict) else {},
                created_at=row["created_at"],
            )
            for row in typed_rows
        ]
