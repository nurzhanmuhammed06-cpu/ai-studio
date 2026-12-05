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
  *"ps -q studio"*) [ -f {tmp_path}/SAME_CONTAINER ] && echo abc123 ;;
  *inspect*) echo true ;;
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
    assert "builder prune -f --filter until=72h" in (tmp / "docker.log").read_text()  # the disk does not fill up
    assert "image prune -f" in (tmp / "docker.log").read_text()  # nor with the old version's images

    old = head()
    (tmp / "BUILD_FAIL").write_text("")
    push("сломанная версия")
    res = run_update()
    assert not res["ok"] and res["rolled_back"] and head() == old and "build failed" in res["log_tail"]
    (tmp / "BUILD_FAIL").unlink()

    (tmp / "NO_BOOT").write_text("")
    res = run_update()  # builds, but the new bot never says it started → back to the old commit
    assert not res["ok"] and res["rolled_back"] and head() == old and "4 минуты" in res["message"]


def test_an_update_that_does_not_change_the_image_is_not_a_failed_boot(server):
    """05.12.2026: commits outside the image (ops/job.sh) left the bot running as it was, so no new «booted» came;
    the updater waited 4 minutes, «rolled back», and self-improvement failed this way every 5 minutes."""
    tmp, run_update, push, head = server
    (tmp / "NO_BOOT").write_text("")
    (tmp / "SAME_CONTAINER").write_text("")
    new = push("ops: job")
    res = run_update()
    assert res["ok"] and not res["rolled_back"] and head() == new and "4 минуты" not in res["message"]


def test_updater_applies_self_changes_reverts_them_merges_github_and_obeys_the_stop(server):
    tmp, run_update, push, head = server
    repo = tmp / "srv"
    d = repo / "var" / "update"
    (repo / "b.txt").write_text("старое\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-qm", "b")
    from app.upgrade import make_patch
    base, new = tmp / "base", tmp / "new"
    for x in (base, new):
        x.mkdir()
        (x / "requirements.txt").write_text((repo / "a.txt").read_text())
    (new / "requirements.txt").write_text("улучшено\n")
    patch, _ = make_patch(base, new)
    assert patch
    # make the patch target a real tracked file: requirements.txt in the server repo
    (repo / "requirements.txt").write_text((repo / "a.txt").read_text())
    _git(repo, "add", "requirements.txt")
    _git(repo, "commit", "-qm", "reqs")
    (d / "patches").mkdir()
    (d / "patches" / "7.patch").write_text(patch)

    def run(**req):
        su._write_json(d / "request.json", req)
        env = {**os.environ, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "WAYNE_BOOT_CHECKS": "2",
               "WAYNE_BOOT_SLEEP": "0.2", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory",
               "GIT_CONFIG_VALUE_0": "*"}
        subprocess.run(["bash", str(UPDATER), str(repo), "root"], check=True, env=env, timeout=60)
        return json.loads((d / "result.json").read_text())

    (d / "upgrade.off").write_text("1")
    res = run(action="self", patch="patches/7.patch", message="лучше", task=7)
    assert not res["ok"] and "выключено" in res["message"]
    (d / "upgrade.off").unlink()
    res = run(action="self", patch="../../a.txt", message="побег", task=7)
    assert not res["ok"] and "нет файла" in res["message"]
    before = head()
    res = run(action="self", patch="patches/7.patch", message="лучше", task=7)
    assert res["ok"] and res["task"] == 7 and res["action"] == "self" and res["changes"] == ["лучше"]
    assert (repo / "requirements.txt").read_text() == "улучшено\n"
    mine = head()
    # the server's own commit is handed to GitHub for development elsewhere (Claude Code merges it)
    shared = subprocess.run(["git", "-C", str(tmp / "origin"), "rev-parse", "bruce/self-upgrades"],
                            capture_output=True, text=True).stdout.strip()
    assert res["shared"] and shared == mine
    log = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%an %s"], capture_output=True, text=True).stdout
    assert mine != before and "KARA (upgrade control) upgrade: лучше" in log

    # GitHub moves on while the server has its own commit: /update merges both
    push("с гитхаба")
    res = run_update()
    assert res["ok"] and res["changed"] and (repo / "a.txt").read_text() == "с гитхаба"
    assert (repo / "requirements.txt").read_text() == "улучшено\n"

    # the canary asks to undo the self-change
    res = run(action="revert", rev=mine, message="лучше", task=7)
    assert res["ok"] and res["action"] == "revert"
    assert (repo / "requirements.txt").read_text() != "улучшено\n" and (repo / "a.txt").read_text() == "с гитхаба"
    res = run(action="revert", rev="deadbeef", message="x")
    assert not res["ok"] and "нет в истории" in res["message"]

    # both sides change the same line: no merge on the server; its version goes to GitHub for merging elsewhere
    (repo / "a.txt").write_text("сервер\n")
    _git(repo, "commit", "-qam", "upgrade: сервер")
    srv = head()
    push("гитхаб снова")
    res = run_update()
    assert not res["ok"] and res["conflict"] and res["shared"] and head() == srv
    assert subprocess.run(["git", "-C", str(tmp / "origin"), "rev-parse", "bruce/self-upgrades"],
                          capture_output=True, text=True).stdout.strip() == srv
    assert "слей самоулучшения KARA" in su.format_result(res)


def test_updater_refuses_a_full_disk_and_a_half_rolled_back_tree(server):
    # what happened on the server: a build on a full disk failed, the rollback could not rewrite the files,
    # and old files stayed under a new HEAD. Now the updater cleans Docker first and never builds on a full disk,
    # and it refuses to build when tracked files do not match HEAD.
    tmp, run_update, push, head = server
    repo = tmp / "srv"
    push("новая версия")
    (tmp / "bin" / "df").write_text("#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
                                    "echo '/dev/root 30000000 29000000 1048576 97% /'\n")  # 1 GB free
    (tmp / "bin" / "df").chmod(0o755)
    old = head()
    res = run_update()
    assert not res["ok"] and "мало места" in res["message"] and head() == old
    log = (tmp / "docker.log").read_text()
    assert "builder prune -af" in log and "image prune -f" in log and "compose build" not in log
    (tmp / "bin" / "df").unlink()

    (repo / "a.txt").write_text("старый файл под новым HEAD")
    res = run_update()
    assert not res["ok"] and "не совпадают" in res["message"] and "git stash" in res["message"] and head() == old
    _git(repo, "checkout", "--", "a.txt")
    res = run_update()
    assert res["ok"] and res["changed"] and head() != old
