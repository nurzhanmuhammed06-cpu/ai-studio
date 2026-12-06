"""KARA web app: chat like ChatGPT/Claude, commands, tasks and live monitoring of the VM, workers and models.

Served by the same aiohttp server as the worker API (WORKER_API_PORT, 8787), reached over Tailscale from the
owner's phone and laptop. It is on only when WEB_PASSWORD is set in .env.

Security: one owner password (WEB_PASSWORD) → an HMAC-signed session cookie (HttpOnly, SameSite=Strict,
30 days); five wrong passwords from one address lock it for 10 minutes; every state-changing call must carry
the X-Bruce header (a cross-site form cannot set it); files are served only from inside the data folder.

Each web conversation is its own chat for KARA (chat_id = WEB_CHAT_BASE - conv_id): its own dialogue memory and
its own editing bin. Answers are the tasks' results; approvals and questions of web tasks also go to Telegram.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import hmac
import json
import logging
import mimetypes
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from aiohttp import web

from . import parallel, persona, tts_errors
from . import approvals, monitor
from .dispatch import start_work
from .intent import quick_intent
from .manager import classify
from .security import SystemMode
from .tasks import PRIORITY_NAMES

log = logging.getLogger(__name__)

WEB_KEY = web.AppKey("web", object)
WEB_CHAT_BASE = -9_000_000
UI_DIR = Path(__file__).resolve().parent / "webui"
COOKIE = "bruce_session"
DESK_COOKIE = "kara_desk"  # desktops over the public domain: a second key, given by a one-time code from Telegram
DESK_S = 12 * 3600
DESK_CODE_S = 300
DESK_CODE_TRIES = 5
SESSION_S = 30 * 86400
LOCK_AFTER, LOCK_S = 5, 600
MAX_UPLOAD = 1024 ** 3
LOOK_KINDS = ("bg", "avatar")
LOOK_MAX = 4 * 1024 ** 2
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm", ".mov", ".mp3", ".wav", ".ogg", ".m4a",
             ".zip", ".pdf", ".txt", ".glb", ".blend", ".srt"}
START_KINDS = {"deep", "mega", "project", "project_edit", "video", "web", "code", "unity", "blender", "image", "gen",
               "music", "edit", "desktop", "fix", "improve"}
SLASH = {"deep": "deep", "mega": "mega", "project": "project", "video": "video", "web": "web", "code": "code", "unity": "unity",
         "blender": "blender", "image": "image", "gen": "gen", "music": "music", "edit": "edit", "pc": "desktop",
         "plan": "plan", "win": "remote", "project_edit": "project_edit"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS web_convs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS web_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_id INTEGER NOT NULL,
    role TEXT NOT NULL,             -- user | bruce
    text TEXT NOT NULL,
    task_id INTEGER,
    files TEXT NOT NULL DEFAULT '[]',
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS web_messages_conv ON web_messages(conv_id, id);
"""

COMMANDS = [  # shown in the command palette of the web app
    ("deep", "Большой проект по шагам (игра, сайт, программа)"),
    ("mega", "Огромный проект на дни: своя AI-студия, платформа"), ("project", "Проект быстро"),
    ("code", "Код в песочнице"), ("web", "Задача в браузере"), ("video", "Ролик с озвучкой"),
    ("edit", "Монтаж из загруженных файлов"), ("recut", "Перемонтаж: /recut ID что поменять"),
    ("trailer", "Трейлер Unity-игры: /trailer ID"), ("unity", "Игра на Unity"), ("blender", "3D в Blender"),
    ("image", "Картинка в GIMP"), ("gen", "Генерация картинки"), ("music", "Музыка"),
    ("pc", "Управлять экраном (VM или ноутбук)"), ("win", "Команда PowerShell на Windows"),
    ("plan", "Разбить на план и выполнить"), ("schedule", "По расписанию: /schedule каждый день 9:00 …"), ("cancel", "Отменить задачу: /cancel ID"),
    ("answer", "Ответить задаче: /answer ID текст"), ("bin", "Монтажная корзина (/bin clear)"),
    ("upgrade", "Самоулучшение: on|off|now|idea|agent"), ("update", "Обновить KARA с GitHub"),
    ("laptop", "Ноутбук: on|ask|off"), ("claude", "Claude Code: on|off"), ("agy", "Antigravity: on|off"), ("copilot", "GitHub Copilot: on|off"),
    ("agents", "Агенты на сервере: server ask|trust|off, secrets on|off"), ("setenv", "Ключ в .env: /setenv ИМЯ значение"),
    ("gpt", "ChatGPT: on|off"), ("stop", "Не брать новые задачи"), ("resume", "Снова работать"),
    ("help", "Что я умею"),
]


def all_commands() -> list[tuple[str, str]]:
    """The palette: the web app's own list first, then every other command of the Telegram bot (they all work
    in the web chat too — /status, /tasks, /bugs, /gpu …)."""
    from .bot import BOT_COMMANDS
    seen = {c for c, _ in COMMANDS}
    return COMMANDS + [(c, d) for c, d in BOT_COMMANDS if c not in seen and c != "start"]


def is_web_chat(chat_id: int | None) -> bool:
    return bool(chat_id) and chat_id <= WEB_CHAT_BASE


def chat_of(conv_id: int) -> int:
    return WEB_CHAT_BASE - conv_id


def conv_of(chat_id: int) -> int:
    return WEB_CHAT_BASE - chat_id


def init(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)


SYSTEM_CONV_TITLE = "🔔 Уведомления KARA"


def system_conv(db) -> int:
    """The web app's copy of what Telegram gets: update results, upgrade and bug reports, finished tasks."""
    init(db)
    cid = db.get_setting("web_system_conv")
    if cid and db.one("SELECT id FROM web_convs WHERE id=?", (int(cid),)):
        return int(cid)
    now = time.time()
    cid = db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES(?,?,?)",
                     (SYSTEM_CONV_TITLE, now, now)).lastrowid
    db.set_setting("web_system_conv", cid)
    return cid


def broadcast(s, text: str, *, task_id: int | None = None, chat: int | None = None) -> list[int]:
    """A message for the owner in the web app: into the notifications chat, and into the web chat it concerns.
    Returns the ids of the messages written (an answered question is removed by them)."""
    ids: list[int] = []
    try:
        sys_chat = chat_of(system_conv(s.db))
        ids.append(say_in_chat(s.db, sys_chat, text, task_id))
        if is_web_chat(chat) and chat != sys_chat:
            ids.append(say_in_chat(s.db, chat, text, task_id))
    except Exception:  # noqa: BLE001 — the web copy must never break the Telegram message
        log.exception("web broadcast failed")
    return [i for i in ids if i]


def say_as(db, cid: int, role: str, text: str, task_id: int | None = None) -> int:
    """A message in a web conversation by id (the agents' checks chat)."""
    init(db)
    now = time.time()
    db.execute("UPDATE web_convs SET updated_at=? WHERE id=?", (now, cid))
    return db.execute("INSERT INTO web_messages(conv_id, role, text, task_id, files, at) VALUES(?,?,?,?,?,?)",
                      (cid, role, text, task_id, "[]", now)).lastrowid


def say_in_chat(db, chat_id: int, text: str, task_id: int | None = None) -> int | None:
    """A message from KARA into a web conversation (e.g. a scheduled task started)."""
    init(db)
    cid, now = conv_of(chat_id), time.time()
    if not db.one("SELECT id FROM web_convs WHERE id=?", (cid,)):
        return None
    mid = db.execute("INSERT INTO web_messages(conv_id, role, text, task_id, files, at) VALUES(?,?,?,?,?,?)",
                     (cid, "bruce", text, task_id, "[]", now)).lastrowid
    db.execute("UPDATE web_convs SET updated_at=? WHERE id=?", (now, cid))
    return mid


def on_notify(s, task: dict[str, Any]) -> None:
    """Executor notifications of a web chat's task: progress lines go into the task's history (the web app shows
    them on the task card); the rest the web app reads from the task itself."""
    if task.get("progress"):
        s.tasks.note(task["id"], "progress", str(task["progress"])[:2000])


# --- helpers --------------------------------------------------------------------------------------------------
def _media(s, cp: Any, out: list[str] | None = None, depth: int = 0) -> list[str]:
    """Files a task produced (screenshot, video, zip, …): any existing path inside the data folder."""
    out = [] if out is None else out
    if depth > 4:
        return out
    if isinstance(cp, dict):
        for v in cp.values():
            _media(s, v, out, depth + 1)
    elif isinstance(cp, list):
        for v in cp[:40]:
            _media(s, v, out, depth + 1)
    elif isinstance(cp, str) and len(cp) < 500 and Path(cp).suffix.lower() in MEDIA_EXT:
        p = _inside(s, cp)
        if p and p.is_file() and str(p) not in out:
            out.append(str(p))
    return out


def _inside(s, path: str) -> Path | None:
    try:
        root = Path(s.settings.data_dir).resolve()
        p = Path(path)
        p = (p if p.is_absolute() else Path.cwd() / p).resolve()
    except (OSError, ValueError):
        return None
    return p if p == root or root in p.parents else None


def stability(db, now: float | None = None) -> int | None:
    """KARA's «stability» for the web theme: % of the owner's top-level tasks finished well in the last 24 h."""
    r = db.one("SELECT SUM(status='completed') AS ok, SUM(status='failed') AS bad FROM tasks WHERE parent_id IS NULL "
               "AND kind NOT IN ('step','reflect','chat') AND status IN ('completed','failed') AND updated_at>?",
               ((now or time.time()) - 86400,))
    ok, bad = int(r["ok"] or 0), int(r["bad"] or 0)
    return round(100 * ok / (ok + bad)) if ok + bad else None


def ui_version() -> str:
    """Changes whenever the web app's script or styles change: their links carry it, so a browser never keeps an old
    app.js from its cache after /update (owner, 06.12.2026: the new Kaggle switch did not show up)."""
    return str(max(int((UI_DIR / f).stat().st_mtime) for f in ("app.js", "app.css")))


def index_html() -> str:
    v = ui_version()
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    return html.replace('"/static/app.js"', f'"/static/app.js?v={v}"').replace('"/static/app.css"', f'"/static/app.css?v={v}"')


def task_view(s, t: dict[str, Any], events: bool = False) -> dict[str, Any]:
    cp = t.get("checkpoint") or {}
    if isinstance(cp, str):
        try:
            cp = json.loads(cp)
        except ValueError:
            cp = {}
    v = {k: t.get(k) for k in ("id", "parent_id", "kind", "status", "goal", "priority", "model", "result", "error",
                               "attempts", "chat_id", "created_at", "updated_at", "not_before")}
    v["priority_name"] = PRIORITY_NAMES.get(t.get("priority"), "")
    v["approval"] = cp.get("approval")
    v["input_request"] = {k: cp["input_request"].get(k) for k in ("question",)} if cp.get("input_request") else None
    v["deferred_reason"] = cp.get("deferred_reason")
    v["waiting_on"] = (cp.get("waiting_on") or []) if t.get("status") == "waiting" else []
    v["media"] = _media(s, cp)
    v["stage"] = cp.get("stage") or cp.get("step")
    if t.get("status") == "completed":
        from . import reflect
        try:
            v["rating"] = reflect.rating(s.db, t["id"])
        except Exception:  # noqa: BLE001
            v["rating"] = None
    if t.get("status") in ("pending", "running", "waiting", "paused"):  # what it is doing right now
        last = s.db.one("SELECT event, detail, at FROM task_events WHERE task_id=? AND detail IS NOT NULL "
                        "AND detail != '' ORDER BY id DESC LIMIT 1", (t["id"],))
        kid = s.db.one("SELECT e.detail, e.at FROM task_events e JOIN tasks k ON k.id=e.task_id WHERE k.parent_id=? "
                       "AND e.detail IS NOT NULL AND e.detail != '' ORDER BY e.id DESC LIMIT 1", (t["id"],))
        if kid and (not last or kid["at"] > last["at"]):
            last = {"event": "sub", "detail": kid["detail"], "at": kid["at"]}
        v["last_step"] = {"text": str(last["detail"])[:300], "at": last["at"]} if last else None
    # which model / agent works on it (its own calls and its sub-tasks': plan steps, agents' tool tasks)
    kids = [r["id"] for r in s.db.all("SELECT id FROM tasks WHERE parent_id=? LIMIT 50", (t["id"],))]
    v["models_now"] = monitor.live_models([t["id"], *kids]) if t.get("status") in ("running", "waiting") else []
    try:
        v["models_used"] = monitor.task_models(s.db, [t["id"], *kids])
    except Exception:  # noqa: BLE001 — no calls table yet
        v["models_used"] = []
    if events:
        v["events"] = s.db.all("SELECT id, event, detail, at FROM task_events WHERE task_id=? ORDER BY id DESC "
                               "LIMIT 80", (t["id"],))[::-1]
        v["children"] = s.db.all("SELECT id, kind, status, goal, updated_at FROM tasks WHERE parent_id=? "
                                 "ORDER BY id", (t["id"],))
        v["calls"] = monitor.calls(s.db, task_id=t["id"], limit=50)
        v["request"] = t.get("request")
    return v


