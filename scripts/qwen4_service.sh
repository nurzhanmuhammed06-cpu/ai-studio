#!/usr/bin/env bash
# KARA's local model since 06.12.2026: Qwen 4 35B-A3B (Unsloth UD-IQ3_XXS GGUF) on the server's CPU through
# llama.cpp, ~6 tokens/s on A1 (measured). It takes colibri's place: the same address (docker gateway, port 8010,
# COLIBRI_BASE_URL), so the router's «qwen4-local» model needs nothing new. colibri stays on disk, disabled:
#   sudo systemctl disable --now kara-llm && sudo systemctl enable --now colibri   # back to Qwen 3.6
# Run on the server from ~/ai-studio once llama.cpp is built in ~/qwen4/llama.cpp and the two GGUF files are in
# ~/qwen4/m (the second one is Qwen 4's n-gram table, the «engram»: read from the disk on demand, not kept in RAM):
#   scripts/qwen4_service.sh
set -euo pipefail
DIR=$HOME/qwen4
BIN=$DIR/llama.cpp/build/bin/llama-server
MODEL=$DIR/m/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf
PORT=8010
[ -x "$BIN" ] || { echo "нет $BIN"; exit 1; }
[ -f "$MODEL" ] || { echo "нет модели $MODEL"; exit 1; }
GW=$(sudo docker network inspect ai-studio_default -f '{{(index .IPAM.Config 0).Gateway}}')
[ -n "$GW" ] || { echo "нет сети ai-studio_default"; exit 1; }

# thinking off and Qwen's non-thinking sampling: on a CPU a long hidden «thinking» costs minutes per answer
sudo tee /etc/systemd/system/kara-llm.service >/dev/null <<UNIT
[Unit]
Description=KARA's local model: Qwen 4 35B-A3B on the CPU (llama.cpp)
After=docker.service network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DIR
ExecStart=$BIN --model $MODEL --alias qwen4-35b --host $GW --port $PORT -t 4 -c 32768 -np 2 --jinja \
  --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --reasoning off \
  --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5
Restart=always
RestartSec=20
Nice=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl disable --now colibri.service 2>/dev/null || true
pkill -u "$USER" -f "llama-server .*--port 8011" 2>/dev/null || true
sudo systemctl daemon-reload
sudo systemctl enable --now kara-llm.service
sudo systemctl restart kara-llm.service

# firewall: docker networks only (the same rule colibri used)
RULE="-s 172.16.0.0/12 -p tcp -m tcp --dport $PORT -j ACCEPT"
sudo iptables -C INPUT $RULE 2>/dev/null || sudo iptables -I INPUT 2 $RULE

URL="http://$GW:$PORT/v1"
if sudo grep -q '^COLIBRI_BASE_URL=' .env; then
  sudo sed -i "s#^COLIBRI_BASE_URL=.*#COLIBRI_BASE_URL=$URL#" .env
else
  echo "COLIBRI_BASE_URL=$URL" | sudo tee -a .env >/dev/null
fi
echo "kara-llm: $URL"
