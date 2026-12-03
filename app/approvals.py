"""Owner approvals through Telegram buttons ("Да" / "Нет").

A handler that is about to do something important (submit a form, publish, buy, delete …) calls
`ask(tasks, task, key, question)`:
- if the owner already answered for this key → returns True / False;
- otherwise raises NeedsApproval: the executor parks the task in 'waiting' (attempt refunded) and the bot
  sends the question with buttons. The owner's answer is stored in the task checkpoint and the task
  is resumed, so the handler runs again from its checkpoint and gets the answer.
Answers live in the DB, so a restart in between loses nothing.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any

from .executor import NeedsApproval
from .tasks import Status, TaskEngine


def short_key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def ask(tasks: TaskEngine, task: dict[str, Any], key: str, question: str) -> bool:
    cp = (tasks.get(task["id"]) or task).get("checkpoint") or {}
    answer = (cp.get("approvals") or {}).get(key)
    if answer is not None:
        return answer == "yes"
    raise NeedsApproval(key, question)


def decide(tasks: TaskEngine, task_id: int, key: str, yes: bool) -> str | None:
    """Record the owner's answer. Returns the question that was answered, or None if it is stale."""
    t = tasks.get(task_id)
    if not t or t["status"] != Status.WAITING:
        return None
    pending = (t["checkpoint"] or {}).get("approval") or {}
    if pending.get("key") != key:
        return None
    approvals = dict((t["checkpoint"] or {}).get("approvals") or {})
    approvals[key] = "yes" if yes else "no"
    tasks.update_checkpoint(task_id, approvals=approvals, approval=None)
    tasks.note(task_id, "approval", f"{'да' if yes else 'нет'}: {pending.get('question', '')[:200]}")
    tasks.resume(task_id)
    return pending.get("question")


def pending(tasks: TaskEngine) -> list[dict[str, Any]]:
    out = []
    for t in tasks.list(["waiting"], limit=50):
        cp = tasks.get(t["id"])["checkpoint"] or {}
        if cp.get("approval"):
            out.append({"task": t["id"], **cp["approval"]})
    return out


def stamp(question: str, key: str) -> dict[str, Any]:
    return {"key": key, "question": question, "asked_at": time.time()}



def provide(tasks: TaskEngine, task_id: int, text: str) -> str | None:
    """Store the owner's typed answer (e.g. captcha letters) for a task that is waiting for it.
    The task keeps running (its browser page stays open) and picks the answer up. Returns the question,
    or None if the task is not waiting for text."""
    t = tasks.get(task_id)
    if not t or t["status"] in ("completed", "failed", "cancelled"):
        return None
    req = (t["checkpoint"] or {}).get("input_request") or {}
    if not req.get("key"):
        return None
    inputs = dict((t["checkpoint"] or {}).get("inputs") or {})
    inputs[req["key"]] = text.strip()
    tasks.update_checkpoint(task_id, inputs=inputs, input_request=None)
    tasks.note(task_id, "input", req.get("question", "")[:200])
    return req.get("question")
