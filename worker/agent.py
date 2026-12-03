"""Wayne worker: runs jobs from the Wayne core on this machine (the Azure Windows VM, or any Linux box).

Standard library only, so it runs on the embeddable Python that worker/install.ps1 downloads.
It polls the core's Worker API (app/worker_api.py) over Tailscale; it needs no open ports.

Capabilities (found automatically, sent with every heartbeat):
- shell      PowerShell (Windows) or sh: the owner's /win commands;
- unity      Unity Editor (Unity Hub's default folders, or UNITY_PATH): create a project from C# scripts and
             build a Windows player in batch mode; screenshot when a desktop session is available;
- blender    Blender (BLENDER_PATH or the default install): run a bpy script in background mode;
- photoshop  Adobe Photoshop if installed (PHOTOSHOP_PATH): run an ExtendScript .jsx;
- gimp       GIMP 3 (GIMP_PATH): run a Python-Fu script in batch mode (the free replacement for Photoshop).

Config (worker.env next to this file, or environment): CORE_URL, WORKER_TOKEN, WORKER_NAME, WORK_DIR.
Run:  python agent.py --env worker.env
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

WINDOWS = os.name == "nt"
POLL_S = 5
PROGRESS_S = 60
VERSION = "1"


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def read_env(path: str) -> None:
    p = Path(path)
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# --- finding the programs ---------------------------------------------------------------------------------
def _newest(patterns: list[str]) -> str:
    found = []
    for pat in patterns:
        found += glob.glob(pat)
    found = [f for f in found if os.path.isfile(f)]
    return sorted(found, key=lambda f: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", f)])[-1] if found else ""


def find_tools() -> dict[str, str]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")  # "install for me only"
    tools = {
        "unity": os.environ.get("UNITY_PATH") or _newest(
            [pf + r"\Unity\Hub\Editor\*\Editor\Unity.exe", pf + r"\Unity\Editor\Unity.exe",
             os.path.expanduser("~/Unity/Hub/Editor/*/Editor/Unity")]),
        "blender": os.environ.get("BLENDER_PATH") or _newest(
            [d + r"\Blender Foundation\Blender*\blender.exe" for d in (pf, local)]) or (shutil.which("blender") or ""),
        "photoshop": os.environ.get("PHOTOSHOP_PATH") or _newest([pf + r"\Adobe\Adobe Photoshop*\Photoshop.exe"]),
        "gimp": os.environ.get("GIMP_PATH") or _newest(
            [d + r"\GIMP*\bin\gimp-console-*.exe" for d in (pf, pf86, local)])
            or (shutil.which("gimp-console-3.0") or shutil.which("gimp-console") or ""),
    }
    return {k: v for k, v in tools.items() if v}


# --- talking to the core ----------------------------------------------------------------------------------
class Core:
    def __init__(self, url: str, token: str, name: str):
        self.url, self.token, self.name = url.rstrip("/"), token, name

    def _req(self, method: str, path: str, data: bytes | None, ctype: str, timeout: float = 60):
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, (json.loads(body) if body else None)

    def post(self, path: str, payload: dict, timeout: float = 60):
        payload = {"name": self.name, **payload}
        return self._req("POST", path, json.dumps(payload).encode(), "application/json", timeout)

    def upload(self, job_id: int, path: Path) -> bool:
        from urllib.parse import quote
        for _ in range(3):
            try:
                st, body = self._req("PUT", f"/worker/file/{job_id}/{quote(path.name)}?name={quote(self.name)}",
                                     path.read_bytes(), "application/octet-stream", timeout=1800)
                return bool(body and body.get("ok"))
            except (urllib.error.URLError, OSError) as e:
                log(f"upload {path.name} failed: {e}")
                time.sleep(10)
        return False


class Job:
    """A running job: progress pings keep the lease; if the core takes the job away, `stopped` is set."""

    def __init__(self, core: Core, job: dict):
        self.core, self.id, self.payload = core, job["id"], job.get("payload") or {}
        self.capability = job["capability"]
        self.stopped = threading.Event()
        self.text = "начал"
        self.proc: subprocess.Popen | None = None
        self._done = threading.Event()
        threading.Thread(target=self._pinger, daemon=True).start()

    def say(self, text: str) -> None:
        self.text = text
        log(f"job {self.id}: {text}")
        self._ping()

    def _ping(self) -> None:
        try:
            _, body = self.core.post("/worker/progress", {"job_id": self.id, "text": self.text})
            if body is not None and not body.get("ok"):
                log(f"job {self.id}: taken away by the core, stopping")
                self.stopped.set()
                if self.proc and self.proc.poll() is None:
                    self.proc.kill()
        except (urllib.error.URLError, OSError) as e:
            log(f"progress failed: {e}")

    def _pinger(self) -> None:
        while not self._done.wait(PROGRESS_S):
            self._ping()

    def finish(self) -> None:
        self._done.set()

    def run(self, args: list[str], *, cwd: Path, timeout: float, env: dict | None = None,
            log_file: Path | None = None) -> tuple[int, str]:
        """Run a program; returns (exit code, output). Killed on timeout or when the core stops the job."""
        cwd.mkdir(parents=True, exist_ok=True)
        out_path = log_file or cwd / f"job-{self.id}.out"
        with open(out_path, "wb") as out:
            self.proc = subprocess.Popen(args, cwd=str(cwd), stdout=out, stderr=subprocess.STDOUT,
                                         env={**os.environ, **(env or {})})
            try:
                code = self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                code = -9
        text = out_path.read_text(encoding="utf-8", errors="replace") if out_path.exists() else ""
        return code, text


# --- jobs -------------------------------------------------------------------------------------------------
def safe_rel(path: str, prefix: str = "") -> str | None:
    p = str(path).replace("\\", "/").lstrip("/")
    if ".." in p.split("/") or (prefix and not p.startswith(prefix)) or ":" in p:
        return None
    return p


def job_shell(job: Job, work: Path, tools: dict) -> dict:
    cmd = str(job.payload.get("cmd") or "")
    args = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd] if WINDOWS
            else ["sh", "-c", cmd])
    job.say("выполняю команду")
    code, out = job.run(args, cwd=work / "shell", timeout=float(job.payload.get("timeout") or 1800))
    return {"ok": True, "result": {"exit_code": code, "stdout": out[-8000:], "stderr": ""}}


WAYNE_BUILD_CS = r"""// Written by the Wayne worker. Builds the project from code-only games (no hand-made scenes).
using System.IO;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class WayneBuild
{
    static string MainScene()
    {
        const string path = "Assets/Scenes/Main.unity";
        if (!File.Exists(path))
        {
            Directory.CreateDirectory("Assets/Scenes");
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            EditorSceneManager.SaveScene(scene, path);
        }
        return path;
    }

    public static void BuildWebGL()
    {
        // no compression: the Wayne server opens the build from a plain local web server for its playtest
        PlayerSettings.WebGL.compressionFormat = WebGLCompressionFormat.Disabled;
        PlayerSettings.WebGL.decompressionFallback = false;
        var options = new BuildPlayerOptions
        {
            scenes = new[] { MainScene() },
            locationPathName = "Build/WebGL",
            target = BuildTarget.WebGL,
            options = BuildOptions.None,
        };
        var report = BuildPipeline.BuildPlayer(options);
        Debug.Log("WAYNE_BUILD_RESULT " + report.summary.result);
        EditorApplication.Exit(report.summary.result == BuildResult.Succeeded ? 0 : 1);
    }

    public static void BuildWindows()
    {
        var product = System.Environment.GetEnvironmentVariable("WAYNE_PRODUCT");
        if (!string.IsNullOrEmpty(product)) PlayerSettings.productName = product;
        var exe = System.Environment.GetEnvironmentVariable("WAYNE_EXE") ?? "Game";
        PlayerSettings.fullScreenMode = FullScreenMode.Windowed;
        PlayerSettings.defaultScreenWidth = 1280;
        PlayerSettings.defaultScreenHeight = 720;
        PlayerSettings.resizableWindow = true;
        var options = new BuildPlayerOptions
        {
            scenes = new[] { MainScene() },
            locationPathName = "Build/Windows/" + exe + ".exe",
            target = BuildTarget.StandaloneWindows64,
            options = BuildOptions.None,
        };
        var report = BuildPipeline.BuildPlayer(options);
        Debug.Log("WAYNE_BUILD_RESULT " + report.summary.result);
        EditorApplication.Exit(report.summary.result == BuildResult.Succeeded ? 0 : 1);
    }
}
"""

WAYNE_SHOT_CS = r"""// Written by the Wayne worker: `Game.exe -wayne-shot path.png` saves a screenshot after a few seconds and quits.
using System.Collections;
using UnityEngine;

