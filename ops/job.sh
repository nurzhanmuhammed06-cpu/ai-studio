# hosts: a1
# 2026-12-05T15:29:42Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
curl -s -m 5 localhost:8010/v1/models | head -c 600; echo
cat > /tmp/b.py <<'PY'
import json, time, urllib.request
mid = json.load(urllib.request.urlopen("http://127.0.0.1:8010/v1/models"))["data"][0]["id"]
print("model", mid)
for q in ["Объясни простыми словами, почему небо голубое. 3-4 предложения.",
          "Напиши функцию на Python, которая проверяет, является ли строка палиндромом."]:
    body = json.dumps({"model": mid, "max_tokens": 200, "messages": [{"role": "user", "content": q}]}).encode()
    t0 = time.time()
    try:
        r = urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8010/v1/chat/completions", body,
                                   {"Content-Type": "application/json"}), timeout=1500).read()
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read()[:500]); continue
    dt = time.time() - t0; r = json.loads(r); u = r.get("usage", {})
    n = u.get("completion_tokens") or 0
    print("TIME %.1fs out %s tok -> %.2f tok/s" % (dt, n, n / dt))
    print(str(r.get("choices", [{}])[0].get("message", {}).get("content", r))[:600])
PY
python3 /tmp/b.py 2>&1 | tail -20
grep -iE "tok/s|decode|prefill|error" ~/coli-serve.log | tail -8 | cut -c1-200
