"""Level 2 of docs/20-freedom-plan.md: the live self-check reports every part, and one broken part does not
stop the others."""
from app import selftest

from .conftest import FakeLLM, spec


class FakeSandbox:
    enabled = True

    def __init__(self, out="3.13.1\nffmpeg\n1\n", code=0):
        self.out, self.code = out, code

    async def run(self, cwd, cmd, timeout=120):
        return {"code": self.code, "stdout": self.out, "stderr": "boom"}


async def test_selftest_reports_each_part(make_services):
    s, _ = make_services([spec("p", "p")], FakeLLM(responder=lambda m: "ок"))
    s.manager.sandbox = FakeSandbox()
    res = {name: (st, detail) for st, name, detail in await selftest.run(s)}
    assert set(res) == {n for n, _ in selftest.CHECKS}
    assert res["база данных"][0] == "ok"
    assert res["песочница"] == ("ok", "Python 3.13.1, ffmpeg есть, браузер есть")
    assert res["модели"][0] == "ok" and "p" in res["модели"][1]
    assert res["рабочие"][0] == "warn"
    assert res["службы сервера"][0] == "warn" and "НЕ установлено" in res["службы сервера"][1]
    text = selftest.report(list((st, n, d) for n, (st, d) in res.items()))
    assert text.startswith("⚠️ Самопроверка") and "✅ база данных" in text


async def test_a_broken_part_is_a_failed_check_not_a_crash(make_services):
    s, _ = make_services([spec("p", "p")], FakeLLM({"p": "fail"}))
    s.manager.sandbox = FakeSandbox(out="3.13.1\n0\n")
    res = {name: (st, detail) for st, name, detail in await selftest.run(s, skip=("веб и интерфейс",))}
    assert res["песочница"][0] == "warn" and "браузер НЕТ" in res["песочница"][1]
    assert res["модели"][0] == "fail"           # every model failed: reported, the other checks still ran
    assert res["саморефлексия"][0] == "ok"
    assert "❌ модели" in selftest.report([(st, n, d) for n, (st, d) in res.items()])
