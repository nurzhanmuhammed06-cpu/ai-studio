"""Tasks that run on a remote worker (app/workers.py): Windows commands and Unity games.

- "remote": `/win команда` — the owner's own PowerShell command on the Windows worker; the output comes back.
- "blender": "сделай в блендере …" — the model writes a bpy script; Blender runs it in background mode on the
  worker and returns the render, the .glb model and the .blend file;
- "image": "обработай в фотошопе …" — an ExtendScript for Photoshop if the worker has it (it is paid), otherwise
  a Python-Fu script for the free GIMP 3; the images come back.
  For all three, errors from the run go back to the model for a fix, up to MAX_ROUNDS runs.
- "unity": "сделай игру в Unity …" — the strongest model writes the C# code of a whole game (built from code
  at runtime: no scenes or prefabs to hand-edit), the Windows worker creates the Unity project and builds a
  Windows player; compiler errors go back to the model for a fix, up to MAX_ROUNDS builds. The result is an
  archive with the game (.exe) and its source, plus a screenshot when the worker can take one.
  The game's model may ask for assets (up to MAX_ASSETS): 3D models are made by sub-tasks in Blender (.fbx),
  pictures in Photoshop/GIMP (.png); they go into Assets/Resources of the Unity project. A failed asset
  only means the game falls back to the primitives its code always has.

The VM is switched on automatically when a job needs it and no worker is online, and switched off by
`idle_vm_check()` after IDLE_STOP_S without remote work, so the Azure credit is not burnt overnight.
While a job runs the task re-checks it with executor.Deferred, so restarts on either side lose nothing.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import approvals, critic
from .executor import Deferred, PermanentError, Suspend

MAX_ASSETS = 6
ASSET_KINDS = ("model", "image", "music", "sound")
SPRITE_RE = re.compile(r"прозрач|иконк|icon|спрайт|sprite|кнопк|button|логотип|logo", re.I)
ASSET_TRIES = 2        # an asset the art director rejects is redone once with its remarks
ASSET_PASS = 6
ART_REVIEW_PROMPT = (
    "Ты арт-директор игровой студии. Тебе показывают превью ресурса для игры и что заказывали. Оцени строго: "
    "похоже ли на заказ, читается ли форма, нет ли брака (пусто, чёрный кадр, обрезано, каша). "
    'Ответь ТОЛЬКО JSON: {"score": 0-10, "verdict": "одна фраза", "fixes": ["что исправить", "..."]}'
)
MAX_ASSET_BYTES = 8 * 1024 * 1024
MAX_ROUNDS = 3              # builds per Unity game (first build + 2 fixes)
VM_BOOT_WAIT_S = 20 * 60    # how long to wait for the worker after switching the VM on
JOB_TIMEOUT_S = 3 * 3600
RECORD_S = 25               # seconds of gameplay recorded for a trailer
TRAILER_RE = re.compile(r"трейлер|геймплей на видео|запиши (геймплей|видео)|сними (видео|ролик)", re.I)
IDLE_STOP_S = 20 * 60
CHECK_S = 30
VM_CAPS = {"shell", "unity", "blender", "photoshop", "gimp", "desktop"}  # what the Azure Windows VM's worker can do

WORKER_HELP = ("Как подключить: docs/09-worker.md (Tailscale на сервере и на Windows-машине, затем одна "
               "команда PowerShell на машине).")

UNITY_PROMPT = (
    "Ты ведущий Unity-разработчик сильной инди-студии. Сделай по запросу НЕ примитивную, а законченную и "
    "интересную игру на Unity 6 (C#): цель, нарастающая сложность, счёт, проигрыш/победа и рестарт, "
    "интерфейс (OnGUI или UnityEngine.UI, созданный из кода), эффекты (частицы ParticleSystem, тряска камеры, "
    "вспышки), звук можно синтезировать из кода (AudioClip.Create).\n"
    "ЖЁСТКИЕ ПРАВИЛА СБОРКИ (иначе проект не соберётся):\n"
    "- Только C#-скрипты в Assets/Scripts/. Нет сцен, префабов, материалов-файлов и внешних картинок: всё "
    "создаётся из кода. Точка входа — статический метод с атрибутом "
    "[RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)], который строит мир: камеру, "
    "свет, объекты (GameObject.CreatePrimitive, Mesh из кода), материалы через "
    "new Material(Shader.Find(\"Standard\")) или Sprites/Default для 2D.\n"
    "- Без пакетов: только UnityEngine и стандартная библиотека. Ввод — старый UnityEngine.Input "
    "(Input.GetKey, Input.GetAxis), не Input System.\n"
    "- Каждый класс MonoBehaviour — в файле с тем же именем. Никаких заглушек и TODO.\n"
    "- ДЕМО-РЕЖИМ для трейлера: если System.Environment.GetCommandLineArgs() содержит \"-wayne-demo\", игра "
    "сразу начинается и играет САМА (простой бот вместо ввода игрока: двигается, стреляет, собирает, иногда "
    "ошибается), показывая лучшее в игре; после проигрыша — сразу рестарт. Без этого аргумента — обычная игра.\n"
    f"РЕСУРСЫ: если игре нужны 3D-модели, картинки, музыка или звуки, перечисли до {MAX_ASSETS} в \"assets\". "
    "model → .fbx (сначала ищу готовую качественную модель в бесплатной библиотеке Poly Haven по полю search, "
    "иначе моделирую в Blender); image → .png (нейросеть SDXL на видеокарте или GIMP; фоны и текстуры — лучше "
    "нейросеть, иконки с прозрачностью — GIMP); music → фоновая музыка, sound → звуковой эффект (из бесплатной "
    "библиотеки Openverse под лицензиями CC0/CC BY). В коде загружай так: Resources.Load<GameObject>(\"Models/имя\") "
    "и Instantiate; Resources.Load<Texture2D>(\"Images/имя\") (для 2D — Sprite.Create); "
    "Resources.Load<AudioClip>(\"Audio/имя\") в AudioSource (музыка — loop, громкость 0.4). ОБЯЗАТЕЛЬНО: если "
    "Load вернул null — запасной вариант из примитивов, цветов и синтезированного звука, игра должна работать "
    "и без ресурсов.\n"
    'Ответь ТОЛЬКО JSON: {"name":"латиницей-без-пробелов","title":"название по-русски",'
    '"about":"2–3 предложения: что за игра","controls":"управление",'
    '"assets":[{"name":"ship","kind":"model|image|music|sound","prompt":"что нарисовать/смоделировать/какая музыка, стиль, размер",'
    '"search":"2–4 английских слова для поиска в библиотеке, например wooden barrel или epic battle music"}],'
    '"files":{"Assets/Scripts/Game.cs":"полный код", "...":"..."}}'
)

FIX_PROMPT = (
    "Ты ведущий Unity-разработчик. Сборка игры не прошла. Исправь ВСЕ ошибки, сохрани задумку и работающее. "
    "Правила те же: только C#-скрипты в Assets/Scripts/, всё создаётся из кода, без пакетов, старый Input. "
    'Ответь ТОЛЬКО JSON: {"files":{"Assets/Scripts/....cs":"полный код файла", ...}} — все файлы проекта '
    "целиком (файл, которого нет в ответе, будет удалён)."
)


KIT_PROMPT = (
    "По запросу на 3D-сцену в Blender подбери готовые ресурсы из библиотеки Poly Haven. Ответь ТОЛЬКО JSON: "
    '{"hdri":"2–3 английских слова об освещении/небе (например sunset outdoor, studio soft, night city, forest)",'
    '"textures":[{"name":"wood","search":"wood planks","for":"для чего (пол, стены, стол)"}]} — текстур 0–3, '
    "только для больших поверхностей и материалов (дерево, камень, металл, ткань, земля, кирпич, асфальт)."
)

SCRIPT_PROMPTS = {
    "blender": (
        "Ты технический художник. Напиши Python-скрипт для Blender 4 (bpy). Он запускается без экрана: "
        "`blender -b --factory-startup -P job.py`. Построй сцену с нуля по запросу: удали стандартные объекты, "
        "создай модели (примитивы, модификаторы, bmesh), материалы (Principled BSDF, цвета), свет и камеру. "
        "Рендер — Cycles на CPU (device CPU, samples 40, denoise), 1920x1080, Filmic/AgX, камера с "
        "продуманной композицией (правило третей, фокусное 35–85 мм), трёхточечный свет или HDRI. Папка результатов: "
        "out = os.environ['OUT_DIR']. Сохрани туда: render.png (bpy.ops.render.render(write_still=True)), "
        "model.glb (bpy.ops.export_scene.gltf), scene.blend (bpy.ops.wm.save_as_mainfile). Без аддонов; внешние "
        "файлы — только готовые ресурсы из папки os.environ['IN_DIR'], если они перечислены в запросе (проверяй "
        "os.path.exists, без файла — процедурный материал). "
        'Ответь ТОЛЬКО JSON: {"title":"название по-русски","about":"что получится","script":"полный код"}'),
    "photoshop": (
        "Ты дизайнер и автор скриптов Adobe Photoshop. Напиши ExtendScript (.jsx) для Photoshop по запросу: "
        "создай документ (или открой файлы, если они даны), слои, текст, фигуры, эффекты. Сохрани результат "
        "в папку \"{OUT_DIR}\" как PNG (и PSD, если уместно), затем создай пустой файл \"{DONE_FLAG}\" "
        "(new File(...).open('w'); close()) — это знак, что работа закончена. Диалоги отключи: "
        "app.displayDialogs = DialogModes.NO. "
        'Ответь ТОЛЬКО JSON: {"title":"название по-русски","about":"что получится","script":"полный код"}'),
    "gimp": (
        "Ты дизайнер и автор скриптов GIMP 3. Напиши Python-скрипт для GIMP 3 (import os; from gi.repository "
        "import Gimp, Gegl, Gio), он выполняется через python-fu-eval в пакетном режиме без экрана. Создай "
        "изображение по запросу и сохрани PNG в папку os.environ['OUT_DIR'].\n"
        "API GIMP 3 сильно изменился по сравнению с GIMP 2, модели его плохо знают. Используй ТОЛЬКО эти вызовы:\n"
        "- image = Gimp.Image.new(w, h, Gimp.ImageBaseType.RGB)\n"
        "- layer = Gimp.Layer.new(image, 'имя', w, h, Gimp.ImageType.RGBA_IMAGE, 100.0, Gimp.LayerMode.NORMAL); "
        "image.insert_layer(layer, None, 0)  (новый слой прозрачный, вставляй сверху: позиция 0)\n"
        "- цвет: Gimp.context_set_foreground(Gegl.Color.new('#ff8800'))\n"
        "- заливка всего слоя или выделения: layer.edit_fill(Gimp.FillType.FOREGROUND)\n"
        "- фигуры: image.select_rectangle(Gimp.ChannelOps.REPLACE, x, y, w, h), image.select_ellipse("
        "Gimp.ChannelOps.REPLACE, x, y, w, h) (ChannelOps.ADD — добавить к выделению), затем edit_fill; "
        "Gimp.Selection.none(image) — снять выделение\n"
        "- текст: Gimp.TextLayer.new(image, 'текст', Gimp.Font.get_by_name('Sans-serif'), 48.0, Gimp.Unit.pixel()) "
        "→ image.insert_layer(tl, None, 0); tl.set_offsets(x, y); tl.set_color(Gegl.Color.new('#ffffff'))\n"
        "- непрозрачность слоя: layer.set_opacity(60.0)\n"
        "- в конце: flat = image.merge_visible_layers(Gimp.MergeType.CLIP_TO_IMAGE); "
        "Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, image, Gio.File.new_for_path(os.path.join(os.environ['OUT_DIR'], "
        "'image.png')), None)\n"
        "ЗАПРЕЩЕНО: Gegl.Buffer и любые операции с пикселями напрямую (get_buffer, get_format, set_pixel), pdb "
        "из GIMP 2 (pdb.gimp_*, gimpfu), Gimp.RGB, вызовы фильтров. Красоту делай композицией: фон, крупные "
        "фигуры, градиент из нескольких полос с разной непрозрачностью, тени (тёмная копия фигуры со сдвигом "
        "и opacity 40), аккуратный текст. Всё необязательное (текст, украшения) оберни в try/except, чтобы "
        "картинка сохранилась в любом случае.\n"
        'Ответь ТОЛЬКО JSON: {"title":"название по-русски","about":"что получится","script":"полный код"}'),
}
SCRIPT_FIX = ("Скрипт не сработал. Исправь все ошибки, сохрани задумку и пути сохранения. "
              'Ответь ТОЛЬКО JSON: {"script":"полный исправленный код"}')
APP_RU = {"blender": "Blender", "photoshop": "Photoshop", "gimp": "GIMP"}
DRAW_PROMPT = (
    "Ты иллюстратор и веб-дизайнер. Нарисуй изображение по запросу как ОДНУ самодостаточную HTML-страницу: "
    "inline SVG и CSS (градиенты, тени, фильтры SVG, path-кривые, паттерны), без внешних файлов, картинок, "
    "шрифтов из интернета и JavaScript-анимаций — страница снимается браузером в PNG один раз. Рисунок "
    "должен занимать ровно весь кадр width×height (body margin 0, overflow hidden). Делай красиво и "
    "профессионально: продуманная композиция, гармоничная палитра, глубина (свет, тени, слои), аккуратная "
    "типографика, если нужен текст. Для спрайтов, иконок и предметов для игр — прозрачный фон "
    "(transparent: true) и объект по центру с отступами.\n"
    'Ответь ТОЛЬКО JSON: {"title":"название по-русски","about":"что получится","width":1280,"height":720,'
    '"transparent":false,"html":"полная страница"}')


def parse_script(raw: str) -> dict[str, str]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    d = json.loads(m.group(0))
    script = d.get("script")
    if not isinstance(script, str) or len(script.strip()) < 20:
        raise ValueError("в ответе нет скрипта")
    return {"title": str(d.get("title") or "")[:120], "about": str(d.get("about") or "")[:600], "script": script}


def gimp_script_error(script: str, app: str) -> str | None:
    """Reject unsupported pixel-buffer calls and identify the GIMP API/license in the report."""
    if app != "gimp":
        return None
    prefix = "GIMP 3 API (GIMP is GPL-3.0-or-later): "
    if re.search(r"\bBuffer\s*\.\s*get_format\s*\(", script):
        return prefix + "Buffer.get_format() недоступен; убери прямую работу с пикселями и используй API слоёв."
    if (re.search(r"\bGegl\s*\.\s*Buffer\b", script)
            or re.search(r"\b(?:get_buffer|get_format|set_pixel|get_pixel)\s*\(", script)):
        return prefix + "запрещены Gegl.Buffer и прямые операции с пикселями (get_buffer, get_format, set_pixel); "\
               "используй API слоёв."
    return None


def parse_drawing(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    d = json.loads(m.group(0))
    html = d.get("html")
    if not isinstance(html, str) or "<" not in html:
        raise ValueError("в ответе нет HTML")

    def size(v: Any, default: int) -> int:
        try:
            return max(64, min(2048, int(v)))
        except (TypeError, ValueError):
            return default
    return {"title": str(d.get("title") or "")[:120], "about": str(d.get("about") or "")[:600], "html": html,
            "width": size(d.get("width"), 1280), "height": size(d.get("height"), 720),
            "transparent": bool(d.get("transparent"))}


def parse_unity_files(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    d = json.loads(m.group(0))
    files = {}
    for path, code in (d.get("files") or {}).items():
        p = str(path).replace("\\", "/").lstrip("/")
        if not p.startswith("Assets/") or ".." in p or not p.endswith(".cs") or not isinstance(code, str):
            continue
        files[p] = code
    if not files:
        raise ValueError("в ответе нет C#-файлов в Assets/")
    name = re.sub(r"[^A-Za-z0-9]+", "", str(d.get("name") or "")) or "WayneGame"
    assets, seen = [], set()
    for a in d.get("assets") or []:
        if not isinstance(a, dict) or a.get("kind") not in ASSET_KINDS:
            continue
        an = re.sub(r"[^A-Za-z0-9_]+", "", str(a.get("name") or ""))[:40]
        if an and an not in seen and str(a.get("prompt") or "").strip():
            seen.add(an)
            assets.append({"name": an, "kind": a["kind"], "prompt": str(a["prompt"])[:600],
                           "search": str(a.get("search") or "")[:80]})
    return {"name": name[:40], "title": str(d.get("title") or name)[:120], "about": str(d.get("about") or "")[:800],
            "controls": str(d.get("controls") or "")[:300], "files": files, "assets": assets[:MAX_ASSETS]}


class RemoteRunner:
    def __init__(self, manager, tasks, hub, vm, projects_dir: Path):
        self.m = manager
        self.tasks = tasks
        self.hub = hub
        self.vm = vm
        self.base = Path(projects_dir)

    @property
    def handlers(self):
        from .desktop import DesktopRunner
        return {"remote": self.handle_shell, "unity": self.handle_unity, "blender": self.handle_script,
                "image": self.handle_script, "desktop": DesktopRunner(self, self.m, self.tasks).handle,
                "trailer": self.handle_trailer}

    def _known_caps(self) -> set[str]:
        """Capabilities of every worker seen so far (online or not): what the VM can do once switched on."""
        return {c for w in self.hub.list() for c in w["capabilities"]}

    # --- waiting for a job -------------------------------------------------------------------------------
    def hub_vm_desktop(self) -> str:
        """The Azure VM's visible-session worker (install.ps1 names it "<name>-desktop")."""
        names = [w["name"] for w in self.hub.list() if not self.hub.personal(w) and "desktop" in w["capabilities"]]
        return names[0] if names else "azure-win-desktop"

    async def _ensure_worker(self, task: dict[str, Any], capability: str, only: str | None = None) -> None:
        if self.hub.online(capability, task["id"], only=only):
            return
        # the owner's own computer is on and could do it: ask first (it is free, the Azure VM spends credit)
        for name in self.hub.undecided(capability, task["id"], only=only):
            other = ("«Нет» — сделаю на Windows-машине Azure (тратит кредит)."
                     if self.vm is not None and capability in VM_CAPS else "«Нет» — подожду другую машину.")
            yes = approvals.ask(self.tasks, task, f"use:{name}",
                                f"💻 Можно взять ваш компьютер «{name}» для задачи #{task['id']} "
                                f"({task.get('goal') or task['request']}"[:300] + f")? Он сейчас включён. {other}\n"
                                "Всегда без вопросов: /laptop on")
            self.hub.grant(name, task["id"], yes)
            if yes:
                return
        pinned = next((w for w in self.hub.list() if w["name"] == only), None) if only else None
        if pinned is not None and self.hub.personal(pinned):  # the owner's computer: never swap it for the VM
            if self.hub.policy(only) == "off":
                raise PermanentError(f"«{only}» выключен для KARA (/laptop off). /laptop ask или on — и повторите.")
            if self.hub.grants(only).get(str(task["id"])) == "no":
                raise PermanentError(f"Вы ответили «Нет» на использование «{only}».")
            raise Deferred(f"жду, пока «{only}» выйдет на связь (на ноутбуке: ярлык «KARA - allow laptop»)",
                           time.time() + 60)
        cp = (self.tasks.get(task["id"]) or task).get("checkpoint") or {}
        if self.vm is None or capability not in VM_CAPS:
            raise PermanentError(f"Нет рабочего, который умеет «{capability}», и Windows-машина не настроена. "
                                 + WORKER_HELP)
        started = float(cp.get("vm_started_at") or 0)
        now = time.time()
        if not started:
            from .azure_vm import remember_power
            try:
                await self.vm.start()
            except Exception as e:  # noqa: BLE001
                raise Deferred(f"не удалось включить Windows-машину: {str(e)[:200]}", time.time() + 120) from e
            remember_power(self.tasks.db, "starting")
            self.tasks.db.set_setting("vm_auto_started_at", now)
            self.tasks.update_checkpoint(task["id"], vm_started_at=now)
            self.tasks.note(task["id"], "vm_start", "включаю Windows-машину для рабочего")
            raise Deferred("🖥 включаю Windows-машину и жду, пока на ней запустится рабочий (2–5 мин)", now + 90)
        if now - started > VM_BOOT_WAIT_S:
            self.tasks.update_checkpoint(task["id"], vm_started_at=None)
            raise PermanentError(f"Windows-машина включена, но рабочий не вышел на связь за "
                                 f"{VM_BOOT_WAIT_S // 60} мин. Проверьте, что он установлен и что Tailscale "
                                 "подключён. " + WORKER_HELP)
        raise Deferred("🖥 жду, пока на Windows-машине запустится рабочий", now + 60)

    async def _job(self, task: dict[str, Any], capability: str, payload: dict[str, Any], key: str,
                   files: list[Path] | None = None) -> dict[str, Any]:
        """The finished job for this key; raises Deferred while it is queued or running. `files` are the job's
        input files (written before the first await, so no worker leases the job without them)."""
        job_id = self.hub.enqueue(task["id"], capability, payload, key)
        for f in files or []:
            if not (self.hub.job_dir(job_id) / "in" / f.name).exists():
                self.hub.put_input(job_id, f.name, f.read_bytes())
        job = self.hub.get(job_id)
        if job["status"] in ("done", "failed", "cancelled"):
            self.tasks.update_checkpoint(task["id"], deferred_since=None, deferrals=0, vm_started_at=None)
            return job
        if time.time() - job["created_at"] > JOB_TIMEOUT_S:
            self.hub.cancel_task_jobs(task["id"])
            raise PermanentError(f"задание на Windows-машине не закончилось за {JOB_TIMEOUT_S // 3600} ч и снято")
        if job["status"] == "queued":
            await self._ensure_worker(task, capability, payload.get("only"))
            raise Deferred(f"🖥 задание #{job_id} ждёт рабочего: {job['progress'] or 'в очереди'}",
                           time.time() + CHECK_S)
        raise Deferred(f"🖥 {job['worker']} работает: {job['progress'] or 'начал'}", time.time() + CHECK_S)

    # --- /win -------------------------------------------------------------------------------------------
    async def handle_shell(self, task: dict[str, Any]) -> str:
        cmd = task["request"].strip()
        job = await self._job(task, "shell", {"cmd": cmd, "timeout": 1800}, f"shell:{task['id']}")
        r = job["result"] or {}
        if job["status"] != "done":
            raise PermanentError(f"🖥 {job['worker'] or 'рабочий'}: {job['error'] or 'команда не выполнена'}")
        out = (r.get("stdout") or "").strip()
        err = (r.get("stderr") or "").strip()
        return (f"🖥 {job['worker']} · код выхода {r.get('exit_code')}\n\n{out[-3500:] or '(пусто)'}"
                + (f"\n\nОшибки:\n{err[-1500:]}" if err else ""))

    # --- Blender / Photoshop / GIMP -----------------------------------------------------------------------
    async def handle_script(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        app = cp.get("app")
        if not app:
            if task["kind"] == "blender":
                app = "blender"
            else:
                known = self._known_caps()
                app = "photoshop" if "photoshop" in known else "gimp"
            cp = self.tasks.update_checkpoint(tid, app=app)
        if task["kind"] == "image":
            if cp.get("drawing") or (not self.hub.online(app) and self.vm is None):
                return await self._draw(task, cp.get("draw_why") or "Windows-машина с GIMP не подключена")
            try:
                return await self._run_script(task, app, cp)
            except PermanentError as e:
                if "отменено" in str(e):
                    raise
                return await self._draw(task, str(e))
        return await self._run_script(task, app, cp)

    async def _run_script(self, task: dict[str, Any], app: str, cp: dict[str, Any]) -> str:
        tid = task["id"]
        if app == "blender" and cp.get("kit") is None and not cp.get("asset"):  # a Unity asset needs no scene
            cp = self.tasks.update_checkpoint(tid, kit=await self._blender_kit(task))
        kit = cp.get("kit") or {}
        kit_files = [Path(p) for p in (kit.get("files") or {}).values() if Path(p).exists()]
        art = cp.get("art")
        if not art:
            request = task["request"] + (f"\n\n{kit['note']}" if kit.get("note") else "")
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": SCRIPT_PROMPTS[app]},
                                                         {"role": "user", "content": request}],
                                          competency="coding", sensitive=False, max_tokens=8000, heavy=True)
            try:
                art = parse_script(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"скрипт не по формату: {e}") from e
            cp = self.tasks.update_checkpoint(tid, art=art, round=0)
        if not approvals.ask(self.tasks, task, "script",
                             f"🎨 {APP_RU[app]}: {art['title']}\n{art['about']}\n\nЗапустить на Windows-машине? "
                             "Если она выключена, включу (тратится кредит Azure) и выключу после работы."):
            return "Хорошо, не запускаю. Напишите, что изменить."
        # Catch known GIMP 2 APIs locally and route them through the ordinary repair cycle.
        while error := gimp_script_error(art["script"], app):
            rnd = int(cp.get("round", 0))
            if rnd + 1 >= MAX_ROUNDS:
                raise PermanentError(f"GIMP: не получилось за {MAX_ROUNDS} попытки. Ошибки:\n- {error}")
            user = (f"Запрос: {task['request']}\n\nОшибки проверки скрипта до запуска:\n- {error}"
                    + f"\n\nСкрипт:\n{art['script'][:40_000]}")
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": SCRIPT_PROMPTS[app]
                                                          + "\n\n" + SCRIPT_FIX},
                                                         {"role": "user", "content": user}],
                                          competency="coding", sensitive=False, max_tokens=8000, heavy=True)
            try:
                art = {**art, "script": parse_script(raw)["script"]}
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"исправление не по формату: {e}") from e
            cp = self.tasks.update_checkpoint(tid, art=art, round=rnd + 1)
        while True:
            rnd = int(cp.get("round", 0))
            job = await self._job(task, app, {"script": art["script"], "timeout": 1800,
                                              "inputs": [f.name for f in kit_files]}, f"{app}:{tid}:{rnd}", kit_files)
            r = job["result"] or {}
            if job["status"] == "done" and r.get("done"):
                return self._finish_script(task, app, art, job)
            if job["status"] == "cancelled":
                raise PermanentError("задание отменено")
            problems = r.get("errors") or [job["error"] or "скрипт ничего не сохранил"]
            if r.get("fatal"):
                raise PermanentError(f"{APP_RU[app]} на Windows-машине: {problems[0]}")
            if rnd + 1 >= MAX_ROUNDS:
                raise PermanentError(f"{APP_RU[app]}: не получилось за {MAX_ROUNDS} попытки. Ошибки:\n"
                                     + "\n".join(f"- {p[:300]}" for p in problems[:8]))
            user = (f"Запрос: {task['request']}\n{kit.get('note') or ''}\n\nОшибки:\n" + "\n".join(f"- {p}" for p in problems[:20])
                    + f"\n\nКонец лога:\n{(r.get('log_tail') or '')[-3000:]}\n\nСкрипт:\n{art['script'][:40_000]}")
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": SCRIPT_PROMPTS[app]
                                                          + "\n\n" + SCRIPT_FIX},
                                                         {"role": "user", "content": user}],
                                          competency="coding", sensitive=False, max_tokens=8000, heavy=True)
            try:
                art = {**art, "script": parse_script(raw)["script"]}
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"исправление не по формату: {e}") from e
            cp = self.tasks.update_checkpoint(tid, art=art, round=rnd + 1)

    async def _blender_kit(self, task: dict[str, Any]) -> dict[str, Any]:
        """Ready-made CC0 media from Poly Haven for a Blender scene: an HDRI for the light and up to three PBR
        textures. Empty when the library is down or has nothing close: the script then stays procedural."""
        from . import assets as lib
        try:
            raw, _ = await self.m._ask(task, [{"role": "system", "content": KIT_PROMPT},
                                              {"role": "user", "content": task["request"]}],
                                       competency="writing", sensitive=False, max_tokens=300)
            want = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        except Exception:  # noqa: BLE001 — no model now or not JSON: a plain studio light
            want = {"hdri": "studio", "textures": []}
        dest = self.base / f"{task['id']}-kit"
        files: dict[str, str] = {}
        lines: list[str] = []
        try:
            hit = lib.best_model(await lib.polyhaven_list("hdris"), str(want.get("hdri") or "studio"), 0.34) \
                or lib.best_model(await lib.polyhaven_list("hdris"), "studio", 0.34)
            if hit:
                files["env.hdr"] = str(await lib.polyhaven_hdri(hit[0], dest / "env.hdr"))
                lines.append(f"- env.hdr — HDRI «{hit[0]}» для освещения и фона: World → Environment Texture "
                             "(Strength 1.0; если фон не нужен — Light Path Is Camera Ray, а свет оставь)")
            textures = await lib.polyhaven_list("textures") if want.get("textures") else {}
            for t in (want.get("textures") or [])[:3]:
                name = re.sub(r"[^a-z0-9]+", "", str(t.get("name") or "").lower())[:20]
                hit = lib.best_model(textures, str(t.get("search") or name), 0.5) if name else None
                if not hit:
                    continue
                got = await lib.polyhaven_texture(hit[0], dest, name)
                for k, path in got.items():
                    files[path.name] = str(path)
                maps = ", ".join(f"{path.name} ({ {'diff': 'Base Color', 'nor': 'Normal Map, Non-Color', 'rough': 'Roughness, Non-Color'}[k]})"
                                 for k, path in got.items())
                lines.append(f"- текстура «{hit[0]}» для {t.get('for') or name}: {maps}; масштаб — Mapping по размеру объекта")
        except Exception:  # noqa: BLE001 — the library is down: what we have is enough
            pass
        if not files:
            return {}
        note = ("Готовые ресурсы Poly Haven (CC0) уже лежат в папке os.environ['IN_DIR'] — используй их, это "
                "главное для реалистичной картинки:\n" + "\n".join(lines))
        return {"files": files, "note": note}

    async def _draw(self, task: dict[str, Any], why: str) -> str:
        """The fallback for pictures: GIMP failed or no Windows machine. The model draws the picture as an
        SVG/CSS page and the server's headless Chromium renders it to a PNG."""
        from .projects import make_zip
        from .screenshot import render_html
        tid = task["id"]
        cp = self.tasks.update_checkpoint(tid, drawing=True, draw_why=why[:600])
        d = cp.get("drawing_art")
        if not d:
            self.tasks.note(tid, "fallback", f"рисую без GIMP: {why[:200]}")
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": DRAW_PROMPT},
                                                         {"role": "user", "content": task["request"]}],
                                          competency="coding", sensitive=False, max_tokens=12000, heavy=True)
            try:
                d = parse_drawing(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"рисунок не по формату: {e}") from e
            self.tasks.update_checkpoint(tid, drawing_art=d)
        out = self.base / f"{tid}-image"
        out.mkdir(parents=True, exist_ok=True)
        (out / "image.html").write_text(d["html"], encoding="utf-8")
        png = await render_html(d["html"], out / "image.png", width=d["width"], height=d["height"],
                                transparent=d["transparent"])
        if png is None:
            raise PermanentError(f"{why}\n\nЗапасной способ (рисунок в браузере на сервере) тоже не сработал.")
        z = make_zip(out, self.base / f"{tid}-image.zip")
        self.tasks.update_checkpoint(tid, zip=str(z), screenshot=str(png))
        return (f"🎨 {d['title'] or 'Картинка'} готово.\n{d['about']}\n\nФайлы: image.png, image.html "
                f"({d['width']}×{d['height']})\nℹ️ Нарисовал запасным способом (SVG в браузере), потому что: "
                f"{' '.join(why.split())[:300]}")

    def _finish_script(self, task: dict[str, Any], app: str, art: dict[str, str], job: dict[str, Any]) -> str:
        tid = task["id"]
        d = self.hub.job_dir(job["id"])
        self.base.mkdir(parents=True, exist_ok=True)
        zip_path = None
        if (d / "out.zip").exists():
            zip_path = self.base / f"{tid}-{app}.zip"
            shutil.copyfile(d / "out.zip", zip_path)
        preview = next((d / n for n in ("preview.png", "preview.jpg", "preview.jpeg") if (d / n).exists()), None)
        self.tasks.update_checkpoint(tid, zip=str(zip_path) if zip_path else None,
                                     screenshot=str(preview) if preview else None)
        outs = (job["result"] or {}).get("outputs") or []
        return (f"🎨 {APP_RU[app]}: {art['title']} готово.\n{art['about']}\n\nФайлы: {', '.join(outs) or '—'}"
                + ("" if zip_path else "\n⚠️ Архив не дошёл с Windows-машины."))

    # --- Unity game -------------------------------------------------------------------------------------
    async def handle_unity(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        game = cp.get("game")
        if not game:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": UNITY_PROMPT},
                                                         {"role": "user", "content": task["request"]}],
                                          competency="coding", sensitive=False, max_tokens=12000, heavy=True)
            try:
                game = parse_unity_files(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"модель вернула код игры не по формату: {e}") from e  # retried
            cp = self.tasks.update_checkpoint(tid, game=game, round=0, builds=[])
        if not approvals.ask(self.tasks, task, "unity",
                             f"🎮 {game['title']} (Unity)\n{game['about']}\nУправление: {game['controls']}\n"
                             f"Файлов кода: {len(game['files'])}.\n\nСобрать на Windows-машине? Если она "
                             "выключена, я её включу (тратится кредит Azure) и выключу после работы."):
            return "Хорошо, не собираю. Напишите, что изменить, и попросите снова."

        if game.get("assets") and cp.get("asset_files") is None:
            cp = await self._assets_step(task, game, cp)  # raises Suspend while Blender/GIMP sub-tasks run
        while True:
            rnd = int(cp.get("round", 0))
            job = await self._job(task, "unity", {"project": game["name"], "title": game["title"],
                                                  "files": game["files"], "target": "windows",
                                                  "assets": self._asset_payload(cp)},
                                  f"unity:{tid}:{rnd}")
            r = job["result"] or {}
            ok = job["status"] == "done" and r.get("built")
            builds = list(cp.get("builds") or []) + [{"round": rnd + 1, "ok": bool(ok), "job": job["id"],
                                                      "errors": (r.get("errors") or [])[:10]}]
            cp = self.tasks.update_checkpoint(tid, builds=builds)
            if ok:
                rep = await self._play_webgl(task, job, rnd)
                remarks = await self._review_build(task, game, job, rep) if rnd + 1 < MAX_ROUNDS else None
                if not remarks:
                    result = self._finish(task, game, job)
                    if TRAILER_RE.search(task["request"]):
                        rid = self.start_trailer(task, tid, "")
                        result += f"\n\n🎬 Трейлер: записываю геймплей и монтирую — задача #{rid}."
                    return result
                # it builds, but the art director does not like what the screenshot shows: one more round
                self.tasks.note(tid, "unity_review", "; ".join(remarks)[:300])
                game = await self._fix(task, game, ["Сборка прошла, но по скриншоту игра слабая. Исправь: "
                                                    + "; ".join(remarks)], "")
                cp = self.tasks.update_checkpoint(tid, game=game, round=rnd + 1)
                continue
            if job["status"] == "cancelled":
                raise PermanentError("сборка отменена")
            problems = r.get("errors") or [job["error"] or "сборка не удалась без подробностей"]
            if r.get("fatal"):  # licence, Unity not installed: the model cannot fix that
                raise PermanentError(f"Unity на Windows-машине: {problems[0]}")
            if rnd + 1 >= MAX_ROUNDS:
                raise PermanentError(f"Игра не собралась за {MAX_ROUNDS} попытки. Последние ошибки:\n"
                                     + "\n".join(f"- {p[:300]}" for p in problems[:8]))
            self.tasks.note(tid, "unity_fix", f"сборка {rnd + 1}: {len(problems)} ошибок, исправляю")
            game = await self._fix(task, game, problems, r.get("log_tail") or "")
            cp = self.tasks.update_checkpoint(tid, game=game, round=rnd + 1)

    # --- gameplay video → trailer -------------------------------------------------------------------------
    def start_trailer(self, task: dict[str, Any], game_tid: int, wishes: str) -> int:
        rid = self.tasks.create(wishes or "трейлер игры", kind="trailer", goal=f"Трейлер игры #{game_tid}",
                                chat_id=task.get("chat_id"))
        self.tasks.checkpoint(rid, {"game_task": game_tid, "wishes": wishes})
        return rid

    async def handle_trailer(self, task: dict[str, Any]) -> str:
        """Record the game in the visible Windows session (its demo mode plays itself), then hand the video to
        the editor (/edit) as a trailer task."""
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        gt = self.tasks.get(int(cp.get("game_task") or 0))
        game = ((gt or {}).get("checkpoint") or {}).get("game")
        if not gt or gt["kind"] != "unity" or not game:
            raise PermanentError("Это не игра на Unity. Формат: /trailer ID_игры пожелания")
        if cp.get("edit_task"):
            return f"Монтаж трейлера уже идёт: #{cp['edit_task']}"
        video = cp.get("gameplay")
        if not video or not Path(video).exists():
            payload = {"op": "record", "project": game["name"], "seconds": RECORD_S}
            builds = [b for b in ((gt.get("checkpoint") or {}).get("builds") or []) if b.get("ok")]
            built_by = (self.hub.get(int(builds[-1]["job"])) or {}).get("worker") if builds else None
            if built_by:  # the build lives on that computer: record there (its visible-session worker)
                payload["only"] = f"{self.hub.machine(built_by)}-desktop"
            job = await self._job(task, "desktop", payload, f"record:{tid}")
            r = job["result"] or {}
            if job["status"] != "done" or not r.get("recorded"):
                why = (r.get("errors") or [job.get("error") or "запись не удалась"])[0]
                raise PermanentError(f"Геймплей не записан: {why}")
            frames = self.hub.job_dir(job["id"]) / "frames.zip"
            if not frames.exists():
                raise PermanentError("кадры записи не дошли с Windows-машины")
            video = str(await encode_frames(frames, self.base / f"{tid}-gameplay", int(r.get("fps") or 30)))
            self.tasks.update_checkpoint(tid, gameplay=video)
        wishes = (cp.get("wishes") or "").strip()
        request = (f"Трейлер игры «{game['title']}»: {game['about']} Управление: {game['controls']}. "
                   "Материал — запись геймплея (игра играет сама). Сделай динамичный трейлер 30–45 с: "
                   "сильный крючок, лучшие моменты, быстрый монтаж под ритм, титр с названием в начале и в конце, "
                   "без субтитров (речи нет), энергичная музыка. "
                   + (f"Пожелания владельца: {wishes}" if wishes else ""))
        files = [video]
        shot = (gt.get("checkpoint") or {}).get("screenshot")
        if shot and Path(shot).exists():
            files.append(shot)
        eid = self.tasks.create(request, kind="edit", goal=f"Трейлер «{game['title']}»", chat_id=task.get("chat_id"))
        self.tasks.checkpoint(eid, {"files": files})
        self.tasks.update_checkpoint(tid, edit_task=eid)
        return (f"🎮 Геймплей «{game['title']}» записан ({RECORD_S} с). Монтирую трейлер — задача #{eid}, "
                "пришлю ролик, когда будет готов.")

    # --- assets for Unity games ------------------------------------------------------------------------
    async def _assets_step(self, task: dict[str, Any], game: dict[str, Any], cp: dict[str, Any]) -> dict[str, Any]:
        tid = task["id"]
        if cp.get("library_files") is None:
            lib, credits = await self._library_assets(tid, game)
            cp = self.tasks.update_checkpoint(tid, library_files=lib, asset_credits=credits)
            if lib:
                self.tasks.note(tid, "assets", f"взял из бесплатных библиотек: {len(credits)}")
        children = cp.get("asset_children")
        if children is None:
            children = self._start_assets(task, game, done=set(self._lib_names(cp)))
            cp = self.tasks.update_checkpoint(tid, asset_children=children)
            if children:
                self.tasks.note(tid, "assets", f"заказал ресурсы: {len(children)}")
                raise Suspend(children, "делаю ресурсы в Blender / Photoshop / GIMP")
        pending = [c for c in children if (self.tasks.get(c) or {}).get("status") not in
                   ("completed", "failed", "cancelled", None)]
        if pending:
            raise Suspend(pending, "делаю ресурсы в Blender / Photoshop / GIMP")
        children, redo = await self._review_assets(task, game, children)
        if redo:
            cp = self.tasks.update_checkpoint(tid, asset_children=children)
            raise Suspend(redo, "переделываю ресурсы по замечаниям арт-директора")
        files = {**(cp.get("library_files") or {}), **self._collect_assets(tid, children)}
        return self.tasks.update_checkpoint(tid, asset_files=files)

    @staticmethod
    def _lib_names(cp: dict[str, Any]) -> list[str]:
        return [Path(rel).stem for rel in (cp.get("library_files") or {}) if rel.lower().endswith((".fbx", ".mp3",
                                                                                                   ".ogg", ".wav"))]

    async def _library_assets(self, tid: int, game: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
        """Ready-made media first: Poly Haven models (CC0) and Openverse music/sounds (CC0 / CC BY)."""
        from . import assets as lib
        dest = self.base / f"{tid}-assets"
        files: dict[str, str] = {}
        credits: list[str] = []
        for a in game.get("assets") or []:
            query = a.get("search") or a["prompt"]
            try:
                if a["kind"] == "model":
                    hit = lib.best_model(await lib.polyhaven_models(), query)
                    if not hit:
                        continue
                    got = await lib.polyhaven_fbx(hit[0], dest / "Models", a["name"])
                    for rel, path in got.items():
                        files[f"Assets/Resources/Models/{rel}"] = str(path)
                    credits.append(f"{a['name']}: модель «{hit[0]}» — Poly Haven (CC0), https://polyhaven.com/a/{hit[0]}")
                elif a["kind"] in ("music", "sound"):
                    music = a["kind"] == "music"
                    found = await lib.openverse_audio(query, "music" if music else "sound_effect",
                                                      min_s=30 if music else 0, max_s=600 if music else 15)
                    for item in found[:2]:
                        path = dest / "Audio" / f"{a['name']}{item['ext']}"
                        try:
                            await lib.download(item["url"], path, MAX_ASSET_BYTES)  # goes inline in the job
                        except Exception:  # noqa: BLE001 — the next candidate
                            continue
                        files[f"Assets/Resources/Audio/{a['name']}{item['ext']}"] = str(path)
                        credits.append(f"{a['name']}: {item['credit']}")
                        break
            except Exception:  # noqa: BLE001 — the library is down or has nothing: generate instead
                continue
        if credits:
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "CREDITS.txt").write_text("Ресурсы из бесплатных библиотек:\n" + "\n".join(credits) + "\n",
                                              encoding="utf-8")
            files["Assets/CREDITS.txt"] = str(dest / "CREDITS.txt")
        return files, credits

    async def _review_assets(self, task: dict[str, Any], game: dict[str, Any],
                             children: list[int]) -> tuple[list[int], list[int]]:
        """Art director: a vision model looks at each new asset's preview; a weak one is ordered again once
        with the remarks. Without a vision model or a preview the asset is accepted as it is."""
        import base64
        tid = task["id"]
        reviews = dict(((self.tasks.get(tid) or {}).get("checkpoint") or {}).get("asset_reviews") or {})
        out, redo = [], []
        for cid in children:
            child = self.tasks.get(cid) or {}
            ccp = child.get("checkpoint") or {}
            a = ccp.get("asset") or {}
            prev = reviews.get(a.get("name")) or {}
            if child.get("status") != "completed" or not a or prev.get("child") == cid:
                out.append(cid)
                continue
            shot = ccp.get("screenshot")
            verdict = None
            if shot and Path(shot).exists():
                img = base64.b64encode(Path(shot).read_bytes()).decode()
                msgs = [{"role": "system", "content": ART_REVIEW_PROMPT},
                        {"role": "user", "content": [
                            {"type": "text", "text": f"Игра: {game['title']}. Заказ: {a['prompt']}"},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]}]
                try:
                    raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=600)
                    m = re.search(r"\{.*\}", raw, re.S)
                    verdict = json.loads(m.group(0)) if m else None
                except Exception:  # noqa: BLE001 — no vision model now: accept the asset
                    verdict = None
            tries = int(prev.get("tries", 0)) + 1
            score = int((verdict or {}).get("score", 10)) if verdict else None
            reviews[a["name"]] = {"child": cid, "tries": tries, "score": score,
                                  "verdict": str((verdict or {}).get("verdict") or "")[:200]}
            if score is not None and score < ASSET_PASS and tries < ASSET_TRIES:
                fixes = [str(x)[:200] for x in (verdict.get("fixes") or [])][:5]
                again = {**a, "prompt": a["prompt"] + " Прошлая попытка отклонена арт-директором ("
                         + f"{score}/10): " + "; ".join(fixes or [verdict.get("verdict") or "слабо"])}
                new = self._order_asset(task, game, again, known=self._known_caps())
                if new:
                    self.tasks.note(tid, "asset_redo", f"{a['name']}: {score}/10, переделываю")
                    reviews[a["name"]]["child"] = None
                    out.append(new)
                    redo.append(new)
                    continue
            out.append(cid)
        self.tasks.update_checkpoint(tid, asset_reviews=reviews)
        return out, redo

    def _start_assets(self, task: dict[str, Any], game: dict[str, Any], done: set[str] | None = None) -> list[int]:
        known = self._known_caps()
        todo = [a for a in game["assets"] if a["name"] not in (done or set()) and a["kind"] in ("model", "image")]
        return [c for c in (self._order_asset(task, game, a, known) for a in todo) if c]

    def _gpu_ready(self) -> bool:
        gpu = getattr(self, "gpu", None)
        return bool(gpu and any(x.configured() for x in gpu.launchers))

    def _order_asset(self, task: dict[str, Any], game: dict[str, Any], a: dict[str, Any], known: set[str]) -> int | None:
        if a["kind"] == "model":
            if "blender" not in known:
                return None
            kind = "blender"
            request = (f"Ресурс для игры «{game['title']}»: {a['prompt']}. Это ОДНА модель для Unity: масштаб около "
                       f"1–2 м, центр в начале координат, материалы с цветами. ОБЯЗАТЕЛЬНО экспортируй её в "
                       f"os.path.join(out, '{a['name']}.fbx') через bpy.ops.export_scene.fbx(use_selection=True) "
                       "(выдели только модель, без камеры и света) и сделай render.png для превью.")
        elif self._gpu_ready() and not (SPRITE_RE.search(a["prompt"]) and known & {"photoshop", "gimp"}):
            # backgrounds, textures, illustrations: SDXL on the free GPU draws far better than a GIMP script
            kind = "gen"
            request = (f"Картинка для игры «{game['title']}»: {a['prompt']}. Одна картинка (count 1), "
                       "игровой арт высокого качества, без текста и водяных знаков.")
        else:
            if not known & {"photoshop", "gimp"}:
                return None
            kind = "image"
            request = (f"Картинка для игры «{game['title']}»: {a['prompt']}. Сохрани как {a['name']}.png "
                       "(иконки и спрайты — с прозрачным фоном, 512×512; фоны — 1920×1080).")
        child = self.tasks.create(request, kind=kind, goal=f"#{task['id']} ресурс {a['name']}",
                                  priority=task["priority"], parent_id=task["id"])
        # the owner approved the game (and with it its assets): no second question per asset
        self.tasks.checkpoint(child, {"quiet": True, "asset": a, "approvals": {"script": "yes"}})
        return child

    def _collect_assets(self, tid: int, children: list[int]) -> dict[str, str]:
        """Pull each finished asset out of its sub-task's archive into var/projects/<tid>-assets/."""
        import zipfile
        dest = self.base / f"{tid}-assets"
        files: dict[str, str] = {}
        for cid in children:
            child = self.tasks.get(cid) or {}
            ccp = child.get("checkpoint") or {}
            a, z = ccp.get("asset") or {}, ccp.get("zip")
            if child.get("status") != "completed" or not a or not z or not Path(z).exists():
                continue
            ext, folder = (".fbx", "Models") if a["kind"] == "model" else (".png", "Images")
            with zipfile.ZipFile(z) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(ext)]
                pick = next((n for n in names if Path(n).stem == a["name"]), names[0] if names else None)
                if not pick or zf.getinfo(pick).file_size > MAX_ASSET_BYTES:
                    continue
                dest.mkdir(parents=True, exist_ok=True)
                path = dest / f"{a['name']}{ext}"
                path.write_bytes(zf.read(pick))
            files[f"Assets/Resources/{folder}/{a['name']}{ext}"] = str(path)
        return files

    @staticmethod
    def _asset_payload(cp: dict[str, Any]) -> dict[str, str]:
        import base64
        out = {}
        for rel, path in (cp.get("asset_files") or {}).items():
            if Path(path).exists():
                out[rel] = base64.b64encode(Path(path).read_bytes()).decode()
        return out

    async def _play_webgl(self, task: dict[str, Any], job: dict[str, Any], rnd: int):
        """If the worker sent a WebGL copy, play it in the server's browser like an HTML5 game."""
        import zipfile
        from .playtest import playtest
        wz = self.hub.job_dir(job["id"]) / "webgl.zip"
        if not wz.exists():
            return None
        root = self.base / f"{task['id']}-webgl-r{rnd + 1}"
        shutil.rmtree(root, ignore_errors=True)
        with zipfile.ZipFile(wz) as z:
            for n in z.namelist():
                if ".." in Path(n).parts or Path(n).is_absolute():
                    continue
                z.extract(n, root)
        rep = await playtest(root / "index.html", self.base / f"{task['id']}-shots", serve=True, load_wait_ms=10_000,
                             prefix=f"unity-r{rnd + 1}")
        self.tasks.update_checkpoint(task["id"], webgl_playtest=rep.summary()[:1500],
                                     screenshot=rep.screenshots[-1] if rep.screenshots else None)
        return rep

    async def _review_build(self, task: dict[str, Any], game: dict[str, Any], job: dict[str, Any],
                            rep=None) -> list[str] | None:
        """Look at the built game (screenshot from Windows, or the WebGL playtest) with a vision model. Returns
        remarks if it is weak, else None (also when there is nothing to look at or no vision model: a game that
        builds is never thrown away)."""
        import base64
        remarks = []
        if rep is not None and rep.ok:
            js = [e for e in rep.errors if e.startswith("pageerror") or "Exception" in e]
            if js:
                remarks.append("в игре ошибки во время работы: " + "; ".join(js[:3]))
            if rep.canvas == "пустой":
                remarks.append("на экране ничего не нарисовано")
        shot = self.hub.job_dir(job["id"]) / "shot.png"
        if (not shot.exists() or shot.stat().st_size < 100) and rep is not None and rep.screenshots:
            shot = Path(rep.screenshots[-1])
        if not shot.exists() or shot.stat().st_size < 100:
            return remarks or None
        img = base64.b64encode(shot.read_bytes()).decode()
        msgs = [{"role": "system", "content": ART_REVIEW_PROMPT.replace("превью ресурса для игры", "скриншот игры")},
                {"role": "user", "content": [
                    {"type": "text", "text": f"Игра: {game['title']} — {game['about']}"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]}]
        try:
            raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=600)
            m = re.search(r"\{.*\}", raw, re.S)
            v = json.loads(m.group(0)) if m else {}
            score = int(v.get("score", 10))
        except Exception:  # noqa: BLE001
            return remarks or None
        self.tasks.update_checkpoint(task["id"], build_review={"score": score, "verdict": str(v.get("verdict"))[:200]})
        if score >= ASSET_PASS:
            return remarks or None
        return remarks + [str(x)[:200] for x in (v.get("fixes") or [v.get("verdict") or "игра выглядит слабо"])][:5]

    async def _fix(self, task: dict[str, Any], game: dict[str, Any], problems: list[str], log_tail: str):
        code = "\n\n".join(f"=== {p} ===\n{c}" for p, c in game["files"].items())
        user = (f"Игра: {game['title']} — {game['about']}\n\nОшибки сборки Unity:\n"
                + "\n".join(f"- {p}" for p in problems[:30]) + f"\n\nКонец лога Unity:\n{log_tail[-3000:]}"
                + f"\n\nТекущий код:\n{code[:60_000]}")
        raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": FIX_PROMPT},
                                                     {"role": "user", "content": user}],
                                      competency="coding", sensitive=False, max_tokens=12000, heavy=True)
        try:
            fixed = parse_unity_files(raw)
        except (ValueError, json.JSONDecodeError) as e:
            raise RuntimeError(f"исправление не по формату: {e}") from e
        return {**game, "files": fixed["files"]}

    def _finish(self, task: dict[str, Any], game: dict[str, Any], job: dict[str, Any]) -> str:
        tid = task["id"]
        d = self.hub.job_dir(job["id"])
        self.base.mkdir(parents=True, exist_ok=True)
        zip_path = None
        if (d / "build.zip").exists():
            zip_path = self.base / f"{tid}-{game['name']}.zip"
            shutil.copyfile(d / "build.zip", zip_path)
        shot = d / "shot.png"
        prev = ((self.tasks.get(tid) or {}).get("checkpoint") or {}).get("screenshot")
        self.tasks.update_checkpoint(tid, zip=str(zip_path) if zip_path else None,
                                     screenshot=str(shot) if shot.exists() else prev)
        r = job["result"] or {}
        cpf = (self.tasks.get(tid) or {}).get("checkpoint") or {}
        builds = len(cpf.get("builds") or []) or 1
        af = cpf.get("asset_files") or {}
        made = len({Path(k).stem for k in af if Path(k).suffix.lower() in (".fbx", ".png", ".mp3", ".ogg", ".wav")})
        asked, credits = len(game.get("assets") or []), cpf.get("asset_credits") or []
        return (f"🎮 {game['title']} собрана в Unity (сборок: {builds}"
                + (f"; ресурсов готово: {made} из {asked}" if asked else "") + ").\n"
                + ("Из бесплатных библиотек (лицензии в Assets/CREDITS.txt):\n" + "\n".join(credits[:6]) + "\n"
                   if credits else "")
                + f"{game['about']}\nУправление: {game['controls']}\n\n"
                f"Запуск: распакуйте архив и откройте {r.get('exe') or game['name'] + '.exe'} (Windows). "
                "Исходный код — в папке source архива."
                + ("" if zip_path else "\n⚠️ Архив со сборкой не дошёл с Windows-машины."))


