"""Bug control: every error KARA runs into is caught, grouped and fixed by upgrade control on its own.

Sources of errors:
- a task that failed or was retried after an exception (the executor reports it with its traceback);
- an exception logged anywhere in the app (`BugLogHandler` on the root logger);
- tests that fail on the current code (upgrade control's exam baseline);
- past failures: `scan_history` goes once through the whole task history, so old bugs are queued too.

Errors are grouped by a signature (exception type + the deepest frame in app/, or the message without numbers,
ids and paths), so one bug seen 40 times is one entry with count 40. Each bug is classified:
- code     — a Python exception in KARA's own code or a failing test: fixed automatically;
- task     — a task failed with its own message: fixed when it repeats (REPEAT_TO_FIX times);
- external — limits, network, a service or machine that is off, the owner's cancel: not a code bug, only counted.

Hotfix (the owner, 06.12.2026: «замечает что-то при выполнении задания и идёт сразу же исправлять баг перед
продолжением работы над заданием или параллельно»): when a task falls on an exception in KARA's own code, the
executor asks `hotfix` at once — not after three repeats. A fix cycle starts right away, first in the queue and next
to a running cycle if needed; the task waits for it (status «жду исправления ошибки») and goes on on the fixed code.
The rest of the work goes on in parallel. If the fix does not work out, the task goes on with its usual retries;
if it waits longer than HOTFIX_MAX_WAIT_S, it goes on anyway. A chat answer never waits (the bug is fixed in
parallel), nor do self-improvement's own tasks (no fixing the fixer in a loop).

`tick` (every few minutes, with upgrade control on and auto-fix on) takes the worst open bug, puts it at the top
of the upgrade plan with the full report (traceback, tasks, requests) and starts a cycle: the coding agent
finds the cause, fixes it and adds a regression test; the exam, the review, the deploy and the canary are the
usual ones. Deployed → "fixed"; it comes back after the fix → open again; three failed attempts → it waits for
the owner (/bugs fix N tries again).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import traceback
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS bugs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sig TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    sample TEXT NOT NULL DEFAULT '',
    trace TEXT NOT NULL DEFAULT '',
    tasks TEXT NOT NULL DEFAULT '[]',
    count INTEGER NOT NULL DEFAULT 1,
    first_at REAL NOT NULL,
    last_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    attempts INTEGER NOT NULL DEFAULT 0,
    tried_at REAL NOT NULL DEFAULT 0,
    item INTEGER,
    fix_task INTEGER,
    fixed_at REAL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_bugs_status ON bugs(status, last_at);
"""

MAX_ATTEMPTS = 3
RETRY_AFTER_S = 6 * 3600
REPEAT_TO_FIX = 3
REOPEN_GRACE_S = 120  # occurrences right after the deploy may be from the old process
STATUS_RU = {"open": "🐞 открыта", "fixing": "🔧 исправляю", "fixed": "✅ исправлена", "verified": "🟢 исправлена, проверено",
             "ignored": "🙈 не исправлять", "stuck": "⏸ не вышло, ждёт вас"}
KIND_RU = {"code": "ошибка в коде", "task": "задача падает", "external": "внешняя причина"}

EXTERNAL = re.compile(
    r"(timeout|timed out|тайм-?аут|\b429\b|rate.?limit|quota|квот|лимит|limit reached|usage limit|overloaded|"
    r"\b50[0234]\b|connection (?:reset|refused|error|aborted)|connecterror|network|сеть|ssl|dns|"
    r"temporarily unavailable|service unavailable|no model available|nomodelavailable|нет доступн\w* модел|"
    r"недоступ|не отвечает|не установлен|не настроен|выключен|офлайн|offline|captcha|капч|отмен|cancel|"
    r"unauthorized|\b401\b|\b403\b|forbidden|api key|ключ|token|токен|кредит|credits|billing|оплат|"
    r"нет места|no space left|out of memory|memoryerror|killed)", re.I)
CODE_EXC = re.compile(
    r"\b(TypeError|AttributeError|KeyError|NameError|IndexError|UnboundLocalError|ImportError|"
    r"ModuleNotFoundError|ZeroDivisionError|AssertionError|RecursionError|NotImplementedError|SyntaxError|"
    r"IndentationError|sqlite3\.\w+Error|JSONDecodeError|UnicodeDecodeError|UnicodeEncodeError|ValueError|"
    r"FileNotFoundError|IsADirectoryError|PermissionError|OverflowError|StopIteration|RuntimeError)\b")
