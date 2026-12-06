"""Bug finder: a service that goes looking for bugs on its own and hands them to bug control (app/bugs.py).

Bug control learns about errors when something already broke in front of the owner. Bug finder looks for them
first, like a tester: it uses KARA the way the owner does and checks every answer.
1. web app API — logs in with the owner's password and calls every page of the API (GET), with real ids;
   anything 5xx, a broken JSON or a slow answer is a bug;
2. web chat — in its own test chat it sends commands as the owner would (/help, /status, /tasks …, every
   read-only Telegram command), a file upload and download, a schedule created and deleted again;
3. the interface — headless Chromium opens the web app on a computer screen and on a phone, logs in, opens
   every tab; JavaScript errors, failed requests and server errors are bugs;
4. the data — tasks stuck "running", parents not woken after their sub-tasks, overdue queued tasks or
   schedules, plan items "in work" with no cycle: signs of bugs in the engine.
It never does anything irreversible: reads, and only the test chat, the test file and the test schedule it
creates (and removes). Each problem goes to bug control (source "finder"), which fixes code bugs by itself;
the report goes to the web app (the "🔎 Bug finder" chat and notifications) and, when something new is found,
to Telegram. It runs a few minutes after every start (a deploy may have broken something) and every
DEFAULT_EVERY_H hours; /bugs hunt runs it now.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import urlsplit

from . import bugs

log = logging.getLogger(__name__)

DEFAULT_EVERY_H = 6
FIRST_RUN_AFTER_S = 180
SLOW_S = 8.0
STUCK_RUNNING_S = 3 * 3600
OVERDUE_S = 30 * 60
SAFE_COMMANDS = ("/help", "/status", "/health", "/tasks", "/approvals", "/models", "/providers", "/usage",
                 "/budget", "/resources", "/trials", "/memory", "/workers", "/laptop", "/brain", "/bugs",
                 "/schedule", "/upgrade", "/claude_status", "/vm")
FAILED_REPLY = ("Команда не выполнилась", "Traceback", "Internal Server Error")
CONV_TITLE = "🔎 Bug finder"
UI_VIEWS = ("chat", "tasks", "plan", "monitor", "live", "models", "settings")
MANUAL = "по команде"
AFTER_START = "после запуска: проверяю новую версию"
TEST_CONV_TITLE = "🔎 Bug finder: проверка (удалится сама)"


def enabled(db) -> bool:
    return bool(db.get_setting("bugfinder_enabled", True))


def every_h(db) -> float:
    return float(db.get_setting("bugfinder_every_h", DEFAULT_EVERY_H) or DEFAULT_EVERY_H)


def last(db) -> dict[str, Any] | None:
    return db.get_setting("bugfinder_last")


def due(db, now: float | None = None, started_at: float = 0.0) -> bool:
    now = now or time.time()
    if not enabled(db):
        return False
    prev = last(db)
    if prev is None or float(prev.get("at") or 0) < started_at:  # first run after a start (deploy)
        return now - started_at >= FIRST_RUN_AFTER_S
    return now - float(prev["at"]) >= every_h(db) * 3600


class Finding(dict):
    """{area, what, detail, kind}: one problem the patrol found."""


class BugFinder:
    def __init__(self, s):
        self.s = s
        self.db = s.db
        self.findings: list[Finding] = []
        self._checked = 0
        self.notes: list[str] = []

    @property
    def checked(self) -> int:
        return self._checked

    def problem(self, area: str, what: str, detail: str = "", kind: str = "code") -> None:
        self.findings.append(Finding(area=area, what=what, detail=detail[:4000], kind=kind))

    # ---- 1. the API and 2. the web chat -------------------------------------------------------------------
    async def check_web(self) -> str | None:
        """Through a real HTTP server with the web app's own code: the API, the chat, uploads, schedules.
        Returns the server's URL for the browser check, or None (web app off)."""
        if not self.s.settings.web_password:
            self.notes.append("веб-приложение выключено (нет WEB_PASSWORD) — API и интерфейс не проверял")
            return None
        from aiohttp.test_utils import TestClient, TestServer

        from . import web
        from .worker_api import make_app
        app = make_app(self.s.workers, self.s.settings.worker_token or "", self.s.executor.wake,
                       webapp=web.WebApp(self.s))
        self._client = TestClient(TestServer(app))
        await self._client.start_server()
        c = self._client
        r = await c.post("/api/login", json={"password": self.s.settings.web_password})
        if r.status != 200:
            self.problem("web", "вход в веб-приложение с паролем владельца не работает", f"HTTP {r.status}")
            return str(c.make_url("/"))
        await self._get_all(c)
        await self._chat_and_files(c)
        return str(c.make_url("/"))

    async def _get(self, c, path: str) -> Any:
        self._checked += 1
        t0 = time.monotonic()
        try:
            r = await asyncio.wait_for(c.get(path), 60)
        except TimeoutError:
            self.problem("web", f"GET {path} не ответил за 60 с", kind="task")
            return None
        took = time.monotonic() - t0
        body = await r.text()
        if r.status >= 500:
            self.problem("web", f"GET {path} → ошибка сервера {r.status}", body[-1500:])
            return None
        if r.status >= 400:
            self.problem("web", f"GET {path} → {r.status}", body[-500:], kind="task")
            return None
        if took > SLOW_S and path not in ("/api/workers",):  # the VM's status may take a while
            self.problem("web", f"GET {path} отвечает {took:.0f} с (медленно)", kind="task")
        if path.startswith("/api/"):
            try:
                return json.loads(body)
            except ValueError:
                self.problem("web", f"GET {path} вернул не JSON", body[:500])
        return body

    async def _get_all(self, c) -> None:
        for path in ("/", "/sw.js", "/static/app.js", "/static/app.css", "/static/manifest.webmanifest",
                     "/api/me", "/api/convs", "/api/tasks", "/api/tasks?status=failed&top=1", "/api/feed", "/api/models",
                     "/api/calls", "/api/workers", "/api/system", "/api/settings", "/api/plan"):
            await self._get(c, path)
        t = self.db.one("SELECT id FROM tasks ORDER BY id DESC LIMIT 1")
        if t:
            await self._get(c, f"/api/tasks/{t['id']}")
        try:
            from . import monitor
            call = monitor.calls(self.db, limit=1)
            if call:
                await self._get(c, f"/api/calls/{call[0]['id']}")
        except Exception:  # noqa: BLE001
            pass
        b = self.db.one("SELECT id FROM bugs ORDER BY id DESC LIMIT 1")
        if b:
            await self._get(c, f"/api/bugs/{b['id']}")

    async def _chat_and_files(self, c) -> None:
        from . import web
        H = {"X-Bruce": "1"}
        r = await c.post("/api/convs", json={"title": TEST_CONV_TITLE}, headers=H)
        if r.status != 200:
            self.problem("web", "не создаётся чат в веб-приложении", f"HTTP {r.status}: {(await r.text())[-500:]}")
            return
        cid = (await r.json())["id"]
        try:
            for cmd in SAFE_COMMANDS:
                self._checked += 1
                try:
                    r = await asyncio.wait_for(c.post(f"/api/convs/{cid}/send", json={"text": cmd}, headers=H), 90)
                except TimeoutError:
                    self.problem("chat", f"команда {cmd} в веб-чате не ответила за 90 с", kind="task")
                    continue
                if r.status >= 500:
                    self.problem("chat", f"команда {cmd} в веб-чате → ошибка сервера {r.status}",
                                 (await r.text())[-1500:])
                    continue
                msgs = (await (await c.get(f"/api/convs/{cid}/messages")).json())["messages"]
                reply = next((m["text"] for m in reversed(msgs) if m["role"] == "bruce"), "")
                if not reply.strip():
                    self.problem("chat", f"команда {cmd} в веб-чате ничего не ответила")
                elif any(x in reply for x in FAILED_REPLY):
                    self.problem("chat", f"команда {cmd} в веб-чате падает", reply[:2000])
                elif "Команды:" in reply and "/deep" in reply and cmd != "/help":
                    self.problem("chat", f"команда {cmd} в веб-чате не распознана (показана справка)")
            # a file: upload, then download the same bytes
            self._checked += 1
            from aiohttp import FormData
            form = FormData()
            form.add_field("conv", str(cid))
            form.add_field("file", b"bug finder test\n", filename="bugfinder.txt", content_type="text/plain")
            r = await c.post("/api/upload", data=form, headers=H)
            if r.status != 200:
                self.problem("web", "загрузка файла в веб-чат не работает", f"HTTP {r.status}: "
                                                                          f"{(await r.text())[-800:]}")
            else:
                saved = (await r.json()).get("files") or []
                if saved:
                    r = await c.get("/api/file", params={"path": saved[0]})
                    if r.status != 200 or await r.read() != b"bug finder test\n":
                        self.problem("web", "загруженный файл не скачивается обратно", f"HTTP {r.status}")
            # a schedule: created (off) and deleted again
            self._checked += 1
            r = await c.post("/api/schedules", json={"text": "проверка bug finder", "repeat": "once",
                                                     "next_at": time.time() + 30 * 86400, "conv": cid}, headers=H)
            if r.status != 200:
                self.problem("web", "задание по расписанию не создаётся", f"HTTP {r.status}: "
                                                                        f"{(await r.text())[-800:]}")
            else:
                sid = (await r.json())["id"]
                await c.patch(f"/api/schedules/{sid}", json={"enabled": False}, headers=H)
                r = await c.delete(f"/api/schedules/{sid}", headers=H)
                if r.status != 200:
                    self.problem("web", "задание по расписанию не удаляется", f"HTTP {r.status}")
        finally:
            await c.delete(f"/api/convs/{cid}", headers=H)
            web.init(self.db)

    # ---- 3. the interface in a real browser ----------------------------------------------------------------
    async def check_ui(self, url: str | None) -> None:
        if not url:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            self.notes.append("браузера нет в контейнере (INSTALL_BROWSER=1) — интерфейс не проверял")
            return
        import os
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                                                  args=["--no-sandbox", "--disable-dev-shm-usage"])
                try:
                    for name, opts in (("компьютер", {"viewport": {"width": 1360, "height": 860}}),
                                       ("телефон", {"viewport": {"width": 390, "height": 844}, "is_mobile": True,
                                                    "has_touch": True, "device_scale_factor": 2})):
                        await self._ui_once(browser, url, name, opts)
                finally:
                    await browser.close()
        except Exception as e:  # noqa: BLE001 — no browser here is not KARA's bug
            self.notes.append(f"браузер не запустился: {type(e).__name__}: {str(e)[:200]}")

    async def _ui_once(self, browser, url: str, name: str, opts: dict[str, Any]) -> None:
        ctx = await browser.new_context(**opts)
        page = await ctx.new_page()
        errors: list[str] = []
        logged_in = {"v": False}
        page.on("pageerror", lambda e: errors.append(f"ошибка JavaScript: {str(e)[:400]}"))
        page.on("console", lambda m: errors.append(f"console: {m.text[:300]}")
                if m.type == "error" and (logged_in["v"] or "401" not in m.text) else None)
        def on_response(response) -> None:
            if response.status >= 500:
                path = urlsplit(response.url).path.lstrip("/")
                errors.append(f"{response.status} {response.request.method} {path[:120]}")

        page.on("response", on_response)
        try:
            self._checked += 1
            await page.goto(url, wait_until="load", timeout=60_000)
            await page.fill("#password", self.s.settings.web_password)
            await page.click("#loginForm button")
            await page.wait_for_selector("#app:not(.hidden)", timeout=20_000)
            logged_in["v"] = True
            for view in UI_VIEWS:
                self._checked += 1
                if opts.get("is_mobile"):
                    await page.click("#menuBtn")
                    await page.wait_for_timeout(250)
                await page.click(f".sidebar [data-view={view}]")
                await page.wait_for_timeout(900)
                if await page.locator(f"#view-{view}").is_hidden():
                    errors.append(f"вкладка «{view}» не открылась")
                    continue
                if await page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2"):
                    errors.append(f"вкладка «{view}» шире экрана (горизонтальная прокрутка)")
                if view == "tasks":  # the task card too: the most used window
                    await page.click('#taskFilter [data-f="all"]')
                    await page.wait_for_timeout(600)
                    row = page.locator("#taskList [data-open-task]").first
                    if await row.count():
                        self._checked += 1
                        await row.click()
                        await page.wait_for_selector("#modal:not(.hidden)", timeout=10_000)
                        await page.click("#modalClose")
        except Exception as e:  # noqa: BLE001
            errors.append(f"интерфейс не прошёл проверку: {type(e).__name__}: {str(e)[:300]}")
        finally:
            await ctx.close()
        for err in dict.fromkeys(errors):
            self.problem("ui", f"веб-приложение ({name}): {err[:200]}", err)

    # ---- 4. the data ----------------------------------------------------------------------------------------
    def check_data(self, now: float | None = None) -> None:
        now = now or time.time()
        db = self.db
        self._checked += 1
        busy = set(self.s.executor.running_ids())
        for t in db.all("SELECT id, kind, updated_at FROM tasks WHERE status='running' AND updated_at<?",
                        (now - STUCK_RUNNING_S,)):
            if t["id"] not in busy:
                self.problem("data", f"задача [{t['kind']}] висит в статусе «выполняется» больше "
                                     f"{STUCK_RUNNING_S // 3600} ч", f"задача #{t['id']}")
        for t in db.all("SELECT id, kind FROM tasks WHERE status='waiting' AND checkpoint NOT LIKE '%approval%' "
                        "AND checkpoint NOT LIKE '%input_request%'"):
            kids = db.all("SELECT status, updated_at FROM tasks WHERE parent_id=?", (t["id"],))
            if kids and all(k["status"] in ("completed", "failed", "cancelled") for k in kids) and \
                    max(k["updated_at"] for k in kids) < now - 600:
                self.problem("data", f"задача [{t['kind']}] ждёт подзадачи, которые давно закончились",
                             f"задача #{t['id']}")
        n = db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending' AND COALESCE(not_before,0)<? "
                   "AND updated_at<?", (now - OVERDUE_S, now - OVERDUE_S))["n"]
        running = db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running'")["n"]
        if n and not running and self.s.security.accepts_new_work():
            self.problem("data", f"очередь стоит: {n} задач ждут дольше {OVERDUE_S // 60} мин, а ничего не "
                                 "выполняется")
        try:
            from . import schedule
            for r in schedule.all_(db):
                if r["enabled"] and r["next_at"] and r["next_at"] < now - OVERDUE_S:
                    self.problem("data", "задание по расписанию просрочено и не запустилось",
                                 f"расписание {r['id']}: {r['title'][:100]}")
        except Exception as e:  # noqa: BLE001
            self.problem("data", "не читается расписание", f"{type(e).__name__}: {e}")
        from . import upgrade
        if any(i.get("status") == "working" for i in upgrade.plan(db)) and not db.one(
                "SELECT id FROM tasks WHERE kind='upgrade' AND status IN ('pending','running','waiting')"):
            upgrade.reconcile(db)
            if any(i.get("status") == "working" for i in upgrade.plan(db)):
                self.problem("data", "пункт плана улучшений «в работе», но цикла нет")

    # ---- the patrol -----------------------------------------------------------------------------------------
    async def patrol(self, reason: str = "плановый обход") -> dict[str, Any]:
        started = time.time()
        self._client = None
        try:
            url = await self.check_web()
            await self.check_ui(url)
        except Exception as e:  # noqa: BLE001 — the patrol itself must finish and report
            log.exception("bug finder: web check failed")
            self.problem("web", "проверка веб-приложения сама упала", f"{type(e).__name__}: {e}")
        finally:
            if self._client is not None:
                await self._client.close()
        try:
            self.check_data()
        except Exception as e:  # noqa: BLE001
            log.exception("bug finder: data check failed")
            self.problem("data", "проверка данных сама упала", f"{type(e).__name__}: {e}")
        new, seen = [], []
        before = {r["id"] for r in bugs.all_(self.db, None, 5000)}
        for f in self.findings:
            bid = bugs.record(self.db, f"{f['what']}\n{f['detail']}".strip(), where=f"finder/{f['area']}",
                              source="finder", kind=f["kind"])
            if bid:
                (seen if bid in before else new).append(bid)
        run = {"at": started, "took_s": round(time.time() - started, 1), "reason": reason, "checked": self.checked,
               "found": len(self.findings), "new": sorted(set(new)), "known": sorted(set(seen)),
               "notes": self.notes,
               "problems": [f"[{f['area']}] {f['what']}" for f in self.findings][:30]}
        self.db.set_setting("bugfinder_last", run)
        return run


