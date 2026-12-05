# hosts: a1
# 2026-12-05T14:53:03Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
free -g | head -2
cd ~/colibri && timeout 120 ./c/coli setup --list --no-gpu 2>&1 | tail -30
nohup ./c/coli setup --model qwen36-35b --no-gpu --yes --no-start --no-browser > ~/colibri-setup.log 2>&1 < /dev/null &
sleep 240; tail -5 ~/colibri-setup.log; du -sh ~/colibri-models 2>/dev/null