TEST_LINE = re.compile(r"^(FAILED|ERROR) (tests/\S+?)(?:::(\S+))?(?: - (.*))?$", re.M)
FRAME = re.compile(r'File "([^"]*?/app/[^"]+|[^"]*?/worker/[^"]+|app/[^"]+)", line \d+, in (\w+)')


def init(db) -> None:
    if getattr(db, "_bugs_ready", False):
        return
    with db._lock:
        db.conn.executescript(SCHEMA)
    db._bugs_ready = True


def _norm(text: str) -> str:
    t = re.sub(r"(/[\w.@-]+)+", "/…", text or "")
    t = re.sub(r"#?\d+(?:[.,:]\d+)*", "N", t)
    t = re.sub(r"'[^']{0,80}'|\"[^\"]{0,80}\"|«[^»]{0,80}»", "'…'", t)
    t = re.sub(r"0x[0-9a-f]+|[0-9a-f]{8,}", "H", t, flags=re.I)
    return " ".join(t.lower().split())[:160]


def classify(error: str, trace: str = "") -> str:
    text = f"{error}\n{trace}"
    if TEST_LINE.search(text) or (trace and CODE_EXC.search(trace) and FRAME.search(trace)):
        return "code"
    if EXTERNAL.search(error or ""):
        return "external"
    if CODE_EXC.search(text):
        return "code"
    return "task"


def signature(kind: str, error: str, trace: str = "", where: str = "") -> str:
    test = TEST_LINE.search(f"{error}\n{trace}")
    if test:
        key = f"test {test.group(2)}::{test.group(3) or ''}"
    else:
        frames = FRAME.findall(trace or "")
        exc = CODE_EXC.findall(f"{trace}\n{error}")
        if frames and exc:
            f, fn = frames[-1]
            key = f"{exc[-1]} {f.split('/app/')[-1].split('/worker/')[-1]}:{fn}"
        else:
            key = f"{where} {_norm(error)}"
    return hashlib.sha1(f"{kind}|{key}".encode()).hexdigest()[:16]


def _title(error: str, trace: str, where: str) -> str:
    test = TEST_LINE.search(f"{error}\n{trace}")
    if test:
        return f"тест {test.group(2)}{('::' + test.group(3)) if test.group(3) else ''} падает" \
               + (f": {test.group(4)[:120]}" if test.group(4) else "")
    last = (trace or "").strip().splitlines()[-1:] or [""]
    head = (error or last[0] or "ошибка").strip().splitlines()[0]
    return (f"[{where}] " if where else "") + head[:180]


def record(db, error: str, *, trace: str = "", where: str = "", source: str = "task", task_id: int | None = None,
           now: float | None = None, kind: str | None = None) -> int | None:
    """One occurrence of an error. Returns the bug's id (None for an empty error)."""
    error = (error or "").strip()
    if not error and not trace:
        return None
    init(db)
    now = now or time.time()
    kind = kind if kind in KIND_RU else classify(error, trace)
    if source == "finder":  # bug finder names its problems itself: keep paths and commands apart
        head = re.sub(r"\d+", "N", error.splitlines()[0] if error else "")
        sig = hashlib.sha1(f"{kind}|finder|{where}|{head}".encode()).hexdigest()[:16]
    else:
        sig = signature(kind, error, trace, where)
    row = db.one("SELECT * FROM bugs WHERE sig=?", (sig,))
    if row is None:
        cur = db.execute(
            "INSERT INTO bugs(sig, kind, source, title, sample, trace, tasks, first_at, last_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (sig, kind, source, _title(error, trace, where), error[:3000], (trace or "")[-6000:],
             json.dumps([task_id] if task_id else []), now, now))
        return cur.lastrowid
    tasks = json.loads(row["tasks"] or "[]")
    if task_id and task_id not in tasks:
        tasks = (tasks + [task_id])[-12:]
    status, note = row["status"], row["note"]
    if status in ("fixed", "verified") and now > float(row["fixed_at"] or 0) + REOPEN_GRACE_S:
        status, note = "open", "повторилась после исправления"
    db.execute("UPDATE bugs SET count=count+1, last_at=?, tasks=?, status=?, note=?, sample=?, "
               "trace=CASE WHEN ?<>'' THEN ? ELSE trace END WHERE id=?",
               (now, json.dumps(tasks), status, note, error[:3000] or row["sample"], trace or "",
                (trace or "")[-6000:], row["id"]))
    return row["id"]


