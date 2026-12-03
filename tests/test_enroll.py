"""A new Windows machine joins in one line: /workers add gives a one-time code, never the worker token."""
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import enroll, web
from app.worker_api import make_app

from .conftest import OWNER, spec


@pytest.mark.asyncio
async def test_new_machine_joins_with_a_one_time_code(make_services, settings, monkeypatch):
    settings.worker_token = "the-real-worker-token-123"
    monkeypatch.setenv("WORKER_API_BIND", "100.64.1.2")
    s, _ = make_services([spec("p", "p")])
    reply, _ = web.service_command(s, OWNER, "workers", "add home-pc", "web:test")
    assert "-Core http://100.64.1.2:8787" in reply and "-Name home-pc" in reply and "install.ps1" in reply
    assert "the-real-worker-token-123" not in reply  # the token itself never goes into a chat
    code = reply.split("-Enroll ")[1].split()[0]
    c = TestClient(TestServer(make_app(s.workers, settings.worker_token, None)))
    await c.start_server()
    try:
        assert (await c.post("/worker/enroll", json={"code": "guess"})).status == 403
        r = await c.post("/worker/enroll", json={"code": code})
        assert r.status == 200 and (await r.json()) == {"token": "the-real-worker-token-123", "name": "home-pc"}
        assert (await c.post("/worker/enroll", json={"code": code})).status == 403  # used up
    finally:
        await c.close()
    # expired codes do not work
    old = enroll.issue(s.db, "x", now=1000)
    assert enroll.redeem(s.db, old) is None


def test_add_explains_what_is_missing(make_services, settings, monkeypatch):
    monkeypatch.delenv("WORKER_API_BIND", raising=False)
    s, _ = make_services([spec("p", "p")])
    assert "WORKER_TOKEN" in enroll.command(s, "add pc")
    settings.worker_token = "t"
    assert "WORKER_API_BIND" in enroll.command(s, "add pc")
    assert "латиница" in enroll.command(s, "add плохое;имя")