public class WayneShot : MonoBehaviour
{
    string path;

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    static void Init()
    {
        var args = System.Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++)
            if (args[i] == "-wayne-shot")
            {
                var go = new GameObject("WayneShot");
                DontDestroyOnLoad(go);
                go.AddComponent<WayneShot>().path = args[i + 1];
            }
    }

    IEnumerator Start()
    {
        yield return new WaitForSeconds(5f);
        ScreenCapture.CaptureScreenshot(path);
        yield return new WaitForSeconds(2f);
        Application.Quit();
    }
}
"""

LICENSE_HINTS = ("No valid Unity Editor license", "License is not active", "no valid license",
                 "Unity license is invalid", "Failed to activate")


def unity_errors(log_text: str) -> list[str]:
    errs = []
    for line in log_text.splitlines():
        if re.search(r"error CS\d+", line) or "Scripts have compiler errors" in line \
                or re.search(r"\bBuild (Failed|completed with a result of 'Failed')", line):
            line = line.strip()
            if line not in errs:
                errs.append(line[:400])
    return errs[:40]


def job_unity(job: Job, work: Path, tools: dict) -> dict:
    unity = tools.get("unity")
    if not unity:
        return {"ok": True, "result": {"built": False, "fatal": True,
                                       "errors": ["Unity не установлена: поставьте Unity Hub и редактор Unity 6"]}}
    p = job.payload
    name = re.sub(r"[^A-Za-z0-9]+", "", str(p.get("project") or "")) or "WayneGame"
    proj = work / "unity" / name
    logs = work / "unity" / f"{name}-logs"
    logs.mkdir(parents=True, exist_ok=True)
    if not (proj / "ProjectSettings").exists():
        job.say("создаю проект Unity (первый раз 3–10 мин)")
        code, text = job.run([unity, "-batchmode", "-nographics", "-quit", "-createProject", str(proj),
                              "-logFile", str(logs / "create.log")], cwd=logs, timeout=1800,
                             log_file=logs / "create.out")
        text += (logs / "create.log").read_text(encoding="utf-8", errors="replace") if (logs / "create.log").exists() else ""
        if any(h.lower() in text.lower() for h in LICENSE_HINTS):
            return {"ok": True, "result": {"built": False, "fatal": True, "errors": [
                "у Unity нет активной лицензии: откройте Unity Hub на машине, войдите и активируйте Personal"]}}
        if not (proj / "ProjectSettings").exists():
            return {"ok": True, "result": {"built": False, "fatal": True, "log_tail": text[-4000:],
                                           "errors": [f"не удалось создать проект Unity (код {code})"]}}
    # write the game's scripts; remove the ones a previous round wrote and this one does not have
    manifest = proj / ".wayne_files.json"
    old = set(json.loads(manifest.read_text())) if manifest.exists() else set()
    new = set()
    for rel, code_text in (p.get("files") or {}).items():
        rel = safe_rel(rel, "Assets/")
        if not rel:
            continue
        dst = proj / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(code_text, encoding="utf-8")
        new.add(rel)
    import base64
    for rel, b64 in (p.get("assets") or {}).items():  # models (.fbx) and pictures (.png) made by Blender/GIMP
        rel = safe_rel(rel, "Assets/")
        if not rel:
            continue
        dst = proj / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(base64.b64decode(b64))
        new.add(rel)
    for rel in old - new:
        for f in (proj / rel, proj / (rel + ".meta")):
            if f.exists():
                f.unlink()
    manifest.write_text(json.dumps(sorted(new)))
    (proj / "Assets/Editor").mkdir(parents=True, exist_ok=True)
    (proj / "Assets/Editor/WayneBuild.cs").write_text(WAYNE_BUILD_CS, encoding="utf-8")
    (proj / "Assets/Scripts/Wayne").mkdir(parents=True, exist_ok=True)
    (proj / "Assets/Scripts/Wayne/WayneShot.cs").write_text(WAYNE_SHOT_CS, encoding="utf-8")

    build_dir = proj / "Build" / "Windows"
    shutil.rmtree(build_dir, ignore_errors=True)
    job.say("собираю игру в Unity (5–20 мин)")
    unity_log = logs / "build.log"
    code, _ = job.run([unity, "-batchmode", "-nographics", "-quit", "-projectPath", str(proj),
                       "-executeMethod", "WayneBuild.BuildWindows", "-logFile", str(unity_log)],
                      cwd=logs, timeout=3600, env={"WAYNE_PRODUCT": str(p.get("title") or name), "WAYNE_EXE": name},
                      log_file=logs / "build.out")
    text = unity_log.read_text(encoding="utf-8", errors="replace") if unity_log.exists() else ""
    exe = build_dir / f"{name}.exe"
    if job.stopped.is_set():
        return {"ok": False, "error": "задание остановлено ядром"}
    if any(h.lower() in text.lower() for h in LICENSE_HINTS):
        return {"ok": True, "result": {"built": False, "fatal": True, "errors": [
            "у Unity нет активной лицензии: откройте Unity Hub на машине, войдите и активируйте Personal"]}}
    if code != 0 or not exe.exists():
        errs = unity_errors(text) or [f"Unity завершилась с кодом {code}, exe не появился"]
        return {"ok": True, "result": {"built": False, "errors": errs, "log_tail": text[-6000:]}}

    files = []
    shot = work / "unity" / f"{name}-shot.png"
    shot.unlink(missing_ok=True)
    job.say("игра собрана, пробую снять скриншот")
    try:
        job.run([str(exe), "-screen-fullscreen", "0", "-screen-width", "1280", "-screen-height", "720",
                 "-wayne-shot", str(shot)], cwd=build_dir, timeout=45, log_file=logs / "shot.out")
    except OSError as e:
        log(f"screenshot run failed: {e}")
    job.say("упаковываю сборку")
    zpath = work / "unity" / "build.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in build_dir.rglob("*"):
            if f.is_file() and "_BurstDebugInformation_DoNotShip" not in str(f):
                z.write(f, f"{name}/{f.relative_to(build_dir)}")
        for rel in sorted(new):
            z.write(proj / rel, f"source/{rel}")
    files.append(zpath)
    # a WebGL copy too, if the module is installed: the server plays it in a browser (errors, FPS, screenshots)
    webgl_mod = Path(unity).parent / "Data" / "PlaybackEngines" / "WebGLSupport"
    if webgl_mod.exists() and not job.stopped.is_set():
        job.say("собираю веб-версию для проверки (WebGL, 5–30 мин)")
        wdir = proj / "Build" / "WebGL"
        shutil.rmtree(wdir, ignore_errors=True)
        wcode, _ = job.run([unity, "-batchmode", "-nographics", "-quit", "-projectPath", str(proj),
                            "-executeMethod", "WayneBuild.BuildWebGL", "-logFile", str(logs / "webgl.log")],
                           cwd=logs, timeout=3600, log_file=logs / "webgl.out")
        if wcode == 0 and (wdir / "index.html").exists():
            wz = work / "unity" / "webgl.zip"
            with zipfile.ZipFile(wz, "w", zipfile.ZIP_DEFLATED) as z:
                for f in wdir.rglob("*"):
                    if f.is_file():
                        z.write(f, str(f.relative_to(wdir)))
            files.append(wz)
    if shot.exists() and shot.stat().st_size > 0:
        final = work / "unity" / "shot.png"
        shutil.copyfile(shot, final)
        files.append(final)
    return {"ok": True, "result": {"built": True, "exe": f"{name}/{name}.exe", "errors": []}, "files": files}


def job_script(job: Job, work: Path, tools: dict) -> dict:
    """blender / photoshop / gimp: run the given script; files it writes into OUT_DIR come back."""
    app = job.capability
    exe = tools.get(app)
    if not exe:
        return {"ok": True, "result": {"done": False, "fatal": True, "errors": [f"{app} не установлен на машине"]}}
    d = work / app / f"job-{job.id}"
    out_dir = d / "out"
    shutil.rmtree(d, ignore_errors=True)
    out_dir.mkdir(parents=True)
    script = str(job.payload.get("script") or "")
    out_lit = str(out_dir).replace("\\", "/")
    script = script.replace("{OUT_DIR}", out_lit).replace("{DONE_FLAG}", str(d / "done.flag").replace("\\", "/"))
    timeout = float(job.payload.get("timeout") or 1800)
    env = {"OUT_DIR": str(out_dir)}
    job.say(f"запускаю {app}")
    if app == "blender":
        (d / "job.py").write_text(script, encoding="utf-8")
        code, text = job.run([exe, "-b", "--factory-startup", "-P", str(d / "job.py")], cwd=d, timeout=timeout,
                             env=env)
        failed = code != 0 or "Traceback (most recent call last)" in text
    elif app == "photoshop":
        (d / "job.jsx").write_text(script, encoding="utf-8")
        # Photoshop opens a .jsx given on the command line and keeps running afterwards, so wait for the
        # script's files to appear and settle, then close it.
        code, text = 0, ""
        proc = subprocess.Popen([exe, str(d / "job.jsx")], cwd=str(d))
        job.proc = proc
        deadline, last = time.time() + timeout, None
        while time.time() < deadline and not job.stopped.is_set():
            time.sleep(5)
            sizes = sorted((f.name, f.stat().st_size) for f in out_dir.rglob("*") if f.is_file())
            if sizes and sizes == last and (d / "done.flag").exists() or (sizes and sizes == last and proc.poll() is not None):
                break
            last = sizes
        if proc.poll() is None:
            proc.terminate()
        failed = not any(out_dir.iterdir())
    else:  # gimp
        (d / "job.py").write_text(script, encoding="utf-8")
        code, text = job.run([exe, "-i", "--quit", "--batch-interpreter=python-fu-eval", "-b",
                              f"exec(open(r'{d / 'job.py'}', encoding='utf-8').read())"],
                             cwd=d, timeout=timeout, env=env)
        failed = code != 0 or "Traceback (most recent call last)" in text
    outs = sorted(f for f in out_dir.rglob("*") if f.is_file())
    files = []
    if outs:
        zpath = d / "out.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in outs:
                z.write(f, str(f.relative_to(out_dir)))
        files.append(zpath)
        previews = [f for f in outs if f.suffix.lower() in (".png", ".jpg", ".jpeg")]
        if previews:
            prev = d / ("preview" + previews[0].suffix.lower())
            shutil.copyfile(previews[0], prev)
            files.append(prev)
    errs = [ln.strip()[:400] for ln in text.splitlines() if re.search(r"(Error|Exception|Traceback)", ln)][:20]
    return {"ok": True, "result": {"done": not failed and bool(outs), "outputs": [f.name for f in outs][:50],
                                   "errors": errs if failed or not outs else [], "log_tail": text[-5000:]},
            "files": files}


JOBS = {"shell": job_shell, "unity": job_unity, "blender": job_script, "photoshop": job_script, "gimp": job_script}


def run_job(core: Core, raw: dict, work: Path, tools: dict) -> None:
    job = Job(core, raw)
    try:
        try:
            out = JOBS[job.capability](job, work, tools)
        except Exception as e:  # noqa: BLE001 — report, keep the worker alive
            out = {"ok": False, "error": f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}"}
        for f in out.get("files") or []:
            job.say(f"отправляю {f.name} ({f.stat().st_size // 1024} КБ)")
            if not core.upload(job.id, f):
                log(f"job {job.id}: could not upload {f.name}")
        for _ in range(5):
            try:
                core.post("/worker/complete", {"job_id": job.id, "ok": out.get("ok", False),
                                               "result": out.get("result") or {}, "error": out.get("error") or ""})
                break
            except (urllib.error.URLError, OSError) as e:
                log(f"complete failed: {e}")
                time.sleep(15)
        log(f"job {job.id} finished: ok={out.get('ok')}")
    finally:
        job.finish()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=str(Path(__file__).with_name("worker.env")))
    ap.add_argument("--once", action="store_true", help="exit after one job (tests)")
    args = ap.parse_args()
    read_env(args.env)
    url, token = os.environ.get("CORE_URL", ""), os.environ.get("WORKER_TOKEN", "")
    if not url or not token:
        log("CORE_URL и WORKER_TOKEN обязательны (worker.env)")
        return 2
    name = os.environ.get("WORKER_NAME") or platform.node() or "worker"
    work = Path(os.environ.get("WORK_DIR") or (Path.home() / "wayne-work"))
    tools = find_tools()
    caps = ["shell", *[c for c in ("unity", "blender", "photoshop", "gimp") if c in tools]]
    info = {"os": platform.platform(), "version": VERSION, "tools": {k: os.path.basename(v) for k, v in tools.items()}}
    core = Core(url, token, name)
    log(f"worker {name}: {', '.join(caps)} → {url}")
    while True:
        try:
            status, job = core.post("/worker/lease", {"capabilities": caps, "info": info})
            if status == 200 and job:
                log(f"job {job['id']} ({job['capability']})")
                run_job(core, job, work, tools)
                if args.once:
                    return 0
                continue
        except urllib.error.HTTPError as e:
            log(f"core answered {e.code}" + (" — wrong WORKER_TOKEN?" if e.code == 401 else ""))
            time.sleep(60 if e.code == 401 else POLL_S)
            continue
        except (urllib.error.URLError, OSError) as e:
            log(f"core unreachable: {e}")
            time.sleep(30)
            continue
        time.sleep(POLL_S)


if __name__ == "__main__":
    sys.exit(main())
