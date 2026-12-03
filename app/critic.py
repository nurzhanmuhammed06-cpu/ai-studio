"""Second opinion before a result goes to the owner (making Wayne smarter without paid models).

- `ask_strong`: planning and reviewing go to the strongest model that is free right now (quality ≥ 8);
  if none is, the normal pick is used, so a busy strong model never blocks the task.
- `review`: a strict reviewer compares the result with the request and lists concrete fixes
  (file + what is wrong). The builders apply them once and check again. If no model can review now,
  the step is skipped rather than delaying the result.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .executor import Deferred, PermanentError

STRONG_QUALITY = 8
MAX_FIXES = 5

CRITIC_PROMPT = (
    "Ты строгий ревьюер кода и игр. Сравни результат с запросом пользователя и найди реальные проблемы: "
    "невыполненные требования, баги, неработающее управление, ошибки логики, обращения к несуществующим "
    "функциям или файлам, недоделки (заглушки, TODO). Не придирайся к стилю. "
    'Ответь ТОЛЬКО JSON: {"score": 0-10, "verdict": "одна фраза по-русски", '
    '"fixes": [{"path": "файл", "what": "что именно исправить"}]}. Не больше 5 правок; '
    "если всё хорошо — пустой список и score ≥ 8."
)


async def ask_strong(manager, task, messages, **kw) -> str:
    """Strongest available model first, the usual choice if none of them is free now."""
    floor = kw.pop("min_quality", 0)
    kw.setdefault("strong", True)  # ChatGPT first when it is Wayne's brain
    try:
        text, _ = await manager._ask(task, messages, min_quality=max(STRONG_QUALITY, floor), **kw)
    except (Deferred, PermanentError):
        kw["strong"] = False  # ChatGPT was already tried above
        kw["heavy"] = False   # and Antigravity too
        text, _ = await manager._ask(task, messages, min_quality=floor, **kw)
    return text


def parse_review(raw: str, known: set[str] | None = None) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    data = json.loads(m.group(0)) if m else {}
    try:
        score = max(0, min(10, int(data.get("score", 10))))
    except (TypeError, ValueError):
        score = 10
    fixes = []
    for f in data.get("fixes") or []:
        if not isinstance(f, dict):
            continue
        path, what = str(f.get("path") or "").strip().lstrip("./"), str(f.get("what") or "").strip()
        if what and (known is None or path in known):
            fixes.append({"path": path, "what": what[:500]})
    return {"score": score, "verdict": str(data.get("verdict") or "")[:300], "fixes": fixes[:MAX_FIXES]}


async def review(manager, task, request: str, material: str, known: set[str] | None = None,
                 **kw) -> dict[str, Any] | None:
    """Return {"score", "verdict", "fixes"} or None when no model can review right now."""
    msgs = [{"role": "system", "content": CRITIC_PROMPT},
            {"role": "user", "content": f"Запрос пользователя: {request}\n\nРезультат:\n{material}"}]
    raw = None
    for floor in (STRONG_QUALITY, STRONG_QUALITY - 1):
        try:
            raw, _ = await manager._ask(task, msgs, competency="coding", sensitive=False, allow_claude=False,
                                        max_tokens=1500, min_quality=floor,
                                        strong=floor == STRONG_QUALITY, **kw)
            break
        except (Deferred, PermanentError):
            continue
    if raw is None:
        return None
    try:
        return parse_review(raw, known)
    except (ValueError, json.JSONDecodeError):
        return None
