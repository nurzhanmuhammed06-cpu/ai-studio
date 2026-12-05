# hosts: a1
# 2026-12-05T23:44:09Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
curl -s https://huggingface.co/api/models/unsloth/Qwen4-35B-A3B-GGUF/tree/main | python3 -c "
import json,sys
try:
  d=json.load(sys.stdin)
  for f in d: print(f.get('type'), f.get('path'), round((f.get('size') or 0)/1e9,2))
except Exception as e: print('ERR',e)"
curl -s "https://huggingface.co/api/models/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-IQ3_XXS" | python3 -c "
import json,sys
d=json.load(sys.stdin)
for f in d: print(f.get('path'), round((f.get('size') or 0)/1e9,2))" 2>&1 | head
timeout 30 git ls-remote https://github.com/ggml-org/llama.cpp HEAD | cat
