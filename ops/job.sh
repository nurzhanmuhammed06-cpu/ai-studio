# hosts: a1
# 2026-12-05T16:55:26Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import httpx, time
from app.config import Settings
k = Settings().gemini_api_key
for m in ["gemma-4-31b-it", "gemma-4-26b-a4b-it", "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-pro-latest", "gemini-3.1-pro-preview", "gemini-flash-latest", "gemini-flash-lite-latest"]:
    t = time.time()
    try:
      r = httpx.post("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", headers={"Authorization": "Bearer " + k}, json={"model": m, "max_tokens": 20, "messages": [{"role": "user", "content": "Ответь одним словом: столица Франции?"}]}, timeout=90)
    except Exception as e:
      print(m, "ERR", type(e).__name__); continue
    try: txt = r.json()["choices"][0]["message"]["content"]
    except Exception: txt = r.text[:150].replace("\n", " ")
    print(m, r.status_code, "%.1fs" % (time.time() - t), "|", str(txt)[:150])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -15
