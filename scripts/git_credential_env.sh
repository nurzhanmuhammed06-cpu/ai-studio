#!/usr/bin/env bash
# git credential helper: gives GitHub the push token from .env (GITHUB_PUSH_TOKEN) without ever printing it elsewhere.
# Enabled once on the server: git config credential.helper '!bash /home/ubuntu/ai-studio/scripts/git_credential_env.sh'
[ "$1" = "get" ] || exit 0
REPO="$(cd "$(dirname "$0")/.." && pwd)"
host=""
while IFS='=' read -r k v; do [ "$k" = host ] && host="$v"; done
[ "$host" = "github.com" ] || exit 0
tok="$(grep -m1 '^GITHUB_PUSH_TOKEN=' "$REPO/.env" 2>/dev/null | cut -d= -f2- | tr -d "\"'")"
[ -n "$tok" ] || exit 0
printf 'username=x-access-token\npassword=%s\n' "$tok"
