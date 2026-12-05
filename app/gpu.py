"""Free GPU on Kaggle (30 h a week of a T4): KARA starts a private Kaggle notebook when a GPU task comes in.

The notebook joins the owner's Tailscale network (userspace mode, ephemeral auth key), downloads
worker/agent.py and runs it with --gpu: the same pull model as the Windows VM, capability "gpu". It exits
by itself after GPU_IDLE_EXIT_S without jobs, so the weekly quota is not wasted.

Tasks (kind → op): gen (SDXL pictures), upscale (Real-ESRGAN x4 photos), subs (Whisper subtitles; for a
video also a copy with burned-in subtitles), music (MusicGen), gpu_video (video generation; the worker's
"video" op is still to be written).
Setup (.env): KAGGLE_USERNAME, KAGGLE_KEY, TAILSCALE_AUTHKEY — docs/10-gpu.md.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from .executor import Deferred, PermanentError

KERNEL_SLUG = "wayne-gpu"
BOOT_WAIT_S = 25 * 60     # pip installs and Tailscale take a few minutes; Kaggle may also queue the run
RELAUNCH_S = 30 * 60      # do not push a new notebook run more often than this
JOB_TIMEOUT_S = 3 * 3600
CHECK_S = 20
OPS = {"gen": "image", "upscale": "upscale", "subs": "subs", "music": "music",
       "gpu_video": "video"}  # not "video": that kind is the slideshow/voice-over film (app/video.py)
GPU_HELP = ("Видеокарта Kaggle не настроена. Нужны в .env на сервере: KAGGLE_USERNAME и KAGGLE_KEY "
            "(kaggle.com → Settings → API → Create New Token) и TAILSCALE_AUTHKEY (login.tailscale.com → "
            "Settings → Keys → Generate auth key: Reusable + Ephemeral). Подробно: docs/10-gpu.md.")
DEFAULT_BRANCH = "claude/quirky-thompson-kfy9b6"  # the branch the server runs (BRUCE_BRANCH overrides)


def agent_branch() -> str:
    """The GPU machines download worker/agent.py from the branch the server itself runs, not an old one."""
    return os.environ.get("BRUCE_BRANCH") or DEFAULT_BRANCH


AGENT_URL = "https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/{branch}/worker/agent.py"

BOOT = r'''# KARA GPU worker. Started by KARA; private. It connects to KARA over Tailscale, does GPU jobs
# (pictures, upscaling, subtitles, music) and stops by itself when there is no work.
import json, os, subprocess, sys, tarfile, time, urllib.request
CFG = json.loads(%(cfg)r)
def sh(cmd):
    print("+", cmd.replace(CFG["authkey"], "***"), flush=True)
    return subprocess.run(cmd, shell=True).returncode
meta = json.load(urllib.request.urlopen("https://pkgs.tailscale.com/stable/?mode=json"))
tgz = meta["Tarballs"]["amd64"]
urllib.request.urlretrieve("https://pkgs.tailscale.com/stable/" + tgz, "/tmp/ts.tgz")
tarfile.open("/tmp/ts.tgz").extractall("/tmp/ts")
d = "/tmp/ts/" + tgz[:-4]
subprocess.Popen([d + "/tailscaled", "--tun=userspace-networking", "--state=mem:", "--socket=/tmp/tailscaled.sock",
                  "--outbound-http-proxy-listen=localhost:1055"], stdout=open("/tmp/tailscaled.log", "w"),
                 stderr=subprocess.STDOUT)
time.sleep(5)
sh(d + "/tailscale --socket=/tmp/tailscaled.sock up --authkey=" + CFG["authkey"]
   + " --hostname=" + CFG.get("host", "wayne-kaggle-gpu") + " --accept-dns=false")
sh("pip install -q faster-whisper spandrel diffusers accelerate")
urllib.request.urlretrieve(CFG["agent_url"], "/tmp/agent.py")
env = {**os.environ, "CORE_URL": CFG["core"], "WORKER_TOKEN": CFG["token"], "WORKER_NAME": CFG.get("name", "kaggle-gpu"),
       "WORK_DIR": "/tmp/wayne", "http_proxy": "http://localhost:1055", "HTTP_PROXY": "http://localhost:1055",
       "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1", "KARA_LLM": CFG.get("llm", "")}
code = subprocess.run([sys.executable, "/tmp/agent.py", "--gpu", "--idle-exit", str(CFG["idle"])], env=env).returncode
if CFG.get("after"):  # e.g. a Lightning Studio switches itself off, so its credits are not spent idle
    sh(CFG["after"])
sys.exit(code)
'''


class KaggleGPU:
    """Starts the Kaggle notebook with the `kaggle` CLI (it keeps up with Kaggle's API changes)."""

    def __init__(self, settings, db, workdir: Path, cli: str = "kaggle"):
        self.s, self.db, self.dir, self.cli = settings, db, Path(workdir), cli

    def core_url(self) -> str:
        if self.s.gpu_core_url:
            return self.s.gpu_core_url.rstrip("/")
        bind = os.environ.get("WORKER_API_BIND", "")
        return f"http://{bind}:{self.s.worker_api_port}" if bind.startswith("100.") else ""

    def missing(self) -> list[str]:
        out = [n for n, v in (("KAGGLE_USERNAME", self.s.kaggle_username), ("KAGGLE_KEY", self.s.kaggle_key),
                              ("TAILSCALE_AUTHKEY", self.s.tailscale_authkey), ("WORKER_TOKEN", self.s.worker_token))
               if not v]
        if not self.core_url():
            out.append("WORKER_API_BIND (Tailscale-адрес сервера) или GPU_CORE_URL")
        return out

    def configured(self) -> bool:
        return not self.missing() and shutil.which(self.cli) is not None

    def env(self) -> dict[str, str]:
        from .cli_agents import clean_env
        cfg = self.dir / "config"
        cfg.mkdir(parents=True, exist_ok=True)
        env = {**clean_env(), "KAGGLE_CONFIG_DIR": str(cfg), "KAGGLE_USERNAME": self.s.kaggle_username}
        if self.s.kaggle_key.startswith("KGAT_"):  # the newer Kaggle API tokens
            env["KAGGLE_API_TOKEN"] = self.s.kaggle_key
        else:
            env["KAGGLE_KEY"] = self.s.kaggle_key
        return env

    def write_kernel(self, branch: str, llm: str = "") -> Path:
        """llm: a model name — the notebook also starts the big local model (app/kaggle_llm.py) and stays up
        longer between questions."""
        from .kaggle_llm import LLM_IDLE_S
        k = self.dir / "kernel"
        k.mkdir(parents=True, exist_ok=True)
        idle = max(int(self.s.gpu_idle_exit_s), LLM_IDLE_S) if llm else int(self.s.gpu_idle_exit_s)
        cfg = {"core": self.core_url(), "token": self.s.worker_token, "authkey": self.s.tailscale_authkey,
               "idle": idle, "agent_url": AGENT_URL.format(branch=branch), "llm": llm}
        (k / "wayne_gpu.py").write_text(BOOT % {"cfg": json.dumps(cfg)}, encoding="utf-8")
        meta = {"id": f"{self.s.kaggle_username}/{KERNEL_SLUG}", "title": KERNEL_SLUG, "code_file": "wayne_gpu.py",
                "language": "python", "kernel_type": "script", "is_private": True, "enable_gpu": True,
                "enable_internet": True, "machine_shape": "NvidiaTeslaT4", "dataset_sources": [],
                "competition_sources": [], "kernel_sources": [], "model_sources": []}
        (k / "kernel-metadata.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        return k

    async def _run(self, *args: str, timeout: float = 180) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(self.cli, *args, env=self.env(), stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return -9, "kaggle CLI не ответил"
        text = out.decode(errors="replace")
        for secret in (self.s.kaggle_key, self.s.tailscale_authkey, self.s.worker_token):
            if secret:
                text = text.replace(secret, "***")
        return proc.returncode, text.strip()

    async def launch(self, branch: str = "", llm: str = "") -> tuple[bool, str]:
        k = self.write_kernel(branch or agent_branch(), llm)
        try:
            code, out = await self._run("kernels", "push", "-p", str(k))
        finally:
            (k / "wayne_gpu.py").unlink(missing_ok=True)  # the token stays on Kaggle (private), not on disk here
        ok = code == 0 and not re.search(r"error|invalid|denied|unauthori", out, re.I)
        if ok:
            self.db.set_setting("gpu_launched_at", time.time())
            self.db.set_setting("gpu_launches", int(self.db.get_setting("gpu_launches", 0) or 0) + 1)
        return ok, out[-600:]

    async def status(self) -> str:
        code, out = await self._run("kernels", "status", f"{self.s.kaggle_username}/{KERNEL_SLUG}", timeout=60)
        return out[-300:] if out else f"код {code}"


LIGHTNING_HELPER = r'''
import json, os, sys
from lightning_sdk import Machine, Studio
a = json.loads(sys.argv[1])
kw = {"teamspace": a["teamspace"]} if a.get("teamspace") else {}
s = Studio(a["name"], create_ok=True, **kw)
if a["op"] == "launch":
    s.start(getattr(Machine, a["machine"]))
    s.upload_file(a["boot"], "kara_gpu.py")
    s.run("nohup python kara_gpu.py > kara_gpu.log 2>&1 &")
    print("started", a["machine"])
elif a["op"] == "status":
    print(s.status)
elif a["op"] == "stop":
    s.stop()
    print("stopped")
'''


class LightningGPU:
    """The second free GPU: a Lightning AI Studio with a T4, used when Kaggle is not set up or did not come up.
    lightning_sdk is installed on first use into the data folder (not into the image). The Studio runs the same
    boot script as the Kaggle notebook and switches itself off after GPU_IDLE_EXIT_S without jobs."""
    name = "lightning"
    title = "Lightning AI"
    STUDIO = "kara-gpu"

    def __init__(self, settings, db, workdir: Path):
        self.s, self.db, self.dir = settings, db, Path(workdir)

    core_url = KaggleGPU.core_url

    def missing(self) -> list[str]:
        out = [n for n, v in (("LIGHTNING_API_KEY", self.s.lightning_api_key),
                              ("LIGHTNING_USER_ID", self.s.lightning_user_id),
                              ("TAILSCALE_AUTHKEY", self.s.tailscale_authkey), ("WORKER_TOKEN", self.s.worker_token))
               if not v]
        if not self.core_url():
            out.append("WORKER_API_BIND (Tailscale-адрес сервера) или GPU_CORE_URL")
        return out

    def configured(self) -> bool:
        return not self.missing()

    async def _sdk(self) -> Path:
        lib = self.dir / "pylib"
        if not (lib / "lightning_sdk").exists():
            lib.mkdir(parents=True, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(
                "python", "-m", "pip", "install", "-q", "--disable-pip-version-check", "--target", str(lib),
                "lightning-sdk", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=900)
            if proc.returncode != 0:
                raise RuntimeError("не установился lightning-sdk: " + out.decode(errors="replace")[-300:])
        return lib

    async def _helper(self, args: dict[str, Any], timeout: float = 900) -> tuple[int, str]:
        from .cli_agents import clean_env
        try:
            lib = await self._sdk()
        except Exception as e:  # noqa: BLE001
            return 1, str(e)
        env = {**clean_env(), "PYTHONPATH": str(lib), "LIGHTNING_API_KEY": self.s.lightning_api_key,
               "LIGHTNING_USER_ID": self.s.lightning_user_id}
        proc = await asyncio.create_subprocess_exec("python", "-c", LIGHTNING_HELPER, json.dumps(args), env=env,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            return -9, "Lightning не ответил"
        text = out.decode(errors="replace")
        for secret in (self.s.lightning_api_key, self.s.tailscale_authkey, self.s.worker_token):
            if secret:
                text = text.replace(secret, "***")
        return proc.returncode, text.strip()

    def _args(self, op: str, **kw: Any) -> dict[str, Any]:
        return {"op": op, "name": self.STUDIO, "teamspace": self.s.lightning_teamspace,
                "machine": self.s.lightning_machine or "T4", **kw}

    async def launch(self, branch: str = "") -> tuple[bool, str]:
        branch = branch or agent_branch()
        boot = self.dir / "kara_gpu.py"
        boot.parent.mkdir(parents=True, exist_ok=True)
        stop = ("python -c \"from lightning_sdk import Studio; Studio().stop()\"")
        cfg = {"core": self.core_url(), "token": self.s.worker_token, "authkey": self.s.tailscale_authkey,
               "idle": int(self.s.gpu_idle_exit_s), "agent_url": AGENT_URL.format(branch=branch),
               "name": "lightning-gpu", "host": "kara-lightning-gpu", "after": stop}
        boot.write_text(BOOT % {"cfg": json.dumps(cfg)}, encoding="utf-8")
        try:
            code, out = await self._helper(self._args("launch", boot=str(boot)))
        finally:
            boot.unlink(missing_ok=True)  # the token stays in the private Studio, not on disk here
        return code == 0 and "started" in out, out[-600:]

    async def status(self) -> str:
        code, out = await self._helper(self._args("status"), timeout=120)
        return out[-300:] if out else f"код {code}"

    async def stop(self) -> str:
        return (await self._helper(self._args("stop"), timeout=300))[1][-300:]


async def ffmpeg(*args: str, timeout: float = 1800) -> bool:
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-y", "-loglevel", "error", *args,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        return False
    return proc.returncode == 0


VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

GEN_PROMPT = (
    "Ты пишешь промпты для генератора картинок Stable Diffusion XL. По запросу владельца составь подробный "
    "промпт НА АНГЛИЙСКОМ (объект, композиция, стиль, свет, цвета, качество: 'highly detailed, sharp focus'), "
    "negative-промпт (что исключить: blurry, lowres, deformed, watermark, text — если текст не просили) и размер "
    "(1024x1024 квадрат, 1344x768 широкий, 768x1344 вертикальный). Количество вариантов — 2, если не сказано иначе "
    "(не больше 4). Ответь ТОЛЬКО JSON: "
    '{"prompt":"...","negative":"...","width":1024,"height":1024,"count":2,"title":"название по-русски"}')
MUSIC_PROMPT = (
    "Ты пишешь промпты для MusicGen. По запросу владельца опиши музыку НА АНГЛИЙСКОМ одной строкой: жанр, "
    "настроение, инструменты, темп (BPM). Длительность в секундах — из запроса, иначе 15 (не больше 30). "
    'Ответь ТОЛЬКО JSON: {"prompt":"...","seconds":15,"title":"название по-русски"}')


def parse_json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    return json.loads(m.group(0))


PROVIDER_REST_S = 6 * 3600  # a GPU place that did not start (quota, error) is not tried again for this long


class GpuRunner:
    def __init__(self, manager, tasks, hub, launcher: KaggleGPU | None, base: Path, extra: list | None = None):
        self.m, self.tasks, self.hub, self.k, self.base = manager, tasks, hub, launcher, Path(base)
        # in order: Kaggle first (30 free GPU hours a week), then Lightning AI (monthly free credits)
        self.launchers = [x for x in [launcher, *(extra or [])] if x is not None]

    def _name(self, launcher) -> str:
        return getattr(launcher, "name", "kaggle")

    def _title(self, launcher) -> str:
        return getattr(launcher, "title", "Kaggle")

    def handlers(self):
        return {kind: self.handle for kind in OPS}

    async def _ensure_worker(self, task: dict[str, Any]) -> None:
        if self.hub.online("gpu"):
            return
        ready = [x for x in self.launchers if x.configured()]
        if not ready:
            miss = ", ".join(self.k.missing()) if self.k else ""
            raise PermanentError(GPU_HELP + (f"\nНе хватает: {miss}." if miss else "") +
                                 "\nЗапасная видеокарта — Lightning AI: LIGHTNING_API_KEY и LIGHTNING_USER_ID.")
        db = self.tasks.db
        now = time.time()
        launched = float(db.get_setting("gpu_launched_at", 0) or 0)
        where = db.get_setting("gpu_launched_on") or "kaggle"
        if launched and now - launched <= BOOT_WAIT_S:
            title = next((self._title(x) for x in ready if self._name(x) == where), where)
            raise Deferred(f"🚀 жду, пока на {title} запустится видеокарта", now + 45)
        failures = []
        if launched:  # the last start did not come up in time: rest that place, try the next one
            x = next((x for x in self.launchers if self._name(x) == where), None)
            status = await x.status() if x else ""
            db.set_setting(f"gpu_rest:{where}", now)
            db.set_setting("gpu_launched_at", 0)
            failures.append(f"{where}: не вышла на связь за {BOOT_WAIT_S // 60} мин ({status[:150]})")
        from .kaggle_llm import QUOTA_MARGIN_H, quota_left_h
        for x in ready:
            name = self._name(x)
            if now - float(db.get_setting(f"gpu_rest:{name}", 0) or 0) < PROVIDER_REST_S:
                continue
            if name == "kaggle" and quota_left_h(db) < QUOTA_MARGIN_H:
                failures.append("kaggle: недельная квота (≈30 ч) израсходована, жду следующей недели")
                continue
            ok, out = await x.launch()
            if ok:
                db.set_setting("gpu_launched_at", time.time())
                db.set_setting("gpu_launched_on", name)
                self.tasks.note(task["id"], "gpu_start", f"запускаю видеокарту {self._title(x)}")
                raise Deferred(f"🚀 запускаю бесплатную видеокарту {self._title(x)} (обычно 3–8 минут)", now + 60)
            db.set_setting(f"gpu_rest:{name}", now)
            failures.append(f"{name}: {out[-200:]}")
        raise PermanentError("Ни одна бесплатная видеокарта сейчас не запустилась.\n" + "\n".join(failures) +
                             "\n\nKaggle: проверьте ключ, подтверждённый телефон и недельную квоту (30 ч). "
                             "Lightning AI: месячные кредиты. Повторю попытку на этом месте через "
                             f"{PROVIDER_REST_S // 3600} ч.")

    async def _job(self, task: dict[str, Any], payload: dict[str, Any], key: str,
                   files: list[Path]) -> dict[str, Any]:
        job_id = self.hub.enqueue(task["id"], "gpu", payload, key)
        for f in files:  # inputs are written before the first await, so no worker can lease the job without them
            if not (self.hub.job_dir(job_id) / "in" / f.name).exists():
                self.hub.put_input(job_id, f.name, f.read_bytes())
        job = self.hub.get(job_id)
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        if time.time() - job["created_at"] > JOB_TIMEOUT_S:
            self.hub.cancel_task_jobs(task["id"])
            raise PermanentError(f"задание на видеокарте не закончилось за {JOB_TIMEOUT_S // 3600} ч и снято")
        if job["status"] == "queued":
            await self._ensure_worker(task)
            raise Deferred(f"🎛 задание #{job_id} ждёт видеокарту: {job['progress'] or 'в очереди'}",
                           time.time() + CHECK_S)
        raise Deferred(f"🎛 видеокарта работает: {job['progress'] or 'начала'}", time.time() + CHECK_S)

    async def _params(self, task: dict[str, Any], op: str) -> dict[str, Any]:
        from . import critic
        system = GEN_PROMPT if op == "image" else MUSIC_PROMPT
        raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": system},
                                                     {"role": "user", "content": task["request"]}],
                                      competency="writing", sensitive=False, max_tokens=800)
        try:
            d = parse_json(raw)
        except (ValueError, json.JSONDecodeError):
            d = {"prompt": task["request"]}
        if not str(d.get("prompt") or "").strip():
            d["prompt"] = task["request"]
        return d

    async def handle(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid, op = task["id"], OPS[task["kind"]]
        cp = task.get("checkpoint") or {}
        files = [Path(p) for p in cp.get("files") or []]
        if op in ("upscale", "subs"):
            files = [f for f in files if f.exists()]
            if not files:
                raise PermanentError("Нет файла. Пришлите фото с подписью «увеличь» или видео/аудио с подписью "
                                     "«субтитры».")
        params = cp.get("params")
        if params is None:
            params = ({"prompt": task["request"]} if op == "video" else
                      await self._params(task, op) if op in ("image", "music") else {})
            self.tasks.update_checkpoint(tid, params=params)
        payload = {**params, "op": op, "inputs": [f.name for f in files]}
        job = await self._job(task, payload, f"gpu:{tid}", files)
        if job["status"] != "done":
            raise PermanentError(f"🎛 Видеокарта: {(job['error'] or 'задание не выполнено')[:1500]}")
        return await self._finish(task, op, params, job, files)

    async def _finish(self, task: dict[str, Any], op: str, params: dict[str, Any], job: dict[str, Any],
                      files: list[Path]) -> str:
        tid = task["id"]
        src = self.hub.job_dir(job["id"])
        out = self.base / f"{tid}-{op}"
        out.mkdir(parents=True, exist_ok=True)
        r = job["result"] or {}
        names = [n for n in r.get("outputs") or [] if (src / n).is_file()]
        if op == "video":
            names = [n for n in names if Path(n).suffix.lower() == ".mp4"]
        for n in names:
            shutil.copyfile(src / n, out / n)
        if not names:
            message = "видеокарта не вернула mp4-файл" if op == "video" else "видеокарта ничего не вернула"
            raise PermanentError(message)
        upd: dict[str, Any] = {}
        title = params.get("title") or ""
        if op == "video":
            video = out / names[0]
            upd["video"] = str(video)
            text = f"🎬 Видео готово: {video.name}"
        elif op == "image":
            upd["screenshot"] = str(out / names[0])
            text = (f"🎨 {title or 'Картинки'} готовы: {len(names)} шт., {r.get('size', ['?'])[0]}×"
                    f"{r.get('size', ['?', '?'])[1]} (SDXL на видеокарте Kaggle).\nПромпт: {params.get('prompt', '')[:400]}")
        elif op == "upscale":
            upd["screenshot"] = str(out / names[0])
            text = f"🔍 Увеличил в 4 раза: {', '.join(names)}. Оригиналы качества — в архиве."
        elif op == "music":
            mp3 = out / "music.mp3"
            if await ffmpeg("-i", str(out / names[0]), "-b:a", "192k", str(mp3)):
                upd["audio"] = str(mp3)
            text = (f"🎵 {title or 'Музыка'} готова: {r.get('seconds', '?')} с (MusicGen).\n"
                    f"Описание: {params.get('prompt', '')[:300]}\n"
                    "⚠️ Лицензия модели MusicGen — только некоммерческое использование.")
        else:
            txt = (out / "text.txt").read_text(encoding="utf-8") if (out / "text.txt").exists() else ""
            video = next((f for f in files if f.suffix.lower() in VIDEO_EXT), None)
            burned = None
            if video and (out / "subtitles.srt").exists():
                burned = out / f"{video.stem}-subs.mp4"
                srt = str(out / "subtitles.srt").replace("\\", "/").replace(":", "\\:")
                if await ffmpeg("-i", str(video), "-vf", f"subtitles='{srt}'", "-c:a", "copy", str(burned)):
                    upd["video"] = str(burned)
                else:
                    burned = None
            text = (f"📝 Субтитры готовы: язык {r.get('language', '?')}, {r.get('duration', '?')} с, "
                    f"фраз {r.get('segments', '?')}." + (" Видео с вшитыми субтитрами — ниже." if burned else "")
                    + f"\n\n{txt[:2500]}")
        from .projects import make_zip
        if op != "video":
            upd["zip"] = str(make_zip(out, self.base / f"{tid}-{op}.zip"))
        self.tasks.update_checkpoint(tid, **upd)
        return text
