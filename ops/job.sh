# hosts: runner
# 2026-12-05T01:56:26Z
set -o pipefail
echo "## A1: update + iptables"
$S $A1 'bash -s' <<'IN'
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
command -v netfilter-persistent || echo "no netfilter-persistent"
bash scripts/open_web_ports.sh
sudo iptables -S INPUT | grep -E 'dport (80|443)'
IN
for H in "$AWS" "$OLD"; do
  echo "## OCI config on $H"
  $S $H 'ls -la ~/ai-studio/var/oci 2>/dev/null | sed "s/ [^ ]*$//;" | head; ls ~/.oci 2>/dev/null; for p in ~/ai-studio/.venv/bin/python ~/oci-venv/bin/python python3; do $p -c "import oci;print(\"oci sdk ok:\", \"'$p'\")" 2>/dev/null && break; done' 2>&1 | grep -v Warning
done
