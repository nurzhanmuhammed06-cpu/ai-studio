"""The sandbox runner must not leave processes behind: orphans (a browser, `cmd &`, a hung test) used to pile up
until the container hit pids_limit and every exam failed with «fork: retry» (found by the live self-improvement
test, 05.12.2026)."""
import importlib.util
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ROOT", str(tmp_path))
    spec = importlib.util.spec_from_file_location("sandbox_server", ROOT / "sandbox" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers kill(0); it is dead for our purpose
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


def wait_dead(pid: int) -> bool:
    for _ in range(50):
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_background_leftovers_die_with_the_command(tmp_path, monkeypatch):
    srv = load(tmp_path, monkeypatch)
    r = srv.run("p", "sleep 300 & echo $!", 20)
    assert r["code"] == 0
    assert wait_dead(int(r["stdout"].strip()))


def test_timeout_kills_the_whole_group(tmp_path, monkeypatch):
    srv = load(tmp_path, monkeypatch)
    pidfile = tmp_path / "p" / "child.pid"
    r = srv.run("p", f"sleep 300 & echo $! > {pidfile}; wait", 1)
    assert r["code"] == -9 and "timeout" in r["stderr"]
    assert wait_dead(int(pidfile.read_text().strip()))


def test_cwd_must_stay_inside_work(tmp_path, monkeypatch):
    srv = load(tmp_path, monkeypatch)
    assert srv.run("../etc", "true", 5)["code"] == -1
