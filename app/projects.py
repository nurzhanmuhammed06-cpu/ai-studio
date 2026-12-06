"""Big projects on free models (e.g. "make a game"), without Claude.

`project` task: a model plans the file layout, then writes the files one by one. Every written file is
saved to disk and recorded in the task checkpoint, so a restart, a deferral (all models busy) or a switch
to another model continues from the next file instead of starting over. Files that can be checked
cheaply (JavaScript via `node --check`, Python via compile, JSON) are checked and sent back to the model
to fix. The result is a zip archive that the bot sends to Telegram.

`project_edit` task: changes an existing project ("add enemies", "make a menu"): the model picks which
files to change or add, then rewrites only those.

Free models are much weaker than Claude: small games and prototypes work, a large game needs many
small edits. By default games are made as HTML5 + JavaScript, because that can be checked here and
runs by opening index.html; Unity/Godot projects are scripts plus setup instructions that are not
compiled here.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from . import critic
from .executor import PermanentError
from .screenshot import screenshot_page
from .tasks import Status

MAX_FILES = 20
MAX_FILE_CHARS = 60_000
CONTEXT_CHARS = 24_000
FIX_ROUNDS = 2
FILE_TIMEOUT_S = 180
PLAN_MIN_QUALITY = 6

PLAN_PROMPT = (
    "Ты — ведущий разработчик. Спроектируй небольшой, но законченный и рабочий проект по запросу. "
    "Если просят игру и движок не назван, делай HTML5 + JavaScript (canvas, без сборки и без внешних "
    "зависимостей, кроме CDN при необходимости): запуск — открыть index.html. Если явно просят Unity, "
    "делай C#-скрипты + README с пошаговой настройкой сцены. Godot — GDScript + README. "
    f"Не больше {MAX_FILES} файлов, лучше меньше. Обязательно README.md (по-русски: что это и как запустить). "
    "Ответь ТОЛЬКО JSON: "
    '{"name":"короткое-имя-латиницей","engine":"html5|unity|godot|python|other",'
    '"summary":"2–3 предложения по-русски","run":"как запустить",'
    '"files":[{"path":"относительный/путь.ext","purpose":"что в файле и с какими файлами он связан"}]}'
)

FILE_PROMPT = (
    "Ты пишешь один файл проекта. Напиши ПОЛНОЕ содержимое файла, готовое к работе: без заглушек, "
    "без «...», без TODO вместо кода. Согласуй имена функций, классов, путей и id элементов с другими "
    "файлами проекта. Ответь только содержимым файла, без пояснений и без ``` обёртки."
)

EDIT_PROMPT = (
    "Ты дорабатываешь существующий проект. По запросу пользователя реши, какие файлы изменить и какие "
    "добавить (как можно меньше). Ответь ТОЛЬКО JSON: "
    '{"summary":"что будет сделано, по-русски","change":[{"path":"...","what":"что изменить"}],'
    '"add":[{"path":"...","purpose":"..."}]}'
)


# ---- pure helpers ---------------------------------------------------------------------------------------

def _json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("модель не вернула JSON")
    return json.loads(m.group(0))


def safe_path(p: str) -> str | None:
    """Relative POSIX path inside the project, or None if it tries to escape it."""
    p = str(p).strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    pp = PurePosixPath(p)
    if not p or pp.is_absolute() or ".." in pp.parts or any(part.startswith("~") for part in pp.parts):
        return None
    return str(pp)


def parse_project_plan(raw: str) -> dict[str, Any]:
    data = _json(raw)
    files, seen = [], set()
    for f in data.get("files") or []:
        path = safe_path(f.get("path", "")) if isinstance(f, dict) else None
        if path and path not in seen:
            seen.add(path)
            files.append({"path": path, "purpose": str(f.get("purpose") or "")[:500]})
    if not files:
        raise ValueError("в плане нет файлов")
    if "README.md" not in seen:
        files.append({"path": "README.md", "purpose": "что это за проект и как его запустить, по-русски"})
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(data.get("name") or "project")).strip("-")[:40] or "project"
    return {"name": name, "engine": str(data.get("engine") or "other"), "summary": str(data.get("summary") or ""),
            "run": str(data.get("run") or ""), "files": files[:MAX_FILES]}


def strip_fences(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```[^\n]*\n(.*?)\n?```\s*$", t, re.S)
    return (m.group(1) if m else t).rstrip() + "\n"


def check_file(path: Path) -> str | None:
    """Cheap syntax check. Returns an error message, or None if fine / not checkable."""
    suffix = path.suffix.lower()
    try:
        if suffix in (".js", ".mjs", ".cjs") and shutil.which("node"):
            r = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=30)
            return (r.stderr or r.stdout)[-1500:] if r.returncode else None
        if suffix == ".py":
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        elif suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))
    except SyntaxError as e:
        return f"SyntaxError: {e.msg} (строка {e.lineno})"
    except (ValueError, subprocess.TimeoutExpired) as e:
        return str(e)[:1500]
    return None


def make_zip(root: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(root.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(root))
    return dest


# ---- builder -------------------------------------------------------------------------------------------

AGENT_PROMPT = (
    "Сделай этот проект полностью своими методами и инструментами, как сделал бы сам: создай или измени файлы, "
    "проверь, что всё запускается (сайт открывается, игра работает, программа выполняется). Не публикуй и не "
    "отправляй ничего наружу. В конце кратко по-русски: что сделано и как запустить.\n\nЗадача: {request}\n\n"
    "Черновой план KARA (это только подсказка — меняй как считаешь лучше):\n{plan}"
)
SKIP_PARTS = ("node_modules", ".git", "__pycache__", ".venv")


class ProjectBuilder:
    def __init__(self, manager, tasks, base_dir: Path):
        self.m = manager
        self.tasks = tasks
        self.base = Path(base_dir)
        # Codex / Antigravity / Copilot / Claude Code (services.py): the owner (05.12.2026) — «если модели умеют
        # создавать приложения, игры, сайты лучше, пусть используют свои методы»: an agent builds the project with
        # its own tools first, KARA's file-by-file writing on the free models is the fallback
        self.agents: list = []

    def _actual_files(self, root: Path, plan: dict[str, Any]) -> list[dict[str, str]]:
        """The plan's file list as it is on disk after an agent worked (it may add, rename or drop files)."""
        purpose = {f["path"]: f.get("purpose", "") for f in plan["files"]}
        files = [f.relative_to(root).as_posix() for f in sorted(root.rglob("*"))
                 if f.is_file() and not any(p in f.parts for p in SKIP_PARTS)][:400]
        return [{"path": x, "purpose": purpose.get(x, "")} for x in files]

    async def _by_agent(self, task: dict[str, Any], root: Path, plan: dict[str, Any]):
        """One of the strong agents builds or edits the project in its own way; None if none could."""
        from .cli_agents import delegate
        from .manager import pin_of
        cp = task.get("checkpoint") or {}
        if not self.agents or cp.get("delegated"):
            return None
        skip: set[str] = set()
        pin = pin_of(self.tasks, task)
        agents = self.agents
        prefer = None
        if pin in ("claude-code", "antigravity", "copilot", "codex", "chatgpt"):
            prefer = "codex" if pin == "chatgpt" else pin
            agents = sorted(self.agents, key=lambda a: a.name != prefer)
            if pin == "claude-code":
                self.m.claude.approve(task["id"])
        elif pin:  # the owner chose the free models for this task
            skip = {a.name for a in self.agents}
        draft = "\n".join(f"- {f['path']}: {f.get('purpose', '')}" for f in plan["files"][:60])
        res, tried = await delegate(agents, AGENT_PROMPT.format(request=task["request"],
                                                                plan=f"{plan['name']} ({plan['engine']})\n{draft}"),
                                    root, task, self.tasks.note, skip=skip, must_change=True, prefer=prefer)
        self.tasks.update_checkpoint(task["id"], delegated=True, agent=res.agent if res else None)
        if not res and tried:
            self.tasks.note(task["id"], "handoff", f"{', '.join(tried)}: не получилось — пишу сама")
        return res

    @property
    def handlers(self):
        return {"project": self.handle_project, "project_edit": self.handle_edit}

    def dir_for(self, project_id: int) -> Path:
        return self.base / str(project_id)

    def zip_for(self, project_id: int) -> Path:
        return self.base / f"{project_id}.zip"

    def list_projects(self) -> list[dict[str, Any]]:
        """Projects with a saved build plan that can be restarted from the web app."""
        projects = []
        rows = self.tasks.db.all("SELECT id FROM tasks WHERE kind='project' ORDER BY id DESC LIMIT 100")
        for row in rows:
            task = self.tasks.get(row["id"])
            if not task:
                continue
            checkpoint = task.get("checkpoint") or {}
            plan = checkpoint.get("plan")
            if checkpoint.get("imported_from") or not isinstance(plan, dict) or not self.dir_for(task["id"]).is_dir():
                continue
            projects.append({"id": str(task["id"]), "name": str(plan.get("name") or task["goal"] or task["request"]),
                             "status": task["status"]})
        return projects

    def start_project(self, project_id: int) -> bool:
        """Queue a saved project build again, preserving its plan but rebuilding its files."""
        task = self.tasks.get(project_id)
        if (not task or task["kind"] != "project" or not isinstance((task.get("checkpoint") or {}).get("plan"), dict)
                or (task.get("checkpoint") or {}).get("imported_from") or not self.dir_for(project_id).is_dir()):
            return False
        if task["status"] in (Status.PENDING, Status.RUNNING):
            return True
        if task["status"] == Status.WAITING:
            raise ValueError("Проект ожидает решения владельца и не может быть запущен повторно.")
        checkpoint = {key: value for key, value in (task.get("checkpoint") or {}).items()
                      if key not in {"done", "review", "delegated", "agent", "screenshot", "zip"}}
        checkpoint["done"] = []
        self.tasks.checkpoint(project_id, checkpoint)
        self.tasks.set_status(project_id, Status.PENDING, detail="project restarted",
                              result=None, error=None, attempts=0, not_before=0)
        return True

    def import_zip(self, zip_path: Path, project_id: int) -> dict[str, Any]:
        """Unpack an uploaded project archive as project #project_id and return its plan."""
        root = self.dir_for(project_id)
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        safe_extract(zip_path, root)
        plan = detect_and_plan(root, re.sub(r"[^a-zA-Z0-9_-]+", "-", zip_path.stem)[:40] or "project")
        self.tasks.update_checkpoint(project_id, plan=plan, done=[f["path"] for f in plan["files"]],
                                     imported_from=zip_path.name)
        return plan

    async def _ask(self, task, messages, **kw) -> str:
        text, _ = await self.m._ask(task, messages, sensitive=False, allow_claude=False, **kw)
        return text

    def _context(self, root: Path, plan: dict[str, Any], skip: str) -> str:
        parts, used = [], 0
        for f in plan["files"]:
            p = root / f["path"]
            if f["path"] == skip or not p.exists():
                continue
            body = p.read_text(encoding="utf-8", errors="replace")
            if used + len(body) > CONTEXT_CHARS:
                body = body[: max(0, CONTEXT_CHARS - used)] + "\n…(обрезано)"
            parts.append(f"=== {f['path']} ===\n{body}")
            used += len(body)
            if used >= CONTEXT_CHARS:
                break
        return "\n\n".join(parts)

    async def _write(self, task, root: Path, plan: dict[str, Any], f: dict[str, str], request: str,
                     extra: str = "") -> None:
        files = "\n".join(f"- {x['path']}: {x['purpose']}" for x in plan["files"])
        current = root / f["path"]
        existing = current.read_text(encoding="utf-8", errors="replace") if current.exists() else ""
        user = (f"Запрос пользователя: {request}\n\nПроект «{plan['name']}» ({plan['engine']}): {plan['summary']}\n"
                f"Файлы проекта:\n{files}\n\nУже написанные файлы:\n{self._context(root, plan, f['path']) or '(пока нет)'}\n\n"
                + (f"Текущее содержимое этого файла:\n{existing[:MAX_FILE_CHARS]}\n\n" if existing else "")
                + extra + f"Напиши файл {f['path']} — {f['purpose']}")
        text = await self._ask(task, [{"role": "system", "content": FILE_PROMPT}, {"role": "user", "content": user}],
                               competency="coding", max_tokens=8192, timeout_s=FILE_TIMEOUT_S,
                               min_quality=PLAN_MIN_QUALITY)
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_text(strip_fences(text)[:MAX_FILE_CHARS], encoding="utf-8")

    async def _check_and_fix(self, task, root: Path, plan: dict[str, Any], paths: list[str], request: str) -> list[str]:
        """Check the given files, ask the model to fix broken ones. Returns problems left unfixed."""
        left = []
        for path in paths:
            err = check_file(root / path)
            rounds = 0
            while err and rounds < FIX_ROUNDS:
                rounds += 1
                f = next(x for x in plan["files"] if x["path"] == path)
                await self._write(task, root, plan, f, request,
                                  extra=f"В файле ошибка, исправь её и верни весь файл целиком:\n{err}\n\n")
                err = check_file(root / path)
            if err:
                left.append(f"{path}: {err.splitlines()[0][:200] if err.strip() else 'ошибка'}")
        return left

    async def _review_and_fix(self, task, root: Path, plan: dict[str, Any], paths: list[str],
                              request: str) -> str:
        """Critic pass (once per task, remembered in the checkpoint): a strong model lists concrete fixes,
        they are applied and re-checked. Returns a line for the result, or ""."""
        cp = (self.tasks.get(task["id"]) or task).get("checkpoint") or {}
        if "review" in cp:
            return cp["review"]
        focus = {**plan, "files": [f for f in plan["files"] if f["path"] in paths]
                 + [f for f in plan["files"] if f["path"] not in paths]}
        material = (f"Проект «{plan['name']}» ({plan['engine']}): {plan['summary']}\n\n"
                    + self._context(root, focus, skip=""))
        rv = await critic.review(self.m, task, request, material, known={f["path"] for f in plan["files"]})
        line = ""
        if rv:
            fixed = []
            for fx in rv["fixes"] if rv["score"] < 9 else []:
                f = next(x for x in plan["files"] if x["path"] == fx["path"])
                await self._write(task, root, plan, f, request,
                                  extra=f"Ревьюер нашёл проблему в этом файле, исправь её и верни весь файл "
                                        f"целиком:\n{fx['what']}\n\n")
                fixed.append(fx["path"])
            if fixed:
                await self._check_and_fix(task, root, plan, sorted(set(fixed)), request)
            line = (f"Проверка ревьюером: {rv['score']}/10" + (f", {rv['verdict']}" if rv["verdict"] else "")
                    + (f"; исправлено по замечаниям: {', '.join(sorted(set(fixed)))}" if fixed else ""))
            self.tasks.note(task["id"], "review", line)
        self.tasks.update_checkpoint(task["id"], review=line)
        return line

    async def _run_and_shoot(self, task, project_id: int, plan: dict[str, Any], request: str) -> tuple[str | None, list[str]]:
        """Open index.html in a headless browser, fix JS runtime errors once, return (screenshot, errors)."""
        root = self.dir_for(project_id)
        index = root / "index.html"
        if not index.exists():
            return None, []
        out = self.base / f"{project_id}.png"
        shot = await screenshot_page(index, out)
        if shot.errors:
            js = [f for f in plan["files"] if f["path"].endswith((".js", ".html"))]
            named = [f for f in js if PurePosixPath(f["path"]).name in " ".join(shot.errors)]
            target = (named or sorted(js, key=lambda f: -(root / f["path"]).stat().st_size
                                      if (root / f["path"]).exists() else 0))[:1]
            for f in target:
                await self._write(task, root, plan, f, request,
                                  extra="При запуске в браузере ошибки, исправь их и верни весь файл:\n"
                                        + "\n".join(shot.errors) + "\n\n")
            if target:
                shot = await screenshot_page(index, out)
        return (str(shot.path) if shot.path else None), shot.errors

    def _finish(self, project_id: int, plan: dict[str, Any], problems: list[str], title: str,
                screenshot: str | None = None) -> str:
        z = make_zip(self.dir_for(project_id), self.zip_for(project_id))
        self.tasks.update_checkpoint(project_id, plan=plan, zip=str(z), screenshot=screenshot)
        lines = [f"{title} «{plan['name']}» ({plan['engine']}), файлов: {len(plan['files'])}.",
                 plan["summary"], f"Запуск: {plan['run']}" if plan["run"] else "",
                 "⚠️ Не удалось исправить: " + "; ".join(problems) if problems else "",
                 f"Доработать: /project_edit {project_id} что изменить"]
        if plan["engine"] in ("unity", "godot"):
            lines.append("Скрипты не компилировались здесь — проверьте в редакторе, ошибки присылайте мне.")
        return "\n".join(x for x in lines if x)

    async def handle_project(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        cp = task.get("checkpoint") or {}
        root = self.dir_for(task["id"])
        root.mkdir(parents=True, exist_ok=True)
        plan = cp.get("plan")
        if not plan:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": PLAN_PROMPT},
                                                         {"role": "user", "content": task["request"]}],
                                          sensitive=False, allow_claude=False, competency="coding",
                                          max_tokens=2000, min_quality=PLAN_MIN_QUALITY)
            try:
                plan = parse_project_plan(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"не удалось разобрать план проекта: {e}") from e  # retried
            self.tasks.update_checkpoint(task["id"], plan=plan, done=[])
            self.tasks.note(task["id"], "project_plan", f"{plan['name']}: {len(plan['files'])} файлов")
            cp = (self.tasks.get(task["id"]) or task).get("checkpoint") or {}
        task = {**task, "checkpoint": cp}
        res = await self._by_agent(task, root, plan)
        if res or cp.get("agent"):
            # a strong agent built it in its own way: KARA only checks syntax, runs it and takes a screenshot (a
            # weaker free model rewriting the agent's work would make it worse)
            plan = {**plan, "files": self._actual_files(root, plan)}
            self.tasks.update_checkpoint(task["id"], plan=plan)
            paths = [f["path"] for f in plan["files"]]
            problems = await self._check_and_fix(task, root, plan, paths, task["request"])
            shot, runtime = await self._run_and_shoot(task, task["id"], plan, task["request"])
            problems += [f"при запуске: {e[:200]}" for e in runtime[:3]]
            self.tasks.update_checkpoint(task["id"], screenshot=shot)
            who = (res.agent if res else cp.get("agent")) or "агент"
            out = self._finish(task["id"], plan, problems, f"Проект готов ({who}, своими методами):", shot)
            return out + (f"\n\n{res.text[:1500]}" if res else "")
        done = list(cp.get("done") or [])
        for f in plan["files"]:
            if f["path"] in done:
                continue
            await self._write(task, root, plan, f, task["request"])
            done.append(f["path"])
            self.tasks.update_checkpoint(task["id"], done=done)
            self.tasks.note(task["id"], "project_file", f"{len(done)}/{len(plan['files'])} {f['path']}")
        problems = await self._check_and_fix(task, root, plan, [f["path"] for f in plan["files"]], task["request"])
        verdict = await self._review_and_fix(task, root, plan, [f["path"] for f in plan["files"]], task["request"])
        shot, runtime = await self._run_and_shoot(task, task["id"], plan, task["request"])
        problems += [f"при запуске: {e[:200]}" for e in runtime[:3]]
        self.tasks.update_checkpoint(task["id"], screenshot=shot)
        res = self._finish(task["id"], plan, problems, "Проект готов:", shot)
        return res + (f"\n{verdict}" if verdict else "")

    async def handle_edit(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        cp = task.get("checkpoint") or {}
        pid = cp.get("project")
        src = self.tasks.get(pid) if pid else None
        plan = ((src or {}).get("checkpoint") or {}).get("plan")
        root = self.dir_for(pid) if pid else None
        if not plan or not root or not root.exists():
            raise PermanentError(f"Проект #{pid} не найден или ещё не готов.")
        if self.agents and not cp.get("delegated"):
            before = {f["path"]: (root / f["path"]).stat().st_mtime_ns for f in self._actual_files(root, plan)}
            res = await self._by_agent(task, root, plan)
            if res:
                plan = {**plan, "files": self._actual_files(root, plan)}
                self.tasks.update_checkpoint(pid, plan=plan)
                changed = [f["path"] for f in plan["files"]
                           if before.get(f["path"]) != (root / f["path"]).stat().st_mtime_ns]
                problems = await self._check_and_fix(task, root, plan, changed, task["request"])
                shot, runtime = await self._run_and_shoot(task, pid, plan, task["request"])
                problems += [f"при запуске: {e[:200]}" for e in runtime[:3]]
                out = self._finish(pid, plan, problems, f"Проект обновлён ({res.agent}, своими методами):", shot)
                self.tasks.update_checkpoint(task["id"], zip=str(self.zip_for(pid)), screenshot=shot)
                return ("Изменены: " + (", ".join(changed[:30]) or "—") + "\n" + out + f"\n\n{res.text[:1500]}")
        todo = cp.get("todo")
        if todo is None:
            files = "\n".join(f"- {x['path']}: {x['purpose']}" for x in plan["files"][:400])
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": EDIT_PROMPT},
                                         {"role": "user", "content": f"Проект «{plan['name']}» ({plan['engine']}).\n"
                                                                     f"Файлы:\n{files}\n\nЗапрос: {task['request']}"}],
                                          sensitive=False, allow_claude=False, competency="coding",
                                          max_tokens=1500, min_quality=PLAN_MIN_QUALITY)
            data = _json(raw)
            known = {x["path"] for x in plan["files"]}
            todo = []
            for c in data.get("change") or []:
                p = safe_path(c.get("path", ""))
                if p in known:
                    todo.append({"path": p, "purpose": str(c.get("what") or "")[:500], "new": False})
            for a in data.get("add") or []:
                p = safe_path(a.get("path", ""))
                if p and p not in known and sum(t.get("new", False) for t in todo) < 10:
                    plan["files"].append({"path": p, "purpose": str(a.get("purpose") or "")[:500]})
                    known.add(p)
                    todo.append({"path": p, "purpose": plan["files"][-1]["purpose"], "new": True})
            if not todo:
                raise PermanentError("Модель не нашла, что менять. Опишите правку подробнее.")
            self.tasks.update_checkpoint(task["id"], todo=todo, done=[], summary=str(data.get("summary") or ""))
            self.tasks.update_checkpoint(pid, plan=plan)
        done = list(cp.get("done") or [])
        first = {t["path"] for t in todo}
        ctx_plan = {**plan, "files": [f for f in plan["files"] if f["path"] in first]
                    + [f for f in plan["files"] if f["path"] not in first]}
        for t in todo:
            if t["path"] in done:
                continue
            f = {"path": t["path"], "purpose": t["purpose"]}
            await self._write(task, root, ctx_plan, f, task["request"],
                              extra="" if t["new"] else f"Что изменить в этом файле: {t['purpose']}\n\n")
            done.append(t["path"])
            self.tasks.update_checkpoint(task["id"], done=done)
        problems = await self._check_and_fix(task, root, plan, [t["path"] for t in todo], task["request"])
        verdict = await self._review_and_fix(task, root, plan, [t["path"] for t in todo], task["request"])
        shot, runtime = await self._run_and_shoot(task, pid, plan, task["request"])
        problems += [f"при запуске: {e[:200]}" for e in runtime[:3]]
        summary = (self.tasks.get(task["id"])["checkpoint"] or {}).get("summary", "")
        res = self._finish(pid, plan, problems, "Проект обновлён:", shot)
        self.tasks.update_checkpoint(task["id"], zip=str(self.zip_for(pid)), screenshot=shot)
        return ((summary + "\n" if summary else "") + "Изменены: " + ", ".join(done) + "\n" + res
                + (f"\n{verdict}" if verdict else ""))


