"""KARA on the server itself (the host, outside Docker), through the host service scripts/bruce_host.sh.

The bot (in its container) writes a request into var/host/<id>.req.json; a systemd path unit on the host runs
the service, which answers in var/host/<id>.out.json. Two kinds of request:

- cmd: a shell command run as the server's user in the repository folder (docker, logs, git, apt via sudo …).
  Coding agents reach it through their `server` tool (app/agent_tools.py). Looking (logs, disk, status) runs
  at once; anything else needs the owner's «Да» unless the owner switched to trust (/agents server trust).
- setenv: the owner's own key goes into .env (only after the owner's «Да»). The value travels in a separate
  0600 file that the service deletes; it never enters the task, the chat history, the logs or a model.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

MODES = ("ask", "trust", "off")
MODE_RU = {"ask": "спрашивать «Да» на всё, кроме просмотра", "trust": "без вопросов (полное доверие)",
           "off": "выключено"}
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
ENV_LINE = re.compile(r"^\s*([A-Z][A-Z0-9_]{2,63})\s*=\s*(\S+)\s*$")
OUT_LIMIT = 20_000
# looking around without changing anything: no shell operators, nothing about .env or keys
LOOK = re.compile(
    r"^\s*(docker\s+(ps|images|stats\s+--no-stream|logs|compose\s+(ps|logs|images|config\s+--services))"
    r"|df|free|uptime|uname|whoami|hostname|ls|pwd|du|cat|head|tail|wc|grep|find|ps|nvidia-smi|ip\s+a|ss\s+-\w+"
    r"|git\s+(status|log|diff|show|branch|remote\s+-v)|systemctl\s+(status|list-units|is-active)|journalctl"
    r"|tailscale\s+status|lsblk|top\s+-bn1)\b[^;&|`$<>\n]*$")
SECRET_HINT = re.compile(
    r"\.env|secret|token|password|passwd|\.ssh|\.aws|\.oci|credential|id_rsa|id_ed25519|auth\.json|\.netrc|"
    r"agy-home|copilot-home|\.claude|\.codex|var/(claude|codex)\b|environ|\.docker/config|"
    # the agents' logins live in var/*: only the work folders there are open for looking
    r"(^|[\s=/])var(/(?!projects|update|upgrade|workers|web|videos|imports|backups/?\s)[^\s]*|/?(\s|$))", re.I)
# arguments that turn a looking command into one that changes or deletes things, or hangs
CHANGES = re.compile(r"\s-(delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)\b|--output\b|--vacuum|--rotate|--flush|"
                     r"--relinquish|--setup-keys|\s-[a-zA-Z]*f\b(?=.*\btail\b)|^\s*tail\s+.*-[a-zA-Z]*[fF]|"
                     r"^\s*grep\s+(.*\s)?-[a-zA-Z]*[rR]|--recursive")


def host_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "host"


def available(data_dir: Path) -> bool:
    """The host service is installed (scripts/install_updater.sh writes this mark)."""
    return (host_dir(data_dir) / "installed").exists()


def mode(db) -> str:
    m = db.get_setting("agent_server", "ask")
    return m if m in MODES else "ask"


def set_mode(db, m: str) -> bool:
    if m not in MODES:
        return False
    db.set_setting("agent_server", m)
    return True


def is_look(cmd: str) -> bool:
    """Only looks, changes nothing, does not read keys: runs without asking."""
    return bool(LOOK.match(cmd)) and not SECRET_HINT.search(cmd) and not CHANGES.search(cmd)


def secrets_on(db) -> bool:
    """/agents secrets on: the agents may see the values of the keys (off by default)."""
    return bool(db.get_setting("agents_secrets", False))


def set_secrets(db, on: bool) -> None:
    db.set_setting("agents_secrets", bool(on))


def mask_for_agent(s, text: str) -> str:
    """What goes back to an agent: masked, unless the owner let the agents see keys (logs and the task's
    progress keep using `mask`)."""
    return text if secrets_on(s.db) else mask(s, text)


def mask(s, text: str) -> str:
    """No key the bot knows, and nothing that looks like a key, goes back to a model."""
    from .upgrade import SECRET_RE
    for v in (s.settings.secret_values() if hasattr(s.settings, "secret_values") else []):
        if v and len(v) >= 6:
            text = text.replace(v, "•••")
    text = SECRET_RE.sub("•••", text)
    return re.sub(r"(?im)^(\s*[A-Z][A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|PASS)[A-Z0-9_]*\s*=\s*)\S+", r"\1•••", text)


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def submit(data_dir: Path, kind: str, **fields: Any) -> str:
    d = host_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    rid = f"{int(time.time())}-{uuid.uuid4().hex[:8]}"
    _write(d / f"{rid}.req.json", {"id": rid, "kind": kind, "at": time.time(), **fields})
    return rid


def answer(data_dir: Path, rid: str) -> dict[str, Any] | None:
    p = host_dir(data_dir) / f"{rid}.out.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    p.unlink(missing_ok=True)
    return data


async def run(s, cmd: str, timeout: float = 120, poll: float = 1.0) -> dict[str, Any]:
    """Run a command on the host and wait for it: {"code", "output"} (output masked)."""
    data_dir = s.settings.data_dir
    if not available(data_dir):
        return {"code": -1, "output": "служба сервера не установлена: на сервере один раз выполните "
                                      "sudo bash scripts/install_updater.sh"}
    timeout = max(5.0, min(float(timeout or 120), 1800))
    rid = submit(data_dir, "cmd", cmd=cmd, timeout=int(timeout))
    deadline = time.time() + timeout + 90
    while time.time() < deadline:
        got = answer(data_dir, rid)
        if got is not None:
            return {"code": got.get("code"), "output": mask_for_agent(s, str(got.get("output") or ""))[-OUT_LIMIT:]}
        await asyncio.sleep(poll)
    (host_dir(data_dir) / f"{rid}.req.json").unlink(missing_ok=True)
    return {"code": -9, "output": "служба сервера не ответила вовремя"}


# --- the owner's keys into .env ---------------------------------------------------------------------------
def parse_env(text: str) -> tuple[str, str] | None:
    """`/setenv NAME value`, `setenv NAME value` or a bare `NAME=value` line → (NAME, value)."""
    t = text.strip()
    m = re.match(r"^/?setenv(@\w+)?\s+([A-Z][A-Z0-9_]{1,63})\s*[= ]\s*(\S+)\s*$", t, re.I)
    if m:
        return m.group(2).upper(), m.group(3)
    m = ENV_LINE.match(t)
    if m and any(h in m.group(1) for h in ("KEY", "TOKEN", "SECRET", "PASSWORD", "ID", "URL", "ENABLED", "_")):
        return m.group(1), m.group(2)
    return None


# an agent may ask for a key, never for what decides who the owner is or how KARA's own doors are locked
AGENT_ENV_BLOCKED = re.compile(r"^(OWNER|ADMIN|WEB_PASSWORD|WORKER_TOKEN|SANDBOX_TOKEN|TELEGRAM|BOT_TOKEN|AGENT_|HOST_)")
ENV_NAMES_CMD = "sed -nE 's/^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=.*/\\1/p' .env | sort"
ENV_VALUES_CMD = "sed -nE '/^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=/p' .env | sort"


def stash_secret(data_dir: Path, task_id: int, value: str) -> None:
    d = host_dir(data_dir) / "pending"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{task_id}.secret"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)


def drop_secret(data_dir: Path, task_id: int) -> None:
    (host_dir(data_dir) / "pending" / f"{task_id}.secret").unlink(missing_ok=True)


def start_setenv(s, chat_id: int, name: str, value: str, approved: bool = False) -> str:
    """The owner sent a key: park it (never in the task or the chat) and ask «Да» with buttons.
    approved: the owner typed it into KARA's request card himself — that is his «Да» already."""
    if not ENV_NAME.match(name) or not value or any(c.isspace() for c in value):
        return "Не понял ключ. Формат: /setenv ИМЯ значение (например: /setenv GROQ_API_KEY gsk_…)"
    if not available(s.settings.data_dir):  # say it now, not after a useless «Да»; the value is not kept
        return (f"🔑 {name} не записан: служба сервера ещё не установлена. На сервере один раз выполните\n"
                "sudo bash scripts/install_updater.sh\nи пришлите ключ снова. Значение я нигде не сохранил.")
    tid = s.tasks.create(f"записать {name} в .env на сервере", kind="setenv", goal=f"Ключ {name}",
                         chat_id=chat_id, priority=0)
    s.tasks.checkpoint(tid, {"name": name, **({"approvals": {"setenv": "yes"}} if approved else {})})
    stash_secret(s.settings.data_dir, tid, value)
    s.executor.wake()
    if approved:
        return f"🔑 Записываю {name} в .env (задача #{tid})."
    from .web import is_web_chat
    where = "в истории чата видно только имя" if is_web_chat(chat_id) else "сообщение с ключом удалено"
    return (f"🔑 Получил {name} ({where}, в память и журналы значение не попадёт). "
            f"Сейчас спрошу «Да» — после него запишу в .env и перезапущусь (задача #{tid}).")


