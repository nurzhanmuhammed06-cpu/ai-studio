"""Remote workers (roadmap R4): machines that do jobs the core cannot, e.g. the Azure Windows VM with Unity.

Pull model. A worker (worker/agent.py) polls the core's Worker API (app/worker_api.py) over a private network
(Tailscale), so the worker needs no open ports and survives restarts on either side:
- heartbeat: "I am alive and can do these things" (capabilities, e.g. ["shell", "unity"]);
- lease: "give me a job I can do". The job is leased to that worker for LEASE_S seconds; progress reports
  extend the lease. If the worker vanishes, the lease expires and the job goes back to the queue (up to
  MAX_JOB_ATTEMPTS times), so a crashed or switched-off VM never loses work silently;
- complete: the result, the log and the uploaded files. Completing twice is harmless (idempotent).

A task that needs a worker (app/remote.py) enqueues a job with a key unique per task and round, so a retried
task never creates a duplicate job, and then re-checks the job with executor.Deferred until it is done.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS workers (
    name TEXT PRIMARY KEY,
    capabilities TEXT NOT NULL DEFAULT '[]',
    info TEXT NOT NULL DEFAULT '{}',
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    key TEXT UNIQUE,
    capability TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',      -- queued | leased | done | failed | cancelled
    worker TEXT,
    lease_until REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    progress TEXT,
    result TEXT,
    error TEXT,
    files TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS remote_jobs_status ON remote_jobs(status, capability);
"""

ONLINE_S = 90            # a worker is online if it called within this time
LEASE_S = 15 * 60        # a job is the worker's for this long without news
MAX_JOB_ATTEMPTS = 3     # leases that may expire before the job fails
FINAL = ("done", "failed", "cancelled")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


