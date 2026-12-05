# hosts: runner
# 2026-12-05T02:01:18Z
set -o pipefail
$S $OLD 'bash -s' <<'IN' 2>&1 | grep -v Warning
cd ~/ai-studio
python3 -m venv /tmp/ociv >/dev/null 2>&1 || { sudo apt-get install -y -qq python3-venv >/dev/null; python3 -m venv /tmp/ociv; }
/tmp/ociv/bin/pip install -q --disable-pip-version-check oci >/tmp/ocipip.log 2>&1 || tail -5 /tmp/ocipip.log
sudo /tmp/ociv/bin/python - <<'PY'
import glob, os, oci
d = os.path.expanduser("~ubuntu/ai-studio/var/oci")
cfgf = [f for f in glob.glob(d + "/*") if open(f, errors="ignore").read().lstrip().startswith("[")]
print("config files:", [os.path.basename(f) for f in cfgf])
import re, tempfile
pem = [f for f in glob.glob(d + "/*") if "PRIVATE KEY" in open(f, errors="ignore").read()]
txt = re.sub(r"(?m)^key_file\s*=.*$", "key_file=" + pem[0], open(cfgf[0]).read())
tf = tempfile.NamedTemporaryFile("w", delete=False); tf.write(txt); tf.close(); os.chmod(tf.name, 0o600)
cfg = oci.config.from_file(tf.name); os.unlink(tf.name)
print("region:", cfg["region"])
comp = cfg["tenancy"]
cc, vn = oci.core.ComputeClient(cfg), oci.core.VirtualNetworkClient(cfg)
target = None
for inst in oci.pagination.list_call_get_all_results(cc.list_instances, comp).data:
    if inst.lifecycle_state != "RUNNING":
        continue
    for va in cc.list_vnic_attachments(comp, instance_id=inst.id).data:
        v = vn.get_vnic(va.vnic_id).data
        print("instance", inst.shape, v.public_ip)
        if v.public_ip == "130.61.170.124":
            target = v
if not target:
    raise SystemExit("A1 VNIC not found in this tenancy")
sub = vn.get_subnet(target.subnet_id).data
M = oci.core.models
for sl_id in sub.security_list_ids:
    sl = vn.get_security_list(sl_id).data
    rules = list(sl.ingress_security_rules)
    have = {(r.protocol, (r.tcp_options or r.udp_options).destination_port_range.min if (r.tcp_options or r.udp_options) and (r.tcp_options or r.udp_options).destination_port_range else None) for r in rules}
    added = []
    for proto, port in (("6", 80), ("6", 443), ("17", 443)):
        if (proto, port) in have:
            continue
        rng = M.PortRange(min=port, max=port)
        rules.append(M.IngressSecurityRule(source="0.0.0.0/0", protocol=proto, is_stateless=False,
                                           tcp_options=M.TcpOptions(destination_port_range=rng) if proto == "6" else None,
                                           udp_options=M.UdpOptions(destination_port_range=rng) if proto == "17" else None,
                                           description="KARA web (Caddy HTTPS)"))
        added.append(f"{'tcp' if proto == '6' else 'udp'}/{port}")
    if added:
        vn.update_security_list(sl_id, M.UpdateSecurityListDetails(ingress_security_rules=rules))
    print("security list", sl.display_name, "added:", added or "nothing (already open)")
    break
PY
rm -rf /tmp/ociv
IN
echo "## reachability of 80 from runner (expect refused/connection, not timeout)"
timeout 8 bash -c 'echo > /dev/tcp/130.61.170.124/80' && echo "80 reachable (something listens)" || echo "80: no listener or blocked (rc $?)"
