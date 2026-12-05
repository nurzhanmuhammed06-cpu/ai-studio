"""Mega-project (`/mega …`, or «сделай свою AI-студию», «огромная система …»): work that takes days or weeks.

A deep project (app/studio.py) plans 4–8 milestones up front and finishes in hours. A mega-project is too big to
plan in detail at once, so KARA works like a lead engineer on a long project:

1. Architecture: the strongest model writes the vision, the stack, the architecture, the command that runs the
   tests, and 3–12 phases (each a working, usable increment). The owner approves it with «Да».
2. Rolling planning: at the start of each phase KARA looks at what really exists (files, docs/PROGRESS.md,
   the last test run) and plans that phase's 2–6 milestones with checkable criteria. Later phases are planned
   only when reached, so they build on what was actually made, not on what was guessed weeks ago.
3. Each milestone is a coding sub-task (app/coder.py: the subscription agents with KARA's terminal, then the
   free models) in the one project folder. Then KARA runs the tests itself and a strict judge compares code,
   tests and report with the criteria; failed → another round with the concrete problems (MAX_ROUNDS).
   After an accepted milestone the folder is committed to its own git history and docs/PROGRESS.md grows.
4. Pace: at most `mega_daily` milestone rounds a day (setting, default 8), so the owner's own tasks and the
   agents' subscription limits come first; over the limit the project sleeps until the next day.
5. Reports after every milestone and phase; at the end an archive. Everything lives in the checkpoint and the
   sub-tasks: restarts, model switches, limits and days off only pause it. /cancel stops it.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Any

from . import approvals, critic
from .executor import Deferred, PermanentError, Suspend
from .projects import make_zip

MAX_PHASES = 12
MAX_MILESTONES = 6      # per phase
MAX_ROUNDS = 3          # build + up to 2 fix rounds per milestone
MILESTONE_STEPS = 60    # tool steps of the free-model loop per round
AGENT_TIMEOUT_S = 3600  # a subscription agent may work up to an hour on one round
DAILY_DEFAULT = 8
PASS_SCORE = 7
TEST_TIMEOUT_S = 900

ARCH_PROMPT = (
    "Ты — главный архитектор и техлид. Пользователь просит ОГРОМНЫЙ проект, который делается днями и неделями "
    "(например, своя AI-студия, платформа, сложная система из многих частей). Спроектируй его реалистично: "
    "сначала работающее ядро, потом наращивание. Выбери стек, который запускается на Linux без платных сервисов "
    "(по умолчанию Python 3.13 + веб-интерфейс; внешние API — через ключи из переменных окружения, без ключей в "
    "коде). Обязательно автотесты (pytest или npm test) и одна команда, которая их запускает. "
    f"Разбей работу на 3–{MAX_PHASES} фаз; каждая фаза заканчивается чем-то работающим, что можно показать. "
    "Детальные этапы фаз НЕ пиши — их спланируют, когда фаза начнётся. "
    "Ответь ТОЛЬКО JSON: "
    '{"name":"латиницей-через-дефис","title":"название по-русски","vision":"что это и для кого, 3–5 предложений",'
    '"stack":"языки, фреймворки, хранилище","architecture":"модули и как они связаны, 5–15 строк",'
    '"test_cmd":"команда запуска всех тестов","run":"как запустить проект",'
    '"phases":[{"title":"...","goal":"что будет работать в конце фазы"}]}'
)

PHASE_PROMPT = (
    "Ты техлид большого проекта. Спланируй этапы ТЕКУЩЕЙ фазы по тому, что реально уже сделано (файлы, журнал "
    "прогресса, результат тестов), а не по догадкам. "
    f"2–{MAX_MILESTONES} этапов; каждый — посильная работа для одного агента-программиста за час: конкретный "
    "результат и 3–6 критериев, которые проверяются запуском тестов или кода. Последний этап фазы — интеграция и "
    "проверка, что цель фазы достигнута. "
    'Ответь ТОЛЬКО JSON: {"milestones":[{"title":"...","goal":"что появится","criteria":["..."]}]}'
)

BUILD_PROMPT = """Ты работаешь над большим проектом, этап за этапом, в текущей папке проекта.

