"""Thread-safe in-memory counters for TTS provider errors."""
from __future__ import annotations

from collections import Counter
from threading import Lock

_errors: Counter[str] = Counter()
_lock = Lock()


def record(provider: str) -> None:
    name = provider.strip().lower()
    if not name:
        return
    with _lock:
        _errors[name] += 1


def get_stats() -> dict[str, int]:
    with _lock:
        return dict(sorted(_errors.items()))