# ---- import of existing projects ------------------------------------------------------------------------

EDITABLE = {".cs", ".js", ".mjs", ".ts", ".json", ".html", ".htm", ".css", ".gd", ".py", ".md", ".txt",
            ".shader", ".hlsl", ".uss", ".uxml", ".c3proj", ".xml", ".yaml", ".yml"}
MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_EDITABLE_BYTES = 200_000


def safe_extract(zip_path: Path, dest: Path) -> int:
    """Extract a zip without letting entries escape `dest`. Returns the number of files."""
    n, total = 0, 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = safe_path(info.filename)
            if not rel:
                continue
            total += info.file_size
            if total > MAX_IMPORT_BYTES:
                raise PermanentError("Архив слишком большой после распаковки (больше 200 МБ).")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            n += 1
    return n


def detect_and_plan(root: Path, name: str) -> dict[str, Any]:
    """Build a project plan for an imported folder. Construct 3 .c3p files are unpacked into folders
    (Construct 3 can open a project folder), so their JSON event sheets become editable."""
    for c3p in list(root.rglob("*.c3p")):
        folder = c3p.with_suffix("")
        if not folder.exists():
            safe_extract(c3p, folder)
    files = []
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in EDITABLE or f.stat().st_size > MAX_EDITABLE_BYTES:
            continue
        rel = f.relative_to(root).as_posix()
        if any(part in ("Library", "Temp", "Obj", "Logs", "node_modules", ".git") for part in rel.split("/")):
            continue
        files.append({"path": rel, "purpose": "файл импортированного проекта"})
    if (root / "ProjectSettings").exists() or any(p.name == "ProjectSettings" for p in root.rglob("ProjectSettings")):
        engine = "unity"
    elif any(root.rglob("*.c3proj")):
        engine = "construct3"
    elif any(root.rglob("index.html")):
        engine = "html5"
    else:
        engine = "other"
    run = {"unity": "открыть папку в Unity Hub (Add project from disk)",
           "construct3": "Construct 3 → Меню → Проект → Открыть → Локальная папка проекта",
           "html5": "открыть index.html в браузере"}.get(engine, "")
    return {"name": name, "engine": engine, "summary": f"Импортированный проект ({engine}), файлов для правки: {len(files)}.",
            "run": run, "files": files}
