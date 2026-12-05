# hosts: a1
# 2026-12-05T03:24:06Z
cd ~/ai-studio
T=$(mktemp -d); git archive HEAD | tar -x -C "$T"
sudo timeout 1500 docker compose run --rm --no-deps -T -u 0 --entrypoint bash -v "$T:/work" -w /work sandbox -c '
python -m venv /tmp/v >/dev/null && /tmp/v/bin/pip install -q --disable-pip-version-check -r requirements-dev.txt >/tmp/pip.log 2>&1 || tail -5 /tmp/pip.log
echo "PLAYWRIGHT_BROWSERS_PATH=$PLAYWRIGHT_BROWSERS_PATH"; ls /opt/pw-browsers 2>&1 | head
start=$(date +%s)
timeout 700 /tmp/v/bin/python -m pytest -p no:cacheprovider -o addopts="" -v --durations=15 2>&1 > /tmp/out.txt; echo "pytest rc $? after $(( $(date +%s)-start ))s"
grep -cE "PASSED|FAILED|ERROR" /tmp/out.txt; tail -5 /tmp/out.txt | cut -c1-200
echo "## last tests started"; grep -E "::" /tmp/out.txt | tail -4 | cut -c1-200
echo "## slowest"; sed -n "/slowest/,/====/p" /tmp/out.txt | head -18 | cut -c1-160
' </dev/null
sudo rm -rf "$T"
