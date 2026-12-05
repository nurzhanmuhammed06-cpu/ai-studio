# hosts: a1
# 2026-12-05T21:52:19Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo cat var/update/result.json | head -c 3500; echo
ls -la var/update/ | head -30
sudo tail -60 var/update/update.log 2>/dev/null || sudo ls var/update
git status --short | head; git fetch -q origin; git log --oneline -3 origin/claude/quirky-thompson-kfy9b6; git rev-parse --abbrev-ref HEAD
sudo docker compose ps
