"""Acceptance tests covered by Phase 1–2 core (§34): 3, 4, 5, 7, 13, 14."""
import asyncio
import datetime as dt
import logging

import pytest
import yaml

from app.claude_reserve import ClaudeCodeReserve, ClaudeMode
from app.config import Settings
from app.resources import ResourceManager
from app.router import ModelRouter, NoModelAvailable, RouterMode
from app.security import Permission, SecretMaskingFilter, SecurityManager, SystemMode
from app.tasks import Status, TaskEngine

from .conftest import OWNER, FakeLLM, spec



# --- Task Engine ----------------------------------------------------------------------------

async def test_priority_order_and_dependencies(db):
    te = TaskEngine(db)
    a = te.create("routine", priority=3)
    b = te.create("critical", priority=0)
    c = te.create("needs a", priority=0, depends_on=[a])
    assert te.claim_next()["id"] == b
    # c is P0 but blocked by a → a comes next
    assert te.claim_next()["id"] == a
    assert te.claim_next() is None
    te.set_status(a, Status.COMPLETED, result="ok")
    assert te.claim_next()["id"] == c


async def test_dedupe(db):
    te = TaskEngine(db)
    assert te.create("Hello", dedupe=True) == te.create("  hello ", dedupe=True)


async def test_recovery_after_restart(tmp_path):
    """#13 Recovery: running tasks survive a crash; irreversible ones are not re-run blindly."""
    from app.db import Database
    path = tmp_path / "s.db"
    db1 = Database(path)
    te = TaskEngine(db1)
    t1 = te.create("a")
    t2 = te.create("b")
    te.claim_next(); te.claim_next()
    te.set_status(t2, Status.RUNNING, irreversible_done=1)
    db1.close()  # "crash"

    db2 = Database(path)
    te2 = TaskEngine(db2)
    assert te2.recover() == [t1]
    assert te2.get(t1)["status"] == "pending"
    assert te2.get(t2)["status"] == "waiting"
    db2.close()


# --- Model Router ---------------------------------------------------------------------------

async def test_fallback_when_provider_fails(db):
    """#4 Model Fallback."""
    fake = FakeLLM({"best": "fail", "mid": "429"})
    r = ModelRouter(db, [spec("best", "best", quality=9), spec("mid", "mid", quality=7),
                         spec("low", "low", quality=3)], client=fake.client())
    res = await r.chat([{"role": "user", "content": "hi"}])
    assert res.model_id == "low"
    assert res.attempts == ["best", "mid", "low"]
    # failed models are cooling down → next call goes straight to the working one
    res2 = await r.chat([{"role": "user", "content": "hi"}])
    assert res2.attempts == ["low"]
    assert {u["provider"]: u["ok"] for u in r.usage_summary()} == {"best": 0, "mid": 0, "low": 2}


async def test_no_model_raises(db):
    r = ModelRouter(db, [], client=FakeLLM().client())
    with pytest.raises(NoModelAvailable):
        await r.chat([{"role": "user", "content": "x"}])


async def test_modes_and_constraints(db):
    models = [spec("cloud", "cloud", quality=9), spec("local", "local", quality=3, local=True),
              spec("trainer", "trainer", quality=10, trains=True), spec("paid", "paid", quality=10, cost=5.0),
              spec("coder", "coder", quality=6, comps=("coding",))]
    r = ModelRouter(db, models, client=FakeLLM().client(), monthly_budget_usd=0)
    ids = [m.id for m in r.candidates()]
    assert "paid" not in ids                    # budget 0 blocks paid models
    assert ids[0] == "trainer"                  # QUALITY_FIRST
    assert "trainer" not in [m.id for m in r.candidates(sensitive=True)]
    assert r.candidates("coding")[0].id == "coder"
    r.set_mode(RouterMode.LOCAL_FIRST)
    assert r.candidates()[0].id == "local"
    r.set_mode(RouterMode.CLOUD_FIRST)
    assert r.candidates()[-1].id == "local"