def record_task(db, task: dict[str, Any], error: str, trace: str = "") -> int | None:
    """The executor's report: a task failed (or will be retried) after this error."""
    if task.get("kind") == "upgrade":
        return None  # a failed self-improvement is upgrade control's own business (its journal)
    try:
        return record(db, error, trace=trace, where=task.get("kind") or "", source="task", task_id=task.get("id"))
    except Exception:  # noqa: BLE001 — bug control must never break the executor
        logging.getLogger(__name__).debug("bug record failed", exc_info=True)
        return None


def record_exam(db, tail: str) -> list[int]:
    """Tests that fail on the current code (upgrade control's baseline): each is a bug of its own."""
    out = []
    for m in TEST_LINE.finditer(tail or ""):
        bid = record(db, m.group(0), source="tests", where="tests")
        if bid and bid not in out:
            out.append(bid)
    return out


def scan_history(db, now: float | None = None) -> int:
    """Old failures: every failed task and every retried exception in the history becomes (part of) a bug."""
    init(db)
    n = 0
    for t in db.all("SELECT id, kind, error, updated_at FROM tasks WHERE status='failed' AND kind!='upgrade' "
                    "AND error IS NOT NULL AND error<>'' ORDER BY id"):
        record(db, t["error"], where=t["kind"], source="history", task_id=t["id"], now=t["updated_at"])
        n += 1
    for e in db.all("SELECT e.task_id, e.detail, e.at, t.kind FROM task_events e JOIN tasks t ON t.id=e.task_id "
                    "WHERE e.event='deferred' AND e.detail LIKE 'retry in %' AND t.kind!='upgrade' ORDER BY e.id"):
        err = re.sub(r"^retry in \d+s:\s*", "", e["detail"] or "")
        if err:
            record(db, err, where=e["kind"], source="history", task_id=e["task_id"], now=e["at"])
            n += 1
    db.set_setting("bugs_scanned_at", now or time.time())
    return n


# --- reading ---------------------------------------------------------------------------------------------------
def get(db, bug_id: Any) -> dict[str, Any] | None:
    init(db)
    try:
        row = db.one("SELECT * FROM bugs WHERE id=?", (int(str(bug_id).lstrip("Bb#")),))
    except ValueError:
        return None
    if row:
        row["tasks"] = json.loads(row["tasks"] or "[]")
    return row


def all_(db, statuses: tuple[str, ...] | None = None, limit: int = 100) -> list[dict[str, Any]]:
    init(db)
    if statuses:
        marks = ",".join("?" * len(statuses))
        rows = db.all(f"SELECT * FROM bugs WHERE status IN ({marks}) ORDER BY last_at DESC LIMIT ?",
                      (*statuses, limit))
    else:
        rows = db.all("SELECT * FROM bugs ORDER BY last_at DESC LIMIT ?", (limit,))
    for r in rows:
        r["tasks"] = json.loads(r["tasks"] or "[]")
    return rows


def fixable(bug: dict[str, Any]) -> bool:
    return bug["kind"] == "code" or (bug["kind"] == "task" and bug["count"] >= REPEAT_TO_FIX)


def score(bug: dict[str, Any], now: float) -> float:
    recent = 2.0 if now - float(bug["last_at"]) < 86400 else 1.0
    return bug["count"] * recent * (3.0 if bug["source"] == "tests" else 1.0) * (2.0 if bug["kind"] == "code" else 1.0)


def worst(db, now: float | None = None) -> dict[str, Any] | None:
    now = now or time.time()
    cands = [b for b in all_(db, ("open",), 500) if fixable(b) and b["attempts"] < MAX_ATTEMPTS
             and now - float(b["tried_at"] or 0) >= RETRY_AFTER_S]
    return max(cands, key=lambda b: score(b, now)) if cands else None


def counts(db) -> dict[str, int]:
    init(db)
    out = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM bugs GROUP BY status")}
    out["fixable"] = sum(1 for b in all_(db, ("open",), 500) if fixable(b))
    return out


