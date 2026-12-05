# hosts: a1
# 2026-12-05T05:04:46Z
cd ~/ai-studio
sudo docker compose exec -T -w /tmp studio sh -c '
timeout 60 codex exec --skip-git-repo-check -c "mcp_servers.x.command=\"true\"" -c "mcp_servers.x.default_tools_approval_mode=\"bogus\"" "say ok" 2>&1 | head -12
' </dev/null 2>&1 | tail -15
