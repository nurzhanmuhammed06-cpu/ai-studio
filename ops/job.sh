# hosts: old
# 2026-12-05T11:26:35Z
hostname; uptime -p
sudo docker ps --format '{{.Names}} {{.Status}}' </dev/null
systemctl list-units --type=service --state=running --no-legend 2>/dev/null | grep -viE 'systemd|dbus|ssh|cron|rsyslog|snap|getty|polkit|udisks|multipath|networkd|resolved|unattended|chrony|irqbalance|iscsid|oracle|serial|user@|ModemManager|packagekit|apport|qemu|tailscale|containerd|docker' | head
cd ~/ai-studio 2>/dev/null && { git log -1 --oneline; sudo du -sh var/* 2>/dev/null | sort -h | tail -8; ls var/oci 2>/dev/null; }
df -h / | tail -1
