"""Chat answers see what Wayne is doing: active tasks, finished results, approvals, the VM."""
import pytest

from app.azure_vm import remember_power
from app.bot import remember_outcome
from app.tasks import Status

from .conftest import OWNER, FakeLLM, spec


@pytest.mark.asyncio
async def test_chat_sees_tasks_results_and_approvals(make_services):
    s, fake = make_services([spec("a", "alpha")], FakeLLM())
    game = s.tasks.create("сделай игру змейка", kind="project", goal="Игра змейка", chat_id=OWNER)
    s.tasks.update_checkpoint(game, plan={"name": "Snake"})
    s.tasks.set_status(game, Status.COMPLETED, result="Готово: змейка на canvas, 3 файла")
    web = s.tasks.create("зарегистрируйся на сайте", kind="web", goal="Регистрация на сайте", chat_id=OWNER)
    s.tasks.update_checkpoint(web, approval={"key": "k", "question": "Нажать «Отправить»?"})
    s.tasks.set_status(web, Status.WAITING)
    vid = s.tasks.create("ролик про космос", kind="video", goal="Ролик про космос", chat_id=OWNER)
    s.tasks.update_checkpoint(vid, deferred_reason="все модели заняты")

    tid = s.tasks.create("что сейчас происходит?", kind="chat", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(5)
    finally:
        await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "completed"
    system = next(m["content"] for m in fake.requests[-1]["messages"] if m["role"] == "system")
    assert "Состояние системы" in system
    assert f"#{game}" in system and "змейка на canvas" in system and "Snake" in system
    assert f"#{web}" in system and "Нажать «Отправить»?" in system
    assert f"#{tid} " not in system  # the question itself is not listed as work in progress


def test_vm_state_and_finished_pipeline_reach_the_dialog(make_services):
    s, _ = make_services([spec("a", "alpha")])
    from app.awareness import system_state
    assert "не настроено" in system_state(s)

    class VM:
        name = "wayne-win"
    s.vm = VM()
    remember_power(s.db, "running")
    assert "wayne-win" in system_state(s) and "работает" in system_state(s)

    tid = s.tasks.create("сделай игру", kind="project", goal="Игра", chat_id=OWNER)
    s.tasks.set_status(tid, Status.COMPLETED, result="Архив готов")
    remember_outcome(s, OWNER, s.tasks.get(tid))
    last = s.memory.recent_dialog(OWNER)[-1]
    assert last["role"] == "assistant" and f"#{tid}" in last["content"] and "Архив готов" in last["content"]
