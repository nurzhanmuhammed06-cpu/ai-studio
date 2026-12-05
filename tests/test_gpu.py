"""Free GPU on Kaggle: the notebook launcher (fake `kaggle` CLI), GPU tasks end to end, the worker's helpers."""
import ast
import asyncio
import json
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.gpu import BOOT, KaggleGPU
from app.intent import quick_intent

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402


def fake_kaggle(tmp_path: Path) -> str:
    (tmp_path / "bin").mkdir(exist_ok=True)
    p = tmp_path / "bin" / "kaggle"
    p.write_text(f"""#!/bin/sh
echo "$@" >> {tmp_path}/kaggle.log
env | grep -E '^KAGGLE_(USERNAME|KEY|API_TOKEN)=' >> {tmp_path}/kaggle.log
case "$1 $2" in
  "kernels push") cat "$4/kernel-metadata.json" > {tmp_path}/meta.json; cp "$4/wayne_gpu.py" {tmp_path}/boot.py
                  echo "Kernel version 1 successfully pushed." ;;
  "kernels status") echo 'me/wayne-gpu has status "running"' ;;
esac
""")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def configure(s, tmp_path):
    s.settings.kaggle_username, s.settings.kaggle_key = "me", "kkey123"
    s.settings.tailscale_authkey, s.settings.worker_token = "tskey-auth-xyz", "wtok"
    s.settings.gpu_core_url = "http://100.87.101.81:8787"
    s.gpu.k.cli = fake_kaggle(tmp_path)


async def wait(pred, n=300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def test_intents_and_boot_script_is_valid_python():
    assert quick_intent("сгенерируй картинку кота-космонавта") == "gen"
    assert quick_intent("сочини музыку для трейлера") == "music"
    src = BOOT % {"cfg": json.dumps({"core": "http://x", "token": "t", "authkey": "k", "idle": 900,
                                     "agent_url": "http://a"})}
    ast.parse(src)
    assert worker_agent._srt_time(3725.5) == "01:02:05,500"


@pytest.mark.asyncio
async def test_without_kaggle_setup_the_owner_gets_instructions(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing",))],
                         FakeLLM(responder=lambda m: '{"prompt":"a cat","title":"Кот"}'))
    tid = s.tasks.create("сгенерируй кота", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "failed" and "docs/10-gpu.md" in t["error"] and "KAGGLE_USERNAME" in t["error"]


@pytest.mark.asyncio
async def test_gen_launches_kaggle_then_the_gpu_worker_draws(make_services, tmp_path):
    params = {"prompt": "astronaut cat, highly detailed", "negative": "blurry", "width": 1024, "height": 1024,
              "count": 2, "title": "Кот-космонавт"}
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))],
                         FakeLLM(responder=lambda m: json.dumps(params)))
    configure(s, tmp_path)
    s.executor.min_defer_s = 0.1
    hub = s.workers
    tid = s.tasks.create("сгенерируй кота-космонавта", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: (tmp_path / "meta.json").exists())
        meta = json.loads((tmp_path / "meta.json").read_text())
        assert meta["id"] == "me/wayne-gpu" and meta["enable_gpu"] and meta["enable_internet"] and meta["is_private"]
        boot = (tmp_path / "boot.py").read_text()
        assert "100.87.101.81:8787" in boot and "--gpu" in boot and "tskey-auth-xyz" in boot
        assert not (s.settings.data_dir / "kaggle" / "kernel" / "wayne_gpu.py").exists()  # secrets not left here
        assert "KAGGLE_KEY=kkey123" in (tmp_path / "kaggle.log").read_text()
        # the notebook comes up: a gpu worker takes the job
        hub.heartbeat("kaggle-gpu", ["gpu"])
        s.executor.wake()
        assert await wait(lambda: any(j["capability"] == "gpu" and j["status"] == "queued" for j in hub.active()))
        j = hub.lease("kaggle-gpu", ["gpu"])
        assert j["payload"]["op"] == "image" and j["payload"]["prompt"] == params["prompt"]
        for n in ("image-1.png", "image-2.png"):
            hub.save_file(j["id"], "kaggle-gpu", n, b"\x89PNG-fake")
        hub.complete(j["id"], "kaggle-gpu", True, {"outputs": ["image-1.png", "image-2.png"], "size": [1024, 1024]})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "Кот-космонавт" in t["result"] and "2 шт." in t["result"]
    assert Path(t["checkpoint"]["screenshot"]).name == "image-1.png" and Path(t["checkpoint"]["zip"]).exists()
    assert (tmp_path / "kaggle.log").read_text().count("kernels push") == 1  # launched once


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_subs_for_a_video_sends_input_and_burns_subtitles(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing",))], FakeLLM())
    configure(s, tmp_path)
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("kaggle-gpu", ["gpu"])
    video = tmp_path / "in" / "clip.mp4"
    video.parent.mkdir()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "2", "-c:v", "libx264", "-c:a", "aac",
                    str(video)], check=True)
    tid = s.tasks.create("субтитры", kind="subs", chat_id=OWNER)
    s.tasks.checkpoint(tid, {"files": [str(video)]})
    s.executor.start()
    try:
        assert await wait(lambda: any(j["capability"] == "gpu" for j in hub.active()))
        j = hub.lease("kaggle-gpu", ["gpu"])
        assert j["payload"]["op"] == "subs" and j["payload"]["inputs"] == ["clip.mp4"]
        got = hub.input_file(j["id"], "kaggle-gpu", "clip.mp4")
        assert got and got.read_bytes() == video.read_bytes()
        assert hub.input_file(j["id"], "someone-else", "clip.mp4") is None
        hub.save_file(j["id"], "kaggle-gpu", "subtitles.srt", "1\n00:00:00,000 --> 00:00:01,500\nПривет\n".encode())
        hub.save_file(j["id"], "kaggle-gpu", "text.txt", "Привет".encode())
        hub.complete(j["id"], "kaggle-gpu", True, {"outputs": ["subtitles.srt", "text.txt"], "language": "ru",
                                                    "duration": 2.0, "segments": 1})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=600)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "Привет" in t["result"] and "язык ru" in t["result"]
    assert Path(t["checkpoint"]["video"]).stat().st_size > 1000


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_music_comes_back_as_mp3(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing",))],
                         FakeLLM(responder=lambda m: '{"prompt":"calm lofi, 80 BPM","seconds":5,"title":"Лоуфай"}'))
    configure(s, tmp_path)
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("kaggle-gpu", ["gpu"])
    wav = tmp_path / "music.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    str(wav)], check=True)
    tid = s.tasks.create("сочини лоуфай", kind="music", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: any(j["capability"] == "gpu" for j in hub.active()))
        j = hub.lease("kaggle-gpu", ["gpu"])
        assert j["payload"]["seconds"] == 5
        hub.save_file(j["id"], "kaggle-gpu", "music.wav", wav.read_bytes())
        hub.complete(j["id"], "kaggle-gpu", True, {"outputs": ["music.wav"], "seconds": 5})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=600)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "Лоуфай" in t["result"] and t["checkpoint"]["audio"].endswith(".mp3")
    assert Path(t["checkpoint"]["audio"]).exists()


