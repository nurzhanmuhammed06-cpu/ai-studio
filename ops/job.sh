# hosts: a1 aws
# 2026-12-05T12:39:45Z
case "$(hostname)" in
wayne-a1)
  cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
  sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
  for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
  sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
  sleep 10; curl -s -o /dev/null -w "web %{http_code}\n" http://127.0.0.1:8787/api/mega
  lscpu | grep -E "Model name|^CPU\(s\)"; free -g | sed -n 2p ;;
ip-172-31-12-156)
  curl -s -m 3 http://169.254.169.254/latest/meta-data/instance-type 2>/dev/null || TOKEN=$(curl -s -m 3 -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60") && curl -s -m 3 -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-type; echo
  lscpu | grep -E "Model name|^CPU\(s\)"; free -g | sed -n 2p; df -h / | tail -1 ;;
esac
