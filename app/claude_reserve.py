"""Claude Code Reserve (§17).

Claude Code runs via the official CLI (`claude -p`) under the owner's own login on the server.
It draws on the owner's subscription limits, so it is kept in reserve:

RESERVE (default)  – only P0 tasks, or tasks the owner approved with /claude_approve.
BALANCED           – P0 and P1; alternatives first for the rest.
UNRESTRICTED       – any task; the provider's own limits still apply.
OFF                – never used (/claude off), so the owner's Claude limits are not touched.

When Claude Code is off or resting after hitting its plan limit (it rests LIMIT_REST_S, then is tried again),
its work goes to the next strongest: Antigravity (Google AI plan) → ChatGPT/Codex → the strongest free models
(see cli_agents.successor and upgrade control's /upgrade agent).
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from enum import StrEnum

from .db import Database

LIMIT_REST_S = 5 * 3600  # Claude plan limits refresh every 5 hours
LIMIT_HINTS = ("limit", "quota", "rate", "exceeded", "usage", "лимит", "429", "credit")


class ClaudeMode(StrEnum):
    OFF = "OFF"
    RESERVE = "RESERVE"
    BALANCED = "BALANCED"
    UNRESTRICTED = "UNRESTRICTED"


class ClaudeCodeReserve:
    def __init__(self, db: Database, cli_path: str = "claude", enabled: bool = False):
        self.db = db
        self.cli_path = cli_path
        self.enabled = enabled

    @property
    def mode(self) -> ClaudeMode:
        return ClaudeMode(self.db.get_setting("claude_mode", ClaudeMode.RESERVE.value))

    def approve(self, task_id: int) -> None:
        approved = set(self.db.get_setting("claude_approved", []))
        approved.add(task_id)
        self.db.set_setting("claude_approved", sorted(approved))

    def is_approved(self, task_id: int) -> bool:
        return task_id in set(self.db.get_setting("claude_approved", []))

    def available(self) -> bool:
        return self.enabled and shutil.which(self.cli_path) is not None

    def resting_until(self) -> float:
        return float(self.db.get_setting("claude_rest_until", 0) or 0)

    def resting(self, now: float | None = None) -> bool:
        return (now or time.time()) < self.resting_until()

    def rest(self, seconds: float = LIMIT_REST_S) -> None:
        """Claude hit the plan's limit: leave it alone for a while, the next strongest model takes over."""
        self.db.set_setting("claude_rest_until", time.time() + seconds)

    def set_mode(self, mode: ClaudeMode) -> None:
        self.db.set_setting("claude_mode", mode.value)
        if mode != ClaudeMode.OFF:
            self.db.set_setting("claude_rest_until", 0)  # switching on again = try it now

    def status(self) -> str:
        if not self.available():
            return "не подключён"
        if self.mode == ClaudeMode.OFF:
            return "выключен (/claude off) — лимиты подписки не тратятся"
        if self.resting():
            return "отдыхает после лимита до " + time.strftime("%H:%M", time.localtime(self.resting_until()))
        return f"работает, режим {self.mode.value}"

    def may_use(self, task_id: int, priority: int) -> bool:
        if not self.available() or self.mode == ClaudeMode.OFF or self.resting():
            return False
        if self.is_approved(task_id):
            return True
        mode = self.mode
        if mode == ClaudeMode.UNRESTRICTED:
            return True
        if mode == ClaudeMode.BALANCED:
            return priority <= 1
        return priority == 0

    def usage_today(self) -> int:
        return self.db.one(
            "SELECT COUNT(*) AS n FROM usage WHERE provider='claude-code' AND at>?", (time.time() - 86400,)
        )["n"]

    async def run(self, prompt: str, task_id: int, *, cwd: str | None = None, timeout_s: int = 1800) -> str:
        started = time.time()
        proc = await asyncio.create_subprocess_exec(
            self.cli_path, "-p", prompt, "--output-format", "json",
            cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError:
            proc.kill()
            self._log(task_id, started, False, "timeout")
            raise
        ok = proc.returncode == 0
        self._log(task_id, started, ok, None if ok else err.decode(errors="replace")[:300])
        if not ok and any(h in (out + err).decode(errors="replace").lower() for h in LIMIT_HINTS):
            self.rest()
            raise RuntimeError(f"claude exited with {proc.returncode}")
        try:
            return json.loads(out).get("result", "")
        except json.JSONDecodeError:
            return out.decode(errors="replace")

    def _log(self, task_id: int, started: float, ok: bool, err: str | None) -> None:
        self.db.execute(
            "INSERT INTO usage(provider, model, task_id, latency_ms, ok, error, at) VALUES(?,?,?,?,?,?,?)",
            ("claude-code", "cli", task_id, int((time.time() - started) * 1000), 1 if ok else 0, err, time.time()),
        )
