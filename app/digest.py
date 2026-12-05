"""The morning report (plan 6.1): once a day, at REPORT_HOUR in the owner's time zone, Bruce tells what happened
in the last day without being asked: what got done, what failed, what he changed in himself, the bugs, the models
that let him down, the workers, and what waits for the owner's «Да». /report gives it at any moment.
It only reads the database; nothing is sent anywhere but to the owner.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

REPORT_HOUR = 9
DAY_S = 24 * 3600
QUIET_KINDS = ("step", "reflect", "upgrade", "chat")  # inner steps and small talk are not "work done"


def _tz(s) -> ZoneInfo:
    try:
        return ZoneInfo(getattr(s.settings, "timezone", "") or "UTC")
    except Exception:  # noqa: BLE001 — a wrong zone name must not stop the report
        return ZoneInfo("UTC")


def due(s, now: float | None = None) -> bool:
    """True once a day, at or after REPORT_HOUR local time."""
    now = now or time.time()
    local = datetime.fromtimestamp(now, _tz(s))
    if local.hour < REPORT_HOUR:
        return False
    return s.db.get_setting("digest_day") != local.strftime("%Y-%m-%d")


def mark_sent(s, now: float | None = None) -> None:
    s.db.set_setting("digest_day", datetime.fromtimestamp(now or time.time(), _tz(s)).strftime("%Y-%m-%d"))


def _tasks(db, since: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    marks = ",".join("?" * len(QUIET_KINDS))
    rows = db.all(f"SELECT id, kind, goal, request, status, error FROM tasks WHERE updated_at>? AND parent_id IS NULL "
                  f"AND status IN ('completed','failed') AND kind NOT IN ({marks}) ORDER BY id", (since, *QUIET_KINDS))
    done = [r for r in rows if r["status"] == "completed"]
    failed = [r for r in rows if r["status"] == "failed"]
    return done, failed


def _title(t: dict[str, Any]) -> str:
    return (t.get("goal") or t.get("request") or "").replace("\n", " ")[:90]


def build(s, now: float | None = None) -> str:
    now = now or time.time()
    since = now - DAY_S
    db = s.db
    lines = ["☀️ Отчёт за сутки"]
    done, failed = _tasks(db, since)
    lines.append(f"\n📋 Задачи: готово {len(done)}, с ошибкой {len(failed)}.")
    lines += [f"  ✅ #{t['id']} {_title(t)}" for t in done[-6:]]
    if len(done) > 6:
        lines.append(f"  … и ещё {len(done) - 6}")
    lines += [f"  ❌ #{t['id']} {_title(t)}: {(t.get('error') or '')[:80]}" for t in failed[-4:]]
    try:
        from . import upgrade
        ups = [j for j in upgrade.journal(db) if float(j.get("at") or 0) > since]
    except Exception:  # noqa: BLE001
        ups = []
    if ups:
        icon = {"deployed": "🚀", "kept": "✅", "reverted": "↩️", "failed": "⚠️", "nothing": "💤"}
        lines.append(f"\n🧬 Самоулучшение: {len(ups)} событий.")
        lines += [f"  {icon.get(j['status'], '•')} {j['title'][:80]} — {j['status']}" for j in ups[-5:]]
    try:
        from . import bugs
        bugs.init(db)
        new = db.one("SELECT COUNT(*) AS n FROM bugs WHERE first_at>?", (since,))["n"]
        fixed = db.one("SELECT COUNT(*) AS n FROM bugs WHERE fixed_at>?", (since,))["n"]
        still = db.one("SELECT COUNT(*) AS n FROM bugs WHERE status='open'")["n"]
        if new or fixed or still:
            lines.append(f"\n🐞 Ошибки: новых {new}, исправлено {fixed}, открыто сейчас {still} (/bugs).")
    except Exception:  # noqa: BLE001
        pass
    weak = []
    for m in getattr(s.router, "models", []):
        pen = s.router.penalty(m.id, now) if hasattr(s.router, "penalty") else 0
        if pen:
            r = s.router.reliability(now).get(m.id) or {}
            weak.append(f"{m.id} (ошибок {r.get('fail', 0):.0%} из {int(r.get('n', 0))})")
    if weak:
        lines.append("\n🧠 Подводили модели: " + ", ".join(weak) + " — отодвинуты в очереди.")
    if getattr(s, "workers", None) is not None:
        ws = s.workers.list()
        if ws:
            on = [w["name"] for w in ws if w["online"]]
            off = [w["name"] for w in ws if not w["online"]]
            lines.append(f"\n🖥 Рабочие: на связи {', '.join(on) or 'никого'}"
                         + (f"; не на связи: {', '.join(off)}" if off else "") + ".")
    try:
        from . import approvals
        wait = approvals.pending(s.tasks)
    except Exception:  # noqa: BLE001
        wait = []
    if wait:
        lines.append(f"\n🔐 Ждут вашего «Да»: {len(wait)} (/approvals).")
    bad = s.db.get_setting("selftest_daily_bad") or []
    if bad:
        lines.append("\n🩺 Самопроверка: не в порядке — " + ", ".join(bad) + " (/selftest).")
    if not done and not failed and not ups:
        lines.append("\nЗа сутки задач не было — Bruce отдыхал и следил за собой.")
    return "\n".join(lines)
