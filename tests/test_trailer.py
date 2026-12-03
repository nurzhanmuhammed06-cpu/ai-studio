"""Unity trailer: the desktop worker records gameplay frames, the core encodes them and hands them to the editor."""
import asyncio
import io
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app import montage as mt
from app.remote import TRAILER_RE, UNITY_PROMPT
from app.tasks import Status

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402


async def wait(pred, n=400):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def frames_zip(path: Path, n: int) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for i in range(n):
            buf = io.BytesIO()
            Image.new("RGB", (320, 180), (i * 5 % 255, 80, 160)).save(buf, "JPEG")
            z.writestr(f"f{i:05d}.jpg", buf.getvalue())
        z.writestr("../evil.jpg", b"x")  # never extracted


def test_prompt_and_worker_record_script():
    assert "-wayne-demo" in UNITY_PROMPT and TRAILER_RE.search("сделай игру и трейлер к ней")
    assert "-wayne-record" in worker_agent.WAYNE_SHOT_CS and "captureFramerate" in worker_agent.WAYNE_SHOT_CS


def test_worker_record_without_a_build_says_so(tmp_path):
    class J:
        id, payload = 7, {"op": "record", "project": "Space Run"}
    r = worker_agent.record_game(J(), tmp_path)
    assert r["result"]["fatal"] and "SpaceRun" in r["result"]["errors"][0]


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_trailer_records_encodes_and_starts_an_edit(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing",))], FakeLLM())
    s.executor.min_defer_s = 0.1
    hub = s.workers
    gid = s.tasks.create("сделай гонки", kind="unity", chat_id=OWNER)
    s.tasks.checkpoint(gid, {"game": {"name": "Racer", "title": "Гонки", "about": "Гонки по трассе.",
                                      "controls": "стрелки", "files": {}}})
    s.tasks.set_status(gid, Status.COMPLETED, result="ok")
    s.executor.handlers.pop("edit", None)  # the edit itself is tested elsewhere
    rid = s.remote.start_trailer({"chat_id": OWNER}, gid, "вертикальный для TikTok")
    hub.heartbeat("vm-desktop", ["desktop"])
    s.executor.start()
    try:
        assert await wait(lambda: any(j["capability"] == "desktop" for j in hub.active()))
        j = hub.lease("vm-desktop", ["desktop"])
        assert j["payload"] == {"op": "record", "project": "Racer", "seconds": 25}
        z = tmp_path / "frames.zip"
        frames_zip(z, 45)
        hub.save_file(j["id"], "vm-desktop", "frames.zip", z.read_bytes())
        hub.complete(j["id"], "vm-desktop", True, {"recorded": True, "frames": 45, "fps": 30})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(rid)["status"] == "completed", n=600)
    finally:
        await s.executor.stop()
    t = s.tasks.get(rid)
    eid = t["checkpoint"]["edit_task"]
    assert f"#{eid}" in t["result"]
    info = await mt.probe(Path(t["checkpoint"]["gameplay"]))
    assert info["duration"] == pytest.approx(1.5, abs=0.1) and info["width"] == 320
    e = s.tasks.get(eid)
    assert e["kind"] == "edit" and "Гонки" in e["request"] and "TikTok" in e["request"]
    assert e["checkpoint"]["files"] == [t["checkpoint"]["gameplay"]]
    assert not (Path(t["checkpoint"]["gameplay"]).parent / "evil.jpg").exists()
