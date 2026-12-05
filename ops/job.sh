# hosts: a1
# 2026-12-05T23:38:12Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
cat > /tmp/q.py <<'PY'
import os, httpx
k = os.environ.get("MISTRAL_API_KEY", "")
print("key set:", bool(k))
for m in ("mistral-small-latest", "open-mistral-nemo"):
    r = httpx.post("https://api.mistral.ai/v1/chat/completions", headers={"Authorization": f"Bearer {k}"},
                   json={"model": m, "messages": [{"role": "user", "content": "Say hello"}], "max_tokens": 10}, timeout=30)
    print(m, r.status_code, r.text[:200])
PY
sudo docker compose exec -T studio python - </tmp/q.py
