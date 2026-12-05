# hosts: a1
# 2026-12-05T16:46:31Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo find var/camber/home -maxdepth 3 -type f -printf '%p %s\n' 2>/dev/null | grep -v "/bin/" | head
sudo grep -c '^CAMBER_API_KEY=' .env
