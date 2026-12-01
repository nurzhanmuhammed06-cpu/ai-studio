"""Parallel Execution Manager (§5): worker pool over the persistent task queue."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .security import SecurityManager
from .tasks import Status, TaskEngine

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[str]]
Notifier = Callable[[dict[str, Any]], Awaitable[None]]


class PermanentError(Exception):
    """Do not retry (e.g. bad input, approval required)."""


class Executor:
    def __init__(
        self,
        engine: TaskEngine,
        security: SecurityManager,
        handlers: dict[str, Handler],
        *,
        workers: int = 3,
        max_attempts: int = 3,
        retry_base_delay_s: float = 2.0,
        notify: Notifier | None = None,
        poll_interval_s: float = 1.0,
    ):
        self.engine = engine
        self.security = security
        self.handlers = handlers
        self.workers = workers
        self.max_attempts = max_attempts
        self.retry_base_delay_s = retry_base_delay_s
        self.notify = notify
        self.poll_interval_s = poll_interval_s
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._running: dict[int, asyncio.Task] = {}
        self._stopping = False

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        self._stopping = False
        self._tasks = [asyncio.create_task(self._worker(i), name=f"worker-{i}") for i in range(self.workers)]

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    def cancel_running(self, task_id: int) -> None:
        t = self._running.get(task_id)
        if t:
            t.cancel()

    def cancel_all_running(self) -> None:
        for t in list(self._running.values()):
            t.cancel()

    @property
    def active(self) -> int:
        return len(self._running)

    async def run_until_idle(self, timeout: float = 10.0) -> None:
        """Test helper: process the queue until nothing pending/running remains."""
        async def _loop():
            while True:
                c = self.engine.counts()
                if not c.get("pending") and not c.get("running") and not self._running:
                    return
                await asyncio.sleep(0.02)
        await asyncio.wait_for(_loop(), timeout)

    async def _worker(self, n: int) -> None:
        while not self._stopping:
            if not self.security.accepts_new_work():
                await self._sleep()
                continue
            task = self.engine.claim_next()
            if task is None:
                await self._sleep()
                continue
            job = asyncio.create_task(self._run_one(task))
            self._running[task["id"]] = job
            try:
                await job
            except asyncio.CancelledError:
                if self._stopping:
                    raise
                if not self.engine.is_cancelled(task["id"]):
                    self.engine.set_status(task["id"], Status.CANCELLED, detail="cancelled while running")
            finally:
                self._running.pop(task["id"], None)

    async def _sleep(self) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), self.poll_interval_s)
        except TimeoutError:
            pass

    async def _run_one(self, task: dict[str, Any]) -> None:
        tid = task["id"]
        handler = self.handlers.get(task["kind"])
        if handler is None:
            self.engine.set_status(tid, Status.FAILED, error=f"нет обработчика для '{task['kind']}'")
            await self._notify(tid)
            return
        try:
            result = await handler(task)
        except asyncio.CancelledError:
            raise
        except PermanentError as e:
            self.engine.set_status(tid, Status.FAILED, error=str(e))
            await self._notify(tid)
            return
        except Exception as e:  # noqa: BLE001
            log.exception("task %s failed (attempt %s)", tid, task["attempts"])
            if task["attempts"] < self.max_attempts:
                delay = self.retry_base_delay_s * (2 ** (task["attempts"] - 1))
                self.engine.set_status(tid, Status.WAITING, detail=f"retry in {delay:.0f}s: {str(e)[:200]}")
                asyncio.get_running_loop().call_later(delay, self._requeue, tid)
            else:
                self.engine.set_status(tid, Status.FAILED, error=str(e)[:1000])
                await self._notify(tid)
            return
        if self.engine.is_cancelled(tid):
            return
        self.engine.set_status(tid, Status.COMPLETED, result=result)
        await self._notify(tid)

    def _requeue(self, tid: int) -> None:
        row = self.engine.get(tid)
        if row and row["status"] == Status.WAITING:
            self.engine.set_status(tid, Status.PENDING, detail="retry")
            self.wake()

    async def _notify(self, tid: int) -> None:
        if self.notify:
            try:
                await self.notify(self.engine.get(tid))
            except Exception:  # noqa: BLE001
                log.exception("notify failed for task %s", tid)
