"""Telegram Control Center (§20). Only the owner(s) listed in OWNER_TELEGRAM_IDS can use it."""
from __future__ import annotations

import contextlib
import html
import re
import time
from pathlib import Path
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (BotCommand, CallbackQuery, ForceReply, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message, TelegramObject)

from . import approvals, host, parallel
from .azure_vm import POWER_RU, AzureVMError, remember_power
from .claude_reserve import ClaudeMode
from .health import problems, snapshot
from .dispatch import start_work
from .intent import quick_intent
from .manager import classify
from .memory import SECTIONS, SecretRefused
from .router import RouterMode
from .security import Permission, SystemMode
from .services import Services
from .tasks import PRIORITY_NAMES
from .tasks import Status as TaskStatus

log = logging.getLogger(__name__)
TG_LIMIT = 4000

PROJECT_ACCEPTED = (" Работаю на бесплатных моделях, без Claude: спланирую файлы, напишу их по одному, проверю "
                    "и пришлю архив. Это может занять 10–30 минут; если модели заняты, продолжу сам. "
                    "Ход работы: /task ID")

VIDEO_ACCEPTED = (" Без Claude: напишу сценарий, озвучу, сделаю слайды и смонтирую MP4 с обложкой. "
                  "Обычно 5–15 минут. Ход работы: /task ID")

STATUS_ICON = {"pending": "🕓", "running": "⚙️", "paused": "⏸", "waiting": "⏳",
               "failed": "❌", "completed": "✅", "cancelled": "🚫"}

HELP = """<b>KARA</b> · Autonomous AI Studio
Просто напишите, что нужно сделать — я создам задачу и пришлю результат.

<b>Система</b>: /ping · /status /health /stop /resume /emergency_stop · /update (обновить KARA с GitHub) · /upgrade — самоулучшение (on/off, now, idea) · /bugs — ошибки: KARA сама их находит и исправляет
<b>Задачи</b>: /tasks /queue /task ID /cancel ID /pause ID /resume_task ID · /schedule — по расписанию (каждый день 9:00 …)
<b>Мозг KARA</b>: /brain gpt · /brain free (кто понимает запросы, отвечает и планирует) · /brain agy on|off (Antigravity для тяжёлых задач)
<b>Модели</b>: /model (выбрать кнопкой) /models /providers /model_mode [режим] /usage
<b>Сильные агенты</b> (ваши подписки): /agy on|off (Antigravity, Google One) · /copilot on|off (GitHub Copilot) · /gpt on|off (ChatGPT/Codex) · /claude on|off (Claude Code)
Кто пишет код при самоулучшении: /upgrade agent auto|claude|agy|copilot|gpt|free
Агенты на сервере: /agents server ask|trust|off · ключ в .env: /setenv ИМЯ значение (или строкой ИМЯ=значение)
<b>Claude Code тонко</b>: /claude_status /claude_reserve /claude_balanced /claude_unrestricted /claude_approve ID
<b>Ресурсы</b>: /resources /trials /budget /accounts
<b>Игра как студия</b> (этапы, плейтест, часы работы): /deep описание — или просто «сделай игру …»
<b>Огромный проект на дни</b> (своя AI-студия, платформа): /mega описание
<b>Быстрый проект</b>: /project описание · /project_edit ID правка
<b>Ролик</b> (озвучка, слайды, монтаж): /video тема
<b>Программист</b>: /code задача (пишет, запускает, тестирует, исправляет)
<b>Браузер</b>: /web задача (сайты, клики, формы; важное — только после вашего «Да»)
<b>Подтверждения</b>: /approvals (вопросы с кнопками «Да / Нет») · /answer ID текст (например, капча)
<b>Свои проекты</b>: /import (список архивов на сервере) · /import имя
<b>Windows-машина Azure</b>: /vm (статус) · /vm start · /vm stop (KARA и сам включает её под задачу и выключает после)
<b>Монтаж</b>: пришлите видео/фото/музыку (попадут в корзину /bin) → /edit что сделать · /recut ID правки · /trailer ID_игры — трейлер Unity-игры
Стоки (Pixabay) монтажёр ищет сам; мемы (GIPHY) — если попросите: «/edit … с мемами»
<b>Видеокарта Kaggle</b> (бесплатно, включается сама): /gen картинка нейросетью · /music музыка · фото с подписью «увеличь» · видео/аудио с подписью «субтитры» · /gpu · /kaggle большая локальная ИИ (Qwen 35B)
<b>Рабочие</b>: /workers · /laptop (ваш ноутбук: on/ask/off) · /win команда (PowerShell на Windows-машине) · /pc задача (KARA сама кликает и печатает на экране Windows-машины)
<b>Unity · Blender · Photoshop/GIMP</b>: /unity игра · /blender сцена · /image картинка — или просто «сделай в юнити …»
<b>Память</b>: /memory [раздел] /remember [раздел:] текст /forget ID /new (новый диалог)

Приоритет можно указать в начале: <code>!p0 срочно ...</code> или <code>!p3 ...</code>
Большую задачу разбить на шаги: <code>!plan ...</code> (длинные списки разбиваются сами)"""

BOT_COMMANDS = [
    ("ping", "Проверить доступность"), ("status", "Состояние системы"), ("tasks", "Последние задачи"), ("queue", "Очередь"),
    ("health", "Здоровье сервера"), ("update", "Обновить KARA"), ("model", "Выбрать ИИ-модель"), ("models", "Доступные модели"), ("providers", "Состояние провайдеров"), ("usage", "Использование моделей"),
    ("deep", "Игра как студия: этапы и плейтест"), ("mega", "Огромный проект на дни"), ("project", "Быстрый проект"), ("video", "Ролик для YouTube"), ("web", "Задача в браузере"), ("code", "Агент-программист"), ("approvals", "Ждут вашего «Да»"), ("vm", "Windows-машина Azure"), ("unity", "Игра на Unity"), ("blender", "Сцена в Blender"), ("image", "Картинка в Photoshop/GIMP"), ("win", "Команда на Windows-машине"), ("pc", "Управлять экраном Windows"), ("edit", "Смонтировать видео"), ("bin", "Монтажная корзина"), ("recut", "Перемонтировать"), ("trailer", "Трейлер Unity-игры"), ("upgrade", "Самоулучшение"), ("bugs", "Ошибки и их авто-исправление"), ("self", "KARA о себе: факты и уроки"), ("selftest", "Самопроверка сервера"), ("report", "Отчёт за сутки"), ("bench", "Экзамен моделей (KARA Bench)"), ("reflect", "Разобрать неудачи сейчас"), ("laptop", "Мой ноутбук: можно ли брать"), ("gen", "Картинка нейросетью"), ("music", "Музыка нейросетью"), ("gpu", "Видеокарта Kaggle"), ("kaggle", "Локальная ИИ на Kaggle"), ("workers", "Рабочие"), ("resources", "Ресурсы"), ("trials", "Сроки trial"), ("budget", "Бюджет"),
    ("memory", "Что я помню"), ("new", "Начать новый диалог"), ("accounts", "Аккаунты и ключи"),
    ("agents", "Агенты на сервере: ask/trust/off"), ("setenv", "Записать ключ в .env"), ("req", "Просьбы KARA ко мне"),
    ("schedule", "Задания по расписанию"), ("brain", "Мозг: ChatGPT или бесплатные"), ("agy", "Antigravity вкл/выкл"), ("copilot", "GitHub Copilot вкл/выкл"), ("gpt", "ChatGPT/Codex вкл/выкл"), ("claude", "Claude Code вкл/выкл"), ("claude_status", "Claude Code"), ("emergency_stop", "Аварийная остановка"), ("help", "Помощь"),
]


class OwnerOnly(BaseMiddleware):
    def __init__(self, s: Services):
        self.s = s

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        user = getattr(event, "from_user", None)
        uid = user.id if user else None
        if not self.s.security.is_owner(uid):
            self.s.db.audit(f"tg:{uid}", "message", Permission.READ, None, "denied: not owner")
            return None  # silence for strangers
        return await handler(event, data)


def chunks(text: str, n: int = TG_LIMIT) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


def parse_priority(text: str) -> tuple[int, str]:
    t = text.strip()
    low = t.lower()
    for p in range(4):
        tag = f"!p{p}"
        if low.startswith(tag):
            return p, t[len(tag):].strip()
    return 2, t


def _mask(key: str) -> str:
    if key in ("", "ollama"):
        return "локально" if key == "ollama" else "—"
    return f"…{key[-4:]}" if len(key) > 12 else "***"


