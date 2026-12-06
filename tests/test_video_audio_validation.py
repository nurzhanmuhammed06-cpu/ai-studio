from pathlib import Path

import pytest

from app import montage, video
from app.video import VideoAudioMissingError, VideoBuilder
from .conftest import spec


async def test_has_audio_returns_false_when_probe_has_no_audio(monkeypatch, tmp_path):
    path = tmp_path / "silent.mp4"
    seen = []

    async def probe(probed_path):
        seen.append(probed_path)
        return {"has_audio": False}

    monkeypatch.setattr(montage, "probe", probe)

    assert await VideoBuilder(None, None, tmp_path)._has_audio(str(path)) is False
    assert seen == [path]


async def test_rendered_video_without_audio_raises(make_services, monkeypatch, tmp_path):
    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("ролик", kind="video")
    scenes = [{"narration": "Первая."}, {"narration": "Вторая."}]
    script = {"title": "Проверка", "description": "Описание", "tags": [], "scenes": scenes}
    s.tasks.update_checkpoint(tid, script=script, voiced=[1, 2], slides=[1, 2],
                              clips={"1": None, "2": None}, music=None)
    root = s.videos.dir_for(tid)
    root.mkdir(parents=True, exist_ok=True)
    for i in range(1, 3):
        (root / f"s{i:02}.mp3").write_bytes(b"mock audio")

    async def run(command, timeout=900):
        if command[0] == "ffprobe":
            return '{"streams":[{"codec_type":"audio"}],"format":{"duration":"1.0"}}'
        Path(command[-1]).write_bytes(b"joined")
        return ""

    async def thumbnail(*args):
        path = tmp_path / "thumbnail.png"
        path.write_bytes(b"thumbnail")
        return path

    async def part(output_dir, i, _scene, _clip):
        path = output_dir / f"p{i:02}.mp4"
        path.write_bytes(b"part")
        return path

    async def duration(_path):
        return 1.0

    async def final(_joined, output_path, _srt, _music, _length):
        output_path.write_bytes(b"rendered video")

    async def probe(path):
        assert path == root / "video.mp4"
        return {"has_audio": False}

    monkeypatch.setattr(video, "run", run)
    monkeypatch.setattr(video, "duration_s", duration)
    monkeypatch.setattr(montage, "probe", probe)
    monkeypatch.setattr(s.videos, "_thumbnail", thumbnail)
    monkeypatch.setattr(s.videos, "_part", part)
    monkeypatch.setattr(s.videos, "_final", final)

    with pytest.raises(VideoAudioMissingError, match="содержит только видеодорожку"):
        await s.videos.handle_video(s.tasks.get(tid))
