from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import frame_selection_stats, video
from app.video import VideoBuilder


async def test_frame_selection_counts_empty_and_selected_clips(monkeypatch):
    monkeypatch.setattr(frame_selection_stats, "_stats", {"total": 0, "successful": 0})
    builder = VideoBuilder(None, None, ".")
    selections = iter([None, {"path": "clip.mp4"}, {"paths": ["other.mp4"]}])

    async def select(*_args, **_kwargs):
        return next(selections)

    monkeypatch.setattr(builder, "_footage", select)
    selected = [await builder._choose_clip({}, Path("clip.mp4"), "title") for _ in range(3)]

    assert selected == [None, {"path": "clip.mp4"}, {"paths": ["other.mp4"]}]
    assert video.get_frame_selection_stats() == {"total": 3, "successful": 2}


def test_frame_selection_stats_are_thread_safe(monkeypatch):
    monkeypatch.setattr(frame_selection_stats, "_stats", {"total": 0, "successful": 0})

    def record_many(_):
        for i in range(100):
            frame_selection_stats.record(success=i % 2 == 0)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(record_many, range(8)))

    assert frame_selection_stats.get_stats() == {"total": 800, "successful": 400}
