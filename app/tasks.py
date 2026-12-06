"""Task Engine: persistent tasks that survive restarts (master prompt §18)."""
from __future__ import annotations

import hashlib
import json
import time
from enum import StrEnum
from typing import Any

from .db import Database


class Status(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    WAITING = "waiting"      # waiting for approval / dependency / external event
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


FINAL = {Status.FAILED, Status.COMPLETED, Status.CANCELLED}

# P0 critical … P3 routine
PRIORITY_NAMES = {0: "P0", 1: "P1", 2: "P2", 3: "P3"}


class TaskEngine:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def dedup_key(kind: str, request: str) -> str:
        return hashlib.sha256(f"{kind}\n{request.strip().lower()}".encode()).hexdigest()[:32]

    def create(
        self,
        request: str,
        *,
        kind: str = "chat",
        goal: str | None = None,
        priority: int = 2,
        department: str = "general",
        chat_id: int | None = None,
        parent_id: int | None = None,
        depends_on: list[int] | None = None,
        dedupe: bool = False,
    ) -> int:
        key = self.dedup_key(kind, request)
        if dedupe:
            existing = self.db.one(
                "SELECT id FROM tasks WHERE dedup_key=? AND status IN ('pending','running','waiting','paused')",
                (key,),
            )
            if existing:
                return existing["id"]
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO tasks(parent_id, request, goal, kind, priority, department, chat_id, depends_on,"
            " dedup_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (parent_id, request, goal or request[:200], kind, priority, department, chat_id,
             json.dumps(depends_on or []), key, now, now),
        )
        task_id = cur.lastrowid
        self._event(task_id, "created", None)
        return task_id

    def get(self, task_id: int) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if row:
            row["checkpoint"] = json.loads(row["checkpoint"])
            row["depends_on"] = json.loads(row["depends_on"])
        return row

    def list(self, statuses: list[str] | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            return self.db.all(
                f"SELECT * FROM tasks WHERE status IN ({marks}) ORDER BY priority, id DESC LIMIT ?",
                (*statuses, limit),
            )
        return self.db.all("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))

    def counts(self) -> dict[str, int]:
        rows = self.db.all("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    def set_status(self, task_id: int, status: Status, *, detail: str | None = None, **fields: Any) -> None:
        allowed = {"result", "error", "model", "attempts", "cost_usd", "irreversible_done", "not_before"}
        sets = ["status=?", "updated_at=?"]
        params: list[Any] = [status.value, time.time()]
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown field {k}")
            sets.append(f"{k}=?")
            params.append(v)
        params.append(task_id)
        self.db.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", tuple(params))
        self._event(task_id, status.value, detail)

    def checkpoint(self, task_id: int, data: dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE tasks SET checkpoint=?, updated_at=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), time.time(), task_id),
        )
        self._event(task_id, "checkpoint", None)

    def update_checkpoint(self, task_id: int, **data: Any) -> dict[str, Any]:
        """Merge keys into the task checkpoint (the model-independent task state)."""
        row = self.db.one("SELECT checkpoint FROM tasks WHERE id=?", (task_id,))
        cp = json.loads(row["checkpoint"]) if row else {}
        cp.update(data)
        self.db.execute("UPDATE tasks SET checkpoint=?, updated_at=? WHERE id=?",
                        (json.dumps(cp, ensure_ascii=False), time.time(), task_id))
        return cp

    def defer(self, task_id: int, until: float, reason: str, *, refund_attempt: bool = True) -> None:
        """Put a task back in the queue, not to be picked before `until`.

        Stored in the DB (not a timer), so a deferred or retrying task survives a restart. With
        refund_attempt the claim that led here does not count as a failed attempt (waiting for a model is
        not the task's fault); a real retry keeps it so retries stay bounded.
        """
        self.db.execute(
            "UPDATE tasks SET status='pending', not_before=?, attempts=MAX(attempts-?, 0), updated_at=? WHERE id=?",
            (until, 1 if refund_attempt else 0, time.time(), task_id),
        )
        self._event(task_id, "deferred", reason[:300])

    def count_ready(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending' AND not_before<=?",
                           (time.time(),))["n"]

    def deferred(self) -> list[dict[str, Any]]:
        return self.db.all("SELECT id, goal, not_before FROM tasks WHERE status='pending' AND not_before>?"
                           " ORDER BY not_before", (time.time(),))

    def release_deferred(self) -> int:
        """Make deferred tasks eligible now (e.g. a model has just come back)."""
        cur = self.db.execute("UPDATE tasks SET not_before=0 WHERE status='pending' AND not_before>?",
                              (time.time(),))
        return cur.rowcount

    def claim_next(self, *, kinds: set[str] | None = None, exclude: set[str] | None = None) -> dict[str, Any] | None:
        """Atomically take the highest-priority pending task whose dependencies are completed (only of `kinds`,
        or not of `exclude`, when given: app/parallel.py keeps heavy tasks out when the slots are nearly full)."""
        where, args = "", [time.time()]
        if kinds is not None:
            where += f" AND kind IN ({','.join('?' * len(kinds))})" if kinds else " AND 0"
            args += sorted(kinds)
        if exclude:
            where += f" AND kind NOT IN ({','.join('?' * len(exclude))})"
            args += sorted(exclude)
        candidates = self.db.all(
            "SELECT id, depends_on FROM tasks WHERE status='pending' AND not_before<=?" + where +
            " ORDER BY priority, id LIMIT 50", tuple(args),
        )
        for c in candidates:
            deps = json.loads(c["depends_on"])
            if deps:
                marks = ",".join("?" * len(deps))
                broken = self.db.one(
                    f"SELECT id FROM tasks WHERE id IN ({marks}) AND status IN ('failed','cancelled') LIMIT 1",
                    tuple(deps),
                )
                if broken:
                    self.set_status(c["id"], Status.FAILED, detail="dependency failed",
                                    error=f"зависимая задача #{broken['id']} не выполнена")
                    continue
                done = self.db.one(
                    f"SELECT COUNT(*) AS n FROM tasks WHERE id IN ({marks}) AND status='completed'", tuple(deps)
                )["n"]
                if done < len(deps):
                    continue
            cur = self.db.execute(
                "UPDATE tasks SET status='running', attempts=attempts+1, updated_at=? WHERE id=? AND status='pending'",
                (time.time(), c["id"]),
            )
            if cur.rowcount == 1:
                self._event(c["id"], "running", None)
                return self.get(c["id"])
        return None

    def recover(self) -> list[int]:
        """After a crash/restart, put interrupted tasks back in the queue.

        Tasks that already performed an irreversible action are NOT re-run automatically:
        they go to 'waiting' so the owner can check them (master prompt §18).
        """
        rows = self.db.all("SELECT id, irreversible_done FROM tasks WHERE status='running'")
        requeued = []
        for r in rows:
            if r["irreversible_done"]:
                self.set_status(r["id"], Status.WAITING, detail="recovered: irreversible step done, needs check")
            else:
                self.set_status(r["id"], Status.PENDING, detail="recovered after restart")
                requeued.append(r["id"])
        return requeued

    def wake_parent_if_done(self, parent_id: int) -> bool:
        """A task suspended on sub-tasks goes back to the queue once all of them are final."""
        parent = self.get(parent_id)
        if not parent or parent["status"] != Status.WAITING:
            return False
        children = (parent["checkpoint"] or {}).get("waiting_on") or []
        if not children:
            return False
        marks = ",".join("?" * len(children))
        open_ = self.db.one(f"SELECT COUNT(*) AS n FROM tasks WHERE id IN ({marks}) AND status NOT IN "
                            "('completed','failed','cancelled')", tuple(children))["n"]
        if open_:
            return False
        self.update_checkpoint(parent_id, waiting_on=[])
        self.set_status(parent_id, Status.PENDING, detail="sub-tasks finished")
        return True

    def wake_waiters(self, done_id: int) -> list[int]:
        """Tasks that wait for a fix of the bug they ran into (app/bugs.py hotfix) go on once it is final."""
        woke = []
        for r in self.db.all("SELECT id, checkpoint FROM tasks WHERE status='waiting' AND checkpoint LIKE ?",
                             ('%"hotfix"%',)):
            try:
                cp = json.loads(r["checkpoint"] or "{}")
            except ValueError:
                continue
            if done_id in (cp.get("waiting_on") or []) and self.wake_parent_if_done(r["id"]):
                woke.append(r["id"])
        return woke

    def cancel(self, task_id: int) -> bool:
        ok = self._transition(task_id, Status.CANCELLED, frm={"pending", "running", "paused", "waiting"})
        if ok:
            for c in self.db.all("SELECT id FROM tasks WHERE parent_id=? AND status IN "
                                 "('pending','running','paused','waiting')", (task_id,)):
                self.cancel(c["id"])
        return ok

    def pause(self, task_id: int) -> bool:
        return self._transition(task_id, Status.PAUSED, frm={"pending", "waiting"})

    def resume(self, task_id: int) -> bool:
        ok = self._transition(task_id, Status.PENDING, frm={"paused", "waiting", "failed"})
        if ok:
            self.db.execute("UPDATE tasks SET not_before=0 WHERE id=?", (task_id,))
            self.update_checkpoint(task_id, deferrals=0, deferred_since=None)
        return ok

    def is_cancelled(self, task_id: int) -> bool:
        row = self.db.one("SELECT status FROM tasks WHERE id=?", (task_id,))
        return bool(row) and row["status"] == Status.CANCELLED

    def history(self, task_id: int) -> list[dict[str, Any]]:
        return self.db.all("SELECT event, detail, at FROM task_events WHERE task_id=? ORDER BY id", (task_id,))

    def _transition(self, task_id: int, to: Status, frm: set[str]) -> bool:
        row = self.db.one("SELECT status FROM tasks WHERE id=?", (task_id,))
        if not row or row["status"] not in frm:
            return False
        self.set_status(task_id, to)
        return True

    def note(self, task_id: int, event: str, detail: str | None = None) -> None:
        """Record something that happened to a task (e.g. a model handoff) in its history."""
        self._event(task_id, event, detail)

    def _event(self, task_id: int, event: str, detail: str | None) -> None:
        self.db.execute(
            "INSERT INTO task_events(task_id, event, detail, at) VALUES(?,?,?,?)",
            (task_id, event, detail, time.time()),
        )


# --- the owner's hints to a running task (the «💡 Подсказать» button in the web app's «Работа») ---------------
HINTS_SQL = ("CREATE TABLE IF NOT EXISTS task_hints (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, "
             "text TEXT NOT NULL, at REAL NOT NULL)")


def add_hint(db, task_id: int, text: str) -> None:
    db.execute(HINTS_SQL)
    db.execute("INSERT INTO task_hints(task_id, text, at) VALUES(?,?,?)", (task_id, text.strip()[:2000], time.time()))


def hints_for(db, task_id: int | None) -> list[str]:
    """The owner's hints to this task and to every task above it (a hint to a big task reaches all its steps)."""
    if not task_id:
        return []
    db.execute(HINTS_SQL)
    ids, cur, seen = [], task_id, set()
    while cur and cur not in seen and len(ids) < 20:
        seen.add(cur)
        ids.append(cur)
        row = db.one("SELECT parent_id FROM tasks WHERE id=?", (cur,))
        cur = row["parent_id"] if row else None
    rows = db.all(f"SELECT text FROM task_hints WHERE task_id IN ({','.join('?' * len(ids))}) ORDER BY id", tuple(ids))
    return [r["text"] for r in rows][-10:]


def hints_block(db, task_id: int | None) -> str:
    h = hints_for(db, task_id)
    if not h:
        return ""
    return ("\n\nПодсказки владельца к этой задаче (он прислал их, пока ты работал; учти обязательно):\n"
            + "\n".join(f"- {x}" for x in h))
