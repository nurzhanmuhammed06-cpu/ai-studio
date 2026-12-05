# hosts: a1
# 2026-12-05T23:42:03Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
df -h / | cat; du -sh ~/colibri-models/* 2>/dev/null
cd ~/colibri && git log --oneline -3 2>&1 | cat; git remote -v 2>&1 | head -1
git fetch -q 2>&1 | tail -2; git log --oneline HEAD..@{u} 2>&1 | head -10
./c/coli --help 2>&1 | head -30
./c/coli models 2>&1 | head -30
grep -rli "qwen4" --include=* . 2>/dev/null | head -10
which cmake gcc g++ 2>&1; lscpu | grep -i "model name\|flags" | cut -c1-200