def report(db, bug_id: Any, tasks=None) -> str:
    """The full report for the coding agent (and for the chat: «что за баг?»)."""
    b = get(db, bug_id)
    if not b:
        return ""
    when = lambda ts: time.strftime("%d.%m %H:%M", time.localtime(float(ts)))  # noqa: E731
    lines = [f"Ошибка B{b['id']} ({KIND_RU.get(b['kind'], b['kind'])}, источник: {b['source']}): {b['title']}",
             f"Случаев: {b['count']}, впервые {when(b['first_at'])}, последний раз {when(b['last_at'])}. "
             f"Статус: {STATUS_RU.get(b['status'], b['status'])}" + (f" ({b['note']})" if b["note"] else ""),
             f"Текст ошибки:\n{b['sample'][:2500]}"]
    if b["trace"]:
        lines.append(f"Трассировка (конец):\n{b['trace'][-3500:]}")
    if tasks is not None and b["tasks"]:
        lines.append("Задачи, где она случилась:")
        for tid in b["tasks"][-5:]:
            t = tasks.get(tid)
            if t:
                lines.append(f"- #{tid} [{t['kind']}] {t['status']}: {(t['request'] or '')[:300]}")
    return "\n".join(lines)


def listing(db, limit: int = 15) -> str:
    c = counts(db)
    head = (f"🐞 Bug control: авто-исправление {'включено' if auto(db) else 'выключено'}. "
            f"Открыто {c.get('open', 0)} (к исправлению {c['fixable']}), исправляю {c.get('fixing', 0)}, "
            f"исправлено {c.get('fixed', 0) + c.get('verified', 0)}, ждут вас {c.get('stuck', 0)}.")
    rows = [b for b in all_(db, ("open", "fixing", "stuck"), 200)]
    rows.sort(key=lambda b: (b["status"] != "fixing", not fixable(b), -score(b, time.time())))
    lines = [head]
    for b in rows[:limit]:
        lines.append(f"B{b['id']} {STATUS_RU.get(b['status'], b['status'])} ×{b['count']} "
                     f"[{KIND_RU.get(b['kind'], b['kind'])}] {b['title'][:110]}")
    if not rows:
        lines.append("Открытых ошибок нет.")
    from . import bug_finder
    fl = bug_finder.last(db)
    lines.append(f"\n🔎 Bug finder: {'обход раз в %g ч' % bug_finder.every_h(db) if bug_finder.enabled(db) else 'выключен'}"
                 + (f", последний {time.strftime('%d.%m %H:%M', time.localtime(fl['at']))}: проверено "
                    f"{fl['checked']}, проблем {fl['found']}" if fl else ", ещё не запускался"))
    lines.append("/bugs N — подробно · /bugs fix N — исправить сейчас · /bugs ignore N · /bugs auto on|off · "
                 "/bugs scan — пройтись по старым ошибкам · /bugs hunt — найти ошибки сейчас · /bugs hunt off|on|6")
    return "\n".join(lines)


# --- fixing ----------------------------------------------------------------------------------------------------
def auto(db) -> bool:
    return bool(db.get_setting("bugfix_auto", True))


def set_status(db, bug_id: int, status: str, note: str | None = None, **fields: Any) -> None:
    sets, params = ["status=?"], [status]
    if note is not None:
        sets.append("note=?")
        params.append(note[:500])
    for k, v in fields.items():
        if k not in ("attempts", "tried_at", "item", "fix_task", "fixed_at"):
            raise ValueError(k)
        sets.append(f"{k}=?")
        params.append(v)
    db.execute(f"UPDATE bugs SET {', '.join(sets)} WHERE id=?", (*params, bug_id))


def queue_fix(db, bug: dict[str, Any], tasks=None) -> int:
    """Put the bug at the top of the upgrade plan; the item carries the bug's id."""
    from . import upgrade
    if bug.get("item"):
        it = upgrade.item(db, bug["item"])
        if it and it.get("status") in upgrade.OPEN:
            return int(it["n"])
    n = upgrade.add_idea(db, f"Исправить ошибку B{bug['id']}: {bug['title'][:300]}", source="ошибки",
                         priority="high")
    upgrade.update_item(db, n, bug=bug["id"])
    set_status(db, bug["id"], "fixing", item=n)
    return n


def start_fix(s, bug: dict[str, Any], urgent: bool = False) -> tuple[int, int | None]:
    """Queue the bug and start a cycle on it now (unless a cycle is running: then it is next in the plan)."""
    from . import upgrade
    n = queue_fix(s.db, bug, s.tasks)
    tid = upgrade.start_cycle(s, request=f"исправить ошибку B{bug['id']}", item_n=n, urgent=urgent)
    if tid:
        upgrade.update_item(s.db, n, task=tid)  # the item's outcome follows this cycle even if it dies early
        set_status(s.db, bug["id"], "fixing", fix_task=tid, tried_at=time.time())
    return n, tid


