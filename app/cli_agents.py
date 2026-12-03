"""External coding agents through their official CLIs, under the owner's own logins on the server:

- Claude Code (`claude -p`, the owner's Claude subscription) — /claude on|off;
- ChatGPT / Codex (`codex exec`, "Sign in with ChatGPT", the owner's ChatGPT plan) — /gpt on|off.

The coding agent hands a task to the first enabled CLI; if it fails or hits a limit, the next one takes over,
and the free-model agent always finishes by running and checking the result in the sandbox. The CLIs only
edit files in the project folder: Claude Code gets file tools only (no shell), Codex runs in its
workspace-write sandbox, and both get an environment without the bot's secrets.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import monitor

LIMIT_HINTS = ("limit", "quota", "rate", "exceeded", "usage", "лимит", "429", "credit")


@dataclass
class AgentResult:
    agent: str
    ok: bool
    text: str
    limited: bool = False


def clean_env() -> dict[str, str]:
    """No API keys or tokens of the bot: only what a CLI needs to find its own login."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TZ",
            "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME")  # the CLIs' own logins
    return {k: v for k, v in os.environ.items() if k in keep}


class CLIAgent:
    name = "cli"
    setting = ""

    def __init__(self, db, path: str, installed_enabled: bool):
        self.db = db
        self.path = path
        self.installed_enabled = installed_enabled

    def available(self) -> bool:
        return self.installed_enabled and shutil.which(self.path) is not None

    def is_on(self) -> bool:
        return self.available() and bool(self.db.get_setting(self.setting, True))

    def allowed(self, task: dict) -> bool:
        """May this agent work on this task now (switched on, and within its own policy)."""
        return self.is_on()

    def set_on(self, on: bool) -> None:
        self.db.set_setting(self.setting, bool(on))

    def command(self, prompt: str, cwd: Path) -> list[str]:
        raise NotImplementedError

    def parse(self, out: str) -> str:
        return out

    def env(self) -> dict[str, str]:
        return clean_env()

    async def run(self, prompt: str, cwd: Path, task_id: int, timeout_s: int = 1800) -> AgentResult:
        started = time.time()
        proc = await asyncio.create_subprocess_exec(*self.command(prompt, cwd), cwd=str(cwd), env=self.env(),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError:
            proc.kill()
            self._log(task_id, started, False, "timeout")
            return AgentResult(self.name, False, "таймаут")
        text, errs = out.decode(errors="replace"), err.decode(errors="replace")
        ok = proc.returncode == 0
        self._log(task_id, started, ok, None if ok else errs[-300:])
        monitor.record(self.db, model=self.name, task_id=task_id, source="agent", prompt=prompt,
                       output=self.parse(text) if ok else text, latency_ms=int((time.time() - started) * 1000),
                       ok=ok, error=None if ok else errs[-400:])
        if not ok:
            blob = (text + errs).lower()
            return AgentResult(self.name, False, (errs or text)[-500:], any(h in blob for h in LIMIT_HINTS))
        return AgentResult(self.name, True, self.parse(text)[-6000:])

    def _log(self, task_id: int, started: float, ok: bool, err: str | None) -> None:
        self.db.execute(
            "INSERT INTO usage(provider, model, task_id, latency_ms, ok, error, at) VALUES(?,?,?,?,?,?,?)",
            (self.name, "cli", task_id, int((time.time() - started) * 1000), 1 if ok else 0, err, time.time()))


class ClaudeCodeAgent(CLIAgent):
    name = "claude-code"

    def __init__(self, db, path: str, installed_enabled: bool, reserve):
        super().__init__(db, path, installed_enabled)
        self.reserve = reserve  # ClaudeCodeReserve: its mode OFF disables Claude everywhere

    def is_on(self) -> bool:
        from .claude_reserve import ClaudeMode
        return self.available() and self.reserve.mode != ClaudeMode.OFF

    def allowed_now(self) -> bool:
        return self.is_on() and not self.reserve.resting()

    async def run(self, prompt: str, cwd: Path, task_id: int, timeout_s: int = 1800) -> AgentResult:
        res = await super().run(prompt, cwd, task_id, timeout_s)
        if res.limited:
            self.reserve.rest()  # plan limit: Claude rests, the next strongest agent takes its work
        return res

    def set_on(self, on: bool) -> None:
        from .claude_reserve import ClaudeMode
        self.reserve.set_mode(ClaudeMode.UNRESTRICTED if on else ClaudeMode.OFF)

    def allowed(self, task: dict) -> bool:
        # RESERVE / BALANCED keep the owner's Claude limits for urgent or approved tasks; /claude on = any task.
        return self.allowed_now() and self.reserve.may_use(task["id"], task.get("priority", 2))

    def command(self, prompt: str, cwd: Path) -> list[str]:
        return [self.path, "-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
                "--allowedTools", "Read,Write,Edit,MultiEdit,Glob,Grep,LS"]

    def parse(self, out: str) -> str:
        try:
            return json.loads(out).get("result", "") or out
        except json.JSONDecodeError:
            return out


class CodexAgent(CLIAgent):
    name = "codex"
    setting = "codex_on"

    def command(self, prompt: str, cwd: Path) -> list[str]:
        return [self.path, "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-C", str(cwd), prompt]


class AntigravityAgent(CLIAgent):
    """Google Antigravity CLI (`agy`, successor of Gemini CLI) under the owner's Google AI plan (Google One).

    Headless `agy -p` is allowed by Google's terms and uses the plan's quota. Runs in --mode accept-edits:
    it may edit files in the project folder but not run shell commands (running and checking happen in
    Wayne's isolated sandbox afterwards). /agy on|off."""
    name = "antigravity"
    setting = "agy_on"

    def __init__(self, db, path: str, installed_enabled: bool, home: str = ""):
        super().__init__(db, path, installed_enabled)
        self.home = home

    def env(self) -> dict[str, str]:
        env = clean_env()
        if self.home:  # the owner's login lives here (var/agy-home), not in the throwaway container home
            Path(self.home).mkdir(parents=True, exist_ok=True)
            env["HOME"] = self.home
        return env

    def command(self, prompt: str, cwd: Path) -> list[str]:
        return [self.path, "-p", prompt, "--output-format", "json", "--mode", "accept-edits"]

    def parse(self, out: str) -> str:
        try:
            data = json.loads(out.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return out
        return str(data.get("response") or out)


BRAIN_COOLDOWN_S = 30 * 60


class GPTBrain:
    """ChatGPT as Wayne's "brain": understanding requests, chat answers, plans, summaries and reviews.

    Runs `codex exec` read-only in an empty folder under the owner's own ChatGPT login (no API key, no
    extra cost beyond the plan). Bulk work (writing files, plan steps) stays on the free models. If ChatGPT
    hits its plan limit or fails, Wayne falls back to the free models and leaves ChatGPT alone for 30 minutes.
    Switched with /brain gpt|free (default: gpt whenever the Codex CLI is installed and /gpt is on).
    """

    def __init__(self, db, codex: CodexAgent, workdir: Path):
        self.db, self.codex, self.workdir = db, codex, Path(workdir)

    def wanted(self) -> bool:
        return self.db.get_setting("brain", "gpt") == "gpt"

    def set_wanted(self, gpt: bool) -> None:
        self.db.set_setting("brain", "gpt" if gpt else "free")

    def cooling_until(self) -> float:
        return float(self.db.get_setting("brain_cooldown_until", 0) or 0)

    def active(self) -> bool:
        return self.wanted() and self.codex.is_on() and time.time() >= self.cooling_until()

    def status(self) -> str:
        strongest = "сильнейшие бесплатные модели (GPT-4.1, gpt-oss-120b, Gemini — какие есть ключи)"
        if not self.wanted():
            return strongest
        if not self.codex.available():
            return strongest + "; Codex не установлен"
        if not self.codex.is_on():
            return strongest + "; Codex выключен (/gpt on)"
        if time.time() < self.cooling_until():
            return strongest + "; ChatGPT отдыхает после лимита"
        return "ChatGPT (ваша подписка)"

    @staticmethod
    def render(messages: list[dict[str, str]]) -> str:
        parts = []
        for m in messages:
            label = {"system": "ИНСТРУКЦИИ", "user": "ПОЛЬЗОВАТЕЛЬ", "assistant": "ТЫ РАНЬШЕ ОТВЕТИЛ"}.get(m["role"], m["role"])
            parts.append(f"### {label}\n{m['content']}")
        parts.append("### ЗАДАНИЕ\nОтветь на последнее сообщение пользователя, следуя инструкциям. Только текст "
                     "ответа: не запускай команды и не меняй файлы.")
        return "\n\n".join(parts)

    async def ask(self, messages: list[dict[str, str]], task_id: int, timeout_s: int = 240) -> str | None:
        """ChatGPT's answer, or None (not active, limit, error) so the caller uses the free models."""
        if not self.active():
            return None
        self.workdir.mkdir(parents=True, exist_ok=True)
        out_file = self.workdir / f"answer-{task_id}-{time.time_ns()}.txt"
        cmd = [self.codex.path, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
               "-C", str(self.workdir), "--output-last-message", str(out_file), self.render(messages)]
        started = time.time()
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(self.workdir), env=clean_env(),
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except TimeoutError:
                proc.kill()
                self.codex._log(task_id, started, False, "brain timeout")
                return None
        except OSError as e:
            self.codex._log(task_id, started, False, f"brain: {e}")
            return None
        try:
            text = out_file.read_text(encoding="utf-8").strip() if out_file.exists() else ""
        finally:
            out_file.unlink(missing_ok=True)
        text = text or out.decode(errors="replace").strip()
        ok = proc.returncode == 0 and bool(text)
        self.codex._log(task_id, started, ok, None if ok else err.decode(errors="replace")[-300:])
        if not ok:
            blob = (out + err).decode(errors="replace").lower()
            if any(h in blob for h in LIMIT_HINTS):
                self.db.set_setting("brain_cooldown_until", time.time() + BRAIN_COOLDOWN_S)
            return None
        return text


AGY_BRAIN_DAILY = 40  # heavy thinking calls per 24 h; the rest of the Google One quota stays for coding


class AgyBrain:
    """Antigravity (Google One) for Wayne's heaviest thinking: game design documents, the code of Unity games
    and its fixes, Blender/GIMP scripts, plans of big tasks (calls marked heavy=True).

    Everyday calls (chat, routing, judges) stay on the fast free models so they do not eat the plan's quota,
    and at most AGY_BRAIN_DAILY heavy calls a day go here, leaving the rest for coding in /deep and /code.
    On a limit or an error Wayne falls back to the free models and leaves Antigravity alone for 30 minutes.
    /brain agy on|off (default on whenever Antigravity is installed and /agy is on).
    """
    USAGE_NAME = "antigravity-brain"

    def __init__(self, db, agy: "AntigravityAgent", workdir: Path, daily: int = AGY_BRAIN_DAILY):
        self.db, self.agy, self.workdir, self.daily = db, agy, Path(workdir), daily

    def wanted(self) -> bool:
        return bool(self.db.get_setting("agy_brain", True))

    def set_wanted(self, on: bool) -> None:
        self.db.set_setting("agy_brain", bool(on))
        if on:
            self.db.set_setting("agy_brain_cooldown_until", 0)

    def used_today(self, now: float | None = None) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM usage WHERE provider=? AND at>?",
                          (self.USAGE_NAME, (now or time.time()) - 86400))
        return int(row["n"]) if row else 0

    def active(self) -> bool:
        return (self.wanted() and self.agy.is_on()
                and time.time() >= float(self.db.get_setting("agy_brain_cooldown_until", 0) or 0)
                and self.used_today() < self.daily)

    def status(self) -> str:
        if not self.agy.available():
            return "Antigravity не установлен"
        if not self.wanted():
            return "Antigravity для тяжёлых задач выключен (/brain agy on)"
        if not self.agy.is_on():
            return "Antigravity выключен (/agy on)"
        if time.time() < float(self.db.get_setting("agy_brain_cooldown_until", 0) or 0):
            return "Antigravity отдыхает после лимита"
        used = self.used_today()
        if used >= self.daily:
            return f"Antigravity: дневной запас для мышления исчерпан ({used}/{self.daily}), код он пишет дальше"
        return f"Antigravity думает над тяжёлыми задачами (сегодня {used}/{self.daily})"

    def _log(self, task_id: int, started: float, ok: bool, err: str | None) -> None:
        self.db.execute(
            "INSERT INTO usage(provider, model, task_id, latency_ms, ok, error, at) VALUES(?,?,?,?,?,?,?)",
            (self.USAGE_NAME, "cli", task_id, int((time.time() - started) * 1000), 1 if ok else 0, err, time.time()))

    async def ask(self, messages: list[dict], task_id: int, timeout_s: int = 600) -> str | None:
        """Antigravity's answer, or None (not active, limit, error) so the caller uses the free models."""
        if not self.active():
            return None
        scratch = self.workdir / f"t{task_id}-{time.time_ns()}"  # empty: nothing for it to edit
        scratch.mkdir(parents=True, exist_ok=True)
        started = time.time()
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.agy.command(GPTBrain.render(messages), scratch), cwd=str(scratch), env=self.agy.env(),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except TimeoutError:
                proc.kill()
                self._log(task_id, started, False, "timeout")
                return None
        except OSError as e:
            self._log(task_id, started, False, str(e)[:300])
            return None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        text = self.agy.parse(out.decode(errors="replace")).strip() if proc.returncode == 0 else ""
        ok = bool(text)
        self._log(task_id, started, ok, None if ok else err.decode(errors="replace")[-300:])
        if not ok and any(h in (out + err).decode(errors="replace").lower() for h in LIMIT_HINTS):
            self.db.set_setting("agy_brain_cooldown_until", time.time() + BRAIN_COOLDOWN_S)
        return text or None


AGENT_LABELS = {"claude-code": "Claude Code", "antigravity": "Antigravity (Google)", "codex": "ChatGPT/Codex",
                "free": "сильнейшие бесплатные модели"}
SUCCESSION = ("claude-code", "antigravity", "codex")  # strongest first, for the hardest work (upgrade control)


def successor(agents: list[CLIAgent], choice: str = "auto") -> tuple[str, list[str]]:
    """Who does the hardest coding now, and which agents to skip.

    choice: auto (Claude Code if it is on and not resting, else the next strongest that is on) or the name of one
    agent (claude-code | antigravity | codex) or free (only the free models). Returns (name, skip)."""
    on = {a.name: (a.allowed_now() if hasattr(a, "allowed_now") else a.is_on()) for a in agents}
    names = [n for n in SUCCESSION if n in on]
    if choice == "free":
        return "free", names
    if choice in on:
        if on[choice]:
            return choice, []
        choice = "auto"  # the chosen one is off or resting: fall back to the strongest available
    first = next((n for n in names if on[n]), "free")
    return first, ([] if first != "free" else names)


async def delegate(agents: list[CLIAgent], prompt: str, cwd: Path, task: dict, note,
                   skip: set[str] = frozenset()) -> tuple[AgentResult | None, list[str]]:
    """Try allowed agents in order; return (first success or None, names tried)."""
    tried: list[str] = []
    for a in agents:
        if a.name in skip or not a.allowed(task):
            continue
        tried.append(a.name)
        res = await a.run(prompt, cwd, task["id"])
        note(task["id"], "handoff", f"→ {a.name}: {'ok' if res.ok else ('лимит' if res.limited else 'ошибка')}")
        if res.ok:
            return res, tried
    return None, tried