def _id(cmd: CommandObject) -> int | None:
    try:
        return int((cmd.args or "").strip())
    except ValueError:
        return None


def build_router(s: Services) -> Router:
    r = Router()
    r.message.middleware(OwnerOnly(s))

    @r.message(Command("ping"))
    async def ping(m: Message):
        await m.answer("pong")

    @r.message(Command("start", "help"))
    async def help_(m: Message):
        await m.answer(HELP)

    @r.message(Command("status"))
    async def status(m: Message):
        h = snapshot(s)
        c = h["tasks"]
        await m.answer(
            f"<b>Режим</b>: {h['mode']}" + (f" · {h['operating_mode']}" if h['operating_mode'] != h['mode'] else "") + "\n"
            f"<b>Модели</b>: {h['model_mode']} · настроено {h['models_configured']}\n"
            f"<b>Мозг</b>: {html.escape(s.manager.brain.status()) if s.manager.brain else '—'}\n"
            f"<b>Claude Code</b>: {h['claude_mode']} · {'доступен' if h['claude_available'] else 'не подключён'}\n"
            f"<b>Задачи</b>: в очереди {c.get('pending', 0)}, выполняются {c.get('running', 0)}, "
            f"ждут {c.get('waiting', 0)}, готово {c.get('completed', 0)}, ошибки {c.get('failed', 0)}\n"
            f"<b>Аптайм</b>: {h['uptime_s'] // 3600} ч {h['uptime_s'] % 3600 // 60} мин"
        )

    @r.message(Command("health"))
    async def health(m: Message):
        h = snapshot(s)
        p = problems(h)
        await m.answer(
            f"Диск: свободно {h['disk_free_gb']} ГБ ({h['disk_used_pct']}% занято)\n"
            f"RAM: доступно {h['mem_available_gb']} / {h['mem_total_gb']} ГБ\nLoad 1m: {h['load_1m']}\n"
            + ("⚠️ " + "; ".join(p) if p else "✅ Проблем не обнаружено")
        )

    @r.message(Command("stop"))
    async def stop(m: Message):
        s.security.set_mode(SystemMode.MAINTENANCE, f"tg:{m.from_user.id}")
        await m.answer("⏸ Новые задачи не берутся (MAINTENANCE). Текущие доработают. /resume — продолжить.")

    @r.message(Command("resume"))
    async def resume(m: Message):
        s.security.set_mode(SystemMode.FULL_AUTONOMY, f"tg:{m.from_user.id}")
        s.executor.wake()
        await m.answer("▶️ Система работает (FULL_AUTONOMY).")

    @r.message(Command("emergency_stop"))
    async def emergency(m: Message):
        s.security.set_mode(SystemMode.EMERGENCY_STOP, f"tg:{m.from_user.id}")
        s.executor.cancel_all_running()
        await m.answer("🛑 EMERGENCY STOP: все выполняющиеся задачи прерваны, новые не берутся. /resume — снять.")

    @r.message(Command("tasks", "queue"))
    async def tasks(m: Message, command: CommandObject):
        statuses = ["pending", "running", "waiting", "paused"] if command.command == "queue" else None
        rows = s.tasks.list(statuses, limit=15)
        if not rows:
            await m.answer("Задач нет.")
            return
        lines = [f"{STATUS_ICON.get(t['status'], '•')} <b>#{t['id']}</b> {PRIORITY_NAMES[t['priority']]} "
                 f"{html.escape(t['goal'][:60])}" for t in rows]
        await m.answer("\n".join(lines))

    @r.message(Command("task"))
    async def task(m: Message, command: CommandObject):
        tid = _id(command)
        t = s.tasks.get(tid) if tid else None
        if not t:
            await m.answer("Использование: /task ID")
            return
        body = t["result"] or t["error"] or ""
        cp = t.get("checkpoint") or {}
        if t["kind"] == "project" and cp.get("plan") and t["status"] != "completed":
            files = cp["plan"]["files"]
            body = (f"Проект «{cp['plan']['name']}»: написано файлов {len(cp.get('done') or [])} из {len(files)}\n"
                    + body)
        text = (f"{STATUS_ICON.get(t['status'], '')} <b>#{t['id']}</b> · {t['status']} · "
                f"{PRIORITY_NAMES[t['priority']]} · попыток {t['attempts']}\n"
                f"<i>{html.escape(t['request'][:300])}</i>\n\n{html.escape(body)}")
        for part in chunks(text):
            await m.answer(part)

    @r.message(Command("cancel"))
    async def cancel(m: Message, command: CommandObject):
        tid = _id(command)
        if tid and s.tasks.cancel(tid):
            s.executor.cancel_running(tid)
            await m.answer(f"🚫 Задача #{tid} отменена.")
        else:
            await m.answer("Не получилось: проверьте ID и статус задачи.")

    @r.message(Command("pause"))
    async def pause(m: Message, command: CommandObject):
        tid = _id(command)
        ok = bool(tid) and s.tasks.pause(tid)
        await m.answer(f"⏸ Задача #{tid} на паузе." if ok else "На паузу можно поставить только ожидающую задачу.")

    @r.message(Command("resume_task"))
    async def resume_task(m: Message, command: CommandObject):
        tid = _id(command)
        ok = bool(tid) and s.tasks.resume(tid)
        if ok:
            s.executor.wake()
        await m.answer(f"▶️ Задача #{tid} снова в очереди." if ok else "Не получилось возобновить.")

    @r.message(Command("models"))
    async def models(m: Message):
        if not s.router.models:
            await m.answer("Ни один провайдер не настроен. Добавьте ключи в .env (см. README).")
            return
        lines = [f"• <b>{x.id}</b> ({x.provider}) q{x.quality} · {x.rpm} RPM / {x.rpd} RPD"
                 + (" · 🏠" if x.local else "") + (" · обучается на данных" if x.trains_on_data else "")
                 for x in s.router.models]
        await m.answer(f"Режим: <b>{s.router.mode.value}</b>\n" + "\n".join(lines))

    def model_keyboard() -> InlineKeyboardMarkup:
        pref = s.router.preferred
        rows = [[InlineKeyboardButton(text=("✅ " if pref is None else "") + "Авто (лучшая доступная)",
                                      callback_data="md:auto")]]
        for i, x in enumerate(s.router.models):
            rows.append([InlineKeyboardButton(text=("✅ " if x.id == pref else "") + f"{x.id} · q{x.quality}",
                                              callback_data=f"md:{i}")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @r.message(Command("model"))
    async def model_pick(m: Message):
        if not s.router.models:
            await m.answer("Ни один провайдер не настроен.")
            return
        await m.answer("Какой моделью работать? Выбранная пробуется первой; если у неё кончился лимит, "
                       "KARA сама переходит на следующую.", reply_markup=model_keyboard())

    @r.callback_query(F.data.startswith("md:"))
    async def model_chosen(c: CallbackQuery):
        if not s.security.is_owner(c.from_user.id):
            await c.answer("Нет доступа")
            return
        arg = c.data[3:]
        if arg == "auto":
            s.router.set_preferred(None)
            text = "Модель: авто"
        elif arg.isdigit() and int(arg) < len(s.router.models):
            mid = s.router.models[int(arg)].id
            s.router.set_preferred(mid)
            text = f"Модель: {mid}"
        else:
            await c.answer("Список изменился, откройте /model снова")
            return
        s.db.audit(f"tg:{c.from_user.id}", "model_pick", Permission.EXECUTE, arg, "ok")
        await c.message.edit_reply_markup(reply_markup=model_keyboard())
        await c.answer(text)

    @r.message(Command("providers"))
    async def providers(m: Message):
        rows = s.router.health()
        if not rows:
            await m.answer("Ни один провайдер не настроен.")
            return
        icon = {"ok": "🟢", "untested": "⚪", "paused": "⏸"}
        lines = []
        for x in rows:
            line = f"{icon.get(x['state'], '🟠')} <b>{x['id']}</b>"
            if x["state"] == "paused":
                line += f" · {x['kind']} · ещё {x['resume_in_s'] // 60 + 1} мин"
            if x["last_error"] and x["state"] != "ok":
                line += f" · {html.escape(x['last_error'][:80])}"
            lines.append(line)
        deferred = s.tasks.deferred()
        await m.answer(f"Режим: <b>{s.modes.mode.value}</b>\n" + "\n".join(lines)
                       + (f"\nОтложено задач: {len(deferred)}" if deferred else ""))

    @r.message(Command("model_mode"))
    async def model_mode(m: Message, command: CommandObject):
        arg = (command.args or "").strip().upper()
        if arg in RouterMode.__members__:
            s.router.set_mode(RouterMode[arg])
            await m.answer(f"Режим роутера: <b>{arg}</b>")
        else:
            await m.answer(f"Текущий: <b>{s.router.mode.value}</b>\nДоступно: " + ", ".join(RouterMode.__members__))

    @r.message(Command("usage"))
    async def usage(m: Message):
        rows = s.router.usage_summary(24)
        if not rows:
            await m.answer("За сутки вызовов моделей не было.")
            return
        await m.answer("За 24 ч:\n" + "\n".join(
            f"• {u['provider']}/{u['model']}: {u['calls']} вызовов, ok {u['ok']}, {u['tokens'] or 0} ток., ${u['cost']}"
            for u in rows))

    def upgrade_agents() -> list:
        return [a for a in (s.claude_agent, s.antigravity, s.copilot, s.codex) if a is not None]

    def agent_line(a, label: str) -> str:
        if a is None or not a.available():
            return f"{label}: не установлен на сервере"
        extra = ""
        if a.is_on() and getattr(a, "reserve", None) and a.reserve.mode != ClaudeMode.UNRESTRICTED:
            extra = f" (режим {a.reserve.mode.value}: только срочные или одобренные задачи)"
        if getattr(a, "reserve", None):  # Claude Code: say who does its work while it is off or resting
            from .cli_agents import AGENT_LABELS, successor
            st = a.reserve.status()
            if not a.is_on() or a.reserve.resting():
                who, _ = successor(upgrade_agents())
                st += f"\nЕго задачи (в т.ч. самоулучшение) сейчас берёт: <b>{AGENT_LABELS.get(who, who)}</b>"
            return f"{label}: <b>{'включён' if a.is_on() else 'выключен'}</b>{extra}\n{st}"
        return f"{label}: <b>{'включён' if a.is_on() else 'выключен'}</b>{extra}"

    for cmd, attr, label in (("agy", "antigravity", "Antigravity (Google One)"), ("copilot", "copilot", "GitHub Copilot"),
                             ("gpt", "codex", "ChatGPT (Codex)"),
                             ("claude", "claude_agent", "Claude Code")):
        def make_toggle(attr=attr, label=label, cmd=cmd):
            async def h(m: Message, command: CommandObject):
                a = getattr(s, attr)
                arg = (command.args or "").strip().lower()
                if arg in ("on", "вкл", "включить"):
                    a.set_on(True)
                elif arg in ("off", "выкл", "выключить"):
                    a.set_on(False)
                elif arg:
                    await m.answer(f"Использование: /{cmd} on · /{cmd} off")
                    return
                if arg:
                    s.db.audit(f"tg:{m.from_user.id}", f"{cmd}_{arg}", Permission.EXECUTE, cmd, "ok")
                note = "" if a.available() else ("\nЧтобы он заработал, его надо установить на сервере и войти "
                                                 "в свой аккаунт (это сделаю я вместе с вами).")
                await m.answer(agent_line(a, label) + note
                               + (f"\nВключить: /{cmd} on · выключить: /{cmd} off" if not arg else ""))
            return h
        r.message(Command(cmd))(make_toggle())

    @r.message(Command("claude_status"))
    async def claude_status(m: Message):
        await m.answer(f"Claude Code: <b>{s.claude.mode.value}</b> · {s.claude.status()}"
                       f"\nВызовов за сутки: {s.claude.usage_today()}")

    for name, mode in (("claude_reserve", ClaudeMode.RESERVE), ("claude_balanced", ClaudeMode.BALANCED),
                       ("claude_unrestricted", ClaudeMode.UNRESTRICTED)):
        def make(mode=mode):
            async def h(m: Message):
                s.claude.set_mode(mode)
                await m.answer(f"Claude Code: <b>{mode.value}</b>")
            return h
        r.message(Command(name))(make())

    @r.message(Command("claude_approve"))
    async def claude_approve(m: Message, command: CommandObject):
        tid = _id(command)
        if not tid or not s.tasks.get(tid):
            await m.answer("Использование: /claude_approve ID")
            return
        s.claude.approve(tid)
        s.db.audit(f"tg:{m.from_user.id}", "claude_approve", Permission.EXECUTE, str(tid), "ok")
        resumed = s.tasks.resume(tid)
        s.executor.wake()
        await m.answer(f"Claude Code разрешён для #{tid}." + (" Задача снова в очереди." if resumed else ""))

    @r.message(Command("deep"))
    async def deep(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /deep описание игры\nНапример: /deep рогалик в космосе: корабль, "
                           "волны врагов, улучшения, босс", parse_mode=None)
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        await m.answer(start_work(s, m.chat.id, "deep", text, actor=f"tg:{m.from_user.id}"), parse_mode=None)

    @r.message(Command("mega"))
    async def mega(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /mega описание огромного проекта\nНапример: /mega своя AI-студия: "
                           "чат с моделями, агенты-программисты, генерация видео, веб-интерфейс", parse_mode=None)
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        await m.answer(start_work(s, m.chat.id, "mega", text, actor=f"tg:{m.from_user.id}"), parse_mode=None)

    @r.message(Command("unity", "blender", "image", "win", "pc", "gen", "music", "edit"))
    async def remote_work(m: Message, command: CommandObject):
        kind = {"win": "remote", "pc": "desktop"}.get(command.command, command.command)
        text = (command.args or "").strip()
        if not text:
            examples = {"unity": "/unity 3D-раннер: шар катится по платформам, монеты, препятствия",
                        "blender": "/blender низкополигональный домик у озера на закате",
                        "image": "/image постер для игры: космос, корабль, крупный заголовок",
                        "remote": "/win Get-ChildItem C:\\",
                        "edit": "/edit сделай динамичный ролик для YouTube: убери паузы, добавь субтитры и музыку "
                                "(сначала пришлите видео; большие файлы — ссылкой Google Drive в этом же тексте)",
                        "gen": "/gen уютная кофейня в дождливом Токио, вечер, неон, фотореализм",
                        "music": "/music спокойный лоу-фай для учёбы, 30 секунд",
                        "desktop": "/pc открой Unity Hub и проверь, какая версия редактора установлена"}
            await m.answer(f"Например: {examples[kind]}", parse_mode=None)
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        if kind == "remote":
            tid = s.tasks.create(text, kind="remote", goal=f"PowerShell: {text[:120]}", chat_id=m.chat.id)
            s.db.audit(f"tg:{m.from_user.id}", "remote_command", Permission.EXECUTE, str(tid), "ok")
            s.executor.wake()
            await m.answer(f"🕓 #{tid}: выполню на Windows-машине (если выключена — включу).", parse_mode=None)
            return
        await m.answer(start_work(s, m.chat.id, kind, text, actor=f"tg:{m.from_user.id}"), parse_mode=None)

    @r.message(Command("workers"))
    async def workers_cmd(m: Message, command: CommandObject):
        if (command.args or "").split()[:1] == ["add"]:
            from . import enroll
            s.db.audit(f"tg:{m.from_user.id}", "worker_enroll", Permission.ADMIN, command.args, "issued")
            await m.answer(enroll.command(s, command.args or ""), parse_mode=None)
            return
        ws = s.workers.list() if s.workers else []
        jobs = s.workers.active() if s.workers else []
        if not ws:
            await m.answer("Рабочих пока нет. Подключить Windows-машину: /workers add имя — пришлю одну строку "
                           "для PowerShell на ней.", parse_mode=None)
            return
        pol = {"on": "можно всегда", "ask": "спрашиваю перед задачей", "off": "не использую"}
        lines = [f"{'🟢' if w['online'] else '⚪'} {w['name']}: {', '.join(w['capabilities']) or '—'}"
                 + (f" · 💻 ваш компьютер, {pol[s.workers.policy(w['name'])]}" if s.workers.personal(w) else "")
                 + (f" · пауза: {w['info']['paused']}" if (w.get("info") or {}).get("paused") else "")
                 for w in ws]
        if jobs:
            lines.append("\nЗадания:")
            lines += [f"• #{j['id']} ({j['capability']}, задача #{j['task_id']}): {j['status']}"
                      + (f" — {j['progress']}" if j['progress'] else "") for j in jobs]
        await m.answer("\n".join(lines), parse_mode=None)

    @r.message(Command("laptop"))
    async def laptop_cmd(m: Message, command: CommandObject):
        hub = s.workers
        mine = [w for w in (hub.list() if hub else []) if hub.personal(w)]
        arg = (command.args or "").strip().lower()
        modes = {"on": "on", "вкл": "on", "ask": "ask", "спрашивай": "ask", "off": "off", "выкл": "off"}
        if not mine:
            await m.answer("Ноутбук ещё не подключён. Установка — одна команда PowerShell на ноутбуке: "
                           "docs/13-laptop.md. После неё он появится в /workers.", parse_mode=None)
            return
        if arg in modes:
            for w in mine:
                hub.set_policy(w["name"], modes[arg])
            s.db.audit(f"tg:{m.from_user.id}", "laptop_policy", Permission.ADMIN, modes[arg], "ok")
            s.executor.wake()
        text = {"on": "можно брать без вопросов", "ask": "перед каждой задачей спрошу «Да/Нет»",
                "off": "не использую, даже если он включён"}
        lines = [f"{'🟢' if w['online'] else '⚪'} {w['name']}: {text[hub.policy(w['name'])]}"
                 + (f" (пауза: {w['info']['paused']})" if (w.get('info') or {}).get('paused') else "")
                 for w in mine]
        await m.answer("💻 Ваш компьютер\n" + "\n".join(lines)
                       + "\n\n/laptop on — без вопросов · /laptop ask — спрашивать · /laptop off — не трогать.\n"
                       "На самом ноутбуке: ярлык «KARA - stop laptop» выключает рабочего совсем.", parse_mode=None)

    @r.message(Command("project"))
    async def project(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /project описание\nНапример: /project 2D-платформер: герой, прыжки, "
                           "монеты, 3 уровня")
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        tid = s.tasks.create(text, kind="project", goal="Проект: " + text[:150], chat_id=m.chat.id)
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 Проект #{tid} принят.{PROJECT_ACCEPTED}")

    @r.message(Command("code"))
    async def code(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /code задача\nНапример: /code напиши Telegram-бота-напоминалку на Python и проверь, что он запускается")
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        await m.answer(start_work(s, m.chat.id, "code", text, actor=f"tg:{m.from_user.id}"), parse_mode=None)

    @r.message(Command("web"))
    async def web(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /web задача\nНапример: /web найди 3 бесплатных курса по Unity и дай ссылки")
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        tid = s.tasks.create(text, kind="web", goal="Браузер: " + text[:150], chat_id=m.chat.id)
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 Задача в браузере #{tid} принята. Перед важными нажатиями спрошу «Да» кнопками. "
                       "Пароли не ввожу. Итог пришлю со скриншотом.")

    @r.message(Command("video"))
    async def video(m: Message, command: CommandObject):
        text = (command.args or "").strip()
        if not text:
            await m.answer("Использование: /video тема\nНапример: /video 5 фактов о чёрных дырах")
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        tid = s.tasks.create(text, kind="video", goal="Ролик: " + text[:150], chat_id=m.chat.id)
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 Ролик #{tid} принят.{VIDEO_ACCEPTED}")

    @r.message(Command("approvals"))
    async def approvals_list(m: Message):
        items = approvals.pending(s.tasks)
        if not items:
            await m.answer("Нет вопросов, ждущих вашего «Да».")
            return
        for a in items:
            msg = await send_approval(m.bot, m.chat.id, a["task"], a)
            if getattr(msg, "message_id", None):
                approvals.remember(s.db, a["task"], a["key"], tg=(msg.chat.id, msg.message_id))

    @r.message(Command("import"))
    async def import_project(m: Message, command: CommandObject):
        folder = s.settings.data_dir / "imports"
        zips = sorted(folder.glob("*.zip")) if folder.exists() else []
        name = (command.args or "").strip()
        if not name:
            await m.answer(("Архивы для импорта:\n" + "\n".join(f"• {z.stem} ({z.stat().st_size // 1024} КБ)"
                                                              for z in zips) + "\n\n/import имя — открыть как проект")
                           if zips else f"Нет архивов. Положите .zip в {folder} на сервере.")
            return
        z = next((x for x in zips if x.stem.lower() == name.lower()), None)
        if z is None:
            await m.answer("Не нашёл такой архив. /import — список.")
            return
        tid = s.tasks.create(f"Импорт проекта {z.stem}", kind="project", goal=f"Проект {z.stem}", chat_id=m.chat.id)
        try:
            plan = s.projects.import_zip(z, tid)
        except Exception as e:  # noqa: BLE001
            s.tasks.set_status(tid, TaskStatus.FAILED, error=str(e)[:500])
            await m.answer(f"⚠️ Не удалось импортировать: {html.escape(str(e)[:300])}")
            return
        s.tasks.set_status(tid, TaskStatus.COMPLETED, result=plan["summary"])
        s.db.audit(f"tg:{m.from_user.id}", "project_import", Permission.WRITE, str(tid), "ok")
        await m.answer(f"✅ Проект <b>{html.escape(plan['name'])}</b> импортирован как #{tid} ({plan['engine']}), "
                       f"файлов для правки: {len(plan['files'])}.\nТеперь: <code>/project_edit {tid} что улучшить</code>"
                       + (f"\nЗапуск: {html.escape(plan['run'])}" if plan["run"] else ""))

    @r.message(Command("project_edit"))
    async def project_edit(m: Message, command: CommandObject):
        parts = (command.args or "").strip().split(maxsplit=1)
        src = s.tasks.get(int(parts[0])) if parts and parts[0].isdigit() else None
        if len(parts) < 2 or not src or src["kind"] != "project":
            await m.answer("Использование: /project_edit ID что изменить\nНапример: /project_edit 12 добавь врагов")
            return
        if src["status"] != "completed":
            await m.answer(f"Проект #{src['id']} ещё не готов ({src['status']}).")
            return
        tid = s.tasks.create(parts[1], kind="project_edit", goal=f"Правка проекта #{src['id']}", chat_id=m.chat.id)
        s.tasks.checkpoint(tid, {"project": src["id"]})
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 Правка #{tid} проекта #{src['id']} принята. Пришлю обновлённый архив.")

    @r.message(Command("vm"))
    async def vm(m: Message, command: CommandObject):
        if s.vm is None:
            await m.answer("Управление Azure-машиной ещё не настроено. Один раз запустите в Azure Cloud Shell "
                           "скрипт azure/vm_relay/setup.sh (команда wayne_relay) и добавьте выданную строку "
                           "AZURE_VM_RELAY_URL в .env сервера. До этого включайте ВМ в portal.azure.com "
                           "или в приложении Azure.")
            return
        arg = (command.args or "status").strip().lower()
        try:
            if arg in ("start", "on", "запуск"):
                await s.vm.start()
                remember_power(s.db, "starting")
                s.db.audit(f"tg:{m.from_user.id}", "azure_vm_start", Permission.EXECUTE, s.vm.name, "ok")
                await m.answer("▶️ Запускаю машину, через 1–2 мин можно подключаться"
                               + (f": <code>mstsc /v:{s.vm.ip}</code>" if s.vm.ip else ".")
                               + "\nНе забудьте потом /vm stop.")
            elif arg in ("stop", "off", "стоп"):
                await s.vm.stop()
                remember_power(s.db, "deallocating")
                s.db.audit(f"tg:{m.from_user.id}", "azure_vm_stop", Permission.EXECUTE, s.vm.name, "ok")
                await m.answer("⏹ Останавливаю машину (deallocate), кредит больше не тратится.")
            else:
                st = await s.vm.status()
                remember_power(s.db, st.power)
                await m.answer(f"<b>{s.vm.name}</b>: {POWER_RU.get(st.power, st.power)}"
                               + (f"\nIP: <code>{st.ip}</code>" if st.ip else ""))
        except AzureVMError as e:
            await m.answer(f"⚠️ {html.escape(str(e))}")

    @r.message(Command("resources"))
    async def resources(m: Message):
        rows = s.resources.load()
        icon = {"active": "🟢", "unverified": "⚪", "expired": "🔴", "declined": "⚫"}
        await m.answer("\n".join(f"{icon.get(x.get('status'), '•')} {html.escape(x['name'])}" for x in rows)
                       + "\n\n⚪ — не подтверждено. Статусы меняются в data/resources.yaml.")

    @r.message(Command("trials"))
    async def trials(m: Message):
        rows = s.resources.trials()
        await m.answer("\n".join(f"• {html.escape(t['name'])}: осталось {t['days_left']} дн. ({t['expires']})"
                                 for t in rows) or "Активных ресурсов со сроком действия нет.")

    @r.message(Command("budget", "credits"))
    async def budget(m: Message):
        await m.answer(f"Бюджет на месяц: ${s.settings.monthly_budget_usd:.2f}\n"
                       f"Потрачено за 30 дней: ${s.router.month_cost():.4f}\n"
                       "Платные вызовы заблокированы, пока бюджет не увеличен владельцем.")

    @r.message(Command("memory"))
    async def memory(m: Message, command: CommandObject):
        section = (command.args or "").strip().lower() or None
        if section and section not in SECTIONS:
            await m.answer("Разделы: " + ", ".join(SECTIONS))
            return
        rows = s.memory.list(section, limit=30)
        if not rows:
            await m.answer("Память пуста. Добавить: /remember prefs: отвечай короче")
            return
        await m.answer("\n".join(f"<b>{r['id']}</b> [{r['section']}{' 🔒' if r['sensitive'] else ''}] "
                                 f"{html.escape(r['content'][:200])}" for r in rows)
                       + "\n\nУдалить: /forget ID")

    @r.message(Command("remember"))
    async def remember(m: Message, command: CommandObject):
        arg = (command.args or "").strip()
        section = "prefs"
        head, sep, rest = arg.partition(":")
        if sep and head.strip().lower() in SECTIONS:
            section, arg = head.strip().lower(), rest.strip()
        try:
            mid = s.memory.remember(arg, section, source="telegram")
        except SecretRefused as e:
            await m.answer(f"🔒 {e}")
            return
        except ValueError:
            await m.answer("Использование: /remember [раздел:] текст")
            return
        await m.answer(f"Запомнил (#{mid}, {SECTIONS[section]}).")

    @r.message(Command("forget"))
    async def forget(m: Message, command: CommandObject):
        mid = _id(command)
        ok = bool(mid) and s.memory.forget(mid)
        if ok:
            s.db.audit(f"tg:{m.from_user.id}", "memory_forget", Permission.DELETE, str(mid), "ok")
        await m.answer(f"Удалил запись #{mid}." if ok else "Не нашёл такую запись.")

    @r.message(Command("new"))
    async def new_dialog(m: Message):
        s.memory.clear_dialog(m.chat.id)
        await m.answer("Начинаем новый диалог: прошлые сообщения больше не учитываются.")

    @r.message(Command("accounts"))
    async def accounts(m: Message):
        seen = {}
        for x in s.router.models:
            seen.setdefault(x.provider, x.api_key)
        lines = [f"🟢 {p}: ключ {_mask(k)}" for p, k in seen.items()] or ["Нет настроенных провайдеров."]
        lines.append(f"{'🟢' if s.claude.available() else '⚪'} claude-code: "
                     f"{'CLI доступен' if s.claude.available() else 'не подключён'}")
        await m.answer("\n".join(lines) + "\n\n🟢 — ключ задан; работоспособность видна в /usage.")

    @r.message(Command("brain"))
    async def brain(m: Message, command: CommandObject):
        b = s.manager.brain
        heavy = s.manager.heavy_brain
        arg = (command.args or "").strip().lower()
        if arg.startswith("agy") or arg.startswith("antigravity"):
            heavy.set_wanted(not arg.endswith(("off", "выкл")))
            s.db.audit(f"tg:{m.from_user.id}", f"brain:{arg}", Permission.ADMIN, None, "ok")
            await m.answer(f"Тяжёлые задачи: {heavy.status()}", parse_mode=None)
            return
        if arg in ("gpt", "chatgpt", "on"):
            b.set_wanted(True)
            if not s.codex.is_on() and s.codex.available():
                s.codex.set_on(True)
            s.db.set_setting("brain_cooldown_until", 0)
        elif arg in ("free", "off", "бесплатные"):
            b.set_wanted(False)
        elif arg:
            await m.answer("Использование: /brain gpt · /brain free · /brain agy on|off")
            return
        if arg:
            s.db.audit(f"tg:{m.from_user.id}", f"brain:{arg}", Permission.ADMIN, None, "ok")
        hint = ""
        if b.wanted() and not s.codex.available():
            hint = ("\n\nЧтобы ChatGPT заработал, на сервере один раз: в .env INSTALL_CODEX=1 и "
                    "CODEX_ENABLED=true, затем\ndocker compose build studio && docker compose up -d\n"
                    "docker compose exec studio codex login --device-auth")
        await m.answer(f"Мозг KARA: {b.status()}\nТяжёлые задачи (дизайн игр, код Unity, планы): "
                       f"{heavy.status()}{hint}\n\n/brain agy on|off — Antigravity для тяжёлых задач", parse_mode=None)

    @r.message(Command("update"))
    async def update_cmd(m: Message):
        from . import self_update as su
        d = su.update_dir(s.settings.data_dir)
        v = su.version(d) or {}
        cur = f"Сейчас версия {v['rev'][:7]}: {v.get('subject', '')}\n" if v.get("rev") else ""
        if not su.installed(d):
            await m.answer(cur + su.INSTALL_HELP, parse_mode=None)
            return
        if not su.request(d, m.chat.id):
            await m.answer("Обновление уже идёт, пришлю результат.", parse_mode=None)
            return
        s.db.audit(f"tg:{m.from_user.id}", "update", Permission.ADMIN, None, "requested")
        await m.answer(cur + "🔄 Проверяю обновления на GitHub. Если есть — соберу новую версию и перезапущусь "
                       "(2–5 минут), прерванные задачи продолжатся сами. Если новая версия не запустится, "
                       "верну старую. Пришлю результат.", parse_mode=None)

    @r.message(Command("upgrade"))
    async def upgrade_cmd(m: Message, command: CommandObject):
        from . import self_update as su
        from . import upgrade as up
        d = su.update_dir(s.settings.data_dir)
        args = (command.args or "").strip()
        word, rest = (args.split(None, 1) + ["", ""])[:2]  # a new line after "now" separates too
        word = word.lower()
        actor = f"tg:{m.from_user.id}"
        if word in ("on", "вкл"):
            up.set_enabled(s.db, d, True)
            s.db.audit(actor, "upgrade_on", Permission.ADMIN, None, "ok")
            await m.answer(f"🧬 Upgrade control включён: сам улучшает свой код раз в {up.every_h(s.db):g} ч "
                           "(когда нет ваших задач), выкатывает и следит; если станет хуже — откатит. "
                           "Журнал — /upgrade, стоп — /upgrade off.", parse_mode=None)
        elif word in ("off", "выкл", "стоп"):
            up.set_enabled(s.db, d, False)
            s.db.audit(actor, "upgrade_off", Permission.ADMIN, None, "ok")
            await m.answer("⏹ Upgrade control выключен. Стоп-флаг записан и для сторожа на сервере: правки не "
                           "примутся, даже если цикл уже идёт.", parse_mode=None)
        elif word in ("drop", "убрать") and rest.strip().isdigit():
            up.drop_idea(s.db, rest.strip())
            await m.answer(f"Пункт {rest.strip()} убран из плана.", parse_mode=None)
        elif word in ("top", "первым") and rest.strip().isdigit():
            ns = [i["n"] for i in up.ideas(s.db)]
            n = int(rest.strip())
            up.reorder(s.db, [n] + [x for x in ns if x != n])
            await m.answer(f"Пункт {n} — следующий в плане.", parse_mode=None)
        elif word in ("now", "сейчас") and rest.strip().isdigit() and up.item(s.db, rest.strip()):
            tid = up.start_cycle(s, "пункт плана " + rest.strip(), item_n=int(rest.strip()))
            await m.answer(f"🧬 #{tid}: делаю пункт {rest.strip()} плана." if tid else "Цикл уже идёт.", parse_mode=None)
        elif word in ("now", "сейчас") and rest.strip():
            # «/upgrade now сделай X»: the owner's own task — a plan item the cycle must do, not a hint
            await m.answer(up.improve_from_text(s, m.chat.id, rest.strip()), parse_mode=None)
        elif word in ("now", "сейчас"):
            tid = up.start_cycle(s, rest or "внеплановое самоулучшение", asked=bool(rest))
            await m.answer(f"🧬 #{tid}: начинаю цикл самоулучшения" + (f" по вашей просьбе: {rest}" if rest else "")
                           if tid else "Цикл уже идёт — /upgrade покажет журнал.", parse_mode=None)
        elif word in ("idea", "идея") and rest:
            n = up.add_idea(s.db, rest)
            await m.answer(f"💡 Идея {n} в очереди upgrade control — возьмёт, когда она будет самой полезной.",
                           parse_mode=None)
        elif word in ("agent", "агент", "кто"):
            choice = up.set_agent_choice(s.db, rest.strip().lower()) if rest.strip() else None
            if rest.strip() and not choice:
                await m.answer("Использование: /upgrade agent auto | claude | agy | copilot | gpt | free", parse_mode=None)
                return
            await m.answer(up.agent_line(s.db, upgrade_agents()) if choice
                           else "Кто пишет код самоулучшений: /upgrade agent auto (Claude Code, если включён, иначе "
                                "Antigravity → Copilot → ChatGPT → бесплатные) · claude · agy · copilot · gpt · free", parse_mode=None)
        elif word in ("budget", "бюджет") and rest.strip().isdigit():
            s.db.set_setting("upgrade_agent_daily", int(rest.strip()))
            await m.answer(f"Самоулучшению — не больше {int(rest.strip())} запусков агентов в сутки.", parse_mode=None)
        elif word in ("every", "каждые") and rest.replace(".", "", 1).isdigit():
            s.db.set_setting("upgrade_every_h", max(1.0, float(rest)))
            await m.answer(f"Цикл самоулучшения — раз в {max(1.0, float(rest)):g} ч.", parse_mode=None)
        else:
            await m.answer(up.status_text(s.db, d, upgrade_agents()), parse_mode=None)

    @r.message(Command("bugs"))
    async def bugs_cmd(m: Message, command: CommandObject):
        from . import bugs
        async def tell(text: str) -> None:
            await m.answer(text[:4000], parse_mode=None)
        await m.answer(bugs.command(s, command.args or "", tell=tell)[:4000], parse_mode=None)
        s.executor.wake()

    @r.message(Command("selftest"))
    async def selftest_cmd(m: Message):
        from . import selftest

        async def tell(text: str) -> None:
            await m.answer(text, parse_mode=None)
        started = selftest.start(s, tell)
        await m.answer("🩺 Проверяю себя: база, песочница, модели, веб, службы, рабочие… Пришлю отчёт."
                       if started else "🩺 Самопроверка уже идёт.", parse_mode=None)

    @r.message(Command("bench"))
    async def bench_cmd(m: Message):
        from . import bench

        async def tell(text: str) -> None:
            await m.answer(text, parse_mode=None)
        await m.answer("📏 Даю всем бесплатным моделям одинаковые задачи с проверкой, пришлю итог." if
                       bench.start(s, tell) else "📏 Bench уже идёт.", parse_mode=None)

    @r.message(Command("report"))
    async def report_cmd(m: Message):
        from . import digest
        await m.answer(digest.build(s)[:4000], parse_mode=None)

    @r.message(Command("self", "reflect", "rate"))
    async def reflect_cmd(m: Message, command: CommandObject):
        from . import reflect
        await m.answer(reflect.command(s, command.command, command.args or "", m.chat.id,
                                       f"tg:{m.from_user.id}")[:4000], parse_mode=None)

    @r.callback_query(F.data.startswith("fb:"))
    async def feedback_answer(cb: CallbackQuery):
        from . import reflect
        if not s.security.is_owner(cb.from_user.id):
            await cb.answer()
            return
        try:
            _, tid, ans = cb.data.split(":")
            tid_i = int(tid)
        except ValueError:
            await cb.answer("Неверная кнопка")
            return
        good = ans == "y"
        reflect.rate(s.db, tid_i, good, actor=f"tg:{cb.from_user.id}")
        await cb.answer("👍 Спасибо!" if good else "👎 Учту. Что не так — /rate " + tid + " - причина")
        if cb.message:
            try:
                await cb.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 — an old message may not be editable
                pass

    @r.message(Command("schedule"))
    async def schedule_cmd(m: Message, command: CommandObject):
        from . import schedule
        reply, _ = schedule.command(s, m.chat.id, command.args or "")
        s.executor.wake()
        await m.answer(reply, parse_mode=None)

    @r.message(Command("answer"))
    async def answer_cmd(m: Message, command: CommandObject):
        parts = (command.args or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[0].lstrip("#").isdigit():
            await m.answer("Формат: /answer ID текст (например, буквы с капчи).")
            return
        await _give_input(m, int(parts[0].lstrip("#")), parts[1])

    async def _give_input(m: Message, tid: int, text: str) -> None:
        if approvals.provide(s.tasks, tid, text) is None:
            await m.answer(f"Задача #{tid} сейчас ничего у вас не спрашивает.")
            return
        s.db.audit(f"tg:{m.from_user.id}", "task_input", Permission.EXECUTE, str(tid), "ok")
        await m.answer(f"Принял, передал задаче #{tid}.")

    async def _setenv(m: Message, key: tuple[str, str] | None) -> None:
        with contextlib.suppress(Exception):  # the key must not stay in the chat
            await m.delete()
        if key is None:
            await m.answer("Формат: /setenv ИМЯ значение (например: /setenv GROQ_API_KEY gsk_…). "
                           "Сообщение с ключом я удалю, в память и журналы он не попадёт.", parse_mode=None)
            return
        s.db.audit(f"tg:{m.from_user.id}", "setenv", Permission.EXECUTE, key[0], "asked")
        await m.answer(host.start_setenv(s, m.chat.id, *key), parse_mode=None)

    @r.message(Command("setenv"))
    async def setenv_cmd(m: Message):
        from . import host as _h
        await _setenv(m, _h.parse_env(m.text or ""))

    @r.message(Command("req"))
    async def req_cmd(m: Message, command: CommandObject):
        """KARA's requests to the owner: /req (the list), /req N ответ, /req N готово, /req N нет причина."""
        from . import owner_requests as orq
        arg = (command.args or "").strip()
        if not arg:
            reqs = orq.open_requests(s.db)
            if not reqs:
                await m.answer("🙋 Сейчас KARA ничего от вас не нужно.", parse_mode=None)
                return
            await m.answer("\n\n".join(orq.notice(r) + f"\n(просьба {r['id']})" for r in reqs)[:4000], parse_mode=None)
            return
        num, _, rest = arg.partition(" ")
        req = orq.get(s.db, int(num)) if num.isdigit() else None
        if not req:
            await m.answer("Формат: /req N ответ (номер просьбы — в /req)", parse_mode=None)
            return
        if req["kind"] in ("secret", "login"):
            await m.answer("Ключи и пароли — в веб-приложении («🙋 Просьбы», поле для пароля) или "
                           f"/setenv {req['env']} значение.", parse_mode=None)
            return
        rest = rest.strip()
        low = rest.lower()
        if low.startswith(("нет", "не могу", "отказ")):
            data = {"decline": True, "text": rest}
        elif req["kind"] == "action":
            data = {"done": True, "text": rest}
        else:
            data = {"text": rest}
        try:
            await m.answer(orq.answer(s, req["id"], data, chat_id=m.chat.id), parse_mode=None)
        except ValueError as e:
            await m.answer(f"⚠️ {e}", parse_mode=None)

    @r.message(Command("agents"))
    async def agents_cmd(m: Message, command: CommandObject):
        from .web import agents_command
        await m.answer(agents_command(s, (command.args or "").strip(), f"tg:{m.from_user.id}"), parse_mode=None)

    @r.message(F.text & ~F.text.startswith("/"))
    async def any_text(m: Message):
        key = host.parse_env(m.text or "")
        if key:  # NAME=value: the owner's key into .env (after «Да»), never into a task or memory
            await _setenv(m, key)
            return
        replied = m.reply_to_message
        if replied is not None and replied.from_user and replied.from_user.is_bot:
            mt = re.search(r"#(\d+)", (replied.text or replied.caption or ""))
            if mt and ((s.tasks.get(int(mt.group(1))) or {}).get("checkpoint") or {}).get("input_request"):
                await _give_input(m, int(mt.group(1)), m.text)
                return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        prio, text = parse_priority(m.text)
        kind, text = classify(text)
        if kind == "chat":
            kind = quick_intent(text) or "chat"
        if kind == "chat" and parallel.wants_split(s.db, text):
            kind = "plan"  # «максимум»: a complex request is split into parts that run at once on different models
        if kind in ("deep", "mega", "project", "project_edit", "video", "web", "code", "fix", "improve"):
            await m.answer(start_work(s, m.chat.id, kind, text, prio, actor=f"tg:{m.from_user.id}"), parse_mode=None)
            return
        tid = s.tasks.create(text, kind=kind, priority=prio, chat_id=m.chat.id, dedupe=True)
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 Задача #{tid} ({PRIORITY_NAMES[prio]}) принята."
                       + (" Сначала составлю план." if kind == "plan" else "")
                       + (PROJECT_ACCEPTED if kind == "project" else "")
                       + (VIDEO_ACCEPTED if kind == "video" else ""))

    @r.message(Command("bin"))
    async def bin_cmd(m: Message, command: CommandObject):
        from .editor import bin_clear, bin_files
        if (command.args or "").strip().lower() in ("clear", "очисти", "очистить"):
            bin_clear(s.db, m.chat.id)
            await m.answer("🗑 Монтажная корзина очищена.", parse_mode=None)
            return
        files = bin_files(s.db, m.chat.id)
        await m.answer(("🎞 В монтажной корзине:\n" + "\n".join(f"• {Path(f).name}" for f in files)
                        + "\n\n/edit что сделать — смонтирую · /bin clear — очистить") if files else
                       "Монтажная корзина пуста. Пришлите видео, фото или музыку без подписи — они попадут сюда.",
                       parse_mode=None)

    @r.message(Command("trailer"))
    async def trailer_cmd(m: Message, command: CommandObject):
        parts = (command.args or "").split(maxsplit=1)
        if not parts or not parts[0].lstrip("#").isdigit():
            await m.answer("Формат: /trailer ID_игры [пожелания] — запишу геймплей Unity-игры (она играет сама) и "
                           "смонтирую трейлер. Например: /trailer 42 вертикальный для TikTok, эпичная музыка",
                           parse_mode=None)
            return
        game = s.tasks.get(int(parts[0].lstrip("#")))
        if not game or game["kind"] != "unity" or game["status"] != "completed":
            await m.answer("Это не готовая игра на Unity.", parse_mode=None)
            return
        tid = s.remote.start_trailer({"chat_id": m.chat.id}, game["id"], parts[1] if len(parts) > 1 else "")
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 #{tid}: включу Windows-машину, запишу 25 с геймплея и смонтирую трейлер. Если игра "
                       "собрана до этого обновления — сначала пересоберите её (нужен демо-режим).", parse_mode=None)

    @r.message(Command("recut"))
    async def recut_cmd(m: Message, command: CommandObject):
        parts = (command.args or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[0].lstrip("#").isdigit():
            await m.answer("Формат: /recut ID что поменять (например: /recut 42 короче, без музыки, крупнее субтитры)",
                           parse_mode=None)
            return
        base = s.tasks.get(int(parts[0].lstrip("#")))
        if not base or base["kind"] != "edit":
            await m.answer("Это не задача монтажа.", parse_mode=None)
            return
        tid = s.tasks.create(parts[1], kind="edit", goal=f"Перемонтаж #{base['id']}: {parts[1][:120]}", chat_id=m.chat.id)
        s.tasks.checkpoint(tid, {"base": base["id"]})
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        await m.answer(f"🕓 #{tid}: перемонтирую #{base['id']} с вашими правками (анализ материала уже есть).",
                       parse_mode=None)

    @r.message(Command("gpu"))
    async def gpu_cmd(m: Message):
        k = s.gpu.k if s.gpu else None
        launchers = s.gpu.launchers if s.gpu else []
        online = s.workers.online("gpu") if s.workers else False
        ready = [x for x in launchers if x.configured()]
        if online:
            state = ("🟢 видеокарта работает (" + str(s.db.get_setting("gpu_launched_on") or "kaggle")
                     + "), выключится сама после 15 мин без заданий")
        elif ready:
            state = "⚪ видеокарта выключена, включу сама под задачу"
        else:
            miss = ", ".join(k.missing()) if k else ""
            state = "🔴 не настроено" + (f" (нет: {miss})" if miss else "") + "\nКак настроить: docs/10-gpu.md"
        places = "\n".join(f"{'✅' if x.configured() else '—'} {getattr(x, 'title', 'Kaggle')}"
                           + ("" if x.configured() else f" (нет: {', '.join(x.missing())})") for x in launchers)
        status = f"\n\nГде беру видеокарту (по порядку):\n{places}" if places else ""
        if ready and not online and s.db.get_setting("gpu_launched_at", 0):
            where = s.db.get_setting("gpu_launched_on") or "kaggle"
            x = next((x for x in launchers if getattr(x, "name", "kaggle") == where), None)
            if x:
                status += f"\nСейчас запускается {getattr(x, 'title', 'Kaggle')}: {await x.status()}"
        await m.answer(f"🎛 GPU: {state}{status}\n\n/gen картинка · /music музыка · фото с подписью «увеличь» · "
                       "видео или аудио с подписью «субтитры»", parse_mode=None)

    @r.message(Command("kaggle"))
    async def kaggle_cmd(m: Message):
        kl = s.kaggle_llm
        if kl is None:
            await m.answer("Kaggle не подключён.", parse_mode=None)
            return
        arg = (m.text or "").split(maxsplit=2)[1:]
        sub = arg[0].lower() if arg else ""
        if sub in ("start", "on", "запусти", "включи", "старт"):
            text = await kl.start()
        elif sub in ("stop", "off", "стоп", "выключи"):
            text = kl.stop()
        elif sub in ("limit", "лимит") and len(arg) > 1 and arg[1].replace(".", "", 1).isdigit():
            s.db.set_setting("kaggle_llm_week_h", max(1.0, min(float(arg[1]), 30.0)))
            text = f"Лимит локальной модели: {float(s.db.get_setting('kaggle_llm_week_h')):g} ч в неделю."
        else:
            text = (kl.status() + "\n\n/kaggle start — включить модель · /kaggle stop — выключить видеокарту · "
                    "/kaggle limit 10 — часов в неделю для модели · /model kaggle-qwen35 — отвечать ею всегда")
        await m.answer(text, parse_mode=None)

    @r.message(F.document | F.photo | F.audio | F.voice | F.video | F.video_note)
    async def files(m: Message):
        caption = (m.caption or "").strip()
        media = m.photo[-1] if m.photo else (m.document or m.audio or m.voice or m.video or m.video_note)
        mime = getattr(media, "mime_type", "") or ("image/jpeg" if m.photo else "")
        name = getattr(media, "file_name", None) or {"image": "photo.jpg", "audio": "audio.ogg",
                                                     "video": "video.mp4"}.get(mime.split("/")[0], "file.bin")
        is_image = mime.startswith("image/")
        is_av = mime.startswith(("audio/", "video/")) or bool(m.voice or m.video_note)
        low = caption.lower()
        if is_image and re.search(r"увелич|апскейл|upscale|качеств|x4|улучши", low):
            kind, text = "upscale", caption or "увеличь фото"
        elif m.voice or (is_av and re.search(r"субтитр|расшифр|текст|транскри|subs|subtitle", low)):
            kind, text = "subs", caption or "субтитры"
        elif is_image or is_av:
            kind, text = ("edit", caption) if caption else ("bin", "")
        else:
            await m.answer("Что умею с файлами: видео, фото и музыка без подписи — в монтажную корзину (/edit); "
                           "фото с подписью «увеличь» — увеличу в 4 раза; видео или аудио с подписью «субтитры» — "
                           "субтитры и текст. Файл до 20 МБ (больше — ссылкой Google Drive в /edit).", parse_mode=None)
            return
        if not s.security.accepts_new_work():
            await m.answer(f"Система в режиме {s.security.mode.value}. /resume — чтобы продолжить.")
            return
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:].lstrip("._") or "file.bin"
        dest = s.settings.data_dir / "inputs" / f"{int(time.time() * 1000)}" / safe
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            await m.bot.download(media, destination=dest)
        except Exception as e:  # noqa: BLE001 — Telegram gives bots files up to 20 MB
            await m.answer(f"Не смог скачать файл ({str(e)[:120]}). Telegram отдаёт ботам файлы до 20 МБ.",
                           parse_mode=None)
            return
        if kind == "bin":
            from .editor import bin_add
            n = bin_add(s.db, m.chat.id, str(dest))
            await m.answer(f"🎞 В монтажной корзине файлов: {n}. Пришлите ещё или напишите /edit что сделать "
                           "(например: /edit динамичный шортс, убери паузы, субтитры, музыка).", parse_mode=None)
            return
        if kind == "edit":
            from .editor import bin_add
            bin_add(s.db, m.chat.id, str(dest))
            await m.answer(start_work(s, m.chat.id, "edit", text, actor=f"tg:{m.from_user.id}"), parse_mode=None)
            return
        tid = s.tasks.create(text, kind=kind, goal=f"{text[:100]} ({safe})", chat_id=m.chat.id)
        s.tasks.checkpoint(tid, {"files": [str(dest)]})
        s.db.audit(f"tg:{m.from_user.id}", "task_create", Permission.WRITE, str(tid), "ok")
        s.executor.wake()
        from .dispatch import ACCEPTED
        await m.answer(f"🕓 #{tid} принята. {ACCEPTED[kind]}\nХод работы: /task {tid}", parse_mode=None)

    @r.callback_query(F.data.startswith("ap:"))
    async def approval_answer(cb: CallbackQuery):
        if not s.security.is_owner(cb.from_user.id):
            s.db.audit(f"tg:{cb.from_user.id}", "approval", Permission.EXECUTE, cb.data, "denied: not owner")
            await cb.answer()
            return
        try:
            _, tid, key, ans = cb.data.split(":")
            tid_i = int(tid)
        except ValueError:
            await cb.answer("Неверная кнопка")
            return
        yes = ans == "y"
        question = approvals.decide(s.tasks, tid_i, key, yes)
        if question is None:
            await cb.answer("Этот вопрос уже не актуален")
            return
        s.db.audit(f"tg:{cb.from_user.id}", "approval", Permission.EXECUTE, f"{tid}:{key}", "yes" if yes else "no")
        s.executor.wake()
        await cb.answer("✅ Да" if yes else "❌ Нет")
        if cb.message:  # this message too, if it was not tracked (an older one)
            approvals.remember(s.db, tid_i, key, tg=(cb.message.chat.id, cb.message.message_id))
        await approvals.clear_everywhere(s, tid_i, key)  # the question disappears here and in the web app

    return r


def approval_keyboard(task_id: int, key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=f"ap:{task_id}:{key}:y"),
        InlineKeyboardButton(text="❌ Нет", callback_data=f"ap:{task_id}:{key}:n"),
    ]])


