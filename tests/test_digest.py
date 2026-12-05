"""Plan 6.1: the morning report — once a day at 9:00 local time, what happened in the last day."""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app import digest, monitor
from app.tasks import Status

from .conftest import spec


def at(s, day, hour):
    return datetime(2026, 12, day, hour, 5, tzinfo=ZoneInfo(s.settings.timezone)).timestamp()


def test_report_once_a_day_at_nine(make_services):
    s, _ = make_services([spec("p", "p")])
    assert not digest.due(s, now=at(s, 6, 8))       # before nine: not yet
    assert digest.due(s, now=at(s, 6, 9))
    digest.mark_sent(s, now=at(s, 6, 9))
    assert not digest.due(s, now=at(s, 6, 23))      # once
    assert not digest.due(s, now=at(s, 7, 7))
    assert digest.due(s, now=at(s, 7, 10))          # the next day


def test_report_tells_what_happened(make_services):
    s, _ = make_services([spec("p", "p"), spec("flaky", "f")])
    now = time.time()
    a = s.tasks.create("сделай видео про кота", kind="video", goal="Видео про кота")
    b = s.tasks.create("игра змейка", kind="deep", goal="Игра змейка")
    c = s.tasks.create("привет", kind="chat")
    s.tasks.set_status(a, Status.COMPLETED, result="ok")
    s.tasks.set_status(b, Status.FAILED, error="Unity не собрал проект")
    s.tasks.set_status(c, Status.COMPLETED, result="привет")
    old = s.tasks.create("старое", kind="video", goal="Старое видео")
    s.tasks.set_status(old, Status.COMPLETED)
    s.db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now - 3 * 86400, old))
    from app import bugs, upgrade
    bugs.record(s.db, "KeyError: 'clips'", where="edit")
    upgrade.log_entry(s.db, 9, "Быстрее монтаж", "reverted", "хуже")
    for _ in range(6):
        monitor.record(s.db, model="flaky", prompt="x", output="", ok=False, error="timeout")
    s.router._rel_cache = None
    text = digest.build(s, now=now + 1)
    assert "готово 1, с ошибкой 1" in text
    assert "Видео про кота" in text and "Unity не собрал" in text
    assert "привет" not in text and "Старое видео" not in text   # small talk and old work are not in the day
    assert "Быстрее монтаж" in text and "reverted" in text
    assert "новых 1" in text and "flaky" in text


def test_quiet_day(make_services):
    s, _ = make_services([spec("p", "p")])
    assert "задач не было" in digest.build(s)
