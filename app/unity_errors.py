from collections import defaultdict
import threading

_stats = defaultdict(int)
_lock = threading.Lock()

def record(error_type: str):
    with _lock:
        _stats[error_type] += 1

def get_stats():
    with _lock:
        return dict(_stats)