HOTFIX_KEY = "bugfix_hotfix"
HOTFIX_MAX_WAIT_S = 2 * 3600
NO_HOTFIX_KINDS = {"chat", "upgrade"}


def hotfix_on(db) -> bool:
    return bool(db.get_setting(HOTFIX_KEY, True))


def _root_kind(s, task: dict[str, Any]) -> str:
    t, seen = task, 0
    while t.get("parent_id") and seen < 10:
        t = s.tasks.get(t["parent_id"]) or {}
        seen += 1
    return t.get("kind") or ""


def fix_in_progress(s, bug: dict[str, Any]) -> int | None:
    """The cycle already fixing this bug, if any."""
    from . import upgrade
    cands = [bug.get("fix_task")]
    it = upgrade.item(s.db, bug["item"]) if bug.get("item") else None
    if it and it.get("status") in upgrade.OPEN:
        cands.append(it.get("task"))
    for c in cands:
        if c and (s.tasks.get(int(c)) or {}).get("status") in ("pending", "running", "waiting"):
            return int(c)
    return None


def hotfix(s, task: dict[str, Any], bug_id: Any) -> int | None:
    """A task just fell on bug `bug_id`: start fixing it now and return the fix cycle the task should wait for
    (None: no hotfix — the task goes on with its usual retries; the bug stays queued for `tick`)."""
    from . import self_update as su
    from . import upgrade
    db = s.db
    if not (hotfix_on(db) and auto(db) and upgrade.enabled(db)) or upgrade.blocked(db):
        return None
    if upgrade.stopped(su.update_dir(s.settings.data_dir)):
        return None
    up = getattr(s, "upgrade", None)
    if up is None or not up.sandbox.enabled:
        return None
    if task.get("kind") in NO_HOTFIX_KINDS or _root_kind(s, task) in NO_HOTFIX_KINDS:
        return None
    bug = get(db, bug_id)
    if not bug or bug["kind"] != "code" or bug["status"] not in ("open", "fixing") or bug["attempts"] >= MAX_ATTEMPTS:
        return None
    running = fix_in_progress(s, bug)
    if running:
        return running  # someone is already on it: wait for that fix
    _, tid = start_fix(s, bug, urgent=True)
    if tid:
        s.tasks.note(tid, "hotfix", f"задача #{task['id']} упала на этой ошибке и ждёт исправления")
    return tid


def release_waiters(s, now: float | None = None) -> list[int]:
    """Tasks waiting for a fix: go on once it is final, or after HOTFIX_MAX_WAIT_S anyway."""
    now = now or time.time()
    out = []
    for r in s.db.all("SELECT id, checkpoint FROM tasks WHERE status='waiting' AND checkpoint LIKE ?",
                      ('%"hotfix"%',)):
        try:
            cp = json.loads(r["checkpoint"] or "{}")
        except ValueError:
            continue
        hf = cp.get("hotfix") or {}
        if not cp.get("waiting_on"):
            continue
        fix = s.tasks.get(int(hf.get("fix") or 0)) or {}
        if fix.get("status") in ("completed", "failed", "cancelled", None) or now - float(hf.get("at") or now) > \
                HOTFIX_MAX_WAIT_S:
            from .tasks import Status
            s.tasks.update_checkpoint(r["id"], waiting_on=[])
            s.tasks.set_status(r["id"], Status.PENDING, detail="исправление ошибки закончено — продолжаю")
            out.append(r["id"])
    return out


def on_item_finished(db, it: dict[str, Any], status: str, detail: str) -> None:
    """upgrade.finish_item: what became of a bug's plan item."""
    b = get(db, it.get("bug")) if it.get("bug") else None
    if not b:
        return
    now = time.time()
    if status == "deployed":
        set_status(db, b["id"], "fixed", f"исправлено циклом #{it.get('task')}", fixed_at=now)
    elif status == "kept":
        if b["status"] == "fixed":
            set_status(db, b["id"], "verified")
    else:  # failed, rejected, idle, reverted, dismissed
        attempts = b["attempts"] + (0 if status == "dismissed" else 1)
        st = "ignored" if status == "dismissed" else ("stuck" if attempts >= MAX_ATTEMPTS else "open")
        set_status(db, b["id"], st, f"попытка {attempts}: {status} — {detail[:300]}", attempts=attempts,
                   tried_at=now, item=None)


