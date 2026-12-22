"""多逻辑队列 Worker：每个队列独立并发槽位与优雅停机。"""

from __future__ import annotations

import asyncio
import signal
from typing import Any

from infrastructure.config import QueueWorkerSpec
from infrastructure.queue.procrastinate_app import ProcrastinateQueueRuntime


class MultiQueueWorker:
    def __init__(
        self,
        queue_runtime: ProcrastinateQueueRuntime,
        queue_specs: list[QueueWorkerSpec],
        *,
        include_maintenance: bool = False,
        poll_interval: float = 0.2,
        shutdown_graceful_timeout: float = 30.0,
    ) -> None:
        self._queue_runtime = queue_runtime
        specs = list(queue_specs)
        if include_maintenance and not any(s.name == "maintenance" for s in specs):
            specs.append(QueueWorkerSpec(name="maintenance", concurrency=1))
        self._queue_specs = specs
        self._poll_interval = poll_interval
        self._shutdown_graceful_timeout = shutdown_graceful_timeout
        self._shutdown_event = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._started = False

    async def _run_queue(self, spec: QueueWorkerSpec) -> None:
        await self._queue_runtime.app.run_worker_async(
            queues=[spec.name],
            concurrency=spec.concurrency,
            install_signal_handlers=False,
            name=f"worker-{spec.name}",
            fetch_job_polling_interval=self._poll_interval,
            abort_job_polling_interval=self._poll_interval,
            listen_notify=True,
            shutdown_graceful_timeout=self._shutdown_graceful_timeout,
        )

    async def run(self) -> None:
        if not self._queue_specs:
            await self._shutdown_event.wait()
            return
        self._shutdown_event.clear()
        tasks = self._spawn_queue_tasks()
        shutdown_waiter: asyncio.Task[bool] = asyncio.create_task(
            self._shutdown_event.wait(), name="queue-worker-shutdown"
        )
        self._started = True
        try:
            await self._supervise(tasks, shutdown_waiter)
        finally:
            await self._shutdown_tasks(tasks, shutdown_waiter)

    def _spawn_queue_tasks(self) -> list[asyncio.Task[None]]:
        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(self._run_queue(spec), name=f"queue-worker-{spec.name}")
            for spec in self._queue_specs
        ]
        self._tasks = tasks
        return tasks

    async def _supervise(
        self,
        tasks: list[asyncio.Task[None]],
        shutdown_waiter: asyncio.Task[bool],
    ) -> None:
        pending: set[asyncio.Task[Any]] = {*tasks, shutdown_waiter}
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            if shutdown_waiter in done:
                break
            self._raise_first_error(done)
            if all(task.done() for task in tasks):
                break

    @staticmethod
    def _raise_first_error(done: set[asyncio.Task[Any]]) -> None:
        for task in done:
            if task.cancelled():
                continue
            exc = task.exception()
            if exc is not None:
                raise exc

    async def _shutdown_tasks(
        self,
        tasks: list[asyncio.Task[None]],
        shutdown_waiter: asyncio.Task[bool],
    ) -> None:
        self._started = False
        if not shutdown_waiter.done():
            shutdown_waiter.cancel()
        await asyncio.gather(shutdown_waiter, return_exceptions=True)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []

    def request_shutdown(self) -> None:
        self._shutdown_event.set()
        for task in self._tasks:
            if not task.done():
                task.cancel()

    def install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.request_shutdown)
            except (NotImplementedError, RuntimeError):
                # Windows 或非主线程环境下不支持 add_signal_handler
                continue
