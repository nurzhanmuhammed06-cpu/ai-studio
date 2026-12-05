# hosts: a1
# 2026-12-05T03:22:54Z
cd ~/ai-studio
sudo docker compose exec -T studio sh -c 'codex login status 2>&1 | head -3; ls -la ${CODEX_HOME:-$HOME/.codex} 2>/dev/null | grep -c auth; python3 - <<PY
import json,os,base64
p=os.path.join(os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex")),"auth.json")
try:
    d=json.load(open(p)); t=(d.get("tokens") or {}).get("id_token","")
    pl=json.loads(base64.urlsafe_b64decode(t.split(".")[1]+"==")) if t else {}
    a=pl.get("https://api.openai.com/auth",{})
    print("auth mode:", d.get("auth_mode") or ("apikey" if d.get("OPENAI_API_KEY") else "chatgpt"), "| plan:", a.get("chatgpt_plan_type"))
except Exception as e: print("auth.json:", type(e).__name__)
PY' </dev/null
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id,status,substr(request,1,70) FROM tasks WHERE kind='upgrade' AND id>=79 ORDER BY id\"): print(r)
for r in c.execute(\"SELECT task_id,event,substr(replace(coalesce(detail,''),char(10),' '),1,200),datetime(at,'unixepoch') FROM task_events WHERE task_id>=79 AND event IN ('agent_start','handoff','exam','agent_step','completed','failed') ORDER BY id DESC LIMIT 10\"): print(r)
for r in c.execute(\"SELECT model,source,ok,datetime(at,'unixepoch') FROM model_calls WHERE task_id>=79 ORDER BY id DESC LIMIT 6\"): print(r)
" </dev/null
