# hosts: a1
# 2026-12-05T23:46:45Z
for i in $(seq 1 170); do grep -q BUILD_DONE ~/qwen4/prep.log && grep -q DL_DONE ~/qwen4/dl.log && break; sleep 10; done
tail -6 ~/qwen4/prep.log; tail -3 ~/qwen4/dl.log; ls -la ~/qwen4/m; ~/qwen4/llama.cpp/build/bin/llama-server --help 2>&1 | grep -E -- "--ple|--load-mode|--lazy-mode|spec-type|--reasoning " | head
