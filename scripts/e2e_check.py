"""Live end-to-end check on the server (run inside the bot container):

    docker compose exec studio python scripts/e2e_check.py [--minutes 40]

Creates real tasks the way plain Telegram messages would (intent routing included) for the owner's chat;
the running bot executes them with real models and sends the results to Telegram. This script only
watches the database and prints a report. It uses the bot's own database and settings.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.dispatch import start_work  # noqa: E402
from app.intent import quick_intent  # noqa: E402
from app.manager import classify  # noqa: E402
from app.services import build_services  # noqa: E402

CASES = [
    "Привет! Коротко: что ты умеешь?",
    "создай простую браузерную игру змейка",
    "сделай короткий ролик про 3 факта о космосе",
    "найди в интернете 3 бесплатных курса по Unity и дай ссылки",
    "напиши на Python функцию проверки, является ли число простым, и тесты к ней, запусти тесты",
    "улучши мою игру DungeonGame: добавь меню паузы по Esc с кнопками Продолжить и Выход",
    "напиши и озвучь короткое поздравление с днём рождения для друга",  # ambiguous → model router
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=40)
    args = ap.parse_args()
    st = get_settings()
    s = build_services(st)
    owner = st.owner_telegram_ids[0]
    started = []
    for text in CASES:
        kind, clean = classify(text)
        if kind == "chat":
            kind = quick_intent(clean) or "chat"
        if kind == "chat":
            tid = s.tasks.create(clean, kind="chat", chat_id=owner)
            msg = f"#{tid} chat"
        else:
            msg = start_work(s, owner, kind, clean, actor="e2e")
        print(f"[{kind:12}] {text}\n    → {msg.splitlines()[0]}")
        started.append(time.time())
    deadline = time.time() + args.minutes * 60
    while time.time() < deadline:
        rows = [t for t in s.tasks.list(limit=60) if t["created_at"] >= min(started) - 1]
        active = [t for t in rows if t["status"] in ("pending", "running")]
        if not active:
            break
        time.sleep(20)
    print("\n=== result ===")
    for t in sorted(s.tasks.list(limit=60), key=lambda t: t["id"]):
        if t["created_at"] < min(started) - 1:
            continue
        cp = s.tasks.get(t["id"])["checkpoint"] or {}
        extra = " zip" if cp.get("zip") else ""
        extra += " screenshot" if cp.get("screenshot") else ""
        extra += " video" if cp.get("video") else ""
        extra += f" approval:{cp['approval']['question'][:60]!r}" if cp.get("approval") else ""
        err = (t["error"] or "")[:200]
        print(f"#{t['id']:<4} {t['kind']:<13} {t['status']:<10} attempts={t['attempts']}{extra}"
              + (f"\n      error: {err}" if err else "")
              + (f"\n      result: {(t['result'] or '')[:160]!r}" if t["status"] == "completed" else ""))
    for row in s.db.all("SELECT task_id, event, detail FROM task_events WHERE event IN ('handoff') "
                        "AND at >= ? ORDER BY id", (min(started) - 1,)):
        print(f"handoff #{row['task_id']}: {row['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
