"""有界并发与阻塞下沉原语（全仓仅保留此两种并发原语）。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, ParamSpec, TypeVar, overload

import anyio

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


def _unwrap_exception_group(exc: BaseException) -> BaseException:
    """递归提取 AnyIO TaskGroup 包装的首个原始异常，保持上游异常类型判定一致。"""
    current = exc
    while isinstance(current, BaseExceptionGroup) and current.exceptions:
        current = current.exceptions[0]
    return current


async def run_bounded(
    items: Sequence[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    limit: int,
    return_exceptions: bool = False,
) -> list[Any]:
    """以最多 `limit` 个并发任务执行 `worker`，按 `items` 原始顺序返回结果。

    使用 `anyio.create_task_group()` 保持与 `pydantic_graph` / `httpcore` 同一套
    CancelScope 取消树，避免外层取消时 `httpcore.AsyncShieldCancellation` 失效导致连接泄漏；
    当 `return_exceptions=False` 且任一子任务异常时，取消并等待其余任务收尾后再抛出首个异常。
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    item_list = list(items)
    if not item_list:
        return []

    results: list[Any] = [None] * len(item_list)
    semaphore = anyio.Semaphore(limit)

    async def run_one(index: int, item: T) -> None:
        async with semaphore:
            if not return_exceptions:
                results[index] = await worker(item)
                return
            try:
                results[index] = await worker(item)
            except Exception as exc:  # noqa: BLE001 - return_exceptions=True 收集业务异常但不吞掉取消
                results[index] = exc

    first_error: BaseException | None = None
    try:
        async with anyio.create_task_group() as tg:
            for idx, item in enumerate(item_list):
                tg.start_soon(run_one, idx, item)
    except BaseExceptionGroup as eg:
        first_error = _unwrap_exception_group(eg)

    if first_error is not None:
        raise first_error

    return results


async def run_blocking(
    func: Callable[P, R],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """将同步阻塞函数下沉至工作线程执行，避免阻塞事件循环。"""
    return await asyncio.to_thread(func, *args, **kwargs)
