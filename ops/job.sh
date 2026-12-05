# hosts: aws
# 2026-12-05T00:05:26Z
echo "## aws"; tailscale ip -4 2>/dev/null; sudo docker ps --format '{{.Names}} {{.Status}}' </dev/null
sudo ss -ltnp | grep -E ':8787|:22 ' | head
which socat || echo "no socat"
