"""KARA worker: runs jobs from the KARA core on this machine (the Azure Windows VM, or any Linux box).

Standard library only, so it runs on the embeddable Python that worker/install.ps1 downloads.
It polls the core's Worker API (app/worker_api.py) over Tailscale; it needs no open ports.

Capabilities (found automatically, sent with every heartbeat):
- shell      PowerShell (Windows) or sh: the owner's /win commands;
- unity      Unity Editor (Unity Hub's default folders, or UNITY_PATH): create a project from C# scripts and
             build a Windows player in batch mode; screenshot when a desktop session is available;
- blender    Blender (BLENDER_PATH or the default install): run a bpy script in background mode;
- photoshop  Adobe Photoshop if installed (PHOTOSHOP_PATH): run an ExtendScript .jsx;
- gimp       GIMP 3 (GIMP_PATH): run a Python-Fu script in batch mode (the free replacement for Photoshop).
- gpu        (`--gpu`, on a machine with an NVIDIA card: the Kaggle notebook that the core starts itself) image
             generation (SDXL), upscaling (Real-ESRGAN), subtitles (Whisper), music (MusicGen).
- desktop    (`--desktop`, a second copy started at logon in the visible Windows session) computer use:
             screenshot of the screen, mouse clicks, typing, keys. The core's vision model decides each step.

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
VERSION = "6"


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
        self.hint_core = ""   # X-Bruce-Core: where the core says it lives now
        self.hint_agent = ""  # X-Bruce-Agent: the agent version the core ships

    def _req(self, method: str, path: str, data: bytes | None, ctype: str, timeout: float = 60):
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            self.hint_core = (r.headers.get("X-Bruce-Core") or "").rstrip("/")
            self.hint_agent = r.headers.get("X-Bruce-Agent") or ""
            body = r.read()
            return r.status, (json.loads(body) if body else None)

    def fetch_agent(self) -> bytes:
        req = urllib.request.Request(self.url + "/worker/agent", headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()

    def post(self, path: str, payload: dict, timeout: float = 60):
        payload = {"name": self.name, **payload}
        return self._req("POST", path, json.dumps(payload).encode(), "application/json", timeout)

    def download(self, job_id: int, name: str, dest: Path) -> Path:
        from urllib.parse import quote
        req = urllib.request.Request(f"{self.url}/worker/input/{job_id}/{quote(name)}?name={quote(self.name)}",
                                     headers={"Authorization": f"Bearer {self.token}"})
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=1800) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        return dest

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


WAYNE_BUILD_CS = r"""// Written by the KARA worker. Builds the project from code-only games (no hand-made scenes).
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
        // no compression: the KARA server opens the build from a plain local web server for its playtest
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

    public static void CheckLicense()
    {
        Debug.Log("KARA_UNITY_LICENSE_PREFLIGHT_OK");
        EditorApplication.Exit(0);
    }
}
"""

WAYNE_SHOT_CS = r"""// Written by the KARA worker.
// `Game.exe -wayne-shot path.png` saves a screenshot after a few seconds and quits.
// `Game.exe -wayne-demo -wayne-record DIR -wayne-seconds 25` records gameplay for a trailer: game time runs at
// exactly 30 frames per second of video however slow the machine is (Time.captureFramerate), every frame with
// the interface goes to DIR as a JPEG; the game's own demo mode (-wayne-demo) plays by itself.
using System.Collections;
using System.IO;
using UnityEngine;

public class WayneShot : MonoBehaviour
{
    string path, recordDir;
    float seconds = 25f;

