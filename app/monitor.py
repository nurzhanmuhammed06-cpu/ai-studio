"""Model call log for the web app's monitoring: what each model was asked, what it answered, how long it took.

Every call through AIManager._ask (free models, ChatGPT, Antigravity, Claude Code fallback) and every coding-agent
CLI run (Antigravity, Codex, Claude Code) is recorded here with short previews. Secrets are masked; only the
last KEEP calls are kept. The owner sees them in the web app (behind its password).
"""
from __future__ import annotations

import json
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    task_id INTEGER,
    kind TEXT,
    model TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'model',
    competency TEXT,
    prompt TEXT,
    output TEXT,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    thinking TEXT
);
CREATE INDEX IF NOT EXISTS model_calls_model ON model_calls(model, id);
CREATE INDEX IF NOT EXISTS model_calls_task ON model_calls(task_id, id);
"""
KEEP = 5000
PROMPT_MAX = 6000
OUTPUT_MAX = 12000
SECRETS: list[str] = []  # set by build_services from settings.secret_values()
def _init(db) -> None:
    # remembered on the database object itself: an id() of a closed database can be reused by a new one
    if getattr(db, "_monitor_ready", False):
        return
    with db._lock:
        db.conn.executescript(SCHEMA)
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(model_calls)")}
        if "thinking" not in cols:  # databases from before the «Работа» view
            db.conn.execute("ALTER TABLE model_calls ADD COLUMN thinking TEXT")
    db._monitor_ready = True


def mask(text: str) -> str:
    for s in SECRETS:
        if s and len(s) >= 6 and s in text:
            text = text.replace(s, "•••")
    return text


def _content(c: Any) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):  # vision messages: text parts + pictures
        return " ".join(p.get("text", "") if p.get("type") == "text" else "[картинка]" for p in c
                        if isinstance(p, dict))
    return str(c)


def preview_messages(messages: list[dict[str, Any]]) -> str:
    """The system prompt's start and the conversation's end: what matters for "what was it asked"."""
    parts = []
    for i, m in enumerate(messages):
        text = _content(m.get("content"))
        if m.get("role") == "system":
            text = text[:800] + (" …" if len(text) > 800 else "")
        parts.append(f"[{m.get('role')}] {text}")
    joined = "\n\n".join(parts)
    return joined if len(joined) <= PROMPT_MAX else joined[:800] + "\n…\n" + joined[-(PROMPT_MAX - 800):]


def record(db, *, model: str, task: dict[str, Any] | None = None, task_id: int | None = None,
           prompt: str = "", output: str = "", latency_ms: int = 0, ok: bool = True, error: str | None = None,
           competency: str | None = None, source: str = "model", thinking: str = "") -> None:
    try:
        _init(db)
        tid = task["id"] if task else task_id
        kind = (task or {}).get("kind")
        if kind is None and tid:
            row = db.one("SELECT kind FROM tasks WHERE id=?", (tid,))
            kind = row["kind"] if row else None
        cur = db.execute(
            "INSERT INTO model_calls(at, task_id, kind, model, source, competency, prompt, output, latency_ms, ok, "
            "error, thinking) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), tid, kind, model, source, competency, mask(prompt)[:PROMPT_MAX],
             mask(output or "")[:OUTPUT_MAX], int(latency_ms), 1 if ok else 0, mask(error or "")[:600] or None,
             mask(thinking or "")[:OUTPUT_MAX] or None))
        if cur.lastrowid and cur.lastrowid % 200 == 0:
            db.execute("DELETE FROM model_calls WHERE id<?", (cur.lastrowid - KEEP,))
    except Exception:  # noqa: BLE001, S110 — monitoring must never break a model call
        pass


def calls(db, *, since_id: int = 0, before_id: int | None = None, model: str | None = None,
          task_id: int | None = None, limit: int = 50, full: bool = False) -> list[dict[str, Any]]:
    _init(db)
    where, params = ["id>?"], [since_id]
    if before_id:
        where.append("id<?")
        params.append(before_id)
    if model:
        where.append("model=?")
        params.append(model)
    if task_id:
        where.append("task_id=?")
        params.append(task_id)
    cols = "*" if full else ("id, at, task_id, kind, model, source, competency, substr(prompt, -400) AS prompt, "
                             "substr(output, 1, 400) AS output, latency_ms, ok, error, "
                             "substr(thinking, 1, 300) AS thinking")
    return db.all(f"SELECT {cols} FROM model_calls WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                  (*params, max(1, min(200, limit))))


def call(db, call_id: int) -> dict[str, Any] | None:
    _init(db)
    return db.one("SELECT * FROM model_calls WHERE id=?", (call_id,))


def stats(db, hours: int = 24) -> dict[str, dict[str, Any]]:
    """Per model over the last hours: calls, failures, average latency, last call."""
    _init(db)
    rows = db.all("SELECT model, COUNT(*) AS calls, SUM(1-ok) AS failed, AVG(latency_ms) AS avg_ms, MAX(at) AS last "
                  "FROM model_calls WHERE at>? GROUP BY model", (time.time() - hours * 3600,))
    return {r["model"]: {"calls": r["calls"], "failed": r["failed"] or 0, "avg_ms": int(r["avg_ms"] or 0),
                         "last": r["last"]} for r in rows}


def as_json(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False)


# ---- live: what every model and agent is doing RIGHT NOW (the web app's «Работа» view) ---------------------------
# In memory: a call in progress is not history yet. The router names the model it is trying (CURRENT_LIVE), the
# coding agents stream their output here as it comes, and models that think out loud leave their reasoning in
# THINKING (picked up into the call's record).
import contextvars  # noqa: E402
import itertools  # noqa: E402

LIVE_KEEP_CHARS = 20000
_LIVE: dict[int, dict[str, Any]] = {}
_live_ids = itertools.count(1)
CURRENT_LIVE: contextvars.ContextVar[int] = contextvars.ContextVar("bruce_live", default=0)
THINKING: contextvars.ContextVar[str] = contextvars.ContextVar("bruce_thinking", default="")


def live_start(*, model: str, source: str = "model", task: dict[str, Any] | None = None,
               task_id: int | None = None, prompt: str = "") -> int:
    lid = next(_live_ids)
    tid = task["id"] if task else task_id
    _LIVE[lid] = {"id": lid, "model": model, "source": source, "task_id": tid, "kind": (task or {}).get("kind"),
                  "started": time.time(), "prompt": mask(prompt)[-PROMPT_MAX:], "output": "", "thinking": "",
                  "tried": [model] if model and model != "—" else []}
    CURRENT_LIVE.set(lid)
    return lid


def live_model(model: str, lid: int | None = None) -> None:
    """The router is now trying this model (several may be tried in turn)."""
    e = _LIVE.get(lid or CURRENT_LIVE.get())
    if e is not None:
        e["model"] = model
        if model not in e["tried"]:
            e["tried"].append(model)


def live_models(task_ids) -> list[str]:
    """Which models / agents are answering these tasks right now (the web app's task cards)."""
    ids = set(task_ids)
    out: list[str] = []
    for e in list(_LIVE.values()):
        m = e.get("model") or ""
        if e.get("task_id") in ids and m and m != "—" and m not in out:
            out.append(m)
    return out


def task_models(db, task_ids) -> list[str]:
    """The models that answered these tasks, most recent first (history of model_calls)."""
    ids = [int(i) for i in task_ids if i]
    if not ids:
        return []
    _init(db)
    marks = ",".join("?" * len(ids))
    rows = db.all(f"SELECT model, MAX(id) AS last FROM model_calls WHERE task_id IN ({marks}) AND ok=1 "
                  f"AND model != '—' GROUP BY model ORDER BY last DESC LIMIT 6", tuple(ids))
    return [r["model"] for r in rows]


def live_append(lid: int, text: str, field: str = "output") -> None:
    e = _LIVE.get(lid)
    if e is not None and text:
        e[field] = (e[field] + mask(text))[-LIVE_KEEP_CHARS:]


def live_end(lid: int) -> None:
    _LIVE.pop(lid, None)
    if CURRENT_LIVE.get() == lid:
        CURRENT_LIVE.set(0)


def live(now: float | None = None) -> list[dict[str, Any]]:
    now = now or time.time()
    out = []
    for e in list(_LIVE.values()):
        out.append({**e, "elapsed_s": round(now - e["started"], 1)})
    return sorted(out, key=lambda e: e["started"])


def take_thinking() -> str:
    t = THINKING.get()
    if t:
        THINKING.set("")
    return t
