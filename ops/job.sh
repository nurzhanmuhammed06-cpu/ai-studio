# hosts: a1 aws
# 2026-12-05T07:36:49Z
setkv() { grep -q "^$1=" .env && sudo sed -i "s|^$1=.*|$1=$2|" .env || echo "$1=$2" | sudo tee -a .env >/dev/null; }
case "$(hostname)" in
wayne-a1)
  cd ~/ai-studio
  setkv AWS_DESKTOP_HOST 100.87.101.81
  umask 077; mkdir -p /tmp/kdrop-send; grep -m1 '^DESKTOP_VNC_PASSWORD=' .env | cut -d= -f2- > /tmp/kdrop-send/kara-vnc.txt
  sudo tailscale file cp /tmp/kdrop-send/kara-vnc.txt ip-172-31-12-156: && echo "sent to aws"; rm -rf /tmp/kdrop-send
  sudo docker compose up -d studio </dev/null 2>&1 | tail -1
  ;;
ip-172-31-12-156)
  cd ~/ai-studio || { echo "no repo"; exit 0; }
  for k in TELEGRAM_BOT_TOKEN OWNER_TELEGRAM_IDS; do grep -q "^$k=." .env && echo "$k set" || echo "$k MISSING"; done
  git fetch -q origin claude/quirky-thompson-kfy9b6 && git checkout FETCH_HEAD -- desktop scripts/kara_watchdog.sh && echo "files ok"
  sudo install -D -m 0755 scripts/kara_watchdog.sh /usr/local/lib/kara/kara_watchdog.sh
  sudo tee /etc/systemd/system/kara-watchdog.service >/dev/null <<UNIT
[Unit]
Description=Watch KARA's main server and tell the owner in Telegram when it is silent
After=network-online.target tailscaled.service
[Service]
Type=oneshot
ExecStart=/bin/bash /usr/local/lib/kara/kara_watchdog.sh $HOME/ai-studio
UNIT
  sudo tee /etc/systemd/system/kara-watchdog.timer >/dev/null <<UNIT
[Unit]
Description=KARA watchdog every 5 minutes
[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
UNIT
  sudo systemctl daemon-reload && sudo systemctl enable --now kara-watchdog.timer && echo "watchdog timer on"
  sudo systemctl start kara-watchdog.service; sudo cat /var/lib/kara-watchdog/fails 2>/dev/null
  mkdir -p /tmp/kdrop; sudo timeout 150 tailscale file get --wait /tmp/kdrop 2>&1 | tail -1
  if [ -s /tmp/kdrop/kara-vnc.txt ]; then
    umask 077; printf 'DESKTOP_VNC_PASSWORD=%s\n' "$(sudo cat /tmp/kdrop/kara-vnc.txt)" > ~/kara-desktop.env; sudo rm -f /tmp/kdrop/kara-vnc.txt; echo "password received"
  fi
  free -m | sed -n 2p; df -h / | tail -1
  sudo docker build -q -t kara-desktop desktop 2>&1 | tail -2
  mkdir -p ~/kara-desktop && sudo chown 1000:1000 ~/kara-desktop
  sudo docker rm -f kara-desktop >/dev/null 2>&1
  sudo docker run -d --name kara-desktop --restart unless-stopped -p 5901:5901 --env-file ~/kara-desktop.env \
    -v "$HOME/kara-desktop:/home/kara" --shm-size 1g --memory 2g kara-desktop | cut -c1-12
  # VNC only over Tailscale (the cloud firewall should already block it; this makes sure)
  sudo tee /etc/systemd/system/kara-desktop-fw.service >/dev/null <<UNIT
[Unit]
Description=Allow KARA's desktop (VNC 5901) only from Tailscale
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -C DOCKER-USER -p tcp --dport 5901 ! -i tailscale0 -j DROP 2>/dev/null || iptables -I DOCKER-USER -p tcp --dport 5901 ! -i tailscale0 -j DROP'
[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload && sudo systemctl enable --now kara-desktop-fw.service && echo "fw on"
  sudo iptables -S DOCKER-USER | head -5
  sleep 15; sudo docker ps --format '{{.Names}} {{.Status}}'; sudo docker logs --tail 3 kara-desktop 2>&1 | tail -3
  free -m | sed -n 2p
  ;;
esac
