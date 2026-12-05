"""HTTP API for remote workers (worker/agent.py). Served only when WORKER_TOKEN is set.

Every call carries `Authorization: Bearer <WORKER_TOKEN>`. The port (WORKER_API_PORT, 8787) is meant to be
reached over Tailscale; the cloud firewall keeps it closed to the internet, and the token is the second lock.

POST /worker/heartbeat  {name, capabilities, info}         → {ok}
POST /worker/lease      {name, capabilities}               → job {id, capability, payload, lease_s} | 204
POST /worker/progress   {name, job_id, text}               → {ok}  (ok=false: the job was taken away, stop)
PUT  /worker/file/{job_id}/{filename}?name=…   raw bytes   → {ok}
GET  /worker/input/{job_id}/{filename}?name=…               → the job's input file (only for its worker)
POST /worker/complete   {name, job_id, ok, result, error}  → {ok}
GET  /worker/agent                                          → worker/agent.py of this Bruce (self-update)
Every /worker/… answer carries X-Bruce-Core (the address workers should use now) and X-Bruce-Agent (the agent
version this Bruce ships): an agent from version 5 moves to a new address and updates itself on its own, so
moving the core to another server needs no work on the workers.
GET  /health                                               → ok (no token)

The same server also serves the web app (app/web.py, its own password) when WEB_PASSWORD is set; the worker
token guards only /worker/… paths.
"""
from __future__ import annotations

import hmac
import logging
import re
from pathlib import Path
from typing import Callable

from aiohttp import web

from .workers import SAFE_NAME, WorkerHub

log = logging.getLogger(__name__)
MAX_UPLOAD = 1024 ** 3  # one file up to 1 GB (a Unity build archive)
AGENT_FILE = Path(__file__).resolve().parents[1] / "worker" / "agent.py"


def agent_version(path: Path = AGENT_FILE) -> str:
    try:
        m = re.search(r'^VERSION = "(\d+)"', path.read_text(encoding="utf-8"), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


def make_app(hub: WorkerHub, token: str, on_change: Callable[[], None] | None = None,
             webapp=None, core_url: str = "") -> web.Application:
    if not token and webapp is None:
        raise ValueError("WORKER_TOKEN is empty")
    version = agent_version()

    @web.middleware
    async def advertise(request: web.Request, handler):
        """The core's current address and agent version on every worker answer (see the module docstring)."""
        resp = await handler(request)
        if request.path.startswith("/worker/") and resp.status != 401:
            if core_url:
                resp.headers["X-Bruce-Core"] = core_url
            if version:
                resp.headers["X-Bruce-Agent"] = version
        return resp

    @web.middleware
    async def auth(request: web.Request, handler):
        if not request.path.startswith("/worker/") or request.path == "/worker/enroll":
            return await handler(request)  # enroll: a one-time code from /workers add stands in for the token
        if not token:
            return web.json_response({"error": "worker api off"}, status=404)
        given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), token.encode()):
            log.warning("worker api: bad token from %s", request.remote)
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    def changed() -> None:
        if on_change:
            try:
                on_change()
            except Exception:  # noqa: BLE001
                log.exception("worker api on_change failed")

    async def body(request: web.Request) -> dict:
        try:
            data = await request.json()
        except Exception as e:  # noqa: BLE001
            raise web.HTTPBadRequest(text="json expected") from e
        name = str(data.get("name") or "")
        if not SAFE_NAME.match(name):
            raise web.HTTPBadRequest(text="bad worker name")
        return data

    def caps(data: dict) -> list[str]:
        return [str(c)[:40] for c in (data.get("capabilities") or []) if str(c).strip()][:20]

    async def heartbeat(request: web.Request):
        d = await body(request)
        hub.heartbeat(d["name"], caps(d), d.get("info") if isinstance(d.get("info"), dict) else {})
        return web.json_response({"ok": True})

    async def lease(request: web.Request):
        d = await body(request)
        info = d.get("info") if isinstance(d.get("info"), dict) else {}
        hub.heartbeat(d["name"], caps(d), info)
        try:
            from .workers import agent_update_job
            agent_update_job(hub, d["name"], caps(d), info, version)
        except Exception:  # noqa: BLE001 — an update offer must never break leasing
            log.exception("agent update job failed")
        job = hub.lease(d["name"], caps(d))
        if job:
            changed()
            return web.json_response(job)
        return web.Response(status=204)

    async def progress(request: web.Request):
        d = await body(request)
        return web.json_response({"ok": hub.progress(int(d.get("job_id") or 0), d["name"], str(d.get("text") or ""))})

    async def upload(request: web.Request):
        name = request.query.get("name", "")
        if not SAFE_NAME.match(name):
            raise web.HTTPBadRequest(text="bad worker name")
        data = await request.read()
        path = hub.save_file(int(request.match_info["job_id"]), name, request.match_info["filename"], data)
        if path is None:
            return web.json_response({"ok": False}, status=409)
        return web.json_response({"ok": True, "size": len(data)})

    async def download(request: web.Request):
        name = request.query.get("name", "")
        if not SAFE_NAME.match(name):
            raise web.HTTPBadRequest(text="bad worker name")
        path = hub.input_file(int(request.match_info["job_id"]), name, request.match_info["filename"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def complete(request: web.Request):
        d = await body(request)
        result = d.get("result") if isinstance(d.get("result"), dict) else {}
        ok = hub.complete(int(d.get("job_id") or 0), d["name"], bool(d.get("ok")), result, str(d.get("error") or ""))
        changed()
        return web.json_response({"ok": ok})

    async def enroll_(request: web.Request):
        from . import enroll
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            data = {}
        hit = enroll.redeem(hub.db, str(data.get("code") or "")) if token else None
        if not hit:
            log.warning("worker api: bad enroll code from %s", request.remote)
            return web.json_response({"error": "код неверный или истёк — /workers add ещё раз"}, status=403)
        changed()
        return web.json_response({"token": token, "name": hit["name"]})

    async def agent_file(_request: web.Request):
        if not AGENT_FILE.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(AGENT_FILE, headers={"Content-Type": "text/x-python"})

    async def health(_request: web.Request):
        return web.Response(text="ok")

    app = web.Application(middlewares=[advertise, auth] + ([webapp.guard] if webapp else []),
                          client_max_size=MAX_UPLOAD)
    if webapp is not None:
        app.add_routes(webapp.routes())
        from .web import WEB_KEY
        app[WEB_KEY] = webapp
    app.add_routes([web.post("/worker/heartbeat", heartbeat), web.post("/worker/lease", lease),
                    web.post("/worker/progress", progress), web.put("/worker/file/{job_id}/{filename}", upload),
                    web.get("/worker/input/{job_id}/{filename}", download),
                    web.post("/worker/complete", complete), web.post("/worker/enroll", enroll_),
                    web.get("/worker/agent", agent_file),
                    web.get("/health", health)])
    return app


async def serve(hub: WorkerHub, token: str, port: int, on_change=None, webapp=None,
                core_url: str = "") -> web.AppRunner:
    runner = web.AppRunner(make_app(hub, token, on_change, webapp, core_url), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("worker api listening on :%s", port)
    return runner