def wants_feedback(task: dict[str, Any]) -> bool:
    """👍/👎 under a finished piece of work (not under chat answers, internal steps or postponements)."""
    return task.get("status") == "completed" and not task.get("deferred") and \
        task.get("kind") not in ("chat", "step", "reflect")


def feedback_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👍", callback_data=f"fb:{task_id}:y"),
        InlineKeyboardButton(text="👎", callback_data=f"fb:{task_id}:n"),
    ]])


async def send_approval(bot: Bot, chat_id: int, task_id: int, approval: dict[str, Any]) -> Message:
    return await bot.send_message(chat_id, f"❓ #{task_id} просит подтверждения:\n\n{approval['question']}",
                           reply_markup=approval_keyboard(task_id, approval["key"]), parse_mode=None)


async def notify_owner(bot: Bot, s: Services, task: dict[str, Any]) -> None:
    from . import web
    if web.is_web_chat(task.get("chat_id")):
        # a task from the web app: it shows progress and results itself; questions also come to Telegram,
        # so an approval is not missed while the web app is closed
        web.on_notify(s, task)
        if (task.get("approval") or task.get("input_request")) and s.settings.owner_telegram_ids:
            await notify_owner(bot, s, {**task, "chat_id": s.settings.owner_telegram_ids[0]})
        elif not task.get("progress"):
            remember_outcome(s, task["chat_id"], task)
        return
    if (task.get("checkpoint") or {}).get("quiet") and task["status"] != "waiting":
        return  # a milestone sub-task: its parent reports progress
    if task.get("progress"):
        for part in chunks(task["progress"]):
            await bot.send_message(task["chat_id"], part, parse_mode=None)
        shot = task.get("screenshot")
        if shot and Path(shot).exists():
            await bot.send_photo(task["chat_id"], FSInputFile(shot), caption=f"#{task['id']}")
        return
    chat_id = task.get("chat_id")
    if not chat_id:
        # internal steps of a plan: stay quiet on success, report failures to the owner
        if task["status"] == "completed" or not s.settings.owner_telegram_ids:
            return
        chat_id = s.settings.owner_telegram_ids[0]
    if task.get("approval"):
        # the question goes to Telegram and to the web app; an answer in either removes it from both
        key = task["approval"]["key"]
        try:
            msg = await send_approval(bot, chat_id, task["id"], task["approval"])
            if s is not None and getattr(msg, "message_id", None):
                approvals.remember(s.db, task["id"], key, tg=(msg.chat.id, msg.message_id))
        finally:
            if s is not None:
                ids = web.broadcast(s, f"❓ #{task['id']} ждёт вашего «Да»: {task['approval'].get('question', '')}"[:3000]
                                    + "\nОтветить — кнопками «Да/Нет» здесь или в Telegram.", task_id=task["id"])
                approvals.remember(s.db, task["id"], key, web=ids)
        return
    if task.get("input_request"):
        req = task["input_request"]
        text = f"🔐 #{task['id']}: {req['question']}\nИли /answer {task['id']} текст · /cancel {task['id']}"
        img = req.get("image")
        if img and Path(img).exists():
            await bot.send_photo(chat_id, FSInputFile(img), caption=text, parse_mode=None,
                                 reply_markup=ForceReply(input_field_placeholder="текст с картинки"))
        else:
            await bot.send_message(chat_id, text, parse_mode=None, reply_markup=ForceReply())
        return
    remember_outcome(s, chat_id, task)
    icon = STATUS_ICON.get(task["status"], "")
    if task.get("deferred"):
        reason = (task.get("checkpoint") or {}).get("deferred_reason", "")
        if reason.startswith("🖥"):
            icon, body = "⏳", f"{reason}\nПродолжу сам и пришлю результат."
        else:
            icon, body = "⏳", f"Отложено: {reason}\nЗадача сохранена и продолжится автоматически, когда появится подходящая модель."
    else:
        body = task["result"] if task["status"] == "completed" else (task["error"] or "")
    parts = chunks(f"{icon} #{task['id']}\n\n{body}")
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        await bot.send_message(chat_id, part, parse_mode=None,
                               reply_markup=feedback_keyboard(task["id"]) if last and wants_feedback(task) else None)
    if task["kind"] not in ("chat", "step"):  # the web app's notifications chat gets the same (with the task card)
        web.broadcast(s, f"{icon} #{task['id']} {task.get('goal') or ''}\n\n{body}"[:6000], task_id=task["id"])
    shot = (task.get("checkpoint") or {}).get("screenshot") if task["status"] == "completed" else None
    if shot and Path(shot).exists():
        await bot.send_photo(chat_id, FSInputFile(shot), caption=f"Скриншот #{task['id']}")
    audio_path = (task.get("checkpoint") or {}).get("audio") if task["status"] == "completed" else None
    if audio_path and Path(audio_path).exists():
        await bot.send_audio(chat_id, FSInputFile(audio_path), caption=f"#{task['id']}")
    video_path = (task.get("checkpoint") or {}).get("video") if task["status"] == "completed" else None
    if video_path and Path(video_path).exists() and Path(video_path).stat().st_size < 49 * 1024 * 1024:
        await bot.send_video(chat_id, FSInputFile(video_path), caption=f"Ролик #{task['id']}",
                             supports_streaming=True)
    zip_path = (task.get("checkpoint") or {}).get("zip") if task["status"] == "completed" else None
    if zip_path and Path(zip_path).exists():
        await bot.send_document(chat_id, FSInputFile(zip_path), caption=f"Проект #{task['id']}")


def remember_outcome(s: Services, chat_id: int, task: dict[str, Any]) -> None:
    """Put a finished pipeline task (project, video, code…) into the chat history: "добавь туда звук"
    right after a finished game must know what "туда" is. Chat answers record themselves."""
    if task["kind"] in ("chat", "step") or task.get("deferred") or task.get("approval") or not task.get("chat_id"):
        return
    if task["status"] not in ("completed", "failed"):
        return
    outcome = task["result"] if task["status"] == "completed" else f"ошибка: {task['error'] or ''}"
    try:
        s.memory.add_turn(chat_id, "assistant", f"[Задача #{task['id']} ({task['kind']}) "
                                                f"{'готова' if task['status'] == 'completed' else 'не выполнена'}: "
                                                f"{task['goal']}]\n{(outcome or '')[:1500]}")
    except Exception:  # noqa: BLE001
        log.exception("could not record task outcome in dialog")


def build_dispatcher(s: Services) -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(build_router(s))
    return dp


BOT_NAME = "KARA"


async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in BOT_COMMANDS])
    me = await bot.get_my_name()
    if me.name != BOT_NAME:  # Telegram rate-limits renames, so only when it differs
        await bot.set_my_name(name=BOT_NAME)
