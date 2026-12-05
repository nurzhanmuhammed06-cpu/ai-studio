"""Entry point: python -m app.main"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import time
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from . import parallel
from .bot import build_dispatcher, notify_owner, set_commands
from .config import get_settings
from .azure_vm import remember_power, running_too_long
from .health import make_backup, problems, problems_to_report, snapshot
from .security import SecretMaskingFilter
from .services import build_services

log = logging.getLogger("ai_studio")


def setup_logging(level: str, secrets: list[str]) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(SecretMaskingFilter(secrets))
    logging.basicConfig(level=level, handlers=[handler], force=True)


async def periodic(s, bot: Bot) -> None:
    """Hourly: trial reminders, health problems; daily: backup."""
    owner = s.settings.owner_telegram_ids[0]
    last_backup = 0.0
    while True:
        try:
            for msg in s.resources.due_reminders():
                await tell_owner(s, bot, msg)
            p = problems_to_report(s, problems(snapshot(s)))
            if p:
                await tell_owner(s, bot, "⚠️ " + "; ".join(p))
            if s.vm is not None:
                try:
                    st = await s.vm.status()
                    remember_power(s.db, st.power)
                    note = running_too_long(s.db, time.time(), st.power, s.settings.azure_vm_reminder_h)
                    if note:
                        await tell_owner(s, bot, note)
                except Exception as e:  # noqa: BLE001
                    log.warning("azure vm check failed: %s", e)
            loop_time = asyncio.get_running_loop().time()
            if loop_time - last_backup > 86400 or last_backup == 0.0:
                path = make_backup(s)
                last_backup = loop_time
                log.info("backup written: %s", path)
        except Exception:  # noqa: BLE001
            log.exception("periodic job failed")
        await asyncio.sleep(3600)


async def mode_watch(s, bot: Bot, interval_s: float = 60) -> None:
    """Every minute: re-evaluate the operating mode (degraded operation / recovery, audit §11)."""
    owner = s.settings.owner_telegram_ids[0]
    while True:
        try:
            msg = s.modes.check()
            if msg:
                await tell_owner(s, bot, msg)
        except Exception:  # noqa: BLE001
            log.exception("mode watch failed")
        await asyncio.sleep(interval_s)


async def vm_watch(s, bot: Bot, interval_s: float = 300) -> None:
    """Every 5 min: switch the Azure VM off when KARA switched it on and remote work has stopped."""
    from .remote import idle_vm_check
    owner = s.settings.owner_telegram_ids[0]
    while True:
        try:
            msg = await idle_vm_check(s)
            if msg:
                await tell_owner(s, bot, msg)
        except Exception:  # noqa: BLE001
            log.exception("vm idle check failed")
        await asyncio.sleep(interval_s)


async def tell_owner(s, bot: Bot, text: str, *, web_chat: int | None = None) -> None:
    """A notice for the owner: Telegram, and the web app (its notifications chat and the web chat it concerns)."""
    from . import web
    web.broadcast(s, text, chat=web_chat)
    try:
        await bot.send_message(s.settings.owner_telegram_ids[0], text[:4000], parse_mode=None)
    except Exception:  # noqa: BLE001
        log.exception("telegram notice failed")


async def update_watch(s, bot: Bot, interval_s: float = 10) -> None:
    """Reports /update results (they arrive from the host service, often right after a restart)."""
    from . import self_update as su
    d = su.update_dir(s.settings.data_dir)
    owner = s.settings.owner_telegram_ids[0]
    warned = False
    while True:
        try:
            res = su.take_result(d)
            if res and res.get("action") == "update" and res.get("ok"):
                s.db.set_setting("upgrade_blocked", None)  # the code is merged: self-improvement may go on
                s.db.set_setting("upgrade_last_sync", time.time())
            if res and res.get("task") and res.get("action") == "update" and res.get("ok") and not res.get("changed"):
                res = None  # upgrade control's own sync found nothing new: nothing to tell
            if res:
                await tell_owner(s, bot, su.format_result(res), web_chat=s.db.get_setting("update_reply_chat"))
                s.db.set_setting("update_reply_chat", None)
            if su.stale_request(d) and not warned:
                warned = True
                (d / "request.json").unlink(missing_ok=True)
                await tell_owner(s, bot, "⚠️ Служба обновления на сервере не ответила.\n\n" + su.INSTALL_HELP,
                                 web_chat=s.db.get_setting("update_reply_chat"))
            elif not su.stale_request(d):
                warned = False
        except Exception:  # noqa: BLE001
            log.exception("update watch failed")
        await asyncio.sleep(interval_s)


async def schedule_watch(s, bot: Bot, interval_s: float = 20) -> None:
    """Scheduled tasks (app/schedule.py): start what is due; say so where the schedule was made."""
    from . import schedule, web
    owner = s.settings.owner_telegram_ids[0]
    while True:
        try:
            for sch, reply, tid in schedule.tick(s):
                if reply == web.TG_ONLY:  # a Telegram-only command (/vm start, /usage …): its own handler
                    reply, _ = await web.telegram_command(s, sch["chat_id"] or owner, sch["text"])
                note = f"🗓 По расписанию «{sch['title'][:80]}»" + (f"\n{reply}" if reply else f" → #{tid}")
                if web.is_web_chat(sch["chat_id"]):
                    web.say_in_chat(s.db, sch["chat_id"], note, tid)
                elif reply:
                    await bot.send_message(sch["chat_id"] or owner, note, parse_mode=None)
        except Exception:  # noqa: BLE001
            log.exception("schedule tick failed")
        await asyncio.sleep(interval_s)


async def bugfinder_watch(s, bot: Bot, interval_s: float = 60) -> None:
    """Bug finder (app/bug_finder.py): a patrol a few minutes after every start and every few hours."""
    from . import bug_finder

    async def tell(text: str) -> None:
        await tell_owner(s, bot, text)
    while True:
        await asyncio.sleep(interval_s)
        try:
            if not bug_finder.due(s.db, started_at=s.started_at) or not parallel.background_allowed(s.db):
                continue
            busy = s.db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running'")["n"]
            if busy:
                continue  # the owner's work first
            prev = bug_finder.last(s.db)
            first = prev is None or float(prev.get("at") or 0) < s.started_at
            await bug_finder.run_and_report(s, bug_finder.AFTER_START if first else "плановый обход", tell=tell)
        except Exception:  # noqa: BLE001
            log.exception("bug finder patrol failed")


async def selftest_watch(s, bot: Bot, interval_s: float = 900) -> None:
    """Self-diagnosis once a day (plan 6.3, app/selftest.py): the owner hears only about new problems."""
    from . import selftest
    await asyncio.sleep(1800)  # not in the busy minutes after a start (the bug finder patrols then)
    while True:
        try:
            busy = s.db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running'")["n"]
            if selftest.due(s.db) and not busy:
                msg = await selftest.daily(s)
                if msg:
                    await tell_owner(s, bot, msg)
        except Exception:  # noqa: BLE001
            log.exception("daily self-check failed")
        await asyncio.sleep(interval_s)


async def digest_watch(s, bot: Bot, interval_s: float = 300) -> None:
    """The morning report (plan 6.1, app/digest.py): once a day at 9:00 in the owner's time zone."""
    from . import digest
    while True:
        try:
            if digest.due(s):
                digest.mark_sent(s)  # first: a crash in the report must not repeat it every five minutes
                await tell_owner(s, bot, digest.build(s)[:4000])
        except Exception:  # noqa: BLE001
            log.exception("morning report failed")
        await asyncio.sleep(interval_s)