async def test_rate_limit_per_minute(db):
    r = ModelRouter(db, [spec("a", "a", rpm=2, quality=9), spec("b", "b", quality=1)], client=FakeLLM().client())
    used = [(await r.chat([{"role": "user", "content": str(i)}])).model_id for i in range(3)]
    assert used == ["a", "a", "b"]


# --- Executor + parallelism -----------------------------------------------------------------

async def test_parallel_execution(make_services):
    """#3 Parallel Execution: independent tasks run concurrently."""
    s, fake = make_services([spec("p", "p")], FakeLLM(delay=0.3))
    for i in range(3):
        s.tasks.create(f"task {i}")
    s.executor.start()
    t0 = asyncio.get_running_loop().time()
    await s.executor.run_until_idle(timeout=5)
    elapsed = asyncio.get_running_loop().time() - t0
    await s.executor.stop()
    assert all(t["status"] == "completed" for t in s.tasks.list())
    assert elapsed < 0.8, f"tasks ran sequentially ({elapsed:.2f}s)"


async def test_retry_then_fail_permanently_without_models(make_services):
    s, _ = make_services([])
    tid = s.tasks.create("anything")
    s.executor.start()
    await s.executor.run_until_idle(timeout=5)
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "failed"
    assert "claude_approve" in t["error"]


async def test_transient_error_is_retried(make_services):
    s, _ = make_services([spec("p", "p")])
    calls = {"n": 0}

    async def flaky(task):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary")
        return "done"

    s.executor.handlers["chat"] = flaky
    tid = s.tasks.create("x")
    s.executor.start()
    await asyncio.sleep(0.3)
    await s.executor.run_until_idle(timeout=5)
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert (t["status"], t["result"], t["attempts"]) == ("completed", "done", 2)


async def test_emergency_stop_blocks_new_work(make_services):
    """#14 Security: emergency stop."""
    s, fake = make_services([spec("p", "p")])
    s.security.set_mode(SystemMode.EMERGENCY_STOP, "test")
    tid = s.tasks.create("x")
    s.executor.start()
    await asyncio.sleep(0.1)
    assert s.tasks.get(tid)["status"] == "pending"
    s.security.set_mode(SystemMode.FULL_AUTONOMY, "test")
    s.executor.wake()
    await s.executor.run_until_idle(timeout=5)
    await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "completed"


async def test_cancel_running_task(make_services):
    s, _ = make_services([spec("p", "p")])

    async def slow(task):
        await asyncio.sleep(10)
        return "never"

    s.executor.handlers["chat"] = slow
    tid = s.tasks.create("x")
    s.executor.start()
    await asyncio.sleep(0.1)
    assert s.tasks.cancel(tid)
    s.executor.cancel_running(tid)
    await asyncio.sleep(0.1)
    await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "cancelled"


# --- Security -------------------------------------------------------------------------------

async def test_permissions(db):
    sec = SecurityManager(db, [OWNER])
    assert sec.is_owner(OWNER) and not sec.is_owner(222) and not sec.is_owner(None)
    assert sec.allows(Permission.WRITE)
    assert not sec.allows(Permission.DELETE)
    assert not sec.allows(Permission.EXECUTE, "payment")
    sec.set_mode(SystemMode.SAFE_MODE, "t")
    assert sec.allows(Permission.READ) and not sec.allows(Permission.WRITE)
    assert db.one("SELECT COUNT(*) n FROM audit_log")["n"] == 1


async def test_secret_masking(caplog):
    logger = logging.getLogger("mask-test")
    logger.addFilter(SecretMaskingFilter(["123:SECRETTOKENVALUE"]))
    with caplog.at_level(logging.INFO, logger="mask-test"):
        logger.info("token is %s", "123:SECRETTOKENVALUE")
    assert "SECRET" not in caplog.text and "***" in caplog.text


async def test_owner_ids_from_env(monkeypatch):
    monkeypatch.setenv("OWNER_TELEGRAM_IDS", "1, 2")
    assert Settings(_env_file=None).owner_telegram_ids == [1, 2]


