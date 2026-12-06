"""Parallel work: how many tasks KARA runs at once, and the work modes (the owner, 06.12.2026: «создай модуль,
который, смотря на количество и сложность задач, может одновременно делать несколько задач (сам делает
оптимальный выбор) и раздавать части сложной задачи разным моделям по сложности… режимы работы в настройках»).

Slots. Every running task takes slots by its weight: a chat answer or a plan step is light (1), a video, a
browser, a GPU job, a coding agent or self-improvement is heavy (2: ffmpeg, Chromium and the agents eat the
processor and memory). A chat message is interactive and never waits behind the limit, so KARA always answers.

The executor (app/executor.py) asks `limit()` before taking the next task. In the «auto» mode the limit is
chosen from the situation every time:
  demand    — how many tasks are ready plus running (no point in more slots than work);
  processor — light tasks mostly wait for the network: 1.5 slots per core;
  memory    — the container's memory limit: a slot per 256 MB (a heavy task takes two);
  models    — the cloud models that are not resting: one slot per model (two tasks on one model only queue);
  errors    — many «too many requests» in the last 10 minutes halve the limit until they calm down;
and clipped by the owner's ceiling (settings, 2–16).

Modes (Настройки → «Режим работы», also /mode in Telegram):
  auto     — KARA decides (default);
  fixed    — exactly N tasks at once;
  max      — as many tasks at once as the owner chose (setting parallel_max, 16 by default, up to 32; every task
             counts as one place, not the «auto» ceiling), the owner's tasks never wait behind
             self-improvement, a complex request is split into parts that run at once on different models, every
             part goes to a strong model and the parts are spread over the models instead of queueing on one (the
             fastest and best result, spends the free limits quicker; owner, 06.12.2026: «задействовать все
             вычислительные ресурсы kara… если задача сложная то разделить его и раздать работу моделям»);
  economy  — at most 2 tasks, only the hard steps go to strong models, background work is rarer;
  quiet    — only the owner's tasks: self-improvement, bug finder and the weekly model exam pause.

Splitting by difficulty. The planner (app/manager.py) marks every step easy | medium | hard; `step_call()`
turns that into the model choice: hard → a strong «thinking» model, easy → the fastest suitable one.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

MODES = {
    "auto": ("Авто", "KARA сам решает, сколько задач вести одновременно, по очереди задач, процессору, "
                     "памяти и свободным моделям"),
    "fixed": ("Вручную", "ровно столько задач одновременно, сколько вы зададите"),
    "max": ("Максимум", "все слоты сразу, сложные задачи делятся на части и идут параллельно на разных сильных "
                        "моделях, самоулучшение не задерживает ваши задачи: быстрее и лучше, но лимиты тратятся быстрее"),
    "economy": ("Экономия", "не больше 2 задач, сильные модели только для сложных шагов, фоновая работа реже"),
    "quiet": ("Только мои задачи", "самоулучшение, поиск ошибок и экзамен моделей на паузе — все силы на ваши задачи"),
}
DEFAULT_MODE = "auto"
MAX_SLOTS = 32          # the executor's pool: the most any mode may run
DEFAULT_MAX = 16        # «максимум»: tasks at once unless the owner chose another number (setting parallel_max)
DEFAULT_CEILING = 8     # the owner's ceiling for «auto» / «max»
DEFAULT_FIXED = 3
DEFAULT_AGENT_MAX = 2   # «максимум»: tasks one subscription agent (Codex, Antigravity, Copilot, Claude) takes at once
AGENT_MAX_TOP = 8
SLOT_MB = 256
ECONOMY_SLOTS = 2
HEAVY = {"video", "edit", "upgrade", "project", "project_edit", "code", "deep", "mega", "desktop", "unity",
         "blender", "web", "remote", "image", "trailer", "agent_gpu", "agent_host",
         "gen", "upscale", "subs", "music", "gpu_video"}
INTERACTIVE = {"chat"}  # answered at once, whatever the limit
BACKGROUND = {"upgrade", "reflect", "bench"}  # KARA's own work: in «максимум» it never holds the owner's tasks back
MAX_SPLIT_CHARS = 180   # «максимум»: a request this long with several parts is split into parallel steps
RATE_WINDOW_S = 600
RATE_STORM = 6          # this many «too many requests» in 10 minutes halve the auto limit


def mode(db) -> str:
    m = db.get_setting("work_mode") or DEFAULT_MODE
    return m if m in MODES else DEFAULT_MODE


def set_mode(db, m: str, n: int | None = None) -> str:
    if m not in MODES:
        raise ValueError(f"нет режима {m}: {', '.join(MODES)}")
    db.set_setting("work_mode", m)
    if n is not None:
        key = {"fixed": "parallel_fixed", "max": "parallel_max"}.get(m, "parallel_ceiling")
        db.set_setting(key, clamp(int(n)))
    return m


def clamp(n: int, lo: int = 1, hi: int = MAX_SLOTS) -> int:
    return max(lo, min(hi, int(n)))


def ceiling(db) -> int:
    return clamp(db.get_setting("parallel_ceiling") or DEFAULT_CEILING, 2)


def max_tasks(db) -> int:
    """«Максимум»: how many tasks run at once — the owner's number in the settings (each task counts as one)."""
    return clamp(db.get_setting("parallel_max") or DEFAULT_MAX, 2)


