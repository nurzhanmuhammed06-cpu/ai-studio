# hosts: a1
# 2026-12-05T02:40:06Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -2 | tail -1
sleep 15
sudo docker compose exec -T studio python -c "
import sqlite3,time,re,collections;c=sqlite3.connect('/srv/var/studio.db');t=time.time()-48*3600
print('== calls 48h per model (ok/fail)')
for r in c.execute(\"SELECT model, source, SUM(ok), SUM(1-ok) FROM model_calls WHERE at>? GROUP BY model, source ORDER BY 4 DESC\",(t,)): print(r)
print('== top errors')
g=collections.Counter()
for m,e in c.execute(\"SELECT model, coalesce(error,'') FROM model_calls WHERE at>? AND ok=0\",(t,)):
    e=re.sub(r'[0-9a-f]{8}-[0-9a-f-]{27,}','<id>',e); e=re.sub(r'\d+','N',e)[:170].replace(chr(10),' ')
    g[(m,e)]+=1
for (m,e),n in g.most_common(25): print(n, m, '|', e)
print('== usage table agents 48h')
for r in c.execute(\"SELECT provider, SUM(ok), SUM(1-ok), substr(max(coalesce(error,'')),1,200) FROM usage WHERE at>? AND model='cli' GROUP BY provider\",(t,)): print(r)
" </dev/null
echo '== copilot'
sudo docker compose exec -T studio sh -c 'C=$(command -v copilot); echo "bin: $C"; [ -n "$C" ] && timeout 20 $C --version 2>&1 | head -2; ls -la ${HOME:-/root}/.copilot 2>/dev/null | head -5; ls /srv/var/*copilot* 2>/dev/null | head' </dev/null
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT at, ok, substr(replace(coalesce(error,''),char(10),' '),1,300), substr(replace(coalesce(output,''),char(10),' '),1,200) FROM model_calls WHERE model='copilot' ORDER BY id DESC LIMIT 4\"): print(r)
print('settings copilot_on:', c.execute(\"SELECT value FROM settings WHERE key='copilot_on'\").fetchone())
" </dev/null
