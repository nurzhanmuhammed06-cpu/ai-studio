"""Self-reflection (stage 5 of docs/20-freedom-plan.md): Bruce learns from his own results.

- The owner rates a finished task with 👍 / 👎 (Telegram buttons, the web app); the rating is kept with the task.
- Once a day (or on /reflect) Bruce looks at what went wrong — failed tasks, 👎 — and writes short LESSONS
  for a kind of task ("video: проверь, что браузер есть, до того как рисовать слайды").
- Lessons are put into the prompts of the same kind of task. Every lesson has counters: how often it was used and
  how often the task then succeeded or failed. A lesson that keeps coming with failures is switched off by itself —
  bad advice does not live forever.
- `portrait()` is Bruce's honest picture of himself from facts (success by kind, ratings, top failure reasons):
  written to var/SELF.md and given to the agents that improve him, so they work on real weaknesses.
Secrets never become lessons (memory.looks_secret).
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from .memory import looks_secret

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    good INTEGER NOT NULL,
    note TEXT,
    actor TEXT,
    at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_task ON feedback(task_id);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    norm TEXT NOT NULL,
    source TEXT,
    used INTEGER NOT NULL DEFAULT 0,
    helped INTEGER NOT NULL DEFAULT 0,
    hurt INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_lessons_norm ON lessons(kind, norm);
CREATE TABLE IF NOT EXISTS lesson_uses (
    task_id INTEGER NOT NULL,
    lesson_id INTEGER NOT NULL,
    settled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (task_id, lesson_id)
);
"""

ANY = "*"                 # a lesson for every kind of task
MAX_LESSON_CHARS = 300
PER_PROMPT = 4            # lessons per prompt
REVIEW_EVERY_S = 24 * 3600
# switched off when it came with this many failures and clearly more failures than successes
OFF_AFTER_HURT = 3
INTERNAL_KINDS = {"reflect", "step"}


def ensure(db) -> None:
    db.conn.executescript(SCHEMA)


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower()).strip()[:200]


# ---- the owner's ratings ---------------------------------------------------------------------------------------
def rate(db, task_id: int, good: bool, note: str = "", actor: str = "") -> None:
    """👍 / 👎 for a task; rating again replaces the earlier one. A 👎 counts against the lessons it used."""
    ensure(db)
    db.execute("INSERT INTO feedback(task_id, good, note, actor, at) VALUES(?,?,?,?,?) "
               "ON CONFLICT(task_id) DO UPDATE SET good=excluded.good, note=excluded.note, at=excluded.at",
               (task_id, int(good), (note or "")[:1000], actor, time.time()))
    if not good:
        # the task "succeeded" in the executor's eyes but the owner says it did not: undo the lessons' credit
        for u in db.all("SELECT lesson_id, settled FROM lesson_uses WHERE task_id=?", (task_id,)):
            if u["settled"] == 1:
                db.execute("UPDATE lessons SET helped=MAX(helped-1, 0), hurt=hurt+1 WHERE id=?", (u["lesson_id"],))
            elif u["settled"] == 0:
                db.execute("UPDATE lessons SET hurt=hurt+1 WHERE id=?", (u["lesson_id"],))
            db.execute("UPDATE lesson_uses SET settled=2 WHERE task_id=? AND lesson_id=?", (task_id, u["lesson_id"]))
        _switch_off_bad(db)


def rating(db, task_id: int) -> bool | None:
    ensure(db)
    r = db.one("SELECT good FROM feedback WHERE task_id=?", (task_id,))
    return None if r is None else bool(r["good"])


# ---- lessons ---------------------------------------------------------------------------------------------------
def add_lesson(db, kind: str, text: str, source: str = "") -> int | None:
    """A new lesson; None when it is empty, a secret or already known (same words)."""
    ensure(db)
    text = " ".join((text or "").split())[:MAX_LESSON_CHARS]
    kind = (kind or ANY).strip()[:40] or ANY
    if len(text) < 10 or looks_secret(text):
        return None
    norm = _norm(text)
    if db.one("SELECT id FROM lessons WHERE kind=? AND norm=?", (kind, norm)):
        return None
    return db.execute("INSERT INTO lessons(kind, text, norm, source, created_at) VALUES(?,?,?,?,?)",
                      (kind, text, norm, source[:200], time.time())).lastrowid


