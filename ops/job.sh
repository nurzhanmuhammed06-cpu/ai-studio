# hosts: runner
# 2026-12-05T02:04:33Z
$S $OLD 'cd ~/ai-studio/var/oci && for f in *; do echo "$f: $(sudo head -c 40 "$f" | head -1 | sed -E "s/(ocid1[^.]*\.[^.]*\.)[^ ]*/\1…/")  lines=$(sudo wc -l < "$f")"; done; sudo grep -oE "^[a-z_]+" config' 2>&1 | grep -v Warning
