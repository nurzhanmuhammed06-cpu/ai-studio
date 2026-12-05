# hosts: a1
# 2026-12-05T08:09:04Z
cd ~/ai-studio
sudo grep -v '^#' var/update/last.log | grep -iE "error|no space|fail|denied" | tail -15
sudo tail -25 var/update/last.log | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g'
