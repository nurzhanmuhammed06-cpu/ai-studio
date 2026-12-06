"""Model Router (§4): picks a model by mode + competency, respects limits and budget, falls back on failure."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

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


class IntelligenceMode(StrEnum):
    """What reasoning capacity the system has right now (audit §11)."""
    FULL_AUTONOMY = "FULL_AUTONOMY"            # at least one cloud model is usable
    LOCAL_INTELLIGENCE = "LOCAL_INTELLIGENCE"  # only local models (Ollama) are usable
    LOW_INTELLIGENCE = "LOW_INTELLIGENCE"      # no model: deterministic work only, tasks wait


class FailureKind(StrEnum):
    RATE_LIMIT = "rate_limit"     # 429 per-minute: short pause
    QUOTA = "quota"               # daily/monthly quota exhausted or payment required
    AUTH = "auth"                 # bad/revoked key: whole provider is unusable until fixed
    UNSUPPORTED = "unsupported"   # model not found / not available for this account
    OUTAGE = "outage"             # 5xx / overloaded: exponential backoff
    TIMEOUT = "timeout"
    NETWORK = "network"
    BAD_REQUEST = "bad_request"   # our request was rejected (too long, bad params): try another model
    BAD_ANSWER = "bad_answer"     # it answered, but nothing usable (empty, looping): another model takes over
    UNKNOWN = "unknown"


# seconds; OUTAGE/TIMEOUT/NETWORK grow exponentially with consecutive failures up to OUTAGE_MAX_S
COOLDOWN_S = {
    FailureKind.RATE_LIMIT: 60, FailureKind.QUOTA: 3600, FailureKind.AUTH: 6 * 3600,
    FailureKind.UNSUPPORTED: 6 * 3600, FailureKind.OUTAGE: 30, FailureKind.TIMEOUT: 30,
    FailureKind.NETWORK: 30, FailureKind.BAD_REQUEST: 0, FailureKind.UNKNOWN: 30, FailureKind.BAD_ANSWER: 120,
}
OUTAGE_MAX_S = 900
PROVIDER_WIDE = {FailureKind.AUTH, FailureKind.NETWORK}
_QUOTA_MARKERS = ("quota", "per day", "perday", "daily", "billing", "insufficient", "credits", "exceeded your")


def classify_failure(e: Exception) -> FailureKind:
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        try:
            body = e.response.text.lower()
        except Exception:  # noqa: BLE001 — streamed/undecodable body
            body = ""
        if code in (401, 403):
            return FailureKind.AUTH
        if code == 402:
            return FailureKind.QUOTA
        if code == 429:
            return FailureKind.QUOTA if any(w in body for w in _QUOTA_MARKERS) else FailureKind.RATE_LIMIT
        if code == 404:
            return FailureKind.UNSUPPORTED
        if code in (400, 413, 422):
            return FailureKind.BAD_REQUEST
        if code >= 500:
            return FailureKind.OUTAGE
        return FailureKind.UNKNOWN
    if isinstance(e, httpx.TimeoutException):
        return FailureKind.TIMEOUT
    if isinstance(e, httpx.TransportError):
        return FailureKind.NETWORK
    return FailureKind.UNKNOWN


class NoModelAvailable(RuntimeError):
    """No configured model can take the request right now.

    retry_at: when the earliest cooling-down model becomes usable again (None if nothing is configured).
    too_hard: models exist but none is strong enough (min_quality) — the task should wait for a better one.
    """

    def __init__(self, msg: str, *, retry_at: float | None = None, too_hard: bool = False):
        super().__init__(msg)
        self.retry_at = retry_at
        self.too_hard = too_hard


LOCAL_TIMEOUT_S = 600.0
LOCAL_MAX_TOKENS = 1500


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
    hub: bool = False  # answered by the GPU worker through the job queue (app/kaggle_llm.py), not over HTTP
    timeout_s: float = 0.0  # this model's own answer time (Gemini's thinking models need ~1-2 min); 0 = default
    extra: dict[str, Any] = field(default_factory=dict)  # added to the request, e.g. {"reasoning_effort": "low"}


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
        if p.get("hub"):  # the big model on the Kaggle GPU: there when Kaggle is configured
            base = "hub"
            key = "hub" if getattr(settings, "kaggle_username", "") and getattr(settings, "kaggle_key", "") else ""
        elif p.get("local"):
            base = getattr(settings, p["base_url_setting"], "")
            key = "ollama"
        elif p.get("base_url_template"):  # e.g. Cloudflare: the account id is part of the address
            fill = {k: getattr(settings, k, "") for k in p.get("fill", [])}
            base = p["base_url_template"].format(**fill) if all(fill.values()) else ""
            key = getattr(settings, p["key_setting"], "")
        else:
            base = p["base_url"]
            key = getattr(settings, p["key_setting"], "")
        if not base or not key:
            continue
        specs.append(ModelSpec(
            id=m["id"], provider=m["provider"], model=m["model"], base_url=base.rstrip("/"), api_key=key,
            quality=m["quality"], context=m["context"], competencies=m["competencies"], rpm=m["rpm"],
            rpd=m["rpd"], trains_on_data=m["trains_on_data"], cost_per_mtok_usd=m["cost_per_mtok_usd"],
            local=bool(p.get("local") or p.get("hub")), hub=bool(p.get("hub")),
            timeout_s=float(m.get("timeout_s") or 0), extra=dict(m.get("extra") or {}),
        ))
    return specs


def answer_problem(text: str) -> str | None:
    """Why an answer that came back «200 OK» is still useless, or None. A model that does not cope — gives back
    nothing (a thinking model spent the whole budget thinking) or loops on one phrase — is not the last word:
    the router asks the next model."""
    t = (text or "").strip()
    if not t:
        return "пустой ответ"
    lines = [x.strip() for x in t.splitlines() if x.strip()]
    if len(lines) >= 8:
        top = max(lines.count(x) for x in set(lines))
        if top >= 8 and top * 2 > len(lines):
            return "ответ зациклился (одна строка повторяется)"
    if len(t) > 300 and re.search(r"(.{6,80}?)\1{12,}", t, re.S):
        return "ответ зациклился (повторяет одно и то же)"
    return None


def json_problem(text: str) -> str | None:
    """For calls that need JSON: None if the answer holds a JSON object or list (also inside ```json fences)."""
    import json
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    for open_, close in (("{", "}"), ("[", "]")):
        i, j = t.find(open_), t.rfind(close)
        if i != -1 and j > i:
            try:
                json.loads(t[i:j + 1])
                return None
            except ValueError:
                pass
    return "ответ не в формате JSON"


THINK_RE = re.compile(r"^\s*<(think|thought|thinking)>(.*?)(?:</\1>|$)", re.S | re.I)


def split_thinking(text: str) -> tuple[str, str]:
    """(answer, thinking): a model's thinking aloud at the start of its answer is not part of the answer."""
    m = THINK_RE.match(text or "")
    if not m:
        return text, ""
    return text[m.end():].lstrip(), m.group(2).strip()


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
        for m in models:  # one model on the server's CPU answers one question at a time (a second one only slows both)
            if m.local and not m.hub:
                self._sems[m.provider] = asyncio.Semaphore(1)
        self._cooldown_until: dict[str, float] = {}
        self._inflight: dict[str, int] = defaultdict(int)  # questions to each provider now (asked or waiting)
        self.hub_llm = None  # app/kaggle_llm.KaggleLLM, set by app/services.py
        self.local_default = True  # app/services.py: False — the server's local model waits for the owner's «вкл»
        # «максимум» (app/parallel.py): parallel parts go to models that are free now instead of queueing on one
        self.spread: Callable[[], bool] | None = None
        self._load_health()

    # ---- mode -----------------------------------------------------------
    @property
    def mode(self) -> RouterMode:
        return RouterMode(self.db.get_setting("model_mode", RouterMode.QUALITY_FIRST.value))

    def set_mode(self, mode: RouterMode) -> None:
        self.db.set_setting("model_mode", mode.value)

    @property
    def preferred(self) -> str | None:
        """Model the owner picked with /model (tried first; the others remain the fallback)."""
        pid = self.db.get_setting("preferred_model", None)
        return pid if any(m.id == pid for m in self.models) else None

    def set_preferred(self, model_id: str | None) -> None:
        self.db.set_setting("preferred_model", model_id)

    # ---- the rating by facts (plan 4.2) -----------------------------------
    RATING_WINDOW_S = 24 * 3600
    RATING_MIN_CALLS = 5
    # The owner (05.12.2026): at first the strong models lead, the facts (the exam, the week's record) take over
    # gradually over two weeks, so KARA does not hand hard work to light models just to build up their rating.
    RATING_RAMP_DAYS = 14

    def reliability(self, now: float | None = None) -> dict[str, dict[str, float]]:
        """Each model's real record over the last day from the call log: calls, share of failures, median
        latency. Cached for a few minutes; empty when there is no log."""
        now = now or time.time()
        cache = getattr(self, "_rel_cache", None)
        if cache and now - cache[0] < 300:
            return cache[1]
        out: dict[str, dict[str, float]] = {}
        try:
            rows = self.db.all("SELECT model, COUNT(*) AS n, SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS bad, "
                               "AVG(latency_ms) AS lat FROM model_calls WHERE at>? AND source='model' GROUP BY model",
                               (now - self.RATING_WINDOW_S,))
        except Exception:  # noqa: BLE001 — no call log (a bare router in tests)
            rows = []
        for r in rows:
            out[r["model"]] = {"n": r["n"], "fail": (r["bad"] or 0) / r["n"] if r["n"] else 0.0,
                               "latency_ms": float(r["lat"] or 0)}
        self._rel_cache = (now, out)
        return out

    def penalty(self, model_id: str, now: float | None = None) -> int:
        """How many quality points a model loses for failing in fact: over half its calls → 3, over a quarter
        → 1. Too few calls → 0 (no verdict on one bad minute)."""
        r = self.reliability(now).get(model_id)
        if not r or r["n"] < self.RATING_MIN_CALLS:
            return 0
        return 3 if r["fail"] > 0.5 else 1 if r["fail"] > 0.25 else 0

    def facts_weight(self, now: float | None = None) -> float:
        """0…1: how much the facts (the exam, the week's record) weigh against the configured strength. 0 on the
        day the rating starts, 1 after RATING_RAMP_DAYS; the start is remembered in the database."""
        now = now or time.time()
        try:
            since = self.db.get_setting("rating_since")
            if not since:
                since = now
                self.db.set_setting("rating_since", since)
        except Exception:  # noqa: BLE001 — a bare router in tests
            return 1.0
        return max(0.0, min(1.0, (now - float(since)) / (self.RATING_RAMP_DAYS * 86400)))

    def bench_bonus(self, model_id: str) -> float:
        """The KARA Bench points (-2…+2), scaled by facts_weight while the rating is young."""
        from .. import bench
        try:
            b = bench.bonus(self.db, model_id)
        except Exception:  # noqa: BLE001
            b = 0
        return round(b * self.facts_weight(), 1)

    def effective_quality(self, m: ModelSpec) -> float:
        """Configured quality, minus today's failures (in full: a failing model is a fact at once), plus the weekly
        KARA Bench result, which counts gradually over the first two weeks (plan 4.1/4.2)."""
        q = m.quality - self.penalty(m.id) + self.bench_bonus(m.id)
        return int(q) if q == int(q) else round(q, 1)

    def local_on(self) -> bool:
        """The local model on the server's CPU (colibri): the owner's switch in Настройки, off by default
        (06.12.2026: it takes the processor and memory that parallel tasks need)."""
        v = self.db.get_setting("local_model_on")
        return self.local_default if v is None else bool(v)

    # ---- selection ------------------------------------------------------
    def candidates(self, competency: str | None = None, *, sensitive: bool = False,
                   min_quality: int = 0, minute_window: bool = True, prefer: str | None = None) -> list[ModelSpec]:
        now = time.time()
        out = []
        pref = prefer if any(m.id == prefer for m in self.models) else self.preferred
        for m in self.models:
            if sensitive and m.trains_on_data:
                continue
            if m.quality < min_quality and m.id != pref:
                continue
            if competency == "vision" and "vision" not in m.competencies:
                continue  # a picture cannot go to a text-only model
            if self.off_reason(m):
                continue
            if self._cooldown_until.get(m.id, 0) > now:
                continue
            if m.local and not m.hub and not self.local_on():
                continue  # switched off by the owner
            if m.hub and not (self.hub_llm is not None and self.hub_llm.ready()):
                continue  # the Kaggle GPU is off or the model is still loading
            if not self._within_limits(m, now, minute_window=minute_window):
                continue
            out.append(m)
        mode = self.mode

        def has(m: ModelSpec) -> int:
            return 1 if (competency is None or competency in m.competencies) else 0

        q = {m.id: self.effective_quality(m) for m in out}  # quality corrected by the real record (4.2)
        # a local model on the CPU is slow: outside LOCAL_FIRST / COST_OPTIMIZED it waits behind every cloud model
        if mode == RouterMode.QUALITY_FIRST:
            key = lambda m: (m.local, -has(m), -q[m.id])
        elif mode == RouterMode.BALANCED:
            # speed counts for everyday calls; thinking calls (min_quality ≥ 8) go to the strongest, not the fastest
            fast = 2 if min_quality < 8 else 0
            key = lambda m: (m.local, -has(m), -(q[m.id] + (fast if "fast" in m.competencies else 0)))
        elif mode == RouterMode.COST_OPTIMIZED:
            key = lambda m: (m.cost_per_mtok_usd, -has(m), not m.local, -q[m.id])
        elif mode == RouterMode.LOCAL_FIRST:
            key = lambda m: (not m.local, -has(m), -q[m.id])
        else:  # CLOUD_FIRST
            key = lambda m: (m.local, -has(m), -q[m.id])
        ordered = sorted(out, key=key)
        return sorted(ordered, key=lambda m: m.id != pref)  # stable: the owner's pick first

    def _within_limits(self, m: ModelSpec, now: float, *, minute_window: bool = True) -> bool:
        q = self._minute[m.id]
        while q and now - q[0] > 60:
            q.popleft()
        if minute_window and len(q) >= m.rpm:
            return False
        day = self.db.one(
            "SELECT COUNT(*) AS n FROM usage WHERE provider=? AND model=? AND at>?",
            (m.provider, m.model, now - 86400),
        )["n"]
        return day < m.rpd

    def off_reason(self, m: ModelSpec) -> str | None:
        """Why a model is not used at all now (shown in the web app), else None."""
        if m.cost_per_mtok_usd > 0 and self.month_cost() >= self.monthly_budget_usd:
            b = self.monthly_budget_usd or 0
            return f"выключена: платная, бюджет ${b:g}" + (" (нужно ваше «Да, бюджет $N»)" if not b else " исчерпан")
        if m.local and not m.hub and not self.local_on():
            return "выключена в настройках"
        return None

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
        min_quality: int = 0,
        timeout_s: float | None = None,
        prefer: str | None = None,
        check: Callable[[str], str | None] | None = None,
    ) -> ChatResult:
        """Ask the best available model; on a failure — or an answer that is no answer (answer_problem), or one
        the caller's `check` rejects (e.g. json_problem) — the next model gets the same question. If every model
        fails only the caller's check, the last such answer is returned (the caller decides what to do)."""
        tried: list[str] = []
        failures: list[str] = []
        unchecked: ChatResult | None = None
        for m in self.spread_out(self.candidates(competency, sensitive=sensitive, min_quality=min_quality,
                                                 prefer=prefer), prefer):
            tried.append(m.id)
            try:
                res = await self._call(m, messages, max_tokens, task_id, timeout_s)
                res.attempts = list(tried)
                bad = answer_problem(res.text)
                if bad:
                    log.warning("model %s did not cope: %s", m.id, bad)
                    self._mark_failed(m, FailureKind.BAD_ANSWER, bad)
                    failures.append(f"{m.id}: {bad}")
                    continue
                self._mark_ok(m)
                wrong = check(res.text) if check else None
                if wrong:
                    log.info("model %s: %s — asking the next one", m.id, wrong)
                    failures.append(f"{m.id}: {wrong}")
                    unchecked = res
                    continue
                return res
            except Exception as e:  # noqa: BLE001 — any provider failure triggers fallback
                kind = classify_failure(e)
                log.warning("model %s failed (%s): %s", m.id, kind.value, _short(e))
                self._mark_failed(m, kind, _short(e))
                failures.append(f"{m.id}: {kind.value}")
        if unchecked is not None:
            unchecked.attempts = tried
            return unchecked
        too_hard = bool(min_quality) and not tried and bool(self.candidates(competency, sensitive=sensitive))
        if not self.models:
            msg = "Нет доступной модели: не настроен ни один провайдер"
        elif too_hard:
            msg = f"Задача требует модель уровня q{min_quality}+, сейчас доступны только более слабые"
        else:
            msg = "Нет доступной модели" + (f" (пробовали: {', '.join(failures)})" if failures else
                                          ": все провайдеры на паузе или исчерпали лимиты")
        raise NoModelAvailable(msg, retry_at=self.next_available_at(), too_hard=too_hard)

    def busy(self, m: ModelSpec) -> bool:
        """Every connection to this model's provider is taken: a new question would only wait in line."""
        sem = self._sems.get(m.provider)
        return bool(sem is not None and sem.locked())

    def spread_out(self, models: list[ModelSpec], prefer: str | None = None) -> list[ModelSpec]:
        """In «максимум» the models whose provider is already answering another question go after the idle ones,
        and the fully busy ones go last (the order by strength stays otherwise), so the parts of a split task and
        parallel tasks run at once on different models instead of all going to the best one."""
        if prefer or not self.spread or not self.spread():
            return models
        # stable: idle providers first, then those with a free connection, then the full ones; best first in each
        return sorted(models, key=lambda m: (self.busy(m), self._inflight.get(m.provider, 0) > 0))

    # ---- provider health (persisted, so a restart does not hammer a dead provider) ------------
    def _load_health(self) -> None:
        now = time.time()
        for row in self.db.all("SELECT model_id, until FROM provider_health WHERE until>?", (now,)):
            self._cooldown_until[row["model_id"]] = row["until"]

    def _mark_failed(self, m: ModelSpec, kind: FailureKind, err: str) -> None:
        now = time.time()
        targets = [x for x in self.models if x.provider == m.provider] if kind in PROVIDER_WIDE else [m]
        for t in targets:
            row = self.db.one("SELECT failures FROM provider_health WHERE model_id=?", (t.id,))
            failures = (row["failures"] if row else 0) + 1
            base = COOLDOWN_S[kind]
            if kind in (FailureKind.OUTAGE, FailureKind.TIMEOUT, FailureKind.NETWORK, FailureKind.UNKNOWN):
                base = min(OUTAGE_MAX_S, base * 2 ** min(failures - 1, 10))
            until = now + base
            if base:
                self._cooldown_until[t.id] = max(self._cooldown_until.get(t.id, 0), until)
            self.db.execute(
                "INSERT INTO provider_health(model_id, provider, kind, failures, until, last_error, updated_at)"
                " VALUES(?,?,?,?,?,?,?) ON CONFLICT(model_id) DO UPDATE SET kind=excluded.kind,"
                " failures=excluded.failures, until=MAX(provider_health.until, excluded.until),"
                " last_error=excluded.last_error, updated_at=excluded.updated_at",
                (t.id, t.provider, kind.value, failures, until if base else 0, err[:300], now),
            )

    def _mark_ok(self, m: ModelSpec) -> None:
        self._cooldown_until.pop(m.id, None)
        self.db.execute(
            "INSERT INTO provider_health(model_id, provider, kind, failures, until, last_error, updated_at)"
            " VALUES(?,?,'ok',0,0,NULL,?) ON CONFLICT(model_id) DO UPDATE SET kind='ok', failures=0, until=0,"
            " last_error=NULL, updated_at=excluded.updated_at",
            (m.id, m.provider, time.time()),
        )

    async def verify_catalog(self) -> dict[str, list[str]]:
        """Ask each cloud provider for its /models list and pause the models it no longer offers (a renamed or
        retired model would otherwise cost one failed call each time its cooldown ends). A provider without a
        usable list (error, empty, no /models) is left alone. Returns {provider: [missing model ids]}."""
        missing: dict[str, list[str]] = {}
        by_provider: dict[str, list[ModelSpec]] = defaultdict(list)
        for m in self.models:
            if not m.local and not m.hub:
                by_provider[m.provider].append(m)
        for provider, ms in by_provider.items():
            try:
                r = await self.client.get(f"{ms[0].base_url}/models", headers={"Authorization": f"Bearer {ms[0].api_key}"},
                                          timeout=20)
                r.raise_for_status()
                data = r.json()
                rows = data.get("data") if isinstance(data, dict) else data
                if not isinstance(rows, list):
                    rows = (data.get("models") or []) if isinstance(data, dict) else []
                ids = {str(x.get("id") or x.get("name") or "") if isinstance(x, dict) else str(x) for x in rows}
                ids |= {i.removeprefix("models/") for i in ids}  # Gemini lists "models/gemini-…"
            except Exception:  # noqa: BLE001 — no verdict without a list
                continue
            if len(ids) < 2:
                continue
            gone = [m for m in ms if m.model not in ids]
            for m in gone:
                self._mark_failed(m, FailureKind.UNSUPPORTED, f"нет в каталоге {provider} (/models)")
            if gone:
                missing[provider] = [m.id for m in gone]
        return missing

    def health(self) -> list[dict[str, Any]]:
        """Per-model state for /providers."""
        now = time.time()
        rows = {r["model_id"]: r for r in self.db.all("SELECT * FROM provider_health")}
        out = []
        for m in self.models:
            r = rows.get(m.id) or {}
            until = self._cooldown_until.get(m.id, 0)
            rel = self.reliability(now).get(m.id) or {}
            kind = r.get("kind")
            # a failure whose pause is over is history, not the model's state: it is «ready» (shown green
            # with a note), and the next call decides; only a model resting right now is «paused»
            state = "paused" if until > now else ("ready" if kind and kind != "ok" else (kind or "untested"))
            out.append({"id": m.id, "provider": m.provider, "local": m.local, "quality": m.quality,
                        "effective_quality": self.effective_quality(m), "calls_24h": int(rel.get("n") or 0),
                        "fail_24h": round(float(rel.get("fail") or 0), 2),
                        "state": state, "kind": kind, "resume_in_s": max(0, int(until - now)),
                        "last_error": r.get("last_error") if state != "ready" else None,
                        "was_error": r.get("last_error") if state == "ready" else None,
                        "error_at": r.get("updated_at") if state == "ready" else None})
        return out

    def next_available_at(self) -> float | None:
        """Earliest moment some configured model leaves its cooldown (None: nothing configured)."""
        if not self.models:
            return None
        now = time.time()
        if any(self._cooldown_until.get(m.id, 0) <= now for m in self.models):
            return now + 60  # cooling is over but limits (RPD/budget) block: look again in a minute
        return min(self._cooldown_until[m.id] for m in self.models)

    def intelligence_mode(self) -> IntelligenceMode:
        usable = self.candidates(minute_window=False)
        if any(not m.local for m in usable):
            return IntelligenceMode.FULL_AUTONOMY
        if usable:
            return IntelligenceMode.LOCAL_INTELLIGENCE
        return IntelligenceMode.LOW_INTELLIGENCE

    async def _call(self, m: ModelSpec, messages: list[dict[str, str]], max_tokens: int, task_id: int | None,
                    timeout_s: float | None = None) -> ChatResult:
        if m.hub:
            return await self._hub_call(m, messages, max_tokens, task_id)
        if m.local:
            # a local model on the server's CPU writes a few tokens a second: it is the last resort when every
            # cloud model rests, so it gets time to answer and a shorter answer instead of the cloud's 30 s
            timeout_s = max(float(timeout_s or 0), LOCAL_TIMEOUT_S)
            max_tokens = min(max_tokens, LOCAL_MAX_TOKENS)
        elif m.timeout_s:
            timeout_s = max(float(timeout_s or 0), m.timeout_s)
        self._minute[m.id].append(time.time())
        started = time.perf_counter()
        from .. import monitor
        monitor.live_model(m.id)  # the «Работа» view: which model is being asked right now
        self._inflight[m.provider] += 1  # counted while waiting too: «максимум» sends the next part elsewhere
        try:
            async with self._sems[m.provider]:
                return await self._post(m, messages, max_tokens, task_id, timeout_s, started)
        finally:
            self._inflight[m.provider] -= 1

    async def _post(self, m: ModelSpec, messages: list[dict[str, str]], max_tokens: int, task_id: int | None,
                    timeout_s: float | None, started: float) -> ChatResult:
        from .. import monitor
        try:
            r = await self.client.post(
                f"{m.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {m.api_key}"},
                json={"model": m.model, "messages": messages, "max_tokens": max_tokens,
                      # a local thinking model (Qwen 3.5 on the CPU) spent 40 s and the whole answer budget on
                      # thinking aloud; without it the same answer came in 0.7 s (measured on A1, 05.12.2026)
                      **({"reasoning_effort": "none"} if m.local else {}), **m.extra},
                **({"timeout": timeout_s} if timeout_s else {}),
            )
            r.raise_for_status()
            data: dict[str, Any] = r.json()
            msg = data["choices"][0].get("message") or {}
            text = msg.get("content") or ""
            thinking = msg.get("reasoning_content") or msg.get("reasoning") or ""  # models that think out loud
            text, inline = split_thinking(text)  # Gemma 4 writes <thought>…</thought> into the answer itself
            thinking = thinking or inline
            if isinstance(thinking, str) and thinking:
                monitor.THINKING.set(thinking)
            usage = data.get("usage") or {}
            pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
            cost = (pt + ct) / 1_000_000 * m.cost_per_mtok_usd
            self._record(m, task_id, pt, ct, cost, started, True, None)
            return ChatResult(text=text, model_id=m.id, prompt_tokens=pt, completion_tokens=ct, cost_usd=cost)
        except Exception as e:
            self._record(m, task_id, 0, 0, 0.0, started, False, _short(e))
            raise

    async def _hub_call(self, m: ModelSpec, messages: list[dict[str, str]], max_tokens: int,
                        task_id: int | None) -> ChatResult:
        """The big model on the Kaggle GPU: the question goes into the GPU job queue, the worker answers."""
        self._minute[m.id].append(time.time())
        started = time.perf_counter()
        from .. import monitor
        monitor.live_model(m.id)
        try:
            if self.hub_llm is None:
                raise RuntimeError("модель на Kaggle не подключена")
            r = await self.hub_llm.chat(m.model, messages, min(max_tokens, LOCAL_MAX_TOKENS * 2))
            pt, ct = int(r.get("prompt_tokens") or 0), int(r.get("completion_tokens") or 0)
            if r.get("tok_s"):
                self.db.set_setting("kaggle_llm_tok_s", float(r["tok_s"]))
            self._record(m, task_id, pt, ct, 0.0, started, True, None)
            return ChatResult(text=str(r.get("text") or ""), model_id=m.id, prompt_tokens=pt, completion_tokens=ct)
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


def _short(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return f"{type(e).__name__}: {str(e)[:200]}"
