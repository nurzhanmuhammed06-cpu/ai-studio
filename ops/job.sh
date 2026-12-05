# hosts: a1
# 2026-12-05T02:31:58Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c 'A=$(command -v agy || ls /srv/var/tools/*/agy 2>/dev/null | head -1); echo "agy: $A"; $A --version 2>&1 | head -2; $A --help 2>&1 | grep -iE -B1 -A2 "perm|allow|mode|trust|yolo|approv|settings" | head -60' </dev/null
echo "## docs/settings schema hints"
sudo docker compose exec -T studio sh -c 'A=$(command -v agy); D=$(dirname $(readlink -f $A)); grep -rhoE "mcp\([a-zA-Z_*/:-]+\)|\"(allow|deny)\"|allowedTools|allowed-tools|autoApprove|trust[A-Za-z]*" $D/.. 2>/dev/null | sort | uniq -c | sort -rn | head -25' </dev/null
echo "## last agy agent error"
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT at, ok, substr(coalesce(error,''),1,400), substr(output,1,700) FROM model_calls WHERE model='antigravity' ORDER BY id DESC LIMIT 3\"): print(r)
" </dev/null
