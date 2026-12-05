# hosts: a1
# 2026-12-05T18:47:03Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
cat > /tmp/q.py <<'PY'
import asyncio
from app.config import Settings
s = Settings()
print("keys set:", {k: bool(getattr(s, k, None)) for k in ("openrouter_api_key","mistral_api_key","zai_api_key","huggingface_api_key","cohere_api_key","groq_api_key","cerebras_api_key","gemini_api_key")})
from app.services import build_services
async def main():
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    from app.web import limits_view, rating_view
    try:
        await sv.router.verify_catalog()
    except Exception as e: print("catalog err", e)
    lv = limits_view(sv); rv = rating_view(sv)
    print("limits models", len(lv["models"]), "providers", len(lv["providers"]), "free_left", lv["free_left"])
    for r in rv[:5]: print("rating", r["place"], r["id"], r["score"])
    st = {}
    for h in sv.router.health(): st[h["state"]] = st.get(h["state"], 0) + 1
    print("health", st)
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
