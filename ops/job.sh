# hosts: a1
# 2026-12-05T23:42:59Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cd ~/colibri
git status -sb | head -2; git log -1 --format='%ci %s' | cat
timeout 60 git fetch origin 2>&1 | tail -2; git log --oneline HEAD..origin/HEAD 2>/dev/null | wc -l; git log origin/HEAD -3 --format='%ci %s' 2>/dev/null | cat
git log origin/HEAD --oneline -i --grep=qwen4 2>/dev/null | head -10
grep -n -i "qwen4" c/family_registry.py | head -20
git show origin/HEAD:c/family_registry.py 2>/dev/null | grep -n -i "qwen4" | head -20
./c/coli setup --help 2>&1 | head -30
