"""The big local model on Kaggle (app/kaggle_llm.py): GPU hours of the week, the router's queue call,
start / stop / caps, the worker's "llm" and "shutdown" ops."""
import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from app import kaggle_llm
from app.kaggle_llm import KaggleLLM, week_hours

from .conftest import FakeLLM, spec
from .test_gpu import configure

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402


def gpu_worker(hub, llm="", name="kaggle-gpu", now=None):
    hub.heartbeat(name, ["gpu"], {"llm": llm}, now=now)


def test_gpu_hours_are_counted_from_heartbeats(make_services):
    s, _ = make_services([spec("p", "p")])
    t0 = time.time()
    gpu_worker(s.workers, now=t0)
    gpu_worker(s.workers, now=t0 + 60)
    gpu_worker(s.workers, "ready:qwen3.5:35b-a3b", now=t0 + 120)
    gpu_worker(s.workers, now=t0 + 5000)  # came back after a gap: the gap is not counted
    assert week_hours(s.db, now=t0) == pytest.approx(120 / 3600)
    assert week_hours(s.db, llm=True, now=t0) == pytest.approx(60 / 3600)
    s.workers.heartbeat("pc", ["shell"], {}, now=t0)
    s.workers.heartbeat("pc", ["shell"], {}, now=t0 + 60)
    assert week_hours(s.db, now=t0) == pytest.approx(120 / 3600)  # only GPU workers


def test_registry_has_the_kaggle_model_only_when_kaggle_is_configured(settings):
    from app.router import load_registry
    assert not any(m.hub for m in load_registry("data/models.yaml", settings))
    settings.kaggle_username, settings.kaggle_key = "me", "k"
    m = next(m for m in load_registry("data/models.yaml", settings) if m.hub)
    assert m.id == "kaggle-qwen35" and m.model == "qwen3.5:35b-a3b" and m.local


async def answer_jobs(hub, text="привет от Qwen"):
    """A fake Kaggle worker: answers every "llm" job in the queue."""
    while True:
        job = hub.lease("kaggle-gpu", ["gpu"])
        if job:
            p = job["payload"]
            assert p["op"] == "llm" and p["messages"][-1]["content"]
            hub.complete(job["id"], "kaggle-gpu", True, {"text": text, "prompt_tokens": 7,
                                                         "completion_tokens": 3, "tok_s": 24.5})
        await asyncio.sleep(0.01)


async def test_router_uses_the_kaggle_model_through_the_job_queue_when_it_is_ready(make_services):
    hub_spec = spec("kaggle-qwen35", "kaggle", quality=7, local=True)
    hub_spec.hub = True
    s, fake = make_services([spec("cloud", "cloud", quality=8), hub_spec], FakeLLM({"cloud": "fail"}))
    s.router.hub_llm.poll = 0.01
    assert "kaggle-qwen35" not in [m.id for m in s.router.candidates()]  # the GPU is off
    gpu_worker(s.workers, "pulling")
    assert "kaggle-qwen35" not in [m.id for m in s.router.candidates()]  # the model is still loading
    gpu_worker(s.workers, "ready:qwen3.5:35b-a3b")
    ids = [m.id for m in s.router.candidates()]
    assert ids == ["cloud", "kaggle-qwen35"]  # a cloud model first, the local one is the fallback
    worker = asyncio.create_task(answer_jobs(s.workers))
    try:
        r = await s.router.chat([{"role": "user", "content": "скажи привет"}])
    finally:
        worker.cancel()
    assert r.model_id == "kaggle-qwen35" and r.text == "привет от Qwen"
    assert float(s.db.get_setting("kaggle_llm_tok_s")) == 24.5
    s.db.set_setting(f"gpu_llm_secs:{kaggle_llm.week_key()}", 11 * 3600)  # over the weekly cap (10 h)
    assert not s.router.hub_llm.ready()


async def test_a_question_the_worker_does_not_answer_times_out_and_is_cancelled(make_services):
    s, _ = make_services([spec("p", "p")])
    kl = KaggleLLM(s.workers, s.db, poll=0.01)
    with pytest.raises(TimeoutError):
        await kl.chat("m", [{"role": "user", "content": "x"}], 10, timeout=0.05)
    assert s.workers.active() == []  # the job does not stay in the queue


class FakeLauncher:
    def __init__(self):
        self.calls = []

    def configured(self):
        return True

    def missing(self):
        return []

    async def launch(self, branch="", llm=""):
        self.calls.append(llm)
        return True, "pushed"


