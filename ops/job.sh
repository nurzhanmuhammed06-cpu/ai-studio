# hosts: a1
# 2026-12-05T05:03:18Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c '
echo "CODEX_HOME=$CODEX_HOME HOME=$HOME"; H=${CODEX_HOME:-$HOME/.codex}; ls -la $H | head -20
echo "## config (no secrets: only section headers and trust lines)"; grep -nE "^\[|trust" $H/config.toml 2>/dev/null | head -40
echo "## mounts"; mount | grep -E "codex|/srv" | head
' </dev/null 2>&1 | tail -50
sudo docker compose logs --since 3h studio 2>&1 | grep -iE "codex|exec --help" | grep -viE "token|key" | tail -15