async def bench_watch(s, bot: Bot, interval_s: float = 1800) -> None:
    """KARA Bench once a week when idle (plan 4.1, app/bench.py): the models' scores feed the queue order."""
    from . import bench
    await asyncio.sleep(3600)
    while True:
        try:
            busy = s.db.one("SELECT COUNT(*) AS n FROM tasks WHERE status IN ('running','pending')")["n"]
            if bench.due(s.db) and not busy and parallel.background_allowed(s.db):
                await bench.run(s.router, s.db)
        except Exception:  # noqa: BLE001
            log.exception("bench failed")
        await asyncio.sleep(interval_s)


async def catalog_watch(s, interval_s: float = 6 * 3600) -> None:
    """Every 6 h: which models the providers still offer (/models); renamed or retired ones are paused."""
    await asyncio.sleep(120)
    while True:
        try:
            gone = await s.router.verify_catalog()
            if gone:
                log.warning("models missing from provider catalogs: %s", gone)
        except Exception:  # noqa: BLE001
            log.exception("catalog check failed")
        await asyncio.sleep(interval_s)


async def reflect_watch(s, interval_s: float = 600) -> None:
    """Self-reflection (app/reflect.py): once a day KARA reviews what went wrong and writes lessons."""
    from . import reflect
    await asyncio.sleep(interval_s)
    while True:
        try:
            if reflect.due(s.db):
                reflect.start_review(s)
        except Exception:  # noqa: BLE001
            log.exception("reflection tick failed")
        await asyncio.sleep(interval_s)


