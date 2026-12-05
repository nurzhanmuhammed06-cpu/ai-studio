# hosts: a1
# 2026-12-05T15:12:21Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
export CAMBER_API_KEY=$(sudo sed -n 's/^CAMBER_API_KEY=//p' .env | tr -d '"'"'"'\r')
C=~/.camber/bin/camber
U=$($C me 2>/dev/null | sed -n 's/^Stash: *//p' | tr -d ' '); echo "stash root: $U"
mkdir -p /tmp/kt && echo 'print("hello from stash file")' > /tmp/kt/probe.py
$C stash mkdir ${U}kara-probe/ 2>&1 | tail -1
$C stash cp --help 2>&1 | sed -n '1,20p'
$C stash cp /tmp/kt/probe.py ${U}kara-probe/probe.py 2>&1 | tail -2
$C stash ls ${U}kara-probe/ 2>&1 | tail -3
CMD='set -x; pwd; ls -la; id; python3 -V; python3 probe.py; nvidia-smi --query-gpu=name,memory.total --format=csv; nproc; free -g | head -2; df -h . /tmp | tail -2; curl -s -m 10 -o /dev/null -w "net %{http_code}\n" https://pkgs.tailscale.com/stable/; ls /dev/net/tun; env | grep -i -E "^(CAMBER|JOB|HOME|USER)" | sed "s/=.*/=…/"'
echo "== GPU job"; $C job create --engine base --gpu --size xsmall --path ${U}kara-probe/ --cmd "$CMD" 2>&1 | tail -8
sleep 20; $C job list --output json 2>&1 | head -c 1500; echo