def lessons_for(db, kind: str, task_id: int | None = None, limit: int = PER_PROMPT) -> list[str]:
    """The best active lessons for this kind of task (and for every task); records that the task used them."""
    ensure(db)
    rows = db.all("SELECT id, text, used, helped, hurt FROM lessons WHERE active=1 AND kind IN (?, ?)",
                  (kind, ANY))
    # a lesson with no record yet gets a chance; then the ones that came with successes go first
    rows.sort(key=lambda r: ((r["helped"] + 1) / (r["helped"] + r["hurt"] + 2), -r["used"]), reverse=True)
    picked = rows[:limit]
    if task_id is not None:
        for r in picked:
            cur = db.execute("INSERT OR IGNORE INTO lesson_uses(task_id, lesson_id) VALUES(?,?)", (task_id, r["id"]))
            if cur.rowcount:
                db.execute("UPDATE lessons SET used=used+1 WHERE id=?", (r["id"],))
    return [r["text"] for r in picked]


def prompt_block(db, kind: str, task_id: int | None = None) -> str:
    """Text to add to a prompt; empty when there are no lessons."""
    try:
        got = lessons_for(db, kind, task_id)
    except Exception:  # noqa: BLE001 — learning must never break a task
        log.debug("lessons unavailable", exc_info=True)
        return ""
    if not got:
        return ""
    return "\n\nУроки из моих прошлых задач (учти их):\n" + "\n".join(f"- {t}" for t in got)


def settle(db, task: dict[str, Any]) -> None:
    """A task ended: the lessons it used get the credit (completed) or the blame (failed)."""
    status = task.get("status")
    if status not in ("completed", "failed"):
        return
    try:
        ensure(db)
        ok = status == "completed" and rating(db, task["id"]) is not False
        col = "helped" if ok else "hurt"
        for u in db.all("SELECT lesson_id FROM lesson_uses WHERE task_id=? AND settled=0", (task["id"],)):
            db.execute(f"UPDATE lessons SET {col}={col}+1 WHERE id=?", (u["lesson_id"],))
        db.execute("UPDATE lesson_uses SET settled=? WHERE task_id=? AND settled=0", (1 if ok else 2, task["id"]))
        if not ok:
            _switch_off_bad(db)
    except Exception:  # noqa: BLE001
        log.debug("settle failed", exc_info=True)


def _switch_off_bad(db) -> None:
    db.execute("UPDATE lessons SET active=0 WHERE active=1 AND hurt>=? AND hurt>=2*(helped+1)", (OFF_AFTER_HURT,))


# ---- what went wrong -------------------------------------------------------------------------------------------
def troubles(db, since: float, limit: int = 25) -> list[dict[str, Any]]:
    """Failed tasks and tasks the owner disliked since `since` (the material of the daily review)."""
    ensure(db)
    rows = db.all(
        "SELECT t.id, t.kind, t.goal, t.request, t.status, t.error, t.result, f.good, f.note FROM tasks t "
        "LEFT JOIN feedback f ON f.task_id=t.id "
        "WHERE t.updated_at>=? AND (t.status='failed' OR f.good=0) AND t.kind NOT IN ('reflect') "
        "ORDER BY t.id DESC LIMIT ?", (since, limit))
    return rows


REVIEW_PROMPT = (
    "Ты — Bruce, ИИ-студия, которая сама себя улучшает. Ниже твои задачи за последние сутки, которые не удались "
    "или не понравились владельцу. Найди ПРИЧИНЫ и запиши короткие практические уроки на будущее: что делать "
    "иначе в такой же задаче. Урок — одно предложение по-русски, конкретное (что проверить, что сделать), не "
    "общие слова. Не повторяй уже известные уроки. Если причина во внешнем мире (кончились лимиты, сеть) и "
    "урока нет — не придумывай. Никаких паролей и ключей. "
    'Ответь ТОЛЬКО JSON: {"lessons": [{"kind": "вид задачи или *", "lesson": "текст"}], '
    '"summary": "2–3 фразы: что у меня сейчас получается плохо"}. Не больше 5 уроков.'
)


