"""KARA's requests to the owner: what KARA (or its coding agents, or a task) cannot get by itself.

A key for a service, a login and password, an action only the owner can do (switch on a plan, confirm an email,
log in through a browser), an answer to a question, a choice. Each request is a card in the web app
(«🙋 Просьбы KARA») with the right field — a password field for secrets — and a short notice in Telegram.

- `ask(db, kind, title, why=, how=, env=, options=, key=, who=, task_id=)` → request id. The same `key` while a
  request is open returns that request (no duplicates).
- `need(s, task, key, kind, title, ...)` — for task handlers: returns the owner's answer, or creates the request
  and parks the task (NeedsOwner) until the owner answers; then the task runs again and gets it.
- `answer(s, id, data)` — the owner's reply from the web app (or Telegram): kinds
    text   → {"text"}            the answer goes to the task (if any) and into the request (it is not secret)
    choice → {"text"} (one of `options`)
    secret → {"value"}           written into .env as `env` through the host service (app/host.py), never into
                                 the database, the chat or the logs; the owner's typing is his «Да»
    login  → {"login","password"} into .env as <ENV>_LOGIN and <ENV>_PASSWORD, the same way
    action → {"done": true, "text"?}
  or {"decline": true, "text"?} for «не могу / не буду».
Answered or declined requests stay for a while as history.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable

log = logging.getLogger(__name__)

KINDS = ("text", "choice", "secret", "login", "action")
KIND_RU = {"text": "ответ", "choice": "выбор", "secret": "ключ", "login": "логин и пароль", "action": "действие"}
ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,57}$")
KEEP_DONE = 100
HIDDEN = "[ключ скрыт]"
# a key pasted into an ordinary answer (it happened: an API key in the text of an «action» answer) is not stored:
# bot tokens, keys with a known prefix, and any long run of letters and digits that has both
TOKEN_RES = (re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),
             re.compile(r"\b(?:sk|gsk|csk|AIza|ghp|gho|github_pat|xox[bpa]|hf|tskey)[-_A-Za-z0-9]{16,}"),
             re.compile(r"(?<![A-Za-z0-9_\-/.])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{24,}"))


def redact(text: str) -> tuple[str, bool]:
    """(text without keys, whether something was hidden)."""
    out = text
    for r in TOKEN_RES:
        out = r.sub(HIDDEN, out)
    return out, out != text

SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    how TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL DEFAULT '',
    options TEXT NOT NULL DEFAULT '[]',
    who TEXT NOT NULL DEFAULT 'KARA',
    task_id INTEGER,
    status TEXT NOT NULL DEFAULT 'open',
    answer TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    answered_at REAL
);
CREATE INDEX IF NOT EXISTS idx_owner_requests_status ON owner_requests(status, id);
"""

# set by services: called with the new request (a Telegram notice); must not raise
NOTIFY: Callable[[dict[str, Any]], None] | None = None
# what to do when a request with this key is answered (e.g. Camber's plan: try that GPU again at once)
ON_ANSWER: dict[str, Callable[[Any, dict[str, Any]], None]] = {}


class NeedsOwner(Exception):
    """A task waits for the owner's answer to a request (see need())."""

    def __init__(self, request_id: int, title: str):
        super().__init__(title)
        self.request_id, self.title = request_id, title


def init(db) -> None:
    if getattr(db, "_owner_requests_ready", False):
        return
    with db._lock:
        db.conn.executescript(SCHEMA)
    db._owner_requests_ready = True


