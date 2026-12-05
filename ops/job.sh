# hosts: a1
# 2026-12-05T15:32:31Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
python3 /tmp/b.py > /tmp/b.out 2>&1
grep -E "^(model|TIME|HTTP)" /tmp/b.out
grep -iE "tok/s|decode|prefill" ~/coli-serve.log | tail -6 | cut -c1-200
cd ~/colibri; ./c/coli serve --help 2>&1 | grep -iE "host|bind|key|insecure|parallel|ctx|context" | head -12
ls docker* Dockerfile* 2>/dev/null; ls; grep -n "OLLAMA\|COMPOSE_PROFILES" ~/ai-studio/.env | sed 's/=.*/=…/'
sudo docker ps --format '{{.Names}} {{.Status}}' | head; sudo docker network ls | grep ai-studio