FILE_TYPES = {"video": {".mp4", ".webm", ".mov"}, "image": {".png", ".jpg", ".jpeg", ".gif", ".webp"},
              "audio": {".mp3", ".wav", ".ogg", ".m4a"}, "archive": {".zip", ".glb", ".blend"},
              "text": {".pdf", ".txt", ".srt"}}


def file_type(path: str) -> str:
    ext = Path(path).suffix.lower()
    return next((k for k, v in FILE_TYPES.items() if ext in v), "other")


def files_view(s, kind: str = "", q: str = "", limit: int = 300) -> list[dict[str, Any]]:
    """The «Файлы» tab: every result KARA made (videos, pictures, music, archives…) in one place, newest first
    (06.12.2026: results were scattered over tasks and chats)."""
    out, seen = [], set()
    rows = s.db.all("SELECT id, kind, goal, request, checkpoint, updated_at FROM tasks WHERE status='completed' "
                    "AND kind NOT IN ('chat','reflect','upgrade') ORDER BY updated_at DESC LIMIT 400")
    ql = q.strip().lower()
    for t in rows:
        try:
            cp = json.loads(t["checkpoint"] or "{}")
        except ValueError:
            continue
        for f in _media(s, cp):
            if f in seen:
                continue
            seen.add(f)
            ft = file_type(f)
            if kind and ft != kind:
                continue
            goal = (t["goal"] or t["request"] or "")[:160]
            if ql and ql not in (goal + " " + Path(f).name).lower():
                continue
            try:
                size = Path(f).stat().st_size
            except OSError:
                continue
            out.append({"path": f, "name": Path(f).name, "type": ft, "size": size, "task_id": t["id"],
                        "kind": t["kind"], "goal": goal, "at": t["updated_at"]})
            if len(out) >= limit:
                return out
    return out


def home_view(s, now: float | None = None) -> dict[str, Any]:
    """The «Сводка» tab: everything important on one screen — what runs now, what waits for the owner, today's
    results, the free limits left, the work mode, what KARA improves next."""
    from . import owner_requests
    from . import upgrade as up
    now = now or time.time()
    db = s.db
    running = [task_view(s, s.tasks.get(r["id"])) for r in db.all(
        "SELECT id FROM tasks WHERE status IN ('running','waiting') AND parent_id IS NULL AND kind NOT IN "
        "('reflect','chat') ORDER BY updated_at DESC LIMIT 8")]
    queued = db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending' AND parent_id IS NULL")["n"]
    day = db.one("SELECT SUM(status='completed') AS ok, SUM(status='failed') AS bad FROM tasks WHERE parent_id IS NULL "
                 "AND kind NOT IN ('step','reflect','chat') AND updated_at>?", (now - 86400,))
    recent = [{"id": r["id"], "kind": r["kind"], "goal": (r["goal"] or "")[:140], "at": r["updated_at"],
               "status": r["status"]} for r in db.all(
        "SELECT id, kind, goal, status, updated_at FROM tasks WHERE parent_id IS NULL AND status IN "
        "('completed','failed') AND kind NOT IN ('step','reflect','chat','upgrade') ORDER BY updated_at DESC LIMIT 6")]
    try:
        reqs = len(owner_requests.open_requests(db))
    except Exception:  # noqa: BLE001
        reqs = 0
    free_left = 0
    for m in s.router.models:
        if m.local or m.cost_per_mtok_usd > 0:
            continue
        n = db.one("SELECT COUNT(*) AS n FROM usage WHERE provider=? AND model=? AND at>?",
                   (m.provider, m.model, now - 86400))["n"]
        free_left += max(0, m.rpd - n)
    return {"name": persona.name(db), "running": running, "queued": queued,
            "today": {"done": int(day["ok"] or 0), "failed": int(day["bad"] or 0)},
            "approvals": len(approvals.pending(s.tasks)), "requests": reqs, "recent": recent,
            "free_left": free_left, "models": len(s.router.models), "stability": stability(db, now),
            "work": s.parallel.status() if getattr(s, "parallel", None) else None,
            "upgrade": {"enabled": up.enabled(db), "next": [i["text"][:120] for i in up.ideas(db)[:3]]},
            "files": len(files_view(s, limit=50))}


def _agents(s) -> list:
    return [a for a in (s.claude_agent, s.antigravity, s.copilot, s.codex) if a is not None]


LIMIT_WORDS = ("limit", "quota", "rate", "exceeded", "resets", "лимит", "429", "credit", "usage")


def limits_view(s, now: float | None = None) -> dict[str, Any]:
    """The «Лимиты» tab: how much of every model's and agent's allowance is used, who rests after a limit and
    until when, the agents' daily share for self-improvement and the month's spend."""
    from . import upgrade as up
    from .cli_agents import AGENT_LABELS
    from .native_media import IMAGE_MODELS, MUSIC_MODEL, TTS_MODELS
    monitor._init(s.db)  # the calls table may not exist yet on a fresh database
    now = now or time.time()
    db, r = s.db, s.router
    native = getattr(getattr(s.videos, "native", None), "status", None)
    native_status = native() if callable(native) else {}
    generators = []
    for key, label, model in (("voice", "Голос Gemini", TTS_MODELS[0]),
                              ("music", "Музыка Lyria", MUSIC_MODEL),
                              ("image", "Изображения Gemini", IMAGE_MODELS[0])):
        state = native_status.get(model) or {}
        until = state.get("resting_until")
        generators.append({"id": key, "label": label, "state": "отдыхает" if until else "работает",
                           "resting_until": until, "why": state.get("why")})
    health = {h["id"]: h for h in r.health()}
    rows = {(x["provider"], x["model"]): x for x in db.all(
        "SELECT provider, model, COUNT(*) AS n, SUM(ok=0) AS bad, SUM(prompt_tokens) AS pin, "
        "SUM(completion_tokens) AS pout, SUM(cost_usd) AS cost, AVG(CASE WHEN ok=1 THEN latency_ms END) AS lat, "
        "MIN(at) AS first, MAX(at) AS last, SUM(ok=0 AND (error LIKE '%429%' OR lower(error) LIKE '%quota%' OR "
        "lower(error) LIKE '%rate%')) AS limited FROM usage WHERE at>? GROUP BY provider, model", (now - 86400,))}
    hour = {(x["provider"], x["model"]): x["n"] for x in db.all(
        "SELECT provider, model, COUNT(*) AS n FROM usage WHERE at>? GROUP BY provider, model", (now - 3600,))}
    models, providers = [], {}
    for m in r.models:
        q = r._minute.get(m.id) or ()
        h = health.get(m.id) or {}
        u = rows.get((m.provider, m.model)) or {}
        n = int(u.get("n") or 0)
        free_at = None
        if n >= m.rpd and u.get("first"):  # the daily window is rolling: a slot frees 24 h after the oldest call
            oldest = db.one("SELECT at FROM usage WHERE provider=? AND model=? AND at>? ORDER BY at LIMIT 1 OFFSET ?",
                            (m.provider, m.model, now - 86400, max(0, n - m.rpd)))
            free_at = (oldest["at"] if oldest else u["first"]) + 86400
        models.append({"id": m.id, "provider": m.provider, "model": m.model, "local": m.local,
                       "quality": m.quality, "context": m.context, "trains_on_data": m.trains_on_data,
                       "off": r.off_reason(m), "paid": m.cost_per_mtok_usd > 0, "price": m.cost_per_mtok_usd,
                       "minute": sum(1 for t in q if now - t <= 60), "rpm": m.rpm,
                       "hour": int(hour.get((m.provider, m.model), 0)),
                       "day": n, "rpd": m.rpd, "left": max(0, m.rpd - n), "free_at": free_at,
                       "failed": int(u.get("bad") or 0), "limited": int(u.get("limited") or 0),
                       "tokens_in": int(u.get("pin") or 0), "tokens_out": int(u.get("pout") or 0),
                       "cost": round(float(u.get("cost") or 0), 4), "avg_ms": int(u.get("lat") or 0),
                       "last_at": u.get("last"),
                       "state": h.get("state"), "kind": h.get("kind"), "resume_in_s": h.get("resume_in_s") or 0,
                       "last_error": h.get("last_error") or h.get("was_error")})
        p = providers.setdefault(m.provider, {"provider": m.provider, "models": 0, "day": 0, "rpd": 0, "failed": 0,
                                              "tokens": 0, "paused": 0})
        p["models"] += 1
        p["day"] += n
        p["rpd"] += m.rpd
        p["failed"] += int(u.get("bad") or 0)
        p["tokens"] += int(u.get("pin") or 0) + int(u.get("pout") or 0)
        p["paused"] += 1 if h.get("state") == "paused" else 0
    total_left = sum(x["left"] for x in models if not x["off"] and not x["paid"] and not x["local"]
                     and x["state"] != "paused")

    def last_limit(name: str) -> str | None:
        row = db.one("SELECT COALESCE(error, '') || ' ' || COALESCE(output, '') AS t FROM model_calls "
                     "WHERE model=? AND ok=0 ORDER BY id DESC LIMIT 1", (name,))
        text = " ".join(str(row["t"] if row else "").split())
        return text[:240] if any(w in text.lower() for w in LIMIT_WORDS) else None

    calls = {x["model"]: x["n"] for x in db.all(
        "SELECT model, COUNT(*) AS n FROM model_calls WHERE source='agent' AND at>? GROUP BY model", (now - 86400,))}
    agents = []
    if s.claude is not None:
        until = s.claude.resting_until()
        agents.append({"id": "claude-code", "label": AGENT_LABELS["claude-code"], "available": s.claude.available(),
                       "on": s.claude.mode.value != "OFF", "rest_until": until if until > now else None,
                       "calls_24h": max(int(calls.get("claude-code", 0)), s.claude.usage_today()),
                       "note": s.claude.status(), "last_limit": last_limit("claude-code")})
    for a in (s.codex, s.antigravity, s.copilot):
        if a is None:
            continue
        until = a.rest_until()
        agents.append({"id": a.name, "label": AGENT_LABELS.get(a.name, a.name), "available": a.available(),
                       "on": a.is_on(), "rest_until": until if until > now else None,
                       "calls_24h": int(calls.get(a.name, 0)), "last_limit": last_limit(a.name)})
    brains = []
    for key, label, cd in (("chatgpt", "ChatGPT — мозг (думает в чате)", "brain_cooldown_until"),
                           ("antigravity-brain", "Antigravity — тяжёлые размышления", "agy_brain_cooldown_until")):
        until = float(db.get_setting(cd, 0) or 0)
        brains.append({"id": key, "label": label, "rest_until": until if until > now else None,
                       "calls_24h": int(calls.get(key, 0) or db.one(
                           "SELECT COUNT(*) AS n FROM model_calls WHERE model=? AND at>?", (key, now - 86400))["n"])})
    used, other = up.agent_runs(db, now)
    return {"now": now, "models": models, "providers": sorted(providers.values(), key=lambda p: -p["day"]),
            "generators": generators, "free_left": total_left, "agents": agents, "brains": brains,
            "upgrade": {"used": used, "budget": up.agent_budget(db), "other": other},
            "month": {"cost": round(float(r.month_cost() or 0), 4), "budget": float(r.monthly_budget_usd or 0)}}


