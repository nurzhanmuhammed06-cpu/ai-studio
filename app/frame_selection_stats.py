"""Thread-safe in-memory counters for video-frame selection results."""
from __future__ import annotations

from threading import Lock

_stats = {"total": 0, "successful": 0}
_lock = Lock()


def record(success: bool) -> None:
    with _lock:
        _stats["total"] += 1
        if success:
            _stats["successful"] += 1


def get_stats() -> dict[str, int]:
    with _lock:
        return dict(_stats)
