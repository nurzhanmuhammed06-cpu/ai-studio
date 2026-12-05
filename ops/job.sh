# hosts: a1
# 2026-12-05T02:33:45Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c 'C=$(command -v codex); echo "codex: $C"; $C --version; $C exec --help 2>&1 | grep -iE -A1 "approv|sandbox|dangerous|full-auto" | head -30; B=$(readlink -f $C); D=$(dirname $B); F=$(find $D/.. -type f -size +5M 2>/dev/null | head -3); echo "bins: $F"; for f in $F; do strings $f 2>/dev/null | grep -oE "[a-z_]*approval[a-z_]*|approve_[a-z_]+|tools\.[a-z_]+\.approval[a-z_]*" | sort | uniq -c | sort -rn | head -30; done' </dev/null
