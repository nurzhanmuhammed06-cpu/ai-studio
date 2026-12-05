# hosts: a1 aws
# 2026-12-05T12:15:27Z
case "$(hostname)" in
wayne-a1)
  cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
  sudo docker compose exec -T ollama ollama rm qwen3.5:35b-a3b </dev/null 2>&1 | tail -1
  for h in 100.87.101.81 desktop; do
    echo "banner $h: $(sudo docker compose exec -T guacd sh -c "timeout 3 nc $h 5901 </dev/null | head -c 12" </dev/null 2>&1 | tr -dc '[:print:]')"
  done
  grep -c '^AWS_DESKTOP_VNC_PASSWORD=' .env; grep -c '^DESKTOP_VNC_PASSWORD=' .env
  sudo docker compose logs --since 30m guacd </dev/null 2>&1 | grep -vE "INFO:\s+(User|Last user|Connection|Creating|Joining|Loading|Starting|Guacamole proxy|Listening)" | tail -15
  sudo docker compose logs --tail 10 desktop </dev/null 2>&1 | tail -5 ;;
ip-172-31-12-156)
  sudo docker logs --tail 25 kara-desktop 2>&1 | tail -15
  sudo docker exec kara-desktop sh -c 'ps aux | grep -E "Xtigervnc|xfce" | grep -v grep | head -3' ;;
esac