async def test_start_stop_and_caps(make_services):
    s, _ = make_services([spec("p", "p")])
    launcher = FakeLauncher()
    kl = KaggleLLM(s.workers, s.db, launcher)
    text = await kl.start()  # the GPU is off: launch Kaggle with the model
    assert launcher.calls == ["qwen3.5:35b-a3b"] and "Запускаю Kaggle" in text
    assert "уже запускается" in await kl.start() and launcher.calls == ["qwen3.5:35b-a3b"]
    gpu_worker(s.workers)  # up, but without the model (it was started for pictures)
    assert "загружа" in await kl.start()
    assert [j for j in s.workers.active()]  # an llm_warm job waits for the worker
    job = s.workers.lease("kaggle-gpu", ["gpu"])
    assert job["payload"]["op"] == "llm_warm"
    assert "Выключаю" in kl.stop()
    assert s.workers.lease("kaggle-gpu", ["gpu"])["payload"]["op"] == "shutdown"
    s.db.set_setting(f"gpu_llm_secs:{kaggle_llm.week_key()}", 10 * 3600)
    assert "лимит" in (await kl.start()).lower()
    s.db.set_setting("kaggle_llm_week_h", 15)
    s.db.set_setting(f"gpu_secs:{kaggle_llm.week_key()}", 29.5 * 3600)
    s.db.set_setting("gpu_launched_at", 0)
    s.workers.db.execute("DELETE FROM workers")
    assert "квота" in (await kl.start()).lower() and launcher.calls == ["qwen3.5:35b-a3b"]
    st = kl.status()
    assert "29.5 из 30" in st and "из 15" in st


async def test_gpu_tasks_do_not_start_kaggle_when_the_weekly_quota_is_spent(make_services, tmp_path):
    from app.executor import PermanentError
    s, _ = make_services([spec("p", "p")])
    configure(s, tmp_path)
    s.gpu.launchers = [s.gpu.k]
    s.db.set_setting(f"gpu_secs:{kaggle_llm.week_key()}", 30 * 3600)
    tid = s.tasks.create("кот", kind="gen")
    with pytest.raises(PermanentError) as e:
        await s.gpu._ensure_worker(s.tasks.get(tid))
    assert "квота" in str(e.value)
    assert not (tmp_path / "kaggle.log").exists()


async def test_kaggle_launch_with_the_model_passes_it_to_the_notebook(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    configure(s, tmp_path)
    ok, _ = await s.gpu.k.launch(llm="qwen3.5:35b-a3b")
    boot = (tmp_path / "boot.py").read_text()
    cfg = json.loads(eval(boot.split("CFG = json.loads(", 1)[1].split(")\n", 1)[0]))  # noqa: S307 — our own file
    assert ok and cfg["llm"] == "qwen3.5:35b-a3b" and cfg["idle"] == 1800
    assert "KARA_LLM" in boot and "NO_PROXY" in boot


def test_worker_llm_and_shutdown_ops(tmp_path, monkeypatch):
    calls = []

    def fake_ollama(path, body=None, timeout=600):
        calls.append((path, body))
        return {"message": {"content": "ответ"}, "eval_count": 50, "eval_duration": 2e9, "prompt_eval_count": 9}

    monkeypatch.setattr(worker_agent, "_ollama", fake_ollama)
    monkeypatch.setattr(worker_agent, "ensure_llm", lambda model, say=None: None)

    class J:
        payload, id = {}, 1

        def say(self, t):
            pass
    j = J()
    j.payload = {"op": "llm", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
    res = worker_agent.job_gpu(j, tmp_path, {})
    assert res["ok"] and res["result"]["text"] == "ответ" and res["result"]["tok_s"] == 25.0
    path, body = calls[0]
    assert path == "/api/chat" and body["think"] is False and body["options"]["num_predict"] == 64
    j.payload = {"op": "shutdown"}
    assert worker_agent.job_gpu(j, tmp_path, {})["ok"] and worker_agent.SHUTDOWN.is_set()
    worker_agent.SHUTDOWN.clear()
    assert json.dumps(res["result"])  # the result goes to the core as JSON


async def test_the_owner_switches_the_kaggle_model_off_in_the_settings(make_services):
    """Owner, 06.12.2026: «добавь в настройки функцию где он будет отключать локальный ии на kaggle»."""
    s, _ = make_services([spec("p", "p")])
    launcher = FakeLauncher()
    kl = KaggleLLM(s.workers, s.db, launcher, poll=0.01)
    gpu_worker(s.workers, "ready:qwen3.5:35b-a3b")
    assert kl.ready() and kl.summary()["on"]
    assert "выключается" in kl.set_on(False)  # the GPU keeps up only for the model: switched off
    assert s.workers.lease("kaggle-gpu", ["gpu"])["payload"]["op"] == "shutdown"
    assert not kl.ready() and not kl.summary()["on"] and "выключена в настройках" in kl.status()
    assert "выключена в настройках" in await kl.start() and launcher.calls == []
    with pytest.raises(RuntimeError):
        await kl.chat("m", [{"role": "user", "content": "x"}], 10, timeout=0.05)
    kl.set_on(True)
    assert kl.ready()


async def test_switching_it_off_keeps_a_gpu_busy_with_other_work(make_services):
    s, _ = make_services([spec("p", "p")])
    kl = KaggleLLM(s.workers, s.db)
    gpu_worker(s.workers, "ready:qwen3.5:35b-a3b")
    s.workers.enqueue(None, "gpu", {"op": "video", "prompt": "кот"}, "video:1")
    assert "занята другой работой" in kl.set_on(False)
    assert all(j["payload"]["op"] != "shutdown" for j in
               [s.workers.get(r["id"]) for r in s.workers.active()])
