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
        allowed = {"result", "error", "model", "attempts", "cost_usd", "irreversible_done"}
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

    def claim_next(self) -> dict[str, Any] | None:
        """Atomically take the highest-priority pending task whose dependencies are completed."""
        candidates = self.db.all(
            "SELECT id, depends_on FROM tasks WHERE status='pending' ORDER BY priority, id LIMIT 50"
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

    def cancel(self, task_id: int) -> bool:
        return self._transition(task_id, Status.CANCELLED, frm={"pending", "running", "paused", "waiting"})

    def pause(self, task_id: int) -> bool:
        return self._transition(task_id, Status.PAUSED, frm={"pending", "waiting"})

    def resume(self, task_id: int) -> bool:
        return self._transition(task_id, Status.PENDING, frm={"paused", "waiting", "failed"})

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

    def _event(self, task_id: int, event: str, detail: str | None) -> None:
        self.db.execute(
            "INSERT INTO task_events(task_id, event, detail, at) VALUES(?,?,?,?)",
            (task_id, event, detail, time.time()),
        )