Проект: {title}
Видение: {vision}
Стек: {stack}
Архитектура:
{architecture}
Тесты запускаются командой: {test_cmd}

Фазы проекта:
{phases}

СЕЙЧАС: фаза {pn} «{ptitle}», этап {mn} из {mcount} — {mtitle}
Что должно появиться: {goal}
Критерии готовности (будут проверены запуском тестов и кода):
{criteria}
{fixes}
Правила:
- Сохрани всё, что уже работает. Пиши полный рабочий код, без заглушек и TODO; модули — по архитектуре.
- Добавь или обнови тесты для нового и запусти ВСЕ тесты ({test_cmd}); исправляй, пока не пройдут.
- Ключи и пароли — только из переменных окружения, никогда в коде и тестах.
- В конце допиши в docs/PROGRESS.md раздел этого этапа: что сделано, как проверить, что осталось. Поддерживай
  README.md (как запустить).
- Ничего не публикуй и не отправляй наружу.
В конце — краткий отчёт по-русски: что сделано на этом этапе и как проверить."""

JUDGE_PROMPT = (
    "Ты строгий техлид-ревьюер. Тебе дают критерии этапа, результат запуска тестов, журнал прогресса, отчёт "
    "разработчика и код. Реши, выполнен ли этап. Не верь отчёту на слово: опирайся на код и тесты. Упавшие тесты, "
    "заглушки, ключи в коде — этап не принят. "
    'Ответь ТОЛЬКО JSON: {"passed": true|false, "score": 0-10, "verdict": "одна фраза по-русски", '
    '"fixes": ["конкретная проблема и что исправить", "..."]} (не больше 6 правок).'
)


def _json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("ответ не в JSON")
    return json.loads(m.group(0))


def parse_arch(raw: str) -> dict[str, Any]:
    d = _json(raw)
    phases = [{"title": str(p["title"])[:120], "goal": str(p.get("goal") or "")[:600]}
              for p in (d.get("phases") or [])[:MAX_PHASES] if isinstance(p, dict) and p.get("title")]
    if len(phases) < 2:
        raise ValueError("в архитектуре меньше двух фаз")
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(d.get("name") or "project")).strip("-")[:40] or "project"
    return {"name": name, "title": str(d.get("title") or name)[:120], "vision": str(d.get("vision") or "")[:1500],
            "stack": str(d.get("stack") or "")[:400], "architecture": str(d.get("architecture") or "")[:4000],
            "test_cmd": str(d.get("test_cmd") or "").strip()[:200], "run": str(d.get("run") or "")[:300],
            "phases": phases}


def parse_milestones(raw: str) -> list[dict[str, Any]]:
    d = _json(raw)
    out = []
    for x in (d.get("milestones") or [])[:MAX_MILESTONES]:
        if not isinstance(x, dict):
            continue
        crit = [str(c)[:300] for c in (x.get("criteria") or []) if str(c).strip()][:6]
        if x.get("title") and crit:
            out.append({"title": str(x["title"])[:120], "goal": str(x.get("goal") or "")[:600], "criteria": crit})
    if not out:
        raise ValueError("в плане фазы нет этапов")
    return out


def parse_verdict(raw: str) -> dict[str, Any]:
    try:
        d = _json(raw)
    except (ValueError, json.JSONDecodeError):
        d = {}
    try:
        score = max(0, min(10, int(d.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    return {"passed": bool(d.get("passed")) and score >= PASS_SCORE, "score": score,
            "verdict": str(d.get("verdict") or "судья ответил не по формату")[:300],
            "fixes": [str(f)[:400] for f in (d.get("fixes") or []) if str(f).strip()][:6]}


def arch_text(a: dict[str, Any]) -> str:
    ph = "\n".join(f"{i}. {p['title']} — {p['goal']}" for i, p in enumerate(a["phases"], 1))
    return (f"🏛 {a['title']}\n{a['vision']}\n\nСтек: {a['stack']}\nАрхитектура:\n{a['architecture']}\n\n"
            f"Фазы:\n{ph}")


def guess_test_cmd(root: Path) -> str:
    if (root / "package.json").exists():
        return "npm test --silent"
    if (root / "tests").is_dir() or any(root.glob("test_*.py")):
        return "python -m pytest -q"
    return ""


def _today() -> str:
    return dt.date.today().isoformat()


class MegaProject:
    def __init__(self, manager, tasks, coder, projects_dir: Path, db=None):
        self.m = manager
        self.tasks = tasks
        self.coder = coder
        self.db = db
        self.base = Path(projects_dir)
        self.notify = None  # async fn(task-like dict), set by build_services

    @property
    def handlers(self):
        return {"mega": self.handle}

    # ---- pace ------------------------------------------------------------------------------------------------
    def daily_limit(self) -> int:
        try:
            return max(1, int((self.db.get_setting("mega_daily") if self.db else None) or DAILY_DEFAULT))
        except (TypeError, ValueError):
            return DAILY_DEFAULT

    def _spend_round(self) -> None:
        """Count one milestone round for today; over the daily limit the project sleeps until tomorrow."""
        if self.db is None:
            return
        key = f"mega_rounds:{_today()}"
        used = int(self.db.get_setting(key) or 0)
        if used >= self.daily_limit():
            tomorrow = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time(0, 5))
            raise Deferred(f"дневной лимит мега-проектов ({used} этапов) исчерпан, продолжу завтра",
                           retry_at=tomorrow.timestamp())
        self.db.set_setting(key, used + 1)

    async def _progress(self, task: dict[str, Any], text: str) -> None:
        if self.notify and task.get("chat_id"):
            await self.notify({"id": task["id"], "chat_id": task["chat_id"], "progress": text, "screenshot": None,
                               "kind": "mega", "status": "running", "checkpoint": {}})

    # ---- the long loop ---------------------------------------------------------------------------------------
    async def handle(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        root = self.base / str(tid)
        root.mkdir(parents=True, exist_ok=True)

        arch = cp.get("arch")
        if not arch:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": ARCH_PROMPT},
                                                         {"role": "user", "content": task["request"]}],
                                          competency="reasoning", sensitive=False, max_tokens=4000, heavy=True)
            try:
                arch = parse_arch(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"не удалось разобрать архитектуру: {e}") from e  # retried
            cp = self.tasks.update_checkpoint(tid, arch=arch, phase=0, milestone=0, round=0, plans={},
                                              reports=[], plan={"name": arch["name"]})
        if not approvals.ask(self.tasks, task, "mega_arch",
                             arch_text(arch) + "\n\nДелаем так? Это проект на дни: до "
                             f"{self.daily_limit()} этапов в день, отчёт после каждого. Остановить: /cancel {tid}."):
            return arch_text(arch) + "\n\nВы ответили «Нет». Напишите, что изменить, и запустите заново: /mega …"

        phases = arch["phases"]
        while int(cp.get("phase", 0)) < len(phases):
            pi = int(cp["phase"])
            plans = dict(cp.get("plans") or {})
            ms = plans.get(str(pi))
            if not ms:
                ms = await self._plan_phase(task, arch, pi, root, cp)
                plans[str(pi)] = ms
                cp = self.tasks.update_checkpoint(tid, plans=plans, milestone=0, round=0)
                self.tasks.note(tid, "phase", f"фаза {pi + 1}: {len(ms)} этапов")
                await self._progress(task, f"🏛 #{tid} · фаза {pi + 1}/{len(phases)} «{phases[pi]['title']}»: "
                                           + "; ".join(m["title"] for m in ms))
            while int(cp.get("milestone", 0)) < len(ms):
                mi = int(cp["milestone"])
                m = ms[mi]
                child_id = cp.get("child")
                if not child_id:
                    self._spend_round()
                    child_id = self._start_round(task, arch, pi, ms, mi, cp)
                    cp = self.tasks.update_checkpoint(tid, child=child_id)
                    raise Suspend([child_id], f"фаза {pi + 1}, этап {mi + 1}: {m['title']}")
                child = self.tasks.get(child_id)
                if child and child["status"] not in ("completed", "failed", "cancelled"):
                    raise Suspend([child_id], f"фаза {pi + 1}, этап {mi + 1}: {m['title']}")
                if child is None or child["status"] == "cancelled":
                    raise PermanentError("подзадача этапа отменена — проект остановлен")
                cp = await self._review(task, arch, pi, ms, mi, child, root, cp)
            reports = [r for r in cp.get("reports") or [] if r.get("phase") == pi + 1]
            await self._progress(task, f"🏁 #{tid} · фаза {pi + 1}/{len(phases)} «{phases[pi]['title']}» готова: "
                                       f"этапов принято {sum(r['passed'] for r in reports)} из {len(reports)}.")
            cp = self.tasks.update_checkpoint(tid, phase=pi + 1, milestone=0, round=0, child=None, fixes=None)
        return self._finish(task, arch, cp, root)

    async def _plan_phase(self, task, arch, pi: int, root: Path, cp: dict[str, Any]) -> list[dict[str, Any]]:
        progress = (root / "docs" / "PROGRESS.md")
        done = "\n".join(f"{r['phase']}.{r['milestone']} {r['title']}: {'принят' if r['passed'] else 'с замечаниями'}"
                         for r in cp.get("reports") or []) or "(пока ничего)"
        user = (f"{arch_text(arch)}\n\nТЕКУЩАЯ фаза {pi + 1}: {arch['phases'][pi]['title']} — "
                f"{arch['phases'][pi]['goal']}\n\nСделано:\n{done}\n\nЖурнал прогресса:\n"
                f"{progress.read_text(encoding='utf-8', errors='replace')[-6000:] if progress.exists() else '(нет)'}"
                f"\n\nФайлы проекта:\n{self.coder._tree(root)[:4000]}\n\nПоследний запуск тестов:\n"
                f"{(cp.get('last_tests') or '(не запускались)')[-2000:]}")
        raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": PHASE_PROMPT},
                                                     {"role": "user", "content": user}],
                                      competency="reasoning", sensitive=False, max_tokens=2500, heavy=True)
        try:
            return parse_milestones(raw)
        except (ValueError, json.JSONDecodeError) as e:
            raise RuntimeError(f"не удалось разобрать план фазы: {e}") from e

    def _start_round(self, task, arch, pi: int, ms: list, mi: int, cp: dict[str, Any]) -> int:
        m = ms[mi]
        phases = "\n".join(f"{n}. {p['title']}" + (" ✓" if n - 1 < pi else " ← сейчас" if n - 1 == pi else "")
                           for n, p in enumerate(arch["phases"], 1))
        fixes = cp.get("fixes") or []
        fixes_txt = ("\nЭТО ДОРАБОТКА. Проверка прошлого раунда нашла проблемы — исправь их все:\n"
                     + "\n".join(f"- {f}" for f in fixes) + "\n") if fixes else ""
        request = BUILD_PROMPT.format(
            title=arch["title"], vision=arch["vision"], stack=arch["stack"], architecture=arch["architecture"],
            test_cmd=arch["test_cmd"] or "python -m pytest -q", phases=phases, pn=pi + 1,
            ptitle=arch["phases"][pi]["title"], mn=mi + 1, mcount=len(ms), mtitle=m["title"], goal=m["goal"],
            criteria="\n".join(f"- {c}" for c in m["criteria"]), fixes=fixes_txt)
        rnd = int(cp.get("round", 0))
        child = self.tasks.create(request, kind="code", goal=f"#{task['id']} {pi + 1}.{mi + 1}: {m['title']}"
                                  + (f" (доработка {rnd})" if rnd else ""),
                                  priority=task["priority"], parent_id=task["id"])
        self.tasks.checkpoint(child, {"project": task["id"], "quiet": True, "max_steps": MILESTONE_STEPS,
                                      "agent_timeout_s": AGENT_TIMEOUT_S})
        return child

    async def _run(self, task, cmd: str, timeout: float) -> tuple[int, str]:
        sb = self.coder.sandbox
        if not cmd or sb is None or not sb.enabled:
            return -1, "(запуск команд недоступен)"
        try:
            r = await sb.run(str(task["id"]), cmd, timeout)
        except Exception as e:  # noqa: BLE001 — the sandbox is down: judge without the run
            return -1, f"(песочница недоступна: {e})"
        return int(r.get("code", -1)), f"exit code {r.get('code')}\n{(r.get('stdout') or '')[-4000:]}\n" \
                                       f"{(r.get('stderr') or '')[-2000:]}"

    async def _review(self, task, arch, pi: int, ms: list, mi: int, child: dict, root: Path,
                      cp: dict[str, Any]) -> dict[str, Any]:
        tid = task["id"]
        m = ms[mi]
        rnd = int(cp.get("round", 0))
        test_cmd = arch.get("test_cmd") or guess_test_cmd(root)
        code, tests = await self._run(task, test_cmd, TEST_TIMEOUT_S) if test_cmd else (-1, "(тестов нет)")
        if child["status"] == "failed":
            verdict = {"passed": False, "score": 0, "verdict": "агент не довёл этап до конца",
                       "fixes": [f"прошлый раунд упал: {(child.get('error') or '')[:300]}"]}
        else:
            progress = root / "docs" / "PROGRESS.md"
            user = (f"Этап: {m['title']}\nЧто должно появиться: {m['goal']}\nКритерии:\n"
                    + "\n".join(f"- {c}" for c in m["criteria"])
                    + f"\n\nТесты ({test_cmd or 'нет'}):\n{tests}\n\nЖурнал прогресса (конец):\n"
                      f"{progress.read_text(encoding='utf-8', errors='replace')[-3000:] if progress.exists() else '(нет)'}"
                      f"\n\nОтчёт разработчика:\n{(child.get('result') or '')[:3000]}\n\n"
                      f"Код:\n{self.coder._dump(root, limit=40_000)}")
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": JUDGE_PROMPT},
                                                         {"role": "user", "content": user}],
                                          competency="coding", sensitive=False, max_tokens=1500)
            verdict = parse_verdict(raw)
        if test_cmd and code not in (0, -1):
            verdict["passed"] = False
            verdict["fixes"] = [f"тесты не проходят ({test_cmd}):\n{tests[-1500:]}"] + verdict["fixes"]
        if verdict["passed"] or rnd + 1 >= MAX_ROUNDS:
            await self._run(task, "git init -q 2>/dev/null; git add -A && git -c user.name=KARA -c user.email=kara@local "
                                  f"commit -qm 'phase {pi + 1}, milestone {mi + 1}: {m['title'][:60]}' || true", 120)
            report = {"phase": pi + 1, "milestone": mi + 1, "title": m["title"], "passed": verdict["passed"],
                      "score": verdict["score"], "verdict": verdict["verdict"], "rounds": rnd + 1,
                      "open_issues": [] if verdict["passed"] else verdict["fixes"], "at": time.time()}
            cp = self.tasks.update_checkpoint(tid, reports=list(cp.get("reports") or []) + [report],
                                              milestone=mi + 1, round=0, child=None, fixes=None, last_tests=tests)
            status = "✅ принят" if verdict["passed"] else "⚠️ принят с замечаниями (кончились попытки)"
            self.tasks.note(tid, "milestone", f"{pi + 1}.{mi + 1} {m['title']}: {verdict['score']}/10")
            await self._progress(task, f"🏗 #{tid} · фаза {pi + 1}, этап {mi + 1}/{len(ms)} «{m['title']}» {status} "
                                       f"({verdict['score']}/10, раундов {rnd + 1})\n{verdict['verdict']}")
        else:
            cp = self.tasks.update_checkpoint(tid, round=rnd + 1, child=None, fixes=verdict["fixes"], last_tests=tests)
            self.tasks.note(tid, "milestone_retry", f"{pi + 1}.{mi + 1}: {verdict['score']}/10 — {verdict['verdict']}")
        return cp

    def _finish(self, task, arch, cp: dict[str, Any], root: Path) -> str:
        tid = task["id"]
        z = make_zip(root, self.base / f"{tid}.zip")
        self.tasks.update_checkpoint(tid, zip=str(z))
        reports = cp.get("reports") or []
        passed = sum(1 for r in reports if r["passed"])
        lines = [f"{'✅' if r['passed'] else '⚠️'} {r['phase']}.{r['milestone']} {r['title']} — {r['score']}/10"
                 for r in reports]
        return (f"🏛 {arch['title']} готов: фаз {len(arch['phases'])}, этапов принято {passed} из {len(reports)}.\n"
                f"{arch['vision']}\n\n" + "\n".join(lines[-40:])
                + f"\n\nЗапуск: {arch.get('run') or 'см. README.md'}. Доработать: «улучши #{tid} …».")


def view(task: dict[str, Any], child: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the web app's «Проекты» tab shows about one mega-project (no code, no prompts)."""
    cp = task.get("checkpoint") or {}
    arch = cp.get("arch") or {}
    phases = arch.get("phases") or []
    pi, mi = int(cp.get("phase", 0)), int(cp.get("milestone", 0))
    plans = cp.get("plans") or {}
    reports = cp.get("reports") or []
    current = plans.get(str(pi)) or []
    done_phases = min(pi, len(phases))
    frac = (done_phases + (mi / len(current) if current and pi < len(phases) else 0)) / len(phases) if phases else 0
    approval = cp.get("approval") or {}
    return {
        "id": task["id"], "status": task["status"], "request": (task.get("request") or "")[:600],
        "title": arch.get("title") or (task.get("goal") or "")[:120], "vision": arch.get("vision") or "",
        "stack": arch.get("stack") or "", "run": arch.get("run") or "",
        "phases": [{"title": p["title"], "goal": p.get("goal", ""),
                    "state": "done" if i < pi else "now" if i == pi and task["status"] != "completed" else
                    "done" if task["status"] == "completed" else "later"} for i, p in enumerate(phases)],
        "phase": pi, "milestones": [{"title": m["title"], "goal": m.get("goal", ""),
                                     "state": "done" if i < mi else "now" if i == mi else "later"}
                                    for i, m in enumerate(current)],
        "round": int(cp.get("round", 0)), "progress": round(100 * (1.0 if task["status"] == "completed" else frac)),
        "reports": [{k: r.get(k) for k in ("phase", "milestone", "title", "passed", "score", "verdict", "rounds", "at")}
                    for r in reports[-12:]][::-1],
        "accepted": sum(1 for r in reports if r.get("passed")), "built": len(reports),
        "approval": {"key": approval.get("key"), "question": approval.get("question")} if approval.get("key") else None,
        "working_on": (child or {}).get("goal") if child and child.get("status") not in ("completed", "failed",
                                                                                         "cancelled") else None,
        "error": (task.get("error") or "")[:500], "zip": cp.get("zip") or "",
        "created_at": task.get("created_at"), "updated_at": task.get("updated_at"),
    }
