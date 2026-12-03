"""Scheduled tasks: "every morning at 9 collect the AI news", "on Friday at 18:00 make the weekly video",
"in 2 hours remind me …", "every 6 hours check the site".

A schedule holds the text of a request, exactly as the owner would type it (a plain request or a command such as
/web …, /deep …, /upgrade now), when it runs next and how it repeats:
  once            — one run at next_at;
  hours  every_h  — every N hours;
  days   days, at — on the chosen weekdays (0 = Monday) at HH:MM in the owner's time zone (daily = all seven,
                    weekdays = 0-4, weekly = one day).
The watcher (main.schedule_watch) checks every 20 s; a due schedule creates its task through the same routing as a
message (web.handle_text), the result comes to Telegram or to the web chat it was made in. A repeat whose previous
task is still running is skipped (no pile-up); a run missed while the server was off happens once on start.
Created in the web app (Планировщик), by /schedule in Telegram and the web chat ("/schedule каждый день 9:00 …").
"""
from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    chat_id INTEGER,
    repeat TEXT NOT NULL DEFAULT 'once',   -- once | hours | days
    every_h REAL NOT NULL DEFAULT 0,
    days TEXT NOT NULL DEFAULT '',          -- "0,1,2,3,4" for repeat=days
    at TEXT NOT NULL DEFAULT '',            -- "09:00" for repeat=days
    next_at REAL,
    enabled INTEGER NOT NULL DEFAULT 1,
    runs INTEGER NOT NULL DEFAULT 0,
    last_task INTEGER,
    last_at REAL,
    last_note TEXT,
    model TEXT,                             -- the AI chosen in advance (manager.pin_of); empty = automatic
    created_at REAL NOT NULL
);
"""
MODEL_ALIASES = {"claude": "claude-code", "gpt": "chatgpt", "chatgpt": "chatgpt", "codex": "codex",
                 "agy": "antigravity", "google": "antigravity", "gemini": "antigravity", "copilot": "copilot", "github": "copilot", "free": "free",
                 "бесплатные": "free", "auto": "", "авто": ""}
ACTIVE = ("pending", "running", "waiting", "paused")
DAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
def init(db) -> None:
    # remembered on the database object itself: an id() of a closed database can be reused by a new one
    if getattr(db, "_schedules_ready", False):
        return
    with db._lock:
        db.conn.executescript(SCHEMA)
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(schedules)")}
        if "model" not in cols:
            db.conn.execute("ALTER TABLE schedules ADD COLUMN model TEXT")
    db._schedules_ready = True


def model_choices(s) -> list[dict[str, str]]:
    """What the owner can choose for a scheduled task: automatic, a subscription, the free models, or one model."""
    out = [{"id": "", "label": "Авто (как обычно)"}]
    if s.claude.available():
        out.append({"id": "claude-code", "label": "Claude Code (ваша подписка)"})
    if s.antigravity is not None and s.antigravity.available():
        out.append({"id": "antigravity", "label": "Antigravity / Gemini (Google)"})
    if getattr(s, "copilot", None) is not None and s.copilot.available():
        out.append({"id": "copilot", "label": "GitHub Copilot (ваша подписка)"})
    if s.codex is not None and s.codex.available():
        out.append({"id": "chatgpt", "label": "ChatGPT (ваша подписка)"})
    out.append({"id": "free", "label": "Только бесплатные модели"})
    out += [{"id": m.id, "label": f"{m.id} · q{m.quality}"} for m in s.router.models]
    return out


def resolve_model(s, name: str) -> str | None:
    """A name from the owner ("claude", "agy", a model id) → a pin; None if unknown."""
    name = (name or "").strip().lower()
    name = MODEL_ALIASES.get(name, name)
    if name == "":
        return ""
    ids = {c["id"].lower(): c["id"] for c in model_choices(s)}
    return ids.get(name) or (name if name in ("claude-code", "antigravity", "copilot", "chatgpt", "free") else None)


def tz(db) -> ZoneInfo:
    try:
        return ZoneInfo(db.get_setting("owner_tz") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def set_tz(db, name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    db.set_setting("owner_tz", name)
    return True


def _hm(at: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", (at or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("время в формате ЧЧ:ММ")
    return int(m.group(1)), int(m.group(2))


def next_time(sch: dict[str, Any], after: float, zone: ZoneInfo) -> float | None:
    """The next moment after `after` this schedule runs (None: a one-time schedule that already ran)."""
    rep = sch["repeat"]
    if rep == "once":
        return None
    if rep == "hours":
        step = max(0.25, float(sch["every_h"] or 1)) * 3600
        nxt = float(sch.get("next_at") or after)
        while nxt <= after:
            nxt += step
        return nxt
    days = {int(d) for d in str(sch["days"]).split(",") if d.strip().isdigit()} or set(range(7))
    h, m = _hm(sch["at"])
    day = dt.datetime.fromtimestamp(after, zone).date()
    for k in range(8):
        d = day + dt.timedelta(days=k)
        cand = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=zone).timestamp()
        if d.weekday() in days and cand > after:
            return cand
    return None


def create(db, text: str, *, chat_id: int | None, repeat: str = "once", next_at: float | None = None,
           every_h: float = 0, days: list[int] | None = None, at: str = "", title: str = "",
           now: float | None = None, model: str = "") -> int:
    init(db)
    now = now or time.time()
    text = text.strip()
    if not text:
        raise ValueError("что сделать — пусто")
    if repeat not in ("once", "hours", "days"):
        raise ValueError("повтор: once | hours | days")
    sch = {"repeat": repeat, "every_h": float(every_h or 0), "days": ",".join(str(d) for d in sorted(set(days or []))
                                                                          if 0 <= int(d) <= 6), "at": at}
    if repeat == "hours" and sch["every_h"] < 0.25:
        raise ValueError("не чаще раза в 15 минут")
    if repeat == "days":
        h, m = _hm(at)
        at = sch["at"] = f"{h:02d}:{m:02d}"
        sch["days"] = sch["days"] or "0,1,2,3,4,5,6"
        first = next_time({**sch, "next_at": None}, now - 1, tz(db))
    elif repeat == "hours":
        first = next_at or now + sch["every_h"] * 3600
    else:
        if not next_at:
            raise ValueError("когда запустить")
        first = next_at
    if first is None:
        raise ValueError("не получилось вычислить время запуска")
    return db.execute(
        "INSERT INTO schedules(title, text, chat_id, repeat, every_h, days, at, next_at, created_at, model) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ((title or re.sub(r"\s+", " ", text))[:120], text[:4000], chat_id, repeat, sch["every_h"], sch["days"], at,
         first, now, model or None)).lastrowid


def get(db, sid: int) -> dict[str, Any] | None:
    init(db)
    return db.one("SELECT * FROM schedules WHERE id=?", (sid,))


def all_(db) -> list[dict[str, Any]]:
    init(db)
    return db.all("SELECT * FROM schedules ORDER BY enabled DESC, COALESCE(next_at, 9e18), id")


def update(db, sid: int, **fields: Any) -> dict[str, Any] | None:
    allowed = {"title", "text", "enabled", "next_at", "model"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return get(db, sid)
    if "enabled" in sets:
        sets["enabled"] = 1 if sets["enabled"] else 0
        row = get(db, sid)
        if row and sets["enabled"] and (row["next_at"] or 0) < time.time():
            nxt = next_time(row, time.time(), tz(db)) if row["repeat"] != "once" else None
            if nxt is None and row["repeat"] == "once":
                sets["enabled"] = 0  # a one-time schedule in the past cannot be switched on
            else:
                sets["next_at"] = nxt
    db.execute(f"UPDATE schedules SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), sid))
    return get(db, sid)


def delete(db, sid: int) -> bool:
    init(db)
    return db.execute("DELETE FROM schedules WHERE id=?", (sid,)).rowcount > 0


def describe(sch: dict[str, Any], zone: ZoneInfo) -> str:
    if sch["repeat"] == "once":
        return "один раз"
    if sch["repeat"] == "hours":
        return f"каждые {sch['every_h']:g} ч"
    days = [int(d) for d in str(sch["days"]).split(",") if d.strip().isdigit()]
    if len(days) == 7:
        when = "каждый день"
    elif days == [0, 1, 2, 3, 4]:
        when = "по будням"
    elif days == [5, 6]:
        when = "по выходным"
    else:
        when = ", ".join(DAYS_RU[d] for d in days)
    return f"{when} в {sch['at']}"


def run(s, sch: dict[str, Any], now: float | None = None, *, manual: bool = False) -> tuple[str, int | None]:
    """Start the schedule's task now and move it to its next time."""
    from .web import handle_text, service_command
    now = now or time.time()
    db = s.db
    nxt = next_time(sch, now, tz(db)) if not manual else sch["next_at"]
    still = None
    if sch.get("last_task"):
        still = db.one("SELECT id FROM tasks WHERE id=? AND status IN (?,?,?,?)", (sch["last_task"], *ACTIVE))
    if still and not manual:
        db.execute("UPDATE schedules SET next_at=?, enabled=?, last_note=? WHERE id=?",
                   (nxt, 1 if nxt else 0, (f"пропущено {time.strftime('%d.%m %H:%M', time.localtime(now))}: "
                                           f"#{sch['last_task']} ещё работает"), sch["id"]))
        return "пропущено", None
    if not s.security.accepts_new_work():
        db.execute("UPDATE schedules SET next_at=?, enabled=?, last_note=? WHERE id=?",
                   (nxt, 1 if nxt else 0, f"пропущено: система на паузе ({s.security.mode.value})", sch["id"]))
        return "пауза", None
    chat = sch["chat_id"] or (s.settings.owner_telegram_ids[0] if s.settings.owner_telegram_ids else None)
    actor = f"schedule:{sch['id']}"
    text = sch["text"]
    reply, tid = None, None
    if text.startswith("/"):
        word, _, rest = text[1:].partition(" ")
        res = service_command(s, chat, word.lower(), rest.strip(), actor)
        if res is not None:
            reply, tid = res
    if reply is None:
        reply, tid = handle_text(s, chat, text, actor)
    if tid:
        s.tasks.note(tid, "schedule", f"по расписанию «{sch['title'][:80]}»"
                     + (f", модель: {sch['model']}" if sch.get("model") else ""))
        if sch.get("model"):
            s.tasks.update_checkpoint(tid, model=sch["model"])  # manager.pin_of: this AI does the task
    db.execute("UPDATE schedules SET next_at=?, enabled=?, runs=runs+1, last_task=?, last_at=?, last_note=? "
               "WHERE id=?", (nxt, 1 if (nxt or manual) and sch["enabled"] else 0, tid, now,
                              "команда бота" if reply.startswith("\x00") else reply[:300],
                              sch["id"]))
    return reply, tid


