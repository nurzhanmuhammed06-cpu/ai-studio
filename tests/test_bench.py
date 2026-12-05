"""Plan 4.1: KARA Bench — the same checked tasks for every free model; the result moves it in the queue."""
from app import bench
from app.router import ModelRouter

from .conftest import FakeLLM, spec


def answers_right(t):
    return {"math-mul": "1591", "math-story": "Ответ: 7", "units": "7200", "weekday": "Четверг",
            "json-person": '```json\n{"name": "Иван", "age": 34, "city": "Алматы"}\n```', "json-list": "[1,2,3,4,5]",
            "py-output": "[3, 2, 1]", "py-write": "def is_even(n):\n    return n % 2 == 0",
            "translate": "The cat is sleeping on the window.", "three-colors": "красный, жёлтый, синий",
            "short-ru": "Чтобы не потерять данные при сбое.", "spam": "Спам"}[t]


def test_every_check_accepts_a_right_answer_and_refuses_a_wrong_one():
    for t in bench.TASKS:
        assert t["ok"](answers_right(t["id"])), t["id"]
        assert not t["ok"]("не знаю"), t["id"]


async def test_bench_scores_models_and_moves_them_in_the_queue(make_services):
    by_q = {t["q"]: t["id"] for t in bench.TASKS}

    def responder(messages):
        return answers_right(by_q[messages[-1]["content"]]) if messages[-1]["content"] in by_q else "?"
    s, fake = make_services([spec("good", "g", quality=5), spec("bad", "b", quality=7)], FakeLLM(responder=responder))
    r = s.router
    assert [m.id for m in r.candidates()] == ["bad", "good"]

    orig = r._call

    async def call(m, messages, max_tokens, task_id, timeout_s=None):
        if m.id == "bad":
            raise RuntimeError("boom")
        return await orig(m, messages, max_tokens, task_id, timeout_s)
    r._call = call
    res = await bench.run(r, s.db, pause_s=0)
    assert res["good"] == {"passed": 12, "total": 12, "share": 1.0}
    assert res["bad"]["passed"] == 0
    assert bench.bonus(s.db, "good") == 2 and bench.bonus(s.db, "bad") == -2
    # the owner (05.12.2026): on the rating's first day the strong model still leads, the exam counts gradually
    assert r.facts_weight() < 0.01 and [m.id for m in r.candidates()] == ["bad", "good"]
    import time
    s.db.set_setting("rating_since", time.time() - 7 * 86400)  # a week on: the exam counts by half
    assert r.bench_bonus("good") == 1 and r.effective_quality(r.models[0]) == 6
    s.db.set_setting("rating_since", time.time() - 15 * 86400)  # two weeks on: in full
    assert [m.id for m in r.candidates()] == ["good", "bad"]  # 5+2 > 7-2
    assert not bench.due(s.db) and "good: 12/12" in bench.report(res)
    rows = s.db.all("SELECT * FROM bench_results WHERE model='good'")
    assert len(rows) == 12 and all(x["ok"] for x in rows)


def test_paid_models_are_not_benched_and_few_tasks_give_no_verdict(db):
    r = ModelRouter(db, [spec("paid", "p", cost=1.0)])
    import asyncio
    assert asyncio.run(bench.run(r, db, pause_s=0)) == {}
    db.set_setting("bench_scores", {"x": {"passed": 1, "total": 3, "share": 0.33}})
    assert bench.bonus(db, "x") == 0
