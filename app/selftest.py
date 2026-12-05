"""Live self-check on the server (level 2 of the tests in docs/20-freedom-plan.md): /selftest, or

    docker compose exec studio python scripts/smoke_live.py

pytest proves the code; this proves THIS server works: the database, the sandbox with its browser, a real model
answer, the web app and its interface (the bug finder's patrol), the host services, the workers, disk and memory.
It spends at most one short free-model call, sends nothing to anyone and changes nothing but the bug list.
Each check: ("ok" | "warn" | "fail", name, detail).
"""
from __future__ import annotations

import asyncio
import shutil
import time
from typing import Any

Check = tuple[str, str, str]
ICON = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
CLI_AGENTS = ("agy", "claude", "codex", "copilot")


async def _guard(name: str, coro, timeout: float = 180) -> Check:
    try:
        return await asyncio.wait_for(coro, timeout)
    except TimeoutError:
        return ("fail", name, f"не ответило за {timeout:.0f} с")
    except Exception as e:  # noqa: BLE001 — a check that crashes is a failed check, not a crashed self-test
        return ("fail", name, f"{type(e).__name__}: {str(e)[:300]}")


async def check_db(s) -> Check:
    ok = s.db.one("PRAGMA quick_check")
    mode = s.db.one("PRAGMA journal_mode")
    val = next(iter(ok.values())) if ok else "?"
    jm = next(iter(mode.values())) if mode else "?"
    return ("ok" if val == "ok" else "fail", "база данных", f"проверка: {val}, журнал: {jm}, задач: {sum(s.tasks.counts().values())}")


async def check_sandbox(s) -> Check:
    sb = s.manager.sandbox
    if sb is None:
        return ("fail", "песочница", "не подключена")
    if not sb.enabled:
        return ("fail", "песочница", "не настроена (SANDBOX_URL/SANDBOX_TOKEN) — самоулучшение не сможет сдавать экзамен")
    r = await sb.run("", "python -c 'import sys;print(sys.version.split()[0])'; command -v ffmpeg >/dev/null && echo ffmpeg; "
                         "(test -x \"${CHROMIUM_PATH:-/opt/pw-browsers/chromium}\" && echo 1 || echo 0)", timeout=60)
    out = (r.get("stdout") or "").split()
    if r.get("code") != 0 or not out:
        return ("fail", "песочница", (r.get("stderr") or "нет ответа")[-300:])
    has_ff = "ffmpeg" in out
    has_browser = out[-1].isdigit() and int(out[-1]) > 0
    st = "ok" if has_ff and has_browser else "warn"
    return (st, "песочница", f"Python {out[0]}, ffmpeg {'есть' if has_ff else 'НЕТ'}, "
                             f"браузер {'есть' if has_browser else 'НЕТ (экзамен не увидит тесты видео и веба)'}")


async def check_model(s) -> Check:
    if not s.router.models:
        return ("fail", "модели", "не настроено ни одной бесплатной модели")
    t0 = time.monotonic()
    res = await s.router.chat([{"role": "user", "content": "Ответь одним словом: ок"}], max_tokens=300, timeout_s=60)
    took = time.monotonic() - t0
    return ("ok" if (res.text or "").strip() else "warn", "модели",
            f"ответила {res.model_id} за {took:.1f} с; настроено моделей: {len(s.router.models)}")


async def check_web_and_ui(s) -> Check:
    from . import bug_finder
    run = await bug_finder.BugFinder(s).patrol("самопроверка")
    probs = run.get("problems") or []
    notes = "; ".join(run.get("notes") or [])
    if probs:
        return ("fail" if run.get("new") else "warn", "веб и интерфейс",
                f"проверено {run['checked']}, проблем {len(probs)}: " + "; ".join(probs[:4]))
    return ("ok", "веб и интерфейс", f"проверено {run['checked']} адресов и команд" + (f" ({notes})" if notes else ""))


async def check_host(s) -> Check:
    from . import self_update as su
    d = su.update_dir(s.settings.data_dir)
    parts = [f"обновление {'установлено' if su.installed(d) else 'НЕ установлено'}"]
    parts.append("самоулучшение " + ("выключено (/upgrade on)" if (d / "upgrade.off").exists() else "включено"))
    from . import host
    parts.append("руки на сервере " + ("установлены" if host.available(s.settings.data_dir) else "НЕ установлены"))
    return ("ok" if su.installed(d) else "warn", "службы сервера", ", ".join(parts))