@pytest.mark.asyncio
async def test_video_request_runs_on_gpu_and_returns_mp4(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    hub = s.workers
    hub.heartbeat("kaggle-gpu", ["gpu"])
    prompt = "Сделай короткий ролик о полёте над Марсом"
    tid = s.tasks.create(prompt, kind="gpu_video", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: any(j["capability"] == "gpu" and j["status"] == "queued" for j in hub.active()))
        job = hub.lease("kaggle-gpu", ["gpu"])
        assert job["payload"] == {"prompt": prompt, "op": "video", "inputs": []}
        hub.save_file(job["id"], "kaggle-gpu", "generated.mp4", b"fake-mp4")
        hub.complete(job["id"], "kaggle-gpu", True, {"outputs": ["generated.mp4"]})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()

    task = s.tasks.get(tid)
    result = Path(task["checkpoint"]["video"])
    assert result.name == "generated.mp4" and result.read_bytes() == b"fake-mp4"
    assert "generated.mp4" in task["result"]


@pytest.mark.asyncio
async def test_video_without_mp4_fails_task(make_services):
    s, _ = make_services([spec("p", "p")])
    hub = s.workers
    hub.heartbeat("kaggle-gpu", ["gpu"])
    tid = s.tasks.create("ролик без результата", kind="gpu_video", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: any(j["capability"] == "gpu" and j["status"] == "queued" for j in hub.active()))
        job = hub.lease("kaggle-gpu", ["gpu"])
        hub.save_file(job["id"], "kaggle-gpu", "result.txt", b"not a video")
        hub.complete(job["id"], "kaggle-gpu", True, {"outputs": ["result.txt"]})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "failed")
    finally:
        await s.executor.stop()

    assert "не вернула mp4-файл" in s.tasks.get(tid)["error"]


