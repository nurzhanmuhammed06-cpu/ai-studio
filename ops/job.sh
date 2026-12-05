# hosts: a1
# 2026-12-05T23:45:35Z
cat > ~/qwen4/dl.sh <<'SH'
#!/bin/bash
exec >>~/qwen4/dl.log 2>&1
cd ~/qwen4; mkdir -p m; cd m
B=https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/UD-IQ3_XXS
for f in Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf Qwen4-35B-A3B-UD-IQ3_XXS-00002-of-00002.gguf; do
  for t in 1 2 3 4 5; do nice -n 15 curl -sSL -C - --retry 5 -o $f $B/$f && break; sleep 30; done
  ls -la $f
done
echo DL_DONE
SH
chmod +x ~/qwen4/dl.sh; nohup ~/qwen4/dl.sh >/dev/null 2>&1 &
sleep 20; tail -5 ~/qwen4/prep.log; ls -la ~/qwen4/m
