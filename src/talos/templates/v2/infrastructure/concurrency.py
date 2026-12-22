"""有界并发与阻塞下沉原语（全仓仅保留此两种并发原语）。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, ParamSpec, TypeVar, overload

T = TypeVar("T")
R = TypeVar("R")
P = ParamSpec("P")


@overload
async def run_bounded(
    items: Sequence[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    limit: int,
    return_exceptions: Literal[False] = False,
) -> list[R]: ...


@overload
async def run_bounded(
    items: Sequence[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    limit: int,
    return_exceptions: Literal[True],
) -> list[R | BaseException]: ...


async def run_bounded(
    items: Sequence[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    limit: int,
    return_exceptions: bool = False,
) -> list[Any]:
    """以最多 `limit` 个并发任务执行 `worker`，按 `items` 原始顺序返回结果。

    当 `return_exceptions=False` 且任一子任务异常时，会取消并等待其余未完成任务，
    避免遗留孤儿协程。
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    item_list = list(items)
    if not item_list:
        return []

    semaphore = asyncio.Semaphore(limit)

    async def run_one(item: T) -> R:
        async with semaphore:
            return await worker(item)

    tasks: list[asyncio.Task[R]] = [
        asyncio.create_task(run_one(item)) for item in item_list
    ]

    if return_exceptions:
        return list(await asyncio.gather(*tasks, return_exceptions=True))

    try:
        await _wait_all_or_fail(tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    return [task.result() for task in tasks]


async def _wait_all_or_fail(tasks: list[asyncio.Task[Any]]) -> None:
    pending: set[asyncio.Task[Any]] = set(tasks)
    while pending:
        done, pending = await asyncio.wait(
            pending, return_when=asyncio.FIRST_COMPLETED
        )
        for finished in done:
            _raise_if_failed(finished)


def _raise_if_failed(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        raise asyncio.CancelledError()
    exc = task.exception()
    if exc is not None:
        raise exc


async def run_blocking(
    func: Callable[P, R],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """将同步阻塞函数下沉至工作线程执行，避免阻塞事件循环。"""
    return await asyncio.to_thread(func, *args, **kwargs)
