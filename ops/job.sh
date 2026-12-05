# hosts: a1
# 2026-12-05T07:21:15Z
cd ~/ai-studio
sudo docker system df -v </dev/null 2>/dev/null | sed -n '1,25p'
sudo du -xsh /var/lib/docker /var/lib/containerd /home/ubuntu /var/log /var/cache/apt /snap /usr 2>/dev/null
sudo du -xsh var/* 2>/dev/null | sort -h | tail -12
sudo du -xsh /home/ubuntu/* /home/ubuntu/.[a-z]* 2>/dev/null | sort -h | tail -8
sudo journalctl --disk-usage
