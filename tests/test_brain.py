"""ChatGPT (Codex CLI under the owner's plan) as Wayne's brain, with fallback to the free models."""
import os
import stat
import time

import pytest

from .conftest import OWNER, FakeLLM, spec

FAKE_CODEX = """#!/bin/sh
# fake `codex exec ... --output-last-message FILE PROMPT`
out=""; prev=""
for a in "$@"; do
  [ "$prev" = "--output-last-message" ] && out="$a"
  prev="$a"; last="$a"
done
echo "$last" > "$(dirname "$0")/last_prompt.txt"
case "$(cat "$(dirname "$0")/mode")" in
  limit) echo "You've hit your usage limit" >&2; exit 1;;
  *) echo "ответ ChatGPT" > "$out";;
esac
"""


@pytest.fixture
def codex_bin(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    exe = d / "codex"
    exe.write_text(FAKE_CODEX)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    (d / "mode").write_text("ok")
    return d


@pytest.fixture
def brain_services(make_services, settings, codex_bin, monkeypatch):
    monkeypatch.setenv("PATH", f"{codex_bin}{os.pathsep}{os.environ['PATH']}")
    settings.codex_enabled = True
    settings.codex_cli_path = str(codex_bin / "codex")
    return make_services


async def run_chat(s, text):
    tid = s.tasks.create(text, kind="chat", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    return s.tasks.get(tid)


async def test_chat_is_answered_by_chatgpt_with_live_state(brain_services, codex_bin):
    s, fake = brain_services([spec("a", "alpha")])
    assert s.manager.brain.active()
    t = await run_chat(s, "объясни рекурсию")
    assert t["status"] == "completed" and "ответ ChatGPT" in t["result"] and "chatgpt" in t["result"]
    prompt = (codex_bin / "last_prompt.txt").read_text()
    assert "Состояние системы" in prompt and "объясни рекурсию" in prompt
    assert not any("объясни рекурсию" in str(r) for r in fake.requests)  # free models not used


async def test_limit_falls_back_to_free_models_and_rests(brain_services, codex_bin):
    s, fake = brain_services([spec("a", "alpha")])
    (codex_bin / "mode").write_text("limit")
    t = await run_chat(s, "объясни рекурсию")
    assert t["status"] == "completed" and "answer from alpha" in t["result"]
    assert s.manager.brain.cooling_until() > time.time() and not s.manager.brain.active()
    assert "отдыхает" in s.manager.brain.status()


async def test_sensitive_and_switched_off_stay_on_free_models(brain_services, codex_bin):
    s, _ = brain_services([spec("a", "alpha")])
    t = await run_chat(s, "сколько мой долг другу")
    assert "answer from alpha" in t["result"]
    s.manager.brain.set_wanted(False)
    assert not s.manager.brain.active() and "бесплатные" in s.manager.brain.status()
    t = await run_chat(s, "объясни рекурсию")
    assert "answer from alpha" in t["result"]


def test_without_codex_installed_brain_says_why(make_services):
    s, _ = make_services([spec("a", "alpha")])
    assert not s.manager.brain.active() and "не установлен" in s.manager.brain.status()


async def test_without_chatgpt_thinking_goes_to_the_strongest_free_model(make_services):
    s, fake = make_services([spec("weak", "weak", quality=5), spec("strong", "strong", quality=8)])
    t = await run_chat(s, "объясни рекурсию")
    assert "answer from strong" in t["result"]
    fake.behaviour["strong"] = "quota"
    t = await run_chat(s, "а теперь хвостовую рекурсию")
    assert t["status"] == "completed" and "answer from weak" in t["result"]