async def check_workers(s) -> Check:
    if s.workers is None:
        return ("warn", "рабочие", "приём рабочих выключен")
    ws = s.workers.list()
    if not ws:
        return ("warn", "рабочие", "ни одного рабочего не подключено")
    on = [w["name"] for w in ws if w["online"]]
    off = [w["name"] for w in ws if not w["online"]]
    return ("ok" if on else "warn", "рабочие",
            f"на связи: {', '.join(on) or 'никого'}" + (f"; не на связи: {', '.join(off)}" if off else ""))


async def check_agents(s) -> Check:
    found = [a for a in CLI_AGENTS if shutil.which(a)]
    missing = [a for a in CLI_AGENTS if a not in found]
    return ("ok" if "agy" in found else "warn", "агенты-программисты",
            f"есть: {', '.join(found) or 'никого'}" + (f"; нет: {', '.join(missing)}" if missing else ""))


async def check_resources(s) -> Check:
    from . import health
    h = health.snapshot(s)
    probs = health.problems(h)
    return ("warn" if probs else "ok", "диск и память",
            f"диск свободно {h['disk_free_gb']} ГБ ({h['disk_used_pct']}% занято), память свободно "
            f"{h['mem_available_gb']} из {h['mem_total_gb']} ГБ" + (f"; {'; '.join(probs)}" if probs else ""))


async def check_reflection(s) -> Check:
    from . import reflect
    reflect.ensure(s.db)
    n = s.db.one("SELECT COUNT(*) AS n FROM lessons WHERE active=1")["n"]
    last = float(s.db.get_setting("reflect_last") or 0)
    when = time.strftime("%d.%m %H:%M", time.localtime(last)) if last else "ещё не было"
    return ("ok", "саморефлексия", f"уроков в работе: {n}, последний разбор: {when}")


CHECKS = (("база данных", check_db), ("песочница", check_sandbox), ("модели", check_model),
          ("веб и интерфейс", check_web_and_ui), ("службы сервера", check_host), ("рабочие", check_workers),
          ("агенты-программисты", check_agents), ("диск и память", check_resources),
          ("саморефлексия", check_reflection))


async def run(s, skip: tuple[str, ...] = ()) -> list[Check]:
    out = []
    for name, fn in CHECKS:
        if name in skip:
            continue
        out.append(await _guard(name, fn(s), timeout=600 if name == "веб и интерфейс" else 180))
    return out


def report(results: list[Check]) -> str:
    bad = sum(r[0] == "fail" for r in results)
    warn = sum(r[0] == "warn" for r in results)
    head = ("✅ Самопроверка: всё работает." if not bad and not warn else
            f"{'❌' if bad else '⚠️'} Самопроверка: ошибок {bad}, предупреждений {warn}.")
    return head + "\n\n" + "\n".join(f"{ICON[st]} {name}: {detail}" for st, name, detail in results)


DAILY_S = 24 * 3600
DAILY_SKIP = ("веб и интерфейс",)  # the bug finder patrols the web on its own schedule


def due(db, now: float | None = None) -> bool:
    now = now or time.time()
    return now - float(db.get_setting("selftest_daily_at") or 0) >= DAILY_S


async def daily(s, now: float | None = None) -> str | None:
    """Plan 6.3, self-diagnosis once a day: the owner hears only about problems that are new since the last
    day (a disk filling up, a worker gone, the sandbox without its browser); the full report is in /selftest."""
    now = now or time.time()
    results = await run(s, skip=DAILY_SKIP)
    s.db.set_setting("selftest_daily_at", now)
    bad = {f"{name}: {detail}"[:300] for st, name, detail in results if st == "fail"}
    seen = set(s.db.get_setting("selftest_daily_bad") or [])
    s.db.set_setting("selftest_daily_bad", sorted({b.split(":", 1)[0] for b in bad}))
    fresh = sorted(b for b in bad if b.split(":", 1)[0] not in seen)
    if not fresh:
        return None
    return ("🩺 Ежедневная самопроверка нашла новое:\n" + "\n".join(f"❌ {b}" for b in fresh) +
            "\n\nПолный отчёт: /selftest")


_running: dict[int, Any] = {}


def start(s, tell) -> bool:
    """/selftest: in the background, the report through tell(text); False if one is already running."""
    key = id(s)
    if key in _running and not _running[key].done():
        return False

    async def go():
        await tell(report(await run(s))[:4000])
    _running[key] = asyncio.get_running_loop().create_task(go())
    return True