def _row(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if not r:
        return None
    r = dict(r)
    try:
        r["options"] = json.loads(r.get("options") or "[]")
    except ValueError:
        r["options"] = []
    return r


def get(db, rid: int) -> dict[str, Any] | None:
    init(db)
    return _row(db.one("SELECT * FROM owner_requests WHERE id=?", (int(rid),)))


def open_requests(db) -> list[dict[str, Any]]:
    init(db)
    return [_row(r) for r in db.all("SELECT * FROM owner_requests WHERE status='open' ORDER BY id")]


def recent(db, limit: int = 20) -> list[dict[str, Any]]:
    init(db)
    return [_row(r) for r in db.all("SELECT * FROM owner_requests WHERE status!='open' ORDER BY answered_at DESC, id "
                                    "DESC LIMIT ?", (limit,))]


def ask(db, kind: str, title: str, *, why: str = "", how: str = "", env: str = "", options: list[str] | None = None,
        key: str | None = None, who: str = "KARA", task_id: int | None = None) -> int:
    init(db)
    if kind not in KINDS:
        raise ValueError(f"kind: {', '.join(KINDS)}")
    title = " ".join(str(title or "").split())[:200]
    if not title:
        raise ValueError("нужен title: что именно нужно от владельца")
    env = str(env or "").strip().upper()
    if kind in ("secret", "login"):
        if not ENV_RE.match(env):
            raise ValueError("для ключа и логина нужен env: имя переменной ЗАГЛАВНЫМИ (например CAMBER_API_KEY)")
        from .host import AGENT_ENV_BLOCKED
        if AGENT_ENV_BLOCKED.match(env):
            raise ValueError(f"{env} так не запрашивается: это ключи доступа к самой KARA")
    opts = [str(o)[:100] for o in (options or []) if str(o).strip()][:8]
    if kind == "choice" and len(opts) < 2:
        raise ValueError("для выбора нужны options: хотя бы два варианта")
    key = (key or f"{kind}:{env or title.lower()}")[:200]
    same = db.one("SELECT id FROM owner_requests WHERE key=? AND status='open'", (key,))
    if same:
        if task_id:
            db.execute("UPDATE owner_requests SET task_id=COALESCE(task_id, ?) WHERE id=?", (task_id, same["id"]))
        return int(same["id"])
    cur = db.execute("INSERT INTO owner_requests(key, kind, title, why, how, env, options, who, task_id, created_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)", (key, kind, title, str(why or "")[:1500], str(how or "")[:2000],
                                                     env, json.dumps(opts, ensure_ascii=False), str(who)[:80],
                                                     task_id, time.time()))
    rid = int(cur.lastrowid)
    if NOTIFY is not None:
        try:
            NOTIFY(get(db, rid))
        except Exception:  # noqa: BLE001
            log.debug("owner request notify failed", exc_info=True)
    return rid


def need(s, task: dict[str, Any], key: str, kind: str, title: str, **kw: Any) -> str:
    """For a task handler: the owner's answer to this request (the text for text/choice, "ok" for the rest) or
    NeedsOwner — the executor parks the task until he answers."""
    t = s.tasks.get(task["id"]) or task
    got = ((t.get("checkpoint") or {}).get("owner_answers") or {}).get(key)
    if got is not None:
        if isinstance(got, dict) and got.get("declined"):
            raise RuntimeError(f"владелец не смог помочь с «{title}»: {got.get('text') or 'без объяснения'}")
        return got if isinstance(got, str) else "ok"
    rid = ask(s.db, kind, title, key=key, task_id=t["id"], **kw)
    s.tasks.update_checkpoint(t["id"], owner_request=rid)
    raise NeedsOwner(rid, title)


def _deliver(s, req: dict[str, Any], value: Any) -> None:
    tid = req.get("task_id")
    if not tid:
        return
    t = s.tasks.get(tid)
    if not t:
        return
    answers = dict((t.get("checkpoint") or {}).get("owner_answers") or {})
    answers[req["key"]] = value
    s.tasks.update_checkpoint(tid, owner_answers=answers, owner_request=None)
    s.tasks.note(tid, "owner_answer", f"владелец ответил на просьбу: {req['title'][:150]}")
    if t["status"] == "waiting":
        s.tasks.resume(tid)
        if getattr(s, "executor", None) is not None:
            s.executor.wake()


def _finish(db, rid: int, status: str, answer: str) -> None:
    db.execute("UPDATE owner_requests SET status=?, answer=?, answered_at=? WHERE id=?",
               (status, answer[:2000], time.time(), rid))
    old = db.all("SELECT id FROM owner_requests WHERE status!='open' ORDER BY id DESC LIMIT -1 OFFSET ?", (KEEP_DONE,))
    for r in old:
        db.execute("DELETE FROM owner_requests WHERE id=?", (r["id"],))


def answer(s, rid: int, data: dict[str, Any], chat_id: int | None = None) -> str:
    """The owner's reply. Returns a short text for him (raises ValueError on a wrong reply)."""
    req = get(s.db, rid)
    if not req or req["status"] != "open":
        raise ValueError("эта просьба уже закрыта")
    text, hidden = redact(str(data.get("text") or "").strip()[:2000])
    warn = (" Похоже, в ответе был ключ — я его не сохранил. Если он нужен KARA, она попросит его отдельной "
            "просьбой с полем для пароля (или: /setenv ИМЯ значение).") if hidden else ""
    if data.get("decline"):
        _finish(s.db, rid, "declined", text)
        _deliver(s, req, {"declined": True, "text": text})
        return "Понял, KARA обойдётся без этого (или предложит другой путь)." + warn
    kind = req["kind"]
    if kind in ("text", "choice"):
        if not text:
            raise ValueError("напишите ответ")
        if kind == "choice" and req["options"] and text not in req["options"]:
            raise ValueError("выберите один из вариантов")
        _finish(s.db, rid, "done", text)
        _deliver(s, req, text)
        out = "Спасибо, передал KARA."
    elif kind == "action":
        _finish(s.db, rid, "done", text or "сделано")
        _deliver(s, req, "ok")
        out = "Спасибо! KARA продолжит."
    else:
        from . import host
        if kind == "secret":
            pairs = [(req["env"], str(data.get("value") or "").strip())]
        else:
            pairs = [(f"{req['env']}_LOGIN", str(data.get("login") or "").strip()),
                     (f"{req['env']}_PASSWORD", str(data.get("password") or "").strip())]
        for name, value in pairs:
            if not value or any(c.isspace() for c in value):
                raise ValueError("пустое значение или пробелы внутри")
        owners = list(getattr(s.settings, "owner_telegram_ids", []) or [])
        msgs = [host.start_setenv(s, chat_id or (owners[0] if owners else 0), name, value, approved=True)
                for name, value in pairs]
        if any(m.startswith(("🔑 " + n + " не записан", "Не понял")) for m, (n, _) in zip(msgs, pairs)):
            raise ValueError(msgs[0][:300])
        names = ", ".join(n for n, _ in pairs)
        _finish(s.db, rid, "done", f"записано в .env: {names}")
        _deliver(s, req, "ok")
        out = f"🔑 Записываю {names} на сервер (значение никуда больше не попадёт). KARA перезапустится примерно за минуту."
    hook = ON_ANSWER.get(req["key"])
    if hook is not None:
        try:
            hook(s, req)
        except Exception:  # noqa: BLE001
            log.warning("owner request hook %s failed", req["key"], exc_info=True)
    return out + warn


def cancel(db, key: str, why: str = "больше не нужно") -> None:
    """KARA no longer needs it (e.g. it found another way)."""
    init(db)
    for r in db.all("SELECT id FROM owner_requests WHERE key=? AND status='open'", (key,)):
        _finish(db, r["id"], "cancelled", why)


def notice(req: dict[str, Any]) -> str:
    """The Telegram text of a new request."""
    lines = [f"🙋 KARA просит вас помочь ({KIND_RU.get(req['kind'], req['kind'])}): {req['title']}"]
    if req.get("why"):
        lines.append(req["why"])
    if req.get("how"):
        lines.append("Как: " + req["how"])
    if req["kind"] in ("secret", "login"):
        lines.append("Ответьте в веб-приложении → «🙋 Просьбы» (поле для пароля, значение не попадёт в чат). "
                     f"Или здесь: /setenv {req['env']}{'_PASSWORD' if req['kind'] == 'login' else ''} значение")
    else:
        lines.append(f"Ответить: веб-приложение → «🙋 Просьбы», или здесь: /req {req['id']} ваш ответ")
    return "\n".join(lines)


def summary(db) -> dict[str, Any]:
    reqs = open_requests(db)
    return {"open": len(reqs), "titles": [r["title"] for r in reqs[:5]]}
