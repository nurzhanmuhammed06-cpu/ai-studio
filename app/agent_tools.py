"""KARA's own tools for the coding agents (Claude Code, Antigravity, Copilot, ChatGPT/Codex).

Next to the sandbox terminal (`run`), the agents' MCP server (app/sandbox_mcp.py) gets tools that reach KARA:

- `server`     — a command on the server itself (outside Docker) through the host service (app/host.py).
                 Looking (logs, disk, status) runs at once; anything else needs the owner's «Да» (asked in Telegram
                 and in the web app) unless the owner chose /agents server trust; /agents server off disables it.
- `env`        — `list` the names of the keys in .env (values only after /agents secrets on); `set NAME value`
                 asks the owner «Да» and writes the key into .env (the value stays out of tasks, history, logs).
- `windows`    — PowerShell on the Windows machine (the existing `remote` task: the VM is switched on if needed).
- `gpu_python` — Python on the GPU (the Kaggle worker): CUDA, torch; files written to ./out come back.
- `kaggle`     — the Kaggle GPU and the big local model on it (app/kaggle_llm.py): status, start, stop, ask.
- `deepnote_python` — Python on Deepnote's 5 GB CPU machine (app/deepnote.py): pandas, big data, plots.
- `ask_owner`  — ask the owner for what the agent cannot get itself (a key, a login and password, an action on a
                 site, an answer, a choice): a card in the web app «🙋 Просьбы» + a Telegram notice
                 (app/owner_requests.py). Keys go straight into .env; the agent never sees the value.
- `bruce_chat` — write to the live KARA as the owner would (in the web chat «🤖 Проверки агентов») and get
                 his answer: to check a change on the running bot. Commands that change permissions, keys or
                 KARA's settings are refused.
- `wait`       — wait for a task one of the tools above left running (an approval or a long job).

The MCP server runs as the agent's child inside the bot's container and calls this small HTTP server on
127.0.0.1 with a token that only lives in the per-run config file (0600, deleted after the run).
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from . import host

log = logging.getLogger(__name__)

PORT = 8790
WAIT_S = 240  # how long a tool waits for its task before handing back an id for `wait`
AGENT_CONV_TITLE = "🤖 Проверки агентов"
DONE = ("completed", "failed", "cancelled")
# what an agent may not say to KARA in the owner's name: permissions, keys, KARA's own settings and safety
FORBIDDEN = re.compile(
    r"^\s*/(agents|setenv|laptop|update|rollback|upgrade|mode|resume|pause|stop|answer|cancel|approvals|vm|copilot|"
    r"agy|antigravity|claude|codex|gpt|trust|secret|keys?|env|budget|spend|autopilot)\b"
    r"|^\s*[A-Z][A-Z0-9_]{2,63}\s*=|\.env\b|setenv|доверие|trust\b", re.I)


def _agent_label(task: dict[str, Any] | None, agent: str) -> str:
    who = agent or "агент"
    return f"{who} (задача #{task['id']})" if task else who


class AgentTools:
    def __init__(self, s, port: int = PORT):
        self.s = s
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self.runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def conf(self) -> dict[str, str]:
        """What the per-run MCP config carries (app/cli_agents.Terminal.config)."""
        return {"url": self.url, "token": self.token}

    # --- the HTTP side --------------------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application(client_max_size=2 * 1024 * 1024)
        app.router.add_post("/tool/{name}", self.call)
        return app

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app(), access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()
        log.info("agent tools on 127.0.0.1:%s", self.port)

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()

    async def call(self, request: web.Request) -> web.Response:
        if not secrets.compare_digest(request.headers.get("X-Token", ""), self.token):
            raise web.HTTPForbidden(text="bad token")
        try:
            args = await request.json()
        except ValueError:
            args = {}
        name = request.match_info["name"]
        if name == "note":  # the agent's terminal reports what it runs: the owner watches it live
            tid = int(args.get("task") or 0) if str(args.get("task") or "").isdigit() else 0
            if tid and self.s.tasks.get(tid):
                self.s.tasks.note(tid, "agent_step", host.mask(self.s, str(args.get("text") or ""))[:500])
            return web.json_response({"ok": True})
        fn = {"server": self.server, "windows": self.windows, "gpu_python": self.gpu_python,
              "kaggle": self.kaggle, "deepnote_python": self.deepnote_python, "bruce_chat": self.bruce_chat, "wait": self.wait, "env": self.env,
              "ask_owner": self.ask_owner}.get(name)
        if fn is None:
            raise web.HTTPNotFound(text="no such tool")
        caller = self.s.tasks.get(int(args.get("task") or 0)) if str(args.get("task") or "").isdigit() else None
        try:
            text, failed = await fn(args, caller)
        except Exception as e:  # noqa: BLE001 — the agent gets the reason, KARA keeps running
            log.exception("agent tool %s failed", name)
            text, failed = f"ошибка инструмента: {type(e).__name__}: {e}", True
        self.s.db.audit(f"agent:{args.get('agent') or '?'}", f"tool_{name}", "EXECUTE",
                        str(caller["id"] if caller else ""), "error" if failed else "ok")
        return web.json_response({"text": host.mask_for_agent(self.s, text)[-host.OUT_LIMIT:], "failed": failed})

    # --- tasks that run through the executor (approvals, the VM, the GPU) ----------------------------------
    def _task(self, request: str, kind: str, goal: str, caller: dict[str, Any] | None, **cp: Any) -> int:
        tid = self.s.tasks.create(request, kind=kind, goal=goal[:200], priority=1,
                                  parent_id=caller["id"] if caller else None)
        self.s.tasks.checkpoint(tid, {"quiet": True, **cp})  # the agent reports; the owner sees only questions
        self.s.executor.wake()
        return tid

    async def _await(self, tid: int, wait_s: float = WAIT_S, poll: float = 1.0) -> tuple[str, bool]:
        deadline = time.time() + max(1.0, min(float(wait_s), 900))
        while time.time() < deadline:
            t = self.s.tasks.get(tid) or {}
            if t.get("status") in DONE:
                if t["status"] == "completed":
                    return str(t.get("result") or "(пусто)"), str(t.get("result") or "").startswith("ОТКАЗ")
                return f"задача #{tid}: {t['status']}: {t.get('error') or ''}", True
            await asyncio.sleep(poll)
        t = self.s.tasks.get(tid) or {}
        why = "ждёт «Да» владельца" if t.get("status") == "waiting" else (t.get("status") or "идёт")
        return (f"задача #{tid} ещё не закончилась ({why}). Вызови wait с id={tid}, чтобы дождаться результата; "
                "пока можешь делать другое."), False

    async def server(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        cmd = str(a.get("command") or "").strip()
        if not cmd:
            return "пустая команда", True
        m = host.mode(self.s.db)
        if m == "off":
            return "ОТКАЗ: владелец выключил агентам доступ к серверу (/agents server off).", True
        timeout = float(a.get("timeout") or 120)
        if m == "trust" or host.is_look(cmd):
            r = await host.run(self.s, cmd, timeout)
            return f"exit code: {r['code']}\n{r['output']}", r["code"] != 0
        tid = self._task(f"сервер: {cmd[:300]}", "agent_host", "Команда на сервере: " + cmd[:150], caller,
                         cmd=cmd, timeout=timeout, agent=_agent_label(caller, str(a.get("agent") or "")))
        return await self._await(tid, WAIT_S + timeout)

    async def env(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        """`list`: the names of the keys in .env (their values too, only when the owner chose /agents secrets on).
        `set`: ask the owner to write a key into .env (his «Да»; the value never enters a task, history or log)."""
        action = str(a.get("action") or "list").lower()
        if host.mode(self.s.db) == "off":
            return "ОТКАЗ: владелец выключил агентам доступ к серверу (/agents server off).", True
        if action == "list":
            r = await host.run(self.s, host.ENV_VALUES_CMD if host.secrets_on(self.s.db) else host.ENV_NAMES_CMD, 30)
            note = "" if host.secrets_on(self.s.db) else "\n(значения скрыты; включить их может только владелец: /agents secrets on)"
            return (r["output"].strip() or "(.env пуст или недоступен)") + note, r["code"] != 0
        if action != "set":
            return "action: list или set", True
        name, value = str(a.get("name") or "").strip(), str(a.get("value") or "").strip()
        if not host.ENV_NAME.match(name) or not value or any(c.isspace() for c in value):
            return "нужны name (ЗАГЛАВНЫМИ, A-Z0-9_) и value без пробелов", True
        if host.AGENT_ENV_BLOCKED.match(name):
            return f"ОТКАЗ: {name} агенты не меняют (владелец, пароли и токены доступа к самому KARA).", True
        if not host.available(self.s.settings.data_dir):
            return "служба сервера не установлена: sudo bash scripts/install_updater.sh", True
        owners = list(getattr(self.s.settings, "owner_telegram_ids", []) or [])
        tid = self.s.tasks.create(f"записать {name} в .env на сервере", kind="setenv", goal=f"Ключ {name} (агент)",
                                  chat_id=owners[0] if owners else None, priority=0,
                                  parent_id=caller["id"] if caller else None)
        self.s.tasks.checkpoint(tid, {"name": name, "agent": _agent_label(caller, str(a.get("agent") or ""))})
        host.stash_secret(self.s.settings.data_dir, tid, value)
        self.s.executor.wake()
        text, failed = await self._await(tid, WAIT_S)
        return text, failed

    async def ask_owner(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        """A request to the owner. `wait` seconds (default 0): wait for the answer; otherwise return at once — the
        owner answers when he can, and `status` with the id says whether he did (and the answer, if not secret)."""
        from . import owner_requests as orq
        if str(a.get("action") or "") == "status":
            req = orq.get(self.s.db, int(a.get("id") or 0))
            if not req:
                return "нет такой просьбы", True
            ans = req["answer"] if req["kind"] not in ("secret", "login") else "(значение записано в .env)"
            return {"open": "владелец ещё не ответил", "done": f"сделано: {ans}", "declined": f"владелец не смог: {ans}",
                    "cancelled": "отменена"}.get(req["status"], req["status"]), False
        try:
            rid = orq.ask(self.s.db, str(a.get("kind") or "text"), str(a.get("title") or ""), why=str(a.get("why") or ""),
                          how=str(a.get("how") or ""), env=str(a.get("env") or ""), options=a.get("options") or None,
                          who=_agent_label(caller, str(a.get("agent") or "")),
                          task_id=None)
        except ValueError as e:
            return f"не получилось: {e}", True
        deadline = time.time() + max(0.0, min(float(a.get("wait") or 0), 900))
        while time.time() < deadline:
            req = orq.get(self.s.db, rid)
            if req and req["status"] != "open":
                return (await self.ask_owner({"action": "status", "id": rid}, caller))[0], False
            await asyncio.sleep(2)
        return (f"просьба #{rid} отправлена владельцу (веб-приложение «🙋 Просьбы» и Telegram). Он ответит, когда "
                f"сможет: проверь потом ask_owner action=status id={rid}. Пока делай то, что можно без этого."), False

    async def windows(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        cmd = str(a.get("command") or "").strip()
        if not cmd:
            return "пустая команда", True
        tid = self._task(cmd, "remote", "PowerShell (агент): " + cmd[:120], caller)
        return await self._await(tid)

    async def gpu_python(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        code = str(a.get("code") or "")
        if not code.strip():
            return "пустой код", True
        tid = self._task("python на видеокарте", "agent_gpu", "Python на видеокарте (агент)", caller,
                         code=code, timeout=int(a.get("timeout") or 1800))
        return await self._await(tid, 600)

    async def kaggle(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        kl = getattr(self.s, "kaggle_llm", None)
        if kl is None:
            return "Kaggle не подключён", True
        action = str(a.get("action") or "status")
        if action == "start":
            text = await kl.start()
            return text, text.startswith(("⛔", "🔴"))
        if action == "stop":
            return kl.stop("агент выключил"), False
        if action == "ask":
            prompt = str(a.get("prompt") or "").strip()
            if not prompt:
                return "пустой prompt", True
            if not kl.ready():
                return "модель на Kaggle не запущена: сначала action=start и подожди, пока status скажет «работает»", True
            r = await kl.chat(kl.model, [{"role": "user", "content": prompt}], 1500)
            return f"{r.get('text') or ''}\n\n({r.get('tok_s', '?')} ток/с)", False
        return kl.status(), False

    async def deepnote_python(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        from . import deepnote
        code = str(a.get("code") or "")
        if not code.strip():
            return "пустой код", True
        key = str(getattr(self.s.settings, "deepnote_api_key", "") or "")
        if not key:
            return "Deepnote не подключён: владелец задаёт ключ DEEPNOTE_API_KEY через /setenv", True
        if getattr(self, "deepnote", None) is None:
            self.deepnote = deepnote.Deepnote(key, self.s.db)
        r = await self.deepnote.run(code, float(a.get("timeout") or 900))
        tag = str(caller["id"]) if caller else str(int(time.time()))
        files = deepnote.save_images(self.s.settings.data_dir, tag, r["images"])
        text = (f"статус: {r['status']} ({r['seconds']} с)\n{r['text'][-12000:] or '(нет вывода)'}"
                + (("\nКартинки: " + ", ".join(files)) if files else ""))
        return text, bool(r["error"])

    async def bruce_chat(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        from . import web as webapp
        text = str(a.get("text") or "").strip()
        if not text:
            return "пустое сообщение", True
        if FORBIDDEN.search(text) or host.parse_env(text):
            return ("ОТКАЗ: агенты не меняют права, ключи и настройки KARA от имени владельца. "
                    "Опиши в отчёте, что должен сделать владелец."), True
        cid = agent_conv(self.s.db)
        chat = webapp.chat_of(cid)
        webapp.say_as(self.s.db, cid, "user", f"[{_agent_label(caller, str(a.get('agent') or ''))}] {text}")
        reply, tid = webapp.handle_text(self.s, chat, text, f"agent:{a.get('agent') or '?'}")
        if reply == webapp.TG_ONLY:
            reply, _ = await webapp.telegram_command(self.s, chat, text)
        self.s.executor.wake()
        if tid and not reply:  # a chat answer comes as the task's result
            reply, failed = await self._await(tid, float(a.get("wait") or 180))
        elif tid and a.get("wait"):
            done, failed = await self._await(tid, float(a["wait"]))
            reply = f"{reply}\n\n— результат задачи #{tid}:\n{done}"
        webapp.say_as(self.s.db, cid, "bruce", reply or "(пусто)", task_id=tid)
        return (reply or "(KARA ничего не ответил)") + (f"\n\n(задача #{tid}; дождаться: wait {tid})" if tid else ""), False

    async def wait(self, a: dict[str, Any], caller) -> tuple[str, bool]:
        try:
            tid = int(a.get("id"))
        except (TypeError, ValueError):
            return "нужен id задачи", True
        t = self.s.tasks.get(tid)
        # only tasks the agents' tools made (or KARA made for them) — not the owner's private ones
        if not t or (caller and t.get("parent_id") not in (caller["id"], None)):
            return f"нет такой задачи #{tid}", True
        return await self._await(tid, float(a.get("timeout") or 600))


def agent_conv(db) -> int:
    from . import web as webapp
    webapp.init(db)
    cid = db.get_setting("web_agent_conv")
    if cid and db.one("SELECT id FROM web_convs WHERE id=?", (int(cid),)):
        return int(cid)
    now = time.time()
    cid = db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES(?,?,?)",
                     (AGENT_CONV_TITLE, now, now)).lastrowid
    db.set_setting("web_agent_conv", cid)
    return cid


class AgentGpu:
    """Task `agent_gpu`: an agent's Python on the Kaggle GPU (worker/agent.py, op "python")."""

    def __init__(self, s):
        self.s = s

    def handlers(self) -> dict[str, Any]:
        return {"agent_gpu": self.handle}

    async def handle(self, task: dict[str, Any]) -> str:
        from .executor import PermanentError
        s = self.s
        task = s.tasks.get(task["id"]) or task
        cp = task.get("checkpoint") or {}
        if s.gpu is None:
            raise PermanentError("видеокарта не настроена (Kaggle): см. /gpu")
        payload = {"op": "python", "code": cp.get("code") or "", "timeout": int(cp.get("timeout") or 1800)}
        job = await s.gpu._job(task, payload, f"agent_gpu:{task['id']}", [])
        r = job.get("result") or {}
        if job["status"] != "done":
            raise PermanentError(f"видеокарта: {(job.get('error') or 'не выполнено')[:3000]}")
        out = Path(s.settings.data_dir) / "projects" / f"{task['id']}-gpu-python"
        saved = []
        src = s.workers.job_dir(job["id"]) if s.workers else None
        for name in r.get("outputs") or []:
            f = src / name if src else None
            if f and f.is_file():
                out.mkdir(parents=True, exist_ok=True)
                (out / f.name).write_bytes(f.read_bytes())
                saved.append(str(out / f.name))
        return (f"exit code: {r.get('exit_code')}\n--- stdout ---\n{(r.get('stdout') or '')[-8000:]}\n"
                f"--- stderr ---\n{(r.get('stderr') or '')[-4000:]}"
                + (("\nФайлы: " + ", ".join(saved)) if saved else ""))
