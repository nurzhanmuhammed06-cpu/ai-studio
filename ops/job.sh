# hosts: a1
# 2026-12-05T23:44:52Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
curl -s "https://huggingface.co/api/models/unsloth/Qwen4-35B-A3B-GGUF/tree/main/engram" | python3 -c "
import json,sys
for f in json.load(sys.stdin): print(f.get('path'), round((f.get('size') or 0)/1e9,2))"
curl -sL https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/raw/main/README.md | grep -n -i -E "llama-server|llama-cli|--ple|engram|-ot |mtp|flag" | head -30
mkdir -p ~/qwen4 && cat > ~/qwen4/prep.sh <<'SH'
#!/bin/bash
set -x
exec >>~/qwen4/prep.log 2>&1
date
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q cmake libcurl4-openssl-dev >/dev/null
cd ~/qwen4
[ -d llama.cpp ] || git clone -q --depth 1 https://github.com/ggml-org/llama.cpp
cd llama.cpp && git log -1 --format='%ci %h %s'
nice -n 15 cmake -B build -DGGML_NATIVE=ON -DLLAMA_CURL=ON -DCMAKE_BUILD_TYPE=Release >/dev/null && nice -n 15 cmake --build build -j 3 --target llama-server llama-cli llama-bench 2>&1 | tail -3
ls -la build/bin | head
echo BUILD_DONE
SH
chmod +x ~/qwen4/prep.sh; nohup ~/qwen4/prep.sh >/dev/null 2>&1 &
echo started
