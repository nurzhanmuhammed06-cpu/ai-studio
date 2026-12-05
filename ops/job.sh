# hosts: a1
# 2026-12-05T19:02:04Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "names in .env:"; sudo grep -oE '^[A-Z0-9_]+=' .env | grep -iE 'OPENROUTER|MISTRAL|HUGGING' | tr '\n' ' '; echo
cat > /tmp/q.py <<'PY'
import asyncio
from app.config import Settings
s = Settings()
print("keys:", {k: bool(getattr(s, k, None)) for k in ("openrouter_api_key","mistral_api_key","huggingface_api_key")})
from app.services import build_services
async def main():
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    try: await sv.router.verify_catalog()
    except Exception as e: print("catalog err", e)
    for m in sv.router.models:
        if m.provider not in ("openrouter", "mistral", "huggingface"): continue
        try:
            r = await sv.router.chat([{"role":"user","content":"Ответь одним словом: столица Франции?"}], models=[m.id]) if "models" in sv.router.chat.__code__.co_varnames else None
            print(m.id, "->", (getattr(r, "text", None) or getattr(r, "content", None) or str(r))[:60])
        except Exception as e:
            print(m.id, "ERR", str(e)[:120])
    print("models total", len(sv.router.models))
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -20