async def upgrade_watch(s, bot: Bot, interval_s: float = 300) -> None:
    """Upgrade control's schedule and the canary of its last change; bug control starts fixing the worst bug."""
    from . import bugs, upgrade
    owner = s.settings.owner_telegram_ids[0]
    while True:
        try:
            await upgrade.canary_probe(s)  # the synthetic canary: before tick() decides keep / revert
        except Exception:  # noqa: BLE001
            log.exception("synthetic canary failed")
        for tick in ((bugs.tick, upgrade.tick) if parallel.background_allowed(s.db) else (upgrade.tick,)):
            try:
                msg = tick(s)
                if msg:
                    await tell_owner(s, bot, msg)
            except Exception:  # noqa: BLE001
                log.exception("%s tick failed", tick.__module__)
        await asyncio.sleep(interval_s)


async def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.secret_values())
    if not settings.telegram_bot_token or not settings.owner_telegram_ids:
        log.error("TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_IDS обязательны (см. .env.example)")
        sys.exit(2)

    s = build_services(settings)
    from .bugs import BugLogHandler
    logging.getLogger().addHandler(BugLogHandler(s.db))  # exceptions anywhere in KARA → bug control
    requeued = s.tasks.recover()
    if requeued:
        log.info("recovered %d interrupted tasks: %s", len(requeued), requeued)

    bot = Bot(settings.telegram_bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    s.executor.notify = lambda task: notify_owner(bot, s, task)
    s.bot = bot
    from . import owner_requests

    def _request_notice(req):  # KARA asks the owner for help: a notice in Telegram and in the web app
        try:
            asyncio.get_running_loop().create_task(tell_owner(s, bot, owner_requests.notice(req)))
        except RuntimeError:
            pass
    owner_requests.NOTIFY = _request_notice
    dp = build_dispatcher(s)

    from .self_update import mark_booted, update_dir
    mark_booted(update_dir(settings.data_dir))  # the host updater waits for this before calling an update good
    s.executor.start()
    from . import kara_docs  # KARA's docs and code (no secrets) for every model with a terminal: /work/_kara
    asyncio.get_running_loop().run_in_executor(None, kara_docs.refresh, Path(__file__).resolve().parents[1],
                                               settings.data_dir / "projects")
    try:
        await s.agent_tools.start()  # the agents' server / Windows / GPU / live-chat tools (127.0.0.1 only)
    except OSError as e:
        log.warning("agent tools not started: %s", e)
    bg = asyncio.gather(periodic(s, bot), mode_watch(s, bot), vm_watch(s, bot), update_watch(s, bot),
                        upgrade_watch(s, bot), schedule_watch(s, bot), bugfinder_watch(s, bot),
                        reflect_watch(s), selftest_watch(s, bot), digest_watch(s, bot),
                        bench_watch(s, bot), catalog_watch(s))
    api = None
    if settings.worker_token or settings.web_password:
        from .worker_api import serve
        webapp = None
        if settings.web_password:
            from .web import WebApp
            webapp = WebApp(s)
            log.info("web app on :%s", settings.worker_api_port)
        from .enroll import core_url
        api = await serve(s.workers, settings.worker_token, settings.worker_api_port, on_change=s.executor.wake,
                          webapp=webapp, core_url=core_url(settings))
    try:
        try:
            await set_commands(bot)
            await bot.send_message(settings.owner_telegram_ids[0],
                                   f"🟢 KARA запущена. Моделей: {len(s.router.models)}. "
                                   f"Режим: {s.modes.mode.value}. "
                                   f"Восстановлено задач: {len(requeued)}.", parse_mode=None)
        except Exception as e:  # noqa: BLE001 — e.g. owner has not pressed /start yet
            log.warning("startup message not delivered (%s). Откройте бота и нажмите /start.", e)
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        bg.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bg
        if api is not None:
            await api.cleanup()
        await s.executor.stop()
        await s.router.aclose()
        if s.vm is not None:
            await s.vm.aclose()
        await bot.session.close()
        s.db.close()


async def supervise(main=run, *, base_delay_s: float = 5, max_delay_s: float = 300,
                    sleep=asyncio.sleep) -> None:
    """Keep the bot alive: if run() crashes (e.g. the network vanished during startup or a polling
    error escaped aiogram), wait with exponential backoff and start it again. A clean exit or
    SystemExit (bad config) stops the loop."""
    delay = base_delay_s
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await main()
            return
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            raise
        except Exception:  # noqa: BLE001
            log.exception("KARA crashed; restarting in %.0f s", delay)
        if asyncio.get_running_loop().time() - started > 600:
            delay = base_delay_s  # it ran fine for a while: start the backoff over
        await sleep(delay)
        delay = min(delay * 2, max_delay_s)


if __name__ == "__main__":
    asyncio.run(supervise())