def fixed(db) -> int:
    return clamp(db.get_setting("parallel_fixed") or DEFAULT_FIXED)


def agent_max(db) -> int:
    """«Максимум»: how many tasks one subscription agent (Codex, Antigravity, Copilot, Claude Code) works on at once;
    the next task goes to another agent that is free, and when every agent is full — to the strong free models,
    so all of them work in parallel instead of queueing on one (owner, 06.12.2026: «только copilot используется»).
    Setting agent_parallel_max (1–8, 2 by default)."""
    return clamp(db.get_setting("agent_parallel_max") or DEFAULT_AGENT_MAX, 1, AGENT_MAX_TOP)


def agent_load() -> dict[str, int]:
    """Tasks each subscription agent is working on right now (app/cli_agents.py)."""
    from .cli_agents import running
    return running()


def cost(kind: str | None, flat: bool = False) -> int:
    """Slots a task takes; flat («максимум») — every task counts as one, so the owner's number is tasks at once."""
    if kind in INTERACTIVE:
        return 0
    return 2 if kind in HEAVY and not flat else 1


def is_max(db) -> bool:
    return db is not None and mode(db) == "max"


def wants_split(db, text: str) -> bool:
    """«Максимум»: a complex request (long, with several parts — a list, several sentences or lines) becomes a
    plan whose independent steps run at once on different models (app/manager.py handle_plan)."""
    import re
    t = (text or "").strip()
    if not is_max(db) or len(t) < MAX_SPLIT_CHARS or t.startswith("/"):
        return False
    items = len(re.findall(r"(?m)^\s*(\d+[.)]|[-•*])\s+", t))
    parts = len(re.findall(r"[.!?;]+\s+\S|\n\s*\S", t))
    return items >= 2 or parts >= 2


def background_allowed(db) -> bool:
    """Self-improvement, bug finder, the model exam: off in «quiet»."""
    return mode(db) != "quiet"


def background_every(db, base_s: float) -> float:
    """How often background work may run: twice as rarely in «economy»."""
    return base_s * (2 if mode(db) == "economy" else 1)


# ---- the machine ---------------------------------------------------------------------------------------------
def memory_mb(cgroup: Path = Path("/sys/fs/cgroup")) -> int:
    """The container's memory limit (cgroup v2 / v1), else the machine's memory."""
    for f in (cgroup / "memory.max", cgroup / "memory" / "memory.limit_in_bytes"):
        try:
            v = f.read_text().strip()
            if v and v != "max" and int(v) < 1 << 50:
                return int(v) // (1 << 20)
        except (OSError, ValueError):
            continue
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1 << 20)
    except (ValueError, OSError, AttributeError):
        return 2048


def rate_errors(db, now: float | None = None) -> int:
    now = now or time.time()
    try:
        r = db.one("SELECT COUNT(*) AS n FROM model_calls WHERE at>? AND ok=0 AND "
                   "(error LIKE '%429%' OR error LIKE '%rate%' OR error LIKE '%Too Many%')", (now - RATE_WINDOW_S,))
        return int(r["n"]) if r else 0
    except Exception:  # noqa: BLE001 — no calls table yet
        return 0


