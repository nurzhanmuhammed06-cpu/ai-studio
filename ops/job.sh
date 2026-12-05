# hosts: a1
# 2026-12-05T15:01:50Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "in .env: $(sudo grep -c '^CAMBER_API_KEY=.\+' .env) (1 = есть и не пустой)"
sudo docker compose exec -T studio sh -c 'test -n "$CAMBER_API_KEY" && echo "в контейнере KARA: есть" || echo "в контейнере KARA: нет"' </dev/null
ls -la ~/.camber/bin/camber 2>&1 | tail -1
if [ -x ~/.camber/bin/camber ]; then
  K=$(sudo sed -n 's/^CAMBER_API_KEY=//p' .env | tr -d '"'"'"'\r')
  CAMBER_API_KEY="$K" ~/.camber/bin/camber version 2>&1 | head -2
  CAMBER_API_KEY="$K" timeout 60 ~/.camber/bin/camber me 2>&1 | sed -E 's/[A-Za-z0-9_-]{30,}/***/g' | head -8
  CAMBER_API_KEY="$K" ~/.camber/bin/camber --help 2>&1 | head -40
fi