def report(run: dict[str, Any]) -> str:
    when = time.strftime("%d.%m %H:%M", time.localtime(run["at"]))
    head = (f"🔎 Bug finder ({run['reason']}, {when}, {run['took_s']:g} с): проверено {run['checked']}, "
            + (f"найдено проблем: {run['found']} (новых ошибок: {len(run['new'])})." if run["found"]
               else "проблем не нашёл ✅"))
    lines = [head] + [f"• {p}" for p in run["problems"][:15]]
    if run["new"]:
        lines.append("Новые: " + ", ".join(f"B{b}" for b in run["new"]) + " — переданы в bug control (/bugs).")
    lines += [f"ℹ️ {n}" for n in run["notes"]]
    return "\n".join(lines)


def conv_chat(db) -> int:
    """The web chat where the finder's reports go."""
    from . import web
    web.init(db)
    cid = db.get_setting("bugfinder_conv")
    if not (cid and db.one("SELECT id FROM web_convs WHERE id=?", (int(cid),))):
        now = time.time()
        cid = db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES(?,?,?)",
                         (CONV_TITLE, now, now)).lastrowid
        db.set_setting("bugfinder_conv", cid)
    return web.chat_of(int(cid))


_running: dict[int, asyncio.Task] = {}


async def run_and_report(s, reason: str, *, tell=None, chat: int | None = None) -> dict[str, Any]:
    """One patrol, the report into the web app; `tell(text)` (Telegram) when it found something new."""
    from . import web
    run = await BugFinder(s).patrol(reason)
    text = report(run)
    web.say_in_chat(s.db, conv_chat(s.db), text)
    if web.is_web_chat(chat) and chat != conv_chat(s.db):
        web.say_in_chat(s.db, chat, text)
    if tell is not None and (run["new"] or reason == MANUAL):
        await tell(text)
    return run


def start(s, reason: str, *, tell=None, chat: int | None = None) -> bool:
    """Start a patrol in the background (from a command); False if one is already running."""
    key = id(s)
    if key in _running and not _running[key].done():
        return False
    _running[key] = asyncio.get_running_loop().create_task(run_and_report(s, reason, tell=tell, chat=chat))
    return True
