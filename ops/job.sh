# hosts: a1
# 2026-12-05T14:21:37Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker inspect ai-studio-studio-1 --format 'restarts={{.RestartCount}} started={{.State.StartedAt}}'
git log --oneline -5
sudo docker compose logs --since 2h studio 2>&1 | grep -iE "kernels|kaggle|Traceback|Error|starting|shutdown|upgrade" | tail -40 | cut -c1-300
ls -la var/update/ 2>/dev/null | tail -5
sudo cat var/update/result.json 2>/dev/null | head -c 600
