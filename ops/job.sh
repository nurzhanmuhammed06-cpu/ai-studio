# hosts: a1
# 2026-12-05T14:46:01Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
free -g | head -2; df -h / | tail -1; grep -o -m1 'asimddp' /proc/cpuinfo; nproc
which gcc make || sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q build-essential >/dev/null 2>&1; gcc --version | head -1
cd ~/colibri && git pull -q; git log --oneline -1
cd c && (time ./setup.sh) 2>&1 | tail -15
ls -la coli colibri 2>/dev/null
./coli --help 2>&1 | head -60
ls ../docs | head -40
