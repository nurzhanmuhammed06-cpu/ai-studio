# hosts: a1
# 2026-12-05T02:53:33Z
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
t = call("/api/tasks/78")
t = t.get("task", t)
print("status:", t.get("status"), "| error:", str(t.get("error") or "")[:300])
print("stage:", t.get("stage"), "| approval:", t.get("approval"))
for e in (t.get("events") or [])[-14:]:
    print(" -", e.get("event"), str(e.get("detail") or "")[:260].replace("\n", " "))
for k in t.get("children") or []:
    print(" child", k)
print("result:", str(t.get("result") or "")[:1200])
PY
sudo docker compose logs --since 30m studio </dev/null 2>&1 | grep -iE "upgrade|exam|agent|Traceback|ERROR" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | cut -c1-240 | tail -15
