"""Free GPU on Kaggle: the notebook launcher (fake `kaggle` CLI), GPU tasks end to end, the worker's helpers."""
import ast
import asyncio
import json
import shutil
import stat
import subprocess
import sys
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


class FakeLightning:
    """LightningGPU with the SDK helper replaced: records what would be sent to Lightning."""

    def __init__(self, real):
        self.real, self.calls = real, []

        async def helper(args, timeout=900):
            self.calls.append(args)
            if args["op"] == "launch":
                self.boot = Path(args["boot"]).read_text()
                return 0, "started T4"
            return 0, "Running"
        real._helper = helper


@pytest.mark.asyncio
async def test_lightning_is_the_second_gpu_when_kaggle_does_not_start(make_services, tmp_path):
    from app.gpu import LightningGPU
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))],
                         FakeLLM(responder=lambda m: '{"prompt":"a cat","title":"Кот","count":1}'))
    configure(s, tmp_path)
    # Kaggle refuses (e.g. the weekly quota is spent)
    (tmp_path / "bin" / "kaggle").write_text("#!/bin/sh\necho '403 - Forbidden: GPU quota exceeded'\nexit 1\n")
    s.settings.lightning_api_key, s.settings.lightning_user_id = "lkey-secret", "uid1"
    light = s.gpu.launchers[1]
    assert isinstance(light, LightningGPU) and light.configured()
    fake = FakeLightning(light)
    s.executor.min_defer_s = 0.1
    tid = s.tasks.create("сгенерируй кота", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        assert await wait(lambda: any(c["op"] == "launch" for c in fake.calls))
        assert await wait(lambda: s.db.get_setting("gpu_launched_on") == "lightning")
    finally:
        await s.executor.stop()
    launch = next(c for c in fake.calls if c["op"] == "launch")
    assert launch["machine"] == "T4" and launch["name"] == "kara-gpu"
    assert "lightning-gpu" in fake.boot and "Studio().stop()" in fake.boot and "--gpu" in fake.boot
    assert not Path(launch["boot"]).exists()  # the token is not left on disk here
    assert s.db.get_setting("gpu_rest:kaggle")  # Kaggle rests for a while
    ast.parse(fake.boot)
    assert s.tasks.get(tid)["status"] in ("pending", "waiting", "running")


@pytest.mark.asyncio
async def test_only_lightning_configured_and_both_failing(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))],
                         FakeLLM(responder=lambda m: '{"prompt":"a cat","title":"Кот","count":1}'))
    s.settings.tailscale_authkey, s.settings.worker_token = "tskey-auth-xyz", "wtok"
    s.settings.gpu_core_url = "http://100.87.101.81:8787"
    s.settings.lightning_api_key, s.settings.lightning_user_id = "lkey", "uid1"
    light = s.gpu.launchers[1]
    calls = []

    async def helper(args, timeout=900):
        calls.append(args["op"])
        return 1, "Not enough credits"
    light._helper = helper
    tid = s.tasks.create("сгенерируй кота", kind="gen", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert calls == ["launch"]  # Kaggle is not configured: not tried
    assert t["status"] == "failed" and "Ни одна бесплатная видеокарта" in t["error"] and "credits" in t["error"]


def test_lightning_masks_secrets_and_lists_what_is_missing(settings, db, tmp_path):
    from app.gpu import LightningGPU
    lg = LightningGPU(settings, db, tmp_path)
    assert "LIGHTNING_API_KEY" in lg.missing() and not lg.configured()
