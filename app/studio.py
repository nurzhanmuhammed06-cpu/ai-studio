"""Deep project (`/deep …`, or plain "сделай игру …"): a long, multi-stage build instead of a single pass.

The old project pipeline wrote every file once on free models and only checked syntax, so games came out
primitive. A deep project works like a small studio and can run for hours:

1. Design: the strongest available model writes a design document with 4–8 milestones; each milestone has
   concrete, checkable criteria and the controls to test. The owner approves it with a button.
2. For every milestone: the coding agent (app/coder.py: external CLI agents first, then the free-model
   tool loop with the sandbox and a reviewer) builds it in the shared project folder as a sub-task.
3. Playtest (app/playtest.py) in a real browser: errors, FPS, blank or frozen canvas, reaction to keys,
   screenshots. A judge compares the result with the milestone criteria. Failed → back to the agent with
   the concrete problems, up to MAX_ROUNDS rounds; hard failures (JS errors, blank canvas) never pass.
4. A progress report with a screenshot goes to Telegram after each milestone; at the end, the archive.

All state lives in the task checkpoint and the sub-tasks, so restarts, model switches and limits only
pause the work. The deep task sleeps (executor.Suspend) while its milestone sub-task runs.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import approvals, critic
from .executor import PermanentError, Suspend
from .playtest import PlaytestReport, normalize_keys, playtest
from .projects import detect_and_plan, make_zip
from .tasks import Status

MAX_MILESTONES = 8
MAX_ROUNDS = 3          # build + up to 2 fix rounds per milestone
MILESTONE_STEPS = 40    # tool steps of the coding agent per round
PASS_SCORE = 7

DESIGN_PROMPT = (
    "Ты — геймдизайнер и ведущий разработчик сильной инди-студии. По запросу пользователя спроектируй "
    "НЕ примитивную, а интересную и законченную игру: понятная цель, нарастающая сложность, обратная связь "
    "(частицы, тряска экрана, вспышки, звуки через WebAudio), меню, счёт, проигрыш и победа, несколько уровней "
    "или волн, приятная процедурная графика (без внешних картинок, если пользователь не дал свои). "
    "Если движок не назван — HTML5 + JavaScript (ES-модули, canvas), без сборки: запуск — открыть index.html. "
    f"Разбей работу на 4–{MAX_MILESTONES} этапов: первый — играбельное ядро, дальше механики, контент, "
    "меню и звук, полировка. У каждого этапа 3–6 критериев, которые можно проверить запуском. "
    "Ответь ТОЛЬКО JSON: "
    '{"name":"латиницей-через-дефис","title":"название по-русски","pitch":"2–3 предложения",'
    '"engine":"html5","controls":["ArrowLeft","ArrowRight","Space"],"style":"визуальный стиль",'
    '"milestones":[{"title":"...","goal":"что появится","criteria":["..."]}]}'
)

BUILD_PROMPT = """Ты делаешь игру по дизайн-документу, этап за этапом, в текущей папке проекта.

Игра: {title}
Идея: {pitch}
Стиль: {style}
Управление: {controls}
Движок: {engine} (для html5: index.html + ES-модули в js/, canvas, без сборки и без внешних картинок)

Этапы проекта:
{plan}

