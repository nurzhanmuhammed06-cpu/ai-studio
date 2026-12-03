"""The coding agents' terminal: a tiny MCP server (stdio, standard library only) with one tool, `run`.

Claude Code, ChatGPT (Codex) and Antigravity start it as their MCP server. Every command goes to Bruce's
isolated sandbox container (no secrets, only the project folders), in the agent's own project folder, so
the agents can run tests, install packages and read errors like a developer at a terminal, while the bot's
keys stay out of reach.

    python sandbox_mcp.py <config.json>     # {"url": ..., "token": ..., "cwd": "<folder under projects>"}

The config file is written per run with mode 0600 and deleted afterwards (app/cli_agents.Terminal).
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

PROTOCOL = "2025-06-18"
MAX_TIMEOUT = 600
OUT_LIMIT = 20_000

TOOL = {
    "name": "run",
    "description": (
        "Run a bash command in the project folder inside an isolated Linux sandbox (Python 3, pip, node, npm, "
        "git; internet for package installs). Returns the exit code, stdout and stderr. Use it to run tests, "
        "linters, scripts and builds, install dependencies and inspect errors. Each call is a fresh shell in "
        "the same folder: files persist, environment variables and `cd` do not. No interactive programs; start "
        "servers only with `timeout N ...` or in the background. Default timeout 120 s, at most 600 s."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "bash command, e.g. `python -m pytest -q`"},
            "timeout": {"type": "number", "description": "seconds, default 120, max 600"},
        },
        "required": ["command"],
    },
}


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def run(cfg: dict, command: str, timeout: float = 120) -> tuple[str, bool]:
    timeout = max(1.0, min(float(timeout or 120), MAX_TIMEOUT))
    body = json.dumps({"cwd": cfg["cwd"], "cmd": command, "timeout": timeout}).encode()
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/run", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": cfg["token"]})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 30) as r:  # noqa: S310 — the sandbox's own URL
            res = json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"песочница недоступна: {e}", True
    code = res.get("code")
    out = (res.get("stdout") or "")[-OUT_LIMIT:]
    err = (res.get("stderr") or "")[-OUT_LIMIT:]
    text = f"exit code: {code}\n" + (f"--- stdout ---\n{out}\n" if out else "") + (f"--- stderr ---\n{err}\n" if err else "")
    return text, code != 0


def handle(cfg: dict, msg: dict) -> dict | None:
    """One JSON-RPC message in, the reply out (None for notifications)."""
    mid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
    if mid is None:
        return None  # notifications/initialized and friends
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "bruce-sandbox", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        if params.get("name") != "run":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        args = params.get("arguments") or {}
        text, failed = run(cfg, str(args.get("command", "")), args.get("timeout", 120))
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    elif method in ("resources/list", "prompts/list"):
        result = {method.split("/")[0]: []}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main(argv: list[str]) -> None:
    cfg = load(argv[1])
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(cfg, msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv)