def rating_view(s, now: float | None = None) -> list[dict[str, Any]]:
    """The «Рейтинг» tab: the models ranked by facts — KARA Bench (the weekly exam), how often each answered
    without an error over 24 h and 7 days, speed, the owner's 👍/👎 on tasks it did — and the place in the queue
    those facts give it (effective quality)."""
    from . import bench
    monitor._init(s.db)
    now = now or time.time()
    db, r = s.db, s.router
    scores = bench.scores(db)

    def stats(since: float) -> dict[str, dict[str, Any]]:
        return {x["model"]: x for x in db.all(
            "SELECT model, COUNT(*) AS n, SUM(ok=0) AS bad, AVG(CASE WHEN ok=1 THEN latency_ms END) AS lat "
            "FROM model_calls WHERE source='model' AND at>? GROUP BY model", (since,))}
    d1, d7 = stats(now - 86400), stats(now - 7 * 86400)
    fw = r.facts_weight(now)
    try:
        votes = {x["model"]: x for x in db.all(
            "SELECT t.model AS model, SUM(f.good=1) AS up, SUM(f.good=0) AS down FROM feedback f JOIN tasks t "
            "ON t.id=f.task_id WHERE t.model IS NOT NULL GROUP BY t.model")}
    except Exception:  # noqa: BLE001 — no feedback table yet
        votes = {}
    out = []
    for m in r.models:
        b, a, w, v = scores.get(m.id) or {}, d1.get(m.id) or {}, d7.get(m.id) or {}, votes.get(m.id) or {}
        n7 = int(w.get("n") or 0)
        ok7 = (n7 - int(w.get("bad") or 0)) / n7 if n7 else None
        eff = r.effective_quality(m)
        # one number to sort by: the queue's quality, then the week's record (counted gradually over the first two
        # weeks, as the exam is: at first the strong models lead), then speed
        score = round(eff * 10 + fw * (ok7 * 10 if ok7 is not None else 5) + (1 if (w.get("lat") or 9e9) < 5000 else 0))
        out.append({"id": m.id, "provider": m.provider, "model": m.model, "local": m.local,
                    "quality": m.quality, "effective": eff, "penalty": r.penalty(m.id),
                    "bench": {"passed": b.get("passed"), "total": b.get("total"), "share": b.get("share")}
                    if b else None, "bench_bonus": r.bench_bonus(m.id),
                    "calls_24h": int(a.get("n") or 0), "fail_24h": int(a.get("bad") or 0),
                    "calls_7d": n7, "ok_7d": None if ok7 is None else round(ok7, 3),
                    "avg_ms_7d": int(w.get("lat") or 0), "up": int(v.get("up") or 0), "down": int(v.get("down") or 0),
                    "competencies": m.competencies, "score": score})
    out.sort(key=lambda x: (-x["score"], -x["quality"], -x["calls_7d"]))
    for i, x in enumerate(out, 1):
        x["place"] = i
    return out


