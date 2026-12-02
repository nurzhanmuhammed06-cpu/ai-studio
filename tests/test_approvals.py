import datetime as dt

from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import approvals
from app.bot import build_dispatcher, notify_owner

from .conftest import OWNER, spec
from .test_bot import RecordingBot


def callback(data: str, user_id: int, n: int = 50) -> Update:
    msg = Message(message_id=n, date=dt.datetime.now(), text="q", chat=Chat(id=user_id, type="private"))
    return Update(update_id=n, callback_query=CallbackQuery(
        id=str(n), chat_instance="c", data=data, message=msg,
        from_user=User(id=user_id, is_bot=False, first_name="U")))


async def test_task_waits_for_yes_then_continues(make_services):
    s, _ = make_services([spec("p", "p")])
    runs = []

    async def handler(task):
        runs.append(1)
        if approvals.ask(s.tasks, task, "send", "Отправить форму?"):
            return "отправлено"
        return "пропущено"

    s.executor.handlers["needs_ok"] = handler
    asked = []

    async def notify(task):
        asked.append(task)
    s.executor.notify = notify
    tid = s.tasks.create("x", kind="needs_ok", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    t = s.tasks.get(tid)
    assert t["status"] == "waiting" and t["attempts"] == 0
    assert asked[-1]["approval"]["question"] == "Отправить форму?"
    assert approvals.pending(s.tasks)[0]["task"] == tid

    # a stranger's button press is ignored; the owner's "Да" resumes the task
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, callback(f"ap:{tid}:send:y", 999))
    assert s.tasks.get(tid)["status"] == "waiting"
    await dp.feed_update(bot, callback(f"ap:{tid}:send:y", OWNER, 51))
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed" and t["result"] == "отправлено" and len(runs) == 2
    assert approvals.decide(s.tasks, tid, "send", True) is None  # stale button


async def test_no_answer_is_passed_to_handler(make_services):
    s, _ = make_services([spec("p", "p")])

    async def handler(task):
        return "да" if approvals.ask(s.tasks, task, "k", "?") else "нет"

    s.executor.handlers["needs_ok"] = handler

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("x", kind="needs_ok", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    approvals.decide(s.tasks, tid, "k", False)
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert s.tasks.get(tid)["result"] == "нет"


async def test_approval_message_has_buttons():
    class B(RecordingBot):
        async def __call__(self, method, request_timeout=None):
            self.markup = getattr(method, "reply_markup", None)
            return await super().__call__(method, request_timeout)

    bot = B()
    await notify_owner(bot, None, {"id": 7, "chat_id": OWNER, "status": "waiting",
                                   "approval": {"key": "k1", "question": "Опубликовать?"}})
    assert "Опубликовать?" in bot.sent[-1]
    buttons = bot.markup.inline_keyboard[0]
    assert [b.callback_data for b in buttons] == ["ap:7:k1:y", "ap:7:k1:n"]
