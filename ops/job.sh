# hosts: a1
# 2026-12-05T02:47:14Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -2 | tail -1
sleep 25
sudo python3 - <<'PY'
import json, re, urllib.request, http.cookiejar
pw = re.search(r"^WEB_PASSWORD=(.*)$", open(".env").read(), re.M).group(1).strip().strip('"')
B = "http://100.118.221.5:8787"
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def call(path, data=None):
    req = urllib.request.Request(B + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json", "X-Bruce": "1"})
    return json.loads(op.open(req, timeout=60).read() or b"{}")
call("/api/login", {"password": pw}); del pw
cid = call("/api/convs", {"title": "Тест самоулучшения 2: Camber"})["id"]
text = ("Добавь себе GPU-место Camber (ключ CAMBER_API_KEY уже записан в .env; Lightning не используем) (cambercloud.com). У владельца бесплатный студенческий план из "
        "GitHub Student Pack: 40 часов вычислений в месяц, GPU NVIDIA L4. Сначала изучи документацию "
        "docs.cambercloud.com (CLI camber, вход через переменную CAMBER_API_KEY, узлы XSMALL с GPU). "
        "Сделай в app/gpu.py класс CamberGPU по образцу LightningGPU: ключ CAMBER_API_KEY в config (в списке "
        "секретов, владелец даст его через /setenv), CLI ставится лениво в data/camber, задание с GPU запускает "
        "тот же boot-скрипт рабочего, после работы задание останавливается. Без ключа место молча пропускается; "
        "если запуск заданий из CLI в документации не описан — место честно пишет в /gpu, что ждёт уточнения. "
        "Добавь Camber в GpuRunner после Lightning, в /gpu и в docs/10-gpu.md. Ключ нигде не печатать. "
        "Тесты с подменой CLI: успешный запуск, нет ключа, ошибка Camber → переход к следующему месту. "
        "Никаких настоящих запусков и трат в тестах.")
r = call(f"/api/convs/{cid}/send", {"text": text})
print("send:", r)
import time; time.sleep(20)
msgs = call(f"/api/convs/{cid}/messages")
for m in (msgs.get("messages") or msgs if isinstance(msgs, list) else msgs.get("messages", []))[-3:]:
    print(m.get("role"), "|", str(m.get("text"))[:600])
PY