def rating_trend(s, models: list[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
    """Daily success shares for the five highest rated models over the last seven UTC dates."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, timezone.utc).date()
    days = [(today.fromordinal(today.toordinal() - offset)).isoformat() for offset in range(6, -1, -1)]
    start = datetime.fromisoformat(days[0]).replace(tzinfo=timezone.utc).timestamp()
    end = datetime.fromisoformat(days[-1]).replace(tzinfo=timezone.utc).timestamp() + 86400
    ids = [model["id"] for model in models[:5]]
    totals: dict[tuple[str, str], list[int]] = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        rows = s.db.all(
            f"SELECT model, date(at, 'unixepoch') AS day, COUNT(*) AS calls, SUM(ok=1) AS successes "
            f"FROM model_calls WHERE source='model' AND at>=? AND at<? AND model IN ({marks}) "
            "GROUP BY model, day", (start, end, *ids))
        totals = {(row["model"], row["day"]): [int(row["successes"] or 0), int(row["calls"])] for row in rows}
    return {"days": days, "models": [
        {"id": model_id, "values": [
            round(counts[0] / counts[1], 3) if (counts := totals.get((model_id, day))) else None
            for day in days
        ]} for model_id in ids
    ]}


def rating_facts(s, now: float | None = None) -> dict[str, Any]:
    """How much the facts weigh in the rating now and when they count in full."""
    r, now = s.router, now or time.time()
    w = r.facts_weight(now)
    since = float(s.db.get_setting("rating_since") or now)
    return {"weight": round(w, 3), "full_at": since + r.RATING_RAMP_DAYS * 86400, "ramp_days": r.RATING_RAMP_DAYS}


def settings_view(s) -> dict[str, Any]:
    from . import bugs
    from . import self_update as su
    from . import upgrade as up
    from .cli_agents import successor
    d = su.update_dir(s.settings.data_dir)
    who, _ = successor(_agents(s), up.agent_choice(s.db))

    def agent(a):
        return None if a is None else {"available": a.available(), "on": a.is_on()}
    laptops = [w["name"] for w in (s.workers.list() if s.workers else []) if s.workers.personal(w)
               and not w["name"].endswith("-desktop")]
    return {
        "claude": {"available": s.claude.available(), "mode": s.claude.mode.value, "status": s.claude.status(),
                   "resting_until": s.claude.resting_until() if s.claude.resting() else None},
        "antigravity": agent(s.antigravity), "copilot": agent(s.copilot), "codex": agent(s.codex),
        "agents_secrets": bool(s.db.get_setting("agents_secrets", False)),
        "brain_gpt": s.db.get_setting("brain", "gpt") == "gpt", "agy_brain": bool(s.db.get_setting("agy_brain", False)),
        "upgrade": {"enabled": up.enabled(s.db), "every_h": up.every_h(s.db), "agent": up.agent_choice(s.db),
                    "agent_daily": up.agent_budget(s.db), "agent_runs": up.agent_runs(s.db)[0],
                    "writer": who, "watchdog": su.installed(d), "continuous": up.continuous(s.db),
                    "cycles": up.cycles_allowed(s), "active": len(up.active_cycles(s.db)),
                    "flow": up.continuous_status(s), "hotfix": bugs.hotfix_on(s.db)},
        "laptops": {n: s.workers.policy(n) for n in laptops} if s.workers else {},
        "mega_daily": int(s.db.get_setting("mega_daily") or 8),
        "mode": s.security.mode.value, "model_mode": s.router.mode.value,
        "name": persona.name(s.db),
        "work": s.parallel.status() if getattr(s, "parallel", None) else None,
        "auto_approve": {"mode": approvals.auto_mode(s.db),
                         "modes": [{"id": k, "name": v[0], "about": v[1]} for k, v in approvals.AUTO_MODES.items()]},
        "kaggle_llm": s.kaggle_llm.summary() if getattr(s, "kaggle_llm", None) else None,
        "local_model": {"on": s.router.local_on(), "models": [m.id for m in s.router.models if m.local and not m.hub]},
    }


# --- the app --------------------------------------------------------------------------------------------------
class WebApp:
    def __init__(self, s):
        self.s = s
        self.db = s.db
        init(self.db)
        self.secret = self._secret()
        self.fails: dict[str, list[float]] = {}

    def _secret(self) -> bytes:
        sec = self.db.get_setting("web_secret")
        if not sec:
            sec = secrets.token_hex(32)
            self.db.set_setting("web_secret", sec)
        # a new password logs every session out
        return hashlib.sha256((sec + "|" + self.s.settings.web_password).encode()).digest()

    # ---- auth ----
    def _sign(self, exp: int) -> str:
        return f"{exp}.{hmac.new(self.secret, str(exp).encode(), hashlib.sha256).hexdigest()}"

    def authed(self, request: web.Request) -> bool:
        raw = request.cookies.get(COOKIE, "")
        exp, _, _sig = raw.partition(".")
        if not exp.isdigit() or int(exp) < time.time():
            return False
        return hmac.compare_digest(raw, self._sign(int(exp)))

    def _desk_sign(self, exp: int) -> str:
        return f"{exp}.{hmac.new(self.secret, f'desk|{exp}'.encode(), hashlib.sha256).hexdigest()}"

    def desk_ok(self, request: web.Request) -> bool:
        """Desktops open over Tailscale, or over the domain in a browser unlocked by a code sent to Telegram."""
        from . import desktops as dk
        if dk.from_tailnet(request.remote):
            return True
        raw = request.cookies.get(DESK_COOKIE, "")
        exp, _, _sig = raw.partition(".")
        return exp.isdigit() and int(exp) >= time.time() and hmac.compare_digest(raw, self._desk_sign(int(exp)))

    async def _tell_owner(self, text: str) -> bool:
        owners = list(getattr(self.s.settings, "owner_telegram_ids", []) or [])
        if not owners or self.s.bot is None:
            return False
        await self.s.bot.send_message(owners[0], text)
        return True

    def _locked(self, ip: str) -> bool:
        now = time.time()
        self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < LOCK_S]
        return len(self.fails[ip]) >= LOCK_AFTER

    async def login(self, request: web.Request):
        ip = client_ip(request)
        if self._locked(ip):
            return web.json_response({"error": "Слишком много попыток. Подождите 10 минут."}, status=429)
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            data = {}
        given = str(data.get("password") or "")
        if not hmac.compare_digest(given.encode(), self.s.settings.web_password.encode()):
            self.fails.setdefault(ip, []).append(time.time())
            log.warning("web: wrong password from %s", ip)
            await asyncio.sleep(1)
            return web.json_response({"error": "Неверный пароль"}, status=401)
        self.fails.pop(ip, None)
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, self._sign(int(time.time() + SESSION_S)), max_age=SESSION_S, httponly=True,
                        samesite="Strict", secure=is_https(request), path="/")
        self.db.audit(f"web:{ip}", "web_login", "ADMIN", None, "ok")
        return resp

    async def logout(self, _request: web.Request):
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    @web.middleware
    async def guard(self, request: web.Request, handler):
        path = request.path
        if not path.startswith("/api/") or path == "/api/login":
            return await handler(request)
        if not self.authed(request):
            return web.json_response({"error": "login"}, status=401)
        if request.method not in ("GET", "HEAD") and request.headers.get("X-Bruce") != "1":
            return web.json_response({"error": "csrf"}, status=403)
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as e:
            log.exception("web api %s failed", path)
            return web.json_response({"error": f"{type(e).__name__}: {monitor.mask(str(e))[:300]}"}, status=500)

    # ---- static ----
    async def service_worker(self, _request: web.Request):
        return web.FileResponse(UI_DIR / "sw.js", headers={"Content-Type": "application/javascript",
                                                           "Cache-Control": "no-cache"})

    async def index(self, _request: web.Request):
        return web.Response(text=index_html(), content_type="text/html", headers={"Cache-Control": "no-cache"})

    # ---- conversations ----
    async def home(self, _request: web.Request):
        return web.json_response(home_view(self.s))

    async def files(self, request: web.Request):
        return web.json_response({"files": files_view(self.s, request.query.get("type", ""),
                                                      request.query.get("q", "")[:100])})

    async def me(self, _request: web.Request):
        return web.json_response({"ok": True, "name": persona.name(self.db), "commands": all_commands()})

    async def convs(self, request: web.Request):
        q = request.query.get("q", "").strip()[:200].replace("%", "").replace("_", "")
        where, params = "", ()
        if q:  # search: the title or any message of the chat
            where = ("WHERE c.title LIKE ? OR EXISTS(SELECT 1 FROM web_messages m WHERE m.conv_id=c.id AND m.text LIKE ?)")
            params = (f"%{q}%", f"%{q}%")
        rows = self.db.all("SELECT c.*, (SELECT text FROM web_messages m WHERE m.conv_id=c.id ORDER BY id DESC "
                           f"LIMIT 1) AS last FROM web_convs c {where} ORDER BY updated_at DESC LIMIT 200", params)
        return web.json_response(rows)

    def _new_conv(self, title: str) -> int:
        now = time.time()
        return self.db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES(?,?,?)",
                               (title[:80] or "Новый чат", now, now)).lastrowid

    async def conv_create(self, request: web.Request):
        data = await _json(request)
        cid = self._new_conv(str(data.get("title") or "Новый чат"))
        return web.json_response({"id": cid})

    def _conv(self, request: web.Request) -> dict[str, Any]:
        cid = int(request.match_info["cid"])
        row = self.db.one("SELECT * FROM web_convs WHERE id=?", (cid,))
        if not row:
            raise web.HTTPNotFound(text="no such conversation")
        return row

    async def conv_patch(self, request: web.Request):
        c = self._conv(request)
        data = await _json(request)
        if data.get("title"):
            self.db.execute("UPDATE web_convs SET title=? WHERE id=?", (str(data["title"])[:80], c["id"]))
        return web.json_response({"ok": True})

    async def conv_delete(self, request: web.Request):
        c = self._conv(request)
        self.db.execute("DELETE FROM web_messages WHERE conv_id=?", (c["id"],))
        self.db.execute("DELETE FROM web_convs WHERE id=?", (c["id"],))
        return web.json_response({"ok": True})

    async def messages(self, request: web.Request):
        c = self._conv(request)
        rows = self.db.all("SELECT * FROM web_messages WHERE conv_id=? ORDER BY id DESC LIMIT 300", (c["id"],))[::-1]
        tids = {r["task_id"] for r in rows if r["task_id"]}
        tasks = {}
        for tid in tids:
            t = self.s.tasks.get(tid)
            if t:
                tasks[tid] = task_view(self.s, t)
        for r in rows:
            r["files"] = json.loads(r["files"] or "[]")
        return web.json_response({"conv": c, "messages": rows, "tasks": tasks})

    def _say(self, cid: int, role: str, text: str, task_id: int | None = None, files: list[str] | None = None) -> int:
        now = time.time()
        self.db.execute("UPDATE web_convs SET updated_at=? WHERE id=?", (now, cid))
        return self.db.execute("INSERT INTO web_messages(conv_id, role, text, task_id, files, at) VALUES(?,?,?,?,?,?)",
                               (cid, role, text, task_id, json.dumps(files or []), now)).lastrowid

    async def send(self, request: web.Request):
        c = self._conv(request)
        data = await _json(request)
        text = str(data.get("text") or "").strip()
        files = [f for f in (data.get("files") or []) if isinstance(f, str) and _inside(self.s, f)]
        if not text and not files:
            raise web.HTTPBadRequest(text="empty")
        from . import host
        key = host.parse_env(text) if text else None
        if key:  # the owner's key: never stored as written — only its name, the value goes to .env after «Да»
            self._say(c["id"], "user", f"🔑 {key[0]}=•••")
            reply = host.start_setenv(self.s, chat_of(c["id"]), *key)
            self.db.audit(f"web:{request.remote or '?'}", "setenv", "EXECUTE", key[0], "asked")
            self._say(c["id"], "bruce", reply, task_id=_id_in(reply))
            return web.json_response({"ok": True, "task_id": _id_in(reply)})
        self._say(c["id"], "user", text or "(файлы)", files=files)
        if c["title"] == "Новый чат" and text:
            self.db.execute("UPDATE web_convs SET title=? WHERE id=?", (re.sub(r"\s+", " ", text)[:60], c["id"]))
        if not text:
            self._say(c["id"], "bruce", f"📎 Файлов в монтажной корзине чата: {len(self._bin(c['id']))}. "
                                         "Напишите /edit что сделать — смонтирую.")
            return web.json_response({"ok": True})
        reply, tid = self.route(c["id"], text, request.remote or "?")
        if reply == TG_ONLY:  # a command only the Telegram bot has: run its handler here, show what it says
            reply, files = await telegram_command(self.s, chat_of(c["id"]), text)
            self._say(c["id"], "bruce", reply, files=files)
            return web.json_response({"ok": True, "task_id": _id_in(reply)})
        self._say(c["id"], "bruce", reply, task_id=tid)
        return web.json_response({"ok": True, "task_id": tid})

    def _bin(self, cid: int) -> list[str]:
        from .editor import bin_files
        return bin_files(self.db, chat_of(cid))

    def route(self, cid: int, text: str, ip: str) -> tuple[str, int | None]:
        return handle_text(self.s, chat_of(cid), text, f"web:{ip}")

    # ---- uploads and files ----
    async def upload(self, request: web.Request):
        from .editor import bin_add
        reader = await request.multipart()
        cid, saved = None, []
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "conv":
                cid = int((await part.text()) or 0)
                continue
            if part.name != "file" or cid is None:
                continue
            if not self.db.one("SELECT id FROM web_convs WHERE id=?", (cid,)):
                raise web.HTTPNotFound(text="no such conversation")
            raw = unquote(part.filename or "file").replace("\\", "/")
            name = re.sub(r"[^\w.\-() ]+", "_", raw.rsplit("/", 1)[-1]).strip(" .")[:120] or "file"
            dest = Path(self.s.settings.data_dir) / "inputs" / "web" / str(cid) / f"{int(time.time())}-{name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with dest.open("wb") as f:
                while chunk := await part.read_chunk(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        f.close()
                        dest.unlink(missing_ok=True)
                        raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=size)
                    f.write(chunk)
            bin_add(self.db, chat_of(cid), str(dest.resolve()))
            saved.append(str(dest.resolve()))
        return web.json_response({"files": saved})

    async def file(self, request: web.Request):
        p = _inside(self.s, request.query.get("path", ""))
        if p is None or not p.is_file():
            raise web.HTTPNotFound()
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        headers = {"Content-Type": ctype, "Cache-Control": "private, max-age=300"}
        if request.query.get("dl"):
            headers["Content-Disposition"] = f'attachment; filename="{p.name}"'
        return web.FileResponse(p, headers=headers)

    # ---- the owner's own look: background and KARA's avatar, kept on the server (data/look), never in git ----
    def _look(self, kind: str) -> Path:
        if kind not in LOOK_KINDS:
            raise web.HTTPNotFound()
        return Path(self.s.settings.data_dir) / "look" / f"{kind}.jpg"

    async def look_info(self, _request: web.Request):
        return web.json_response({k: (int(p.stat().st_mtime) if (p := self._look(k)).is_file() else None)
                                  for k in LOOK_KINDS})

    async def look_get(self, request: web.Request):
        p = self._look(request.match_info["kind"])
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": "image/jpeg", "Cache-Control": "private, max-age=86400"})

    async def look_set(self, request: web.Request):
        data = await _json(request)
        p = self._look(str(data.get("kind") or ""))
        if data.get("clear"):
            p.unlink(missing_ok=True)
            return web.json_response({"ok": True})
        raw = str(data.get("data") or "")
        try:
            body = base64.b64decode(raw.split(",", 1)[-1], validate=True)
        except ValueError:
            raise web.HTTPBadRequest(text="not base64") from None
        if not body.startswith(b"\xff\xd8") or len(body) > LOOK_MAX:
            raise web.HTTPBadRequest(text="нужна картинка JPEG до 4 МБ")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(body)
        tmp.replace(p)
        return web.json_response({"ok": True, "at": int(p.stat().st_mtime)})

    # ---- tasks ----
    async def tasks(self, request: web.Request):
        q = request.query
        where, params = [], []
        if q.get("status"):
            st = [x for x in q["status"].split(",") if x]
            where.append(f"status IN ({','.join('?' * len(st))})")
            params += st
        if q.get("top"):
            where.append("parent_id IS NULL")
        if q.get("q"):
            needle = "%" + q["q"].strip()[:200].replace("%", "").replace("_", "") + "%"
            where.append("(goal LIKE ? OR request LIKE ? OR result LIKE ? OR CAST(id AS TEXT)=?)")
            params += [needle, needle, needle, q["q"].strip().lstrip("#")]
        sql = "SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
        rows = self.db.all(sql, (*params, min(300, int(q.get("limit", 80)))))
        return web.json_response({"tasks": [task_view(self.s, r) for r in rows], "counts": self.s.tasks.counts(),
                                  "running": self.s.executor.active})

    def _task(self, request: web.Request) -> dict[str, Any]:
        t = self.s.tasks.get(int(request.match_info["tid"]))
        if not t:
            raise web.HTTPNotFound(text="no such task")
        return t

    async def task(self, request: web.Request):
        return web.json_response(task_view(self.s, self._task(request), events=True))

    async def task_cancel(self, request: web.Request):
        t = self._task(request)
        ok = self.s.tasks.cancel(t["id"])
        if ok and self.s.workers:
            self.s.workers.cancel_task_jobs(t["id"])
        self.db.audit("web", "task_cancel", "EXECUTE", str(t["id"]), "ok" if ok else "noop")
        return web.json_response({"ok": ok})

    async def task_retry(self, request: web.Request):
        """«Повторить» / «сделай иначе»: the same request again as a new task, with the owner's remark if any."""
        t = self._task(request)
        data = await _json(request)
        note = str(data.get("note") or "").strip()[:2000]
        req = t["request"] + (f"\n\nВ прошлый раз (задача #{t['id']}) вышло не так. Сделай иначе: {note}" if note else "")
        tid = self.s.tasks.create(req, kind=t["kind"], goal=t.get("goal"), priority=t.get("priority") or 2,
                                  department=t.get("department") or "general", chat_id=t.get("chat_id"))
        self.db.audit("web", "task_retry", "EXECUTE", str(t["id"]), f"new #{tid}")
        self.s.executor.wake()
        return web.json_response({"ok": True, "id": tid})

    async def task_hint(self, request: web.Request):
        """«💡 Подсказать»: the owner's remark reaches the next model and agent calls of this task and its steps."""
        from .tasks import add_hint
        t = self._task(request)
        text = str((await _json(request)).get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text="empty hint")
        add_hint(self.db, t["id"], text)
        self.s.tasks._event(t["id"], "progress", f"💡 подсказка владельца: {text[:200]}")
        self.db.audit("web", "task_hint", "EXECUTE", str(t["id"]), text[:200])
        return web.json_response({"ok": True})

    async def task_rate(self, request: web.Request):
        from . import reflect
        t = self._task(request)
        data = await _json(request)
        reflect.rate(self.db, t["id"], bool(data.get("good")), str(data.get("note") or "")[:1000], "web")
        return web.json_response({"ok": True})

    async def client_error(self, request: web.Request):
        """A JavaScript error in the owner's browser: into bug control, like any other error of KARA."""
        from . import bugs
        data = await _json(request)
        msg = str(data.get("message") or "")[:1000]
        where = str(data.get("where") or "")[:300]
        if msg:
            bugs.record(self.db, f"веб-приложение (браузер): {msg}", trace=str(data.get("stack") or "")[:3000],
                        where=f"web/{where}", source="web", kind="code")
        return web.json_response({"ok": True})

    async def task_approve(self, request: web.Request):
        t = self._task(request)
        data = await _json(request)
        key = str(data.get("key") or "")
        q = approvals.decide(self.s.tasks, t["id"], key, bool(data.get("yes")))
        if q:
            self.db.audit("web", "approval_" + ("yes" if data.get("yes") else "no"), "EXECUTE", str(t["id"]), "ok")
            self.s.executor.wake()
            await approvals.clear_everywhere(self.s, t["id"], key)  # gone from Telegram and the web app
        return web.json_response({"ok": q is not None})

    # ---- mega-projects («Проекты», app/mega.py) ----
    async def mega_list(self, _request: web.Request):
        from . import mega
        rows = self.db.all("SELECT id FROM tasks WHERE kind='mega' ORDER BY id DESC LIMIT 30")
        out = []
        for r in rows:
            t = self.s.tasks.get(r["id"])
            child_id = (t.get("checkpoint") or {}).get("child")
            out.append(mega.view(t, self.s.tasks.get(child_id) if child_id else None))
        import datetime as _dt
        used = int(self.db.get_setting(f"mega_rounds:{_dt.date.today().isoformat()}") or 0)
        return web.json_response({"projects": out, "today": used, "daily": int(self.db.get_setting("mega_daily") or 8)})

    async def mega_add(self, request: web.Request):
        data = await _json(request)
        text = str(data.get("text") or "").strip()
        if len(text) < 10:
            return web.json_response({"error": "Опишите проект подробнее (что это, для кого, главные части)."},
                                     status=400)
        if not self.s.security.accepts_new_work():
            return web.json_response({"error": f"Система на паузе ({self.s.security.mode.value})."}, status=409)
        owners = list(self.s.settings.owner_telegram_ids or [])
        # reports go to the owner's Telegram (a project lives for days, longer than any open web chat)
        msg = start_work(self.s, owners[0] if owners else None, "mega", text[:6000], actor="web")
        return web.json_response({"ok": True, "message": msg})

    async def mega_projects(self, _request: web.Request):
        if self.s.projects is None:
            return web.json_response({"error": "Список проектов недоступен"}, status=503)
        return web.json_response({"projects": self.s.projects.list_projects()})

    async def mega_start(self, request: web.Request):
        data = await _json(request)
        project_id = str(data.get("project_id") or "")
        if not project_id.isdecimal():
            return web.json_response({"error": "Укажите корректный project_id"}, status=400)
        if not self.s.security.accepts_new_work():
            return web.json_response({"error": f"Система на паузе ({self.s.security.mode.value})."}, status=409)
        if self.s.projects is None:
            return web.json_response({"error": "Запуск проектов недоступен"}, status=503)
        try:
            started = self.s.projects.start_project(int(project_id))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        if not started:
            return web.json_response({"error": "Project not found"}, status=404)
        self.s.executor.wake()
        return web.json_response({"result": "started"})

    # ---- KARA's requests to the owner («🙋 Просьбы», app/owner_requests.py) ----
    async def requests_list(self, _request: web.Request):
        from . import owner_requests as orq
        return web.json_response({"open": orq.open_requests(self.db), "recent": orq.recent(self.db, 15)})

    async def request_answer(self, request: web.Request):
        from . import owner_requests as orq
        rid = int(request.match_info["rid"])
        data = await _json(request)
        req = orq.get(self.db, rid)
        try:
            text = orq.answer(self.s, rid, data)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        # the audit log names the request, never the value
        self.db.audit("web", "owner_request_" + ("decline" if data.get("decline") else "answer"), "EXECUTE",
                      f"{rid}:{(req or {}).get('kind', '')}", "ok")
        return web.json_response({"ok": True, "message": text})

    async def task_answer(self, request: web.Request):
        t = self._task(request)
        data = await _json(request)
        ok = approvals.provide(self.s.tasks, t["id"], str(data.get("text") or "")) is not None
        return web.json_response({"ok": ok})

    # ---- live feed ----
    async def feed(self, request: web.Request):
        since = int(request.query.get("since", 0) or 0)
        since_call = int(request.query.get("calls", 0) or 0)
        ev = self.db.all("SELECT e.id, e.task_id, e.event, e.detail, e.at, t.kind, t.goal, t.status, t.chat_id "
                         "FROM task_events e JOIN tasks t ON t.id=e.task_id WHERE e.id>? ORDER BY e.id DESC LIMIT 60",
                         (since,))[::-1]
        if not since:
            ev = ev[-30:]
        calls = monitor.calls(self.db, since_id=since_call, limit=30) if since_call >= 0 else []
        last_ev = self.db.one("SELECT MAX(id) AS id FROM task_events")["id"] or 0
        return web.json_response({
            "events": ev, "last_event": last_ev, "calls": calls[::-1],
            "last_call": max([since_call] + [c["id"] for c in calls]),
            "approvals": approvals.pending(self.s.tasks), "running": self.s.executor.active,
            "requests": _open_requests(self.db),
            "counts": self.s.tasks.counts(), "mode": self.s.security.mode.value, "now": time.time(),
            "stability": stability(self.db)})

    # ---- monitoring ----
    async def limits(self, _request: web.Request):
        return web.json_response(limits_view(self.s))

    async def rating(self, _request: web.Request):
        now = time.time()
        models = rating_view(self.s, now)
        return web.json_response({"models": models, "bench_at": self.db.get_setting("bench_last"),
                                  "facts": rating_facts(self.s, now), "trend": rating_trend(self.s, models, now)})

    async def models(self, _request: web.Request):
        r = self.s.router
        health = {h["id"]: h for h in r.health()}
        st = monitor.stats(self.db, 24)
        models = []
        for m in r.models:
            models.append({"id": m.id, "provider": m.provider, "model": m.model, "quality": m.quality,
                           "competencies": m.competencies, "rpm": m.rpm, "rpd": m.rpd, "local": m.local,
                           "trains_on_data": m.trains_on_data, "off": r.off_reason(m),
                           "health": health.get(m.id, {}),
                           "stats": st.get(m.id, {"calls": 0, "failed": 0, "avg_ms": 0, "last": None})})
        known = {m["id"] for m in models}
        brains = {"chatgpt": "ChatGPT (ваша подписка)", "antigravity": "Antigravity (Google)",
                  "claude-code": "Claude Code (ваша подписка)", "codex": "Codex (агент)"}
        extra = [{"id": k, "provider": "subscription", "model": v, "stats": st.get(k), "agent": True}
                 for k, v in brains.items() if st.get(k)]
        extra += [{"id": k, "provider": "?", "model": k, "stats": v} for k, v in st.items()
                  if k not in known and k not in brains and k != "—"]
        usage = r.usage_summary(24)
        return web.json_response({"models": models, "agents": extra, "usage": usage, "mode": r.mode.value,
                                  "intelligence": r.intelligence_mode().value, "settings": settings_view(self.s)})

    async def live(self, _request: web.Request):
        return web.json_response(live_view(self.s))

    async def calls(self, request: web.Request):
        q = request.query
        rows = monitor.calls(self.db, since_id=int(q.get("since", 0) or 0),
                             before_id=int(q["before"]) if q.get("before") else None, model=q.get("model") or None,
                             task_id=int(q["task"]) if q.get("task") else None, limit=int(q.get("limit", 60)))
        return web.json_response(rows)

    async def call(self, request: web.Request):
        row = monitor.call(self.db, int(request.match_info["id"]))
        if not row:
            raise web.HTTPNotFound()
        return web.json_response(row)

    async def workers(self, _request: web.Request):
        s = self.s
        ws = s.workers.list() if s.workers else []
        for w in ws:
            w["personal"] = s.workers.personal(w)
            w["policy"] = s.workers.policy(w["name"]) if w["personal"] else None
            w.get("info", {}).pop("token", None)
            row = self.db.one("SELECT id FROM remote_jobs WHERE worker=? AND capability='desktop' ORDER BY id DESC "
                              "LIMIT 1", (w["name"],)) if s.workers else None
            shot = s.workers.job_dir(row["id"]) / "shot.png" if row else None
            w["shot"] = str(shot) if shot and shot.exists() else None
            w["shot_at"] = shot.stat().st_mtime if w["shot"] else None
        jobs = self.db.all("SELECT id, task_id, capability, status, worker, progress, error, attempts, created_at, "
                           "updated_at FROM remote_jobs ORDER BY id DESC LIMIT 40") if s.workers else []
        return web.json_response({"workers": ws, "jobs": jobs, "vm": await self._vm_status()})

    async def _vm_status(self) -> dict[str, Any] | None:
        if self.s.vm is None:
            return None
        try:
            st = await asyncio.wait_for(self.s.vm.status(), 8)
            return {"power": st.power, "ip": st.ip, "billing": st.billing}
        except Exception as e:  # noqa: BLE001
            return {"power": "unknown", "error": monitor.mask(str(e))[:200]}

    async def vm_action(self, request: web.Request):
        if self.s.vm is None:
            raise web.HTTPNotFound(text="VM не настроена")
        act = request.match_info["act"]
        if act == "start":
            await self.s.vm.start()
        elif act == "stop":
            await self.s.vm.stop()
        else:
            raise web.HTTPBadRequest()
        self.db.audit("web", f"vm_{act}", "ADMIN", None, "ok")
        return web.json_response({"ok": True})

    # ---- remote desktops («Экраны», app/desktops.py): Guacamole proxied under /desk/; Tailscale, or the domain
    #      with a second key (a one-time code from the owner's Telegram, 12 hours per browser) ----
    async def desktops(self, request: web.Request):
        from . import desktops as dk
        items = dk.machines(self.s.settings)
        ups = await asyncio.gather(*(dk.reachable_cached(d.host, d.port) for d in items))
        power = ""
        if self.s.vm is not None:
            try:
                power = (await asyncio.wait_for(self.s.vm.status(), 8)).power
            except Exception:  # noqa: BLE001 - the list must open even when Azure does not answer
                power = "unknown"
        out = [{**d.public(), "online": up, **({"power": power} if d.vm else {})} for d, up in zip(items, ups)]
        return web.json_response({"desktops": out, "tailnet": dk.from_tailnet(request.remote),
                                  "unlocked": self.desk_ok(request), "gateway": bool(self.s.settings.guac_json_key)})

    async def desktop_unlock(self, request: web.Request):
        """Over the public domain: {} sends a one-time code to the owner's Telegram; {"code"} checks it and gives
        this browser a 12-hour desktop cookie. Five wrong codes burn the code; a new one only after a minute."""
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            data = {}
        ip = client_ip(request)
        now = time.time()
        pending = getattr(self, "_desk_code", None)
        code = re.sub(r"\D", "", str(data.get("code") or ""))
        if not code:
            if pending and now - pending["at"] < 60:
                return web.json_response({"error": "Код уже отправлен, подождите минуту."}, status=429)
            new = f"{secrets.randbelow(10 ** 6):06d}"
            self._desk_code = {"hash": hashlib.sha256(new.encode()).hexdigest(), "at": now, "tries": 0}
            sent = await self._tell_owner(
                f"🔐 Код для экранов машин в веб-приложении: {new}\nДействует 5 минут. Запросил браузер с адреса {ip}."
                "\nЕсли это не вы — никому не сообщайте код и смените WEB_PASSWORD.")
            if not sent:
                self._desk_code = None
                return web.json_response({"error": "Не получилось отправить код в Telegram."}, status=503)
            self.db.audit(f"web:{ip}", "desktop_code", "ADMIN", None, "sent")
            return web.json_response({"sent": True})
        if not pending or now - pending["at"] > DESK_CODE_S:
            return web.json_response({"error": "Код устарел. Запросите новый."}, status=400)
        if not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), pending["hash"]):
            pending["tries"] += 1
            if pending["tries"] >= DESK_CODE_TRIES:
                self._desk_code = None
            self.db.audit(f"web:{ip}", "desktop_code", "ADMIN", None, "wrong")
            await asyncio.sleep(1)
            return web.json_response({"error": "Неверный код."}, status=403)  # not 401: that means «log in again»
        self._desk_code = None
        resp = web.json_response({"ok": True})
        resp.set_cookie(DESK_COOKIE, self._desk_sign(int(now + DESK_S)), max_age=DESK_S, httponly=True,
                        samesite="Strict", secure=is_https(request), path="/")
        self.db.audit(f"web:{ip}", "desktop_code", "ADMIN", None, "ok")
        await self._tell_owner(f"🖱 Экраны машин открыты в браузере с адреса {ip} на 12 часов.")
        return resp

    async def desktop_open(self, request: web.Request):
        from urllib.parse import quote

        from . import desktops as dk
        st = self.s.settings
        d = dk.find(st, request.match_info["did"])
        if d is None:
            raise web.HTTPNotFound(text="нет такой машины")
        if not self.desk_ok(request):
            return web.json_response({"error": "Через домен экраны открываются по коду из Telegram: "
                                      "нажмите «Получить код»."}, status=403)
        if not st.guac_json_key:
            return web.json_response({"error": "Шлюз рабочих столов не включён на сервере."}, status=409)
        if d.missing:
            return web.json_response({"error": "Не хватает настроек: " + ", ".join(d.missing)
                                      + " (задаются через /setenv в Telegram)."}, status=409)
        self.db.audit(f"web:{client_ip(request)}", "desktop_open", "ADMIN", None, d.id)
        return web.json_response({"url": "/desk/#/?data=" + quote(dk.ticket(d, st.guac_json_key), safe="")})

    _HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
            "transfer-encoding", "upgrade", "host", "cookie", "authorization", "content-length"}

    def _desk_http(self):
        import aiohttp
        if getattr(self, "_desk_sess", None) is None or self._desk_sess.closed:
            self._desk_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
                                                    auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar())
        return self._desk_sess

    async def desk(self, request: web.Request):
        """Reverse proxy to Guacamole (HTTP and its WebSocket tunnel), for the logged-in owner over Tailscale or in
        a browser unlocked with a Telegram code."""
        if not self.authed(request) or not self.desk_ok(request):
            return web.Response(status=403, text="KARA: войдите в веб-приложение и откройте экраны кодом из Telegram")
        st = self.s.settings
        if not st.guac_json_key:
            raise web.HTTPNotFound(text="шлюз рабочих столов не включён")
        base = st.guac_url.rstrip("/")
        target = base + request.rel_url.path_qs
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self._desk_ws(request, "ws" + target[4:] if target.startswith("http") else target)
        headers = {k: v for k, v in request.headers.items() if k.lower() not in self._HOP}
        body = await request.read()
        try:
            return await self._desk_pass(request, target, base, headers, body)
        except __import__("aiohttp").ClientConnectorError as e:  # the gateway is down or restarting
            log.warning("desk: %s", e)
            return web.Response(status=502, content_type="text/html", text=(
                "<body style='font:16px sans-serif;background:#0b0d12;color:#e8eaf1;display:grid;place-items:center;"
                "height:100vh;margin:0'><p>Шлюз рабочих столов не отвечает. Попробуйте через минуту.</p></body>"))

    async def _desk_pass(self, request: web.Request, target: str, base: str, headers: dict, body: bytes):
        async with self._desk_http().request(request.method, target, headers=headers, data=body or None,
                                             allow_redirects=False) as r:
            out = {k: v for k, v in r.headers.items()
                   if k.lower() not in self._HOP | {"set-cookie", "x-frame-options", "location"}}
            if "Location" in r.headers:
                out["Location"] = r.headers["Location"].replace(base, "", 1)
            resp = web.StreamResponse(status=r.status, headers=out)
            await resp.prepare(request)
            async for chunk in r.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp

    async def _desk_ws(self, request: web.Request, target: str):
        import aiohttp
        proto = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
        server = web.WebSocketResponse(protocols=proto, max_msg_size=0, autoping=True)
        await server.prepare(request)
        try:
            async with self._desk_http().ws_connect(target, protocols=proto, max_msg_size=0) as client:
                async def pump(src, dst):
                    async for msg in src:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await dst.send_str(msg.data)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await dst.send_bytes(msg.data)
                        else:
                            break
                tasks = [asyncio.create_task(pump(server, client)), asyncio.create_task(pump(client, server))]
                _done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
        except aiohttp.ClientError as e:
            log.warning("desk ws: %s", e)
        await server.close()
        return server

    async def system(self, _request: web.Request):
        from . import self_update as su
        from . import upgrade as up
        from .health import snapshot
        d = su.update_dir(self.s.settings.data_dir)
        return web.json_response({
            "health": snapshot(self.s), "version": su.version(d), "update": su.read_result(d),
            "upgrade": {"journal": up.journal(self.db)[-20:][::-1], "ideas": up.ideas(self.db),
                        "canary": self.db.get_setting("upgrade_canary"),
                        "agent_line": up.agent_line(self.db, _agents(self.s))},
            "approvals": approvals.pending(self.s.tasks), "settings": settings_view(self.s)})

    async def api_settings(self, _request: web.Request):
        try:
            from . import self_update as su
            data = settings_view(self.s)
            data["version"] = su.version(su.update_dir(self.s.settings.data_dir))
            data["status"] = self.s.modes.mode.value
            data["owner_display_name"] = self.s.settings.owner_display_name
            return web.json_response(data)
        except Exception:
            log.exception("web settings failed")
            return web.json_response({"error": "Не удалось загрузить настройки"}, status=500)

    async def api_tts_errors(self, _request: web.Request):
        return web.json_response(tts_errors.get_stats())

    async def settings_set(self, request: web.Request):
        """One change at a time: {"key": ..., "value": ...}."""
        from . import self_update as su
        from . import upgrade as up
        from .claude_reserve import ClaudeMode
        s = self.s
        data = await _json(request)
        key, val = str(data.get("key") or ""), data.get("value")
        if key == "claude_mode" and val in ClaudeMode.__members__:
            s.claude.set_mode(ClaudeMode(val))
        elif key in ("agy_on", "gpt_on", "copilot_on") and isinstance(val, bool):
            a = {"agy_on": s.antigravity, "gpt_on": s.codex, "copilot_on": s.copilot}[key]
            if a is not None:
                a.set_on(val)
        elif key == "brain_gpt" and isinstance(val, bool):
            s.db.set_setting("brain", "gpt" if val else "free")
        elif key == "agy_brain" and isinstance(val, bool):
            s.db.set_setting("agy_brain", val)
            if val:
                s.db.set_setting("agy_brain_cooldown_until", 0)
        elif key == "upgrade_enabled" and isinstance(val, bool):
            up.set_enabled(s.db, su.update_dir(s.settings.data_dir), val)
        elif key == "agents_secrets" and isinstance(val, bool):
            from . import host
            host.set_secrets(s.db, val)
        elif key == "upgrade_agent_daily" and isinstance(val, (int, float)) and not isinstance(val, bool):
            s.db.set_setting("upgrade_agent_daily", max(0, int(val)))
        elif key == "mega_daily" and isinstance(val, (int, float)) and not isinstance(val, bool):
            s.db.set_setting("mega_daily", max(1, min(48, int(val))))
        elif key == "upgrade_every_h" and isinstance(val, (int, float)):
            s.db.set_setting("upgrade_every_h", max(1.0, float(val)))
        elif key == "upgrade_continuous" and isinstance(val, bool):
            up.set_continuous(s.db, val)
            s.executor.wake()
        elif key == "upgrade_pace" and isinstance(val, str) and val in up.PACES:
            up.set_pace(s.db, val)
            s.executor.wake()
        elif key == "bugfix_hotfix" and isinstance(val, bool):
            from . import bugs
            s.db.set_setting(bugs.HOTFIX_KEY, val)
        elif key == "upgrade_agent" and isinstance(val, str) and up.set_agent_choice(s.db, val):
            pass
        elif key.startswith("laptop:") and val in ("on", "ask", "off") and s.workers:
            s.workers.set_policy(key.split(":", 1)[1], val)
        elif key == "owner_tz" and isinstance(val, str):
            from . import schedule as sc
            if not sc.set_tz(s.db, val):
                raise web.HTTPBadRequest(text="unknown time zone")
        elif key == "assistant_name" and isinstance(val, str):
            persona.set_name(s.db, val)
        elif key == "work_mode" and isinstance(val, str) and val in parallel.MODES:
            parallel.set_mode(s.db, val)
            s.executor.wake()
        elif key in ("parallel_fixed", "parallel_ceiling", "parallel_max") and isinstance(val, (int, float)) \
                and not isinstance(val, bool):
            s.db.set_setting(key, parallel.clamp(int(val), 1 if key == "parallel_fixed" else 2))
            s.executor.wake()
        elif key == "auto_approve" and isinstance(val, str) and val in approvals.AUTO_MODES:
            approvals.set_auto_mode(s.db, val)
            await approvals.approve_waiting(s)  # what already waits in «Монитор» gets its answer now
        elif key == "agent_parallel_max" and isinstance(val, (int, float)) and not isinstance(val, bool):
            s.db.set_setting(key, parallel.clamp(int(val), 1, parallel.AGENT_MAX_TOP))
        elif key == "kaggle_llm_on" and isinstance(val, bool) and getattr(s, "kaggle_llm", None):
            s.kaggle_llm.set_on(val)
        elif key == "local_model_on" and isinstance(val, bool):
            s.db.set_setting("local_model_on", val)
        elif key == "mode" and val in ("FULL_AUTONOMY", "MAINTENANCE"):
            s.security.set_mode(SystemMode(val), "web")
            s.executor.wake()
        else:
            raise web.HTTPBadRequest(text="unknown setting")
        self.db.audit("web", f"set_{key}", "ADMIN", str(val)[:40], "ok")
        return web.json_response(settings_view(s))

    # ---- planner: the plan of improvements and scheduled tasks ----
    async def plan(self, _request: web.Request):
        from . import schedule as sc
        from . import upgrade as up
        s = self.s
        items = up.plan(self.db)
        open_ = up.ideas(self.db) + [i for i in items if i.get("status") == "working"]
        done = sorted((i for i in items if i.get("status") not in ("queued", "working")),
                      key=lambda i: -float(i.get("finished_at") or i.get("at") or 0))[:40]
        cycle = self.db.one("SELECT id, status FROM tasks WHERE kind='upgrade' AND status IN "
                            "('pending','running','waiting') ORDER BY id DESC LIMIT 1")
        zone = sc.tz(self.db)
        rows = []
        for r in sc.all_(self.db):
            r["describe"] = sc.describe(r, zone)
            r["where"] = "веб-чат" if is_web_chat(r["chat_id"]) else "Telegram"
            if r["last_task"]:
                t = self.db.one("SELECT status FROM tasks WHERE id=?", (r["last_task"],))
                r["last_status"] = t["status"] if t else None
            rows.append(r)
        return web.json_response({
            "upgrade": {"enabled": up.enabled(self.db), "every_h": up.every_h(self.db),
                        "next_cycle_at": up.next_cycle_at(self.db), "agent_line": up.agent_line(self.db, _agents(s)),
                        "cycle": cycle, "queue": open_, "history": done},
            "schedules": rows, "tz": zone.key, "now": time.time(), "models": sc.model_choices(s),
            "bugs": self._bugs()})

    def _bugs(self) -> dict[str, Any]:
        from . import bugs
        from .upgrade import enabled as up_enabled
        rows = bugs.all_(self.db, None, 200)
        now = time.time()
        rows.sort(key=lambda b: ({"fixing": 0, "open": 1, "stuck": 2}.get(b["status"], 3),
                                 -bugs.score(b, now) if b["status"] == "open" else -b["last_at"]))
        from . import bug_finder
        fl = bug_finder.last(self.db)
        return {"auto": bugs.auto(self.db), "upgrade_on": up_enabled(self.db),
                "finder": {"enabled": bug_finder.enabled(self.db), "every_h": bug_finder.every_h(self.db),
                           "last": fl, "conv": conv_of(bug_finder.conv_chat(self.db))},
                "counts": bugs.counts(self.db),
                "items": [{**{k: b[k] for k in ("id", "kind", "source", "title", "count", "first_at", "last_at",
                                                 "status", "attempts", "fix_task", "note")},
                           "fixable": bugs.fixable(b), "status_ru": bugs.STATUS_RU.get(b["status"], b["status"]),
                           "kind_ru": bugs.KIND_RU.get(b["kind"], b["kind"]), "tasks": b["tasks"][-5:]}
                          for b in rows[:80]]}

    async def bug_detail(self, request: web.Request):
        from . import bugs
        b = bugs.get(self.db, request.match_info["id"])
        if not b:
            raise web.HTTPNotFound(text="нет такой ошибки")
        return web.json_response({"report": bugs.report(self.db, b["id"], self.s.tasks)})

    async def bug_action(self, request: web.Request):
        from . import bugs
        act = request.match_info["action"]
        if act not in ("fix", "ignore", "reopen"):
            raise web.HTTPNotFound()
        if not bugs.get(self.db, request.match_info["id"]):
            raise web.HTTPNotFound(text="нет такой ошибки")
        msg = bugs.command(self.s, f"{act} {request.match_info['id']}")
        self.s.executor.wake()
        self.db.audit("web", f"bug_{act}", "ADMIN", request.match_info["id"], "ok")
        return web.json_response({"message": msg})

    async def bugs_settings(self, request: web.Request):
        from . import bugs
        d = await _json(request)
        msg = ""
        if "auto" in d:
            self.db.set_setting("bugfix_auto", bool(d["auto"]))
        if d.get("scan"):
            msg = f"Разобрано старых ошибок: {bugs.scan_history(self.db)}"
        if "finder" in d:
            self.db.set_setting("bugfinder_enabled", bool(d["finder"]))
        if d.get("hunt"):
            from . import bug_finder
            msg = ("Bug finder начал обход — отчёт будет в чате «🔎 Bug finder»." if bug_finder.start(
                self.s, bug_finder.MANUAL) else "Bug finder уже идёт.")
        return web.json_response({"message": msg, "bugs": self._bugs()})

    async def plan_add(self, request: web.Request):
        from . import upgrade as up
        d = await _json(request)
        text = str(d.get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text="пусто")
        n = up.add_idea(self.db, text, priority=str(d.get("priority") or "normal"),
                        not_before=float(d["not_before"]) if d.get("not_before") else None)
        self.db.audit("web", "upgrade_idea", "WRITE", str(n), "ok")
        return web.json_response({"n": n})

    async def plan_edit(self, request: web.Request):
        from . import upgrade as up
        d = await _json(request)
        n = request.match_info["n"]
        it = up.item(self.db, n)
        if not it:
            raise web.HTTPNotFound()
        fields = {k: d[k] for k in ("text", "priority") if k in d}
        if "not_before" in d:
            fields["not_before"] = float(d["not_before"]) if d["not_before"] else None
        if d.get("status") in ("queued", "dismissed"):
            if d["status"] == "queued" and it.get("status") == "working":
                raise web.HTTPConflict(text="пункт сейчас в работе")
            fields["status"] = d["status"]
            if d["status"] == "queued":
                fields["task"] = None
        up.update_item(self.db, n, **fields)
        return web.json_response({"ok": True})

    async def plan_reorder(self, request: web.Request):
        from . import upgrade as up
        d = await _json(request)
        up.reorder(self.db, [str(x) for x in (d.get("order") or [])][:200])
        return web.json_response({"ok": True})

    async def plan_now(self, request: web.Request):
        from . import upgrade as up
        n = request.match_info["n"]
        it = up.item(self.db, n)
        if not it or it.get("status") != "queued":
            raise web.HTTPConflict(text="этот пункт не в очереди")
        tid = up.start_cycle(self.s, "пункт плана " + str(n), item_n=int(n))
        if not tid:
            raise web.HTTPConflict(text="цикл самоулучшения уже идёт")
        self.db.audit("web", "upgrade_now", "ADMIN", str(n), "ok")
        return web.json_response({"task_id": tid})

    async def sched_add(self, request: web.Request):
        from . import schedule as sc
        d = await _json(request)
        target = d.get("conv")
        chat = chat_of(int(target)) if target and self.db.one("SELECT id FROM web_convs WHERE id=?", (int(target),)) \
            else (self.s.settings.owner_telegram_ids[0] if self.s.settings.owner_telegram_ids else None)
        try:
            if d.get("phrase"):
                p = sc.parse(str(d["phrase"]), time.time(), sc.tz(self.db))
                text, model = p.pop("text"), sc.resolve_model(self.s, str(d.get("model") or ""))
                sid = sc.create(self.db, text, chat_id=chat, model=model or "", **p)
            else:
                sid = sc.create(self.db, str(d.get("text") or ""), chat_id=chat, repeat=str(d.get("repeat") or "once"),
                                next_at=float(d["next_at"]) if d.get("next_at") else None,
                                every_h=float(d.get("every_h") or 0), days=[int(x) for x in d.get("days") or []],
                                at=str(d.get("at") or ""), title=str(d.get("title") or ""),
                                model=sc.resolve_model(self.s, str(d.get("model") or "")) or "")
        except (ValueError, TypeError) as e:
            return web.json_response({"error": str(e)}, status=400)
        self.db.audit("web", "schedule_add", "WRITE", str(sid), "ok")
        return web.json_response({"id": sid})

    async def sched_edit(self, request: web.Request):
        from . import schedule as sc
        sid = int(request.match_info["id"])
        if not sc.get(self.db, sid):
            raise web.HTTPNotFound()
        d = await _json(request)
        fields = {k: d[k] for k in ("enabled", "title", "text") if k in d}
        if "model" in d:
            model = sc.resolve_model(self.s, str(d["model"] or ""))
            if model is None:
                raise web.HTTPBadRequest(text="unknown model")
            fields["model"] = model or None
        return web.json_response(sc.update(self.db, sid, **fields))

    async def sched_delete(self, request: web.Request):
        from . import schedule as sc
        return web.json_response({"ok": sc.delete(self.db, int(request.match_info["id"]))})

    async def sched_run(self, request: web.Request):
        from . import schedule as sc
        row = sc.get(self.db, int(request.match_info["id"]))
        if not row:
            raise web.HTTPNotFound()
        reply, tid = sc.run(self.s, row, manual=True)
        if reply == TG_ONLY:
            reply, _ = await telegram_command(self.s, row["chat_id"] or self.s.settings.owner_telegram_ids[0],
                                              row["text"])
            if is_web_chat(row["chat_id"]):
                say_in_chat(self.db, row["chat_id"], reply)
        self.s.executor.wake()
        return web.json_response({"reply": reply, "task_id": tid})

    def routes(self) -> list:
        return [
            web.get("/", self.index), web.get("/app", self.index), web.get("/sw.js", self.service_worker),
            web.static("/static", UI_DIR, show_index=False),
            web.post("/api/login", self.login), web.post("/api/logout", self.logout), web.get("/api/me", self.me),
            web.get("/api/convs", self.convs), web.post("/api/convs", self.conv_create),
            web.patch("/api/convs/{cid}", self.conv_patch), web.delete("/api/convs/{cid}", self.conv_delete),
            web.get("/api/convs/{cid}/messages", self.messages), web.post("/api/convs/{cid}/send", self.send),
            web.post("/api/upload", self.upload), web.get("/api/file", self.file),
            web.get("/api/tasks", self.tasks), web.get("/api/tasks/{tid}", self.task),
            web.post("/api/tasks/{tid}/cancel", self.task_cancel), web.post("/api/tasks/{tid}/approve", self.task_approve),
            web.post("/api/tasks/{tid}/rate", self.task_rate),
            web.post("/api/tasks/{tid}/retry", self.task_retry), web.post("/api/tasks/{tid}/hint", self.task_hint), web.post("/api/client-error", self.client_error),
            web.post("/api/tasks/{tid}/answer", self.task_answer),
            web.get("/api/requests", self.requests_list), web.post("/api/requests/{rid}", self.request_answer),
            web.get("/api/look", self.look_info), web.get("/api/look/{kind}", self.look_get),
            web.post("/api/look", self.look_set),
            web.get("/api/feed", self.feed), web.get("/api/models", self.models), web.get("/api/limits", self.limits), web.get("/api/rating", self.rating), web.get("/api/calls", self.calls),
            web.get("/api/live", self.live), web.get("/api/home", self.home), web.get("/api/files", self.files),
            web.get("/api/calls/{id}", self.call), web.get("/api/workers", self.workers),
            web.post("/api/vm/{act}", self.vm_action), web.get("/api/system", self.system),
            web.get("/api/desktops", self.desktops), web.post("/api/desktops/{did}/open", self.desktop_open),
            web.post("/api/desktops/unlock", self.desktop_unlock),
            web.route("*", "/desk{tail:(/.*)?}", self.desk),
            web.get("/api/settings", self.api_settings), web.get("/api/tts_errors", self.api_tts_errors),
            web.post("/api/settings", self.settings_set),
            web.get("/api/mega", self.mega_list), web.post("/api/mega", self.mega_add),
            web.get("/api/mega/projects", self.mega_projects), web.post("/api/mega/start", self.mega_start),
            web.get("/api/plan", self.plan), web.post("/api/plan/items", self.plan_add),
            web.post("/api/plan/items/reorder", self.plan_reorder), web.patch("/api/plan/items/{n}", self.plan_edit),
            web.post("/api/plan/items/{n}/now", self.plan_now), web.post("/api/schedules", self.sched_add),
            web.patch("/api/schedules/{id}", self.sched_edit), web.delete("/api/schedules/{id}", self.sched_delete),
            web.post("/api/schedules/{id}/run", self.sched_run), web.get("/api/bugs/{id}", self.bug_detail),
            web.post("/api/bugs/{id}/{action}", self.bug_action), web.post("/api/bugs", self.bugs_settings),
        ]


