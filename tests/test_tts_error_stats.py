from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from app import tts_errors, video
from app.video import VideoBuilder


def test_video_tts_error_reason_records_provider_and_stats_snapshot(monkeypatch):
    monkeypatch.setattr(tts_errors, "_errors", Counter())

    builder = VideoBuilder(None, None, ".")
    first = builder._tts_error_reason("azure", RuntimeError("request failed"))
    assert "RuntimeError: request failed" == first
    assert tts_errors.get_stats()["azure"] == 1
    assert tts_errors.get_stats()["total"] == 1
    assert video.get_tts_error_stats()["azure"] == 1

    builder._tts_error_reason("azure", RuntimeError("timeout"))
    assert tts_errors.get_stats() == {"azure": 2, "total": 2}


def test_tts_error_counters_are_thread_safe(monkeypatch):
    monkeypatch.setattr(tts_errors, "_errors", Counter())

    def record_many(_):
        for _ in range(100):
            tts_errors.record("edge")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(record_many, range(8)))

    assert tts_errors.get_stats() == {"edge": 800, "total": 800}
