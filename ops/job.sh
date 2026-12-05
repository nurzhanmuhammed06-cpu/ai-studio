# hosts: a1
# 2026-12-05T16:12:48Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, os, httpx, urllib.parse
import edge_tts
print("edge-tts", edge_tts.__version__ if hasattr(edge_tts, "__version__") else "?")
async def main():
    for v in ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural"):
        try:
            await edge_tts.Communicate("Привет, это проверка голоса для ролика.", v).save("/tmp/e.mp3")
            print(v, "OK", os.path.getsize("/tmp/e.mp3"))
        except Exception as e:
            print(v, "FAIL", type(e).__name__, str(e)[:150])
    q = urllib.parse.quote("Привет, это проверка голоса для ролика.")
    r = httpx.get(f"https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=ru&q={q}", headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    print("google", r.status_code, r.headers.get("content-type"), len(r.content))
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
sudo docker compose exec -T studio sh -c 'pip install -q --target /tmp/et edge-tts==7.4.2 >/dev/null 2>&1; PYTHONPATH=/tmp/et python - ' < /tmp/q.py 2>&1 | tail -4
sudo docker compose exec -T studio sh -c 'which espeak-ng piper 2>/dev/null; echo ---'
