#!/usr/bin/env bash
# Host side of /update (runs as root via systemd when var/update/request.json appears; see app/self_update.py).
# Usage: wayne_updater.sh /home/ubuntu/ai-studio ubuntu
# Everything is inside main() so that `git pull` replacing this very file mid-run cannot break the running copy.
set -uo pipefail

main() {
  local REPO="$1" OWNER="$2"
  local U="$REPO/var/update"
  local REQ="$U/request.json" LOG="$U/last.log"
  [ -f "$REQ" ] || exit 0
  rm -f "$REQ"
  : > "$LOG"
  local ID; ID="$(date +%s)-$$"
  git_() { runuser -u "$OWNER" -- git -C "$REPO" "$@"; }
  result() {  # state ok changed rolled_back message
    ID="$ID" STATE="$1" OK="$2" CHANGED="$3" ROLLED="$4" MSG="$5" OLD="${OLD:-}" NEW="${NEW:-}" \
    CHANGES="${CHANGES:-}" LOG="$LOG" python3 - "$U/result.json" <<'PY'
import json, os, sys
e = os.environ
try:
    tail = open(e["LOG"], encoding="utf-8", errors="replace").read()[-3000:]
except OSError:
    tail = ""
data = {"id": e["ID"], "state": e["STATE"], "ok": e["OK"] == "1", "changed": e["CHANGED"] == "1",
        "rolled_back": e["ROLLED"] == "1", "message": e["MSG"], "old": e["OLD"], "new": e["NEW"],
        "changes": [c for c in e["CHANGES"].splitlines() if c], "log_tail": "" if e["OK"] == "1" else tail}
tmp = sys.argv[1] + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
os.replace(tmp, sys.argv[1])
PY
    chown 10001:10001 "$U/result.json" 2>/dev/null || true
  }
  version() {
    git_ log -1 --format='{"rev":"%H","subject":"%s","date":"%cI"}' > "$U/version.json" 2>/dev/null || true
    chown 10001:10001 "$U/version.json" 2>/dev/null || true
  }

  OLD="$(git_ rev-parse HEAD)"; NEW="$OLD"; CHANGES=""
  result running 0 0 0 "обновляюсь"
  local BRANCH; BRANCH="$(git_ rev-parse --abbrev-ref HEAD)"
  if ! git_ fetch origin "$BRANCH" >>"$LOG" 2>&1; then
    result done 0 0 0 "не удалось скачать обновления с GitHub"; exit 0
  fi
  NEW="$(git_ rev-parse FETCH_HEAD)"
  if [ "$OLD" = "$NEW" ]; then
    version; result done 1 0 0 "обновлений нет"; exit 0
  fi
  CHANGES="$(git_ log --format='%s' "$OLD..$NEW" | head -20)"
  if ! git_ merge --ff-only "$NEW" >>"$LOG" 2>&1; then
    NEW="$OLD"; result done 0 0 0 "на сервере есть свои изменения в коде, обновление без них невозможно"; exit 0
  fi
  cd "$REPO" || exit 1
  if ! docker compose build studio sandbox >>"$LOG" 2>&1; then
    git_ reset -q --keep "$OLD" >>"$LOG" 2>&1
    result done 0 1 1 "новая версия не собралась (старая продолжает работать)"; exit 0
  fi
  local T; T="$(date +%s)"
  rm -f "$U/booted"
  docker compose up -d studio sandbox >>"$LOG" 2>&1
  local i b
  for i in $(seq 1 "${WAYNE_BOOT_CHECKS:-48}"); do  # up to 4 minutes for the new bot to say it started
    sleep "${WAYNE_BOOT_SLEEP:-5}"
    b="$(cut -d. -f1 "$U/booted" 2>/dev/null || echo 0)"
    if [ "${b:-0}" -ge "$T" ] 2>/dev/null; then
      version; result done 1 1 0 "готово"; exit 0
    fi
  done
  docker compose logs --tail 60 studio >>"$LOG" 2>&1
  git_ reset -q --keep "$OLD" >>"$LOG" 2>&1
  docker compose up -d --build studio sandbox >>"$LOG" 2>&1
  version
  result done 0 1 1 "новая версия не запустилась за 4 минуты"
}

main "$@"
exit 0