class WorkerHub:
    # a job whose task was cancelled or failed is not handed out, and its worker is told to stop
    _TASK_ALIVE = ("(task_id IS NULL OR task_id NOT IN "
                   "(SELECT id FROM tasks WHERE status IN ('cancelled','failed')))")

    def __init__(self, db, files_dir: Path, *, lease_s: float = LEASE_S, online_s: float = ONLINE_S):
        self.db = db
        self.files_dir = Path(files_dir)
        self.lease_s, self.online_s = lease_s, online_s
        self.on_gpu_up = None  # called when a GPU worker comes up (app/kaggle_llm.KaggleLLM.pending_warm)
        with db._lock:
            db.conn.executescript(SCHEMA)

    # --- workers -------------------------------------------------------------------------------------------
    def heartbeat(self, name: str, capabilities: list[str], info: dict | None = None,
                  now: float | None = None) -> None:
        now = now or time.time()
        prev = self.db.one("SELECT last_seen FROM workers WHERE name=?", (name,))
        if prev and "gpu" in capabilities and 0 < now - prev["last_seen"] <= self.online_s:
            if name.startswith("camber"):  # Camber's hours are monthly (the student plan: 40 h)
                from .gpu import add_camber_time
                add_camber_time(self.db, now - prev["last_seen"], now=now)
            else:
                from .kaggle_llm import add_gpu_time  # the week's Kaggle GPU hours (quota ≈30 h)
                add_gpu_time(self.db, now - prev["last_seen"], llm=bool((info or {}).get("llm")), now=now)
        if not prev or now - prev["last_seen"] > self.online_s:
            # a worker just came up (e.g. the VM finished booting): tasks waiting for it re-check now
            self.db.execute("UPDATE tasks SET not_before=0 WHERE status='pending' AND kind IN "
                            "('remote','unity','blender','image','desktop','gen','upscale','subs','music','edit','trailer')")
        self.db.execute(
            "INSERT INTO workers(name, capabilities, info, last_seen) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE "
            "SET capabilities=excluded.capabilities, info=excluded.info, last_seen=excluded.last_seen",
            (name, json.dumps(sorted(set(capabilities))), json.dumps(info or {}, ensure_ascii=False)[:4000], now))
        if "gpu" in capabilities and (not prev or now - prev["last_seen"] > self.online_s) and self.on_gpu_up:
            try:
                self.on_gpu_up()
            except Exception:  # noqa: BLE001 — a hook never breaks the worker's heartbeat
                pass

    def list(self, now: float | None = None) -> list[dict[str, Any]]:
        now = now or time.time()
        out = []
        for w in self.db.all("SELECT * FROM workers ORDER BY name"):
            out.append({"name": w["name"], "capabilities": json.loads(w["capabilities"]),
                        "info": json.loads(w["info"]), "last_seen": w["last_seen"],
                        "online": now - w["last_seen"] <= self.online_s})
        return out

    def online(self, capability: str, task_id: int | None = None, now: float | None = None,
               only: str | None = None) -> bool:
        """A worker that can take this task's job is up. The owner's own computers count only when the owner
        allowed them: /laptop on, or «Да» for this task. `only`: this one worker (a job pinned to a machine)."""
        return any(w["online"] and capability in w["capabilities"] and self.may_use(w, task_id)
                   and (only is None or w["name"] == only) for w in self.list(now))

    # --- the owner's own computers (a laptop): used only with permission ---------------------------------
    @staticmethod
    def personal(w: dict[str, Any]) -> bool:
        return bool((w.get("info") or {}).get("personal"))

    def policy(self, name: str) -> str:
        p = self.db.get_setting(f"worker_policy:{name}", "ask")
        return p if p in ("on", "ask", "off") else "ask"

    def set_policy(self, name: str, policy: str) -> None:
        self.db.set_setting(f"worker_policy:{name}", policy)

    def grants(self, name: str) -> dict[str, str]:
        return dict(self.db.get_setting(f"worker_grants:{name}", {}) or {})

    def grant(self, name: str, task_id: int, yes: bool) -> None:
        g = self.grants(name)
        g[str(task_id)] = "yes" if yes else "no"
        self.db.set_setting(f"worker_grants:{name}", dict(list(g.items())[-300:]))

    def may_use(self, w: dict[str, Any], task_id: int | None) -> bool:
        if not self.personal(w):
            return True
        p = self.policy(w["name"])
        if p == "on":
            return True
        return p == "ask" and task_id is not None and self.grants(w["name"]).get(str(task_id)) == "yes"

    def undecided(self, capability: str, task_id: int, now: float | None = None,
                  only: str | None = None) -> list[str]:
        """The owner's computers that are on and could do this job, but the owner has not said yes or no."""
        return [w["name"] for w in self.list(now) if w["online"] and capability in w["capabilities"]
                and self.personal(w) and self.policy(w["name"]) == "ask"
                and str(task_id) not in self.grants(w["name"]) and (only is None or w["name"] == only)]

    def machine(self, name: str) -> str:
        """The computer a worker runs on: "laptop-desktop" and "laptop" are the same laptop."""
        return name[:-len("-desktop")] if name.endswith("-desktop") else name

    # --- jobs ----------------------------------------------------------------------------------------------
    def enqueue(self, task_id: int | None, capability: str, payload: dict[str, Any], key: str,
                now: float | None = None) -> int:
        """Create the job once per key; a second call with the same key returns the existing job."""
        now = now or time.time()
        row = self.db.one("SELECT id FROM remote_jobs WHERE key=?", (key,))
        if row:
            return row["id"]
        cur = self.db.execute(
            "INSERT INTO remote_jobs(task_id, key, capability, payload, created_at, updated_at) VALUES(?,?,?,?,?,?)",
            (task_id, key, capability, json.dumps(payload, ensure_ascii=False), now, now))
        return cur.lastrowid

    def get(self, job_id: int) -> dict[str, Any] | None:
        j = self.db.one("SELECT * FROM remote_jobs WHERE id=?", (job_id,))
        if not j:
            return None
        j["payload"] = json.loads(j["payload"])
        j["result"] = json.loads(j["result"]) if j["result"] else None
        j["files"] = json.loads(j["files"])
        return j

    def active(self) -> list[dict[str, Any]]:
        return self.db.all("SELECT id, task_id, capability, status, worker, progress FROM remote_jobs "
                           "WHERE status IN ('queued','leased') ORDER BY id")

    def last_activity(self) -> float:
        row = self.db.one("SELECT MAX(updated_at) AS t FROM remote_jobs")
        return float(row["t"] or 0) if row else 0.0

    def expire_leases(self, now: float | None = None) -> list[int]:
        """Jobs whose worker went silent go back to the queue, or fail after MAX_JOB_ATTEMPTS."""
        now = now or time.time()
        expired = self.db.all("SELECT id, attempts, worker FROM remote_jobs WHERE status='leased' AND lease_until<?",
                              (now,))
        for j in expired:
            if j["attempts"] >= MAX_JOB_ATTEMPTS:
                self.db.execute("UPDATE remote_jobs SET status='failed', error=?, updated_at=? WHERE id=?",
                                (f"рабочий {j['worker']} пропал {j['attempts']} раза подряд, задание снято", now,
                                 j["id"]))
            else:
                self.db.execute("UPDATE remote_jobs SET status='queued', worker=NULL, lease_until=NULL, "
                                "progress=?, updated_at=? WHERE id=?",
                                (f"рабочий {j['worker']} пропал, задание вернулось в очередь", now, j["id"]))
        return [j["id"] for j in expired]

    def lease(self, worker: str, capabilities: list[str], now: float | None = None) -> dict[str, Any] | None:
        now = now or time.time()
        self.expire_leases(now)
        caps = [c for c in capabilities if c]
        if not caps:
            return None
        marks = ",".join("?" * len(caps))
        params: list[Any] = list(caps) + [worker]
        only = " AND (json_extract(payload, '$.only') IS NULL OR json_extract(payload, '$.only') = ?)"
        w = self.db.one("SELECT info FROM workers WHERE name=?", (worker,))
        if w and json.loads(w["info"] or "{}").get("personal"):
            p = self.policy(worker)
            if p == "off":  # nothing of the owner's work; only updating the worker program itself
                only += " AND json_extract(payload, '$.maintenance') = 1"
            elif p == "ask":  # only the tasks the owner said «Да» to for this computer
                # plus KARA's own maintenance of the worker program (updating it after a move of the core)
                ok = [int(k) for k, v in self.grants(worker).items() if v == "yes"]
                only += (f" AND (task_id IN ({','.join('?' * len(ok))}) OR json_extract(payload, '$.maintenance') = 1)"
                         if ok else " AND json_extract(payload, '$.maintenance') = 1")
                params += ok
        with self.db._lock:  # check-and-set under one lock: two workers never get the same job
            j = self.db.one(f"SELECT id FROM remote_jobs WHERE status='queued' AND capability IN ({marks}) "
                            f"AND {self._TASK_ALIVE}{only} ORDER BY id LIMIT 1", tuple(params))
            if not j:
                return None
            self.db.execute("UPDATE remote_jobs SET status='leased', worker=?, lease_until=?, attempts=attempts+1, "
                            "updated_at=? WHERE id=?", (worker, now + self.lease_s, now, j["id"]))
        job = self.get(j["id"])
        return {"id": job["id"], "capability": job["capability"], "payload": job["payload"],
                "lease_s": self.lease_s}

    def _owned(self, job_id: int, worker: str) -> dict[str, Any] | None:
        j = self.get(job_id)
        if not j or j["worker"] != worker:
            return None
        return j

    def progress(self, job_id: int, worker: str, text: str, now: float | None = None) -> bool:
        """Report progress and extend the lease. False: the job is not this worker's any more (stop it)."""
        now = now or time.time()
        j = self._owned(job_id, worker)
        if not j or j["status"] != "leased":
            return False
        if not self.db.one(f"SELECT 1 AS x FROM remote_jobs WHERE id=? AND {self._TASK_ALIVE}", (job_id,)):
            self.db.execute("UPDATE remote_jobs SET status='cancelled', updated_at=? WHERE id=?", (now, job_id))
            return False
        self.db.execute("UPDATE remote_jobs SET progress=?, lease_until=?, updated_at=? WHERE id=?",
                        (text[:1000], now + self.lease_s, now, job_id))
        return True

    def job_dir(self, job_id: int) -> Path:
        return self.files_dir / str(job_id)

    def put_input(self, job_id: int, name: str, data: bytes) -> Path:
        """An input file for a job (a photo to upscale, a video to subtitle); the worker downloads it."""
        if not SAFE_NAME.match(name):
            raise ValueError(f"bad file name: {name}")
        d = self.job_dir(job_id) / "in"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data)
        return d / name

    def input_file(self, job_id: int, worker: str, name: str) -> Path | None:
        j = self._owned(job_id, worker)
        p = self.job_dir(job_id) / "in" / name
        if not j or j["status"] != "leased" or not SAFE_NAME.match(name) or not p.is_file():
            return None
        return p

    def save_file(self, job_id: int, worker: str, name: str, data: bytes) -> Path | None:
        j = self._owned(job_id, worker)
        if not j or j["status"] != "leased" or not SAFE_NAME.match(name):
            return None
        d = self.job_dir(job_id)
        d.mkdir(parents=True, exist_ok=True)
        path = d / name
        path.write_bytes(data)
        return path

    def complete(self, job_id: int, worker: str, ok: bool, result: dict[str, Any] | None = None,
                 error: str = "", now: float | None = None) -> bool:
        now = now or time.time()
        j = self._owned(job_id, worker)
        if not j:
            return False
        if j["status"] in FINAL:
            return True  # a repeated report changes nothing
        d = self.job_dir(job_id)
        files = sorted(p.name for p in d.iterdir()) if d.exists() else []
        self.db.execute("UPDATE remote_jobs SET status=?, result=?, error=?, files=?, lease_until=NULL, updated_at=? "
                        "WHERE id=?", ("done" if ok else "failed", json.dumps(result or {}, ensure_ascii=False),
                                       error[:4000], json.dumps(files), now, job_id))
        if j["task_id"]:  # the waiting task picks the result up now, not at its next scheduled re-check
            self.db.execute("UPDATE tasks SET not_before=0 WHERE id=? AND status='pending'", (j["task_id"],))
        return True

    def cancel_task_jobs(self, task_id: int) -> None:
        self.db.execute("UPDATE remote_jobs SET status='cancelled', updated_at=? WHERE task_id=? "
                        "AND status IN ('queued','leased')", (time.time(), task_id))

    def cancel_job(self, job_id: int) -> None:
        self.db.execute("UPDATE remote_jobs SET status='cancelled', updated_at=? WHERE id=? "
                        "AND status IN ('queued','leased')", (time.time(), job_id))

    def is_cancelled(self, job_id: int) -> bool:
        j = self.get(job_id)
        return bool(j and j["status"] == "cancelled")


