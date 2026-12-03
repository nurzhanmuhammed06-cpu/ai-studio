"""#1 Telegram Control (handler level) and #14 owner-only access, without a real Telegram connection."""
import datetime as dt

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, Update, User

from app.bot import build_dispatcher, parse_priority

from .conftest import OWNER, spec



class RecordingBot(Bot):
    def __init__(self):
        super().__init__("123456:TEST")
        self.sent: list[str] = []

    async def __call__(self, method, request_timeout=None):
        if isinstance(method, SendMessage):
            self.sent.append(method.text)
        return True


def update(text: str, user_id: int, n: int = 1) -> Update:
    return Update(update_id=n, message=Message(
        message_id=n, date=dt.datetime.now(), text=text,
        chat=Chat(id=user_id, type="private"), from_user=User(id=user_id, is_bot=False, first_name="U"),
    ))


async def test_owner_text_creates_task(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("!p1 Составь план на завтра", OWNER))
    t = s.tasks.list()[0]
    assert (t["request"], t["priority"], t["chat_id"]) == ("Составь план на завтра", 1, OWNER)
    assert "принята" in bot.sent[-1]


async def test_stranger_is_ignored_and_audited(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("дай доступ", 999))
    await dp.feed_update(bot, update("/status", 999, 2))
    assert bot.sent == [] and s.tasks.list() == []
    assert s.db.one("SELECT COUNT(*) n FROM audit_log WHERE outcome LIKE 'denied%'")["n"] == 2


async def test_ping_replies_pong_to_owner(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("/ping", OWNER))
    assert bot.sent == ["pong"]


async def test_ping_is_denied_to_stranger(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("/ping", 999))
    assert bot.sent == []
    assert s.db.one("SELECT COUNT(*) n FROM audit_log WHERE outcome LIKE 'denied%'")["n"] == 1


async def test_commands(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    for i, cmd in enumerate(["/start", "/status", "/health", "/models", "/model_mode balanced", "/usage",
                             "/claude_status", "/claude_balanced", "/resources", "/trials", "/budget",
                             "/tasks", "/queue"], 1):
        await dp.feed_update(bot, update(cmd, OWNER, i))
    assert len(bot.sent) == 13
    assert s.router.mode.value == "BALANCED"
    assert s.claude.mode.value == "BALANCED"


async def test_emergency_stop_command(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("/emergency_stop", OWNER, 1))
    await dp.feed_update(bot, update("сделай что-нибудь", OWNER, 2))
    assert s.tasks.list() == [] and "EMERGENCY_STOP" in bot.sent[-1]
    await dp.feed_update(bot, update("/resume", OWNER, 3))
    assert s.security.mode.value == "FULL_AUTONOMY"


async def test_task_lifecycle_commands(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = RecordingBot(), build_dispatcher(s)
    tid = s.tasks.create("x")
    await dp.feed_update(bot, update(f"/pause {tid}", OWNER, 1))
    assert s.tasks.get(tid)["status"] == "paused"
    await dp.feed_update(bot, update(f"/resume_task {tid}", OWNER, 2))
    assert s.tasks.get(tid)["status"] == "pending"
    await dp.feed_update(bot, update(f"/cancel {tid}", OWNER, 3))
    assert s.tasks.get(tid)["status"] == "cancelled"
    await dp.feed_update(bot, update(f"/task {tid}", OWNER, 4))
    assert f"#{tid}" in bot.sent[-1]


def test_parse_priority():
    assert parse_priority("!P0 срочно") == (0, "срочно")
    assert parse_priority("обычное") == (2, "обычное")
