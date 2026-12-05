# hosts: runner
# 2026-12-05T02:16:31Z
set -o pipefail
$S $A1 'bash -s' <<'IN' 2>&1 | grep -v Warning
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sudo sed -i -e '/^KARA_DOMAIN=/d' -e '/^KARA_ALT_DOMAIN=/d' .env
printf 'KARA_DOMAIN=usekara.me\nKARA_ALT_DOMAIN=130-61-170-124.sslip.io\n' | sudo tee -a .env >/dev/null
sudo grep -E '^KARA_(ALT_)?DOMAIN=' .env
sudo docker compose --profile domain run --rm --no-deps -T --entrypoint caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile </dev/null 2>&1 | tail -1
sudo docker compose --profile domain up -d --force-recreate --no-deps caddy </dev/null 2>&1 | tail -1
sleep 60
sudo docker compose logs --since 2m caddy </dev/null 2>&1 | grep -iE 'obtained|error|challenge failed' | cut -c1-260 | tail -6
IN
for u in https://usekara.me/ https://www.usekara.me/ https://130-61-170-124.sslip.io/ https://www.usekara.me/worker/poll; do
  echo "$u -> $(curl -s -o /dev/null -w '%{http_code} %{time_total}s' --max-time 20 "$u")"
done
echo "## cycle #74"
$S $A1 'bash -s' < /dev/stdin <<'IN2' 2>&1 | grep -v Warning
cd ~/ai-studio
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
t = call("/api/tasks/74")
t = t.get("task", t)
print("status:", t.get("status"), "| error:", str(t.get("error") or "")[:300])
print("stage:", t.get("stage"), "| approval:", t.get("approval"))
for e in (t.get("events") or [])[-14:]:
    print(" -", e.get("event"), str(e.get("detail") or "")[:260].replace("\n", " "))
for k in t.get("children") or []:
    print(" child", k)
print("result:", str(t.get("result") or "")[:1200])
PY
sudo docker compose logs --since 20m studio </dev/null 2>&1 | grep -iE "upgrade|exam|agent|Traceback|ERROR" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | cut -c1-240 | tail -15
IN2