# --- Claude Code Reserve --------------------------------------------------------------------

async def test_claude_reserve_policy(db, monkeypatch):
    """#5 Claude Code Reserve."""
    c = ClaudeCodeReserve(db, enabled=True)
    monkeypatch.setattr(c, "available", lambda: True)
    assert c.may_use(1, priority=0)
    assert not c.may_use(2, priority=1)
    c.approve(2)
    assert c.may_use(2, priority=3)
    c.set_mode(ClaudeMode.BALANCED)
    assert c.may_use(3, priority=1) and not c.may_use(4, priority=2)
    c.set_mode(ClaudeMode.UNRESTRICTED)
    assert c.may_use(5, priority=3)
    assert not ClaudeCodeReserve(db, enabled=False).may_use(1, 0)


# --- Resources / Trial Manager ---------------------------------------------------------------

async def test_trial_reminders(db, tmp_path):
    """#7 Trial Monitoring: 7d / 3d / 24h, each once."""
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump({"resources": [
        {"name": "GCP", "status": "active", "expires": "2027-01-10", "paid_consequences": "none"},
        {"name": "Unconfirmed", "status": "unverified", "expires": "2027-01-02"},
    ]}))
    rm = ResourceManager(db, f)
    assert rm.due_reminders(dt.date(2026, 12, 20)) == []
    assert len(rm.due_reminders(dt.date(2027, 1, 4))) == 1     # 6 days → 7d reminder
    assert rm.due_reminders(dt.date(2027, 1, 5)) == []          # already sent
    assert "через 3" in rm.due_reminders(dt.date(2027, 1, 7))[0]
    assert "сегодня/завтра" in rm.due_reminders(dt.date(2027, 1, 9))[0]


async def test_shipped_registries_parse(settings):
    from app.router import load_registry
    settings.gemini_api_key = "x"
    models = load_registry("data/models.yaml", settings)
    assert {m.provider for m in models} == {"gemini"} and len(models) == 8  # Google AI Studio: Gemini + Gemma
    assert {"gemini-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemma-4-31b"} <= {m.id for m in models}
    res = ResourceManager(None, "data/resources.yaml").load()
    assert all(r["status"] != "active" for r in res)  # nothing is assumed active
    assert {r["status"] for r in res if r["name"] == "GitHub Models"} == {"expired"}  # retired by GitHub 30.07.2026


def test_no_retired_models_in_the_registry(settings):
    """Checked against the providers' own /models lists on 05.12.2026: Llama 3.3 70B is gone from Groq and
    Cerebras (HTTP 404), GitHub Models was retired (answers a bare «OK»). Retired models only produce errors."""
    from app.router import load_registry
    settings.groq_api_key = settings.cerebras_api_key = settings.github_models_token = "x"
    ids = {m.id: m.model for m in load_registry("data/models.yaml", settings)}
    assert not any(m.provider == "github" for m in load_registry("data/models.yaml", settings))
    assert "llama-3.3-70b-versatile" not in ids.values() and "llama-3.3-70b" not in ids.values()
    assert ids["groq-qwen-27b"] == "qwen/qwen3.8-27b" and ids["cerebras-qwen-27b"] == "qwen-3.8-27b"


def test_colibri_is_the_local_model_when_its_url_is_set(settings):
    """The server's own model (Qwen 4 35B-A3B through llama.cpp, before that Qwen 3.6 through colibri) on its CPU
    (OpenAI API): a local model like Ollama's."""
    from app.router import load_registry
    assert not any(m.provider == "colibri" for m in load_registry("data/models.yaml", settings))
    settings.colibri_base_url = "http://172.18.0.1:8010/v1/"
    m = next(m for m in load_registry("data/models.yaml", settings) if m.provider == "colibri")
    assert m.local and m.id == "qwen4-local" and m.model == "qwen4-35b" and m.base_url == "http://172.18.0.1:8010/v1"
