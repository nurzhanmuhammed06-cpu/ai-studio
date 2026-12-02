"""Phase 3 reliability: failure classification, provider health, degraded modes, deferral, recovery.

Maps to the audit acceptance tests (docs/AUDIT.md §I): 1, 2, 3, 11, 12, 13, 14, 15.
"""
import asyncio
import logging
import sqlite3
import time

import httpx
import pytest

from app.db import Database
from app.executor import Deferred
from app.health import problems_to_report
from app.modes import OperatingMode
from app.router import FailureKind, IntelligenceMode, ModelRouter, NoModelAvailable, classify_failure
from app.security import SecretMaskingFilter, SystemMode
from app.tasks import TaskEngine

from .conftest import OWNER, FakeLLM, spec

MSG = [{"role": "user", "content": "hi"}]


def _err(code: int, body: str = "") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://x.test/v1/chat/completions")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(code, text=body, request=req))


def test_failure_classification():
    assert classify_failure(_err(401)) == FailureKind.AUTH
    assert classify_failure(_err(403)) == FailureKind.AUTH
    assert classify_failure(_err(429, "slow down")) == FailureKind.RATE_LIMIT
    assert classify_failure(_err(429, "Quota exceeded ... per day")) == FailureKind.QUOTA
    assert classify_failure(_err(402)) == FailureKind.QUOTA
    assert classify_failure(_err(404)) == FailureKind.UNSUPPORTED
    assert classify_failure(_err(400)) == FailureKind.BAD_REQUEST
    assert classify_failure(_err(503)) == FailureKind.OUTAGE
    assert classify_failure(httpx.ReadTimeout("t")) == FailureKind.TIMEOUT
    assert classify_failure(httpx.ConnectError("c")) == FailureKind.NETWORK


async def test_cooldowns_match_failure_kind(db):
    fake = FakeLLM({"q": "quota", "a": "401", "o": "503", "b": "400"})
    models = [spec("q", "q", quality=9), spec("a", "a", quality=8), spec("a2", "a", quality=8),
              spec("o", "o", quality=7), spec("b", "b", quality=6), spec("ok", "ok", quality=1)]
    r = ModelRouter(db, models, client=fake.client())
    res = await r.chat(MSG)
    assert res.model_id == "ok"
    h = {x["id"]: x for x in r.health()}
    assert h["q"]["kind"] == "quota" and h["q"]["resume_in_s"] > 3000          # quota: about an hour
    assert h["a"]["kind"] == "auth" and h["a2"]["state"] == "paused"           # auth: whole provider
    assert 0 < h["o"]["resume_in_s"] <= 30                                      # outage: short, grows
    assert h["b"]["state"] != "paused"                                          # bad request: no pause
    assert h["ok"]["state"] == "ok"


async def test_provider_health_survives_restart(tmp_path):
    """A restart must not hammer a provider that is known to be out of quota."""
    path = tmp_path / "s.db"
    db1 = Database(path)
    fake = FakeLLM({"dead": "quota"})
    r1 = ModelRouter(db1, [spec("dead", "dead", quality=9), spec("alive", "alive", quality=1)], client=fake.client())
    await r1.chat(MSG)
    db1.close()

    db2 = Database(path)
    fake2 = FakeLLM()
    r2 = ModelRouter(db2, [spec("dead", "dead", quality=9), spec("alive", "alive", quality=1)], client=fake2.client())
    res = await r2.chat(MSG)
    assert res.attempts == ["alive"] and fake2.calls == ["alive"]
    db2.close()


