# hosts: a1
# 2026-12-04T23:49:42Z
cd ~/ai-studio
git fetch -q origin claude/quirky-thompson-kfy9b6 </dev/null
T=$(mktemp -d); git archive FETCH_HEAD | tar -x -C "$T"
sudo timeout 900 docker compose run --rm --no-deps -T -u 0 --entrypoint bash -v "$T:/work" -w /work sandbox -c \
  'python -m venv /tmp/v >/dev/null && /tmp/v/bin/pip install -q --disable-pip-version-check -r requirements-dev.txt >/tmp/pip.log 2>&1; ffmpeg -version | head -1; /tmp/v/bin/python -m pytest -q -p no:cacheprovider -rfEs tests/test_editor.py tests/test_video.py 2>&1 | grep -E "passed|failed|FAILED|rate" | tail' </dev/null
sudo rm -rf "$T"