def fix_from_text(s, chat_id: int, text: str) -> str:
    """«Исправь эту ошибку», «можешь сам исправить?»: find the bug the owner means and start fixing it now."""
    from .awareness import referenced_tasks
    init(s.db)
    m = re.search(r"\b[BbВв](\d{1,6})\b", text)
    bug = get(s.db, m.group(1)) if m else None
    if bug is None:
        history = s.memory.recent_dialog(chat_id) if getattr(s, "memory", None) else []
        for tid in referenced_tasks(s, text, chat_id, history) or referenced_tasks(s, "ошибка", chat_id, []):
            t = s.tasks.get(tid) or {}
            rel = [b for b in all_(s.db, None, 500) if tid in b["tasks"]]
            if rel:
                bug = max(rel, key=lambda b: (b["kind"] == "code", b["last_at"]))
                break
            if t.get("kind") == "upgrade":  # a self-improvement that broke: the tests it ran into are the bugs
                found = record_exam(s.db, t.get("result") or "") + record_exam(s.db, "\n".join(
                    e.get("detail") or "" for e in s.tasks.history(tid) if e["event"] == "exam"))
                if found:
                    bug = get(s.db, found[0])
                    break
            err = t.get("error") or (t.get("result") if t.get("kind") == "upgrade" else "")
            if err and t.get("status") in ("failed", "completed"):
                bug = get(s.db, record(s.db, err, where=t.get("kind") or "", source="owner", task_id=tid))
                break
    if bug is None:
        top = worst(s.db) or next(iter(all_(s.db, ("open",), 1)), None)
        if top is None:
            return ("Не нашёл, о какой ошибке речь, и открытых ошибок нет. Напишите номер задачи (например: "
                    "«исправь ошибку в #45») или посмотрите /bugs.")
        return (f"Не понял, о какой ошибке речь. Самая частая сейчас — B{top['id']} (×{top['count']}): "
                f"{top['title'][:200]}\nИсправить её: /bugs fix {top['id']} · все ошибки: /bugs")
    up = getattr(s, "upgrade", None)
    if up is not None and not up.sandbox.enabled:
        return (f"Ошибка B{bug['id']}: {bug['title'][:300]}\nЧтобы исправлять себя, мне нужна песочница для "
                "тестов (SANDBOX_TOKEN в .env).")
    if bug["kind"] == "external":
        return (f"B{bug['id']}: {bug['title'][:300]}\nПохоже, причина не в коде (сеть, лимит, выключенная машина "
                f"или настройка). Если всё же исправить код — /bugs fix {bug['id']}.")
    set_status(s.db, bug["id"], bug["status"] if bug["status"] in ("open", "fixing") else "open", attempts=0)
    n, tid = start_fix(s, {**get(s.db, bug["id"]), "attempts": 0})
    s.executor.wake()
    from . import upgrade
    off = "" if upgrade.enabled(s.db) else ("\nСам по себе bug control исправляет ошибки, когда включён "
                                            "/upgrade on; эту запускаю по вашей просьбе.")
    head = f"🐞 Ошибка B{bug['id']} ({KIND_RU.get(bug['kind'], bug['kind'])}, ×{bug['count']}): {bug['title'][:300]}"
    if not tid:
        return (head + f"\n🔧 Поставил первой в план улучшений (пункт {n}): сейчас идёт другой цикл, следом — "
                       "эта." + off)
    return (head + f"\n🔧 Исправляю сам — цикл #{tid}: найду причину, исправлю, добавлю тест, проверю всеми "
                   "тестами и выкачу; станет хуже — откачу. Ход: /upgrade · все ошибки: /bugs" + off)


