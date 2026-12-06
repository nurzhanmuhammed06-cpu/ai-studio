from collections import Counter
import threading

_errors = Counter()
_lock = threading.Lock()

def record(error_type: str):
    with _lock:
        _errors[error_type] += 1

def get_stats():
    with _lock:
        return dict(_errors)

def reset():
    with _lock:
        _errors.clear()
