"""有界并发与连接池防泄漏回归测试。"""

from __future__ import annotations

import asyncio
from typing import Any

import anyio
import httpx
import pytest

from infrastructure.concurrency import run_blocking, run_bounded


async def test_run_bounded_preserves_order_and_limit() -> None:
    active = 0
    max_active = 0
    lock = asyncio.Lock()

    async def worker(item: int) -> int:
        nonlocal active, max_active
        async with lock:
            active += 1
            max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        async with lock:
            active -= 1
        return item * 2

    results = await run_bounded(list(range(8)), worker, limit=3)
    assert results == [i * 2 for i in range(8)]
    assert max_active == 3
    assert active == 0


async def test_run_blocking_returns_result() -> None:
    assert await run_blocking(lambda a, b: a + b, 3, 4) == 7


async def test_run_bounded_cancelled_by_anyio_scope_releases_httpx_connections() -> None:
    """回归验证：外层 anyio CancelScope 取消嵌套 run_bounded 时，httpx 连接池零泄漏。"""
    max_conns = 6
    in_flight = 0
    all_in_flight = asyncio.Event()
    server_mode = {"slow": True}

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal in_flight
        try:
            await reader.read(4096)
            if server_mode["slow"]:
                in_flight += 1
                if in_flight >= max_conns:
                    all_in_flight.set()
                await asyncio.sleep(5)
            else:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/retrieve"

    try:
        async with httpx.AsyncClient(
            limits=httpx.Limits(max_connections=max_conns),
            timeout=httpx.Timeout(2.0, pool=1.0),
        ) as client:

            async def _nested_rag() -> None:
                async def _outer(_: int) -> list[Any]:
                    return await run_bounded(
                        range(2),
                        lambda __: client.post(url, json={"q": "x"}),
                        limit=2,
                        return_exceptions=True,
                    )

                await run_bounded(range(3), _outer, limit=3)

            async def _failing_sibling() -> None:
                await asyncio.wait_for(all_in_flight.wait(), timeout=2.0)
                raise RuntimeError("bad_docx")

            assert isinstance(client._transport, httpx.AsyncHTTPTransport)
            pool = client._transport._pool
            for _ in range(3):
                in_flight = 0
                all_in_flight.clear()
                with pytest.raises(ExceptionGroup) as exc_info:
                    async with anyio.create_task_group() as tg:
                        tg.start_soon(_nested_rag)
                        tg.start_soon(_failing_sibling)
                assert any(
                    isinstance(err, RuntimeError) and str(err) == "bad_docx"
                    for err in exc_info.value.exceptions
                )
                active_conns = [c for c in pool.connections if not c.is_available()]
                assert active_conns == []

            server_mode["slow"] = False
            resp = await client.get(url)
            assert resp.status_code == 200
            assert resp.text == "ok"
    finally:
        server.close()
        await server.wait_closed()
