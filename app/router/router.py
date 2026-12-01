"""Model Router (§4): picks a model by mode + competency, respects limits and budget, falls back on failure."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx
import yaml

from ..config import Settings
from ..db import Database

log = logging.getLogger(__name__)


class RouterMode(StrEnum):
    QUALITY_FIRST = "QUALITY_FIRST"
    BALANCED = "BALANCED"
    COST_OPTIMIZED = "COST_OPTIMIZED"
    LOCAL_FIRST = "LOCAL_FIRST"
    CLOUD_FIRST = "CLOUD_FIRST"


class NoModelAvailable(RuntimeError):
    pass


@dataclass
class ModelSpec:
    id: str
    provider: str
    model: str
    base_url: str
    api_key: str
    quality: int
    context: int
    competencies: list[str]
    rpm: int
    rpd: int
    trains_on_data: bool
    cost_per_mtok_usd: float
    local: bool = False


@dataclass
class ChatResult:
    text: str
    model_id: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    attempts: list[str] = field(default_factory=list)


def load_registry(path: Path, settings: Settings) -> list[ModelSpec]:
    """Load models; keep only those whose provider is configured (key or local URL present)."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    providers = data["providers"]
    specs: list[ModelSpec] = []
    for m in data["models"]:
        p = providers[m["provider"]]
        if p.get("local"):
            base = getattr(settings, p["base_url_setting"], "")
            key = "ollama"
        else:
            base = p["base_url"]
            key = getattr(settings, p["key_setting"], "")
        if not base or not key:
            continue
        specs.append(ModelSpec(
            id=m["id"], provider=m["provider"], model=m["model"], base_url=base.rstrip("/"), api_key=key,
            quality=m["quality"], context=m["context"], competencies=m["competencies"], rpm=m["rpm"],
            rpd=m["rpd"], trains_on_data=m["trains_on_data"], cost_per_mtok_usd=m["cost_per_mtok_usd"],
            local=bool(p.get("local")),
        ))
    return specs