def test_kaggle_status_masks_secrets(tmp_path, settings, db):
    settings.kaggle_username, settings.kaggle_key = "me", "KGAT_secret"
    k = KaggleGPU(settings, db, tmp_path / "k", fake_kaggle(tmp_path))
    assert "KAGGLE_API_TOKEN" in k.env() and "KAGGLE_KEY" not in k.env()
    assert "running" in asyncio.run(k.status())


@pytest.mark.asyncio
async def test_worker_downloads_its_input_over_the_api(make_services, tmp_path):
    from aiohttp.test_utils import TestServer

    from app.worker_api import make_app
    s, _ = make_services([spec("p", "p")])
    hub = s.workers
    tid = s.tasks.create("x", kind="upscale", chat_id=OWNER)
    jid = hub.enqueue(tid, "gpu", {"op": "upscale", "inputs": ["a.png"]}, "k1")
    hub.put_input(jid, "a.png", b"IMG")
    hub.lease("kaggle-gpu", ["gpu"])
    server = TestServer(make_app(hub, "tok"))
    await server.start_server()
    try:
        core = worker_agent.Core(str(server.make_url("")), "tok", "kaggle-gpu")
        got = await asyncio.to_thread(core.download, jid, "a.png", tmp_path / "dl" / "a.png")
        assert got.read_bytes() == b"IMG"
        other = worker_agent.Core(str(server.make_url("")), "tok", "intruder")
        with pytest.raises(Exception):
            await asyncio.to_thread(other.download, jid, "a.png", tmp_path / "dl" / "b.png")
    finally:
        await server.close()


class FakePlace:
    """A second GPU place next to Kaggle (Lightning AI was one until 05.12.2026; there is none now)."""
    name, title = "spare", "Запасная видеокарта"

    def __init__(self, answer=(True, "started")):
        self.answer, self.calls = answer, []

    def configured(self):
        return True

    def missing(self):
        return []

    async def launch(self, branch="", llm=""):
        self.calls.append("launch")
        return self.answer

    async def status(self):
        return "Running"


@pytest.mark.asyncio
async def test_the_next_gpu_place_starts_when_kaggle_does_not(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))],
                         FakeLLM(responder=lambda m: '{"prompt":"a cat","title":"Кот","count":1}'))
    configure(s, tmp_path)
    # Kaggle refuses (e.g. the weekly quota is spent)
    (tmp_path / "bin" / "kaggle").write_text("#!/bin/sh\necho '403 - Forbidden: GPU quota exceeded'\nexit 1\n")
    spare = FakePlace()
    s.gpu.launchers.append(spare)
    s.executor.min_defer_s = 0.1
    tid = s.tasks.create("сгенерируй кота", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: s.db.get_setting("gpu_launched_on") == "spare")
    finally:
        await s.executor.stop()
    assert spare.calls == ["launch"]
    assert s.db.get_setting("gpu_rest:kaggle")  # Kaggle rests for a while
    assert s.tasks.get(tid)["status"] in ("pending", "waiting", "running")


