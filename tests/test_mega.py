"""Mega-project: architecture → «Да» → each phase planned when reached → milestones built, judged, retried →
daily pace → archive."""
import json
from pathlib import Path

import pytest

from app import approvals
from app.intent import parse_route, quick_intent
from app.mega import parse_arch, parse_milestones, parse_verdict

from .conftest import OWNER, FakeLLM, spec

ARCH = {"name": "mini-studio", "title": "Мини-студия", "vision": "Своя AI-студия.", "stack": "Python",
        "architecture": "core, web", "test_cmd": "python -m pytest -q", "run": "python app.py",
        "phases": [{"title": "Ядро", "goal": "чат работает"}, {"title": "Агенты", "goal": "агент пишет код"}]}


def test_parsers():
    a = parse_arch("план: " + json.dumps(ARCH, ensure_ascii=False))
    assert a["name"] == "mini-studio" and len(a["phases"]) == 2 and a["test_cmd"]
    with pytest.raises(ValueError):
        parse_arch('{"phases":[{"title":"one"}]}')
    ms = parse_milestones('{"milestones":[{"title":"A","goal":"g","criteria":["c"]},{"title":"B"}]}')
    assert [m["title"] for m in ms] == ["A"]  # a milestone without criteria is dropped
    assert parse_verdict('{"passed": true, "score": 6}')["passed"] is False
    assert parse_verdict("мусор")["passed"] is False


def test_intent_routes_huge_work_to_mega():
    assert quick_intent("Сделай свою AI-студию с агентами и генерацией видео") == "mega"
    assert quick_intent("создай огромную платформу для обучения") == "mega"
    assert quick_intent("создай игру змейка") == "deep"  # an ordinary game stays a deep project
    assert parse_route('{"kind":"mega","project":null,"request":"своя студия"}')["kind"] == "mega"


async def test_mega_project_end_to_end(make_services):
    judged = {"n": 0}

    def responder(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        if "главный архитектор" in system:
            return json.dumps(ARCH, ensure_ascii=False)
        if "Спланируй этапы ТЕКУЩЕЙ фазы" in system:
            title = "Чат" if "ТЕКУЩАЯ фаза 1" in user else "Агент"
            return json.dumps({"milestones": [{"title": title, "goal": "есть", "criteria": ["работает"]}]},
                              ensure_ascii=False)
        if "агент-программист" in system:
            if "Шаг 1 из" in user:
                return json.dumps({"tool": "write", "path": "docs/PROGRESS.md", "content": "этап готов"})
            return json.dumps({"tool": "done", "summary": "этап сделан"})
        if "строгий ревьюер" in system:
            return '{"score": 9, "verdict": "ок", "fixes": []}'
        if "техлид-ревьюер" in system:
            judged["n"] += 1
            assert "Критерии" in user and "этап готов" in user  # the judge sees the progress log
            if "Этап: Агент" in user and judged["n"] == 2:  # the second phase's milestone fails once
                return '{"passed": false, "score": 4, "verdict": "нет агента", "fixes": ["добавь агента"]}'
            return '{"passed": true, "score": 9, "verdict": "работает", "fixes": []}'
        return "ok"

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    tid = s.tasks.create("сделай свою AI-студию", kind="mega", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(30)
        t = s.tasks.get(tid)
        assert t["status"] == "waiting" and "Мини-студия" in t["checkpoint"]["approval"]["question"]
        approvals.decide(s.tasks, tid, "mega_arch", True)
        s.executor.wake()
        await s.executor.run_until_idle(90)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    cp = t["checkpoint"]
    assert set(cp["plans"]) == {"0", "1"}  # each phase planned when it was reached
    reports = cp["reports"]
    assert [(r["phase"], r["passed"], r["rounds"]) for r in reports] == [(1, True, 1), (2, True, 2)], reports
    assert Path(cp["zip"]).exists() and "принято 2 из 2" in t["result"]
    texts = [x["progress"] for x in sent if x.get("progress")]
    assert any("фаза 2/2" in x for x in texts) and any("готова" in x for x in texts)
    children = [x for x in s.tasks.list(limit=50) if x["parent_id"] == tid]
    assert len(children) == 3 and all(c["kind"] == "code" for c in children)
    assert int(s.db.get_setting(f"mega_rounds:{__import__('datetime').date.today().isoformat()}")) == 3


async def test_daily_limit_puts_the_project_to_sleep_until_tomorrow(make_services):
    from app.executor import Deferred
    from app.mega import MegaProject
    s, _ = make_services([spec("p", "p")])
    mp = MegaProject(None, s.tasks, None, s.settings.data_dir / "projects", db=s.db)
    s.db.set_setting("mega_daily", 2)
    mp._spend_round()
    mp._spend_round()
    with pytest.raises(Deferred) as e:
        mp._spend_round()
    assert e.value.retry_at and "завтра" in str(e.value)