    static string Arg(string[] args, string name)
    {
        for (int i = 0; i < args.Length - 1; i++) if (args[i] == name) return args[i + 1];
        return null;
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    static void Init()
    {
        var args = System.Environment.GetCommandLineArgs();
        var shot = Arg(args, "-wayne-shot");
        var rec = Arg(args, "-wayne-record");
        if (shot == null && rec == null) return;
        var go = new GameObject("WayneShot");
        DontDestroyOnLoad(go);
        var w = go.AddComponent<WayneShot>();
        w.path = shot;
        w.recordDir = rec;
        float s;
        if (float.TryParse(Arg(args, "-wayne-seconds") ?? "", System.Globalization.NumberStyles.Float,
                           System.Globalization.CultureInfo.InvariantCulture, out s)) w.seconds = Mathf.Clamp(s, 3f, 120f);
    }

    IEnumerator Start()
    {
        if (recordDir != null)
        {
            Directory.CreateDirectory(recordDir);
            Time.captureFramerate = 30;
            int frames = Mathf.RoundToInt(seconds * 30f);
            for (int i = 0; i < 15; i++) yield return null;  // let the first frames settle
            for (int i = 0; i < frames; i++)
            {
                yield return new WaitForEndOfFrame();
                var tex = ScreenCapture.CaptureScreenshotAsTexture();
                File.WriteAllBytes(Path.Combine(recordDir, string.Format("f{0:D5}.jpg", i)), tex.EncodeToJPG(88));
                Destroy(tex);
            }
            File.WriteAllText(Path.Combine(recordDir, "done.txt"), frames.ToString());
            Application.Quit();
            yield break;
        }
        yield return new WaitForSeconds(5f);
        ScreenCapture.CaptureScreenshot(path);
        yield return new WaitForSeconds(2f);
        Application.Quit();
    }
}
"""

LICENSE_HINTS = ("No valid Unity Editor license", "no valid license", "License has expired",
                 "Personal activation required", "License is not active", "Unity license is invalid",
                 "Failed to activate")
LICENSE_PREFLIGHT_OK = "KARA_UNITY_LICENSE_PREFLIGHT_OK"
LICENSE_HELP = ("Откройте Unity Hub на машине, войдите и активируйте лицензию Unity Personal, "
                "затем повторите сборку.")


def unity_license_error(log_text: str) -> bool:
    low = log_text.lower()
    return any(hint.lower() in low for hint in LICENSE_HINTS)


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
        (logs / "create.log").unlink(missing_ok=True)
        code, text = job.run([unity, "-batchmode", "-nographics", "-quit", "-createProject", str(proj),
                              "-logFile", str(logs / "create.log")], cwd=logs, timeout=1800,
                             log_file=logs / "create.out")
        text += (logs / "create.log").read_text(encoding="utf-8", errors="replace") if (logs / "create.log").exists() else ""
        if unity_license_error(text):
            return {"ok": True, "result": {"built": False, "fatal": True, "errors": [
                f"у Unity нет активной лицензии. {LICENSE_HELP}"]}}
        if not (proj / "ProjectSettings").exists():
            return {"ok": True, "result": {"built": False, "fatal": True, "log_tail": text[-4000:],
                                           "errors": [f"не удалось создать проект Unity (код {code})"]}}

    manifest = proj / ".wayne_files.json"
    old = set(json.loads(manifest.read_text())) if manifest.exists() else set()
    (proj / "Assets/Editor").mkdir(parents=True, exist_ok=True)
    (proj / "Assets/Editor/WayneBuild.cs").write_text(WAYNE_BUILD_CS, encoding="utf-8")
    (proj / "Assets/Scripts/KARA").mkdir(parents=True, exist_ok=True)
    (proj / "Assets/Scripts/KARA/WayneShot.cs").write_text(WAYNE_SHOT_CS, encoding="utf-8")

    job.say("проверяю лицензию Unity перед сборкой")
    license_log = logs / "license-precheck.log"
    license_log.unlink(missing_ok=True)
    # Keep prior generated code out of the license probe so compile errors cannot mask the result.
    backed_up = {}
    for rel in old:
        if rel.lower().endswith(".cs"):
            for path in (proj / rel, proj / (rel + ".meta")):
                if path.is_file():
                    backed_up[path] = path.read_bytes()
                    path.unlink()
    try:
        code, output = job.run([unity, "-batchmode", "-nographics", "-quit", "-projectPath", str(proj),
                                "-executeMethod", "WayneBuild.CheckLicense", "-logFile", str(license_log)],
                               cwd=logs, timeout=180, log_file=logs / "license-precheck.out")
    finally:
        for path, data in backed_up.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    text = output
    if license_log.exists():
        text += license_log.read_text(encoding="utf-8", errors="replace")
    if job.stopped.is_set():
        return {"ok": False, "error": "задание остановлено ядром"}
    if unity_license_error(text):
        return {"ok": True, "result": {"built": False, "fatal": True, "errors": [
            f"у Unity нет активной лицензии. {LICENSE_HELP}"]}}
    if code != 0 or LICENSE_PREFLIGHT_OK not in text:
        return {"ok": True, "result": {"built": False, "fatal": True, "log_tail": text[-4000:],
                                       "errors": [f"не удалось подтвердить активную лицензию Unity по логу "
                                                  f"предпроверки (код {code}). {LICENSE_HELP}"]}}

    # Write the game's scripts only after the clean editor project confirmed its license.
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

    build_dir = proj / "Build" / "Windows"
    shutil.rmtree(build_dir, ignore_errors=True)
    job.say("собираю игру в Unity (5–20 мин)")
    unity_log = logs / "build.log"
    unity_log.unlink(missing_ok=True)
    code, _ = job.run([unity, "-batchmode", "-nographics", "-quit", "-projectPath", str(proj),
                       "-executeMethod", "WayneBuild.BuildWindows", "-logFile", str(unity_log)],
                      cwd=logs, timeout=3600, env={"WAYNE_PRODUCT": str(p.get("title") or name), "WAYNE_EXE": name},
                      log_file=logs / "build.out")
    text = unity_log.read_text(encoding="utf-8", errors="replace") if unity_log.exists() else ""
    exe = build_dir / f"{name}.exe"
    if job.stopped.is_set():
        return {"ok": False, "error": "задание остановлено ядром"}
    if unity_license_error(text):
        return {"ok": True, "result": {"built": False, "fatal": True, "errors": [
            f"у Unity нет активной лицензии. {LICENSE_HELP}"]}}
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
    in_dir = d / "in"  # ready-made files from the core (Poly Haven HDRI and textures for Blender)
    in_dir.mkdir()
    for name in (job.payload.get("inputs") or [])[:12]:
        job.say(f"получаю {name}")
        job.core.download(job.id, name, in_dir / name)
    script = str(job.payload.get("script") or "")
    out_lit = str(out_dir).replace("\\", "/")
    script = script.replace("{OUT_DIR}", out_lit).replace("{DONE_FLAG}", str(d / "done.flag").replace("\\", "/"))
    timeout = float(job.payload.get("timeout") or 1800)
    env = {"OUT_DIR": str(out_dir), "IN_DIR": str(in_dir)}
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


# --- desktop (computer use) --------------------------------------------------------------------------------
class DesktopError(RuntimeError):
    pass


def png_bytes(w: int, h: int, bgra: bytes) -> bytes:
    """Encode a top-down BGRA screen buffer as an RGB PNG (stdlib only)."""
    import struct
    import zlib
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    stride = w * 3
    raw = b"".join(b"\x00" + bytes(rgb[y * stride:(y + 1) * stride]) for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


VK = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E,
      "del": 0x2E, "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D, "ctrl": 0x11, "control": 0x11, "shift": 0x10,
      "alt": 0x12, "win": 0x5B, "windows": 0x5B, "menu": 0x5D, "printscreen": 0x2C,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}


def key_codes(combo: str) -> list[int]:
    """'ctrl+shift+s' → virtual-key codes, pressed in order and released in reverse."""
    out = []
    for part in str(combo).lower().replace(" ", "").split("+"):
        if part in VK:
            out.append(VK[part])
        elif len(part) == 1 and (part.isalnum()):
            out.append(ord(part.upper()))
        else:
            raise DesktopError(f"неизвестная клавиша: {part}")
    if not out:
        raise DesktopError("пустое сочетание клавиш")
    return out


class WinDesktop:
    """Screen, mouse and keyboard of the visible Windows session through user32/gdi32 (ctypes)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as wt
        self.c = ctypes
        self.user32, self.gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, so clicks land where the model saw
        except Exception:  # noqa: BLE001
            self.user32.SetProcessDPIAware()
        vp = ctypes.c_void_p
        for name, args, res in (("GetDC", [vp], vp), ("ReleaseDC", [vp, vp], ctypes.c_int)):
            f = getattr(self.user32, name)
            f.argtypes, f.restype = args, res
        for name, args, res in (
                ("CreateCompatibleDC", [vp], vp), ("CreateCompatibleBitmap", [vp, ctypes.c_int, ctypes.c_int], vp),
                ("SelectObject", [vp, vp], vp), ("DeleteObject", [vp], wt.BOOL), ("DeleteDC", [vp], wt.BOOL),
                ("BitBlt", [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp, ctypes.c_int,
                            ctypes.c_int, wt.DWORD], wt.BOOL),
                ("GetDIBits", [vp, vp, wt.UINT, wt.UINT, vp, vp, wt.UINT], ctypes.c_int)):
            f = getattr(self.gdi32, name)
            f.argtypes, f.restype = args, res

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                        ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                        ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]

        class U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("u", U)]
        self.MOUSEINPUT, self.KEYBDINPUT, self.INPUT = MOUSEINPUT, KEYBDINPUT, INPUT

    def size(self) -> tuple[int, int]:
        return self.user32.GetSystemMetrics(0), self.user32.GetSystemMetrics(1)

    def screenshot(self, path: Path) -> tuple[int, int]:
        c = self.c
        w, h = self.size()
        hdc = self.user32.GetDC(None)
        if not hdc:
            raise DesktopError("нет доступа к экрану")
        mdc = self.gdi32.CreateCompatibleDC(hdc)
        bmp = self.gdi32.CreateCompatibleBitmap(hdc, w, h)
        try:
            self.gdi32.SelectObject(mdc, bmp)
            ok = self.gdi32.BitBlt(mdc, 0, 0, w, h, hdc, 0, 0, 0x00CC0020 | 0x40000000)  # SRCCOPY|CAPTUREBLT
            header = (c.c_uint32 * 11)(40, w & 0xFFFFFFFF, (-h) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0, 0)
            buf = c.create_string_buffer(w * h * 4)
            lines = self.gdi32.GetDIBits(mdc, bmp, 0, h, buf, header, 0)
        finally:
            self.gdi32.DeleteObject(bmp)
            self.gdi32.DeleteDC(mdc)
            self.user32.ReleaseDC(None, hdc)
        raw = buf.raw
        if not ok or lines != h or not any(raw[i] for i in range(0, len(raw), 4093)):
            raise DesktopError("экран недоступен: Windows заблокирована или сеанс RDP отключён. Перезапустите "
                               "машину (/vm stop, затем задача включит её сама) или выйдите из RDP ярлыком "
                               "«KARA: отключиться, не закрывая экран»")
        path.write_bytes(png_bytes(w, h, raw))
        return w, h

    def _send(self, *inputs) -> None:
        arr = (self.INPUT * len(inputs))(*inputs)
        self.user32.SendInput(len(inputs), arr, self.c.sizeof(self.INPUT))

    def _mouse(self, flags: int, data: int = 0):
        i = self.INPUT(type=0)
        i.u.mi = self.MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
        return i

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0):
        i = self.INPUT(type=1)
        i.u.ki = self.KEYBDINPUT(vk, scan, flags, 0, 0)
        return i

    def move(self, x: int, y: int) -> None:
        self.user32.SetCursorPos(int(x), int(y))

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        down, up = {"left": (2, 4), "right": (8, 0x10), "middle": (0x20, 0x40)}.get(button, (2, 4))
        self.move(x, y)
        time.sleep(0.05)
        for _ in range(max(1, min(3, count))):
            self._send(self._mouse(down), self._mouse(up))
            time.sleep(0.08)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.move(x1, y1)
        self._send(self._mouse(2))
        for k in range(1, 11):
            self.move(x1 + (x2 - x1) * k // 10, y1 + (y2 - y1) * k // 10)
            time.sleep(0.03)
        self._send(self._mouse(4))

    def scroll(self, x: int, y: int, amount: int) -> None:
        self.move(x, y)
        self._send(self._mouse(0x0800, int(amount) * 120))  # positive: up

    def keys(self, combo: str) -> None:
        codes = key_codes(combo)
        self._send(*[self._key(vk) for vk in codes], *[self._key(vk, flags=2) for vk in reversed(codes)])

    def type(self, text: str) -> None:
        for ch in str(text):
            if ch == "\n":
                self.keys("enter")
                continue
            units = ch.encode("utf-16-le")
            for k in range(0, len(units), 2):
                code = int.from_bytes(units[k:k + 2], "little")
                self._send(self._key(scan=code, flags=4), self._key(scan=code, flags=4 | 2))
            time.sleep(0.01)


DESKTOP = None  # WinDesktop on Windows; tests put a fake here


def do_action(d, a: dict) -> str:
    kind = a.get("action")
    num = lambda k: int(float(a.get(k) or 0))  # noqa: E731
    if kind == "click":
        d.click(num("x"), num("y"), str(a.get("button") or "left"), int(a.get("count") or 1))
    elif kind == "double_click":
        d.click(num("x"), num("y"), "left", 2)
    elif kind == "right_click":
        d.click(num("x"), num("y"), "right", 1)
    elif kind == "move":
        d.move(num("x"), num("y"))
    elif kind == "drag":
        d.drag(num("x"), num("y"), num("x2"), num("y2"))
    elif kind == "scroll":
        d.scroll(num("x"), num("y"), int(a.get("amount") or -3))
    elif kind == "type":
        d.type(str(a.get("text") or "")[:5000])
    elif kind == "key":
        d.keys(str(a.get("keys") or ""))
    elif kind == "wait":
        time.sleep(max(0.0, min(15.0, float(a.get("seconds") or 1))))
    elif kind == "run":
        target = str(a.get("target") or "")
        if not target:
            raise DesktopError("run: не указано, что запустить")
        subprocess.Popen(["cmd", "/c", "start", "", target] if WINDOWS else [target])
    else:
        raise DesktopError(f"неизвестное действие: {kind}")
    return kind


def record_game(job: Job, work: Path) -> dict:
    """Gameplay video for a trailer: runs a Unity game KARA built on this machine in the visible session (the
    background worker has no screen) and sends the frames back; the server encodes them."""
    name = re.sub(r"[^A-Za-z0-9]+", "", str(job.payload.get("project") or ""))
    exe = work / "unity" / name / "Build" / "Windows" / f"{name}.exe"
    if not name or not exe.exists():
        return {"ok": True, "result": {"recorded": False, "fatal": True,
                                       "errors": [f"сборки игры {name or '?'} нет на машине — соберите её снова"]}}
    seconds = min(120.0, max(3.0, float(job.payload.get("seconds") or 25)))
    rec = work / "record" / f"job-{job.id}"
    shutil.rmtree(rec, ignore_errors=True)
    rec.mkdir(parents=True)
    job.say(f"записываю геймплей {seconds:.0f} с (на слабой машине идёт медленнее)")
    code, out = job.run([str(exe), "-screen-fullscreen", "0", "-screen-width", "1280", "-screen-height", "720",
                         "-wayne-demo", "-wayne-record", str(rec / "frames"), "-wayne-seconds", str(seconds)],
                        cwd=rec, timeout=seconds * 40 + 180, log_file=rec / "game.out")
    frames = sorted((rec / "frames").glob("f*.jpg"))
    if len(frames) < 30:
        return {"ok": True, "result": {"recorded": False, "errors": [
            f"игра записала {len(frames)} кадров (код {code}); старая сборка без записи — пересоберите игру"]}}
    job.say(f"кадров {len(frames)}, упаковываю")
    z = rec / "frames.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:  # JPEGs do not compress further
        for f in frames:
            zf.write(f, f.name)
    return {"ok": True, "files": [z], "result": {"recorded": True, "frames": len(frames), "fps": 30,
                                                 "complete": (rec / "frames" / "done.txt").exists()}}


def job_desktop(job: Job, work: Path, tools: dict) -> dict:
    global DESKTOP
    if job.payload.get("op") == "record":
        return record_game(job, work)
    if DESKTOP is None:
        if not WINDOWS:
            return {"ok": False, "error": "управление экраном есть только на Windows"}
        DESKTOP = WinDesktop()
    d = DESKTOP
    actions = list(job.payload.get("actions") or [])[:20]
    done, errors = [], []
    job.say(f"действия: {len(actions)}")
    for a in actions:
        if job.stopped.is_set():
            break
        try:
            done.append(do_action(d, a))
        except Exception as e:  # noqa: BLE001 — tell the model, it decides what next
            errors.append(f"{a.get('action')}: {e}")
            break
        time.sleep(0.4)
    time.sleep(float(job.payload.get("settle") or 1.0))
    out = work / "desktop" / f"shot-{job.id}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        w, h = d.screenshot(out)
    except DesktopError as e:
        return {"ok": False, "error": str(e), "result": {"fatal": True, "done": done, "errors": errors}}
    final = out.with_name("shot.png")
    shutil.copyfile(out, final)
    return {"ok": True, "files": [final], "result": {"w": w, "h": h, "done": done, "errors": errors}}


# --- gpu (Kaggle notebook or any NVIDIA machine) ------------------------------------------------------------
GPU_MODELS: dict = {}  # loaded once per session: the first job pays for the download
SDXL = "stabilityai/stable-diffusion-xl-base-1.0"
SDXL_VAE = "madebyollin/sdxl-vae-fp16-fix"
ESRGAN_URL = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"
WHISPER = "large-v3"
MUSICGEN = "facebook/musicgen-medium"


def _gpu_image(job: Job, out: Path, p: dict) -> dict:
    import torch
    if "sdxl" not in GPU_MODELS:
        from diffusers import AutoencoderKL, StableDiffusionXLPipeline
        job.say("загружаю SDXL (первый раз несколько минут)")
        vae = AutoencoderKL.from_pretrained(SDXL_VAE, torch_dtype=torch.float16)
        GPU_MODELS["sdxl"] = StableDiffusionXLPipeline.from_pretrained(
            SDXL, vae=vae, torch_dtype=torch.float16, variant="fp16", use_safetensors=True).to("cuda")
    pipe = GPU_MODELS["sdxl"]
    w = max(512, min(1536, int(p.get("width") or 1024)) // 64 * 64)
    h = max(512, min(1536, int(p.get("height") or 1024)) // 64 * 64)
    files = []
    for i in range(max(1, min(4, int(p.get("count") or 2)))):
        job.say(f"рисую {i + 1}")
        g = torch.Generator("cuda").manual_seed(int(p.get("seed") or time.time()) + i)
        img = pipe(prompt=str(p.get("prompt") or ""), negative_prompt=str(p.get("negative") or ""), width=w,
                   height=h, num_inference_steps=int(p.get("steps") or 30), guidance_scale=6.5, generator=g).images[0]
        f = out / f"image-{i + 1}.png"
        img.save(f)
        files.append(f)
    return {"files": files, "result": {"outputs": [f.name for f in files], "size": [w, h]}}


def _upscale_array(model, arr, tile: int = 512, pad: int = 16):
    """Run a 4x model over an HxWx3 float array in tiles (a T4 cannot take a whole big photo at once)."""
    import numpy as np
    import torch
    h, w, _ = arr.shape
    s = 4
    out = np.zeros((h * s, w * s, 3), dtype=np.float32)
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            y0, x0, y1, x1 = max(0, y - pad), max(0, x - pad), min(h, y + tile + pad), min(w, x + tile + pad)
            t = torch.from_numpy(arr[y0:y1, x0:x1].transpose(2, 0, 1)).unsqueeze(0).cuda().half()
            with torch.no_grad():
                r = model(t).float().clamp(0, 1)[0].cpu().numpy().transpose(1, 2, 0)
            ty, tx = (y - y0) * s, (x - x0) * s
            th, tw = (min(h, y + tile) - y) * s, (min(w, x + tile) - x) * s
            out[y * s:y * s + th, x * s:x * s + tw] = r[ty:ty + th, tx:tx + tw]
    return out


def _gpu_upscale(job: Job, out: Path, p: dict, inputs: list[Path]) -> dict:
    import numpy as np
    from PIL import Image
    if "esrgan" not in GPU_MODELS:
        from spandrel import ModelLoader
        weights = out.parent / "RealESRGAN_x4plus.pth"
        if not weights.exists():
            job.say("скачиваю Real-ESRGAN")
            urllib.request.urlretrieve(ESRGAN_URL, weights)
        GPU_MODELS["esrgan"] = ModelLoader().load_from_file(str(weights)).model.cuda().half().eval()
    files = []
    for src in inputs:
        job.say(f"увеличиваю {src.name}")
        im = Image.open(src).convert("RGB")
        if im.width * im.height > 2_500_000:  # the 4x result must stay a sane size
            k = (2_500_000 / (im.width * im.height)) ** 0.5
            im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
        arr = np.asarray(im, dtype=np.float32) / 255.0
        big = _upscale_array(GPU_MODELS["esrgan"], arr)
        f = out / f"{src.stem}-x4.png"
        Image.fromarray((big * 255).round().astype("uint8")).save(f)
        files.append(f)
    return {"files": files, "result": {"outputs": [f.name for f in files]}}


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _gpu_subs(job: Job, out: Path, p: dict, inputs: list[Path]) -> dict:
    if "whisper" not in GPU_MODELS:
        from faster_whisper import WhisperModel
        job.say("загружаю Whisper")
        GPU_MODELS["whisper"] = WhisperModel(WHISPER, device="cuda", compute_type="float16")
    job.say("распознаю речь")
    segs, info = GPU_MODELS["whisper"].transcribe(str(inputs[0]), language=p.get("language") or None,
                                                  vad_filter=True, beam_size=5, word_timestamps=True)
    lines, text, words = [], [], []
    for i, sg in enumerate(segs, 1):
        words += [{"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3)} for w in sg.words or []]
        lines.append(f"{i}\n{_srt_time(sg.start)} --> {_srt_time(sg.end)}\n{sg.text.strip()}\n")
        text.append(sg.text.strip())
        if i % 50 == 0:
            job.say(f"распознано {_srt_time(sg.end)[:8]}")
    srt, txt, wj = out / "subtitles.srt", out / "text.txt", out / "words.json"
    srt.write_text("\n".join(lines), encoding="utf-8")
    txt.write_text(" ".join(text), encoding="utf-8")
    wj.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    return {"files": [srt, txt, wj], "result": {"outputs": [srt.name, txt.name], "language": info.language,
                                            "duration": round(info.duration, 1), "segments": len(lines)}}


def _gpu_music(job: Job, out: Path, p: dict) -> dict:
    import scipy.io.wavfile
    if "musicgen" not in GPU_MODELS:
        from transformers import AutoProcessor, MusicgenForConditionalGeneration
        job.say("загружаю MusicGen")
        GPU_MODELS["musicgen"] = (AutoProcessor.from_pretrained(MUSICGEN),
                                  MusicgenForConditionalGeneration.from_pretrained(MUSICGEN).to("cuda"))
    proc, model = GPU_MODELS["musicgen"]
    seconds = max(3, min(30, int(p.get("seconds") or 15)))
    job.say(f"сочиняю {seconds} с")
    inputs = proc(text=[str(p.get("prompt") or "")], padding=True, return_tensors="pt").to("cuda")
    audio = model.generate(**inputs, max_new_tokens=int(seconds * 50), do_sample=True, guidance_scale=3.0)
    rate = model.config.audio_encoder.sampling_rate
    f = out / "music.wav"
    scipy.io.wavfile.write(f, rate, audio[0, 0].float().cpu().numpy())
    return {"files": [f], "result": {"outputs": [f.name], "seconds": seconds}}


def _gpu_python(job: Job, out: Path, p: dict) -> dict:
    """A coding agent's Python on the GPU (app/agent_tools.py, tool gpu_python): files in ./out come back."""
    import subprocess
    import sys
    run_dir = out / "run"
    (run_dir / "out").mkdir(parents=True, exist_ok=True)
    (run_dir / "main.py").write_text(str(p.get("code") or ""), encoding="utf-8")
    timeout = max(10, min(int(p.get("timeout") or 1800), 3 * 3600))
    job.say("выполняю Python агента")
    try:
        r = subprocess.run([sys.executable, "main.py"], cwd=run_dir, capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        code, so, se = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        code, so, se = -9, e.stdout or b"", (e.stderr or b"") + f"\n(остановлено: дольше {timeout} с)".encode()
    files = [f for f in sorted((run_dir / "out").iterdir()) if f.is_file()][:20]
    return {"files": files, "result": {"exit_code": code, "stdout": so.decode("utf-8", "replace")[-20000:],
                                       "stderr": se.decode("utf-8", "replace")[-8000:],
                                       "outputs": [f.name for f in files]}}


# --- a big local model on the Kaggle GPU (op "llm"): Ollama + Qwen 3.5 35B-A3B (app/kaggle_llm.py) ---------------
OLLAMA = "http://127.0.0.1:11434"
LLM = {"state": "", "model": "", "lock": threading.Lock()}
SHUTDOWN = threading.Event()  # op "shutdown": KARA switches the GPU off so the weekly quota is not spent


def _ollama_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    env.update(OLLAMA_HOST="127.0.0.1:11434", OLLAMA_KEEP_ALIVE="-1", OLLAMA_MODELS=os.environ.get(
        "OLLAMA_MODELS", "/tmp/ollama-models"), OLLAMA_CONTEXT_LENGTH=os.environ.get("KARA_LLM_CTX", "8192"))
    return env


def _ollama(path: str, body: dict | None = None, timeout: float = 600) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost, not through Tailscale
    req = urllib.request.Request(OLLAMA + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


OLLAMA_URL = "https://github.com/ollama/ollama/releases/latest/download/ollama-linux-amd64.tar.zst"
OLLAMA_DIR = Path("/tmp/ollama")


def _install_ollama(say=log) -> str:
    """Unpack the official Ollama release into /tmp: no apt, no systemd, nothing changed in the system (the
    official install script killed the Kaggle notebook, 05.12.2026)."""
    exe = shutil.which("ollama") or str(OLLAMA_DIR / "bin" / "ollama")
    if Path(exe).exists():
        return exe
    import tarfile
    LLM["state"] = "скачиваю ollama"
    say(LLM["state"])
    try:
        import zstandard
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "zstandard"], env=_ollama_env(),
                       capture_output=True, timeout=600)
        import zstandard
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    OLLAMA_DIR.mkdir(parents=True, exist_ok=True)
    with opener.open(OLLAMA_URL, timeout=600) as r:
        with zstandard.ZstdDecompressor().stream_reader(r) as z, tarfile.open(fileobj=z, mode="r|") as tar:
            for m in tar:
                if m.name.startswith("/") or ".." in Path(m.name).parts:
                    continue
                tar.extract(m, OLLAMA_DIR)
    exe = str(OLLAMA_DIR / "bin" / "ollama")
    if not Path(exe).exists():
        raise RuntimeError("в архиве ollama нет bin/ollama")
    return exe


def ensure_llm(model: str, say=log) -> None:
    """Install Ollama, start it, download the model and load it into video memory (once per notebook run)."""
    with LLM["lock"]:
        if LLM["state"].startswith("ready") and LLM["model"] == model:
            return
        LLM["model"] = model
        try:
            env = _ollama_env()
            exe = _install_ollama(say)
            try:
                _ollama("/api/version", timeout=5)
            except OSError:
                subprocess.Popen([exe, "serve"], env=env, stdout=open("/tmp/ollama.log", "w"),
                                 stderr=subprocess.STDOUT)
                for _ in range(60):
                    time.sleep(1)
                    try:
                        _ollama("/api/version", timeout=5)
                        break
                    except OSError:
                        pass
            LLM["state"] = f"скачиваю {model}"
            say(LLM["state"])
            r = subprocess.run([exe, "pull", model], env=env, capture_output=True, timeout=3600)
            if r.returncode != 0:
                raise RuntimeError("модель не скачалась: " + r.stderr.decode("utf-8", "replace")[-500:])
            LLM["state"] = "загружаю в видеопамять"
            say(LLM["state"])
            _ollama("/api/generate", {"model": model, "prompt": "", "keep_alive": -1}, timeout=1200)
            LLM["state"] = f"ready:{model}"
            say(f"модель {model} готова")
        except Exception as e:  # noqa: BLE001 — reported in the heartbeat and in the job's error
            LLM["state"] = f"error: {str(e)[:200]}"
            raise


def warm_llm(model: str) -> None:
    threading.Thread(target=lambda: _quiet(ensure_llm, model), daemon=True).start()


def _quiet(fn, *a) -> None:
    try:
        fn(*a)
    except Exception as e:  # noqa: BLE001
        log(f"llm: {e}")


def _gpu_llm(job: Job, out: Path, p: dict) -> dict:
    model = str(p.get("model") or os.environ.get("KARA_LLM") or "qwen3.5:35b-a3b")
    ensure_llm(model, job.say)
    job.say("думаю")
    r = _ollama("/api/chat", {"model": model, "messages": p.get("messages") or [], "stream": False, "think": False,
                              "keep_alive": -1, "options": {"num_predict": int(p.get("max_tokens") or 1500)}},
                timeout=900)
    ct, dur = int(r.get("eval_count") or 0), float(r.get("eval_duration") or 0) / 1e9
    return {"files": [], "result": {"text": (r.get("message") or {}).get("content") or "", "model": model,
                                    "prompt_tokens": int(r.get("prompt_eval_count") or 0), "completion_tokens": ct,
                                    "tok_s": round(ct / dur, 1) if dur else 0}}


def job_gpu(job: Job, work: Path, tools: dict) -> dict:
    p = job.payload
    op = p.get("op")
    out = work / "gpu" / str(job.id)
    out.mkdir(parents=True, exist_ok=True)
    inputs = []
    for name in (p.get("inputs") or [])[:10]:
        job.say(f"получаю {name}")
        inputs.append(job.core.download(job.id, name, out / "in" / name))
    if op == "image":
        res = _gpu_image(job, out, p)
    elif op == "upscale":
        res = _gpu_upscale(job, out, p, inputs)
    elif op == "subs":
        res = _gpu_subs(job, out, p, inputs)
    elif op == "music":
        res = _gpu_music(job, out, p)
    elif op == "python":
        res = _gpu_python(job, out, p)
    elif op == "llm":
        res = _gpu_llm(job, out, p)
    elif op == "llm_warm":
        warm_llm(str(p.get("model") or "qwen3.5:35b-a3b"))
        res = {"result": {"started": True}}
    elif op == "shutdown":
        SHUTDOWN.set()
        res = {"result": {"stopping": True}}
    else:
        return {"ok": False, "error": f"неизвестная операция: {op}"}
    return {"ok": True, **res}


JOBS = {"gpu": job_gpu, "desktop": job_desktop, "shell": job_shell, "unity": job_unity, "blender": job_script, "photoshop": job_script, "gimp": job_script}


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


def on_battery() -> bool:
    """Windows: True when the laptop runs on battery (the worker then pauses, unless LAPTOP_ON_BATTERY=1)."""
    if not WINDOWS:
        return False
    import ctypes

    class Power(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_byte),
                    ("saver", ctypes.c_byte), ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    s = Power()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return False
    return s.ac == 0


def lower_priority() -> None:
    """The owner keeps using the laptop: the worker and everything it starts run below normal priority."""
    if WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
    else:
        try:
            os.nice(10)
        except OSError:
            pass


# --- following the core: a new address, a new version of this program -------------------------------------
def set_env_value(path: str, key: str, value: str) -> None:
    """Rewrite one KEY=value line of worker.env (added when missing); other lines stay as they are."""
    p = Path(path)
    lines = p.read_text(encoding="utf-8-sig").splitlines() if p.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key and not line.lstrip().startswith("#"):
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="ascii")
    os.replace(tmp, p)
    os.environ[key] = value


def reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=15) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def follow_core(core: Core, env_path: str) -> bool:
    """The core moved (X-Bruce-Core): switch to the new address once it answers there, and remember it."""
    new = core.hint_core
    if not new or new == core.url or not new.startswith(("http://", "https://")) or not reachable(new):
        return False
    log(f"core moved: {core.url} → {new}")
    core.url = new
    try:
        set_env_value(env_path, "CORE_URL", new)
    except OSError as e:
        log(f"could not save the new CORE_URL: {e}")
    return True


def newer(theirs: str, mine: str = VERSION) -> bool:
    return theirs.isdigit() and mine.isdigit() and int(theirs) > int(mine)


_update_failed_at = 0.0


def self_update(core: Core, me: Path | None = None) -> bool:
    """The core ships a newer agent (X-Bruce-Agent): download it, check it compiles and says that version,
    replace this file. True: replaced, the caller restarts. After a failure it waits an hour before trying again."""
    global _update_failed_at
    if not newer(core.hint_agent) or time.time() - _update_failed_at < 3600:
        return False
    me = me or Path(__file__).resolve()
    try:
        code = core.fetch_agent()
        text = code.decode("utf-8")
        compile(text, str(me), "exec")
        if f'VERSION = "{core.hint_agent}"' not in text:
            raise ValueError("the downloaded agent has another version")
    except (urllib.error.URLError, OSError, ValueError, SyntaxError, UnicodeDecodeError) as e:
        log(f"self-update to {core.hint_agent} failed: {e}")
        _update_failed_at = time.time()
        return False
    tmp = me.with_name(me.name + ".new")
    tmp.write_bytes(code)
    os.replace(tmp, me)
    log(f"updated to version {core.hint_agent}, restarting")
    return True


def restart() -> None:
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=str(Path(__file__).with_name("worker.env")))
    ap.add_argument("--once", action="store_true", help="exit after one job (tests)")
    ap.add_argument("--gpu", action="store_true", help="GPU jobs only (Kaggle notebook)")
    ap.add_argument("--idle-exit", type=float, default=0, help="exit after this many idle seconds (saves GPU quota)")
    ap.add_argument("--laptop", action="store_true",
                    help="the owner's own computer: used only with permission, low priority, pauses on battery")
    ap.add_argument("--desktop", action="store_true",
                    help="computer use only: run in the visible Windows session (started at logon)")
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
    poll = POLL_S
    if args.desktop:
        name, caps, poll = f"{name}-desktop", ["desktop"], 1  # quick steps: the model waits for each screenshot
    if args.gpu:
        caps, poll = ["gpu"], 3
    if args.laptop:
        lower_priority()
    idle_since = time.time()
    info = {"os": platform.platform(), "version": VERSION, "tools": {k: os.path.basename(v) for k, v in tools.items()}}
    if args.laptop:
        info["personal"] = True  # the core asks the owner before giving this computer a job (/laptop)
    all_caps = caps
    core = Core(url, token, name)
    if args.gpu:  # the core counts the GPU hours of the week and sees the model's state even during long jobs
        def beat() -> None:
            while True:
                time.sleep(20)
                info["llm"] = LLM["state"]
                try:
                    core.post("/worker/heartbeat", {"capabilities": caps, "info": info}, timeout=20)
                except (urllib.error.URLError, OSError):
                    pass
        threading.Thread(target=beat, daemon=True).start()
        if os.environ.get("KARA_LLM"):
            warm_llm(os.environ["KARA_LLM"])
    log(f"worker {name}: {', '.join(caps)} → {url}")
    while True:
        try:
            if args.laptop:  # heavy work pauses on battery; the screen worker does not (quick steps)
                paused = (not args.desktop and on_battery() and os.environ.get("LAPTOP_ON_BATTERY") != "1")
                caps = [] if paused else all_caps
                info["paused"] = "на батарее" if paused else ""
            if args.gpu:
                info["llm"] = LLM["state"]
            status, job = core.post("/worker/lease", {"capabilities": caps, "info": info})
            if not job and not args.once:  # between jobs: follow the core to a new address or version
                follow_core(core, args.env)
                if self_update(core):
                    restart()
            if status == 200 and job:
                log(f"job {job['id']} ({job['capability']})")
                run_job(core, job, work, tools)
                idle_since = time.time()
                if SHUTDOWN.is_set():
                    log("KARA asked to switch the GPU off")
                    return 0
                if args.once:
                    return 0
                continue
            if args.idle_exit and time.time() - idle_since > args.idle_exit:
                log(f"no jobs for {int(args.idle_exit)} s, exiting")
                return 0
        except urllib.error.HTTPError as e:
            log(f"core answered {e.code}" + (" — wrong WORKER_TOKEN?" if e.code == 401 else ""))
            time.sleep(60 if e.code == 401 else poll)
            continue
        except (urllib.error.URLError, OSError) as e:
            log(f"core unreachable: {e}")
            time.sleep(30)
            continue
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())
