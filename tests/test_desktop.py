"""Computer use (/pc): the worker's desktop job with a fake screen, and the core's look → decide → act loop."""
import asyncio
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from app import approvals
from app.desktop import needs_confirm, parse_step, prepare_shot, to_screen
from app.intent import quick_intent

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402


def png(w, h, color=(30, 60, 90)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def test_worker_png_encoder_and_keys():
    w, h = 3, 2
    bgra = bytes([10, 20, 30, 0] * (w * h))
    im = Image.open(io.BytesIO(worker_agent.png_bytes(w, h, bgra)))
    assert im.size == (3, 2) and im.getpixel((2, 1)) == (30, 20, 10)
    assert worker_agent.key_codes("ctrl+shift+s") == [0x11, 0x10, ord("S")]
    assert worker_agent.key_codes("Enter") == [0x0D] and worker_agent.key_codes("f5") == [0x74]
    with pytest.raises(worker_agent.DesktopError):
        worker_agent.key_codes("ctrl+банан")


class FakeScreen:
    def __init__(self, locked=False):
        self.calls, self.locked = [], locked

    def click(self, x, y, button="left", count=1):
        self.calls.append(("click", x, y, button, count))

    def move(self, x, y):
        self.calls.append(("move", x, y))

    def drag(self, *a):
        self.calls.append(("drag", *a))

    def scroll(self, x, y, amount):
        self.calls.append(("scroll", x, y, amount))

    def keys(self, combo):
        worker_agent.key_codes(combo)
        self.calls.append(("keys", combo))

    def type(self, text):
        self.calls.append(("type", text))

    def screenshot(self, path):
        if self.locked:
            raise worker_agent.DesktopError("экран недоступен: Windows заблокирована")
        path.write_bytes(png(64, 48))
        return 64, 48


class FakeJob:
    def __init__(self, payload):
        import threading
        self.payload, self.id, self.stopped = payload, 7, threading.Event()

    def say(self, text):
        pass


def test_worker_desktop_job_runs_actions_and_reports_errors(tmp_path, monkeypatch):
    screen = FakeScreen()
    monkeypatch.setattr(worker_agent, "DESKTOP", screen)
    monkeypatch.setattr(worker_agent.time, "sleep", lambda s: None)
    job = FakeJob({"actions": [{"action": "click", "x": 10, "y": 20}, {"action": "type", "text": "привет"},
                               {"action": "key", "keys": "ctrl+nope"}, {"action": "click", "x": 1, "y": 1}]})
    out = worker_agent.job_desktop(job, tmp_path, {})
    assert out["ok"] and out["files"][0].name == "shot.png" and out["result"]["w"] == 64
    assert out["result"]["done"] == ["click", "type"] and "ctrl+nope" not in str(screen.calls)
    assert "неизвестная клавиша" in out["result"]["errors"][0]  # stops at the error, the model decides next
    monkeypatch.setattr(worker_agent, "DESKTOP", FakeScreen(locked=True))
    out = worker_agent.job_desktop(FakeJob({"actions": []}), tmp_path, {})
    assert not out["ok"] and "заблокирована" in out["error"]


def test_core_helpers(tmp_path):
    p = tmp_path / "s.png"
    p.write_bytes(png(2560, 1440))
    b64, scale, w, h = prepare_shot(p)
    assert scale == 2.0 and (w, h) == (1280, 720) and b64
    step = parse_step('{"thought":"жму Пуск","actions":[{"action":"click","x":100,"y":50}],"done":false}')
    assert to_screen(step["actions"], scale) == [{"action": "click", "x": 200, "y": 100}]
    with pytest.raises(ValueError):
        parse_step('{"actions":[{"action":"format_disk"}]}')
    assert needs_confirm(parse_step('{"thought":"нажимаю Купить","actions":[{"action":"click","x":1,"y":1}]}'))
    assert needs_confirm(parse_step('{"thought":"ввожу","actions":[{"action":"type","text":"password123"}]}'))
    assert not needs_confirm(parse_step('{"thought":"открываю блокнот","actions":[{"action":"run","target":"notepad"}]}'))
    assert quick_intent("открой на windows-машине блокнот") == "desktop"


@pytest.mark.asyncio
async def test_pc_task_looks_acts_asks_before_risky_step_and_finishes(make_services):
    seen = []

    def responder(messages):
        user = messages[-1]["content"]
        assert isinstance(user, list) and user[1]["image_url"]["url"].startswith("data:image/png;base64,")
        seen.append(user[0]["text"])
        n = len(seen)
        if n == 1:
            return json.dumps({"thought": "открываю блокнот", "actions": [{"action": "run", "target": "notepad"}]})
        if n == 2:
            return json.dumps({"thought": "печатаю и сохраняю", "actions": [
                {"action": "click", "x": 640, "y": 360}, {"action": "type", "text": "Привет"},
                {"action": "key", "keys": "ctrl+s"}], "confirm": "сохранить файл на рабочий стол"})
        return json.dumps({"thought": "файл сохранён", "actions": [], "done": True, "result": "Записал «Привет»."})

    s, _ = make_services([spec("v", "v", quality=8, comps=("coding", "reasoning", "writing", "vision"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win-desktop", ["desktop"])
    tid = s.tasks.create("напиши в блокноте Привет и сохрани", kind="desktop", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=300):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    async def serve_step():
        assert await wait(lambda: any(j["capability"] == "desktop" and j["status"] == "queued" for j in hub.active()))
        j = hub.lease("azure-win-desktop", ["desktop"])
        hub.save_file(j["id"], "azure-win-desktop", "shot.png", png(2560, 1440))
        hub.complete(j["id"], "azure-win-desktop", True, {"w": 2560, "h": 1440, "done": [], "errors": []})
        s.executor.wake()
        return j

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        assert "Управлять Windows-машиной" in s.tasks.get(tid)["checkpoint"]["approval"]["question"]
        approvals.decide(s.tasks, tid, "desktop", True)
        s.executor.wake()
        first = await serve_step()
        assert first["payload"]["actions"] == []           # the first step only looks
        second = await serve_step()
        assert second["payload"]["actions"] == [{"action": "run", "target": "notepad"}]
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")  # the model asked to confirm saving
        a = s.tasks.get(tid)["checkpoint"]["approval"]
        assert "сохранить файл" in a["question"]
        approvals.decide(s.tasks, tid, a["key"], True)
        s.executor.wake()
        third = await serve_step()
        acts = third["payload"]["actions"]
        assert acts[0] == {"action": "click", "x": 1280, "y": 720}  # model pixels (1280 wide) → screen (2560)
        assert acts[1] == {"action": "type", "text": "Привет"}
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "Записал «Привет»" in t["result"] and Path(t["checkpoint"]["screenshot"]).exists()
    assert "запускаю notepad" in seen[-1]  # the model sees what was done
