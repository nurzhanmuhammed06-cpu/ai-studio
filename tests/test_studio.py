"""Deep project: design → approval → milestones built by the coding agent → browser playtest → judge."""
import json
from pathlib import Path

import pytest

from app import approvals
from app.playtest import PlaytestReport
from app.studio import hard_failures, parse_design, parse_verdict

from .conftest import OWNER, FakeLLM, spec

CHROME = "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else ""

GAME = """<!doctype html><html><body style="margin:0;background:#111"><canvas id=c width=640 height=360></canvas>
<script>const c=document.getElementById('c'),x=c.getContext('2d');let px=50,t=0;const keys={};
addEventListener('keydown',e=>keys[e.code]=true);addEventListener('keyup',e=>keys[e.code]=false);
function loop(){t++;if(keys.ArrowRight)px+=4;if(keys.ArrowLeft)px-=4;x.fillStyle='#123';x.fillRect(0,0,640,360);
x.fillStyle='#fc0';x.fillRect(px,200+Math.sin(t/10)*20,40,40);x.fillStyle='#fff';x.fillText('Счёт: '+t,10,20);
requestAnimationFrame(loop)}loop();</script></body></html>"""

DESIGN = {"name": "space-dodge", "title": "Космический уклонист", "pitch": "Уворачивайся от метеоров.",
          "engine": "html5", "controls": ["ArrowLeft", "ArrowRight"], "style": "неон",
          "milestones": [{"title": "Ядро", "goal": "корабль двигается", "criteria": ["корабль виден", "двигается"]},
                         {"title": "Счёт", "goal": "очки", "criteria": ["счёт растёт"]}]}


def test_parsers_and_hard_gates():
    d = parse_design("Вот: " + json.dumps(DESIGN, ensure_ascii=False))
    assert d["name"] == "space-dodge" and len(d["milestones"]) == 2
    with pytest.raises(ValueError):
        parse_design('{"milestones":[{"title":"one","criteria":["x"]}]}')
    assert parse_verdict('{"passed": true, "score": 6}')["passed"] is False  # below the pass score
    assert parse_verdict('{"passed": true, "score": 9, "fixes": ["a"]}')["passed"] is True
    assert hard_failures(PlaytestReport(ok=True, canvas="пустой"), "html5")
    assert hard_failures(PlaytestReport(ok=True, canvas="есть", errors=["pageerror: x is not defined"]), "html5")
    assert hard_failures(PlaytestReport(ok=True, canvas="есть", animates=False, reacts=False), "html5")
    assert not hard_failures(PlaytestReport(ok=True, canvas="есть", animates=True, reacts=None), "html5")


@pytest.mark.skipif(not CHROME, reason="needs Chromium")
async def test_deep_project_end_to_end(make_services, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    judged = {"n": 0}

    def responder(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        if "геймдизайнер" in system:
            return json.dumps(DESIGN, ensure_ascii=False)
        if "агент-программист" in system:
            if "Шаг 1 из" in user:
                return json.dumps({"tool": "write", "path": "index.html", "content": GAME})
            return json.dumps({"tool": "done", "summary": "этап сделан"})
        if "строгий ревьюер" in system:
            return '{"score": 9, "verdict": "ок", "fixes": []}'
        if "QA-лид" in system:
            judged["n"] += 1
            assert "FPS" in user and "Критерии" in user
            if "Этап: Счёт" in user and judged["n"] == 2:  # the second milestone fails once
                return '{"passed": false, "score": 4, "verdict": "нет счёта", "fixes": ["добавь счёт"]}'
            return '{"passed": true, "score": 9, "verdict": "работает", "fixes": []}'
        return "ok"

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    tid = s.tasks.create("сделай игру про космос", kind="deep", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(30)
        t = s.tasks.get(tid)
        assert t["status"] == "waiting" and "Космический уклонист" in t["checkpoint"]["approval"]["question"]
        approvals.decide(s.tasks, tid, "design", True)
        s.executor.wake()
        await s.executor.run_until_idle(90)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    reports = t["checkpoint"]["reports"]
    assert [r["passed"] for r in reports] == [True, True] and reports[1]["rounds"] == 2, reports
    assert Path(t["checkpoint"]["zip"]).exists() and t["checkpoint"]["plan"]["files"]
    progress = [x for x in sent if x.get("progress")]
    assert len(progress) == 2 and all(Path(x["screenshot"]).exists() for x in progress)
    assert "FPS" in progress[0]["progress"]
    children = [x for x in s.tasks.list(limit=50) if x["parent_id"] == tid]
    assert len(children) == 3 and all(c["kind"] == "code" for c in children)
    # the owner hears about milestones from the deep task, not from every sub-task
    from app.bot import notify_owner

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, *a, **k):
            self.sent.append(a)
    bot = Bot()
    for c in children:
        await notify_owner(bot, s, s.tasks.get(c["id"]))
    assert bot.sent == []
    assert "принято 2 из 2" in t["result"]


@pytest.mark.skipif(not CHROME, reason="needs Chromium")
async def test_playtest_tells_live_game_from_blank_frozen_and_broken(tmp_path, monkeypatch):
    from app.playtest import playtest
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)

    async def run(html):
        d = tmp_path / str(abs(hash(html)))
        d.mkdir()
        (d / "index.html").write_text(html, encoding="utf-8")
        return await playtest(d / "index.html", d / "shots", keys=["ArrowRight"], hold_ms=300)

    live = await run(GAME)
    assert live.ok and live.canvas == "есть" and live.animates and live.fps > 10 and not hard_failures(live, "html5")
    blank = await run("<canvas width=300 height=200></canvas>")
    assert blank.canvas == "пустой" and hard_failures(blank, "html5")
    frozen = await run("<canvas id=c width=300 height=200></canvas><script>const x=c.getContext('2d');"
                       "x.fillStyle='red';x.fillRect(10,10,30,30)</script>")
    assert frozen.canvas == "есть" and not frozen.animates and frozen.reacts is False and hard_failures(frozen, "html5")
    broken = await run("<canvas id=c></canvas><script>notDefined()</script>")
    assert any("notDefined" in e for e in broken.errors) and hard_failures(broken, "html5")
    reacting = await run("<canvas id=c width=300 height=200></canvas><script>const x=c.getContext('2d');let p=10;"
                         "function d(){x.fillStyle='#000';x.fillRect(0,0,300,200);x.fillStyle='#0f0';x.fillRect(p,50,20,20)}"
                         "d();addEventListener('keydown',()=>{p+=30;d()})</script>")
    assert reacting.reacts is True and not hard_failures(reacting, "html5")
