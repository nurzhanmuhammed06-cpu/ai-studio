# hosts: a1
# 2026-12-05T03:16:41Z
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
r = call("/api/settings", {"key": "agy_brain", "value": False})
print("agy_brain now:", r.get("agy_brain"), "| brain_gpt:", r.get("brain_gpt"))
PY
