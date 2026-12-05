# hosts: runner
# 2026-12-05T02:08:29Z
set -o pipefail
$S $A1 'bash -s' <<'IN' 2>&1 | grep -v Warning
cd ~/ai-studio
sudo grep -q '^KARA_DOMAIN=.' .env || { sudo sed -i '/^KARA_DOMAIN=/d' .env; echo 'KARA_DOMAIN=130-61-170-124.sslip.io' | sudo tee -a .env >/dev/null; }
sudo grep '^KARA_DOMAIN=' .env
sudo mkdir -p var/caddy/data var/caddy/config
sudo docker compose --profile domain up -d caddy </dev/null 2>&1 | tail -3
sleep 40
sudo docker compose logs --tail 15 caddy </dev/null 2>&1 | grep -iE 'certificate|error|obtain|serving' | cut -c1-220 | tail -8
IN
D=130-61-170-124.sslip.io
for u in "https://$D/" "https://$D/worker/poll" "https://www.$D/" "http://$D/"; do
  echo "$u -> $(curl -s -o /dev/null -w '%{http_code} %{time_total}s' --max-time 20 "$u")"
done
curl -sI --max-time 20 "https://$D/" | grep -iE 'strict|server|content-type'