class ModelRouter:
    def __init__(
        self,
        db: Database,
        models: list[ModelSpec],
        *,
        monthly_budget_usd: float = 0.0,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 30.0,  # slow overloaded models (503 after ~100 s) fall back quickly
        max_concurrency_per_provider: int = 2,
    ):
        self.db = db
        self.models = models
        self.monthly_budget_usd = monthly_budget_usd
        self.client = client or httpx.AsyncClient(timeout=timeout_s)
        self._minute: dict[str, deque[float]] = defaultdict(deque)
        self._sems: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(max_concurrency_per_provider))
        self._cooldown_until: dict[str, float] = {}

    # ---- mode -----------------------------------------------------------
    @property
    def mode(self) -> RouterMode:
        return RouterMode(self.db.get_setting("model_mode", RouterMode.QUALITY_FIRST.value))

    def set_mode(self, mode: RouterMode) -> None:
        self.db.set_setting("model_mode", mode.value)

    # ---- selection ------------------------------------------------------
    def candidates(self, competency: str | None = None, *, sensitive: bool = False) -> list[ModelSpec]:
        now = time.time()
        out = []
        for m in self.models:
            if sensitive and m.trains_on_data:
                continue
            if m.cost_per_mtok_usd > 0 and self.month_cost() >= self.monthly_budget_usd:
                continue
            if self._cooldown_until.get(m.id, 0) > now:
                continue
            if not self._within_limits(m, now):
                continue
            out.append(m)
        mode = self.mode

        def has(m: ModelSpec) -> int:
            return 1 if (competency is None or competency in m.competencies) else 0

        if mode == RouterMode.QUALITY_FIRST:
            key = lambda m: (-has(m), -m.quality)
        elif mode == RouterMode.BALANCED:
            key = lambda m: (-has(m), -(m.quality + (2 if "fast" in m.competencies else 0)))
        elif mode == RouterMode.COST_OPTIMIZED:
            key = lambda m: (m.cost_per_mtok_usd, -has(m), not m.local, -m.quality)
        elif mode == RouterMode.LOCAL_FIRST:
            key = lambda m: (not m.local, -has(m), -m.quality)
        else:  # CLOUD_FIRST
            key = lambda m: (m.local, -has(m), -m.quality)
        return sorted(out, key=key)

    def _within_limits(self, m: ModelSpec, now: float) -> bool:
        q = self._minute[m.id]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= m.rpm:
            return False
        day = self.db.one(
            "SELECT COUNT(*) AS n FROM usage WHERE provider=? AND model=? AND at>?",
            (m.provider, m.model, now - 86400),
        )["n"]
        return day < m.rpd

    def month_cost(self) -> float:
        start = time.time() - 30 * 86400
        return self.db.one("SELECT COALESCE(SUM(cost_usd),0) AS c FROM usage WHERE at>?", (start,))["c"]

    # ---- execution ------------------------------------------------------
    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        competency: str | None = None,
        sensitive: bool = False,
        task_id: int | None = None,
        max_tokens: int = 2048,
    ) -> ChatResult:
        tried: list[str] = []
        for m in self.candidates(competency, sensitive=sensitive):
            tried.append(m.id)
            try:
                res = await self._call(m, messages, max_tokens, task_id)
                res.attempts = tried
                return res
            except Exception as e:  # noqa: BLE001 — any provider failure triggers fallback
                log.warning("model %s failed: %s", m.id, _short(e))
                cooldown = 60 if _is_rate_limit(e) else 15
                self._cooldown_until[m.id] = time.time() + cooldown
        raise NoModelAvailable(
            "Нет доступной модели" + (f" (пробовали: {', '.join(tried)})" if tried else
                                      ": не настроен ни один провайдер или исчерпаны лимиты")
        )

    async def _call(self, m: ModelSpec, messages: list[dict[str, str]], max_tokens: int, task_id: int | None) -> ChatResult:
        self._minute[m.id].append(time.time())
        started = time.perf_counter()
        async with self._sems[m.provider]:
            try:
                r = await self.client.post(
                    f"{m.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {m.api_key}"},
                    json={"model": m.model, "messages": messages, "max_tokens": max_tokens},
                )
                r.raise_for_status()
                data: dict[str, Any] = r.json()
                text = data["choices"][0]["message"]["content"] or ""
                usage = data.get("usage") or {}
                pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
                cost = (pt + ct) / 1_000_000 * m.cost_per_mtok_usd
                self._record(m, task_id, pt, ct, cost, started, True, None)
                return ChatResult(text=text, model_id=m.id, prompt_tokens=pt, completion_tokens=ct, cost_usd=cost)
            except Exception as e:
                self._record(m, task_id, 0, 0, 0.0, started, False, _short(e))
                raise

    def _record(self, m: ModelSpec, task_id, pt, ct, cost, started, ok: bool, err: str | None) -> None:
        self.db.execute(
            "INSERT INTO usage(provider, model, task_id, prompt_tokens, completion_tokens, cost_usd, latency_ms, ok,"
            " error, at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (m.provider, m.model, task_id, pt, ct, cost, int((time.perf_counter() - started) * 1000),
             1 if ok else 0, err, time.time()),
        )

    def usage_summary(self, hours: int = 24) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT provider, model, COUNT(*) AS calls, SUM(ok) AS ok, SUM(prompt_tokens+completion_tokens) AS tokens,"
            " ROUND(SUM(cost_usd), 4) AS cost FROM usage WHERE at>? GROUP BY provider, model ORDER BY calls DESC",
            (time.time() - hours * 3600,),
        )

    async def aclose(self) -> None:
        await self.client.aclose()


def _is_rate_limit(e: Exception) -> bool:
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429


def _short(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return f"{type(e).__name__}: {str(e)[:200]}"
