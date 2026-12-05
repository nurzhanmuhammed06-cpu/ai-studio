"""The coding agents' terminal: a tiny MCP server (stdio, standard library only) with one tool, `run`.

Claude Code, ChatGPT (Codex) and Antigravity start it as their MCP server. Every command goes to KARA's
isolated sandbox container (no secrets, only the project folders), in the agent's own project folder, so
the agents can run tests, install packages and read errors like a developer at a terminal, while the bot's
keys stay out of reach.

    python sandbox_mcp.py <config.json>     # {"url": ..., "token": ..., "cwd": "<folder under projects>"}

With {"bruce": {"url", "token"}, "task": id, "agent": name} in the config it also offers KARA's own tools
(app/agent_tools.py): `server`, `env`, `windows`, `gpu_python`, `kaggle`, `deepnote_python`, `ask_owner`, `bruce_chat` and `wait`.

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
        "servers only with `timeout N ...` or in the background. Default timeout 120 s, at most 600 s. "
        "KARA's own full documentation and source code (a read-only copy, no secrets) is at /work/_kara: start "
        "with `cat /work/_kara/INDEX.md`, search with `grep -rn`."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "bash command, e.g. `python -m pytest -q`"},
            "timeout": {"type": "number", "description": "seconds, default 120, max 600"},
        },
        "required": ["command"],
    },
}


BRUCE_TOOLS = [
    {"name": "server", "description": (
        "Run a bash command on KARA's SERVER itself (outside Docker, as the server's user, in the repository "
        "folder): docker compose ps/logs/restart, disk, git, systemctl, apt via sudo. Looking (logs, status, disk) "
        "runs at once; anything that changes the server first asks the owner «Да» in Telegram and the web app "
        "(may take minutes; if it is not answered in time you get a task id for `wait`). Keys in the output are "
        "masked. Never print or copy .env or keys. Prefer `run` (sandbox) for code and tests."),
     "inputSchema": {"type": "object", "properties": {
         "command": {"type": "string"}, "timeout": {"type": "number", "description": "seconds, default 120"}},
         "required": ["command"]}},
    {"name": "env", "description": (
        "Keys in the server's .env. action=list: the NAMES of the variables (values are hidden unless the owner "
        "switched on /agents secrets). action=set with name and value: asks the owner «Да» and writes the key into "
        ".env, then KARA restarts (a minute). Never print a key value into reports, commits or logs."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "set"]}, "name": {"type": "string"},
         "value": {"type": "string"}}, "required": ["action"]}},
    {"name": "windows", "description": (
        "Run a PowerShell command on the Windows machine (Azure VM or the owner's allowed laptop): Unity, "
        "Blender, Windows tests. The VM is switched on if needed (a few minutes)."),
     "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
    {"name": "gpu_python", "description": (
        "Run Python 3 code on a GPU (Kaggle T4/P100, CUDA, torch preinstalled; pip install allowed). Files the "
        "code writes into ./out are returned and saved. Starting the GPU takes 3-8 minutes."),
     "inputSchema": {"type": "object", "properties": {
         "code": {"type": "string"}, "timeout": {"type": "number", "description": "seconds, default 1800"}},
         "required": ["code"]}},
    {"name": "kaggle", "description": (
        "The Kaggle GPU and the big local model on it (Qwen 3.5 35B-A3B on 2x T4): `status` (is the GPU up, the "
        "model's state, GPU hours used this week of ~30, the model's weekly cap); `start` switches the GPU on "
        "and loads the model (3-8 min + 5-10 min); `stop` switches the GPU off so the quota is not spent; `ask` "
        "sends `prompt` to the model (only when it is running) and returns its answer and speed."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "start", "stop", "ask"]}, "prompt": {"type": "string"}},
         "required": ["action"]}},
    {"name": "deepnote_python", "description": (
        "Run Python 3 code on a Deepnote CPU machine with 5 GB RAM (2 vCPU, pandas/numpy/matplotlib preinstalled, "
        "pip install allowed): for data too big for this sandbox. Printed text and shown plots (PNG) come back. "
        "No GPU. The first run after a pause starts the machine (about a minute)."),
     "inputSchema": {"type": "object", "properties": {
         "code": {"type": "string"}, "timeout": {"type": "number", "description": "seconds, default 900"}},
         "required": ["code"]}},
    {"name": "ask_owner", "description": (
        "Ask the owner for something only he can give, when you cannot get it yourself: kind=secret (an API key: "
        "env = the variable name, it goes straight into the server's .env, you never see it), kind=login (a login "
        "and password: saved as <env>_LOGIN and <env>_PASSWORD), kind=action (something he must do himself, e.g. "
        "switch on a plan or confirm an email: put the steps into `how`), kind=text (a question), kind=choice "
        "(with `options`). Give a clear `title` and `why`. He gets a card in the web app and a Telegram notice. "
        "`wait` seconds waits for the answer (max 900); action=status with `id` checks it later."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["ask", "status"]},
         "kind": {"type": "string", "enum": ["secret", "login", "action", "text", "choice"]},
         "title": {"type": "string"}, "why": {"type": "string"}, "how": {"type": "string"},
         "env": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}},
         "wait": {"type": "number"}, "id": {"type": "integer"}}}},
    {"name": "bruce_chat", "description": (
        "Write a message to the LIVE running KARA, as the owner would in chat (commands like /status, /tasks, "
        "/help or a normal request), and get his answer: use it to check that a change works in the real bot. "
        "Tasks it starts really run. Commands that change permissions, keys or KARA's settings are refused. "
        "`wait` (seconds) waits for the task it started."),
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"}, "wait": {"type": "number"}}, "required": ["text"]}},
    {"name": "wait", "description": "Wait for a task id returned by server/windows/gpu_python/bruce_chat.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "integer"}, "timeout": {"type": "number", "description": "seconds, default 600"}},
         "required": ["id"]}},
]
BRUCE_NAMES = {t["name"] for t in BRUCE_TOOLS}


def tools(cfg: dict) -> list[dict]:
    return [TOOL] + (BRUCE_TOOLS if cfg.get("bruce") else [])


def call_bruce(cfg: dict, name: str, args: dict) -> tuple[str, bool]:
    b = cfg["bruce"]
    body = json.dumps({**args, "task": cfg.get("task"), "agent": cfg.get("agent")}).encode()
    req = urllib.request.Request(b["url"].rstrip("/") + "/tool/" + name, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": b["token"]})
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:  # noqa: S310 — KARA's own localhost URL
            res = json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"KARA недоступен: {e}", True
    return str(res.get("text") or ""), bool(res.get("failed"))


def report(cfg: dict, text: str) -> None:
    """Tell KARA what the agent just did (shown live in the task's progress). Never fails the tool."""
    b, task = cfg.get("bruce"), cfg.get("task")
    if not b or not task:
        return
    body = json.dumps({"task": task, "agent": cfg.get("agent"), "text": f"{cfg.get('agent') or 'агент'}: {text}"})
    req = urllib.request.Request(b["url"].rstrip("/") + "/tool/note", data=body.encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": b["token"]})
    try:
        urllib.request.urlopen(req, timeout=3).close()  # noqa: S310 — KARA's own localhost URL
    except (urllib.error.URLError, OSError, ValueError):
        pass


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
        result = {"tools": tools(cfg)}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name == "run":
            text, failed = run(cfg, str(args.get("command", "")), args.get("timeout", 120))
            report(cfg, f"$ {str(args.get('command', ''))[:300]} → {text.splitlines()[0] if text else ''}")
        elif name in BRUCE_NAMES and cfg.get("bruce"):
            text, failed = call_bruce(cfg, name, args)
            if name != "wait":
                what = (f"{args.get('action')} {args.get('name') or ''}" if name == "env"  # never the value
                        else str(args.get('command') or args.get('text') or '')[:200] or 'код')
                report(cfg, f"{name}: {what}"
                            f" → {'ошибка' if failed else 'ok'}")
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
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
