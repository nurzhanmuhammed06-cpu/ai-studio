# KARA — guide for coding agents (Claude Code, Antigravity, GitHub Copilot, ChatGPT/Codex)

Read this first, then `docs/HANDOFF.md` (architecture and history, in Russian). In a self-improvement cycle you
work in a copy of KARA's sources; the change you leave there becomes a patch that is examined, reviewed,
deployed and watched, and rolled back if it makes things worse.

## What KARA is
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
6. KARA's tools (same MCP server): `server` runs a command on the real server (looking is free, changes ask
   the owner «Да»), `windows` (PowerShell), `gpu_python` (Python on a GPU), `bruce_chat` (talk to the live bot
   to check your change), `wait` (wait for a task they started). Use `run` (sandbox) for code and tests;
   use `server` only for what needs the real server, and never read or print `.env` or keys (docs/19-hands.md).

## Working as the main developer (the owner talks to you through KARA's chat)
- The owner writes in the web chat or Telegram («добавь себе …», «исправь …», `/upgrade now текст`); each request
  becomes a plan item and a cycle where you are the developer. Read the request literally; if it is unclear, do the
  smallest useful part and say in the report what you need from the owner.
- Web app look (the owner, 06.12.2026): **no emoji** anywhere in `app/webui/` (use words, ✓ ✕ ↑ ↓ or inline SVG; `tests/test_webui_style.py` checks), **no bottom tab bar** on phones (the menu ☰ opens the sidebar), new screens go into the sidebar menu (`#nav`) under its sections. The assistant's name is the owner's choice (`app/persona.py`): write «KARA» in UI texts, the page replaces it.
- How many tasks run at once is `app/parallel.py` (work modes); never start background work that ignores `parallel.background_allowed()`.
- Web app changes: `tests/test_webui_e2e.py` clicks every screen in Chromium. Add a browser test for any new
  button, screen or flow, and run it (`bash .upgrade/exam.sh tests/test_webui_e2e.py`; skipped where the
  sandbox has no Chromium — then say so in the report).
- After your change is deployed, check it on the live bot with `bruce_chat` (e.g. `/status`, the new command) and
  look at the server with `server` (`docker compose logs --tail 100 studio`).
- New machines: the owner runs `/workers add <name>` and pastes one PowerShell line on the new Windows machine
  (worker/install.ps1 with a one-time code, app/enroll.py). On a machine that is already a worker you can install
  programs or update the worker with `windows`. Never print WORKER_TOKEN or any key.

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

## Self-improvement «подряд» and hotfixes
- Several upgrade cycles may run at once: never assume a single active cycle — use `upgrade.active_cycles(db)`;
  deploys go one at a time through `upgrade.deploy_blocker`.
- A task that falls on a bug in KARA's code may be WAITING on a fix cycle (`checkpoint.hotfix`); the executor wakes
  it through `tasks.wake_waiters`, `bugs.release_waiters` is the safety net.
