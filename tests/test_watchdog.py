"""The spare server's watchdog (scripts/kara_watchdog.sh): one message after ~15 minutes of silence, one when
KARA is back, nothing in between; it reads the bot token from .env and never prints it."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "kara_watchdog.sh"


def run(tmp, up: bool):
    env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", KARA_WATCHDOG_STATE=str(tmp / "state"),
               UP="1" if up else "0", LOG=str(tmp / "curl.log"))
    return subprocess.run(["bash", str(SCRIPT), str(tmp)], env=env, capture_output=True, text=True, timeout=30)


def test_watchdog_writes_once_when_kara_is_down_and_once_when_back(tmp_path):
    (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=123:abc\nOWNER_TELEGRAM_IDS=11,22\n")
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "curl"
    fake.write_text('#!/bin/bash\necho "$@" >> "$LOG"\n'
                    'case "$*" in *health*) [ "$UP" = 1 ] && exit 0 || exit 7;; esac\nexit 0\n')
    fake.chmod(0o755)
    sent = lambda: [line for line in (tmp_path / "curl.log").read_text().splitlines() if "sendMessage" in line]  # noqa: E731
    for _ in range(2):
        r = run(tmp_path, up=False)
        assert r.returncode == 0 and "abc" not in r.stdout + r.stderr
    assert sent() == []  # two misses: maybe a restart, no alarm yet
    for _ in range(3):
        run(tmp_path, up=False)
    msgs = sent()
    assert len(msgs) == 2 and "не отвечает" in msgs[0] and "chat_id=11" in msgs[0] and "chat_id=22" in msgs[1]
    run(tmp_path, up=True)
    run(tmp_path, up=True)
    msgs = sent()
    assert len(msgs) == 4 and "снова на связи" in msgs[2]
