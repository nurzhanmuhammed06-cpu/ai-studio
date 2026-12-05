# hosts: a1
# 2026-12-05T15:11:24Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
export CAMBER_API_KEY=$(sudo sed -n 's/^CAMBER_API_KEY=//p' .env | tr -d '"'"'"'\r')
C=~/.camber/bin/camber
for c in "job create" "job get" "job list" "job logs" "engine" "pod" "stash" "app" "tag"; do echo "===== $c"; $C $c --help 2>&1 | sed -n '1,60p'; done
echo "===== engine subcommands"; for s in $($C engine --help 2>&1 | awk '/Available Commands/{f=1;next} f&&NF{print $1} /^$/{if(f)exit}'); do echo "--- engine $s"; $C engine $s --help 2>&1 | sed -n '1,30p'; done
echo "===== job list"; timeout 60 $C job list 2>&1 | head -20
echo "===== engine list"; timeout 60 $C engine list 2>&1 | head -30
echo "===== stash ls"; timeout 60 $C stash ls 2>&1 | head -20
