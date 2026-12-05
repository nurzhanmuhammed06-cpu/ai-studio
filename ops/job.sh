# hosts: a1
# 2026-12-05T23:43:22Z
cd ~/colibri; ./c/coli setup --list --all --no-gpu 2>&1 | head -40
sed -n 1650,1675p c/family_registry.py