TG_ONLY = "\x00telegram-command"


SECRETS_WARNING = (
    "🔓 Агенты теперь видят значения ключей из .env (инструмент env и команды на сервере).\n"
    "⚠️ Всё, что видит модель, уходит её провайдеру (Google, GitHub, OpenAI, Anthropic). Подсунутая веб-страница "
    "или файл может заставить агента отправить ключ наружу. Лучше включать на время и выключить: /agents secrets off.")


def agents_command(s, rest: str, actor: str) -> str:
    """/agents server ask|trust|off — what the coding agents may do on the server itself."""
    from . import host
    parts = rest.lower().split()
    if len(parts) == 2 and parts[0] in ("secrets", "ключи") and parts[1] in ("on", "off", "вкл", "выкл"):
        on = parts[1] in ("on", "вкл")
        host.set_secrets(s.db, on)
        s.db.audit(actor, "agents_secrets_" + ("on" if on else "off"), "EXECUTE", "agents", "ok")
        return (SECRETS_WARNING if on else "🔒 Агенты снова не видят значения ключей (/agents secrets on — разрешить).")
    if len(parts) == 2 and parts[0] in ("server", "сервер") and host.set_mode(s.db, parts[1]):
        s.db.audit(actor, "agents_server_" + parts[1], "EXECUTE", "agents", "ok")
    m = host.mode(s.db)
    inst = "" if host.available(s.settings.data_dir) else (
        "\n⚠️ Служба сервера не установлена: на сервере один раз выполните sudo bash scripts/install_updater.sh")
    return (f"🛠 Агенты на сервере: {m} — {host.MODE_RU[m]}.{inst}\n"
            "Просмотр (логи, диск, статус) — всегда без вопросов (кроме режима off).\n"
            "/agents server ask — спрашивать «Да» · /agents server trust — без вопросов · /agents server off — запретить\n"
            f"Значения ключей агентам: {'ВИДНЫ' if host.secrets_on(s.db) else 'скрыты'} "
            "(/agents secrets on|off). Ключи через инструмент env: имена видны, запись — после «Да».\n"
            "Ещё у агентов: Windows-машина (PowerShell), видеокарта (Python на Kaggle), живой чат с KARA.")


