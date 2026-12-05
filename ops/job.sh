# hosts: a1
# 2026-12-05T05:44:41Z
cd ~/ai-studio
sudo mkdir -p var/ollama
sudo docker rm -f ollama-bench >/dev/null 2>&1
sudo docker run -d --name ollama-bench -v $PWD/var/ollama:/root/.ollama --memory 12g ollama/ollama:0.40.21 </dev/null >/dev/null || sudo docker run -d --name ollama-bench -v $PWD/var/ollama:/root/.ollama --memory 12g ollama/ollama:latest </dev/null >/dev/null
sleep 8
for m in qwen3.5:4b qwen3:4b gemma4:4b gemma3:4b qwen3.5:9b qwen3:8b llama3.2:3b; do
  if timeout 900 sudo docker exec ollama-bench ollama pull $m >/tmp/pull.log 2>&1; then
    echo "PULLED $m"
    sudo docker exec ollama-bench sh -c "cat > /tmp/q.json <<J
{\"model\":\"$m\",\"prompt\":\"Объясни в трёх предложениях, что такое фотосинтез.\",\"stream\":false,\"think\":false,\"options\":{\"num_predict\":120}}
J
curl -s localhost:11434/api/generate -d @/tmp/q.json" </dev/null > /tmp/r.json 2>/dev/null || true
    python3 -c "
import json;d=json.load(open('/tmp/r.json'))
ec,ed=d.get('eval_count',0),d.get('eval_duration',1); pc,pd=d.get('prompt_eval_count',0),d.get('prompt_eval_duration',1); ld=d.get('load_duration',0)
print('  speed %.1f tok/s, prompt %.1f tok/s, load %.1fs'%(ec/ed*1e9, pc/pd*1e9, ld/1e9)); print('  ', d.get('response','')[:200].replace(chr(10),' '))" 2>&1 | head -3
  else echo "no $m: $(tail -1 /tmp/pull.log | cut -c1-120)"; fi
done
sudo docker exec ollama-bench ollama list </dev/null; du -sh var/ollama; df -h / | tail -1
