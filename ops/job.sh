# hosts: a1
# 2026-12-05T21:53:00Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo cat var/update/last.log | tail -80
sudo cat var/update/version.json var/update/reported.json; echo
ls -la var/booted var/update/booted 2>&1; sudo find var -maxdepth 2 -name booted -exec ls -la --time-style=+%s {} \;
date +%s
grep -n "REPO=\|U=" scripts/wayne_updater.sh | head
