"""Coding agent (like Codex / Claude Code, on free models): `/code задача` or plain "напиши программу…".

The model works in a loop with tools over a project folder: list, read, write, edit files and run shell
commands. Commands run in the separate `sandbox` container (no secrets, only the project folders), so the
agent can install packages, run the program and its tests, read the errors and fix them. Each step is
saved to the checkpoint (a short log), so a model switch, a deferral or a restart continues the work.
Commands that reach outside (git push, publishing, uploads, deleting outside the project) need the owner's
"Да" in Telegram. The result is a zip of the folder plus a screenshot if it is a web page.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from . import approvals, critic
from .manager import pin_of
from .cli_agents import delegate
from .executor import Deferred, PermanentError
from .projects import detect_and_plan, make_zip, safe_path, strip_fences

MAX_STEPS = 30
MIN_QUALITY = 6
READ_LIMIT = 12_000
OBS_LIMIT = 4_000

OUTSIDE = re.compile(r"\bgit\s+push\b|\bnpm\s+publish\b|\btwine\s+upload\b|\bscp\b|\bssh\b|\brsync\b.*:|"
                     r"curl\b.*-X\s*(POST|PUT|DELETE|PATCH)|\bcurl\b.*(--data|-d\s)|\bgh\s+", re.I)

SYSTEM = (
    "Ты — агент-программист (как Codex или Claude Code). Работаешь в папке проекта на Linux (Python 3.13, "
    "Node.js, npm, git, build-essential). Выполняй задачу пользователя полностью: пиши код, запускай его и "
    "тесты, читай ошибки, исправляй, пока не заработает. Документация и код самой KARA (только чтение) — "
    "в /work/_kara (команда run: cat /work/_kara/INDEX.md). Каждый шаг отвечай ТОЛЬКО JSON одним действием:\n"
    '{"tool":"list","path":"."}\n{"tool":"read","path":"file"}\n'
    '{"tool":"write","path":"file","content":"полное содержимое"}\n'
    '{"tool":"edit","path":"file","old":"точный фрагмент","new":"замена"}\n'
    '{"tool":"run","cmd":"команда bash","timeout":120}\n'
    '{"tool":"done","summary":"что сделано, как запустить, что проверено — по-русски"}\n'
    "Добавляй поле \"why\". Не используй интерактивные команды и долгоживущие серверы (для проверки сервера "
    "запускай его в фоне с timeout). Не говори, что проверил, если не запускал. Если запуск команд недоступен — "
    "напиши код аккуратно и честно скажи в summary, что он не запускался."
)

DELEGATE_PROMPT = (
    "Выполни задачу в текущей папке проекта полностью: создай или измени нужные файлы, добавь тесты, если они "
    "уместны. Не публикуй и не отправляй ничего наружу. В конце кратко по-русски: что сделано и как запустить.\n\n"
    "Задача: {request}"
)


def parse_tool(raw: str) -> dict[str, Any]:
    text = raw.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("нет JSON-действия")
    a = json.loads(m.group(0))
    if a.get("tool") not in {"list", "read", "write", "edit", "run", "done"}:
        raise ValueError(f"неизвестный инструмент: {a.get('tool')}")
    return a


class Sandbox:
    def __init__(self, url: str, token: str, http: httpx.AsyncClient | None = None):
        self.url, self.token = url.rstrip("/"), token
        self.http = http or httpx.AsyncClient(timeout=None)

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    async def run(self, cwd: str, cmd: str, timeout: float = 120) -> dict[str, Any]:
        r = await self.http.post(f"{self.url}/run", headers={"X-Token": self.token},
                                 json={"cwd": cwd, "cmd": cmd, "timeout": timeout}, timeout=timeout + 30)
        r.raise_for_status()
        return r.json()


class CodeAgent:
    def __init__(self, manager, tasks, projects_dir: Path, sandbox: Sandbox, projects=None, agents=None):
        self.m = manager
        self.agents = list(agents or [])  # Codex / Claude Code CLIs: do the heavy edit first if switched on
        self.tasks = tasks
        self.base = Path(projects_dir)
        self.sandbox = sandbox
        self.projects = projects  # ProjectBuilder, for screenshots of web results

    @property
    def handlers(self):
        return {"code": self.handle_code}

    def _tree(self, root: Path, limit: int = 120) -> str:
        files = [f.relative_to(root).as_posix() for f in sorted(root.rglob("*"))
                 if f.is_file() and not any(p in f.parts for p in ("node_modules", ".git", "__pycache__", ".venv"))]
        more = f"\n… и ещё {len(files) - limit}" if len(files) > limit else ""
        return "\n".join(files[:limit]) + more or "(пусто)"

    def _dump(self, root: Path, limit: int = 30_000) -> str:
        parts, used = [], 0
        for f in sorted(root.rglob("*")):
            if not f.is_file() or any(p in f.parts for p in ("node_modules", ".git", "__pycache__", ".venv")):
                continue
            if f.suffix.lower() in (".png", ".jpg", ".zip", ".mp3", ".mp4", ".wav", ".pyc", ".ico"):
                continue
            body = f.read_text(encoding="utf-8", errors="replace")[: max(0, limit - used)]
            parts.append(f"=== {f.relative_to(root).as_posix()} ===\n{body}")
            used += len(body)
            if used >= limit:
                break
        return "\n\n".join(parts) or "(файлов нет)"

    async def handle_code(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        pid = cp.get("project") or tid  # work on an existing project folder or a new one
        root = self.base / str(pid)
        root.mkdir(parents=True, exist_ok=True)
        log: list[str] = list(cp.get("log") or [])
        last_obs = cp.get("obs") or ""
        summary = None
        if self.agents and not cp.get("delegated"):
            # A strong external agent (ChatGPT/Codex, Claude Code) writes the code first; the free-model loop
            # below then runs it in the sandbox, reads the errors and fixes them. If every CLI fails or hits a
            # limit, the free models do the whole job.
            prefer = cp.get("prefer_agent")
            skip = set(cp.get("skip_agents") or ())
            pin = pin_of(self.tasks, task)  # a model the owner chose in advance (scheduled task)
            if pin in ("claude-code", "antigravity", "copilot", "codex", "chatgpt"):
                prefer = "codex" if pin == "chatgpt" else pin
                if pin == "claude-code":
                    self.m.claude.approve(tid)
            elif pin:  # the free models (or one of them): no subscription agents
                skip |= {a.name for a in self.agents}
            agents = sorted(self.agents, key=lambda a: a.name != prefer) if prefer else self.agents
            res, tried = await delegate(agents, DELEGATE_PROMPT.format(request=task["request"]), root, task,
                                        self.tasks.note, skip=skip,
                                        timeout_s=int(cp.get("agent_timeout_s") or 1800),
                                        must_change=bool(cp.get("trust_agent")), prefer=prefer)
            if res:
                log.append(f"{res.agent}: написал код")
                if cp.get("trust_agent"):
                    # self-improvement: the parent runs the full exam, a fix round and a review itself — a second
                    # pass by the free models adds nothing and stalled on «нет доступной модели» (task #87)
                    self.tasks.update_checkpoint(tid, delegated=True, log=log)
                    return f"{res.agent}: {res.text[:3000]}\n\nШаги: {len(log)}"
                last_obs = (f"{res.agent} уже выполнил задачу в этой папке и сообщает:\n{res.text[:OBS_LIMIT]}\n\n"
                            "Теперь проверь: запусти программу и тесты, исправь ошибки, затем done.")
            elif tried:
                log.append(f"{', '.join(tried)}: не получилось (лимит или ошибка), продолжают бесплатные модели")
            self.tasks.update_checkpoint(tid, delegated=True, log=log, obs=last_obs[:OBS_LIMIT])
        max_steps = int(cp.get("max_steps") or MAX_STEPS)
        while len(log) < max_steps:
            pending = cp.pop("next", None)
            if pending:
                action = pending
            else:
                user = (f"Задача: {task['request']}\n\nЗапуск команд: {'доступен' if self.sandbox.enabled else 'НЕДОСТУПЕН'}\n"
                        f"Шаг {len(log) + 1} из {max_steps}.\n\nФайлы проекта:\n{self._tree(root)}\n\n"
                        + ("Предыдущие шаги:\n" + "\n".join(log[-12:]) + "\n\n" if log else "")
                        + (f"Результат последнего действия:\n{last_obs}" if last_obs else ""))
                try:
                    raw, _ = await self.m._ask(task, [{"role": "system", "content": SYSTEM},
                                                      {"role": "user", "content": user}],
                                               competency="coding", sensitive=False, allow_claude=False,
                                               max_tokens=8192, min_quality=MIN_QUALITY, timeout_s=180)
                except Deferred:
                    if not any(x.endswith(": написал код") for x in log):
                        raise  # nobody did the work yet: wait for a model
                    # a strong agent already wrote and ran it; only the extra check has no model right now
                    summary = "Код написал сильный агент; проверка бесплатными моделями пропущена (нет свободной модели)."
                    log.append("проверка бесплатными моделями пропущена: нет свободной модели")
                    break
                try:
                    action = parse_tool(raw)
                except (ValueError, json.JSONDecodeError) as e:
                    last_obs = f"Ошибка формата ответа: {e}. Ответь одним JSON-действием."
                    log.append("(неверный формат ответа)")
                    continue
            if action["tool"] == "done":
                if not cp.get("reviewed"):
                    cp["reviewed"] = True
                    self.tasks.update_checkpoint(tid, reviewed=True)
                    rv = await critic.review(self.m, task, task["request"],
                                             f"Отчёт агента: {action.get('summary', '')}\n\n{self._dump(root)}")
                    if rv and rv["fixes"] and rv["score"] < 9:
                        items = "\n".join(f"- {f['path']}: {f['what']}" for f in rv["fixes"])
                        last_obs = (f"Ревьюер оценил работу на {rv['score']}/10 и нашёл проблемы:\n{items}\n"
                                    "Исправь их, проверь запуском и снова вызови done.")
                        log.append(f"ревьюер: {rv['score']}/10, замечаний {len(rv['fixes'])}")
                        self.tasks.update_checkpoint(tid, log=log, obs=last_obs)
                        continue
                    if rv:
                        log.append(f"ревьюер: {rv['score']}/10, принято")
                summary = str(action.get("summary") or "Готово.")
                break
            if action["tool"] == "run" and OUTSIDE.search(str(action.get("cmd", ""))):
                key = approvals.short_key(f"{tid}|{action['cmd']}")
                self.tasks.update_checkpoint(tid, log=log, obs=last_obs, next=action)
                if not approvals.ask(self.tasks, task, key, f"Агент хочет выполнить команду, которая выходит "
                                                             f"за пределы песочницы:\n{action['cmd']}"
                                                             + (f"\nЗачем: {action['why']}" if action.get("why") else "")):
                    last_obs = "Владелец ответил «Нет» на эту команду. Сделай задачу без неё."
                    log.append(f"run {action['cmd'][:80]} → отклонено владельцем")
                    self.tasks.update_checkpoint(tid, log=log, obs=last_obs, next=None)
                    continue
            last_obs, line = await self._do(root, pid, action)
            log.append(line[:200])
            self.tasks.update_checkpoint(tid, log=log, obs=last_obs[:OBS_LIMIT], next=None)
        if summary is None:
            summary = f"Остановился после {max_steps} шагов, задача может быть не доделана."
        if cp.get("quiet"):  # a milestone of a deep project: the parent playtests and packs the result
            self.tasks.update_checkpoint(tid, log=log)
            return f"{summary}\n\nШаги: {len(log)}"
        z = make_zip(root, self.base / f"{pid}.zip")
        shot = None
        if self.projects and (root / "index.html").exists():
            plan = detect_and_plan(root, f"code-{pid}")
            shot, _ = await self.projects._run_and_shoot(task, pid, plan, task["request"])
        self.tasks.update_checkpoint(tid, zip=str(z), screenshot=shot, log=log)
        steps = "\n".join(f"{i}. {x}" for i, x in enumerate(log, 1))
        return f"{summary}\n\nШаги ({len(log)}):\n{steps}"

    async def _do(self, root: Path, pid: int, a: dict[str, Any]) -> tuple[str, str]:
        tool = a["tool"]
        try:
            if tool in ("read", "write", "edit", "list"):
                rel = safe_path(a.get("path") or ".") if (a.get("path") or ".") != "." else "."
                if rel is None:
                    return "Путь вне проекта запрещён.", f"{tool} {a.get('path')} → запрещено"
                target = root / rel
            if tool == "list":
                return self._tree(target if target.is_dir() else root), f"list {a.get('path', '.')}"
            if tool == "read":
                if not target.is_file():
                    return "Файл не найден.", f"read {rel} → нет файла"
                return target.read_text(encoding="utf-8", errors="replace")[:READ_LIMIT], f"read {rel}"
            if tool == "write":
                target.parent.mkdir(parents=True, exist_ok=True)
                content = strip_fences(str(a.get("content") or "")) if str(a.get("content", "")).lstrip().startswith("```") \
                    else str(a.get("content") or "")
                target.write_text(content, encoding="utf-8")
                return f"Записано {len(content)} символов.", f"write {rel} ({len(content)} симв.)"
            if tool == "edit":
                if not target.is_file():
                    return "Файл не найден.", f"edit {rel} → нет файла"
                body = target.read_text(encoding="utf-8", errors="replace")
                old = str(a.get("old") or "")
                if not old or body.count(old) != 1:
                    return (f"Фрагмент найден {body.count(old) if old else 0} раз(а); нужен ровно 1. "
                            "Прочитай файл и повтори точнее."), f"edit {rel} → фрагмент не найден"
                target.write_text(body.replace(old, str(a.get("new") or ""), 1), encoding="utf-8")
                return "Изменено.", f"edit {rel}"
            if tool == "run":
                cmd = str(a.get("cmd") or "")
                if not self.sandbox.enabled:
                    return "Запуск команд недоступен на этом сервере.", f"run {cmd[:80]} → недоступно"
                res = await self.sandbox.run(str(pid), cmd, float(a.get("timeout") or 120))
                obs = f"exit code {res['code']}\nSTDOUT:\n{res['stdout'][-OBS_LIMIT // 2:]}\nSTDERR:\n{res['stderr'][-OBS_LIMIT // 2:]}"
                return obs, f"run {cmd[:100]} → код {res['code']}"
        except (OSError, httpx.HTTPError) as e:
            if tool == "run":
                raise RuntimeError(f"песочница недоступна: {e}") from e  # retried later
            return f"Ошибка: {e}", f"{tool} → ошибка {type(e).__name__}"
        raise PermanentError(f"неизвестный инструмент {tool}")