СЕЙЧАС: этап {n} — {mtitle}
Что должно появиться: {goal}
Критерии готовности (будут проверены запуском в браузере):
{criteria}
{fixes}
Правила: сохрани всё, что уже работает с прошлых этапов. Пиши полный рабочий код, без заглушек и TODO.
Проверяй код запуском (node --check для js, простые тесты логики), исправляй ошибки. В конце done с кратким
отчётом: что сделано на этом этапе и как проверить."""

JUDGE_PROMPT = (
    "Ты строгий QA-лид игровой студии. Тебе дают критерии этапа, отчёт автоматического плейтеста в браузере, "
    "отчёт разработчика и код. Реши, выполнен ли этап. Не верь отчёту разработчика на слово: опирайся на код "
    "и плейтест. Ошибки JavaScript, пустой или застывший экран — этап не принят. "
    'Ответь ТОЛЬКО JSON: {"passed": true|false, "score": 0-10, "verdict": "одна фраза по-русски", '
    '"fixes": ["конкретная проблема и что исправить", "..."]} (не больше 6 правок).'
)


VISION_NOTE = (" Тебе также показан скриншот игры после нескольких секунд игры: оцени, как она выглядит "
               "(читаемость, стиль, интерфейс, нет ли пустого экрана или наложений) и учти это в оценке и правках.")


def parse_design(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("дизайн-документ не в JSON")
    d = json.loads(m.group(0))
    ms = []
    for x in (d.get("milestones") or [])[:MAX_MILESTONES]:
        if not isinstance(x, dict):
            continue
        crit = [str(c)[:300] for c in (x.get("criteria") or []) if str(c).strip()][:6]
        if x.get("title") and crit:
            ms.append({"title": str(x["title"])[:120], "goal": str(x.get("goal") or "")[:600], "criteria": crit})
    if len(ms) < 2:
        raise ValueError("в дизайн-документе меньше двух этапов")
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(d.get("name") or "game")).strip("-")[:40] or "game"
    controls = [str(c) for c in (d.get("controls") or []) if str(c).strip()][:8]
    return {"name": name, "title": str(d.get("title") or name)[:120], "pitch": str(d.get("pitch") or "")[:800],
            "engine": str(d.get("engine") or "html5")[:20], "controls": controls,
            "style": str(d.get("style") or "")[:300], "milestones": ms}


def parse_verdict(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    d = json.loads(m.group(0)) if m else {}
    try:
        score = max(0, min(10, int(d.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    fixes = [str(f)[:400] for f in (d.get("fixes") or []) if str(f).strip()][:6]
    return {"passed": bool(d.get("passed")) and score >= PASS_SCORE, "score": score,
            "verdict": str(d.get("verdict") or "")[:300], "fixes": fixes}


def hard_failures(rep: PlaytestReport, engine: str) -> list[str]:
    """Problems that fail a milestone whatever the judge says."""
    if engine != "html5":
        return []
    out = []
    if not rep.ok:
        out.append(rep.summary())
        return out
    js = [e for e in rep.errors if e.startswith("pageerror") or "Error" in e]
    if js:
        out.append("ошибки JavaScript при запуске: " + "; ".join(js[:3]))
    if rep.canvas == "пустой":
        out.append("canvas пустой — на экране ничего не нарисовано")
    if rep.canvas in ("есть", "webgl") and not rep.animates and rep.reacts is False:
        out.append("картинка не меняется и не реагирует на управление — игра застыла или не стартует")
    return out


def design_text(d: dict[str, Any]) -> str:
    ms = "\n".join(f"{i}. {m['title']} — {m['goal']}" for i, m in enumerate(d["milestones"], 1))
    return (f"🎮 {d['title']}\n{d['pitch']}\n\nСтиль: {d['style']}\nУправление: {', '.join(d['controls']) or '—'}\n\n"
            f"Этапы:\n{ms}")


class DeepProject:
    def __init__(self, manager, tasks, coder, projects_dir: Path):
        self.m = manager
        self.tasks = tasks
        self.coder = coder          # CodeAgent: builds each milestone
        self.base = Path(projects_dir)
        self.notify = None          # async fn(task-like dict) for progress reports, set by build_services

    @property
    def handlers(self):
        return {"deep": self.handle_deep}

    async def _progress(self, task: dict[str, Any], text: str, shot: str | None) -> None:
        if self.notify and task.get("chat_id"):
            await self.notify({"id": task["id"], "chat_id": task["chat_id"], "progress": text, "screenshot": shot,
                               "kind": "deep", "status": "running", "checkpoint": {}})

    async def handle_deep(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        root = self.base / str(tid)
        root.mkdir(parents=True, exist_ok=True)

        design = cp.get("design")
        if not design:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": DESIGN_PROMPT},
                                                         {"role": "user", "content": task["request"]}],
                                          competency="reasoning", sensitive=False, max_tokens=3000, heavy=True)
            try:
                design = parse_design(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"не удалось разобрать дизайн-документ: {e}") from e  # retried
            cp = self.tasks.update_checkpoint(tid, design=design, milestone=0, round=0, reports=[],
                                              plan={"name": design["name"]})
        if not approvals.ask(self.tasks, task, "design",
                             design_text(design) + "\n\nДелаем так? Работа займёт от часа до нескольких; "
                                                   "после каждого этапа пришлю скриншот."):
            return (design_text(design) + "\n\nВы ответили «Нет». Напишите, что изменить, и запустите заново: "
                                          "/deep описание с правками.")

        ms = design["milestones"]
        while cp.get("milestone", 0) < len(ms):
            i = cp["milestone"]
            m = ms[i]
            child_id = cp.get("child")
            if not child_id:
                child_id = self._start_round(task, design, i, cp)
                cp = self.tasks.update_checkpoint(tid, child=child_id)
                raise Suspend([child_id], f"этап {i + 1}: {m['title']}")
            child = self.tasks.get(child_id)
            if child and child["status"] not in ("completed", "failed", "cancelled"):
                raise Suspend([child_id], f"этап {i + 1}: {m['title']}")
            if child is None or child["status"] == "cancelled":
                raise PermanentError("подзадача этапа отменена — проект остановлен")

            rnd = int(cp.get("round", 0))
            rep = await playtest(root / "index.html", self.base / f"{tid}-shots",
                                 keys=normalize_keys(design["controls"]), prefix=f"m{i + 1}-r{rnd + 1}")
            hard = hard_failures(rep, design["engine"])
            if child["status"] == "failed":
                verdict = {"passed": False, "score": 0, "verdict": "агент не довёл этап до конца",
                           "fixes": [f"прошлый раунд упал: {(child['error'] or '')[:300]}"]}
            else:
                verdict = await self._judge(task, m, rep, child["result"] or "", root)
            if hard:
                verdict["passed"] = False
                verdict["fixes"] = hard + verdict["fixes"]
            shot = rep.screenshots[-1] if rep.screenshots else None
            last_round = rnd + 1 >= MAX_ROUNDS
            if verdict["passed"] or last_round:
                status = "✅ принят" if verdict["passed"] else "⚠️ принят с замечаниями (кончились попытки)"
                report = {"milestone": i + 1, "title": m["title"], "passed": verdict["passed"],
                          "score": verdict["score"], "verdict": verdict["verdict"], "rounds": rnd + 1,
                          "screenshot": shot, "open_issues": [] if verdict["passed"] else verdict["fixes"]}
                reports = list(cp.get("reports") or []) + [report]
                cp = self.tasks.update_checkpoint(tid, reports=reports, milestone=i + 1, round=0, child=None,
                                                  fixes=None, screenshot=shot)
                self.tasks.note(tid, "milestone", f"{i + 1}. {m['title']}: {verdict['score']}/10")
                await self._progress(task, f"🏗 #{tid} · этап {i + 1}/{len(ms)} «{m['title']}» {status} "
                                           f"({verdict['score']}/10, раундов: {rnd + 1})\n{verdict['verdict']}\n\n"
                                           f"{rep.summary()}", shot)
            else:
                cp = self.tasks.update_checkpoint(tid, round=rnd + 1, child=None,
                                                  fixes=verdict["fixes"] + ([rep.summary()] if rep.ok else []))
                self.tasks.note(tid, "milestone_retry", f"{i + 1}: {verdict['score']}/10 — {verdict['verdict']}")
        return self._finish(task, design, cp, root)

    def _start_round(self, task: dict[str, Any], design: dict[str, Any], i: int, cp: dict[str, Any]) -> int:
        m = design["milestones"][i]
        plan = "\n".join(f"{n}. {x['title']}" + (" ✓" if n - 1 < i else " ← сейчас" if n - 1 == i else "")
                         for n, x in enumerate(design["milestones"], 1))
        fixes = cp.get("fixes") or []
        fixes_txt = ("\nЭТО ДОРАБОТКА. Проверка прошлого раунда нашла проблемы — исправь их все:\n"
                     + "\n".join(f"- {f}" for f in fixes) + "\n") if fixes else ""
        request = BUILD_PROMPT.format(title=design["title"], pitch=design["pitch"], style=design["style"],
                                      controls=", ".join(design["controls"]) or "на твоё усмотрение",
                                      engine=design["engine"], plan=plan, n=i + 1, mtitle=m["title"], goal=m["goal"],
                                      criteria="\n".join(f"- {c}" for c in m["criteria"]), fixes=fixes_txt)
        rnd = int(cp.get("round", 0))
        child = self.tasks.create(request, kind="code", goal=f"#{task['id']} этап {i + 1}: {m['title']}"
                                  + (f" (доработка {rnd})" if rnd else ""),
                                  priority=task["priority"], parent_id=task["id"])
        self.tasks.checkpoint(child, {"project": task["id"], "quiet": True, "max_steps": MILESTONE_STEPS})
        return child

    async def _judge(self, task: dict[str, Any], m: dict[str, Any], rep: PlaytestReport, agent_report: str,
                     root: Path) -> dict[str, Any]:
        user = (f"Этап: {m['title']}\nЧто должно появиться: {m['goal']}\nКритерии:\n"
                + "\n".join(f"- {c}" for c in m["criteria"])
                + f"\n\nПлейтест в браузере:\n{rep.summary()}\n\nОтчёт разработчика:\n{agent_report[:3000]}\n\n"
                  f"Код:\n{self.coder._dump(root, limit=40_000)}")
        shot = rep.screenshots[-1] if rep.screenshots else None
        if shot and Path(shot).exists():
            # a judge that can see: the screenshot shows what code and numbers cannot (ugly, empty, broken UI)
            import base64
            img = base64.b64encode(Path(shot).read_bytes()).decode()
            msgs = [{"role": "system", "content": JUDGE_PROMPT + VISION_NOTE},
                    {"role": "user", "content": [{"type": "text", "text": user},
                                                 {"type": "image_url",
                                                  "image_url": {"url": f"data:image/png;base64,{img}"}}]}]
            try:
                raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=1500)
                return parse_verdict(raw)
            except Exception:  # noqa: BLE001 — no vision model available now: judge by code and numbers
                pass
        try:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": JUDGE_PROMPT},
                                                         {"role": "user", "content": user}],
                                          competency="coding", sensitive=False, max_tokens=1500)
            return parse_verdict(raw)
        except (ValueError, json.JSONDecodeError):
            return {"passed": False, "score": 0, "verdict": "судья ответил не по формату", "fixes": []}

    def _finish(self, task: dict[str, Any], design: dict[str, Any], cp: dict[str, Any], root: Path) -> str:
        tid = task["id"]
        z = make_zip(root, self.base / f"{tid}.zip")
        self.tasks.update_checkpoint(tid, zip=str(z), screenshot=cp.get("screenshot"),
                                     plan=detect_and_plan(root, design["name"]))  # so "улучши #id" works
        lines = []
        for r in cp.get("reports") or []:
            mark = "✅" if r["passed"] else "⚠️"
            lines.append(f"{mark} {r['milestone']}. {r['title']} — {r['score']}/10, раундов {r['rounds']}")
            for issue in r.get("open_issues") or []:
                lines.append(f"   · {issue[:200]}")
        passed = sum(1 for r in cp.get("reports") or [] if r["passed"])
        return (f"🎮 {design['title']} готова: этапов принято {passed} из {len(design['milestones'])}.\n"
                f"{design['pitch']}\n\n" + "\n".join(lines)
                + "\n\nЗапуск: распакуйте архив и откройте index.html. Доработать: «улучши "
                  f"#{tid} …» или /project_edit {tid} что изменить.")
