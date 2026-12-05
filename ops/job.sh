# hosts: a1
# 2026-12-05T05:57:30Z
cd ~/ai-studio
sudo docker rm -f ollama-bench >/dev/null 2>&1
sudo docker run -d --name ollama-bench -p 127.0.0.1:11435:11434 -e OLLAMA_KEEP_ALIVE=30m -v $PWD/var/ollama:/root/.ollama --memory 10g ollama/ollama:0.40.21 </dev/null >/dev/null
sleep 6
python3 - <<'P'
import json, time, urllib.request
def ask(extra):
    body={"model":"qwen3.5:4b","messages":[{"role":"user","content":"Сколько будет 17*23? Ответь числом."}],"max_tokens":400,**extra}
    t=time.time()
    r=urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:11435/v1/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"}),timeout=600)
    d=json.load(r); m=d["choices"][0]["message"]
    print(extra, "%.1fs"%(time.time()-t), "content:",repr((m.get("content") or "")[:80]), "| reasoning chars:", len(m.get("reasoning") or m.get("reasoning_content") or ""), d.get("usage"))
ask({})  # warm-up load
ask({})
ask({"reasoning_effort":"none"})
ask({"think":False})
P
