# hosts: a1
# 2026-12-05T05:55:54Z
cd ~/ai-studio
sudo docker rm -f ai-studio-sandbox-run-66c0bd438d6d </dev/null >/dev/null 2>&1 && echo "removed stale exam container"
for m in qwen3.5:4b; do
  echo "== $m"; sudo docker exec ollama-bench sh -c "ollama run --verbose --think=false $m 'Объясни в трёх предложениях, что такое фотосинтез.' 2>&1" </dev/null | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g' | grep -vE "^\s*$" | tail -12
done
sudo docker exec ollama-bench sh -c "ollama run --verbose --think=false qwen3.5:4b 'Напиши функцию на Python, которая проверяет, является ли строка палиндромом. Только код.' 2>&1" </dev/null | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g' | grep -vE "^\s*$" | tail -14
