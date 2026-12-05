# hosts: a1
# 2026-12-05T14:57:42Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
tail -4 ~/colibri-setup.log; ls ~/colibri-models
M=$(ls -d ~/colibri-models/* | head -1); echo "model $M"
cd ~/colibri
nohup ./c/coli serve --model "$M" --port 8010 --host 0.0.0.0 > ~/coli-serve.log 2>&1 < /dev/null &
for i in $(seq 1 60); do sleep 10; curl -s -m 5 localhost:8010/v1/models >/dev/null && break; done
tail -5 ~/coli-serve.log; curl -s localhost:8010/v1/models | head -c 300; echo
for q in "Объясни простыми словами, почему небо голубое. Ответ 3-4 предложения." "Напиши функцию на Python, которая проверяет, является ли строка палиндромом, с коротким пояснением."; do
  t0=$(date +%s.%N)
  curl -s -m 900 localhost:8010/v1/chat/completions -H 'Content-Type: application/json' \
    -d "{\"model\":\"x\",\"max_tokens\":200,\"messages\":[{\"role\":\"user\",\"content\":\"$q\"}]}" > /tmp/r.json
  t1=$(date +%s.%N)
  python3 -c "
import json,sys;r=json.load(open('/tmp/r.json'));u=r.get('usage',{});dt=$t1-$t0
print('TIME %.1fs tokens %s -> %.2f tok/s overall'%(dt,u.get('completion_tokens'),(u.get('completion_tokens') or 0)/dt))
print(r['choices'][0]['message']['content'][:700])" 2>&1 || head -c 500 /tmp/r.json
done
grep -i "tok/s\|decode" ~/coli-serve.log | tail -4
free -g | head -2
echo ==== CAMBER CLI
test -x ~/.camber/bin/camber || (curl -sL https://cli.cambercloud.com/install-v2.sh | bash) >/tmp/cam.log 2>&1; tail -3 /tmp/cam.log
~/.camber/bin/camber version 2>&1 | head -3
~/.camber/bin/camber --help 2>&1 | head -40
~/.camber/bin/camber job --help 2>&1 | head -30