def tick(s, now: float | None = None) -> str | None:
    """Every few minutes: with upgrade control and auto-fix on, start fixing the worst open bug."""
    from . import upgrade
    db = s.db
    now = now or time.time()
    init(db)
    if db.get_setting("bugs_scanned_at") is None:
        scan_history(db, now)
    if release_waiters(s, now):
        s.executor.wake()
    if not (auto(db) and upgrade.enabled(db)) or upgrade.blocked(db):
        return None
    if any(i.get("bug") for i in upgrade.ideas(db)):
        return None  # a bug is already queued: upgrade.tick takes it
    if upgrade.continuous(db):
        # «подряд»: next to the running cycles, as the slots allow (upgrade.start_cycle counts them)
        if upgrade.free_slots(s) < upgrade.UPGRADE_SLOTS:
            return None
    else:
        if db.get_setting("upgrade_canary"):
            return None
        if db.one("SELECT id FROM tasks WHERE kind='upgrade' AND status IN ('pending','running','waiting')"):
            return None
        busy = db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running' AND kind!='upgrade'")
        if busy and busy["n"]:
            return None
    b = worst(db, now)
    if not b:
        return None
    _, tid = start_fix(s, b)
    return (f"🐞 Bug control: начинаю исправлять B{b['id']} (×{b['count']}): {b['title'][:150]} → #{tid}"
            if tid else None)


def command(s, rest: str, *, chat: int | None = None, tell=None) -> str:
    """/bugs …"""
    db = s.db
    init(db)
    word, _, arg = rest.strip().partition(" ")
    word, arg = word.lower(), arg.strip()
    if not word:
        return listing(db)
    if word in ("hunt", "find", "найди", "обход", "поиск"):
        from . import bug_finder
        if arg in ("on", "off"):
            db.set_setting("bugfinder_enabled", arg == "on")
            return f"Bug finder: обходы {'включены' if arg == 'on' else 'выключены'}."
        if arg.replace(".", "", 1).isdigit():
            db.set_setting("bugfinder_every_h", max(1.0, float(arg)))
            return f"Bug finder: обход раз в {max(1.0, float(arg)):g} ч."
        if not bug_finder.start(s, bug_finder.MANUAL, tell=tell, chat=chat):
            return "Bug finder уже обходит систему — отчёт будет в чате «🔎 Bug finder»."
        return ("🔎 Bug finder начал обход: веб-приложение, команды, интерфейс в браузере, данные. Пара минут — "
                "отчёт придёт сюда и в чат «🔎 Bug finder», найденное уйдёт в bug control.")
    if word == "auto":
        if arg in ("on", "off"):
            db.set_setting("bugfix_auto", arg == "on")
        from . import upgrade
        return (f"Авто-исправление ошибок: {'включено' if auto(db) else 'выключено'}."
                + ("" if upgrade.enabled(db) else " Оно работает, когда включён upgrade control: /upgrade on."))
    if word == "scan":
        n = scan_history(db)
        return f"Прошёлся по истории: {n} ошибок разобрано.\n\n" + listing(db)
    if word in ("fix", "ignore", "reopen"):
        b = get(db, arg)
        if not b:
            return "Нет такой ошибки. Список: /bugs"
        if word == "ignore":
            set_status(db, b["id"], "ignored", "владелец: не исправлять")
            return f"B{b['id']}: больше не исправляю."
        if word == "reopen":
            set_status(db, b["id"], "open", "владелец открыл снова", attempts=0, tried_at=0)
            return f"B{b['id']} снова в очереди на исправление."
        up = getattr(s, "upgrade", None)
        if up is not None and not up.sandbox.enabled:
            return "Для исправлений нужна песочница для тестов: SANDBOX_TOKEN в .env."
        set_status(db, b["id"], b["status"], attempts=0)
        n, tid = start_fix(s, {**b, "attempts": 0})
        return (f"🔧 Исправляю B{b['id']}: {b['title'][:150]} → цикл #{tid}" if tid
                else f"🔧 B{b['id']} поставлена первой в план улучшений (пункт {n}): сейчас идёт другой цикл, "
                     f"после него — эта.")
    b = get(db, word)
    if b:
        return report(db, b["id"], s.tasks)[:3800]
    return listing(db)


# --- errors from the log --------------------------------------------------------------------------------------
class BugLogHandler(logging.Handler):
    """Exceptions logged by KARA's own modules (log.exception …) become bugs too."""

    def __init__(self, db):
        super().__init__(level=logging.ERROR)
        self.db = db
        self._busy = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._busy or not record.exc_info or not record.name.startswith("app") or record.name == __name__:
            return
        if record.name == "app.executor":
            return  # task failures come with their task from the executor itself
        self._busy = True
        try:
            trace = "".join(traceback.format_exception(*record.exc_info))
            msg = record.getMessage()
            exc = record.exc_info[1]
            record_kw = {"trace": trace, "where": record.name.removeprefix("app."), "source": "log"}
            record(self.db, f"{msg}: {type(exc).__name__}: {exc}" if exc else msg, **record_kw)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._busy = False
