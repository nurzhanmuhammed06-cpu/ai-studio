"""A big local model on Kaggle's free GPU (2× T4, 32 GB of video memory): Qwen 3.5 35B-A3B under Ollama.

The server's own CPU runs only the small qwen3.5:9b; the 35B model (22 GB) needs a GPU. The Kaggle worker
(worker/agent.py, op "llm") installs Ollama, downloads the model and answers chat messages; the router sends
them through the same job queue as the other GPU work (no inbound connection to Kaggle is needed).

Also here: counting the Kaggle GPU hours of the week (Kaggle gives about 30 h a week), so KARA does not start
the GPU when the quota is spent, and a separate weekly cap for the model (setting kaggle_llm_week_h, 10 h).
The owner: /kaggle (status), /kaggle start, /kaggle stop, /kaggle limit N; the coding agents: tool `kaggle`.
Настройки → «Локальная ИИ на Kaggle» (setting kaggle_llm_on, owner 06.12.2026): off — the model is not used, cannot
be started (by the owner's command or an agent) and a GPU kept up only for it is switched off.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

LLM_MODEL = "qwen3.5:35b-a3b"
KAGGLE_WEEK_H = 30.0   # Kaggle's weekly GPU quota (hours)
QUOTA_MARGIN_H = 0.5   # do not start the GPU with less than this left
LLM_WEEK_H = 10.0      # default weekly cap for the model (setting kaggle_llm_week_h)
LLM_IDLE_S = 1800      # the model's notebook switches off after this long without questions
CALL_TIMEOUT_S = 600.0


def week_key(now: float | None = None) -> str:
    return time.strftime("%G-W%V", time.gmtime(now or time.time()))


def add_gpu_time(db, secs: float, llm: bool = False, now: float | None = None) -> None:
    """Called from the worker heartbeat: a GPU worker was up for `secs` more seconds."""
    if secs <= 0:
        return
    wk = week_key(now)
    for key in [f"gpu_secs:{wk}"] + ([f"gpu_llm_secs:{wk}"] if llm else []):
        db.set_setting(key, float(db.get_setting(key, 0) or 0) + secs)


def week_hours(db, llm: bool = False, now: float | None = None) -> float:
    key = f"{'gpu_llm_secs' if llm else 'gpu_secs'}:{week_key(now)}"
    return float(db.get_setting(key, 0) or 0) / 3600


def llm_cap_h(db) -> float:
    try:
        return float(db.get_setting("kaggle_llm_week_h", LLM_WEEK_H) or LLM_WEEK_H)
    except (TypeError, ValueError):
        return LLM_WEEK_H


ON_KEY = "kaggle_llm_on"


def enabled(db) -> bool:
    return bool(db.get_setting(ON_KEY, True))


def quota_left_h(db, now: float | None = None) -> float:
    return max(0.0, KAGGLE_WEEK_H - week_hours(db, now=now))


class KaggleLLM:
    """The router's way to the model on Kaggle, plus start / stop / status for the owner and the agents."""

    def __init__(self, hub, db, launcher=None, model: str = LLM_MODEL, poll: float = 1.0):
        self.hub, self.db, self.k, self.model, self.poll = hub, db, launcher, model, poll

    # --- state ---------------------------------------------------------------------------------------------
    def worker_state(self) -> str:
        """What the GPU worker reports about the model: "" (no worker or no model), "pulling", "ready:…" …"""
        states = [str((w.get("info") or {}).get("llm") or "") for w in self.hub.list()
                  if w["online"] and "gpu" in w["capabilities"]]
        if not states:
            return ""
        return next((s for s in states if s.startswith("ready")), max(states, key=len))

    def online(self) -> bool:
        return self.hub.online("gpu")

    def over_cap(self) -> bool:
        return week_hours(self.db, llm=True) >= llm_cap_h(self.db)

    def _warming(self) -> bool:
        return bool(self.db.one("SELECT 1 AS x FROM remote_jobs WHERE status IN ('queued','leased') "
                                "AND json_extract(payload, '$.op') = 'llm_warm'"))

    def ready(self) -> bool:
        return enabled(self.db) and self.worker_state().startswith("ready") and not self.over_cap()

    def set_on(self, on: bool) -> str:
        """The owner's switch in the settings. Off: the router stops asking it, and a GPU busy with nothing but the
        model is switched off so the Kaggle quota is not spent."""
        self.db.set_setting(ON_KEY, bool(on))
        if on:
            return "🟢 Локальная ИИ на Kaggle разрешена (включить: /kaggle start)."
        self.db.set_setting("kaggle_llm_wanted", 0)
        other = self.db.all("SELECT id FROM remote_jobs WHERE status IN ('queued','leased') AND capability='gpu' "
                            "AND COALESCE(json_extract(payload, '$.op'), '') NOT IN ('llm','llm_warm','shutdown')") \
            if self.online() else []
        if self.online() and not other:
            self.stop("локальная ИИ выключена в настройках")
            return "🛑 Локальная ИИ на Kaggle выключена, видеокарта Kaggle выключается."
        return "🛑 Локальная ИИ на Kaggle выключена" + (" (видеокарта занята другой работой и остаётся включённой)."
                                                        if other else ".")

    # --- the router's call ---------------------------------------------------------------------------------
    async def chat(self, model: str, messages: list[dict[str, Any]], max_tokens: int,
                   timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
        if not enabled(self.db):
            raise RuntimeError("локальная ИИ на Kaggle выключена в настройках")
        if self.over_cap():
            self.stop("недельный лимит модели исчерпан")
            raise RuntimeError(f"недельный лимит модели на Kaggle ({llm_cap_h(self.db):g} ч) исчерпан")
        job_id = self.hub.enqueue(None, "gpu", {"op": "llm", "model": model or self.model, "messages": messages,
                                                "max_tokens": int(max_tokens)}, f"llm:{uuid.uuid4().hex}")
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.hub.get(job_id)
            if j["status"] == "done":
                return j["result"] or {}
            if j["status"] in ("failed", "cancelled"):
                raise RuntimeError(f"модель на Kaggle: {(j['error'] or j['status'])[:300]}")
            await asyncio.sleep(self.poll)
        self.hub.cancel_job(job_id)
        raise TimeoutError(f"модель на Kaggle не ответила за {int(timeout)} с")

    # --- control -------------------------------------------------------------------------------------------
    async def start(self) -> str:
        if not enabled(self.db):
            return "⚪ Локальная ИИ на Kaggle выключена в настройках (Настройки → «Локальная ИИ на Kaggle»)."
        if self.over_cap():
            return (f"⛔ Недельный лимит локальной модели исчерпан ({week_hours(self.db, llm=True):.1f} из "
                    f"{llm_cap_h(self.db):g} ч). Поднять: /kaggle limit 15")
        state = self.worker_state()
        if state.startswith("ready"):
            return f"🟢 Модель {self.model} уже работает на Kaggle."
        if self.online():
            if (state and not state.startswith("error")) or self._warming():
                return f"⏳ Модель уже загружается на Kaggle: {state or 'начинаю'}"
            self.hub.enqueue(None, "gpu", {"op": "llm_warm", "model": self.model},
                             f"llm_warm:{int(time.time() // 60)}")
            return f"⏳ Видеокарта уже включена — загружаю на неё {self.model} (22 ГБ, 5–10 минут)."
        if self.k is None or not self.k.configured():
            missing = ", ".join(self.k.missing()) if self.k else "KAGGLE_USERNAME, KAGGLE_KEY"
            return f"🔴 Kaggle не настроен (нет: {missing}). Ключи задаются через /setenv."
        left = quota_left_h(self.db)
        if left < QUOTA_MARGIN_H + 1:
            return f"⛔ Недельная квота Kaggle почти кончилась (осталось ≈{left:.1f} ч). Сбросится на следующей неделе."
        from .gpu import BOOT_WAIT_S
        launched = float(self.db.get_setting("gpu_launched_at", 0) or 0)
        if launched and time.time() - launched < BOOT_WAIT_S:
            self.db.set_setting("kaggle_llm_wanted", time.time())
            return "⏳ Видеокарта Kaggle уже запускается — модель загружу сразу, как она выйдет на связь."
        ok, out = await self.k.launch(llm=self.model)
        if not ok:
            return f"🔴 Kaggle не запустился:\n{out[-400:]}"
        self.db.set_setting("gpu_launched_at", time.time())
        self.db.set_setting("gpu_launched_on", "kaggle")
        self.db.set_setting("kaggle_llm_launches", int(self.db.get_setting("kaggle_llm_launches", 0) or 0) + 1)
        return (f"🚀 Запускаю Kaggle (2× T4) с моделью {self.model}: запуск 3–8 мин + загрузка модели 5–10 мин. "
                f"Выключится сама после {LLM_IDLE_S // 60} мин без вопросов. Статус: /kaggle")

    def stop(self, why: str = "по команде") -> str:
        if not self.online():
            return "⚪ Видеокарта Kaggle и так выключена."
        self.hub.enqueue(None, "gpu", {"op": "shutdown", "why": why}, f"gpu_shutdown:{int(time.time() // 30)}")
        return "🛑 Выключаю видеокарту Kaggle (после текущего задания) — квота больше не тратится."

    def pending_warm(self) -> None:
        """The owner asked for the model while the GPU was booting: load it once the worker is up."""
        wanted = float(self.db.get_setting("kaggle_llm_wanted", 0) or 0)
        if wanted and enabled(self.db) and self.online() and not self.worker_state() and not self._warming():
            self.db.set_setting("kaggle_llm_wanted", 0)
            self.hub.enqueue(None, "gpu", {"op": "llm_warm", "model": self.model}, f"llm_warm:{int(wanted)}")

    def status(self) -> str:
        used, cap = week_hours(self.db, llm=True), llm_cap_h(self.db)
        state = self.worker_state()
        if not enabled(self.db):
            line = "⚪ выключена в настройках"
        elif state.startswith("ready"):
            line = f"🟢 модель {self.model} работает"
        elif state:
            line = f"⏳ модель: {state}"
        elif self.online():
            line = "🟡 видеокарта включена, модель не загружена (/kaggle start)"
        else:
            line = "⚪ выключено (/kaggle start — включить)"
        speed = self.db.get_setting("kaggle_llm_tok_s")
        jobs = [j for j in self.hub.active() if j["capability"] == "gpu"]
        return "\n".join(x for x in [
            "🧠 Локальная ИИ на Kaggle (2× T4, Qwen 3.5 35B-A3B)",
            line,
            f"Скорость: {float(speed):.0f} ток/с" if speed else "",
            f"Квота Kaggle на неделе: {week_hours(self.db):.1f} из {KAGGLE_WEEK_H:g} ч",
            f"Лимит модели на неделе: {used:.1f} из {cap:g} ч",
            f"Заданий на видеокарте сейчас: {len(jobs)}" if jobs else "",
            "Модель отвечает, когда облачные модели недоступны, или всегда — если выбрать её в /model.",
        ] if x)

    def summary(self) -> dict[str, Any]:
        return {"on": enabled(self.db), "state": self.worker_state(), "online": self.online(), "model": self.model,
                "week_h": round(week_hours(self.db), 2), "quota_h": KAGGLE_WEEK_H,
                "llm_week_h": round(week_hours(self.db, llm=True), 2), "llm_cap_h": llm_cap_h(self.db),
                "tok_s": self.db.get_setting("kaggle_llm_tok_s")}
