# hosts: runner
# 2026-12-04T22:41:23Z
set -o pipefail
echo "## stop AWS"; $S $AWS 'cd ~/ai-studio && sudo docker compose stop studio sandbox 2>&1 | tail -3'
echo "## copy"; $S $AWS 'cd ~/ai-studio && sudo tar czf - --exclude=var/oci var' | $S $A1 'cd ~/ai-studio && sudo tar xzf - && echo copied'
$S $A1 'bash -s' <<'IN'
cd ~/ai-studio
sudo rm -f var/update/request.json var/update/result.json var/host/*.req.json var/host/*.work.json var/update/booted
sudo chown -R 10001:10001 var
git config credential.helper '!bash /home/ubuntu/ai-studio/scripts/git_credential_env.sh'
sudo bash scripts/install_updater.sh
sudo docker compose up -d studio sandbox 2>&1 | tail -3
for i in $(seq 1 36); do sleep 5; [ -f var/update/booted ] && break; done
echo "booted: $(cat var/update/booted 2>/dev/null)"; sudo docker compose ps
sudo docker compose logs --tail 40 studio | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g'
systemctl is-active wayne-update.path wayne-host.path
ls var/update
IN