def telegram_commands() -> set[str]:
    """Every slash command the Telegram bot handles (/vm, /task, /memory, /models …)."""
    import inspect

    from . import bot
    return set(re.findall(r'Command\("([a-z_]+)"', inspect.getsource(bot))) | {c for c, _ in bot.BOT_COMMANDS}


async def telegram_command(s, chat: int, text: str) -> tuple[str, list[str]]:
    """Run a Telegram-only command for the web chat through the bot's own handler: its messages (and files)
    are captured instead of being sent to Telegram, so the web app has every command the bot has."""
    import datetime as _dt

    from aiogram import Bot
    from aiogram.types import Chat, Message, Update, User

    from .bot import build_dispatcher
    owner = s.settings.owner_telegram_ids[0]
    out: list[str] = []
    files: list[str] = []

    class CaptureBot(Bot):
        async def __call__(self, method, request_timeout=None):  # noqa: ANN001
            name = type(method).__name__
            said = getattr(method, "text", None) or getattr(method, "caption", None)
            if said and name not in ("AnswerCallbackQuery",):
                out.append(str(said))
            for attr in ("photo", "document", "video", "audio", "animation"):
                p = getattr(getattr(method, attr, None), "path", None)
                if p and _inside(s, str(p)):
                    files.append(str(p))
            if name.startswith(("Send", "Edit")):
                return Message(message_id=len(out) + 1, date=_dt.datetime.now(), text=said,
                               chat=Chat(id=chat, type="private"))
            return True
    token = s.settings.telegram_bot_token or "1:web"
    bot = CaptureBot(token)
    try:
        dp = build_dispatcher(s)
        msg = Message(message_id=1, date=_dt.datetime.now(), text=text, chat=Chat(id=chat, type="private"),
                      from_user=User(id=owner, is_bot=False, first_name="Owner"))
        await dp.feed_update(bot, Update(update_id=int(time.time()), message=msg))
    except Exception as e:  # noqa: BLE001
        log.exception("telegram command %s in the web chat failed", text.split()[0])
        out.append(f"Команда не выполнилась: {type(e).__name__}: {e}")
    finally:
        await bot.session.close()
    reply = "\n\n".join(re.sub(r"<[^>]+>", "", html.unescape(t)) if "<" in t else t for t in out)
    return (reply or "Готово."), files


