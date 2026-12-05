"""Connecting a new Windows machine as a worker in one line, without showing the worker token anywhere.

`/workers add имя` (Telegram or the web chat) gives a one-time code (valid 1 hour, works once) inside a ready
PowerShell line. worker/install.ps1 installs Tailscale, then trades the code for the token at
POST /worker/enroll and keeps it only in its protected worker.env on that machine.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from typing import Any

TTL_S = 3600
KEY = "worker_enroll"
NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
REPO_RAW = "https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio"


def _h(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def core_url(settings) -> str:
    """The address workers use: GPU_CORE_URL, or http://<WORKER_API_BIND (Tailscale IP)>:port."""
    if getattr(settings, "gpu_core_url", ""):
        return settings.gpu_core_url.rstrip("/")
    bind = os.environ.get("WORKER_API_BIND", "")
    return f"http://{bind}:{settings.worker_api_port}" if bind and bind != "0.0.0.0" else ""


def issue(db, name: str, now: float | None = None) -> str:
    now = now or time.time()
    code = secrets.token_urlsafe(18)
    live = [e for e in (db.get_setting(KEY, []) or []) if float(e["until"]) > now][-10:]
    db.set_setting(KEY, live + [{"hash": _h(code), "name": name, "until": now + TTL_S}])
    return code


def redeem(db, code: str, now: float | None = None) -> dict[str, Any] | None:
    """The entry for a valid code (and the code is used up), else None."""
    now = now or time.time()
    entries = db.get_setting(KEY, []) or []
    hit = next((e for e in entries if hmac.compare_digest(e["hash"], _h(code or "")) and float(e["until"]) > now),
               None)
    if hit:
        db.set_setting(KEY, [e for e in entries if e is not hit and float(e["until"]) > now])
    return hit


def command(s, rest: str) -> str:
    """`/workers add [имя]` → the PowerShell line for a new machine."""
    parts = rest.split()
    name = parts[1] if len(parts) > 1 else f"win-{int(time.time()) % 100000}"
    if not NAME.match(name):
        return "Имя машины: латиница, цифры, - и _ (например: /workers add home-pc)"
    if not s.settings.worker_token:
        return ("Сначала включите Worker API: на сервере задайте WORKER_TOKEN (docs/09-worker.md, шаг 1) — "
                "или пришлите: /setenv WORKER_TOKEN <случайная строка из 48 символов>")
    core = core_url(s.settings)
    if not core:
        return ("Не знаю адрес сервера в сети Tailscale: на сервере выполните tailscale ip -4 и пришлите "
                "/setenv WORKER_API_BIND <этот адрес>")
    code = issue(s.db, name)
    branch = os.environ.get("BRUCE_BRANCH", "claude/quirky-thompson-kfy9b6")
    return (f"🖥 Новая машина «{name}». На ней откройте PowerShell от администратора и вставьте ОДНУ строку "
            f"(код действует 1 час и только один раз; токен в чат не попадает):\n\n"
            f"irm {REPO_RAW}/{branch}/worker/install.ps1 -OutFile $env:TEMP\\bruce.ps1; "
            f"powershell -ExecutionPolicy Bypass -File $env:TEMP\\bruce.ps1 -Core {core} -Enroll {code} -Name {name}\n\n"
            "Скрипт поставит Tailscale (войдите тем же аккаунтом, что на сервере), Python и рабочего; через пару "
            "минут машина появится в /workers и в Мониторе. Программы (Unity, Blender, GIMP) — docs/09-worker.md.")
