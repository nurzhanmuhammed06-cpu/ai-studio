"""Deepnote (app/deepnote.py) against a fake API: project/notebook/block made once, code written, run polled,
text, errors and pictures come back; the key goes only in the Authorization header."""
from __future__ import annotations

import base64
import socket

from aiohttp import web

from app import deepnote
from app.agent_tools import AgentTools

from .conftest import spec

PNG = b"\x89PNG\r\n\x1a\nfake"


def fake_api(calls: list):
    state = {"n": 0, "code": ""}

    async def handle(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer dn-key"
        body = await request.json() if request.can_read_body else {}
        calls.append((request.method, request.path))
        p = request.path
        if p == "/v2/projects":
            return web.json_response({"id": "proj1"})
        if p == "/v2/notebooks":
            assert body["projectId"] == "proj1"
            return web.json_response({"id": "nb1"})
        if p == "/v2/blocks":
            return web.json_response({"id": "blk1"})
        if p == "/v2/blocks/blk1":
            state["code"] = body["content"]
            return web.json_response({})
        if p == "/v2/runs":
            assert body == {"notebookId": "nb1", "detached": True, "machineType": "lake"}
            return web.json_response({"runId": "run1"})
        if p == "/v2/runs/run1":
            state["n"] += 1
            if state["n"] < 2:
                return web.json_response({"run": {"status": "running", "snapshotStatus": "pending"}})
            if "boom" in state["code"]:
                return web.json_response({"run": {"status": "error", "snapshotStatus": "available", "snapshotBlocks": [
                    {"outputs": [{"output_type": "error", "ename": "ValueError", "evalue": "boom"}]}]}})
            assert request.query.get("fullOutputs") == "true"
            return web.json_response({"run": {"status": "success", "snapshotStatus": "available", "snapshotBlocks": [
                {"outputs": [{"output_type": "stream", "name": "stdout", "text": ["42\n"]},
                             {"output_type": "display_data",
                              "data": {"image/png": base64.b64encode(PNG).decode(), "text/plain": "<Figure>"}}]}]}})
        return web.json_response({"error": "nope"}, status=404)

    app = web.Application()
    app.router.add_route("*", "/v2/{tail:.*}", handle)
    return app, state


async def _serve(app) -> tuple[web.AppRunner, str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}/v2"


def test_outputs_text_reads_jupyter_outputs():
    text, images, err = deepnote.outputs_text([{"outputs": [
        {"output_type": "stream", "text": "a\n"}, {"output_type": "execute_result", "data": {"text/plain": ["7"]}},
        {"output_type": "error", "ename": "KeyError", "evalue": "'x'"}]}])
    assert text == "a\n7\nKeyError: 'x'\n" and images == [] and err


async def test_run_creates_once_and_returns_text_and_pictures(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    calls: list = []
    runner, url = await _serve(fake_api(calls)[0])
    try:
        dn = deepnote.Deepnote("dn-key", s.db, api=url, poll=0.01)
        r = await dn.run("print(6*7)")
        assert r["status"] == "success" and r["text"] == "42\n" and r["images"] == [PNG] and not r["error"]
        assert s.db.get_setting("deepnote_block") == "blk1"
        calls.clear()
        r = await dn.run("raise ValueError('boom')")
        assert r["error"] and "ValueError: boom" in r["text"]
        assert ("POST", "/v2/projects") not in calls and ("POST", "/v2/blocks") not in calls  # made only once
        paths = deepnote.save_images(tmp_path, "7", [PNG])
        assert paths and open(paths[0], "rb").read() == PNG
    finally:
        await runner.cleanup()


async def test_agent_tool_needs_the_key_and_reports(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    tools = AgentTools(s, 0)
    text, failed = await tools.deepnote_python({"code": "print(1)"}, None)
    assert failed and "DEEPNOTE_API_KEY" in text
    calls: list = []
    runner, url = await _serve(fake_api(calls)[0])
    try:
        monkeypatch.setattr(s.settings, "deepnote_api_key", "dn-key", raising=False)
        monkeypatch.setattr(deepnote, "API", url)
        tools.deepnote = deepnote.Deepnote("dn-key", s.db, api=url, poll=0.01)
        text, failed = await tools.deepnote_python({"code": "print(6*7)"}, None)
        assert not failed and "42" in text and "plot1.png" in text and "dn-key" not in text
    finally:
        await runner.cleanup()
