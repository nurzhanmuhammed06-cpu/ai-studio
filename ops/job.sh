# hosts: a1
# 2026-12-05T15:33:48Z
cd ~/colibri
echo --- compose; cat docker-compose.yml | head -60
echo --- Dockerfile.slim; head -60 Dockerfile.slim
echo --- docker dir; ls docker
echo --- c; ls c | head; file c/coli | cut -c1-150; head -5 c/coli
sudo iptables -S INPUT | head -15
free -m | head -2; du -sh ~/colibri-models/* 2>/dev/null
