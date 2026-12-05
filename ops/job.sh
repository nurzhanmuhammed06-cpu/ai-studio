# hosts: a1
# 2026-12-05T05:04:05Z
cd ~/ai-studio
sudo docker compose exec -T studio python3 -c "
import re
p='/usr/local/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-arm64/vendor/aarch64-unknown-linux-musl/bin/codex'
b=open(p,'rb').read()
pats=[rb'approval_mode',rb'tools_approval',rb'interactive approval is unavailable',rb'approve_for_me',rb'trust_level',rb'default_tools',rb'elicitation',rb'auto_approve',rb'approve-for-me']
for pat in pats:
    seen=set()
    for m in re.finditer(re.escape(pat),b):
        s=b[max(0,m.start()-120):m.end()+160]
        txt=re.sub(rb'[^\x20-\x7e]',b'|',s).decode()
        k=txt[100:200]
        if k in seen: continue
        seen.add(k); print(pat.decode(),'::',txt); 
        if len(seen)>=4: break
" </dev/null 2>&1 | tail -60
