"""External coding agents through their official CLIs, under the owner's own logins on the server:

- Claude Code (`claude -p`, the owner's Claude subscription) — /claude on|off;
- GitHub Copilot (`copilot -p`, the owner's Copilot plan, e.g. Copilot Student) — /copilot on|off;
- ChatGPT / Codex (`codex exec`, "Sign in with ChatGPT", the owner's ChatGPT plan) — /gpt on|off.

The coding agent hands a task to the first enabled CLI; if it fails or hits a limit, the next one takes over,
and the free-model agent always finishes by running and checking the result in the sandbox.

Every agent works like a developer at a terminal: besides its file tools it gets KARA's terminal, the MCP
server app/sandbox_mcp.py, whose `run` tool executes bash in the isolated sandbox container (no secrets, only
the project folders) in the agent's own project folder. So agents run tests, install packages, read errors and
fix them until the tests pass. The CLIs themselves get an environment without the bot's secrets.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import monitor

# Tasks each agent works on right now (all its runs in this process) — «максимум» spreads tasks over the agents by it
RUNNING: dict[str, int] = {}
# «максимум» (app/services.py): returns how many tasks one agent may take at once, or None outside «максимум»
SPREAD_CAP = None


def running() -> dict[str, int]:
    return {k: v for k, v in RUNNING.items() if v > 0}


LIMIT_HINTS = ("limit", "quota", "rate", "exceeded", "usage", "лимит", "429", "credit")
REST_DEFAULT_S = 30 * 60
REST_MAX_S = 8 * 86400


def reset_after(text: str) -> float | None:
    """Seconds until a plan limit resets, when the CLI says so: «Resets in 151h47m55s», «try again in 2h 5m»,
    «retry after 90 seconds». None when it does not say."""
    t = (text or "").lower()
    m = re.search(r"(?:resets?|try again|retry)\s+(?:in|after)\s+((?:\d+\s*(?:d|h|m|s)[a-z]*\s*)+)", t)
    if not m:
        return None
    secs = sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
               for n, u in re.findall(r"(\d+)\s*(d|h|m|s)", m.group(1)))
    return float(secs) or None


def rest_for(text: str) -> float:
    """How long to leave an agent alone after a limit: until the stated reset, else REST_DEFAULT_S."""
    return min(REST_MAX_S, reset_after(text) or REST_DEFAULT_S)


TERMINAL_HINT = (
    "\n\nУ тебя есть терминал: инструмент `run` (MCP-сервер `sandbox`) выполняет bash-команды в изолированной "
    "Linux-песочнице прямо в этой папке проекта (Python, pip, node, npm, git; есть интернет для установки пакетов). "
    "Работай как разработчик: запускай программу и тесты сам, читай ошибки, исправляй и запускай снова, пока всё не "
    "заработает. Каждый вызов — новая оболочка в той же папке (файлы сохраняются, `cd` и переменные — нет). "
    "Не запускай интерактивные программы; серверы — только с `timeout N` или в фоне. Не говори, что проверил, "
    "если не запускал.")
BRUCE_HINT = (
    "\n\nЕщё у тебя есть инструменты KARA (тот же MCP-сервер `sandbox`): `server` — команда на самом сервере "
    "KARA (docker compose, логи, диск, git; всё, что меняет сервер, сначала спрашивает «Да» у владельца), "
    "`windows` — PowerShell на Windows-машине, `gpu_python` — Python на видеокарте, "
    "`kaggle` — видеокарта Kaggle и большая локальная модель на ней (status/start/stop/ask), "
    "`deepnote_python` — Python на машине Deepnote с 5 ГБ памяти (большие данные, графики), `ask_owner` — попросить владельца о том, что ты не можешь получить сам (ключ, логин и пароль, "
    "действие на сайте, ответ на вопрос), `bruce_chat` — написать "
    "живому KARA как владелец и проверить ответ, `wait` — дождаться долгой задачи. Ключи и .env не читай и не "
    "печатай. Если «Да» не дали — сделай иначе или напиши в отчёте, что нужно от владельца.")
BRUCE_TOOL_NAMES = ("server", "env", "windows", "gpu_python", "kaggle", "deepnote_python", "ask_owner", "bruce_chat", "wait")
SECRETS_HIDDEN = ("`env` — имена ключей из .env (list) и просьба владельцу записать ключ (set, он ответит «Да»). "
                  "Значений ключей ты не видишь; не пытайся их выведать. ")
SECRETS_VISIBLE = ("`env` — ключи из .env (list показывает и значения: владелец это разрешил) и просьба записать "
                   "ключ (set). Значения ключей используй только для нужного сервиса: не печатай их в отчётах, "
                   "коммитах, логах, тестах, не отправляй никуда, кроме того сервиса, и не пиши в файлы проекта. ")


def bruce_hint(secrets_on: bool) -> str:
    return BRUCE_HINT.replace("Ключи и .env не читай и не печатай. ",
                              SECRETS_VISIBLE if secrets_on else SECRETS_HIDDEN + "Сам .env не читай и ключи не печатай. ")
SANDBOX_MCP = Path(__file__).with_name("sandbox_mcp.py")



async def communicate_live(proc, lid: int, timeout_s: float) -> tuple[bytes, bytes]:
    """proc.communicate(), but the output also streams into the «Работа» view (monitor live entry `lid`) as it
    comes, so the owner sees what the agent is doing while it works. Raises TimeoutError like wait_for."""
    out, err = bytearray(), bytearray()

    async def pump(stream, buf: bytearray, field: str) -> None:
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            buf += chunk
            if lid:
                monitor.live_append(lid, chunk.decode(errors="replace"), field)

    readers = asyncio.gather(pump(proc.stdout, out, "output"), pump(proc.stderr, err, "output"))
    try:
        await asyncio.wait_for(asyncio.shield(readers), timeout=timeout_s)
        await proc.wait()
    except TimeoutError:
        readers.cancel()
        raise
    return bytes(out), bytes(err)

class Terminal:
    """KARA's terminal for the CLI agents: per-run MCP config pointing at the sandbox container.

    The sandbox sees the projects folder as its root, so a project folder is addressed relative to it; work
    outside it (the brains' empty scratch folders) gets a scratch folder in the sandbox instead."""

    def __init__(self, projects_dir: Path, url: str, token: str, conf_dir: Path):
        self.projects = Path(projects_dir).resolve()
        self.url, self.token, self.conf_dir = url, token, Path(conf_dir)
        self.bruce: dict | None = None  # {"url", "token"} of app/agent_tools.py, set at start-up

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    def sandbox_cwd(self, cwd: Path, task_id: int) -> str:
        try:
            return Path(cwd).resolve().relative_to(self.projects).as_posix() or "."
        except ValueError:
            return f"scratch/{task_id}"

    def config(self, cwd: Path, task_id: int, agent: str = "") -> Path | None:
        """Write the MCP server's config (0600), or None when there is no sandbox."""
        if not self.enabled:
            return None
        extra = {"bruce": self.bruce, "task": task_id, "agent": agent} if self.bruce else {}
        self.conf_dir.mkdir(parents=True, exist_ok=True)
        path = self.conf_dir / f"term-{task_id}-{time.time_ns()}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"url": self.url, "token": self.token, "cwd": self.sandbox_cwd(cwd, task_id), **extra}, f)
        return path

    @staticmethod
    def server(conf: Path) -> dict:
        return {"command": sys.executable, "args": [str(SANDBOX_MCP), str(conf)]}


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".upgrade", ".pytest_cache", "Library"}


