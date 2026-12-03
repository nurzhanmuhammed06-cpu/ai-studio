"""Scheduled tasks: phrases, times in the owner's zone, runs through the usual routing, no pile-up, the model chosen
in advance."""
import asyncio
import datetime as dt
import time
from zoneinfo import ZoneInfo

import pytest

from app import schedule as sc
from app.manager import pin_of

from .conftest import OWNER, FakeLLM, spec

ALMATY = ZoneInfo("Asia/Almaty")


def at(y, mo, d, h, mi, zone=ALMATY):
    return dt.datetime(y, mo, d, h, mi, tzinfo=zone).timestamp()


def test_phrases():
    now = at(2026, 12, 3, 15, 0)  # Thursday
    p = sc.parse("каждый день 9:00 собери новости", now, ALMATY)
    assert p == {"repeat": "days", "days": list(range(7)), "at": "9:00", "text": "собери новости"}
    assert sc.parse("по будням в 8.30 отчёт", now, ALMATY)["days"] == [0, 1, 2, 3, 4]
    assert sc.parse("каждую пятницу 18:00 /video итоги", now, ALMATY)["days"] == [4]
    assert sc.parse("каждые 6 ч проверь сайт", now, ALMATY) == {"repeat": "hours", "every_h": 6.0,
                                                               "text": "проверь сайт"}
    assert sc.parse("через 30 мин напомни", now, ALMATY)["next_at"] == now + 1800
    assert sc.parse("завтра 10:00 позвонить", now, ALMATY)["next_at"] == at(2026, 12, 4, 10, 0)
    assert sc.parse("25.12 9:00 поздравь", now, ALMATY)["next_at"] == at(2026, 12, 25, 9, 0)
    assert sc.parse("14:00 обед", now, ALMATY)["next_at"] == at(2026, 12, 4, 14, 0)  # today's 14:00 has passed
    for bad in ("когда-нибудь сделай", "каждый день 9:00", "25.13 9:00 x"):
        with pytest.raises(ValueError):
            sc.parse(bad, now, ALMATY)


def test_next_times_in_the_owners_zone():
    fri_evening = {"repeat": "days", "days": "4", "at": "18:00"}
    now = at(2026, 12, 3, 15, 0)  # Thursday
    assert sc.next_time(fri_evening, now, ALMATY) == at(2026, 12, 4, 18, 0)
    assert sc.next_time(fri_evening, at(2026, 12, 4, 18, 0), ALMATY) == at(2026, 12, 11, 18, 0)
    weekdays = {"repeat": "days", "days": "0,1,2,3,4", "at": "09:00"}
    assert sc.next_time(weekdays, at(2026, 12, 4, 10, 0), ALMATY) == at(2026, 12, 7, 9, 0)  # Fri → Monday
    hourly = {"repeat": "hours", "every_h": 6, "next_at": now - 7 * 3600}
    assert sc.next_time(hourly, now, ALMATY) == now + 5 * 3600  # missed runs are not repeated
    assert sc.next_time({"repeat": "once"}, now, ALMATY) is None


async def wait(pred, n=300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_runs_through_routing_once_no_pile_up_and_chosen_model(make_services):
    fake = FakeLLM()
    s, _ = make_services([spec("best", "best", quality=9), spec("small", "small", quality=3)], fake)
    db = s.db
    sc.set_tz(db, "Asia/Almaty")
    reply, _ = sc.command(s, OWNER, "каждые 2 ч @small как дела у проекта?")
    assert "Запланировал (1)" in reply and "модель: small" in reply
    reply, _ = sc.command(s, OWNER, "каждый день 9:00 @нечто x")
    assert "Не знаю модель" in reply
    sid = sc.create(db, "через минуту", chat_id=OWNER, repeat="once", next_at=time.time() - 1)
    got = sc.tick(s, time.time() + 2 * 3600 + 1)
    assert len(got) == 2
    by = {sch["id"]: tid for sch, _, tid in got}
    t1 = s.tasks.get(by[1])
    assert t1["kind"] == "chat" and pin_of(s.tasks, t1) == "small"
    assert any(e["event"] == "schedule" for e in s.tasks.history(by[1]))
    assert sc.get(db, sid)["enabled"] == 0  # a one-time task is done
    row = sc.get(db, 1)
    assert row["enabled"] == 1 and row["runs"] == 1 and row["next_at"] > time.time() + 3 * 3600
    # its task is still waiting in the queue: the next run is skipped, not piled up
    db.execute("UPDATE schedules SET next_at=? WHERE id=1", (time.time() - 1,))
    assert sc.tick(s)[0][1] == "пропущено" and "ещё работает" in sc.get(db, 1)["last_note"]
    # the chosen model answers, although a stronger one is available
    s.executor.start()
    try:
        assert await wait(lambda: s.tasks.get(by[1])["status"] == "completed")
    finally:
        await s.executor.stop()
    assert "answer from small" in s.tasks.get(by[1])["result"]
    assert "Расписание" in sc.command(s, OWNER, "")[0]
    assert "выключено" in sc.command(s, OWNER, "off 1")[0] and sc.get(db, 1)["enabled"] == 0
    assert "удалено" in sc.command(s, OWNER, "del 1")[0] and sc.get(db, 1) is None


@pytest.mark.asyncio
async def test_service_command_on_schedule_and_paused_system(make_services):
    s, _ = make_services([spec("p", "p")])
    s.db.set_setting("upgrade_every_h", 12)
    sid = sc.create(s.db, "/upgrade every 6", chat_id=OWNER, repeat="hours", every_h=1, next_at=time.time() - 1)
    sc.tick(s)
    assert s.db.get_setting("upgrade_every_h") == 6.0 and sc.get(s.db, sid)["runs"] == 1
    from app.security import SystemMode
    s.security.set_mode(SystemMode.MAINTENANCE, "test")
    s.db.execute("UPDATE schedules SET next_at=? WHERE id=?", (time.time() - 1, sid))
    assert sc.tick(s)[0][1] == "пауза"
