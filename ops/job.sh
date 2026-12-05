# hosts: a1
# 2026-12-05T05:01:27Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c '
C=$(command -v codex); echo "codex: $C"; codex --version 2>&1 | head -2
codex exec --help 2>&1 | grep -iE "trust|approv|bypass|dangerous|full-auto|sandbox" | head -20
echo "## strings"; B=$(readlink -f $C); ls -la $B; D=$(dirname $B)
F=$(find / -path /proc -prune -o -type f -name "codex" -size +10M -print 2>/dev/null | head -3); echo "$F"
for f in $F; do strings -n 8 "$f" 2>/dev/null | grep -E "approval_mode|tools_approval|interactive approval is unavailable|trust_level|approve_all" | sort -u | head -30; done
' </dev/null 2>&1 | tail -60