async def test_handoff_is_recorded_and_task_continues(make_services):
    """#1, #2: primary provider fails → automatic fallback, same task id, handoff in history."""
    s, _ = make_services([spec("claude", "claude", quality=10), spec("gemini", "gemini", quality=8)],
                         FakeLLM({"claude": "503"}))
    tid = s.tasks.create("вопрос", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed" and "gemini" in t["result"]
    assert any(e["event"] == "handoff" and "claude → gemini" in e["detail"] for e in s.tasks.history(tid))


async def test_all_models_down_defers_then_recovers(make_services):
    """#11-14: no model → task is kept (not failed), mode degrades; model returns → task resumes."""
    fake = FakeLLM({"cloud": "503"})
    s, _ = make_services([spec("cloud", "cloud", quality=8)], fake)
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    tid = s.tasks.create("важная задача", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()

    t = s.tasks.get(tid)
    assert t["status"] == "pending" and t["not_before"] > time.time()
    assert t["attempts"] == 0                                   # waiting is not a failed attempt
    assert t["checkpoint"]["deferrals"] == 1
    assert len(sent) == 1 and sent[0].get("deferred")           # owner told once

    assert s.router.intelligence_mode() == IntelligenceMode.LOW_INTELLIGENCE
    assert s.modes.check() is None                              # first sighting: confirm before alarming
    msg = s.modes.check()
    assert s.modes.mode == OperatingMode.LOW_INTELLIGENCE and "LOW_INTELLIGENCE" in msg

    # the provider recovers: cooldown expires, the monitor notices and releases the deferred task
    fake.behaviour["cloud"] = "ok"
    s.router._cooldown_until.clear()
    msg = s.modes.check()
    assert s.modes.mode == OperatingMode.FULL_AUTONOMY and "Возобновляю" in msg
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert (t["id"], t["status"]) == (tid, "completed")


async def test_local_only_mode_runs_simple_and_defers_hard(make_services):
    """#11, §11.3: only a weak local model left → chat runs locally, planning waits for a better model."""
    s, _ = make_services([spec("cloud", "cloud", quality=8), spec("local", "local", quality=4, local=True)],
                         FakeLLM({"cloud": "503"}))
    chat = s.tasks.create("привет", chat_id=OWNER)
    plan = s.tasks.create("большой проект", kind="plan", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert s.router.intelligence_mode() == IntelligenceMode.LOCAL_INTELLIGENCE
    assert s.tasks.get(chat)["status"] == "completed" and "local" in s.tasks.get(chat)["result"]
    p = s.tasks.get(plan)
    assert p["status"] == "pending" and "q6" in p["checkpoint"]["deferred_reason"]


async def test_nothing_configured_still_fails_with_hint(make_services):
    s, _ = make_services([])
    tid = s.tasks.create("x")
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "failed"


async def test_deferral_is_bounded(make_services):
    s, _ = make_services([spec("p", "p")])
    s.executor.max_defer_s = 0.05

    async def never(task):
        raise Deferred("нет модели", time.time())
    s.executor.handlers["chat"] = never
    s.executor.min_defer_s = 0.01
    tid = s.tasks.create("x")
    s.executor.start()
    await asyncio.sleep(0.4)
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "failed" and "/resume_task" in t["error"]
    assert s.tasks.resume(tid) and s.tasks.get(tid)["not_before"] == 0


async def test_retry_schedule_survives_restart(tmp_path):
    """#3: a task waiting for its retry is in the DB as pending+not_before, not in a lost timer."""
    path = tmp_path / "s.db"
    db1 = Database(path)
    te = TaskEngine(db1)
    tid = te.create("x")
    te.claim_next()
    te.defer(tid, time.time() + 0.2, "retry", refund_attempt=False)
    db1.close()

    db2 = Database(path)
    te2 = TaskEngine(db2)
    te2.recover()
    assert te2.claim_next() is None                 # not yet
    await asyncio.sleep(0.25)
    t = te2.claim_next()
    assert t["id"] == tid and t["attempts"] == 2    # the failed attempt still counts
    db2.close()


def test_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    from app.db import SCHEMA
    conn = sqlite3.connect(path)  # schema as shipped in phase 2: no not_before column
    conn.executescript(SCHEMA.replace("    not_before REAL NOT NULL DEFAULT 0,\n", ""))
    assert "not_before" not in {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r["name"] for r in db.all("PRAGMA table_info(tasks)")}
    assert "not_before" in cols
    db.close()


async def test_safe_standby_and_security_during_degraded_mode(make_services):
    """#15: emergency stop wins over everything; degraded mode never lifts it."""
    s, _ = make_services([spec("p", "p")], FakeLLM({"p": "503"}))
    s.security.set_mode(SystemMode.EMERGENCY_STOP, "test")
    assert s.modes.check() is None and s.modes.mode == OperatingMode.SAFE_STANDBY
    assert not s.security.accepts_new_work()


def test_health_reports_are_not_repeated_hourly(make_services):
    s, _ = make_services([spec("p", "p")])
    assert problems_to_report(s, ["Диск 95%"]) == ["Диск 95%"]
    assert problems_to_report(s, ["Диск 95%"]) == []                     # same problem, within a day
    assert problems_to_report(s, ["Диск 95%", "RAM"]) == ["Диск 95%", "RAM"]  # changed → report
    assert problems_to_report(s, []) == []
    assert problems_to_report(s, ["Диск 95%"]) == ["Диск 95%"]            # came back after being fixed


def test_secrets_masked_in_tracebacks(caplog):
    logger = logging.getLogger("mask-tb")
    logger.addFilter(SecretMaskingFilter(["123:SECRETTOKENVALUE"]))
    with caplog.at_level(logging.ERROR, logger="mask-tb"):
        try:
            raise RuntimeError("GET https://api.telegram.org/bot123:SECRETTOKENVALUE/getMe failed")
        except RuntimeError:
            logger.exception("request failed")
    assert "SECRETTOKENVALUE" not in caplog.text and "***" in caplog.text


async def test_no_model_error_carries_retry_time(db):
    r = ModelRouter(db, [spec("x", "x")], client=FakeLLM({"x": "503"}).client())
    with pytest.raises(NoModelAvailable) as ei:
        await r.chat(MSG)
    assert ei.value.retry_at and ei.value.retry_at > time.time()
