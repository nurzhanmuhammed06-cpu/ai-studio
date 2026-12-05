# hosts: a1
# 2026-12-05T02:34:43Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c 'codex exec --help 2>&1 | grep -iE -B3 -A2 "trust|mcp" | head -40; echo ---; strings /usr/local/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-arm64/vendor/aarch64-unknown-linux-musl/bin/codex | grep -oE "(trust_level|trusted|default_tools_approval_mode|tools_approval|approval_mode|mcp_[a-z_]*approv[a-z_]*|approve_mcp[a-z_]*)" | sort | uniq -c | sort -rn | head -20' </dev/null