def handle_text(s, chat: int, text: str, actor: str) -> tuple[str, int | None]:
    """A message as the Telegram bot would take it (web chat, scheduled task). Returns (reply, task id)."""
    from .bot import HELP, parse_priority
    if text.startswith("/"):
        word, _, rest = text[1:].partition(" ")
        word, rest = word.lower().split("@")[0], rest.strip()
        res = service_command(s, chat, word, rest, actor)
        if res is not None:
            return res
        if word not in SLASH:
            return (TG_ONLY, None) if word in telegram_commands() else (re.sub(r"<[^>]+>", "", HELP), None)
        kind, text = SLASH[word], rest
        if not text:
            return ("Напишите, что сделать, после команды. Например: /" + word + " …", None)
    else:
        kind = None
    if not s.security.accepts_new_work():
        return (f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.", None)
    prio, text = parse_priority(text)
    if kind is None:
        kind, text = classify(text)
        if kind == "chat":
            kind = quick_intent(text) or "chat"
        if kind == "chat" and parallel.wants_split(s.db, text):
            kind = "plan"  # «максимум»: a complex request is split into parts that run at once on different models
    if kind == "remote":
        tid = s.tasks.create(text, kind="remote", goal=f"PowerShell: {text[:120]}", chat_id=chat)
        s.db.audit(actor, "remote_command", "EXECUTE", str(tid), "ok")
        s.executor.wake()
        return (f"🕓 #{tid}: выполню на Windows-машине (если выключена — включу).", tid)
    if kind in START_KINDS:
        before = s.db.one("SELECT COALESCE(MAX(id), 0) AS id FROM tasks")["id"]
        reply = start_work(s, chat, kind, text, prio, actor=actor)
        s.executor.wake()
        row = s.db.one("SELECT MIN(id) AS id FROM tasks WHERE id>? AND chat_id=?", (before, chat))
        return reply, (row["id"] if row and row["id"] else _id_in(reply))
    tid = s.tasks.create(text, kind=kind, priority=prio, chat_id=chat, dedupe=True)
    s.db.audit(actor, "task_create", "WRITE", str(tid), "ok")
    s.executor.wake()
    if kind == "chat":
        return ("", tid)  # the answer itself appears in place of this message
    return (f"🕓 Задача #{tid} ({PRIORITY_NAMES[prio]}) принята." + (" Сначала составлю план." if kind == "plan"
                                                                    else ""), tid)


def service_command(s, chat: int, word: str, rest: str, actor: str) -> tuple[str, int | None] | None:
    """Service commands (web chat, scheduled tasks); None = not one of them (a work command or unknown)."""
    from . import self_update as su
    from . import upgrade as up
    d = su.update_dir(s.settings.data_dir)
    if word == "help":
        return None
    if word in ("bugs", "ошибки"):
        from . import bugs
        return bugs.command(s, rest, chat=chat), None
    if word == "bench":
        from . import bench

        async def tell_b(text: str) -> None:
            say_in_chat(s.db, chat, text)
        return ("📏 Bench запущен, итог придёт сюда." if bench.start(s, tell_b) else "📏 Bench уже идёт.", None)
    if word in ("report", "отчёт", "отчет"):
        from . import digest
        return digest.build(s)[:4000], None
    if word == "selftest":
        from . import selftest

        async def tell(text: str) -> None:
            say_in_chat(s.db, chat, text)
        return ("🩺 Проверяю себя, отчёт придёт сюда." if selftest.start(s, tell) else "🩺 Самопроверка уже идёт.",
                None)
    if word in ("self", "reflect", "rate"):
        from . import reflect
        return reflect.command(s, word, rest, chat, actor), None
    if word in ("schedule", "расписание"):
        from . import schedule
        return schedule.command(s, chat, rest)
    if word == "cancel" and rest.lstrip("#").isdigit():
        tid = int(rest.lstrip("#"))
        ok = s.tasks.cancel(tid)
        if ok and s.workers:
            s.workers.cancel_task_jobs(tid)
        return (f"⏹ #{tid} отменена." if ok else f"#{tid} уже не выполняется.", None)
    if word == "answer":
        parts = rest.split(maxsplit=1)
        if len(parts) == 2 and parts[0].lstrip("#").isdigit():
            tid = int(parts[0].lstrip("#"))
            ok = approvals.provide(s.tasks, tid, parts[1]) is not None
            return (f"Передал задаче #{tid}." if ok else f"Задача #{tid} сейчас ничего не спрашивает.", None)
        return ("Формат: /answer ID текст", None)
    if word == "bin":
        from .editor import bin_clear, bin_files
        if rest.lower() in ("clear", "очисти", "очистить"):
            bin_clear(s.db, chat)
            return ("🗑 Монтажная корзина очищена.", None)
        files = bin_files(s.db, chat)
        return (("🎞 В корзине:\n" + "\n".join(f"• {Path(f).name}" for f in files)) if files
                else "Корзина пуста: прикрепите видео, фото или музыку (скрепка).", None)
    if word in ("stop", "resume"):
        s.security.set_mode(SystemMode.MAINTENANCE if word == "stop" else SystemMode.FULL_AUTONOMY, actor)
        s.executor.wake()
        return ("⏸ Новые задачи не берутся." if word == "stop" else "▶️ Система работает.", None)
    if word == "update":
        if not su.installed(d):
            return (su.INSTALL_HELP, None)
        ok = su.request(d, s.settings.owner_telegram_ids[0] if s.settings.owner_telegram_ids else 0)
        if ok and is_web_chat(chat):
            s.db.set_setting("update_reply_chat", chat)  # main.update_watch answers here too
        s.db.audit(actor, "update", "ADMIN", None, "requested")
        return ("🔄 Проверяю обновления. Результат пришлю сюда, в «Уведомления» и в Telegram (KARA может "
                "перезапуститься на пару минут)." if ok else "Обновление уже идёт.", None)
    if word == "upgrade":
        w, r = (rest.split(None, 1) + ["", ""])[:2]  # a new line after "now" separates too
        w = w.lower()
        if w in ("on", "off"):
            up.set_enabled(s.db, d, w == "on")
            s.db.audit(actor, f"upgrade_{w}", "ADMIN", None, "ok")
        elif w == "now" and r.strip() and not r.strip().isdigit():
            # «/upgrade now сделай X»: the owner's own task — a plan item the cycle must do, not a hint
            reply = up.improve_from_text(s, chat, r.strip())
            return (reply, _id_in(reply))
        elif w == "now":
            tid = up.start_cycle(s, r or "внеплановое самоулучшение", asked=bool(r), chat_id=chat)
            return ((f"🧬 #{tid}: начинаю цикл самоулучшения." if tid else "Цикл уже идёт."), tid)
        elif w == "idea" and r:
            return (f"💡 Идея {up.add_idea(s.db, r)} в очереди.", None)
        elif w == "agent" and r:
            if not up.set_agent_choice(s.db, r.lower()):
                return ("Использование: /upgrade agent auto|claude|agy|copilot|gpt|free", None)
        elif w == "every" and r.replace(".", "", 1).isdigit():
            s.db.set_setting("upgrade_every_h", max(1.0, float(r)))
        elif w == "budget" and r.strip().isdigit():
            s.db.set_setting("upgrade_agent_daily", int(r.strip()))
        return (up.status_text(s.db, d, _agents(s)), None)
    if word == "laptop":
        names = list(settings_view(s)["laptops"]) or ["laptop"]
        if rest in ("on", "ask", "off"):
            for n in names:
                s.workers.set_policy(n, rest)
        return (f"💻 Ноутбук: {rest or ', '.join(f'{n}: {s.workers.policy(n)}' for n in names)}", None)
    if word == "workers" and rest.split()[:1] == ["add"]:
        from . import enroll
        s.db.audit(actor, "worker_enroll", "ADMIN", rest, "issued")
        return enroll.command(s, rest), None
    if word in ("agents", "агенты"):
        return agents_command(s, rest, actor), None
    if word in ("claude", "agy", "gpt", "copilot"):
        a = {"claude": s.claude_agent, "agy": s.antigravity, "gpt": s.codex, "copilot": s.copilot}[word]
        if a is None:
            return ("Этот агент не настроен.", None)
        if rest in ("on", "off"):
            a.set_on(rest == "on")
            s.db.audit(actor, f"{word}_{rest}", "EXECUTE", word, "ok")
        st = "включён" if a.is_on() else "выключен"
        return (f"{word}: {st}" + (f" · {s.claude.status()}" if word == "claude" else "")
                + ("" if a.available() else " (не установлен на сервере)"), None)
    if word == "recut":
        parts = rest.split(maxsplit=1)
        base = s.tasks.get(int(parts[0].lstrip("#"))) if parts and parts[0].lstrip("#").isdigit() else None
        if len(parts) < 2 or not base or base["kind"] != "edit":
            return ("Формат: /recut ID что поменять (ID — задача монтажа)", None)
        tid = s.tasks.create(parts[1], kind="edit", goal=f"Перемонтаж #{base['id']}: {parts[1][:120]}", chat_id=chat)
        s.tasks.checkpoint(tid, {"base": base["id"]})
        s.executor.wake()
        return (f"🕓 #{tid}: перемонтирую.", tid)
    if word == "trailer":
        parts = rest.split(maxsplit=1)
        game = s.tasks.get(int(parts[0].lstrip("#"))) if parts and parts[0].lstrip("#").isdigit() else None
        if not game or game["kind"] != "unity" or game["status"] != "completed":
            return ("Формат: /trailer ID готовой Unity-игры [пожелания]", None)
        tid = s.remote.start_trailer({"chat_id": chat}, game["id"], parts[1] if len(parts) > 1 else "")
        s.executor.wake()
        return (f"🕓 #{tid}: запишу геймплей и смонтирую трейлер.", tid)
    return None


def _from_proxy(request: web.Request) -> bool:
    """The request came through the HTTPS proxy of the public domain (Caddy in the same Docker network)."""
    import ipaddress
    try:
        addr = ipaddress.ip_address(request.remote or "")
    except ValueError:
        return False
    return addr.is_private and not str(addr).startswith("100.")  # a Tailscale device is a client, not the proxy


def client_ip(request: web.Request) -> str:
    """The real visitor behind the domain's proxy (the address Caddy itself appended), else the peer. Used for the
    password lockout: without it, everyone on the internet would share the proxy's address and lock each other."""
    if _from_proxy(request):
        xff = request.headers.get("X-Forwarded-For", "")
        last = xff.split(",")[-1].strip() if xff else ""
        if last:
            return last
    return request.remote or "?"


def is_https(request: web.Request) -> bool:
    return request.secure or (_from_proxy(request) and request.headers.get("X-Forwarded-Proto") == "https")


def _open_requests(db) -> int:
    from . import owner_requests as orq
    try:
        return len(orq.open_requests(db))
    except Exception:  # noqa: BLE001 — the live feed must not break over this counter
        return 0


async def _json(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception as e:
        raise web.HTTPBadRequest(text="json expected") from e
    return data if isinstance(data, dict) else {}


def _id_in(text: str) -> int | None:
    m = re.search(r"#(\d+)", text or "")
    return int(m.group(1)) if m else None


def make_app(s) -> web.Application:
    app = WebApp(s)
    wa = web.Application(middlewares=[app.guard], client_max_size=MAX_UPLOAD)
    wa.add_routes(app.routes())
    wa[WEB_KEY] = app
    return wa


def live_view(s, now: float | None = None) -> dict:
    """The «Работа» view: every model and agent — busy right now (with its task, stage, the request it got, its
    output as it streams and its reasoning) or idle (with what it did last) — and the tasks in progress."""
    now = now or time.time()
    db = s.db
    running = monitor.live(now)
    goals: dict[int, dict] = {}

    def task_of(tid):
        if not tid:
            return None
        if tid not in goals:
            t = s.tasks.get(tid)
            if t is None:
                goals[tid] = None
            else:
                root = t
                while root.get("parent_id"):
                    parent = s.tasks.get(root["parent_id"])
                    if parent is None:
                        break
                    root = parent
                cp = t.get("checkpoint") or {}
                goals[tid] = {"id": tid, "kind": t["kind"], "goal": t.get("goal") or t["request"][:200],
                              "status": t["status"], "stage": cp.get("stage") or "",
                              "root": {"id": root["id"], "goal": root.get("goal") or root["request"][:200]}
                              if root is not t else None}
        return goals[tid]
    busy = []
    for e in running:
        busy.append({**e, "task": task_of(e.get("task_id"))})
    monitor._init(db)
    last = db.all("SELECT m.model, m.source, m.at, m.task_id, m.ok, substr(m.output, 1, 300) AS output, "
                  "substr(m.thinking, 1, 300) AS thinking, m.latency_ms FROM model_calls m "
                  "JOIN (SELECT model, MAX(id) AS id FROM model_calls WHERE model<>'—' GROUP BY model) x ON x.id=m.id")
    stats = monitor.stats(db)
    busy_models = {e["model"] for e in running}
    roster = []
    for r in sorted(last, key=lambda r: -r["at"]):
        roster.append({"model": r["model"], "source": r["source"], "busy": r["model"] in busy_models,
                       "last_at": r["at"], "last_ok": bool(r["ok"]), "last_output": r["output"],
                       "last_thinking": r["thinking"], "last_task": task_of(r["task_id"]),
                       "stats": stats.get(r["model"], {"calls": 0, "failed": 0, "avg_ms": 0})})
    tasks = []
    for t in db.all("SELECT id FROM tasks WHERE status IN ('running','waiting') ORDER BY id DESC LIMIT 20"):
        info = task_of(t["id"])
        ev = db.one("SELECT event, detail, at FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1", (t["id"],))
        if info:
            tasks.append({**info, "last_event": dict(ev) if ev else None})
    return {"now": now, "busy": busy, "roster": roster, "tasks": tasks}
