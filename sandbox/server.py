"""Sandbox command runner for Wayne's coding agent.

Runs in its own container with no secrets: only the project workspaces are mounted at /work. The bot
sends POST /run {"cwd": "<dir under /work>", "cmd": "...", "timeout": 120} with the shared token and gets
{"code", "stdout", "stderr"} back (truncated). Standard library only.
"""
from __future__ import annotations

import hmac
import json
import os
import subprocess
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


def run(cwd: str, cmd: str, timeout: float) -> dict:
    where = (ROOT / cwd).resolve()
    if ROOT not in where.parents and where != ROOT:
        return {"code": -1, "stdout": "", "stderr": "cwd outside /work"}
    where.mkdir(parents=True, exist_ok=True)
    os.makedirs("/tmp/home", exist_ok=True)
    try:
        p = subprocess.run(["bash", "-lc", cmd], cwd=where, env=CLEAN_ENV, capture_output=True, text=True,
                           timeout=min(float(timeout), MAX_TIMEOUT))
        return {"code": p.returncode, "stdout": p.stdout[-MAX_OUT:], "stderr": p.stderr[-MAX_OUT:]}
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"")[-MAX_OUT:] if isinstance(e.stdout, bytes) else (e.stdout or "")[-MAX_OUT:]
        return {"code": -9, "stdout": out if isinstance(out, str) else out.decode(errors="replace"),
                "stderr": f"timeout after {timeout}s"}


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
