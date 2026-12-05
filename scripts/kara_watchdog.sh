#!/usr/bin/env bash
# The spare server's watchdog for KARA (runs on AWS every 5 minutes, systemd timer kara-watchdog.timer).
# If KARA's server stops answering three checks in a row (~15 min), it writes to the owner in Telegram once;
# when KARA answers again it writes that too. It only reads; it never changes anything on KARA's server.
# Usage: kara_watchdog.sh <repo dir with .env> [url]   (url default: KARA over Tailscale)
set -u
REPO="${1:?repo}"; URL="${2:-http://100.118.221.5:8787/health}"
STATE="${KARA_WATCHDOG_STATE:-/var/lib/kara-watchdog}"; mkdir -p "$STATE"
val() { grep -m1 "^$1=" "$REPO/.env" | cut -d= -f2- | tr -d '"'"'"; }
TOKEN="$(val TELEGRAM_BOT_TOKEN)"; IDS="$(val OWNER_TELEGRAM_IDS)"
say() {
  [ -n "$TOKEN" ] && [ -n "$IDS" ] || return 0
  for id in ${IDS//,/ }; do
    curl -s -m 20 -o /dev/null "https://api.telegram.org/bot$TOKEN/sendMessage" \
      --data-urlencode "chat_id=$id" --data-urlencode "text=$1" || true
  done
}
if curl -fs -m 15 "$URL" >/dev/null; then
  if [ -f "$STATE/down" ]; then
    say "✅ KARA снова на связи (сервер A1). Не отвечала с $(date -u -d @"$(cat "$STATE/since")" '+%d.%m %H:%M') UTC."
    rm -f "$STATE/down"
  fi
  echo 0 > "$STATE/fails"; rm -f "$STATE/since"
  exit 0
fi
fails=$(( $(cat "$STATE/fails" 2>/dev/null || echo 0) + 1 )); echo "$fails" > "$STATE/fails"
[ -f "$STATE/since" ] || date +%s > "$STATE/since"
if [ "$fails" -ge 3 ] && [ ! -f "$STATE/down" ]; then
  touch "$STATE/down"
  say "⚠️ KARA не отвечает уже ~15 минут (сервер A1, проверка с запасного сервера AWS). Возможно, сервер перезагружается или завис. Если не пройдёт само — перезагрузите A1 в консоли Oracle."
fi
