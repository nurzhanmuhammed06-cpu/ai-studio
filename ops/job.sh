# hosts: a1
# 2026-12-05T23:52:59Z
sudo systemctl stop colibri; sleep 3; free -m | head -2
cd ~/qwen4
M=m/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf
nohup ./llama.cpp/build/bin/llama-server --model $M --host 127.0.0.1 --port 8011 -t 4 -c 16384 \
  --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --jinja > server.log 2>&1 &
for i in $(seq 1 60); do curl -s 127.0.0.1:8011/health | grep -q ok && break; sleep 5; done
curl -s 127.0.0.1:8011/health; echo; tail -5 server.log | cut -c1-200
cat > /tmp/t.py <<'PY'
import json, time, urllib.request
def ask(q, think, n=400):
    body = {"messages": [{"role": "user", "content": q}], "max_tokens": n,
            "chat_template_kwargs": {"enable_thinking": think},
            "temperature": 1.0 if think else 0.7, "top_p": 0.95 if think else 0.8, "top_k": 20}
    t = time.time()
    r = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8011/v1/chat/completions",
        json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=900))
    tm = r.get("timings", {})
    c = r["choices"][0]["message"]
    print(f"--- think={think} {time.time()-t:.1f}s gen {tm.get('predicted_per_second',0):.2f} tok/s prompt {tm.get('prompt_per_second',0):.1f} tok/s, out {r['usage']['completion_tokens']} tok")
    print("A:", (c.get("content") or "")[:500].replace("\n", " | "))
ask("Сколько будет 17*23? Ответь числом.", False, 20)
ask("Напиши функцию на Python, которая проверяет, является ли строка палиндромом, игнорируя регистр и пробелы. Только код.", False, 200)
ask("У Маши 3 брата. У каждого брата 2 сестры. Сколько сестёр у Маши? Коротко объясни.", False, 150)
ask("Поезд выехал в 14:40 и ехал 2 ч 35 мин. Во сколько он прибыл?", True, 800)
PY
python3 /tmp/t.py 2>&1
free -m | head -2; grep -E "MemoryCurrent" /dev/null; ps -o rss= -C llama-server | awk '{print "rss MB", $1/1024}'