def free_models(router) -> int:
    if router is None:
        return MAX_SLOTS
    try:
        return len([m for m in router.candidates(minute_window=False) if not m.local])
    except Exception:  # noqa: BLE001
        return MAX_SLOTS


def auto_limit(*, demand: int, cpus: int, mem_mb: int, models: int, storm: bool, top: int) -> tuple[int, str]:
    """The «auto» choice and why (shown in the web app)."""
    parts = {"очередь": max(1, demand), "процессор": max(2, int(cpus * 1.5)), "память": max(1, mem_mb // SLOT_MB),
             "модели": max(1, models), "потолок": top}
    n = min(parts.values())
    why = min(parts, key=parts.get)
    if storm:
        n, why = max(1, n // 2), "много отказов «слишком часто» — сбавляю"
    return clamp(n), why


class Parallel:
    """What the executor asks: the slot limit now, and why."""

    def __init__(self, db, router=None, engine=None, *, cpus: int | None = None, mem_mb: int | None = None):
        self.db, self.router, self.engine = db, router, engine
        self.cpus = cpus or os.cpu_count() or 2
        self.mem_mb = mem_mb or memory_mb()
        self._cache: tuple[float, int, str] = (0.0, 0, "")
        self.running_load = lambda: 0  # set by the executor

    def demand(self) -> int:
        if self.engine is None:
            return MAX_SLOTS
        c = self.engine.counts()
        return int(self.engine.count_ready()) + int(c.get("running") or 0)

    def decide(self, extra: int = 0) -> tuple[int, str]:
        """The limit now; `extra` — work that would start (an idle queue alone would leave a single slot)."""
        m = mode(self.db)
        if m == "fixed":
            return fixed(self.db), "задано вручную"
        if m == "economy":
            return ECONOMY_SLOTS, "режим экономии"
        if m == "max":
            return max_tasks(self.db), "режим «максимум»"
        top = ceiling(self.db)
        return auto_limit(demand=self.demand() + extra, cpus=self.cpus, mem_mb=self.mem_mb, models=free_models(self.router),
                          storm=rate_errors(self.db) >= RATE_STORM, top=top)

    def limit(self) -> int:
        at, n, _ = self._cache
        if time.monotonic() - at > 5:  # the executor asks every poll: decide at most every 5 s
            n, why = self.decide()
            self._cache = (time.monotonic(), n, why)
        return self._cache[1]

    def headroom(self, extra: int) -> int:
        """Free slots if `extra` slots of new work started now (for background work that decides to start)."""
        return self.decide(extra)[0] - int(self.running_load())

    def status(self) -> dict[str, Any]:
        n, why = self.decide()
        m = mode(self.db)
        return {"mode": m, "mode_name": MODES[m][0], "limit": n, "why": why, "load": self.running_load(),
                "ceiling": ceiling(self.db), "fixed": fixed(self.db), "max_tasks": max_tasks(self.db),
                "agent_max": agent_max(self.db), "agents_busy": agent_load(),
                "max_slots": MAX_SLOTS, "cpus": self.cpus, "mem_mb": self.mem_mb,
                "modes": [{"id": k, "name": v[0], "about": v[1]} for k, v in MODES.items()]}


# ---- parts of a complex task by difficulty -------------------------------------------------------------------
LEVELS = ("easy", "medium", "hard")
STRONG_QUALITY = 8


def level_of(raw: Any) -> str:
    s = str(raw or "").lower()
    if s in LEVELS:
        return s
    return {"легко": "easy", "лёгкий": "easy", "простой": "easy", "сложно": "hard", "сложный": "hard"}.get(s, "medium")


def step_call(db, level: str) -> dict[str, Any]:
    """The model choice for a plan step of this difficulty in the current mode (kwargs for Manager._ask)."""
    m = mode(db)
    level = level_of(level)
    if m == "max" or level == "hard":
        return {"strong": True, "min_quality": STRONG_QUALITY}
    if level == "easy" or m == "economy":
        return {"strong": False, "min_quality": 0, "max_tokens": 1500}
    return {"strong": False, "min_quality": 0}
