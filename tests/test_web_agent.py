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


@pytest.mark.skipif(not CHROME, reason="needs Chromium")
async def test_text_captcha_goes_to_owner_and_page_stays_open(make_services, tmp_path, monkeypatch):
    import asyncio
    import app.web_agent as wa
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    monkeypatch.setattr(wa, "CAPTCHA_POLL_S", 0.05)
    page = tmp_path / "cap.html"
    # a fresh random code on every load: the owner's answer only fits if the page was kept open
    page.write_text("""<html><body><h1>Вход</h1>
<canvas id=captcha-img width=120 height=40></canvas>
<input name=captcha placeholder="Код с картинки">
<script>window.code = String(Math.random()).slice(2, 7);
document.getElementById('captcha-img').getContext('2d').fillText(window.code, 10, 25);</script>
<button onclick="document.body.insertAdjacentHTML('beforeend', document.querySelector('[name=captcha]').value === window.code ? '<p>Код верный</p>' : '<p>Код неверный</p>')">Проверить</button>
</body></html>""", encoding="utf-8")
    script = [{"action": "goto", "url": page.as_uri()},
              {"action": "click", "index": 1, "why": "проверить код"},
              {"action": "done", "answer": "Готово"}]
    step = {"n": 0}
    seen = []

    def responder(messages):
        seen.append(messages[-1]["content"])
        a = script[min(step["n"], len(script) - 1)]
        step["n"] += 1
        return json.dumps(a, ensure_ascii=False)

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    asked = []
    agent = s.executor.handlers["web"].__self__
    agent.allow_file = True

    async def notify(task):
        if task.get("input_request"):
            asked.append(task)
            # the owner reads the picture and types the code back (here: read it from the open page)
            code = await state["page"].evaluate("window.code")
            approvals.provide(s.tasks, task["id"], code)
    s.executor.notify = notify
    state = {}
    real_do = agent._do

    async def spy_do(pg, action, el):
        state["page"] = pg
        return await real_do(pg, action, el)
    agent._do = spy_do

    tid = s.tasks.create("войди", kind="web", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle(20)
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert len(asked) == 1 and Path(asked[0]["input_request"]["image"]).exists()
    assert "капча: ввёл текст" in t["result"]
    assert "Код верный" in seen[-1]


@pytest.mark.skipif(not CHROME, reason="needs Chromium")
async def test_interactive_captcha_stops_instead_of_clicking(make_services, tmp_path, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    page = tmp_path / "rc.html"
    page.write_text('<html><body><form><div class="g-recaptcha" data-sitekey="x" style="width:300px;height:80px">'
                    '</div><button>Отправить</button></form></body></html>', encoding="utf-8")
    calls = {"n": 0}

    def responder(messages):
        calls["n"] += 1
        return json.dumps({"action": "goto", "url": page.as_uri()})

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    s.executor.handlers["web"].__self__.allow_file = True
    tid = s.tasks.create("отправь форму", kind="web", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle(20)
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "не робот" in t["result"] and "Капчи я не прохожу" in t["result"]
    assert calls["n"] == 1  # stopped right after the captcha appeared, no 20 wasted steps
