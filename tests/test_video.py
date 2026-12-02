import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.video import parse_script, slide_html
from tests.conftest import OWNER, FakeLLM, spec

CHROME = "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else ""


def test_parse_script_filters_bad_scenes():
    s = parse_script('x {"title":"T","scenes":[{"narration":"a","headline":"h"},{"headline":"no text"},'
                     '{"narration":"b","bullets":["1","2","3","4"]}]}')
    assert len(s["scenes"]) == 2 and s["scenes"][1]["bullets"] == ["1", "2", "3"]
    with pytest.raises(ValueError):
        parse_script('{"scenes":[{"narration":"only one"}]}')


def test_slide_escapes_html():
    assert "&lt;script&gt;" in slide_html({"headline": "<script>", "bullets": []}, 1, 3, "t")


@pytest.mark.skipif(not (CHROME and shutil.which("ffmpeg")), reason="needs Chromium and ffmpeg")
async def test_video_pipeline_end_to_end(make_services, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)

    def responder(messages):
        return json.dumps({"title": "Факты о космосе", "description": "Коротко о космосе.", "tags": ["космос"],
                           "scenes": [{"narration": "Первая сцена.", "headline": "Космос", "icon": "🚀",
                                       "bullets": ["звёзды"]},
                                      {"narration": "Вторая сцена.", "headline": "Итог"}]})

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    tts_calls = []

    async def fake_tts(text, out):
        tts_calls.append(text)
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(out)],
                       capture_output=True, check=True)

    s.videos.tts = fake_tts

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("ролик про космос", kind="video", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    video = Path(t["checkpoint"]["video"])
    assert video.exists() and video.stat().st_size > 10_000
    assert Path(t["checkpoint"]["screenshot"]).exists()
    assert tts_calls == ["Первая сцена.", "Вторая сцена."]
    assert "Факты о космосе" in t["result"]
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(video)], capture_output=True, text=True).stdout)
    assert 2.5 < dur < 5
