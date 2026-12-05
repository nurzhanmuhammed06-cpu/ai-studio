"""Quality of what KARA makes: 1080p YouTube videos (subtitles, chapters, music under the voice, −14 LUFS) and
ready-made media for Unity games (Poly Haven models, Openverse music) before generating anything."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import assets, video

FFMPEG = bool(shutil.which("ffmpeg"))


def test_subtitles_and_chapters_are_timed_by_scene():
    scenes = [{"narration": "Первое предложение. Второе предложение подлиннее.", "headline": "Начало"},
              {"narration": "Середина.", "headline": "Середина"}, {"narration": "Конец.", "headline": "Итог"}]
    srt = video.build_srt(scenes, [0.0, 12.0, 30.0], [10.0, 5.0, 4.0])
    rows = srt.strip().split("\n\n")
    assert len(rows) == 4 and rows[0].startswith("1\n00:00:00,000 --> ")
    assert "00:00:12,000 --> " in rows[2] and "Середина." in rows[2]
    assert video.chapters(scenes, [0.0, 12.0, 30.0]) == "0:00 Начало\n0:12 Середина\n0:30 Итог"
    assert video.chapters(scenes, [0.0, 5.0, 8.0]) == ""  # chapters shorter than 10 s: YouTube rejects them
    long = video.caption_chunks("слово " * 40)
    assert all(len(c) <= 84 for c in long) and len(long) >= 3


def test_best_model_matches_words_not_noise():
    models = {"wooden_barrel_01": {"name": "Wooden Barrel 01", "tags": ["barrel", "wood"], "categories": ["props"]},
              "office_chair": {"name": "Office Chair", "tags": ["chair"], "categories": ["furniture"]}}
    assert assets.best_model(models, "old wooden barrel")[0] == "wooden_barrel_01"
    assert assets.best_model(models, "spaceship fighter") is None


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
async def test_final_pass_mixes_music_under_the_voice_and_burns_subtitles(tmp_path):
    joined = tmp_path / "joined.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=3", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=3", "-shortest", "-c:v", "libx264", "-c:a", "aac",
                    str(joined)], capture_output=True, check=True)
    music = tmp_path / "music.mp3"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=110:duration=1", str(music)],
                   capture_output=True, check=True)
    srt = tmp_path / "subtitles.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nПривет\n", encoding="utf-8")
    out = tmp_path / "video.mp4"
    await video.VideoBuilder(None, None, tmp_path)._final(joined, out, srt, music, 3.0)
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)],
                                      capture_output=True, text=True).stdout)
    kinds = {s["codec_type"]: s for s in probe["streams"]}
    assert kinds["audio"]["sample_rate"] == "48000" and kinds["video"]["codec_name"] == "h264"
    assert 2.5 < await video.duration_s(out) < 3.5  # the looped music does not make the video longer


async def test_unity_takes_models_and_music_from_free_libraries(make_services, tmp_path, monkeypatch):
    from .conftest import spec
    s, _ = make_services([spec("p", "p")])

    async def models():
        return {"wooden_barrel_01": {"name": "Wooden Barrel", "tags": ["barrel"], "categories": ["props"]}}

    async def fbx(mid, dest, name, res="1k"):
        (dest / "textures").mkdir(parents=True, exist_ok=True)
        (dest / f"{name}.fbx").write_bytes(b"fbx")
        (dest / "textures" / "d.jpg").write_bytes(b"jpg")
        return {f"{name}.fbx": dest / f"{name}.fbx", "textures/d.jpg": dest / "textures" / "d.jpg"}

    async def audio(q, kind="music", **kw):
        return [{"url": "https://x/m.mp3", "ext": ".mp3", "credit": "«Song» — Ann (CC BY 4.0), https://p"}]

    async def download(url, dest, limit=0):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"mp3" * 500)
        return dest
    monkeypatch.setattr(assets, "polyhaven_models", models)
    monkeypatch.setattr(assets, "polyhaven_fbx", fbx)
    monkeypatch.setattr(assets, "openverse_audio", audio)
    monkeypatch.setattr(assets, "download", download)
    game = {"title": "Пираты", "assets": [
        {"name": "barrel", "kind": "model", "prompt": "бочка", "search": "wooden barrel"},
        {"name": "theme", "kind": "music", "prompt": "пиратская музыка", "search": "pirate adventure music"},
        {"name": "ship", "kind": "model", "prompt": "корабль", "search": "pirate galleon"}]}
    files, credits = await s.remote._library_assets(7, game)
    assert "Assets/Resources/Models/barrel.fbx" in files and "Assets/Resources/Models/textures/d.jpg" in files
    assert "Assets/Resources/Audio/theme.mp3" in files and Path(files["Assets/CREDITS.txt"]).exists()
    assert any("Poly Haven (CC0)" in c for c in credits) and any("CC BY" in c for c in credits)
    cp = {"library_files": files}
    assert set(s.remote._lib_names(cp)) == {"barrel", "theme"}  # the ship is still modelled in Blender
