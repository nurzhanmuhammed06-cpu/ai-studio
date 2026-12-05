# hosts: a1
# 2026-12-05T17:00:11Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import httpx, time
from app.config import Settings
k = Settings().gemini_api_key
q = "Объясни в двух предложениях, почему небо голубое."
for m in ["gemini-3.8-flash", "gemini-flash-latest", "gemini-3.5-flash", "gemma-4-26b-a4b-it", "gemma-4-31b-it"]:
  for eff in ["none", "low"]:
    t = time.time()
    try:
      r = httpx.post("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", headers={"Authorization": "Bearer " + k}, json={"model": m, "max_tokens": 400, "reasoning_effort": eff, "messages": [{"role": "user", "content": q}]}, timeout=120)
    except Exception as e:
      print(m, eff, "ERR", type(e).__name__); continue
    try: txt = r.json()["choices"][0]["message"].get("content")
    except Exception: txt = r.text[:120].replace("\n", " ")
    print(m, eff, r.status_code, "%.1fs" % (time.time() - t), "|", str(txt)[:140].replace("\n", " "))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | grep -E "^(gem|Trace)"
