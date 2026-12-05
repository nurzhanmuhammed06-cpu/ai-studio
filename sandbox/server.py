"""Sandbox command runner for KARA's coding agents.

Runs in its own container with no secrets: only the project workspaces are mounted at /work. The bot
sends POST /run {"cwd": "<dir under /work>", "cmd": "...", "timeout": 120} with the shared token and gets
{"code", "stdout", "stderr"} back (truncated). Standard library only.
"""
from __future__ import annotations

import hmac
import json
import os
import signal
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("SANDBOX_ROOT", "/work")).resolve()
TOKEN = os.environ.get("SANDBOX_TOKEN", "")
MAX_OUT = 12_000
MAX_TIMEOUT = 1800  # the whole test suite with browser tests; agents' long builds
CLEAN_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp/home", "LANG": "C.UTF-8",
             "PYTHONUNBUFFERED": "1", "npm_config_cache": "/tmp/npm",
             "PLAYWRIGHT_BROWSERS_PATH": os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/ms-playwright"),
             "CHROMIUM_PATH": os.environ.get("CHROMIUM_PATH", "/opt/pw-browsers/chromium")}


def _kill_group(pgid: int) -> None:
    """Whatever the command left behind (a browser, a server started with &, a test that hung) dies with it:
    leftovers used to pile up until the container hit pids_limit and every exam failed with «fork: retry»."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(cwd: str, cmd: str, timeout: float) -> dict:
    where = (ROOT / cwd).resolve()
    if ROOT not in where.parents and where != ROOT:
        return {"code": -1, "stdout": "", "stderr": "cwd outside /work"}
    where.mkdir(parents=True, exist_ok=True)
    os.makedirs("/tmp/home", exist_ok=True)
    # output goes to files, not pipes: a leftover holding a pipe open made the call wait for the timeout
    with tempfile.TemporaryFile("w+") as fo, tempfile.TemporaryFile("w+") as fe:
        p = subprocess.Popen(["bash", "-lc", cmd], cwd=where, env=CLEAN_ENV, stdout=fo, stderr=fe, text=True,
                             start_new_session=True)
        try:
            code = p.wait(timeout=min(float(timeout), MAX_TIMEOUT))
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        _kill_group(p.pid)
        if timed_out:
            p.wait()
        fo.seek(0)
        fe.seek(0)
        out, err = fo.read()[-MAX_OUT:], fe.read()[-MAX_OUT:]
    if timed_out:
        return {"code": -9, "stdout": out, "stderr": f"timeout after {timeout}s"}
    return {"code": code, "stdout": out, "stderr": err}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        if self.path != "/run" or not TOKEN or not hmac.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            self.send_response(403)
            self.end_headers()
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        res = run(str(body.get("cwd", "")), str(body.get("cmd", "")), float(body.get("timeout", 120)))
        data = json.dumps(res).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 — health
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8800), Handler).serve_forever()
