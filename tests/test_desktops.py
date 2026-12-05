"""Remote desktops («Машины»): Guacamole tickets, Tailscale-only access, the /desk/ proxy (HTTP and WebSocket)."""
import pytest
from aiohttp import WSMsgType, web as aweb
from aiohttp.test_utils import TestServer

from app import desktops as dk

from .test_web import H, client, login  # noqa: F401 - the web app fixture

KEY = "00112233445566778899aabbccddeeff"


def test_ticket_is_signed_encrypted_and_short_lived(settings):
    settings.win_rdp_host, settings.win_rdp_user, settings.win_rdp_password = "100.1.2.3", "kara", "s3cret!"
    d = dk.find(settings, "windows")
    data = dk.ticket(d, KEY, now=1000)
    assert "s3cret" not in data and "kara" not in data  # encrypted, not just encoded
    body = dk.read_ticket(data, KEY)
    conn = body["connections"]["windows"]
    assert conn["protocol"] == "rdp" and body["expires"] == (1000 + dk.OPEN_TTL_S) * 1000
    assert conn["parameters"]["hostname"] == "100.1.2.3" and conn["parameters"]["password"] == "s3cret!"
    with pytest.raises(ValueError):
        dk.read_ticket(data, "ff" * 16)  # another key: Guacamole refuses it


def test_machines_name_what_is_missing_never_values(settings):
    ms = {m.id: m for m in dk.machines(settings)}
    assert ms["windows"].missing == ["WIN_RDP_HOST", "WIN_RDP_USER", "WIN_RDP_PASSWORD"]
    assert ms["a1"].missing == ["DESKTOP_VNC_PASSWORD"] and "aws" not in ms
    settings.desktop_vnc_password, settings.aws_desktop_host = "pw123456", "100.9.9.9"
    ms = {m.id: m for m in dk.machines(settings)}
    assert not ms["a1"].missing and ms["aws"].password == "pw123456" and ms["aws"].protocol == "vnc"
    assert "password" not in ms["aws"].public()
    assert dk.from_tailnet("100.82.24.54") and dk.from_tailnet("127.0.0.1")
    assert not dk.from_tailnet("172.18.0.5") and not dk.from_tailnet("8.8.8.8") and not dk.from_tailnet(None)


@pytest.mark.asyncio
async def test_desktops_open_only_over_tailscale_and_proxy_guacamole(client, monkeypatch):  # noqa: F811
    c, s, _ = client
    st = s.settings
    seen = {}

    async def page(request):  # a stand-in for Guacamole
        seen["cookie"] = request.headers.get("Cookie")
        if request.path == "/desk":
            raise aweb.HTTPFound(str(request.url.origin()) + "/desk/")
        return aweb.Response(text="guac:" + request.path_qs, headers={"X-Frame-Options": "DENY"})

    async def tunnel(request):
        ws = aweb.WebSocketResponse(protocols=("guacamole",))
        await ws.prepare(request)
        async for msg in ws:
            await ws.send_str("echo:" + msg.data)
        return ws
    guac = aweb.Application()
    guac.add_routes([aweb.get("/desk/websocket-tunnel", tunnel), aweb.get("/desk{tail:.*}", page)])
    gs = TestServer(guac)
    await gs.start_server()
    try:
        assert (await c.get("/desk/")).status == 403  # not logged in
        await login(c)
        r = await (await c.get("/api/desktops")).json()
        assert [d["id"] for d in r["desktops"]] == ["windows", "a1"] and r["tailnet"] and not r["gateway"]
        assert (await c.post("/api/desktops/windows/open", headers=H)).status == 409  # no gateway yet
        st.guac_json_key, st.guac_url = KEY, str(gs.make_url("")).rstrip("/")
        r = await c.post("/api/desktops/windows/open", headers=H)
        assert r.status == 409 and "WIN_RDP_HOST" in (await r.json())["error"]
        st.win_rdp_host, st.win_rdp_user, st.win_rdp_password = "100.1.2.3", "kara", "pw"
        url = (await (await c.post("/api/desktops/windows/open", headers=H)).json())["url"]
        assert url.startswith("/desk/#/?data=")
        from urllib.parse import unquote
        assert dk.read_ticket(unquote(url.split("data=", 1)[1]), KEY)["connections"]["windows"]
        # the proxy: the page, the redirect rewritten to our own path, no KARA cookie for Guacamole
        r = await c.get("/desk/app.js?x=1")
        assert r.status == 200 and await r.text() == "guac:/desk/app.js?x=1" and "X-Frame-Options" not in r.headers
        assert not seen["cookie"]
        r = await c.get("/desk", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/desk/"  # rewritten to KARA's own address
        async with c.ws_connect("/desk/websocket-tunnel", protocols=("guacamole",)) as ws:
            await ws.send_str("4.sync;")
            msg = await ws.receive()
            assert msg.type == WSMsgType.TEXT and msg.data == "echo:4.sync;"
        # through the public domain (not a Tailscale peer): nothing opens
        monkeypatch.setattr(dk, "from_tailnet", lambda _remote: False)
        assert (await c.post("/api/desktops/windows/open", headers=H)).status == 403
        assert (await c.get("/desk/")).status == 403
        # …until this browser is unlocked by a one-time code sent to the owner's Telegram
        import re
        sent = []

        class Bot:
            async def send_message(self, chat, text):
                sent.append((chat, text))
        s.bot = Bot()
        assert (await (await c.post("/api/desktops/unlock", json={}, headers=H)).json())["sent"]
        code = re.search(r"\b(\d{6})\b", sent[0][1]).group(1)
        assert (await c.post("/api/desktops/unlock", json={}, headers=H)).status == 429  # not a new code at once
        bad = "000000" if code != "000000" else "111111"
        assert (await c.post("/api/desktops/unlock", json={"code": bad}, headers=H)).status == 403
        assert not (await (await c.get("/api/desktops")).json())["unlocked"]
        assert (await c.post("/api/desktops/unlock", json={"code": code}, headers=H)).status == 200
        assert (await (await c.get("/api/desktops")).json())["unlocked"]
        assert (await c.post("/api/desktops/windows/open", headers=H)).status == 200
        assert (await c.get("/desk/app.js")).status == 200
        assert (await c.post("/api/desktops/unlock", json={"code": code}, headers=H)).status == 400  # used once
        assert code not in sent[-1][1] and "12 часов" in sent[-1][1]
        c.session.cookie_jar.clear()  # logged out: the desktop cookie alone opens nothing
        assert (await c.get("/desk/app.js")).status == 403
    finally:
        await gs.close()


async def test_reachability_is_checked_at_most_once_a_minute(monkeypatch):
    calls = []

    async def probe(host, port, timeout=2.0):
        calls.append(host)
        return True
    monkeypatch.setattr(dk, "reachable", probe)
    dk._SEEN.clear()
    assert await dk.reachable_cached("100.1.1.1", 5901) and await dk.reachable_cached("100.1.1.1", 5901)
    assert calls == ["100.1.1.1"]
    monkeypatch.setattr(dk.time, "time", lambda: 10 ** 10)
    await dk.reachable_cached("100.1.1.1", 5901)
    assert len(calls) == 2