@pytest.mark.asyncio
async def test_every_gpu_place_failing_ends_the_task_with_the_reasons(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))],
                         FakeLLM(responder=lambda m: '{"prompt":"a cat","title":"Кот","count":1}'))
    s.settings.tailscale_authkey, s.settings.worker_token = "tskey-auth-xyz", "wtok"
    s.settings.gpu_core_url = "http://100.87.101.81:8787"
    spare = FakePlace((False, "Not enough credits"))
    s.gpu.launchers.append(spare)
    tid = s.tasks.create("сгенерируй кота", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert spare.calls == ["launch"]  # Kaggle is not configured: not tried
    assert t["status"] == "failed" and "Ни одна бесплатная видеокарта" in t["error"] and "credits" in t["error"]


def test_there_is_no_lightning_any_more(make_services):
    """The owner (05.12.2026): Lightning AI is gone and will not come back — KARA must not try or suggest it."""
    s, _ = make_services([spec("p", "p")])
    assert [getattr(x, "name", "kaggle") for x in s.gpu.launchers] == ["kaggle", "camber"]  # Camber is the 2nd
    import app.gpu
    assert not hasattr(app.gpu, "LightningGPU")


class FakeCamberCli:
    """The camber CLI with its process replaced: records the calls, answers like the real CLI (1.0.45)."""

    def __init__(self, cam, job_answer=(0, "Job created successfully. Job ID: 4242")):
        self.calls, self.job_answer, self.uploaded = [], job_answer, ""

        async def run(*args, timeout=180):
            self.calls.append(list(args))
            if args[0] == "me":
                return 0, "Email: x@y\nStash:               stash://owner123/\n"
            if args[:2] == ("stash", "cp"):
                self.uploaded = Path(args[2]).read_text()
                return 0, "Uploading 100%"
            if args[:2] == ("job", "create"):
                return self.job_answer
            if args[:2] == ("job", "list"):
                return 0, '{"page":1,"jobs":[{"id":4242,"status":"RUNNING"}]}'
            return 0, "ok"
        cam._run = run


def camber_ready(s):
    s.settings.camber_api_key, s.settings.tailscale_authkey, s.settings.worker_token = "cam-secret", "tskey-auth-x", "wtok"
    s.settings.gpu_core_url = "http://100.87.101.81:8787"
    return s.gpu.launchers[1]


async def test_camber_starts_a_gpu_job_with_the_worker_and_no_secret_left_behind(make_services):
    s, _ = make_services([spec("p", "p")])
    cam = camber_ready(s)
    assert cam.configured() and cam.name == "camber"
    fake = FakeCamberCli(cam)
    ok, out = await cam.launch(branch="main")
    assert ok and s.db.get_setting("camber_job") == "4242" and s.db.get_setting("camber_stash") == "stash://owner123/"
    create = next(c for c in fake.calls if c[:2] == ["job", "create"])
    assert "--gpu" in create and create[create.index("--path") + 1] == "stash://owner123/kara-gpu/"
    cmd = create[create.index("--cmd") + 1]
    assert cmd.startswith("cp kara_gpu.py /tmp/kara_gpu.py && rm -f kara_gpu.py") and "timeout 3h" in cmd
    assert '"name": "camber-gpu"' in fake.uploaded and "--idle-exit" in fake.uploaded  # it ends by itself
    ast.parse(fake.uploaded)
    assert not list(cam.dir.glob("*.py"))  # the token went to the private Stash only
    assert "RUNNING" in await cam.status()


async def test_camber_on_the_free_tier_asks_the_owner_to_switch_on_the_student_plan(make_services):
    from app import owner_requests as orq
    s, _ = make_services([spec("p", "p")])
    cam = camber_ready(s)
    fake = FakeCamberCli(cam, (1, "API error: code=1005, message=Job creation is not available on the free tier. "
                                  "Please upgrade your plan."))
    ok, out = await cam.launch(branch="main")
    assert not ok and "студенческ" in out
    assert any(c[:2] == ["stash", "rm"] for c in fake.calls)  # the boot script does not stay in Stash
    req = orq.open_requests(s.db)
    assert len(req) == 1 and req[0]["kind"] == "action" and req[0]["key"] == "camber_plan"
    await cam.launch(branch="main")
    assert len(orq.open_requests(s.db)) == 1  # asked once, not on every try
    s.db.set_setting("gpu_rest:camber", 123.0)
    orq.answer(s, req[0]["id"], {"done": True})
    assert float(s.db.get_setting("gpu_rest:camber")) == 0  # the owner did it: the GPU is tried again at once
    await cam.launch(branch="main")  # ...but Camber still says «free tier»: KARA asks again, with the details
    again = orq.open_requests(s.db)
    assert len(again) == 1 and "всё ещё" in again[0]["title"] and "code=1005" in again[0]["how"]
    assert "owner123" in again[0]["why"]


def test_camber_hours_are_monthly_and_capped(make_services):
    from app.gpu import camber_month_h
    s, _ = make_services([spec("p", "p")])
    cam = camber_ready(s)
    t0 = time.time()
    s.workers.heartbeat("camber-gpu", ["gpu"], {}, now=t0)
    s.workers.heartbeat("camber-gpu", ["gpu"], {}, now=t0 + 60)
    from app.kaggle_llm import week_hours
    assert camber_month_h(s.db, now=t0) == pytest.approx(60 / 3600) and week_hours(s.db, now=t0) == 0  # not Kaggle's
    s.db.set_setting(f"camber_secs:{time.strftime('%Y-%m', time.gmtime())}", 38 * 3600)
    assert not cam.configured()  # the month's hours (38 of the plan's 40) are spent
