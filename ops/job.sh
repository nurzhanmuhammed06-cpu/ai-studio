# hosts: a1
# 2026-12-05T18:47:59Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "names in .env:"; sudo grep -oE '^[A-Z0-9_]+=' .env | grep -iE 'OPEN|MISTRAL|HUG|HF|ROUTER|KEY|TOKEN' | tr '\n' ' '; echo
echo "overrides:"; sudo ls var | grep -i env
