#!/usr/bin/env bash
# KARA's local model: colibri (Qwen 3.6 35B-A3B on the CPU, ~7 tokens/s on A1) as a host service that only the
# studio containers reach. Run on the server from ~/ai-studio once colibri is in ~/colibri and the model in
# ~/colibri-models/<id> (./c/coli setup --model <id> --no-gpu --yes --no-start):
#   scripts/colibri_service.sh [model dir]
# It binds to the docker network's gateway (not the internet), opens port 8010 in the firewall only for docker
# networks, and writes COLIBRI_BASE_URL into .env (a plain address, no secret). Then: /update (or docker compose
# up -d studio) so the router sees the «colibri-local» model.
set -euo pipefail
MODEL=${1:-$HOME/colibri-models/qwen36-35b}
PORT=8010
[ -x "$HOME/colibri/c/coli" ] || { echo "нет ~/colibri/c/coli"; exit 1; }
[ -d "$MODEL" ] || { echo "нет модели $MODEL"; exit 1; }
GW=$(sudo docker network inspect ai-studio_default -f '{{(index .IPAM.Config 0).Gateway}}')
[ -n "$GW" ] || { echo "нет сети ai-studio_default"; exit 1; }

sudo tee /etc/systemd/system/colibri.service >/dev/null <<UNIT
[Unit]
Description=colibri: KARA's local model (Qwen 3.6 35B-A3B on the CPU)
After=docker.service network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$HOME/colibri
# bound to the docker gateway only: reachable from KARA's containers, not from the internet
Environment=COLI_ALLOW_INSECURE_BIND=1
ExecStart=$HOME/colibri/c/coli serve --model $MODEL --host $GW --port $PORT --allowed-host $GW
Restart=always
RestartSec=20
Nice=5

[Install]
WantedBy=multi-user.target
UNIT
pkill -u "$USER" -f "coli serve" 2>/dev/null || true
sudo systemctl daemon-reload
sudo systemctl enable --now colibri.service
sudo systemctl restart colibri.service

# firewall (Oracle's Ubuntu rejects everything not listed): docker networks only, now and after a reboot
RULE="-s 172.16.0.0/12 -p tcp -m tcp --dport $PORT -j ACCEPT"
sudo iptables -C INPUT $RULE 2>/dev/null || sudo iptables -I INPUT 2 $RULE
if [ -f /etc/iptables/rules.v4 ] && ! sudo grep -q -- "--dport $PORT" /etc/iptables/rules.v4; then
  sudo awk -v r="-A INPUT $RULE" '!done && /^-A INPUT -j REJECT/ {print r; done=1} {print}' \
    /etc/iptables/rules.v4 | sudo tee /etc/iptables/rules.v4.new >/dev/null
  sudo mv /etc/iptables/rules.v4.new /etc/iptables/rules.v4
fi

# .env: the address for the studio container (docker-compose passes COLIBRI_BASE_URL through)
URL="http://$GW:$PORT/v1"
if sudo grep -q '^COLIBRI_BASE_URL=' .env; then
  sudo sed -i "s#^COLIBRI_BASE_URL=.*#COLIBRI_BASE_URL=$URL#" .env
else
  echo "COLIBRI_BASE_URL=$URL" | sudo tee -a .env >/dev/null
fi
echo "colibri: $URL"
