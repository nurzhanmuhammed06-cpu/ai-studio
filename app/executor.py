"""Parallel Execution Manager (§5): worker pool over the persistent task queue."""
from __future__ import annotations

import asyncio
import logging
import time
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from .owner_requests import NeedsOwner
from .security import SecurityManager
from .tasks import Status, TaskEngine

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[str]]
Notifier = Callable[[dict[str, Any]], Awaitable[None]]


class PermanentError(Exception):
    """Do not retry (e.g. bad input, approval required)."""


class Deferred(Exception):
    """The task cannot run now but nothing is wrong with it (e.g. no capable model is available).

    The task goes back to the queue with not_before=retry_at, keeps its state and does not use up attempts.
    """

    def __init__(self, reason: str, retry_at: float | None = None):
        super().__init__(reason)
        self.retry_at = retry_at


class NeedsApproval(Exception):
    """The task wants the owner's "Да" before an important action (see approvals.py)."""

    def __init__(self, key: str, question: str):
        super().__init__(question)
        self.key = key
        self.question = question


class Suspend(Exception):
    """The task waits for its sub-tasks (e.g. a milestone of a deep project). It sleeps in 'waiting' without
    using an attempt and is put back in the queue when every task in `children` has finished."""

    def __init__(self, children: list[int], reason: str = "ждёт подзадачи"):
        super().__init__(reason)
        self.children = list(children)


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
        max_defer_s: float = 48 * 3600,
        min_defer_s: float = 30.0,
    ):
        self.engine = engine
        self.security = security
        self.handlers = handlers
        self.workers = workers
        self.max_attempts = max_attempts
        self.retry_base_delay_s = retry_base_delay_s
        self.notify = notify
        self.on_error = None  # (task, error, traceback) → bug control (app/bugs.py); returns the bug's id
        self.on_bug = None  # (task, bug id) → the id of a fix cycle the task waits for, or None (bugs.hotfix)
        self.on_finish = None  # (task) when it completed or failed → self-reflection (app/reflect.py)
        self.poll_interval_s = poll_interval_s
        self.max_defer_s = max_defer_s
        self.min_defer_s = min_defer_s
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._running: dict[int, asyncio.Task] = {}
        self._kinds: dict[int, str] = {}
        self._stopping = False
        # app/parallel.py: how many slots may be busy now (None: every worker takes work, the old behaviour)
        self.limit: Callable[[], int] | None = None
        # «максимум»: the owner's tasks count only their own slots, so self-improvement never makes them wait
        self.owner_first: Callable[[], bool] | None = None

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

    def running_ids(self) -> list[int]:
        return list(self._running)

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
                if not self.engine.count_ready() and not c.get("running") and not self._running:
                    return
                await asyncio.sleep(0.02)
        await asyncio.wait_for(_loop(), timeout)

    def load(self, owner_only: bool = False) -> int:
        """Busy slots: a heavy task takes two, a chat answer none (app/parallel.py); owner_only — without
        KARA's own background work (self-improvement)."""
        from .parallel import BACKGROUND, cost
        flat = self._flat()
        return sum(cost(k, flat) for k in self._kinds.values() if not (owner_only and k in BACKGROUND))

    def _flat(self) -> bool:
        """«Максимум»: every task counts as one place (the owner sets the number of tasks at once)."""
        return bool(self.owner_first and self.owner_first())

    def _claim(self) -> dict[str, Any] | None:
        if self.limit is None:
            return self.engine.claim_next()
        from .parallel import BACKGROUND, INTERACTIVE
        from .parallel import HEAVY as heavy
        HEAVY = set() if self._flat() else heavy  # noqa: N806
        limit, load = self.limit(), self.load()
        free = limit - load
        if free >= 2 or (free == 1 and load == 0):
            return self.engine.claim_next()
        if free == 1:
            task = self.engine.claim_next(exclude=HEAVY)  # a heavy task needs two free slots
            if task:
                return task
        if self.owner_first and self.owner_first():
            # the slots are held by self-improvement: the owner's work still starts, as if it were not there
            own = self.load(owner_only=True)
            free_own = limit - own
            if free_own >= 2 or (free_own == 1 and own == 0):
                return self.engine.claim_next(exclude=BACKGROUND)
            if free_own == 1:
                return self.engine.claim_next(exclude=HEAVY | BACKGROUND)
        if free <= 0:
            return self.engine.claim_next(kinds=INTERACTIVE)  # KARA always answers in chat
        return None

    async def _worker(self, n: int) -> None:
        while not self._stopping:
            if not self.security.accepts_new_work():
                await self._sleep()
                continue
            task = self._claim()
            if task is None:
                await self._sleep()
                continue
            job = asyncio.create_task(self._run_one(task))
            self._running[task["id"]] = job
            self._kinds[task["id"]] = task.get("kind") or ""
            try:
                await job
            except asyncio.CancelledError:
                if self._stopping:
                    raise
                if not self.engine.is_cancelled(task["id"]):
                    self.engine.set_status(task["id"], Status.CANCELLED, detail="cancelled while running")
            finally:
                self._running.pop(task["id"], None)
                self._kinds.pop(task["id"], None)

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
            self._report(task, str(e), "")
            self._wake_parent(task)
            await self._notify(tid)
            return
        except Deferred as e:
            await self._defer(task, e)
            return
        except Suspend as e:
            self.engine.update_checkpoint(tid, waiting_on=e.children)
            self.engine.set_status(tid, Status.WAITING, detail=f"children {e.children}",
                                   attempts=max(task["attempts"] - 1, 0))
            if self.engine.wake_parent_if_done(tid):  # children may already be finished
                self.wake()
            return
        except NeedsOwner as e:  # waits for the owner's answer to a request (app/owner_requests.py)
            self.engine.set_status(tid, Status.WAITING, detail=f"owner_request:{e.request_id}",
                                   attempts=max(task["attempts"] - 1, 0))
            return
        except NeedsApproval as e:
            self.engine.update_checkpoint(tid, approval={"key": e.key, "question": e.question,
                                                         "asked_at": time.time()})
            self.engine.set_status(tid, Status.WAITING, detail="approval",
                                   attempts=max(task["attempts"] - 1, 0))
            await self._notify(tid, approval=True)
            return
        except Exception as e:  # noqa: BLE001
            log.exception("task %s failed (attempt %s)", tid, task["attempts"])
            bug = self._report(task, f"{type(e).__name__}: {e}", traceback.format_exc())
            fix = self._hotfix(task, bug)
            if fix:  # a bug in KARA's own code: fixed first (tests, review, deploy), then the task goes on
                self.engine.update_checkpoint(tid, waiting_on=[fix], hotfix={"bug": bug, "fix": fix,
                                                                             "at": time.time()})
                self.engine.set_status(tid, Status.WAITING, detail=f"жду исправления ошибки B{bug}: цикл #{fix}",
                                       attempts=max(task["attempts"] - 1, 0))
                if self.engine.wake_parent_if_done(tid):
                    self.wake()
                self.wake()
                return
            if task["attempts"] < self.max_attempts:
                delay = self.retry_base_delay_s * (2 ** (task["attempts"] - 1))
                # persisted (not a timer): a retry scheduled before a restart is not lost
                self.engine.defer(tid, time.time() + delay, f"retry in {delay:.0f}s: {str(e)[:200]}",
                                  refund_attempt=False)
                self.wake_later(delay)
            else:
                self.engine.set_status(tid, Status.FAILED, error=str(e)[:1000])
                self._wake_parent(task)
                await self._notify(tid)
            return
        if self.engine.is_cancelled(tid):
            self._wake_parent(task)
            return
        self.engine.set_status(tid, Status.COMPLETED, result=result)
        self._wake_parent(task)
        await self._notify(tid)

    def _report(self, task: dict[str, Any], error: str, trace: str) -> Any:
        if self.on_error is not None:
            try:
                return self.on_error(task, error, trace)
            except Exception:  # noqa: BLE001 — reporting must never break the executor
                log.debug("error report failed", exc_info=True)
        return None

    def _hotfix(self, task: dict[str, Any], bug: Any) -> int | None:
        """bug control (app/bugs.py hotfix): the id of the fix cycle this task should wait for, or None."""
        if self.on_bug is None or not bug or (task.get("checkpoint") or {}).get("hotfix"):
            return None  # one fix per task: if it fails again after the fix, the usual retries go on
        try:
            return self.on_bug(task, bug)
        except Exception:  # noqa: BLE001
            log.debug("hotfix failed", exc_info=True)
            return None

    def _wake_parent(self, task: dict[str, Any]) -> None:
        if task.get("parent_id") and self.engine.wake_parent_if_done(task["parent_id"]):
            self.wake()
        if task.get("kind") == "upgrade" and self.engine.wake_waiters(task["id"]):
            self.wake()

    def wake_later(self, delay: float) -> None:
        try:
            asyncio.get_running_loop().call_later(delay, self.wake)
        except RuntimeError:
            pass

    async def _defer(self, task: dict[str, Any], e: Deferred) -> None:
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        since = cp.get("deferred_since") or time.time()
        if time.time() - since > self.max_defer_s:
            self.engine.set_status(tid, Status.FAILED,
                                   error=f"{e}. Задача ждала подходящую модель дольше "
                                         f"{self.max_defer_s / 3600:.0f} ч и снята; /resume_task {tid} — повторить")
            await self._notify(tid)
            return
        retry_at = max(e.retry_at or 0, time.time() + self.min_defer_s)
        self.engine.defer(tid, retry_at, str(e))
        cp = self.engine.update_checkpoint(tid, deferrals=int(cp.get("deferrals", 0)) + 1, deferred_since=since,
                                           deferred_reason=str(e)[:300])
        self.wake_later(retry_at - time.time())
        if cp["deferrals"] == 1:  # tell the owner once, not on every re-check
            await self._notify(tid, deferred=True)

    async def _notify(self, tid: int, *, deferred: bool = False, approval: bool = False) -> None:
        if self.on_finish is not None and not deferred and not approval:
            try:
                task = self.engine.get(tid)
                if task and task["status"] in ("completed", "failed"):
                    self.on_finish(task)
            except Exception:  # noqa: BLE001 — learning must never break the executor
                log.debug("on_finish failed", exc_info=True)
        if self.notify:
            try:
                task = self.engine.get(tid)
                if deferred:
                    task["deferred"] = True
                if approval:
                    task["approval"] = (task.get("checkpoint") or {}).get("approval")
                await self.notify(task)
            except Exception:  # noqa: BLE001
                log.exception("notify failed for task %s", tid)
