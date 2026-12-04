# hosts: runner
# 2026-12-04T22:30:53Z
set -o pipefail
$S $AWS 'cd ~/ai-studio && sudo tar czf - --exclude=var/oci --exclude=var/backups .env var' | $S $A1 'cd ~/ai-studio && sudo tar xzf - && echo copied && sudo du -sh var'
$S $A1 'bash -s' <<'IN'
cd ~/ai-studio
sudo sed -i -e 's/^WORKER_API_BIND=.*/WORKER_API_BIND=100.118.221.5/' -e 's/^MAX_PARALLEL_TASKS=.*/MAX_PARALLEL_TASKS=5/' .env
sudo awk '!seen[$0]++' .env | sudo tee .env.tmp >/dev/null && sudo mv .env.tmp .env
grep -q '^STUDIO_MEM_LIMIT=' .env || echo 'STUDIO_MEM_LIMIT=12g' | sudo tee -a .env >/dev/null
sudo chmod 600 .env; sudo chown ubuntu:ubuntu .env
sudo chown -R 10001:10001 var
grep -E '^(WORKER_API_BIND|MAX_PARALLEL|STUDIO_MEM|INSTALL_)' .env
time sudo docker compose build studio sandbox > /tmp/build.log 2>&1; echo "build exit $?"
tail -25 /tmp/build.log
sudo docker images | head
IN