async def encode_frames(frames_zip: Path, out_dir: Path, fps: int = 30) -> Path:
    """JPEG frames from the worker → an H.264 video."""
    import zipfile

    from . import montage as mt
    d = out_dir / "frames"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    with zipfile.ZipFile(frames_zip) as z:
        for n in z.namelist():
            if re.fullmatch(r"f\d{5}\.jpg", n):
                z.extract(n, d)
    out = out_dir / "gameplay.mp4"
    await mt.ffmpeg(["-framerate", str(fps), "-i", str(d / "f%05d.jpg"), "-c:v", "libx264", "-preset", "medium",
                     "-crf", "18", "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", str(out)])
    shutil.rmtree(d, ignore_errors=True)
    return out


async def idle_vm_check(s, now: float | None = None) -> str | None:
    """Switch the VM off when KARA switched it on and no remote job has run for IDLE_STOP_S."""
    now = now or time.time()
    started = float(s.db.get_setting("vm_auto_started_at", 0) or 0)
    hub = getattr(s, "workers", None)
    if not started or s.vm is None or hub is None:
        return None
    if hub.active():
        return None
    if now - max(started, hub.last_activity()) < IDLE_STOP_S:
        return None
    from .azure_vm import remember_power
    await s.vm.stop()
    remember_power(s.db, "deallocating")
    s.db.set_setting("vm_auto_started_at", 0)
    s.db.audit("core", "azure_vm_auto_stop", "execute", s.vm.name, "ok")
    return f"⏹ Windows-машина простаивала {IDLE_STOP_S // 60} мин после работы — выключил, кредит Azure не тратится."
