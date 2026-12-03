"""/update: the bot side (request, results) and the host script on a real git repo with a fake `docker`."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from app import self_update as su

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "scripts" / "wayne_updater.sh"


def test_request_result_and_formatting(tmp_path):
    d = su.update_dir(tmp_path)
    assert not su.installed(d)
    assert su.request(d, 1) and not su.request(d, 1)  # one at a time
    assert not su.stale_request(d) and su.stale_request(d, time.time() + 1000)
    (d / "request.json").unlink()
    su._write_json(d / "result.json", {"id": f"{int(time.time())}-1", "state": "running"})
    assert not su.request(d, 1) and su.take_result(d) is None
    su._write_json(d / "result.json", {"id": "5-1", "state": "done", "ok": True, "changed": True,
                                       "new": "abcdef123", "changes": ["GIMP: запасной способ"]})
    res = su.take_result(d)
    assert res and su.take_result(d) is None  # reported once
    text = su.format_result(res)
    assert "abcdef1" in text and "GIMP: запасной способ" in text
    assert "Обновлений нет" in su.format_result({"ok": True, "changed": False, "new": "x"})
    bad = su.format_result({"ok": False, "rolled_back": True, "message": "не собралась", "log_tail": "Error 1"})
    assert "Вернул прежнюю" in bad and "Error 1" in bad


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def server(tmp_path):
    if os.geteuid() != 0 or not shutil.which("runuser"):
        pytest.skip("needs root and runuser (as the systemd service)")
    origin, repo = tmp_path / "origin", tmp_path / "srv"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("1")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "first")
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    _git(repo, "config", "user.email", "t@t")
    (repo / "var" / "update").mkdir(parents=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # fake docker: logs calls, fails the build when BUILD_FAIL exists, "starts" the bot unless NO_BOOT exists
    (bin_ / "docker").write_text(f"""#!/bin/sh
echo "$*" >> {tmp_path}/docker.log
case "$*" in
  *build*) [ -f {tmp_path}/BUILD_FAIL ] && {{ echo "Error: build failed"; exit 1; }} ;;
  *"up -d"*) [ -f {tmp_path}/NO_BOOT ] || python3 -c "import time; print(time.time())" > {repo}/var/update/booted ;;
esac
exit 0
""")
    (bin_ / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "WAYNE_BOOT_CHECKS": "2", "WAYNE_BOOT_SLEEP": "0.2",
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}

    def run_update():
        su.request(repo / "var" / "update", 1)
        subprocess.run(["bash", str(UPDATER), str(repo), "root"], check=True, env=env, timeout=60)
        return json.loads((repo / "var" / "update" / "result.json").read_text())

    def push(msg):
        (origin / "a.txt").write_text(msg)
        _git(origin, "commit", "-qam", msg)
        return subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()

    def head():
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
    return tmp_path, run_update, push, head


def test_updater_no_changes_then_update_then_build_failure_then_no_boot(server):
    tmp, run_update, push, head = server
    res = run_update()
    assert res["ok"] and not res["changed"] and res["state"] == "done"

    new = push("добавил /update")
    res = run_update()
    assert res["ok"] and res["changed"] and res["new"] == new and head() == new
    assert res["changes"] == ["добавил /update"]
    assert "up -d studio sandbox" in (tmp / "docker.log").read_text()

    old = head()
    (tmp / "BUILD_FAIL").write_text("")
    push("сломанная версия")
    res = run_update()
    assert not res["ok"] and res["rolled_back"] and head() == old and "build failed" in res["log_tail"]
    (tmp / "BUILD_FAIL").unlink()

    (tmp / "NO_BOOT").write_text("")
    res = run_update()  # builds, but the new bot never says it started → back to the old commit
    assert not res["ok"] and res["rolled_back"] and head() == old and "4 минуты" in res["message"]