def tick(s, now: float | None = None) -> list[tuple[dict[str, Any], str, int | None]]:
    init(s.db)
    now = now or time.time()
    out = []
    for sch in s.db.all("SELECT * FROM schedules WHERE enabled=1 AND next_at IS NOT NULL AND next_at<=? "
                        "ORDER BY next_at LIMIT 20", (now,)):
        try:
            reply, tid = run(s, sch, now)
        except Exception as e:  # noqa: BLE001 — one broken schedule must not stop the others
            s.db.execute("UPDATE schedules SET enabled=0, last_note=? WHERE id=?", (f"ошибка: {e}"[:300], sch["id"]))
            reply, tid = f"ошибка: {e}", None
        out.append((sch, reply, tid))
    return out


# --- "/schedule каждый день 9:00 собери новости" ---------------------------------------------------------------
WEEKDAYS = {"понедельник": 0, "пн": 0, "вторник": 1, "вт": 1, "среду": 2, "среда": 2, "ср": 2, "четверг": 3, "чт": 3,
            "пятницу": 4, "пятница": 4, "пт": 4, "субботу": 5, "суббота": 5, "сб": 5, "воскресенье": 6, "вс": 6}
TIME = r"(?:в\s+)?(\d{1,2}[:.]\d{2})"


def parse(text: str, now: float, zone: ZoneInfo) -> dict[str, Any]:
    """Russian phrases → create() arguments. Raises ValueError with a hint."""
    t = text.strip()
    low = t.lower()

    def rest_after(m):
        r = t[m.end():].strip(" ,:—-")
        if not r:
            raise ValueError("после времени напишите, что сделать")
        return r
    if m := re.match(r"кажды[йе]\s+(\d+(?:[.,]\d+)?)\s*(?:ч|час|часа|часов)\b", low):
        return {"repeat": "hours", "every_h": float(m.group(1).replace(",", ".")), "text": rest_after(m)}
    if m := re.match(r"каждый\s+час\b", low):
        return {"repeat": "hours", "every_h": 1, "text": rest_after(m)}
    if m := re.match(r"(каждый\s+день|ежедневно)\s+" + TIME, low):
        return {"repeat": "days", "days": list(range(7)), "at": m.group(2), "text": rest_after(m)}
    if m := re.match(r"(по\s+будням)\s+" + TIME, low):
        return {"repeat": "days", "days": [0, 1, 2, 3, 4], "at": m.group(2), "text": rest_after(m)}
    if m := re.match(r"(по\s+выходным)\s+" + TIME, low):
        return {"repeat": "days", "days": [5, 6], "at": m.group(2), "text": rest_after(m)}
    if (m := re.match(r"кажд(?:ый|ую|ое)\s+(\S+)\s+" + TIME, low)) and m.group(1) in WEEKDAYS:
        return {"repeat": "days", "days": [WEEKDAYS[m.group(1)]], "at": m.group(2), "text": rest_after(m)}
    if m := re.match(r"через\s+(\d+(?:[.,]\d+)?)\s*(мин|минут|минуты|ч|час|часа|часов|дн|день|дня|дней)\b", low):
        n = float(m.group(1).replace(",", "."))
        unit = 60 if m.group(2).startswith("мин") else 86400 if m.group(2).startswith("д") else 3600
        return {"repeat": "once", "next_at": now + n * unit, "text": rest_after(m)}
    if m := re.match(r"(сегодня|завтра|послезавтра)\s+" + TIME, low):
        h, mi = _hm(m.group(2))
        d = dt.datetime.fromtimestamp(now, zone).date() + dt.timedelta(days=("сегодня", "завтра",
                                                                               "послезавтра").index(m.group(1)))
        return {"repeat": "once", "next_at": dt.datetime(d.year, d.month, d.day, h, mi, tzinfo=zone).timestamp(),
                "text": rest_after(m)}
    if m := re.match(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\s+" + TIME, low):
        h, mi = _hm(m.group(4))
        year = int(m.group(3) or dt.datetime.fromtimestamp(now, zone).year)
        try:
            when = dt.datetime(year, int(m.group(2)), int(m.group(1)), h, mi, tzinfo=zone).timestamp()
        except ValueError as e:
            raise ValueError("нет такой даты") from e
        if when <= now and not m.group(3):
            when = dt.datetime(year + 1, int(m.group(2)), int(m.group(1)), h, mi, tzinfo=zone).timestamp()
        return {"repeat": "once", "next_at": when, "text": rest_after(m)}
    if m := re.match(TIME + r"\s+", low):
        h, mi = _hm(m.group(1))
        d = dt.datetime.fromtimestamp(now, zone)
        when = d.replace(hour=h, minute=mi, second=0, microsecond=0)
        if when.timestamp() <= now:
            when += dt.timedelta(days=1)
        return {"repeat": "once", "next_at": when.timestamp(), "text": rest_after(m)}
    raise ValueError(HELP)


HELP = ("Как запланировать:\n"
        "/schedule каждый день 9:00 собери главные новости про ИИ\n"
        "/schedule по будням 8:30 …  ·  /schedule по выходным 12:00 …\n"
        "/schedule каждую пятницу 18:00 /video итоги недели\n"
        "/schedule каждые 6 ч проверь, работает ли мой сайт\n"
        "Модель заранее: /schedule каждый день 9:00 @claude …  (@gpt, @agy, @free или id из /models)\n"
        "/schedule через 2 ч напомни …  ·  /schedule завтра 10:00 …  ·  /schedule 25.12 9:00 …\n"
        "/schedule — список · /schedule del ID · /schedule off ID · /schedule on ID · /schedule run ID")


def fmt_when(ts: float | None, zone: ZoneInfo) -> str:
    if not ts:
        return "—"
    return dt.datetime.fromtimestamp(ts, zone).strftime("%d.%m %H:%M")


def listing(db) -> str:
    zone = tz(db)
    rows = all_(db)
    if not rows:
        return "Расписание пустое.\n\n" + HELP
    lines = [f"🗓 Расписание (время: {zone.key}):"]
    for r in rows:
        lines.append(f"{'🟢' if r['enabled'] else '⚪'} {r['id']}. {r['title'][:70]} — {describe(r, zone)}; "
                     f"следующий: {fmt_when(r['next_at'], zone) if r['enabled'] else 'выключено'}"
                     + (f"; модель: {r['model']}" if r.get("model") else "")
                     + (f"; последний: #{r['last_task']}" if r["last_task"] else ""))
    lines.append("\n/schedule del ID · off ID · on ID · run ID")
    return "\n".join(lines)


def command(s, chat: int | None, rest: str) -> tuple[str, int | None]:
    """/schedule … in Telegram and the web chat."""
    db = s.db
    init(db)
    word, _, arg = rest.strip().partition(" ")
    w = word.lower()
    if not rest.strip():
        return listing(db), None
    if w in ("del", "удали", "удалить", "off", "выкл", "on", "вкл", "run", "запусти") and arg.strip().isdigit():
        sid = int(arg)
        row = get(db, sid)
        if not row:
            return f"Нет задания {sid} в расписании.", None
        if w in ("del", "удали", "удалить"):
            delete(db, sid)
            return f"🗑 Задание {sid} удалено из расписания.", None
        if w in ("run", "запусти"):
            reply, tid = run(s, row, manual=True)
            return f"▶️ Запустил задание {sid}: {reply}", tid
        update(db, sid, enabled=w in ("on", "вкл"))
        return f"Задание {sid} {'включено' if w in ('on', 'вкл') else 'выключено'}.", None
    if w in ("tz", "пояс") and arg.strip():
        return (f"Часовой пояс: {arg.strip()}" if set_tz(db, arg.strip())
                else "Не знаю такого пояса. Пример: /schedule tz Asia/Almaty"), None
    try:
        p = parse(rest, time.time(), tz(db))
        text, model = p.pop("text"), ""
        if m := re.match(r"@(\S+)\s+", text):
            model = resolve_model(s, m.group(1))
            if model is None:
                return (f"Не знаю модель «{m.group(1)}». Можно: @claude, @gpt, @agy, @free или id из /models.",
                        None)
            text = text[m.end():]
        sid = create(db, text, chat_id=chat, model=model, **p)
    except ValueError as e:
        return str(e), None
    row = get(db, sid)
    return (f"🗓 Запланировал ({sid}): {row['title'][:80]}\n{describe(row, tz(db))}"
            + (f", модель: {row['model']}" if row["model"] else "") + ", первый запуск "
            f"{fmt_when(row['next_at'], tz(db))} ({tz(db).key}). Список — /schedule"), None
