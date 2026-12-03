# Bruce — guide for coding agents (Claude Code, Antigravity, GitHub Copilot, ChatGPT/Codex)

Read this first, then `docs/HANDOFF.md` (architecture and history, in Russian). In a self-improvement cycle you
work in a copy of Bruce's sources; the change you leave there becomes a patch that is examined, reviewed,
deployed and watched, and rolled back if it makes things worse.

## What Bruce is
An autonomous AI studio the owner drives from Telegram and a web app: Python 3.13, asyncio, aiogram 3, aiohttp,
SQLite (WAL). One process (`app/main.py`) runs the bot, the web app, the task executor and background loops.
The owner speaks Russian: every text the owner sees (bot replies, web UI, notifications) is in Russian.

## Map
- `app/services.py` — builds everything (`build_services`): start here to see how parts connect.
- `app/tasks.py` + `app/executor.py` — persistent task queue; handlers by task kind; exceptions `Deferred`,
  `Suspend`, `NeedsApproval`, `PermanentError`.
- `app/manager.py` — chat and planning; `_ask(...)` picks a model (`app/router/`, models in `data/models.yaml`).
- `app/intent.py` → `app/dispatch.py` — plain messages become tasks (kinds: chat, code, deep, fix, improve…).
- `app/bot.py` (Telegram), `app/web.py` + `app/webui/` (web app; `/api/...` routes, one-page UI).
- `app/coder.py` + `app/cli_agents.py` — coding agents; `app/sandbox_mcp.py` — your terminal.
- `app/upgrade.py` — self-improvement (upgrade control); `app/bugs.py` — bug control; `app/bug_finder.py`.
- `app/memory.py`, `app/awareness.py` — dialog memory, system state for prompts.
- `scripts/wayne_updater.sh` — the host-side updater (build, start, rollback); `sandbox/` — the sandbox server.
- `tests/` — pytest; `tests/conftest.py` has `make_services`, `FakeLLM`, `spec` for tests without real models.

## How to work
1. Find the code involved (`grep`), read it and its tests before changing anything.
2. Make the change in the style of the surrounding code: small functions, comments only where the reason is
   not obvious, Russian for owner-facing text, English for code and comments.
3. Add or update a test that fails without your change and passes with it.
4. Run the tests in the terminal (tool `run`): `bash .upgrade/exam.sh install` once, then
   `bash .upgrade/exam.sh tests/test_x.py` for the tests you touched, then `bash .upgrade/exam.sh` for all.
   Fix and repeat until everything passes. Never claim tests passed if you did not run them.
5. Keep the change focused: one improvement, not a rewrite. Do not touch `.upgrade/`.
6. Bruce's tools (same MCP server): `server` runs a command on the real server (looking is free, changes ask
   the owner «Да»), `windows` (PowerShell), `gpu_python` (Python on a GPU), `bruce_chat` (talk to the live bot
   to check your change), `wait` (wait for a task they started). Use `run` (sandbox) for code and tests;
   use `server` only for what needs the real server, and never read or print `.env` or keys (docs/19-hands.md).

## Rules (the reviewer rejects changes that break them)
- Never weaken, skip or delete existing tests to make them pass; fix the code.
- Never put keys, tokens, passwords or personal data into code, logs, tests or prompts. Secrets live only in
  `.env` on the server (`app/config.py` reads them); the coding agents never get them.
- No captcha solving or bypassing, no rotating many accounts to dodge limits, no evading providers' terms.
- Nothing that spends the owner's money, publishes or sends in the owner's name without the owner's «Да»
  (approval buttons, `NeedsApproval`).
- Keep the safety nets working: the exam, the review, the canary and rollback in `app/upgrade.py`, the
  updater's checks in `scripts/wayne_updater.sh`, the owner's stop (`/upgrade off`, emergency stop).
- Do not swallow errors to hide a bug (`except Exception: pass`); bug control needs to see them.