# --- updating old worker programs (agent < 5 does not follow the core by itself) -------------------------------
UPDATE_AZURE = r"""$d = 'C:\wayne-worker'
Invoke-WebRequest "$env:CORE_URL/worker/agent" -Headers @{Authorization = "Bearer $env:WORKER_TOKEN"} -OutFile "$d\agent.py.new" -UseBasicParsing
if ((Get-Content "$d\agent.py.new" -Raw) -notmatch 'VERSION = "{version}"') { throw 'downloaded agent has another version' }
Move-Item -Force "$d\agent.py.new" "$d\agent.py"
$a = New-ScheduledTaskAction -Execute powershell.exe -Argument '-NoProfile -Command "Stop-ScheduledTask WayneWorker; Stop-ScheduledTask WayneDesktop; Start-Sleep 3; Start-ScheduledTask WayneWorker; Start-ScheduledTask WayneDesktop; Unregister-ScheduledTask BruceAgentUpdate -Confirm:$false"'
Register-ScheduledTask BruceAgentUpdate -Action $a -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).AddSeconds(40)) -User SYSTEM -RunLevel Highest -Force | Out-Null
'agent {version} saved, restart in 40 s'"""
UPDATE_LAPTOP = r"""$d = "$env:LOCALAPPDATA\bruce-laptop"
Invoke-WebRequest "$env:CORE_URL/worker/agent" -Headers @{Authorization = "Bearer $env:WORKER_TOKEN"} -OutFile "$d\agent.py.new" -UseBasicParsing
if ((Get-Content "$d\agent.py.new" -Raw) -notmatch 'VERSION = "{version}"') { throw 'downloaded agent has another version' }
Move-Item -Force "$d\agent.py.new" "$d\agent.py"
Start-Process powershell.exe -WindowStyle Hidden -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command Start-Sleep 30; & '$d\start.ps1'"
'agent {version} saved, restart in 30 s'"""


def agent_update_job(hub: WorkerHub, name: str, capabilities: list[str], info: dict, version: str) -> int | None:
    """An old Windows agent (no self-update) gets one job that installs this KARA's agent and restarts it.
    The desktop worker of the same machine shares the file, so only the shell worker gets the job."""
    mine = str((info or {}).get("version") or "0")
    if not (version.isdigit() and mine.isdigit() and int(mine) < int(version) < 100):
        return None
    if int(mine) >= 5 or "shell" not in capabilities or "windows" not in str(info.get("os", "")).lower():
        return None  # agent 5+ updates itself (X-Bruce-Agent)
    script = (UPDATE_LAPTOP if info.get("personal") else UPDATE_AZURE).replace("{version}", version)
    return hub.enqueue(None, "shell", {"cmd": script, "only": name, "maintenance": True, "timeout": 300},
                       f"agent-update:{name}:{version}")
