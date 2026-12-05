# hosts: a1
# 2026-12-05T14:22:29Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
free -g | head -2; df -h / | tail -1; grep -o -m1 'asimddp\|dotprod' /proc/cpuinfo | head -1; nproc
cd ~ && (test -d colibri || git clone -q --depth 1 https://github.com/JustVugg/colibri) && cd colibri && git log --oneline -1
ls; ls c | head -40
sed -n 1,80p c/setup.sh 2>/dev/null | head -80
