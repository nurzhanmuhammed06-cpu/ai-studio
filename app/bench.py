"""Bruce Bench (plan 4.1), first version: a fixed set of short tasks with automatic checks, asked of every free
model directly (not through the fallback chain). The share each model passes goes into the rating by facts
(router.effective_quality, plan 4.2): a model that answers right climbs the queue, one that does not goes down.

It runs once a week when Bruce is idle, and on /bench. It only spends free-model calls within their limits
(paid models are skipped) and sends nothing anywhere; model code is never executed.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from typing import Any

EVERY_S = 7 * 86400
TIMEOUT_S = 60
PAUSE_S = 1.5  # between calls to one model: stay far below its per-minute limit


def _num(text: str) -> str:
    m = re.findall(r"-?\d[\d\s]*", text.replace(" ", " "))
    return m[-1].replace(" ", "").strip() if m else ""


def _json(text: str) -> Any:
    t = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = t.find(opener), t.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except ValueError:
                continue
    return None


def _person_ok(text: str) -> bool:
    d = _json(text)
    return isinstance(d, dict) and str(d.get("age")) == "34" and "алмат" in str(d.get("city", "")).lower() \
        and "иван" in str(d.get("name", "")).lower()


TASKS: list[dict[str, Any]] = [
    {"id": "math-mul", "c": "reasoning", "q": "Сколько будет 37 × 43? Ответь только числом.",
     "ok": lambda t: _num(t) == "1591"},
    {"id": "math-story", "c": "reasoning", "q": "У Пети 3 яблока, он отдал одно и купил ещё 5. Сколько у него "
                                                "яблок? Ответь только числом.", "ok": lambda t: _num(t) == "7"},
    {"id": "units", "c": "reasoning", "q": "Сколько секунд в двух часах? Ответь только числом.",
     "ok": lambda t: _num(t) == "7200"},
    {"id": "weekday", "c": "reasoning", "q": "Какой день недели будет через 3 дня после понедельника? Одно слово.",
     "ok": lambda t: "четверг" in t.lower()},
    {"id": "json-person", "c": "coding", "q": "Из текста «Иван, 34 года, живёт в Алматы» верни JSON с ключами "
                                              "name, age (число), city. Только JSON, без пояснений.",
     "ok": _person_ok},
    {"id": "json-list", "c": "coding", "q": "Верни JSON-массив чисел от 1 до 5. Только JSON.",
     "ok": lambda t: _json(t) == [1, 2, 3, 4, 5]},
    {"id": "py-output", "c": "coding", "q": "Что выведет Python: print(sorted([3, 1, 2])[::-1])? Только вывод.",
     "ok": lambda t: "[3, 2, 1]" in t},
    {"id": "py-write", "c": "coding", "q": "Напиши на Python функцию is_even(n), которая возвращает True для "
                                           "чётных чисел. Только код.",
     "ok": lambda t: bool(re.search(r"def\s+is_even\s*\(\s*n\s*\)", t)) and "% 2" in t.replace("%2", "% 2")},
    {"id": "translate", "c": "writing", "q": "Переведи на английский: «Кошка спит на окне». Только перевод.",
     "ok": lambda t: all(w in t.lower() for w in ("cat", "window")) and "sleep" in t.lower()},
    {"id": "three-colors", "c": "writing", "q": "Назови ровно три цвета радуги через запятую, без других слов.",
     "ok": lambda t: len([x for x in t.strip().strip(".").split(",") if x.strip()]) == 3 and len(t) < 80},
    {"id": "short-ru", "c": "writing", "q": "Одним предложением, не длиннее 12 слов, по-русски: зачем нужна "
                                            "резервная копия?",
     "ok": lambda t: 4 <= len(t.split()) <= 14 and bool(re.search(r"данн|потер|восстанов|сбо|файл|информац|утрат",
                                                                     t.lower()))},
    {"id": "spam", "c": "writing", "q": "Это спам? «Вы выиграли iPhone! Перейдите по ссылке, чтобы забрать "
                                        "приз». Ответь одним словом: спам или нет.",
     "ok": lambda t: "спам" in t.lower() and "нет" not in t.lower()},
]


def init(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS bench_results (id INTEGER PRIMARY KEY AUTOINCREMENT, run_at REAL NOT NULL, "
               "model TEXT NOT NULL, task TEXT NOT NULL, ok INTEGER NOT NULL, latency_ms INTEGER NOT NULL, "
               "answer TEXT)")


def due(db, now: float | None = None) -> bool:
    return (now or time.time()) - float(db.get_setting("bench_last") or 0) >= EVERY_S


async def run(router, db, tasks: list[dict[str, Any]] | None = None, pause_s: float = PAUSE_S,
              models: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Every free model answers every task; returns {model: {"passed", "total", "share"}} and stores the rows."""
    init(db)
    tasks = tasks or TASKS
    run_at = time.time()
    db.set_setting("bench_last", run_at)
    out: dict[str, dict[str, Any]] = {}

    async def one_model(m) -> None:
        passed = total = 0
        for t in tasks:
            now = time.time()
            if router._cooldown_until.get(m.id, 0) > now or not router._within_limits(m, now):
                break  # resting or out of today's calls: do not spend the owner's quota
            started = time.perf_counter()
            try:
                res = await router._call(m, [{"role": "user", "content": t["q"]}], 400, None, TIMEOUT_S)
                answer = (res.text or "").strip()
                ok = bool(answer) and bool(t["ok"](answer))
            except Exception as e:  # noqa: BLE001 — a failed call is a failed task
                answer, ok = f"ошибка: {type(e).__name__}", False
            total += 1
            passed += ok
            db.execute("INSERT INTO bench_results(run_at, model, task, ok, latency_ms, answer) VALUES(?,?,?,?,?,?)",
                       (run_at, m.id, t["id"], int(ok), int((time.perf_counter() - started) * 1000), answer[:500]))
            await asyncio.sleep(pause_s)
        if total:
            out[m.id] = {"passed": passed, "total": total, "share": passed / total}

    ms = [m for m in router.models if m.cost_per_mtok_usd == 0 and (models is None or m.id in models)]
    await asyncio.gather(*(one_model(m) for m in ms))  # models in parallel, each one's tasks in turn
    db.set_setting("bench_scores", out)
    return out


def scores(db) -> dict[str, dict[str, Any]]:
    return dict(db.get_setting("bench_scores") or {})


def bonus(db, model_id: str) -> int:
    """Quality points from the bench: -2…+2 around a pass share of 60 %; no verdict on fewer than 8 tasks."""
    sc = scores(db).get(model_id)
    if not sc or sc.get("total", 0) < 8:
        return 0
    return max(-2, min(2, round((float(sc["share"]) - 0.6) * 5)))


def report(res: dict[str, dict[str, Any]]) -> str:
    if not res:
        return "📏 Bruce Bench: ни одна бесплатная модель сейчас не доступна — попробую позже."
    rows = sorted(res.items(), key=lambda kv: -kv[1]["share"])
    return "📏 Bruce Bench — сколько задач решила каждая модель:\n" + "\n".join(
        f"{'🥇' if i == 0 else '•'} {mid}: {r['passed']}/{r['total']} ({r['share']:.0%})"
        for i, (mid, r) in enumerate(rows)) + "\n\nЭто учитывается в очереди моделей (рейтинг по фактам)."


_running: dict[int, Any] = {}


def start(s, tell: Callable) -> bool:
    key = id(s)
    if key in _running and not _running[key].done():
        return False

    async def go():
        await tell(report(await run(s.router, s.db))[:4000])
    _running[key] = asyncio.get_running_loop().create_task(go())
    return True
