#!/usr/bin/env bash
# Host side of /update and of upgrade control (runs as root via systemd when var/update/request.json appears;
# see app/self_update.py and app/upgrade.py). This is the external watchdog: it lives outside the bot's
# container, install_updater.sh copies it to /usr/local/lib/wayne, so the bot rewriting its own code (this file
# in the repository included) cannot break the safety net — a new version that does not start is rolled back.
# Usage: wayne_updater.sh /home/ubuntu/ai-studio ubuntu
# Requests (request.json):
#   {}                                          — /update: fetch the branch from GitHub, merge, rebuild
#   {"action":"self","patch":"patches/N.patch","message":"..."}   — upgrade control: apply its own change
#   {"action":"revert","rev":"<sha>","message":"..."}             — upgrade control: undo a change that hurt
# Sharing with development elsewhere (Claude Code on GitHub): after the server makes commits of its own
# (self-upgrades, reverts, merges) it pushes its HEAD to the branch bruce/self-upgrades, if the server can push
# (a deploy key with write access). Claude Code merges that branch before working, so /update stays a fast-forward.
# Everything is inside main() so that `git pull` replacing this very file mid-run cannot break the running copy.
set -uo pipefail

main() {
  local REPO="$1" OWNER="$2"
  local U="$REPO/var/update"
  local REQ="$U/request.json" LOG="$U/last.log"
  [ -f "$REQ" ] || exit 0
  local ACTION="" PATCHF="" MSG="" REV="" TASK=""
  eval "$(python3 - "$REQ" "$U" <<'PY'
import json, os, re, shlex, sys
try:
    r = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    r = {}
u = os.path.realpath(sys.argv[2])
action = r.get("action") if r.get("action") in ("self", "revert") else ""
patch = ""
if action == "self":
    p = os.path.realpath(os.path.join(u, str(r.get("patch") or "")))
    patch = p if p.startswith(os.path.join(u, "patches") + os.sep) and os.path.isfile(p) else ""
rev = str(r.get("rev") or "")
rev = rev if re.fullmatch(r"[0-9a-f]{7,40}", rev) else ""
msg = re.sub(r"[\x00-\x1f]", " ", str(r.get("message") or ""))[:200]
task = str(r.get("task") or "")
task = task if task.isdigit() else ""
for k, v in (("ACTION", action), ("PATCHF", patch), ("MSG", msg), ("REV", rev), ("TASK", task)):
    print(f"{k}={shlex.quote(v)}")
PY
)"
  rm -f "$REQ"
  : > "$LOG"
  local ID; ID="$(date +%s)-$$"
  git_() { runuser -u "$OWNER" -- git -C "$REPO" "$@"; }
  gitw() { git_ -c user.name="KARA (upgrade control)" -c user.email="bruce@localhost" "$@"; }
  SHARED=0; CONFLICT=0
  share() {  # the server's own commits → GitHub (bruce/self-upgrades); never asks for a password, never hangs
    if runuser -u "$OWNER" -- env GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -o BatchMode=yes" \
         timeout 90 git -C "$REPO" push -q -f origin HEAD:refs/heads/bruce/self-upgrades >>"$LOG" 2>&1; then
      SHARED=1
    else
      SHARED=0; echo "(не удалось отправить bruce/self-upgrades на GitHub: нет ключа с правом записи?)" >>"$LOG"
    fi
  }
  result() {  # state ok changed rolled_back message
    ID="$ID" STATE="$1" OK="$2" CHANGED="$3" ROLLED="$4" MSG="$5" OLD="${OLD:-}" NEW="${NEW:-}" \
    CHANGES="${CHANGES:-}" LOG="$LOG" ACTION="$ACTION" TASK="$TASK" SHARED="$SHARED" CONFLICT="$CONFLICT" python3 - "$U/result.json" <<'PY'
import json, os, sys
e = os.environ
try:
    tail = open(e["LOG"], encoding="utf-8", errors="replace").read()[-3000:]
except OSError:
    tail = ""
data = {"id": e["ID"], "state": e["STATE"], "ok": e["OK"] == "1", "changed": e["CHANGED"] == "1",
        "rolled_back": e["ROLLED"] == "1", "message": e["MSG"], "old": e["OLD"], "new": e["NEW"],
        "changes": [c for c in e["CHANGES"].splitlines() if c], "log_tail": "" if e["OK"] == "1" else tail,
        "action": e["ACTION"] or "update", "task": int(e["TASK"]) if e["TASK"] else None,
        "shared": e.get("SHARED") == "1", "conflict": e.get("CONFLICT") == "1"}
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
  rollback() {  # back to $OLD, files included; a half-done reset (e.g. on a full disk) must not leave old files
    # under a new HEAD, so a failed --keep is followed by --hard and the outcome is written down
    git_ reset -q --keep "$OLD" >>"$LOG" 2>&1 && return 0
    git_ reset -q --hard "$OLD" >>"$LOG" 2>&1 && return 0
    echo "ROLLBACK FAILED: files may not match HEAD" >>"$LOG"
    ROLLBACK_BROKEN=1; return 1
  }
  free_gb() { df -Pk "$REPO" 2>/dev/null | awk 'NR==2 {print int($4 / 1048576)}'; }
  make_room() {  # a Docker build needs several GB; clean Docker's leftovers first, never start on a full disk
    local need="${WAYNE_MIN_FREE_GB:-4}" have
    have="$(free_gb)"; have="${have:-0}"
    [ "$have" -ge "$need" ] && return 0
    echo "low disk: ${have} GB free, cleaning Docker build cache and dangling images" >>"$LOG"
    docker builder prune -af >>"$LOG" 2>&1
    docker image prune -f >>"$LOG" 2>&1
    have="$(free_gb)"; have="${have:-0}"
    [ "$have" -ge "$need" ] && return 0
    result done 0 0 0 "мало места на диске: свободно ${have} ГБ, для сборки нужно ${need} ГБ (обновление не начато, работает прежняя версия)"
    exit 0
  }
  deploy() {  # build and start HEAD; on failure go back to $OLD. Prints nothing, writes result, exits.
    cd "$REPO" || exit 1
    if ! docker compose build studio sandbox >>"$LOG" 2>&1; then
      rollback
      NEW="$OLD"; result done 0 1 1 "новая версия не собралась (старая продолжает работать)$(broken_note)"; exit 0
    fi
    local T BEFORE AFTER; T="$(date +%s)"
    BEFORE="$(docker compose ps -q studio 2>/dev/null)"
    rm -f "$U/booted"
    docker compose up -d studio sandbox >>"$LOG" 2>&1
    AFTER="$(docker compose ps -q studio 2>/dev/null)"
    if [ -n "$AFTER" ] && [ "$BEFORE" = "$AFTER" ] && \
       [ "$(docker inspect -f '{{.State.Running}}' "$AFTER" 2>/dev/null)" = "true" ]; then
      # the image did not change (only ops/, docs or other files outside it): the bot was not restarted, so it
      # will not write a new «booted». Waiting 4 minutes for it and «rolling back» looped self-improvement every
      # 5 minutes on 05.12.2026. Nothing to wait for: the running bot is the current version.
      version
      if [ "$ACTION" = "self" ] || [ "$ACTION" = "revert" ] || [ "${OWN:-0}" = "1" ]; then share; fi
      result done 1 1 0 "готово (перезапуск не нужен: образ не изменился)"; exit 0
    fi
    local i b
    for i in $(seq 1 "${WAYNE_BOOT_CHECKS:-48}"); do  # up to 4 minutes for the new bot to say it started
      sleep "${WAYNE_BOOT_SLEEP:-5}"
      b="$(cut -d. -f1 "$U/booted" 2>/dev/null || echo 0)"
      if [ "${b:-0}" -ge "$T" ] 2>/dev/null; then
        version
        if [ "$ACTION" = "self" ] || [ "$ACTION" = "revert" ] || [ "${OWN:-0}" = "1" ]; then
          share  # the server has commits GitHub does not: hand them over for development elsewhere
        fi
        # every build leaves cache behind: 12 GB of it filled the disk on 05.12.2026; keep only the last 3 days
        docker builder prune -f --filter until=72h >>"$LOG" 2>&1 || true
        docker image prune -f >>"$LOG" 2>&1 || true  # the previous version's images, now unused
        result done 1 1 0 "готово"; exit 0
      fi
    done
    docker compose logs --tail 60 studio >>"$LOG" 2>&1
    rollback
    docker compose up -d --build studio sandbox >>"$LOG" 2>&1
    version
    NEW="$OLD"; result done 0 1 1 "новая версия не запустилась за 4 минуты$(broken_note)"
    exit 0
  }

  ROLLBACK_BROKEN=0
  broken_note() { [ "$ROLLBACK_BROKEN" = "1" ] && echo "; ВНИМАНИЕ: откат файлов не удался, на сервере: cd $REPO && git status"; }
  OLD="$(git_ rev-parse HEAD)"; NEW="$OLD"; CHANGES=""
  result running 0 0 0 "обновляюсь"
  if [ -n "$(git_ status --porcelain --untracked-files=no 2>>"$LOG")" ]; then
    # tracked files differ from HEAD (an interrupted rollback, a hand edit): building now would ship a mix
    git_ status --short --untracked-files=no 2>&1 | head -20 >>"$LOG"
    result done 0 0 0 "файлы на сервере не совпадают с версией в git (обновление не начато). На сервере: cd $REPO && git stash && /update"
    exit 0
  fi
  make_room

  if [ "$ACTION" = "self" ]; then
    if [ -f "$U/upgrade.off" ]; then
      result done 0 0 0 "самоулучшение выключено владельцем (/upgrade off)"; exit 0
    fi
    if [ -z "$PATCHF" ]; then result done 0 0 0 "нет файла правки"; exit 0; fi
    if ! git_ apply --check "$PATCHF" >>"$LOG" 2>&1; then
      result done 0 0 0 "правка не накладывается на текущий код"; exit 0
    fi
    if ! git_ apply --index "$PATCHF" >>"$LOG" 2>&1 || ! gitw commit -q -m "upgrade: ${MSG:-самоулучшение}" >>"$LOG" 2>&1; then
      git_ reset -q --hard "$OLD" >>"$LOG" 2>&1
      result done 0 0 0 "не удалось сохранить правку"; exit 0
    fi
    NEW="$(git_ rev-parse HEAD)"; CHANGES="${MSG:-самоулучшение}"
    deploy
  fi

  if [ "$ACTION" = "revert" ]; then
    if [ -z "$REV" ] || ! git_ merge-base --is-ancestor "$REV" HEAD >>"$LOG" 2>&1; then
      result done 0 0 0 "такой версии нет в истории"; exit 0
    fi
    if ! gitw revert --no-edit "$REV" >>"$LOG" 2>&1; then
      gitw revert --abort >>"$LOG" 2>&1
      result done 0 0 0 "откат не накладывается (код уже сильно изменился)"; exit 0
    fi
    NEW="$(git_ rev-parse HEAD)"; CHANGES="откат: ${MSG:-$REV}"
    deploy
  fi

  local BRANCH; BRANCH="$(git_ rev-parse --abbrev-ref HEAD)"
  if ! git_ fetch origin "$BRANCH" >>"$LOG" 2>&1; then
    result done 0 0 0 "не удалось скачать обновления с GitHub"; exit 0
  fi
  local UP; UP="$(git_ rev-parse FETCH_HEAD)"
  if git_ merge-base --is-ancestor "$UP" HEAD >>"$LOG" 2>&1; then
    version; result done 1 0 0 "обновлений нет"; exit 0
  fi
  CHANGES="$(git_ log --format='%s' "HEAD..$UP" | head -20)"
  local OWN=0
  if ! git_ merge --ff-only "$UP" >>"$LOG" 2>&1; then
    # the server has its own commits (upgrade control): merge GitHub's changes with them
    OWN=1
    if ! gitw merge --no-edit "$UP" >>"$LOG" 2>&1; then
      gitw merge --abort >>"$LOG" 2>&1
      CONFLICT=1; share
      result done 0 0 0 "обновление с GitHub и самоулучшения на сервере меняют одни и те же места (конфликт)"; exit 0
    fi
  fi
  NEW="$(git_ rev-parse HEAD)"
  deploy
}

main "$@"
exit 0
