"""Stage 5 of docs/20-freedom-plan.md: self-reflection — ratings, lessons with usefulness counters, the portrait."""
import json

from app import reflect
from app.bot import wants_feedback
from app.tasks import Status

from .conftest import FakeLLM, spec


def _task(s, kind="video", status=Status.FAILED, error="Видеокарта Kaggle не настроена", goal="ролик про котов"):
    tid = s.tasks.create(goal, kind=kind, goal=goal)
    s.tasks.set_status(tid, status, **({"error": error} if status == Status.FAILED else {"result": "готово"}))
    return tid


def test_lessons_are_kept_once_and_never_secrets(db):
    assert reflect.add_lesson(db, "video", "Перед слайдами проверь, что браузер установлен.")
    assert reflect.add_lesson(db, "video", "перед слайдами — проверь, что браузер установлен!") is None  # same words
    assert reflect.add_lesson(db, "video", "ключ ghp_abcdefghijklmnopqrstuvwxyz0123 положи в env") is None
    assert reflect.add_lesson(db, "video", "коротко") is None
    assert reflect.add_lesson(db, reflect.ANY, "Отвечай по-русски и коротко, без воды.")
    got = reflect.lessons_for(db, "video", task_id=1)
    assert len(got) == 2  # its own kind and the lessons for every task
    assert reflect.lessons_for(db, "chat") == ["Отвечай по-русски и коротко, без воды."]


def test_a_lesson_that_comes_with_failures_switches_itself_off(db):
    good = reflect.add_lesson(db, "code", "Сначала запусти тесты, потом правь код.")
    bad = reflect.add_lesson(db, "code", "Не запускай тесты, это долго.")
    for tid in range(10, 16):  # the good lesson helps six times on its own
        db.execute("INSERT OR IGNORE INTO lesson_uses(task_id, lesson_id) VALUES(?,?)", (tid, good))
        reflect.settle(db, {"id": tid, "status": "completed"})
    for tid in range(1, 4):  # then three failed tasks used both lessons
        reflect.lessons_for(db, "code", task_id=tid)
        reflect.settle(db, {"id": tid, "status": "failed"})
    rows = {r["id"]: r for r in db.all("SELECT * FROM lessons")}
    assert rows[bad]["active"] == 0 and rows[bad]["hurt"] == 3
    assert rows[good]["active"] == 1 and rows[good]["helped"] == 6 and rows[good]["hurt"] == 3
    assert reflect.lessons_for(db, "code") == ["Сначала запусти тесты, потом правь код."]
    reflect.settle(db, {"id": 10, "status": "completed"})  # settled once only
    assert db.one("SELECT helped FROM lessons WHERE id=?", (good,))["helped"] == 6


def test_thumbs_down_after_success_moves_the_credit(db):
    lid = reflect.add_lesson(db, "video", "Добавь субтитры к каждому ролику.")
    reflect.lessons_for(db, "video", task_id=7)
    reflect.settle(db, {"id": 7, "status": "completed"})
    assert db.one("SELECT helped, hurt FROM lessons WHERE id=?", (lid,)) == {"helped": 1, "hurt": 0}
    reflect.rate(db, 7, False, "звук пропал")
    assert db.one("SELECT helped, hurt FROM lessons WHERE id=?", (lid,)) == {"helped": 0, "hurt": 1}
    reflect.rate(db, 7, False, "ещё раз")  # rating again does not count twice
    assert db.one("SELECT helped, hurt FROM lessons WHERE id=?", (lid,)) == {"helped": 0, "hurt": 1}
    assert reflect.rating(db, 7) is False


async def test_daily_review_writes_lessons_that_reach_the_next_prompt(make_services, settings):
    answer = {"lessons": [{"kind": "video", "lesson": "Если Kaggle не настроен, делай ролик из слайдов на сервере."},
                          {"kind": "chat", "lesson": "Когда спрашивают о задаче, сначала назови её номер и итог."}],
              "summary": "Плохо получаются ролики: зависят от Kaggle."}

    def responder(messages):
        sys = messages[0]["content"]
        if "Найди ПРИЧИНЫ" in sys:
            assert "Kaggle не настроена" in messages[1]["content"]
            return json.dumps(answer, ensure_ascii=False)
        return "ответ"
    s, fake = make_services([spec("p", "p", quality=9, comps=("writing", "reasoning"))], FakeLLM(responder=responder))
    bad = _task(s)
    _task(s, kind="project", status=Status.COMPLETED)
    tid = reflect.start_review(s)
    assert reflect.start_review(s) is None  # one at a time
    s.executor.start()
    await s.executor.run_until_idle(timeout=10)
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "Kaggle" in t["result"] and "Новые уроки" in t["result"]
    assert not reflect.due(s.db)
    self_md = (settings.data_dir / "SELF.md").read_text()
    assert "video: 1 шт., удачно 0%" in self_md and "project: 1 шт., удачно 100%" in self_md
    assert "Плохо получаются ролики" in self_md and f"#{bad}" not in self_md

    # the next chat answer carries the chat lesson in its prompt
    chat = s.tasks.create("как дела с роликом?", kind="chat")
    await s.executor.run_until_idle(timeout=10)
    await s.executor.stop()
    assert s.tasks.get(chat)["status"] == "completed"
    head = "Уроки из моих прошлых задач (учти их):\n"
    blocks = [r["messages"][0]["content"].split(head, 1)[1].split("\n\n", 1)[0]
              for r in fake.requests if head in r["messages"][0]["content"]]
    assert blocks and all("сначала назови её номер" in b for b in blocks)
    assert not any("делай ролик из слайдов" in b for b in blocks)  # a video lesson stays with video tasks
    used = s.db.one("SELECT used, helped FROM lessons WHERE kind='chat'")
    assert used == {"used": 1, "helped": 1}  # the executor settled it when the chat task completed


def test_commands_and_buttons(make_services):
    s, _ = make_services([spec("p", "p")])
    tid = _task(s, kind="video", status=Status.COMPLETED)
    assert "Формат" in reflect.command(s, "rate", "abc", None)
    assert "нет" in reflect.command(s, "rate", "999 +", None).lower()
    assert "👎" in reflect.command(s, "rate", f"#{tid} - звук тихий", None, "tg:1")
    assert reflect.rating(s.db, tid) is False
    assert "Оценки владельца" in reflect.command(s, "self", "", None) and "👎 1" in reflect.command(s, "self", "", None)
    assert "#" in reflect.command(s, "reflect", "", 5)
    assert wants_feedback({"status": "completed", "kind": "video"})
    assert not wants_feedback({"status": "completed", "kind": "chat"})
    assert not wants_feedback({"status": "failed", "kind": "video"})
    assert not wants_feedback({"status": "completed", "kind": "video", "deferred": True})
    from app.web import service_command
    reply, _ = service_command(s, 5, "self", "", "web")
    assert "Bruce о себе" in reply
