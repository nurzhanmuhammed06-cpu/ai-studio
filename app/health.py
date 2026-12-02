"""Monitoring (§30): health snapshot, backups."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import time
from pathlib import Path
from typing import Any

from .services import Services


def _meminfo() -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            out[k] = int(v.strip().split()[0]) * 1024
    except (OSError, ValueError):
        pass
    return out


def snapshot(s: Services) -> dict[str, Any]:
    disk = shutil.disk_usage(s.settings.data_dir if s.settings.data_dir.exists() else ".")
    mem = _meminfo()
    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):  # not available on Windows
        load = -1.0
    return {
        "uptime_s": int(time.time() - s.started_at),
        "mode": s.security.mode.value,
        "operating_mode": s.modes.mode.value,
        "model_mode": s.router.mode.value,
        "claude_mode": s.claude.mode.value,
        "models_configured": len(s.router.models),
        "claude_available": s.claude.available(),
        "tasks": s.tasks.counts(),
        "running_now": s.executor.active,
        "disk_free_gb": round(disk.free / 1e9, 1),
        "disk_used_pct": round(100 * disk.used / disk.total, 1),
        "mem_available_gb": round(mem.get("MemAvailable", 0) / 1e9, 2),
        "mem_total_gb": round(mem.get("MemTotal", 0) / 1e9, 2),
        "load_1m": round(load, 2),
    }


def problems(h: dict[str, Any]) -> list[str]:
    p = []
    if h["disk_used_pct"] > 90:
        p.append(f"Диск заполнен на {h['disk_used_pct']}%")
    if h["mem_total_gb"] and h["mem_available_gb"] / h["mem_total_gb"] < 0.1:
        p.append("Свободной памяти меньше 10%")
    if h["models_configured"] == 0 and not h["claude_available"]:
        p.append("Не настроен ни один AI-провайдер")
    return p


def problems_to_report(s: Services, p: list[str], *, repeat_after_s: float = 86400) -> list[str]:
    """Report a set of problems when it changes, and repeat an unchanged one at most once a day
    (an hourly "disk 95% full" is noise, not information)."""
    key = "; ".join(sorted(p))
    last = s.db.get_setting("health_last_report", {"key": "", "at": 0})
    now = time.time()
    if not p:
        if last["key"]:
            s.db.set_setting("health_last_report", {"key": "", "at": now})
        return []
    if key == last["key"] and now - last["at"] < repeat_after_s:
        return []
    s.db.set_setting("health_last_report", {"key": key, "at": now})
    return p


def make_backup(s: Services, keep: int = 14) -> Path:
    dest_dir = s.settings.data_dir / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"studio-{dt.datetime.now():%Y%m%d-%H%M%S}.db"
    s.db.backup_to(dest)
    backups = sorted(dest_dir.glob("studio-*.db"))
    for old in backups[:-keep]:
        old.unlink()
    return dest
