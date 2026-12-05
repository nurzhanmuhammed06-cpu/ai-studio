# hosts: aws a1
# 2026-12-05T12:20:52Z
B=claude/quirky-thompson-kfy9b6
case "$(hostname)" in
ip-172-31-12-156)
  cd ~/ai-studio && git fetch -q origin $B && git checkout -q FETCH_HEAD -- desktop scripts/kara_watchdog.sh
  IMG=$(sudo docker inspect -f '{{.Config.Image}}' kara-desktop); echo "image $IMG"
  sudo docker build -q -t "$IMG" desktop </dev/null | tail -1
  ARGS=$(sudo docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.ShmSize}}' kara-desktop); echo "was: $ARGS"
  sudo docker rm -f kara-desktop >/dev/null
  sudo docker run -d --name kara-desktop --restart unless-stopped -m 2g --shm-size 1g -p 5901:5901 \
    --env-file $HOME/kara-desktop.env -v $HOME/kara-desktop:/home/kara "$IMG" </dev/null | cut -c1-12
  sleep 8; sudo docker exec kara-desktop sh -c 'ps aux | grep Xtigervnc | grep -c Blacklist'
  sudo docker image prune -f </dev/null | tail -1 ;;
wayne-a1)
  cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
  sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
  for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
  sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
  sudo docker compose --profile desktop up -d --build desktop </dev/null 2>&1 | tail -1
  sleep 8; sudo docker compose exec -T desktop sh -c 'ps aux | grep Xtigervnc | grep -c Blacklist' </dev/null
  echo "banner aws: $(sudo docker compose exec -T guacd sh -c "timeout 3 nc 100.87.101.81 5901 </dev/null | head -c 12" </dev/null | tr -dc '[:print:]')" ;;
esac
