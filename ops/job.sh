# hosts: a1
# 2026-12-05T05:53:57Z
cd ~/ai-studio
sudo docker exec ollama-bench ollama rm qwen3:4b gemma3:4b </dev/null 2>&1 | tail -2
df -h / | tail -1
sudo docker system df </dev/null
sudo du -xsh /var/lib/docker/* 2>/dev/null | sort -h | tail -5
sudo du -xsh ~/ai-studio/var/* ~/ai-studio/data/* 2>/dev/null | sort -h | tail -8
sudo du -xsh /home/* /root /tmp /var/log 2>/dev/null | sort -h | tail -6
sudo journalctl --disk-usage 2>/dev/null
