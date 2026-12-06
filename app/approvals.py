"""Owner approvals through Telegram buttons ("Да" / "Нет").

A handler that is about to do something important (submit a form, publish, buy, delete …) calls
`ask(tasks, task, key, question)`:
- if the owner already answered for this key → returns True / False;
- otherwise raises NeedsApproval: the executor parks the task in 'waiting' (attempt refunded) and the bot
  sends the question with buttons. The owner's answer is stored in the task checkpoint and the task
  is resumed, so the handler runs again from its checkpoint and gets the answer.
Answers live in the DB, so a restart in between loses nothing.

Auto-consent (Настройки → «Авто-согласие», owner 06.12.2026: «режим который автоматически соглашается с решениями,
которые приходят во вкладке монитор»): `auto_approve` = off (ask, the default) | safe (yes to everything except
paying, buying, ordering and money transfers — those are still asked) | all (yes to everything). An automatic
answer is written to the task's history and the audit log, so the owner sees what was agreed in his name.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any

from .executor import NeedsApproval
from .tasks import Status, TaskEngine


AUTO_MODES = {
    "off": ("Спрашивать", "каждое решение ждёт вашего «Да» или «Нет»"),
    "safe": ("Да всему, кроме денег", "соглашается сам; оплату, покупки, заказы и переводы денег всё равно спрашивает"),
    "all": ("Да всему", "соглашается со всеми решениями сам, включая оплату и покупки"),
}
AUTO_KEY = "auto_approve"
MONEY = re.compile(r"оплат|плат[ёеи]ж|куп[иил]|покуп|заказ|перев[её]?д\w* (денег|средств)|перевест|списа|"
                   r"\$\s?\d|\d\s?(\$|usd|₸|тенге|руб)|\bpay|purchase|\bbuy\b|checkout|\border\b|billing|subscribe",
                   re.I)


def auto_mode(db) -> str:
    m = db.get_setting(AUTO_KEY) if db is not None else None
    return m if m in AUTO_MODES else "off"


def set_auto_mode(db, m: str) -> str:
    if m not in AUTO_MODES:
        raise ValueError(f"нет режима {m}: {', '.join(AUTO_MODES)}")
    db.set_setting(AUTO_KEY, m)
    return m


def auto_yes(db, question: str) -> bool:
    """Would the owner's auto-consent answer «Да» to this question by itself?"""
    m = auto_mode(db)
    return m == "all" or (m == "safe" and not MONEY.search(question or ""))


def short_key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def ask(tasks: TaskEngine, task: dict[str, Any], key: str, question: str) -> bool:
    cp = (tasks.get(task["id"]) or task).get("checkpoint") or {}
    answer = (cp.get("approvals") or {}).get(key)
    if answer is not None:
        return answer == "yes"
    db = getattr(tasks, "db", None)
    if auto_yes(db, question):
        approvals = dict(cp.get("approvals") or {})
        approvals[key] = "yes"
        tasks.update_checkpoint(task["id"], approvals=approvals)
        tasks.note(task["id"], "approval", f"авто-да ({AUTO_MODES[auto_mode(db)][0]}): {question[:200]}")
        db.audit("auto_approve", "approval_yes", "EXECUTE", str(task["id"]), auto_mode(db))
        return True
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


# --- the question is in Telegram and in the web app; an answer in one place removes it in both -----------------
def remember(db, task_id: int, key: str, *, tg: tuple[int, int] | None = None,
             web: list[int] | None = None) -> None:
    """Where a question was shown: Telegram (chat, message) and web chat message ids."""
    refs = dict(db.get_setting("approval_msgs", {}) or {})
    r = refs.setdefault(f"{task_id}:{key}", {"tg": [], "web": []})
    if tg:
        r["tg"].append(list(tg))
    r["web"] += list(web or [])
    db.set_setting("approval_msgs", dict(list(refs.items())[-200:]))


def forget(db, task_id: int, key: str) -> dict[str, list]:
    refs = dict(db.get_setting("approval_msgs", {}) or {})
    r = refs.pop(f"{task_id}:{key}", None) or {"tg": [], "web": []}
    db.set_setting("approval_msgs", refs)
    return r


async def clear_everywhere(s, task_id: int, key: str) -> None:
    """The owner answered (in Telegram or in the web app): the question disappears from both."""
    r = forget(s.db, task_id, key)
    if r["web"]:
        marks = ",".join("?" * len(r["web"]))
        s.db.execute(f"DELETE FROM web_messages WHERE id IN ({marks})", tuple(int(i) for i in r["web"]))
    bot = getattr(s, "bot", None)
    for chat, msg in r["tg"]:
        if bot is None:
            break
        try:
            await bot.delete_message(chat, msg)
        except Exception:  # noqa: BLE001 — too old to delete (48 h): at least take the buttons away
            try:
                await bot.edit_message_text("✔️ Решено", chat_id=chat, message_id=msg)
            except Exception:  # noqa: BLE001
                pass


async def approve_waiting(s) -> int:
    """Auto-consent was just switched on: the questions already waiting get their «Да» now (by the same rule)."""
    n = 0
    for a in pending(s.tasks):
        if auto_yes(s.db, a.get("question") or "") and decide(s.tasks, a["task"], a["key"], True):
            s.db.audit("auto_approve", "approval_yes", "EXECUTE", str(a["task"]), auto_mode(s.db))
            await clear_everywhere(s, a["task"], a["key"])
            n += 1
    if n and getattr(s, "executor", None):
        s.executor.wake()
    return n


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
