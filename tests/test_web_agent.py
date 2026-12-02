import json
from pathlib import Path

import pytest

from app import approvals
from app.web_agent import is_internal, is_risky, parse_action

from .conftest import OWNER, FakeLLM, spec

CHROME = "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else ""


def test_risk_rules():
    assert is_risky({"action": "click"}, {"text": "Отправить заявку", "type": ""})
    assert is_risky({"action": "click"}, {"text": "OK", "type": "submit"})
    assert not is_risky({"action": "click"}, {"text": "Подробнее", "type": ""})
    assert not is_risky({"action": "type", "enter": True}, {"text": "Поиск", "type": "search"})
    assert is_risky({"action": "press", "key": "Enter"}, None)
    with pytest.raises(ValueError):
        parse_action('{"action":"rm -rf"}')
    assert is_internal("http://169.254.169.254/opc/v2/") and is_internal("http://localhost:8080")
    assert is_internal("http://10.0.0.5/") and not is_internal("https://youtube.com/")


@pytest.mark.skipif(not CHROME, reason="needs Chromium")
async def test_agent_asks_before_submit_and_never_types_passwords(make_services, tmp_path, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    page = tmp_path / "form.html"
    page.write_text("""<html><body><h1>Заявка</h1>
<input id=name placeholder="Имя"><input type=password placeholder="Пароль">
<button onclick="document.body.insertAdjacentHTML('beforeend','<p id=ok>Принято!</p>')">Отправить</button>
</body></html>""", encoding="utf-8")
    script = [{"action": "goto", "url": page.as_uri()},
              {"action": "type", "index": 1, "text": "secret"},
              {"action": "type", "index": 0, "text": "Мухаммед"},
              {"action": "click", "index": 2, "why": "отправить форму"},
              {"action": "done", "answer": "Форма отправлена, на странице «Принято!»"}]
    step = {"n": 0}

    def responder(messages):
        a = script[min(step["n"], len(script) - 1)]
        step["n"] += 1
        return json.dumps(a, ensure_ascii=False)

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    s.executor.handlers["web"].__self__.allow_file = True
    tid = s.tasks.create("заполни форму", kind="web", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    t = s.tasks.get(tid)
    assert t["status"] == "waiting", t["error"]
    assert "Отправить" in sent[-1]["approval"]["question"]
    assert "отказ: поле пароля" in " ".join(t["checkpoint"]["log"])

    approvals.decide(s.tasks, tid, t["checkpoint"]["approval"]["key"], True)
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "Форма отправлена" in t["result"]
    assert Path(t["checkpoint"]["screenshot"]).exists()