class HostTasks:
    """Task handlers: `setenv` (the owner's key) and `agent_host` (an agent's command that needs «Да»)."""

    def __init__(self, s):
        self.s = s

    def handlers(self) -> dict[str, Any]:
        return {"setenv": self.handle_setenv, "agent_host": self.handle_agent_host}

    async def handle_setenv(self, task: dict[str, Any]) -> str:
        from . import approvals
        from .executor import Deferred, PermanentError
        s, tid = self.s, task["id"]
        task = s.tasks.get(tid) or task
        cp = task.get("checkpoint") or {}
        name = cp.get("name") or ""
        d = s.settings.data_dir
        if cp.get("rid"):
            got = answer(d, cp["rid"])
            if got is None:
                raise Deferred("жду службу сервера", time.time() + 3)
            if not got.get("ok"):
                raise PermanentError(f"не удалось записать {name}: {got.get('output') or 'ошибка'}")
            return f"✅ {name} записан в .env. KARA перезапускается, чтобы его увидеть (около минуты)."
        if not (host_dir(d) / "pending" / f"{tid}.secret").exists():
            raise PermanentError("значение ключа не найдено (бот перезапускался до «Да»?) — пришлите его ещё раз")
        if not available(d):
            drop_secret(d, tid)
            raise PermanentError("служба сервера не установлена: на сервере один раз выполните "
                                 "sudo bash scripts/install_updater.sh, потом пришлите ключ снова")
        who = cp.get("agent")
        q = (f"{who} просит записать ключ {name} в .env на сервере и перезапустить KARA. Значение вы не видите. Разрешить?"
             if who else f"Записать {name} в .env на сервере и перезапустить KARA?")
        if not approvals.ask(s.tasks, task, "setenv", q):
            drop_secret(d, tid)
            return f"Отменено: {name} не записан, значение удалено."
        rid = submit(d, "setenv", name=name, secret=f"pending/{tid}.secret", restart=True)
        s.tasks.update_checkpoint(tid, rid=rid)
        raise Deferred("записываю ключ", time.time() + 3)

    async def handle_agent_host(self, task: dict[str, Any]) -> str:
        from . import approvals
        s = self.s
        task = s.tasks.get(task["id"]) or task
        cp = task.get("checkpoint") or {}
        cmd, who = cp.get("cmd") or "", cp.get("agent") or "агент"
        if mode(s.db) == "off":
            return "ОТКАЗ: доступ агентов к серверу выключен владельцем (/agents server off)."
        if mode(s.db) == "ask" and not is_look(cmd):
            q = f"{who} хочет выполнить на сервере:\n{cmd[:1500]}\n\nРазрешить?"
            if not approvals.ask(s.tasks, task, "host", q):  # one command per task
                return "ОТКАЗ: владелец не разрешил эту команду. Сделай иначе или объясни в отчёте, что нужно."
        r = await run(s, cmd, float(cp.get("timeout") or 120))
        return f"exit code: {r['code']}\n{r['output']}"