def review_material(db, rows: list[dict[str, Any]]) -> str:
    known = db.all("SELECT kind, text FROM lessons WHERE active=1 ORDER BY id DESC LIMIT 30")
    parts = []
    for r in rows:
        why = r["error"] if r["status"] == "failed" else f"владелец поставил 👎 {r.get('note') or ''}"
        parts.append(f"#{r['id']} [{r['kind']}] {(r['goal'] or r['request'] or '')[:200]}\n  итог: {(why or '')[:500]}")
    text = "\n".join(parts)
    if known:
        text += "\n\nУже известные уроки:\n" + "\n".join(f"- [{k['kind']}] {k['text']}" for k in known)
    return text


def parse_review(raw: str, kinds: set[str]) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    out = []
    for item in (data.get("lessons") or [])[:5]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or ANY).strip()
        out.append({"kind": kind if kind in kinds else ANY, "lesson": str(item.get("lesson") or "").strip()})
    return {"lessons": out, "summary": str(data.get("summary") or "").strip()[:800]}


# ---- the self-portrait -----------------------------------------------------------------------------------------
def portrait(db, days: int = 7, now: float | None = None) -> str:
    """Facts about how Bruce works (markdown): success by kind, ratings, why tasks fail, active lessons."""
    ensure(db)
    now = now or time.time()
    since = now - days * 86400
    stats = db.all("SELECT kind, COUNT(*) AS n, SUM(status='completed') AS ok, SUM(status='failed') AS bad "
                   "FROM tasks WHERE updated_at>=? AND status IN ('completed','failed') AND parent_id IS NULL "
                   "GROUP BY kind ORDER BY n DESC", (since,))
    fb = db.one("SELECT SUM(good=1) AS up, SUM(good=0) AS down FROM feedback WHERE at>=?", (since,)) or {}
    lines = [f"# Bruce о себе (факты за {days} дн., {time.strftime('%d.%m.%Y', time.localtime(now))})", ""]
    if stats:
        lines.append("## Как получаются задачи")
        for r in stats:
            rate_ = 100 * (r["ok"] or 0) // max(r["n"], 1)
            lines.append(f"- {r['kind']}: {r['n']} шт., удачно {rate_}%")
        weak = [r for r in stats if r["n"] >= 2 and (r["bad"] or 0) * 2 >= r["n"]]
        if weak:
            lines += ["", "## Слабые места", *[f"- {r['kind']}: не удаются {r['bad']} из {r['n']}" for r in weak]]
    else:
        lines.append("Задач за этот срок не было.")
    lines += ["", f"## Оценки владельца\n👍 {fb.get('up') or 0} · 👎 {fb.get('down') or 0}"]
    errs = db.all("SELECT kind, error FROM tasks WHERE updated_at>=? AND status='failed' AND error IS NOT NULL "
                  "ORDER BY id DESC LIMIT 200", (since,))
    counts: dict[str, int] = {}
    for e in errs:
        key = f"{e['kind']}: {re.sub(r'[0-9#]+', '#', (e['error'] or '').splitlines()[0] if e['error'] else '')[:120]}"
        counts[key] = counts.get(key, 0) + 1
    if counts:
        lines += ["", "## Частые причины неудач"]
        lines += [f"- {k} — {n} раз" for k, n in sorted(counts.items(), key=lambda kv: -kv[1])[:8]]
    lessons = db.all("SELECT kind, text, used, helped, hurt FROM lessons WHERE active=1 "
                     "ORDER BY helped DESC, id DESC LIMIT 15")
    if lessons:
        lines += ["", "## Мои уроки (работают сейчас)"]
        lines += [f"- [{x['kind']}] {x['text']} (применён {x['used']}, удачно {x['helped']}, неудачно {x['hurt']})"
                  for x in lessons]
    off = db.one("SELECT COUNT(*) AS n FROM lessons WHERE active=0")["n"]
    if off:
        lines.append(f"\nОтключено бесполезных уроков: {off}")
    last = db.get_setting("reflect_summary")
    if last:
        lines += ["", "## Последний разбор", str(last)]
    return "\n".join(lines) + "\n"


