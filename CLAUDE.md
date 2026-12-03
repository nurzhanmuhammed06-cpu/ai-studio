# Bruce (ai-studio) — notes for Claude Code sessions

- The owner speaks Russian: always answer in Russian.
- Bruce also changes his own code on the server (upgrade control / bug control). The server pushes its HEAD to the
  branch `bruce/self-upgrades` after every self-change, revert or merge (scripts/wayne_updater.sh, `share`).
  **Before starting work**, bring those commits in, so `/update` on the server stays a fast-forward:
  ```
  git fetch origin bruce/self-upgrades && git merge --no-edit FETCH_HEAD   # only if the branch exists
  ```
  Resolve conflicts keeping both intents (Bruce's commits are small, targeted fixes with tests), run the whole suite
  (`python -m pytest -q`), then push the working branch. If the owner says «слей самоулучшения Bruce», do exactly this.
- Tests must stay green; the self-improvement exam runs the same suite on the server.
- Architecture and history: docs/HANDOFF.md. Parallel development: docs/17-parallel.md.
