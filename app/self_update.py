"""/update: Wayne updates itself from GitHub without SSH.

The bot cannot rebuild its own container, so a small host service does it (scripts/wayne_updater.sh, run by
systemd when var/update/request.json appears; installed once with `sudo bash scripts/install_updater.sh`):
  bot writes request.json → host: git fetch, fast-forward, docker compose build, up -d → the new bot writes
  `booted` → host writes result.json (or, if the new version does not start in 4 minutes, rolls back to the
  old commit and says so) → the bot's update_watch loop reports the result to the owner.
Interrupted tasks resume from their SQLite checkpoints after the restart.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

STALE_REQUEST_S = 120  # the host service picks a request up within seconds; after this it is not running


def update_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "update"


def installed(d: Path) -> bool:
    return (d / "installed").exists()


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _age(res: dict[str, Any], now: float | None = None) -> float:
    try:
        return (now or time.time()) - float(str(res.get("id", "0")).split("-")[0])
    except ValueError:
        return 1e9


def request(d: Path, chat_id: int, now: float | None = None, **extra: Any) -> bool:
    """Ask the host for an update (or, with action=self/revert, to apply or undo upgrade control's own change);
    False if one is already waiting or running."""
    if (d / "request.json").exists():
        return False
    res = _read_json(d / "result.json")
    if res and res.get("state") == "running" and _age(res, now) < 1800:  # a crashed run frees after 30 min
        return False
    _write_json(d / "request.json", {"chat_id": chat_id, "at": now or time.time(), **extra})
    return True


def mark_booted(d: Path) -> None:
    """Tell the host updater that this version started (it rolls back if this never comes)."""
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / "booted").write_text(str(time.time()))
    except OSError:
        pass


def version(d: Path) -> dict[str, Any] | None:
    return _read_json(d / "version.json")


def read_result(d: Path) -> dict[str, Any] | None:
    return _read_json(d / "result.json")


def take_result(d: Path) -> dict[str, Any] | None:
    """A finished update not yet reported (each result is reported once)."""
    res = _read_json(d / "result.json")
    if not res or res.get("state") != "done" or res.get("id") == (_read_json(d / "reported.json") or {}).get("id"):
        return None
    _write_json(d / "reported.json", {"id": res.get("id")})
    return res


def stale_request(d: Path, now: float | None = None) -> bool:
    req = _read_json(d / "request.json")
    return bool(req) and (now or time.time()) - float(req.get("at") or 0) > STALE_REQUEST_S


def format_result(res: dict[str, Any]) -> str:
    changes = [c for c in (res.get("changes") or []) if c][:15]
    what = ("\n\nЧто нового:\n" + "\n".join(f"• {c}" for c in changes)) if changes else ""
    new = (res.get("new") or "")[:7]
    if res.get("action") == "self":
        return ("🧬 Самоулучшение выкачено, перезапустился: " + ", ".join(changes) if res.get("ok") else
                f"🧬 Самоулучшение не встало: {res.get('message')}."
                + (" Вернул прежнюю версию." if res.get("rolled_back") else ""))
    if res.get("action") == "revert":
        return ("↩️ Откатил самоулучшение: " + ", ".join(changes) if res.get("ok") else
                f"⚠️ Откат самоулучшения не удался: {res.get('message')}.")
    if res.get("conflict"):
        return ("⚠️ Обновление с GitHub не встало: самоулучшения на сервере и новый код с GitHub меняют одни и те же "
                "места. Работаю на прежней версии, самоулучшения на паузе до слияния.\n"
                + ("Версия сервера отправлена на GitHub (ветка bruce/self-upgrades). Попросите Claude Code: "
                   "«слей самоулучшения Bruce» — он объединит обе версии и проверит тестами, затем /update."
                   if res.get("shared") else
                   "Сервер не может отправить свою версию на GitHub (нет ключа с правом записи) — см. "
                   "docs/17-parallel.md, или отключите самоулучшение (/upgrade off) и пришлите вывод "
                   "`git log --oneline -5` с сервера в Claude Code."))
    if res.get("ok") and not res.get("changed"):
        return f"✅ Обновлений нет: у меня уже последняя версия ({new})."
    if res.get("ok"):
        return f"✅ Обновился до версии {new} и перезапустился. Прерванные задачи продолжаются.{what}"
    tail = (res.get("log_tail") or "").strip()[-1200:]
    rolled = " Вернул прежнюю версию, работаю на ней." if res.get("rolled_back") else ""
    return (f"⚠️ Обновиться не получилось: {res.get('message') or 'ошибка'}.{rolled}{what}"
            + (f"\n\nКонец журнала:\n{tail}" if tail else ""))


INSTALL_HELP = (
    "Чтобы /update заработал, один раз включите службу обновления на сервере AWS. С Oracle:\n"
    "ssh -t -i ~/.ssh/aws_wayne ubuntu@52.62.207.124 'cd ~/ai-studio && git pull && "
    "sudo bash scripts/install_updater.sh'\n"
    "После этого обновлять Wayne можно одной командой /update.")
