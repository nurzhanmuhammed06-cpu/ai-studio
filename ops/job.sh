# hosts: a1 aws
# 2026-12-05T12:12:03Z
case "$(hostname)" in
wayne-a1)
  cd ~/ai-studio
  for hp in 100.87.101.81:5901 desktop:5901 100.105.168.36:3389; do
    h=${hp%:*}; p=${hp#*:}
    r=$(sudo docker compose exec -T guacd sh -c "timeout 4 nc -z $h $p && echo ok || echo FAIL" </dev/null 2>&1 | tail -1)
    echo "guacd -> $hp: $r"
  done
  timeout 4 bash -c '</dev/tcp/100.87.101.81/5901' && echo "host -> aws ok" || echo "host -> aws FAIL"
  tailscale status 2>/dev/null | head -8
  sudo docker compose logs --tail 15 guacd </dev/null 2>&1 | grep -iE "error|unreach|fail|connected" | tail -8
  free -m | sed -n 2p ;;
ip-172-31-12-156)
  sudo docker ps -a --format '{{.Names}} {{.Status}}' </dev/null
  sudo ss -ltnp | grep 5901
  sudo iptables -S DOCKER-USER 2>/dev/null | head
  free -m | sed -n 2p; tailscale status 2>/dev/null | head -3 ;;
esac