def write_portrait(db, data_dir: Path) -> Path:
    path = Path(data_dir) / "SELF.md"
    path.write_text(portrait(db), encoding="utf-8")
    return path


# ---- the daily review as a task ------------------------------------------------------------------------------
def due(db, now: float | None = None) -> bool:
    last = float(db.get_setting("reflect_last") or 0)
    return (now or time.time()) - last >= REVIEW_EVERY_S


def start_review(s, reason: str = "ежедневный разбор", chat_id: int | None = None) -> int | None:
    """Create the review task (one at a time). Without chat_id it reports only failures (quiet on success)."""
    if s.db.one("SELECT id FROM tasks WHERE kind='reflect' AND status IN ('pending','running','waiting')"):
        return None
    s.db.set_setting("reflect_last", time.time())
    tid = s.tasks.create(reason, kind="reflect", goal="Саморефлексия: разбор неудач и уроки", chat_id=chat_id)
    s.executor.wake()
    return tid


class Reflection:
    def __init__(self, s):
        self.s = s

    def handlers(self) -> dict[str, Any]:
        return {"reflect": self.handle}

    async def handle(self, task: dict[str, Any]) -> str:
        db = self.s.db
        since = time.time() - REVIEW_EVERY_S - 3600
        rows = troubles(db, since)
        added: list[str] = []
        summary = ""
        if rows:
            kinds = {r["kind"] for r in rows} | set(self.s.executor.handlers)
            msgs = [{"role": "system", "content": REVIEW_PROMPT},
                    {"role": "user", "content": review_material(db, rows)}]
            raw, _ = await self.s.manager._ask(task, msgs, competency="reasoning", sensitive=False,
                                               max_tokens=1500, strong=True)
            got = parse_review(raw, kinds)
            summary = got["summary"]
            for item in got["lessons"]:
                if add_lesson(db, item["kind"], item["lesson"], source=f"разбор #{task['id']}"):
                    added.append(f"[{item['kind']}] {item['lesson']}")
            if summary:
                db.set_setting("reflect_summary", summary)
        path = write_portrait(db, self.s.settings.data_dir)
        head = f"🪞 Разобрал {len(rows)} неудачных задач за сутки." if rows else "🪞 За сутки неудачных задач не было."
        body = [head]
        if summary:
            body.append(summary)
        if added:
            body.append("Новые уроки:\n" + "\n".join(f"- {a}" for a in added))
        body.append(f"Портрет: {path.name} (/self)")
        return "\n\n".join(body)


# ---- commands (Telegram and the web chat) ----------------------------------------------------------------------
RATE_HELP = "Формат: /rate ID + (понравилось) или /rate ID - что не так"


def command(s, word: str, rest: str, chat: int | None, actor: str = "") -> str:
    """/self — Bruce's portrait, /reflect — the review now, /rate ID +|- [note] — rate a task."""
    if word == "self":
        return portrait(s.db)[:3900]
    if word == "reflect":
        tid = start_review(s, "разбор по просьбе владельца", chat_id=chat)
        return (f"🪞 #{tid}: разбираю свои неудачи за сутки, пришлю уроки." if tid
                else "🪞 Разбор уже идёт.")
    if word == "rate":
        parts = rest.split(None, 2)
        if len(parts) < 2 or not parts[0].lstrip("#").isdigit() or parts[1] not in ("+", "-", "👍", "👎"):
            return RATE_HELP
        tid = int(parts[0].lstrip("#"))
        if not s.tasks.get(tid):
            return f"Задачи #{tid} нет."
        good = parts[1] in ("+", "👍")
        rate(s.db, tid, good, parts[2] if len(parts) > 2 else "", actor)
        return f"{'👍' if good else '👎'} Запомнил оценку #{tid}." + ("" if good else " Разберу при ежедневном разборе.")
    return ""
