# hosts: a1
# 2026-12-04T22:40:08Z
cd ~/ai-studio
sudo docker compose run --rm --no-deps -T --entrypoint sh studio -c '
for b in agy claude codex copilot node ffmpeg; do printf "%s: " $b; command -v $b >/dev/null && ($b --version 2>&1 | head -1) || echo MISSING; done
python -c "from playwright.sync_api import sync_playwright as p; b=p().start().chromium.launch(); print(\"chromium ok\", b.version); b.close()"
python -c "import app.services; print(\"import ok\")"'
