# hosts: a1
# 2026-12-05T13:59:57Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; if [ -f var/update/result.json ] && grep -q '"state": *"done"' var/update/result.json; then break; fi; done
sudo python3 -c "import json;d=json.load(open('var/update/result.json'));print({k:d.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sleep 20
sudo docker compose exec -T studio python - <<'PY' 2>&1 | sed -E 's/(KGAT_|tskey-)[A-Za-z0-9_-]+/\1***/g' | tail -30
import asyncio, time
from app.config import get_settings
from app.services import build_services
s = build_services(get_settings())
kl = s.kaggle_llm
async def m():
    s.db.set_setting("gpu_launched_at", 0)
    print("START:", await kl.start())
    t0 = time.time(); last = None
    while time.time() - t0 < 28 * 60:
        st = kl.worker_state()
        if st != last:
            print("%4.0f s" % (time.time() - t0), "state:", st or "(нет связи)", flush=True); last = st
        if st.startswith("ready") or st.startswith("error"):
            break
        await asyncio.sleep(20)
    print(await s.gpu.k.status())
    if kl.ready():
        for q in ["Кратко: чем MoE-модель отличается от плотной? 3 предложения.", "Напиши функцию на Python, которая проверяет, является ли строка палиндромом."]:
            t = time.time()
            r = await kl.chat(kl.model, [{"role": "user", "content": q}], 400)
            print("ANSWER %.1f s, %s tok/s:" % (time.time() - t, r.get("tok_s")), r.get("text", "")[:500], flush=True)
    print(kl.status())
asyncio.run(m())
PY
