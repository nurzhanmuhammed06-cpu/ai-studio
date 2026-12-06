"""Thread-safe in-memory counters for TTS provider errors."""
from __future__ import annotations

from collections import Counter
from threading import Lock

_errors: Counter[str] = Counter()
_lock = Lock()


def record(provider: str, error_type: str | None = None) -> None:
    """Record a TTS failure by provider; error_type is reserved for richer reporting."""
    name = provider.strip().lower()
    if not name:
        return
    with _lock:
        _errors[name] += 1


def get_stats() -> dict[str, int]:
    with _lock:
        if not _errors:
            return {}
        stats = dict(sorted(_errors.items()))
        stats["total"] = sum(_errors.values())
        return stats