def files_state(root: Path, limit: int = 5000) -> dict[str, float]:
    """Modification times of the project's files (to say which the agent changed)."""
    out: dict[str, float] = {}
    try:
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                p = Path(dirpath) / f
                try:
                    out[p.relative_to(root).as_posix()] = p.stat().st_mtime
                except OSError:
                    continue
                if len(out) >= limit:
                    return out
    except OSError:
        pass
    return out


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
        self.terminal: Terminal | None = None  # set by build_services

    def available(self) -> bool:
        return self.installed_enabled and shutil.which(self.path) is not None

    def is_on(self) -> bool:
        return self.available() and bool(self.db.get_setting(self.setting, True))

    def allowed(self, task: dict) -> bool:
        """May this agent work on this task now (switched on, not resting after a plan limit, its own policy)."""
        return self.is_on() and not self.resting()

    def rest_until(self) -> float:
        return float(self.db.get_setting(f"agent_rest_until:{self.name}", 0) or 0)

    def resting(self) -> bool:
        return time.time() < self.rest_until()

    def rest(self, text: str) -> None:
        """A plan limit: no point asking again until it resets (Antigravity said «Resets in 151h» and was
        retried every 30 minutes for days)."""
        self.db.set_setting(f"agent_rest_until:{self.name}", time.time() + rest_for(text))

    def set_on(self, on: bool) -> None:
        self.db.set_setting(self.setting, bool(on))

    def command(self, prompt: str, cwd: Path, term: Path | None = None) -> list[str]:
        raise NotImplementedError

    def term_config(self, cwd: Path, task_id: int) -> Path | None:
        return self.terminal.config(cwd, task_id, self.name) if self.terminal is not None else None

    def attach_terminal(self, cwd: Path, term: Path) -> None:
        """Agents that read MCP servers from a file in the project (Antigravity) put it there."""

    def detach_terminal(self, cwd: Path) -> None:
        pass

    def parse(self, out: str) -> str:
        return out

    HEARTBEAT_S = 60

    async def _heartbeat(self, cwd: Path, task_id: int, started: float) -> None:
        """The owner sees the agent work: every minute, its time so far and the files it has changed."""
        before = files_state(cwd)
        reported: set[str] = set()
        while True:
            await asyncio.sleep(self.HEARTBEAT_S)
            now = files_state(cwd)
            changed = sorted(p for p, m in now.items() if before.get(p) != m)
            new = [p for p in changed if p not in reported]
            reported.update(changed)
            mins = int((time.time() - started) // 60)
            text = (f"{self.name} работает {mins} мин" + (f"; изменены: {', '.join(new[:8])}"
                                                           + (f" и ещё {len(new) - 8}" if len(new) > 8 else "")
                                                           if new else ""))
            try:
                self.db.execute("INSERT INTO task_events(task_id, event, detail, at) VALUES(?,?,?,?)",
                                (task_id, "agent_step", text[:500], time.time()))
            except Exception:  # noqa: BLE001 — progress notes never break the agent
                pass

    def env(self) -> dict[str, str]:
        return clean_env()

    async def run(self, prompt: str, cwd: Path, task_id: int, timeout_s: int = 1800) -> AgentResult:
        started = time.time()
        term = self.term_config(cwd, task_id)
        env = self.env()
        if task_id:
            from .tasks import hints_block
            prompt += hints_block(self.db, task_id)
        if term:
            prompt += TERMINAL_HINT + (bruce_hint(bool(self.db.get_setting("agents_secrets", False)))
                                         if self.terminal and self.terminal.bruce else "")
            self.attach_terminal(cwd, term)
            env["MCP_TOOL_TIMEOUT"] = "3600000"  # Claude Code: an owner's «Да» or a GPU start takes minutes
        beat = asyncio.ensure_future(self._heartbeat(cwd, task_id, started))
        lid = monitor.live_start(model=self.name, source="agent", task_id=task_id, prompt=prompt)
        RUNNING[self.name] = RUNNING.get(self.name, 0) + 1
        try:
            proc = await asyncio.create_subprocess_exec(*self.command(prompt, cwd, term), cwd=str(cwd), env=env,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await communicate_live(proc, lid, timeout_s)
            except TimeoutError:
                proc.kill()
                self._log(task_id, started, False, "timeout")
                return AgentResult(self.name, False, "таймаут")
        finally:
            RUNNING[self.name] = max(0, RUNNING.get(self.name, 1) - 1)
            beat.cancel()
            monitor.live_end(lid)
            if term:
                self.detach_terminal(cwd)
                term.unlink(missing_ok=True)
        text, errs = out.decode(errors="replace"), err.decode(errors="replace")
        ok = proc.returncode == 0
        self._log(task_id, started, ok, None if ok else errs[-300:])
        monitor.record(self.db, model=self.name, task_id=task_id, source="agent", prompt=prompt,
                       output=self.parse(text) if ok else text, latency_ms=int((time.time() - started) * 1000),
                       ok=ok, error=None if ok else errs[-400:])
        if not ok:
            blob = (text + errs).lower()
            limited = any(h in blob for h in LIMIT_HINTS)
            if limited and self.name != "claude-code":  # Claude rests through its own reserve
                self.rest(text + errs)
            return AgentResult(self.name, False, (errs or text)[-500:], limited)
        if self.name == "antigravity" and denied_without_answer(text):
            return AgentResult(self.name, False, "agy: инструмент отклонён в headless-режиме, ответа нет")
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

    TOOLS = "Read,Write,Edit,MultiEdit,Glob,Grep,LS,TodoWrite,Task,WebSearch,WebFetch"

    def command(self, prompt: str, cwd: Path, term: Path | None = None) -> list[str]:
        cmd = [self.path, "-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
               "--allowedTools", self.TOOLS + (",mcp__sandbox__run" + "".join(
                   f",mcp__sandbox__{t}" for t in BRUCE_TOOL_NAMES) if term else "")]
        if term:  # its own Bash stays off: commands go to the isolated sandbox, not the bot's container
            cmd += ["--mcp-config", json.dumps({"mcpServers": {"sandbox": Terminal.server(term)}}),
                    "--strict-mcp-config", "--disallowedTools", "Bash"]
        return cmd

    def parse(self, out: str) -> str:
        try:
            return json.loads(out).get("result", "") or out
        except json.JSONDecodeError:
            return out


class CodexAgent(CLIAgent):
    name = "codex"
    setting = "codex_on"

    def command(self, prompt: str, cwd: Path, term: Path | None = None) -> list[str]:
        return [self.path, "exec", "--skip-git-repo-check", "--sandbox", "workspace-write",
                *codex_terminal_args(term, self.path), "-C", str(cwd), prompt]


_CODEX_FLAGS: dict[str, str] = {}


def codex_has_flag(path: str, flag: str) -> bool:
    """Whether this Codex CLI knows a flag (`codex exec --help`, read once per binary)."""
    if not _CODEX_FLAGS.get(path):
        # an empty answer (a slow start right after a restart) is not cached: it used to stick for the whole run,
        # so --trust was never passed again and every MCP command waited for a confirmation (tasks #89, #91)
        try:
            import subprocess
            _CODEX_FLAGS[path] = subprocess.run([path, "exec", "--help"], capture_output=True, text=True,
                                                timeout=60, env=clean_env()).stdout
        except (OSError, subprocess.SubprocessError):
            _CODEX_FLAGS[path] = ""
    return flag in _CODEX_FLAGS[path]


def codex_terminal_args(term: Path | None, path: str = "") -> list[str]:
    """Codex reads MCP servers from config overrides (TOML values; JSON strings and arrays are valid TOML).
    Codex 0.17x runs MCP tools only in a trusted project and otherwise waits for a confirmation nobody can give
    headless (found by the live self-improvement test, 05.12): the terminal is KARA's own sandbox, so trust it."""
    if not term:
        return []
    srv = Terminal.server(term)
    args = ["-c", f"mcp_servers.sandbox.command={json.dumps(srv['command'])}",
            "-c", f"mcp_servers.sandbox.args={json.dumps(srv['args'])}",
            "-c", "mcp_servers.sandbox.tool_timeout_sec=3600",  # an owner's «Да» or a GPU start takes minutes
            # Codex 0.174 asks before every MCP tool call, and `exec` has nobody to ask: «interactive approval is
            # unavailable in exec mode» (tasks #89, #91). The terminal is KARA's own sandbox (no keys), so approve.
            "-c", 'mcp_servers.sandbox.default_tools_approval_mode="approve"']
    if path and codex_has_flag(path, "--trust"):
        args.append("--trust")
    return args


class AntigravityAgent(CLIAgent):
    """Google Antigravity CLI (`agy`, successor of Gemini CLI) under the owner's Google AI plan (Google One).

    Headless `agy -p` is allowed by Google's terms and uses the plan's quota. Runs in --mode accept-edits:
    it edits files in the project folder and runs commands through KARA's terminal (the `sandbox` MCP server
    in the project's .agents/mcp_config.json, written for the run and removed afterwards). /agy on|off."""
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

    def command(self, prompt: str, cwd: Path, term: Path | None = None) -> list[str]:
        cmd = [self.path, "-p", prompt, "--output-format", "json", "--mode", "accept-edits"]
        if term:  # headless agy auto-denies MCP tools unless allowed; only KARA's own server, its own shell stays denied
            cmd += ["--settings", json.dumps({"permissions": {"allow": ["mcp(sandbox/*)"]}})]
        return cmd

    def attach_terminal(self, cwd: Path, term: Path) -> None:
        conf = Path(cwd) / ".agents" / "mcp_config.json"
        if conf.exists():  # the project's own config: keep its servers, add ours, restore it afterwards
            backup = conf.with_name("mcp_config.json.bruce-backup")
            shutil.copy2(conf, backup)
            try:
                data = json.loads(conf.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = {}
        else:
            data = {}
        data.setdefault("mcpServers", {})["sandbox"] = Terminal.server(term)
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def detach_terminal(self, cwd: Path) -> None:
        conf = Path(cwd) / ".agents" / "mcp_config.json"
        backup = conf.with_name("mcp_config.json.bruce-backup")
        if backup.exists():
            backup.replace(conf)
            return
        conf.unlink(missing_ok=True)
        try:
            conf.parent.rmdir()  # only if we made it and it is empty
        except OSError:
            pass

    def parse(self, out: str) -> str:
        """`agy -p --output-format json`: the answer under "response" (or "result"/"text"), the JSON either the
        whole output (maybe pretty-printed) or its last line."""
        text = out.strip()
        for cand in (text, text.splitlines()[-1] if text else ""):
            try:
                data = json.loads(cand)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(data, dict):
                for k in ("response", "result", "text", "output"):
                    if isinstance(data.get(k), str) and data[k].strip():
                        return data[k]
        return out


class CopilotAgent(CLIAgent):
    """GitHub Copilot CLI (`copilot -p`) under the owner's Copilot plan (Copilot Student from the GitHub Student
    Pack). The plan's monthly AI credits are small, so it stands third: after Claude Code and Antigravity, before
    ChatGPT/Codex. Its own shell is denied: commands go through KARA's terminal (`--additional-mcp-config`).
    Login once on the server (`copilot`, then /login) with HOME=var/copilot-home, or put the owner's own
    fine-grained token with the "Copilot Requests" permission into COPILOT_GITHUB_TOKEN. /copilot on|off."""
    name = "copilot"
    setting = "copilot_on"

    def __init__(self, db, path: str, installed_enabled: bool, home: str = ""):
        super().__init__(db, path, installed_enabled)
        self.home = home

    def env(self) -> dict[str, str]:
        env = clean_env()
        if self.home:
            Path(self.home).mkdir(parents=True, exist_ok=True)
            env["HOME"] = self.home
        token = os.environ.get("COPILOT_GITHUB_TOKEN")
        if token:  # only Copilot gets it, never the other agents
            env["COPILOT_GITHUB_TOKEN"] = token
        return env

    def command(self, prompt: str, cwd: Path, term: Path | None = None) -> list[str]:
        cmd = [self.path, "-p", prompt, "--allow-all-tools", "--deny-tool", "shell", "--no-ask-user"]
        if term:
            srv = {"type": "local", **Terminal.server(term), "tools": ["*"]}
            cmd += ["--additional-mcp-config", json.dumps({"mcpServers": {"sandbox": srv}})]
        return cmd


BRAIN_COOLDOWN_S = 30 * 60


class GPTBrain:
    """ChatGPT as KARA's "brain": understanding requests, chat answers, plans, summaries and reviews.

    Runs `codex exec` read-only in an empty folder under the owner's own ChatGPT login (no API key, no
    extra cost beyond the plan). Bulk work (writing files, plan steps) stays on the free models. If ChatGPT
    hits its plan limit or fails, KARA falls back to the free models and leaves ChatGPT alone for 30 minutes.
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
    def render(messages: list[dict[str, str]], terminal: bool = False) -> str:
        parts = []
        for m in messages:
            label = {"system": "ИНСТРУКЦИИ", "user": "ПОЛЬЗОВАТЕЛЬ", "assistant": "ТЫ РАНЬШЕ ОТВЕТИЛ"}.get(m["role"], m["role"])
            parts.append(f"### {label}\n{m['content']}")
        if terminal:
            parts.append("### ЗАДАНИЕ\nОтветь на последнее сообщение пользователя, следуя инструкциям. Если для "
                         "точного ответа нужно что-то посчитать, проверить кодом или посмотреть в интернете — "
                         "используй терминал: инструмент `run` (MCP-сервер `sandbox`, изолированная песочница). "
                         "Файлы не меняй. В ответе — только текст ответа.")
        else:
            parts.append("### ЗАДАНИЕ\nОтветь на последнее сообщение пользователя, следуя инструкциям. Только текст "
                         "ответа: не запускай команды и не меняй файлы.")
        return "\n\n".join(parts)

    async def ask(self, messages: list[dict[str, str]], task_id: int, timeout_s: int = 240) -> str | None:
        """ChatGPT's answer, or None (not active, limit, error) so the caller uses the free models."""
        if not self.active():
            return None
        self.workdir.mkdir(parents=True, exist_ok=True)
        out_file = self.workdir / f"answer-{task_id}-{time.time_ns()}.txt"
        term = self.codex.term_config(self.workdir, task_id)  # commands run in the sandbox, not here
        cmd = [self.codex.path, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
               *codex_terminal_args(term, self.codex.path), "-C", str(self.workdir), "--output-last-message", str(out_file),
               self.render(messages, terminal=bool(term))]
        started = time.time()
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(self.workdir), env=clean_env(),
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            monitor.live_model("chatgpt")
            try:
                out, err = await communicate_live(proc, monitor.CURRENT_LIVE.get(), timeout_s)
            except TimeoutError:
                proc.kill()
                self.codex._log(task_id, started, False, "brain timeout")
                return None
        except OSError as e:
            self.codex._log(task_id, started, False, f"brain: {e}")
            return None
        finally:
            if term:
                term.unlink(missing_ok=True)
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
                self.db.set_setting("brain_cooldown_until", time.time() + min(REST_MAX_S, reset_after(blob) or BRAIN_COOLDOWN_S))
            return None
        return text


AGY_BRAIN_DAILY = 10  # heavy thinking calls per 24 h; the rest of the Google One quota stays for coding


NO_TOOLS_HINT = ("\n\nВАЖНО: команды и инструменты сейчас недоступны (их запуск отклоняется). Ничего не запускай: "
                 "ответь сразу, в том формате, который просили, по тексту выше.")


def denied_without_answer(out: str) -> bool:
    """agy's JSON says a tool was denied and the answer is empty."""
    text = out.strip()
    for cand in (text, text.splitlines()[-1] if text else ""):
        try:
            data = json.loads(cand)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(data, dict):
            return bool(data.get("denied_actions")) and not str(data.get("response") or "").strip()
    return False


class AgyBrain:
    """Antigravity (Google One) for KARA's heaviest thinking: game design documents, the code of Unity games
    and its fixes, Blender/GIMP scripts, plans of big tasks (calls marked heavy=True).

    Everyday calls (chat, routing, judges) stay on the fast free models so they do not eat the plan's quota,
    and at most AGY_BRAIN_DAILY heavy calls a day go here, leaving the rest for coding in /deep and /code.
    On a limit or an error KARA falls back to the free models and leaves Antigravity alone for 30 minutes.
    /brain agy on|off (default off since 05.12: ChatGPT thinks, Antigravity's weekly quota goes to coding).
    """
    USAGE_NAME = "antigravity-brain"

    def __init__(self, db, agy: "AntigravityAgent", workdir: Path, daily: int = AGY_BRAIN_DAILY):
        self.db, self.agy, self.workdir, self.daily = db, agy, Path(workdir), daily

    def wanted(self) -> bool:
        return bool(self.db.get_setting("agy_brain", False))  # off by default: thinking goes to ChatGPT, the
        # weekly Google quota is kept for writing code (it ran out in two days when both shared it, 05.12)

    def set_wanted(self, on: bool) -> None:
        self.db.set_setting("agy_brain", bool(on))
        if on:
            self.db.set_setting("agy_brain_cooldown_until", 0)

    def used_today(self, now: float | None = None) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM usage WHERE provider=? AND at>?",
                          (self.USAGE_NAME, (now or time.time()) - 86400))
        return int(row["n"]) if row else 0

    def active(self) -> bool:
        return (self.wanted() and self.agy.is_on() and not self.agy.resting()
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
        term = self.agy.term_config(scratch, task_id)
        if term:
            self.agy.attach_terminal(scratch, term)
        prompt = GPTBrain.render(messages, terminal=bool(term))
        try:
            for attempt in (1, 2):
                proc = await asyncio.create_subprocess_exec(
                    *self.agy.command(prompt, scratch, term), cwd=str(scratch), env=self.agy.env(),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                monitor.live_model("antigravity")
                try:
                    out, err = await communicate_live(proc, monitor.CURRENT_LIVE.get(), timeout_s)
                except TimeoutError:
                    proc.kill()
                    self._log(task_id, started, False, "timeout")
                    return None
                # headless agy auto-denies its own shell and then answers with nothing: ask again without tools
                if attempt == 1 and proc.returncode == 0 and denied_without_answer(out.decode(errors="replace")):
                    prompt += NO_TOOLS_HINT
                    continue
                break
        except OSError as e:
            self._log(task_id, started, False, str(e)[:300])
            return None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            if term:
                term.unlink(missing_ok=True)
        text = self.agy.parse(out.decode(errors="replace")).strip() if proc.returncode == 0 else ""
        ok = bool(text)
        self._log(task_id, started, ok, None if ok else err.decode(errors="replace")[-300:])
        blob = (out + err).decode(errors="replace")
        if not ok and any(h in blob.lower() for h in LIMIT_HINTS):
            self.db.set_setting("agy_brain_cooldown_until", time.time() + min(REST_MAX_S, reset_after(blob) or BRAIN_COOLDOWN_S))
        return text or None


AGENT_LABELS = {"claude-code": "Claude Code", "antigravity": "Antigravity (Google)", "copilot": "GitHub Copilot",
                "codex": "ChatGPT/Codex", "free": "сильнейшие бесплатные модели"}
SUCCESSION = ("claude-code", "codex", "antigravity", "copilot")  # for the hardest work (upgrade control): Claude, then
# ChatGPT/Codex (most reliable, 48/48 on 05.12), then Antigravity and Copilot as spares (weekly / small limits)


def successor(agents: list[CLIAgent], choice: str = "auto") -> tuple[str, list[str]]:
    """Who does the hardest coding now, and which agents to skip.

    choice: auto (Claude Code if it is on and not resting, else the next strongest that is on) or the name of one
    agent (claude-code | antigravity | copilot | codex) or free (only the free models). Returns (name, skip)."""
    on = {a.name: (a.allowed_now() if hasattr(a, "allowed_now") else a.is_on() and not getattr(a, "resting", lambda: False)()) for a in agents}
    names = [n for n in SUCCESSION if n in on]
    if choice == "free":
        return "free", names
    if choice in on:
        if on[choice]:
            return choice, []
        choice = "auto"  # the chosen one is off or resting: fall back to the strongest available
    first = next((n for n in names if on[n]), "free")
    return first, ([] if first != "free" else names)


def _fingerprint(root: Path) -> dict[str, tuple[int, int]]:
    """Size and mtime of every file under root (outside tool folders): did the agent change anything at all?"""
    out = {}
    for f in Path(root).rglob("*"):
        if f.is_file() and not ({".upgrade", ".git", "__pycache__", "node_modules", ".venv", ".agents"} & set(f.parts)):
            st = f.stat()
            out[f.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def spread(agents: list[CLIAgent], prefer: str | None = None) -> tuple[list[CLIAgent], set[str]]:
    """«Максимум»: the least busy agents first (the order stays among equals) and the agents already working on
    as many tasks as the owner allows are left out, so parallel tasks go to different agents — and to the free
    models when every agent is full — instead of all queueing on the first one. The agent the owner chose for
    the task (prefer) is never left out. Outside «максимум»: the order as given. Returns (agents, full)."""
    try:
        cap = SPREAD_CAP() if SPREAD_CAP else None
    except Exception:  # noqa: BLE001 — the setting cannot be read: the usual order
        cap = None
    if not cap:
        return list(agents), set()
    full = {a.name for a in agents if a.name != prefer and RUNNING.get(a.name, 0) >= cap}
    ordered = sorted((a for a in agents if a.name not in full),
                     key=lambda a: (a.name != prefer, RUNNING.get(a.name, 0)))
    return ordered, full


async def delegate(agents: list[CLIAgent], prompt: str, cwd: Path, task: dict, note,
                   skip: set[str] = frozenset(), timeout_s: int = 1800,
                   must_change: bool = False, prefer: str | None = None) -> tuple[AgentResult | None, list[str]]:
    """Try allowed agents in order; return (first success or None, names tried).

    An agent that stops halfway (plan limit, error, timeout) may leave files half-changed: the next one is told
    who stopped and why, and continues that work in the same folder instead of starting over.
    In «максимум» the agents are spread (see spread()): a busy agent gives the task to a free one."""
    tried: list[str] = []
    stopped: list[str] = []
    agents, full = spread(agents, prefer)
    if full and not any(a.name not in skip and a.allowed(task) for a in agents):
        note(task["id"], "handoff", f"агенты заняты другими задачами ({', '.join(sorted(full))}) — "
                                    "задачу параллельно берут бесплатные модели")
    for a in agents:
        if a.name in skip or not a.allowed(task):
            continue
        tried.append(a.name)
        handoff = ""
        if stopped:
            handoff = ("\n\nПРОДОЛЖЕНИЕ ЧУЖОЙ РАБОТЫ: над этой задачей в этой же папке уже работали и остановились — "
                       + "; ".join(stopped) + ". Часть файлов может быть уже изменена. Сначала посмотри, что сделано "
                       "(прочитай изменённые файлы, запусти тесты), и доведи работу до конца, не начиная заново и не "
                       "ломая то, что уже сделано правильно.")
        note(task["id"], "agent_start", f"{AGENT_LABELS.get(a.name, a.name)} начал работу"
             + (" (продолжает за предыдущим)" if stopped else ""))
        before = _fingerprint(cwd) if must_change else None
        res = await a.run(prompt + handoff, cwd, task["id"], timeout_s)
        if res.ok and before is not None and _fingerprint(cwd) == before:
            # «готово» without a single changed file is a failure told politely (tasks #89, #91: Codex could not
            # run its tools and said so) — the next agent gets the job
            note(task["id"], "handoff", f"→ {a.name}: ничего не изменил")
            stopped.append(f"{AGENT_LABELS.get(a.name, a.name)} (ничего не изменил: {res.text[-200:].strip()})")
            continue
        why = "ok" if res.ok else ("лимит" if res.limited else "ошибка")
        note(task["id"], "handoff", f"→ {a.name}: {why}")
        if res.ok:
            return res, tried
        stopped.append(f"{AGENT_LABELS.get(a.name, a.name)} ({'закончился лимит' if res.limited else 'ошибка'}: "
                       f"{res.text[-200:].strip()})")
    return None, tried
