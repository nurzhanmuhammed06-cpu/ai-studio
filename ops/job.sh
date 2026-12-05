# hosts: a1
# 2026-12-05T23:02:32Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
mkdir -p ~/.kara-inbox && chmod 700 ~/.kara-inbox
[ -f ~/.kara-inbox/key.txt ] || age-keygen -o ~/.kara-inbox/key.txt 2>/dev/null
chmod 600 ~/.kara-inbox/key.txt
grep -o "age1[a-z0-9]*" ~/.kara-inbox/key.txt | head -1
