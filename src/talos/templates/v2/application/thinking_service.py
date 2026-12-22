"""思维链事件聚合视图与兼容 V1 的 SSE 流式推送服务。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from time import monotonic
from typing import Any, cast

from loguru import logger

from application.registry import AgentRegistry
from domain.models import TaskStatus, ThinkingEvent, ThinkingEventRecord
from infrastructure.config import AppSettings
from infrastructure.database.task_repo import PgTaskRepository
from infrastructure.streaming.pg_event_listener import PgThinkingEventListener
from infrastructure.streaming.pg_event_store import PgThinkingEventStore

_TERMINAL_STATUSES = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
)
_NODE_EVENT_TYPES = frozenset(
    {"node_start", "node_thinking_delta", "node_end", "node_error"}
)
# 单批从 PG 回放/拉取事件上限，减少历史回放 SQL 往返次数
_FETCH_BATCH_LIMIT = 500


def _select_latest_run_records(
    records: list[ThinkingEventRecord],
) -> list[ThinkingEventRecord]:
    if not records:
        return []
    latest_seq = -1
    latest_run_id = ""
    for record in records:
        if record.run_id and record.seq >= latest_seq:
            latest_seq = record.seq
            latest_run_id = record.run_id
    if not latest_run_id:
        return list(records)
    return [record for record in records if record.run_id == latest_run_id]


def _new_node(event: ThinkingEvent) -> dict[str, Any]:
    return {
        "node_id": event.node_exec_id,
        "parent_node_id": event.parent_node_exec_id,
        "node_name": event.node_name,
        "title": event.node_display_name or event.node_name,
        "prompt_name": event.prompt_name,
        "node_content": "",
        "node_status": "pending",
        "node_type": "llm" if event.node_type == "llm" else "workflow",
        "node_seq": max(0, event.node_seq),
        "started_at": "",
        "ended_at": "",
        "error_message": "",
    }


def _merge_node_name(node: dict[str, Any], event: ThinkingEvent) -> None:
    if not node["node_name"] and event.node_name:
        node["node_name"] = event.node_name
        if not node["title"] or node["title"] == event.node_name:
            node["title"] = event.node_display_name or event.node_name


def _merge_node_fields(node: dict[str, Any], event: ThinkingEvent) -> None:
    if not node["parent_node_id"] and event.parent_node_exec_id:
        node["parent_node_id"] = event.parent_node_exec_id
    _merge_node_name(node, event)
    if not node["prompt_name"] and event.prompt_name:
        node["prompt_name"] = event.prompt_name
    if node["node_type"] != "llm" and event.node_type == "llm":
        node["node_type"] = "llm"
    node["node_seq"] = max(int(node["node_seq"]), max(0, event.node_seq))


def _apply_node_event(
    node: dict[str, Any], event: ThinkingEvent, record: ThinkingEventRecord
) -> None:
    timestamp = record.created_at.isoformat()
    if event.event == "node_start":
        node["node_status"] = "process"
        node["started_at"] = node["started_at"] or timestamp
        return
    if event.event == "node_thinking_delta":
        delta = event.payload.get("delta")
        if isinstance(delta, str) and delta:
            node["node_content"] = str(node["node_content"]) + delta
        return
    if event.event == "node_end":
        if node["node_status"] != "failed":
            node["node_status"] = "completed"
        node["ended_at"] = node["ended_at"] or timestamp
        return
    if event.event == "node_error":
        node["node_status"] = "failed"
        node["error_message"] = str(event.payload.get("message", ""))
        node["ended_at"] = node["ended_at"] or timestamp


def _aggregate_nodes(records: list[ThinkingEventRecord]) -> list[dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = {}
    ordered_node_ids: list[str] = []
    for record in sorted(records, key=lambda item: item.seq):
        event = ThinkingEvent.model_validate(record.payload)
        if event.event not in _NODE_EVENT_TYPES or not event.node_exec_id:
            continue
        node = nodes.get(event.node_exec_id)
        if node is None:
            node = _new_node(event)
            nodes[event.node_exec_id] = node
            ordered_node_ids.append(event.node_exec_id)
        else:
            _merge_node_fields(node, event)
        _apply_node_event(node, event, record)
    node_list = [nodes[node_id] for node_id in ordered_node_ids]
    node_list.sort(key=lambda item: int(item["node_seq"]))
    return node_list


def _build_tree_node(
    node_id: str,
    node_map: dict[str, dict[str, Any]],
    children_map: dict[str, list[str]],
    ancestors: frozenset[str],
) -> dict[str, Any]:
    tree_node = dict(node_map[node_id])
    sub_nodes: list[dict[str, Any]] = []
    for child_id in children_map.get(node_id, []):
        if child_id in ancestors:
            continue
        sub_nodes.append(
            _build_tree_node(child_id, node_map, children_map, ancestors | {child_id})
        )
    tree_node["sub_nodes"] = sub_nodes
    return tree_node


def _collect_tree_node_ids(
    tree_node: dict[str, Any], included_ids: set[str]
) -> None:
    included_ids.add(str(tree_node["node_id"]))
    sub_nodes = cast(list[dict[str, Any]], tree_node.get("sub_nodes") or [])
    for child in sub_nodes:
        _collect_tree_node_ids(child, included_ids)


def _build_node_tree(node_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    node_map = {str(node["node_id"]): node for node in node_list}
    children_map: dict[str, list[str]] = {}
    roots: list[str] = []
    for node in node_list:
        node_id = str(node["node_id"])
        parent_id = str(node["parent_node_id"] or "")
        if parent_id and parent_id != node_id and parent_id in node_map:
            children_map.setdefault(parent_id, []).append(node_id)
        else:
            roots.append(node_id)
    for children in children_map.values():
        children.sort(key=lambda child_id: int(node_map[child_id]["node_seq"]))

    workflow_tree = [
        _build_tree_node(root_id, node_map, children_map, frozenset({root_id}))
        for root_id in roots
    ]
    included_ids: set[str] = set()
    for tree_node in workflow_tree:
        _collect_tree_node_ids(tree_node, included_ids)
    for node in node_list:
        node_id = str(node["node_id"])
        if node_id not in included_ids:
            workflow_tree.append(
                _build_tree_node(
                    node_id, node_map, children_map, frozenset({node_id})
                )
            )
    return workflow_tree


def build_workflow_views(
    records: list[ThinkingEventRecord],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将最近一次运行的思维链事件聚合为兼容 V1 的节点列表与树形视图。"""
    if not records:
        return [], []
    selected = _select_latest_run_records(records)
    if not selected:
        return [], []
    node_list = _aggregate_nodes(selected)
    workflow_nodes = [dict(node) for node in node_list]
    return workflow_nodes, _build_node_tree(node_list)


