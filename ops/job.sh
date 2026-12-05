# hosts: a1
# 2026-12-05T07:20:33Z
cd ~/ai-studio
ls -t var/update/ | head; L=$(ls -t var/update/*.log 2>/dev/null | head -1); echo "log: $L"
sudo tail -60 "$L" 2>/dev/null | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | cut -c1-220
df -h / | tail -1
