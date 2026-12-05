# hosts: a1 aws
# 2026-12-05T06:41:17Z
echo "== host $(hostname)"; uname -m; free -g | sed -n 2p; df -h / | tail -1
command -v tailscale >/dev/null && sudo tailscale ip -4 2>/dev/null | head -1; sudo tailscale status 2>/dev/null | head -12
if [ -d ~/ai-studio ]; then cd ~/ai-studio
  for k in DEEPNOTE_API_KEY WIN_RDP_USER WIN_RDP_PASSWORD AZURE_VM_IP AZURE_VM_NAME TELEGRAM_BOT_TOKEN OWNER_CHAT_ID WORKER_TOKEN; do printf "%s=%s\n" $k "$(grep -q "^$k=." .env && echo set || echo -)"; done
  sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
  sudo systemctl is-active bruce-relay 2>/dev/null
  ls -la data/look 2>/dev/null; ls -la var/data/look 2>/dev/null
fi
if [ "$(uname -m)" = aarch64 ]; then
  echo "== guac images"
  sudo docker pull -q guacamole/guacd:1.6.0 </dev/null && sudo docker pull -q guacamole/guacamole:1.6.0 </dev/null
  sudo docker image inspect guacamole/guacamole:1.6.0 --format '{{.Architecture}} {{.Size}}'
  sudo docker run --rm --entrypoint sh guacamole/guacamole:1.6.0 -c 'ls /opt/guacamole; ls /opt/guacamole/extensions 2>/dev/null | head -40; ls /opt/guacamole/environment 2>/dev/null | head -50; grep -rl "JSON" /opt/guacamole/bin /opt/guacamole/environment 2>/dev/null | head' </dev/null
  echo "== qwen 9b"
  cd ~/ai-studio && sudo docker compose exec -T ollama ollama pull qwen3.5:9b </dev/null 2>&1 | tail -1
  df -h / | tail -1
  sudo docker compose exec -T ollama sh -c 'echo "Напиши функцию на Python, которая проверяет, является ли строка палиндромом. Коротко." | ollama run qwen3.5:9b --verbose --think=false 2>&1 | tail -14' </dev/null
fi