def split_thinking_delta_payload(
    event_name: str,
    payload: dict[str, Any],
    chunk_size: int = 128,
) -> list[dict[str, Any]]:
    """将超长 node_thinking_delta 载荷按兼容 V1 的分片元数据切分。"""
    if event_name != "node_thinking_delta":
        return [payload]
    event_payload = payload.get("payload")
    if not isinstance(event_payload, dict):
        return [payload]
    delta = event_payload.get("delta")
    if not isinstance(delta, str) or not delta:
        return [payload]

    normalized_chunk_size = max(1, int(chunk_size))
    if len(delta) <= normalized_chunk_size:
        return [payload]

    chunks = [
        delta[index : index + normalized_chunk_size]
        for index in range(0, len(delta), normalized_chunk_size)
    ]
    total_chunks = len(chunks)
    split_payloads: list[dict[str, Any]] = []
    for chunk_index, chunk in enumerate(chunks, start=1):
        split_event_payload = dict(event_payload)
        split_event_payload["delta"] = chunk
        split_event_payload["chunk_index"] = chunk_index
        split_event_payload["chunk_total"] = total_chunks
        split_payload = dict(payload)
        split_payload["payload"] = split_event_payload
        split_payloads.append(split_payload)
    return split_payloads


class ThinkingStreamService:
    """基于 PostgreSQL 事件表提供兼容 V1 协议的 SSE 思维链流服务。"""

    def __init__(
        self,
        settings: AppSettings,
        task_repo: PgTaskRepository,
        thinking_store: PgThinkingEventStore,
        thinking_listener: PgThinkingEventListener,
        registry: AgentRegistry,
        *,
        chunk_size: int = 128,
    ) -> None:
        self._settings = settings
        self._task_repo = task_repo
        self._thinking_store = thinking_store
        self._thinking_listener = thinking_listener
        self._registry = registry
        self._chunk_size = max(1, int(chunk_size))

    async def stream_task_thinking(
        self,
        task_id: str,
        *,
        trace_id: str = "",
        poll_timeout_seconds: float = 2.0,
        ping_interval_seconds: float = 5.0,
        status_poll_interval_seconds: float = 10.0,
    ) -> AsyncIterator[str]:
        preflight_events, aborted = await self._validate_stream_preflight(
            task_id, trace_id
        )
        for event in preflight_events:
            yield event
        if aborted:
            return

        stream_key = f"{self._settings.thinking_channel_prefix}:{{{task_id}}}"
        started = monotonic()
        close_reason = "done"
        logger.info("thinking_stream_started task_id={} trace_id={}", task_id, trace_id)
        yield self._format_sse_event(
            "ready",
            {
                "task_id": task_id,
                "trace_id": trace_id,
                "stream_key": stream_key,
            },
        )

        try:
            async with aclosing(
                self._stream_loop(
                    task_id,
                    trace_id,
                    poll_timeout_seconds=poll_timeout_seconds,
                    ping_interval_seconds=ping_interval_seconds,
                    status_poll_interval_seconds=status_poll_interval_seconds,
                )
            ) as events:
                async for event in events:
                    yield event
        except asyncio.CancelledError:
            close_reason = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - SSE 流中途异常转为 error 事件
            close_reason = "error"
            logger.warning(
                "Thinking stream failed. task_id={} trace_id={} error={}",
                task_id,
                trace_id,
                str(exc),
            )
            yield self._message_event("error", task_id, trace_id, str(exc))
        finally:
            logger.info(
                "thinking_stream_closed task_id={} trace_id={} reason={} duration_ms={}",
                task_id,
                trace_id,
                close_reason,
                int((monotonic() - started) * 1000),
            )

    async def _validate_stream_preflight(
        self, task_id: str, trace_id: str
    ) -> tuple[list[str], bool]:
        if not self._settings.thinking_stream_enabled:
            return [
                self._message_event(
                    "error",
                    task_id,
                    trace_id,
                    "Thinking stream is disabled by service config.",
                )
            ], True
        if self._registry.resolve_by_task_id(task_id) is None:
            return [
                self._message_event(
                    "error",
                    task_id,
                    trace_id,
                    "No thinking resolver registered for this task prefix.",
                )
            ], True
        meta = await self._task_repo.get_thinking_meta(task_id)
        if meta is None:
            return [
                self._message_event("error", task_id, trace_id, "Task not found.")
            ], True
        _, _, stream_enabled = meta
        if not stream_enabled:
            return [
                self._message_event(
                    "warning",
                    task_id,
                    trace_id,
                    "Thinking stream is not enabled for this task.",
                )
            ], False
        return [], False

    @staticmethod
    def _maybe_log_replay_completed(
        *,
        already_logged: bool,
        task_id: str,
        trace_id: str,
        replay_events: int,
        last_seq: int,
        started: float,
    ) -> bool:
        if already_logged:
            return True
        logger.info(
            "thinking_stream_replay_completed task_id={} trace_id={} events={} last_seq={} duration_ms={}",
            task_id,
            trace_id,
            replay_events,
            last_seq,
            int((monotonic() - started) * 1000),
        )
        return True

    async def _stream_loop(
        self,
        task_id: str,
        trace_id: str,
        *,
        poll_timeout_seconds: float,
        ping_interval_seconds: float,
        status_poll_interval_seconds: float,
    ) -> AsyncGenerator[str, None]:
        last_seq = 0
        loop_started = monotonic()
        last_ping = loop_started
        last_status_poll = 0.0
        replay_logged = False
        replay_events = 0
        async with self._thinking_listener.subscribe(task_id) as wake_event:
            while True:
                # 先清通知再查库，避免查询期间新事件通知丢失
                wake_event.clear()
                records = await self._thinking_store.fetch_events(
                    task_id, after_seq=last_seq, limit=_FETCH_BATCH_LIMIT
                )
                chunks, done, last_seq = self._collect_record_events(
                    records, last_seq
                )
                if not replay_logged:
                    replay_events += len(chunks)
                for chunk in chunks:
                    yield chunk
                if done:
                    self._maybe_log_replay_completed(
                        already_logged=replay_logged,
                        task_id=task_id,
                        trace_id=trace_id,
                        replay_events=replay_events,
                        last_seq=last_seq,
                        started=loop_started,
                    )
                    return
                if records:
                    continue
                replay_logged = self._maybe_log_replay_completed(
                    already_logged=replay_logged,
                    task_id=task_id,
                    trace_id=trace_id,
                    replay_events=replay_events,
                    last_seq=last_seq,
                    started=loop_started,
                )

                now = monotonic()
                fallback, last_status_poll = await self._poll_terminal_event(
                    task_id,
                    trace_id,
                    last_status_poll,
                    now,
                    status_poll_interval_seconds,
                )
                if fallback is not None:
                    yield fallback
                    return
                if now - last_ping >= ping_interval_seconds:
                    last_ping = now
                    yield self._format_sse_event(
                        "ping",
                        {
                            "task_id": task_id,
                            "trace_id": trace_id,
                            "last_event_id": str(last_seq),
                        },
                    )
                await self._wait_for_wake(wake_event, poll_timeout_seconds)

    def _collect_record_events(
        self, records: list[ThinkingEventRecord], last_seq: int
    ) -> tuple[list[str], bool, int]:
        events: list[str] = []
        for record in records:
            last_seq = max(last_seq, record.seq)
            payload = record.payload
            event_name = str(payload.get("event") or record.event_type)
            for part in split_thinking_delta_payload(
                event_name, payload, chunk_size=self._chunk_size
            ):
                events.append(self._format_sse_event(event_name, part))
            if event_name == "task_done":
                return events, True, last_seq
        return events, False, last_seq

    async def _poll_terminal_event(
        self,
        task_id: str,
        trace_id: str,
        last_status_poll: float,
        now: float,
        status_poll_interval_seconds: float,
    ) -> tuple[str | None, float]:
        if (
            last_status_poll != 0.0
            and now - last_status_poll < status_poll_interval_seconds
        ):
            return None, last_status_poll
        event = await self._check_terminal_fallback(task_id, trace_id)
        return event, now

    async def _check_terminal_fallback(
        self, task_id: str, trace_id: str
    ) -> str | None:
        meta = await self._task_repo.get_thinking_meta(task_id)
        if meta is None:
            return None
        status, raw_failed_reason, _ = meta
        if status not in _TERMINAL_STATUSES:
            return None
        failed_reason = raw_failed_reason if status == TaskStatus.FAILED else ""
        done_payload = self._build_fallback_task_done(
            task_id=task_id,
            trace_id=trace_id,
            task_status=status.value,
            failed_reason=failed_reason,
        )
        return self._format_sse_event("task_done", done_payload)

    @staticmethod
    async def _wait_for_wake(wake_event: asyncio.Event, timeout: float) -> None:
        try:
            await asyncio.wait_for(wake_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return

    def _message_event(
        self, event: str, task_id: str, trace_id: str, message: str
    ) -> str:
        return self._format_sse_event(
            event,
            {
                "task_id": task_id,
                "trace_id": trace_id,
                "message": message,
            },
        )

    @staticmethod
    def _format_sse_event(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _build_fallback_task_done(
        *,
        task_id: str,
        trace_id: str,
        task_status: str,
        failed_reason: str,
    ) -> dict[str, Any]:
        # 兜底 task_done 同样补齐 16 字段信封，保持与线上事件协议一致
        event = ThinkingEvent(
            event="task_done",
            task_id=task_id,
            trace_id=trace_id,
            run_id=f"{task_id}:fallback",
            attempt=1,
            node_exec_id=f"{task_id}:fallback:done",
            parent_node_exec_id=f"{task_id}:fallback:root",
            payload={"task_status": task_status, "failed_reason": failed_reason},
        )
        return event.model_dump(mode="json")
