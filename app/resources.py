"""Resource Manager + Trial Manager (§7)."""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path
from typing import Any

import yaml

from .db import Database

REMIND_DAYS = (7, 3, 1)


class ResourceManager:
    def __init__(self, db: Database, path: Path):
        self.db = db
        self.path = Path(path)

    def load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        return data.get("resources", [])

    def trials(self, today: dt.date | None = None) -> list[dict[str, Any]]:
        """Active resources with an expiry date, soonest first, with days_left."""
        today = today or dt.date.today()
        out = []
        for r in self.load():
            exp = r.get("expires")
            if r.get("status") != "active" or not exp:
                continue
            exp_date = exp if isinstance(exp, dt.date) else dt.date.fromisoformat(str(exp))
            out.append({**r, "days_left": (exp_date - today).days})
        return sorted(out, key=lambda r: r["days_left"])

    def due_reminders(self, today: dt.date | None = None) -> list[str]:
        """Reminder texts to send now (each threshold only once)."""
        msgs = []
        for r in self.trials(today):
            left = r["days_left"]
            for d in sorted(REMIND_DAYS):
                if left <= d:
                    key = f"trial:{r['name']}:{r['expires']}:{d}"
                    if not self.db.one("SELECT 1 FROM reminders_sent WHERE key=?", (key,)):
                        self.db.execute("INSERT INTO reminders_sent(key, at) VALUES(?,?)", (key, time.time()))
                        when = "истёк" if left < 0 else ("истекает сегодня/завтра" if left <= 1 else f"истекает через {left} дн.")
                        msgs.append(f"⏰ {r['name']}: {when} ({r['expires']}). Последствия: {r.get('paid_consequences', '—')}")
                    break  # only the tightest matching threshold
        return msgs
