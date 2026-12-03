"""AI video editor: EDL normalisation, timeline maths, captions, and a full edit with real ffmpeg."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app import montage as mt
from app.editor import bin_add, bin_files, drive_url, normalize_edl, phrases
from app.intent import quick_intent

from .conftest import OWNER, FakeLLM, spec

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")

WORDS = [{"word": w, "start": s, "end": e} for w, s, e in [
    ("Привет", 0.5, 0.9), ("это", 1.0, 1.2), ("мой", 1.25, 1.5), ("ролик", 1.55, 2.0),
    ("а", 3.6, 3.7), ("теперь", 3.75, 4.1), ("главное", 4.2, 4.8)]]


def media_stub():
    return {"c1": {"kind": "video", "path": "/x/c1.mp4", "name": "c1.mp4",
                   "info": {"duration": 6.0, "has_audio": True, "has_video": True, "width": 1280, "height": 720}},
            "p1": {"kind": "image", "path": "/x/p1.png", "name": "p1.png",
                   "info": {"duration": 0.04, "has_audio": False, "has_video": True, "width": 800, "height": 800}},
            "m1": {"kind": "audio", "path": "/x/m1.mp3", "name": "m1.mp3",
                   "info": {"duration": 30.0, "has_audio": True, "has_video": False}}}


def test_normalize_snaps_tightens_and_drops_bad_parts():
    an = {"c1": {"words": WORDS, "silences": [(2.05, 3.55)], "subject_x": 0.3}}
    edl = normalize_edl({"format": "9:16", "color": "teal-orange",
                         "segments": [{"clip": "c1", "in": 0.7, "out": 4.5, "tighten": True, "transition": "fade"},
                                      {"clip": "nope", "in": 0, "out": 2},
                                      {"clip": "p1", "out": 99, "transition": "dissolve"},
                                      {"clip": "m1", "in": 0, "out": 3}],
                         "titles": [{"text": "Главное", "segment": 7, "dur": 99}, {"text": ""}],
                         "music": {"source": "m1", "volume": 5}, "captions": {"style": "weird"}}, media_stub(), an)
    segs = edl["segments"]
    assert segs[0]["in"] == 0.45 and segs[0]["transition"] == "cut"      # snapped before «Привет», first is a cut
    assert len(segs) == 3 and segs[1]["in"] > 2.0 and segs[1]["zoom"] == "punch"  # the pause became a jump cut
    assert segs[1]["out"] == 4.88                                        # out snapped after «главное»
    assert segs[0]["fit"] == "blur" and segs[0]["focus_x"] == 0.3        # landscape clip in a vertical video
    assert segs[2]["clip"] == "p1" and segs[2]["out"] == 10.0 and segs[2]["zoom"] == "slow_in"
    assert edl["color"] == "natural" and edl["captions"]["style"] == "bold"
    assert edl["titles"] == [{"text": "Главное", "sub": "", "style": "title", "segment": 2, "offset": 0.3, "dur": 6.0}]
    assert edl["music"]["source"] == "m1" and edl["music"]["volume"] == 1.0
    with pytest.raises(ValueError):
        normalize_edl({"segments": [{"clip": "zzz"}]}, media_stub(), {})


def test_timeline_words_captions_and_helpers():
    segs = [{"clip": "c1", "in": 0.4, "out": 2.1}, {"clip": "c1", "in": 3.5, "out": 4.9, "transition": "fade",
                                                     "trans_dur": 0.5}]
    starts, fades, total = mt.timeline(segs)
    assert starts == [0.0, 1.2] and fades == [0.0, 0.5] and total == 2.6
    ow = mt.output_words(segs, {"c1": WORDS})
    assert [w["word"] for w in ow] == ["Привет", "это", "мой", "ролик", "а", "теперь", "главное"]
    assert ow[4]["start"] == pytest.approx(1.3)
    ass = mt.captions_ass(ow, (1080, 1920), {"style": "bold", "highlight": "#FF0000"})
    assert "PlayResY: 1920" in ass and "ПРИВЕТ" in ass and "\\c&H000000FF" in ass
    assert "00:00:01,500" not in mt.srt(ow) and "Привет это мой ролик" in mt.srt(ow)
    assert drive_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWx/view?usp=sharing").endswith(
        "id=1AbCdEfGhIjKlMnOpQrStUvWx&export=download&confirm=t")
    assert phrases(WORDS)[0].startswith("[0.5–2.0] Привет")
    assert quick_intent("смонтируй из моих видео ролик") == "edit"
    assert "font-size" in mt.title_html("Заголовок", "под", "lower_third", (1920, 1080))


def test_editing_bin(db, tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    assert bin_add(db, 1, str(f)) == 1 and bin_files(db, 1) == [str(f)]
    f.unlink()
    assert bin_files(db, 1) == []


def make_clip(path: Path, size: str, dur: float, freq: int, color: str = "testsrc2"):
    src = f"{color}=s={size}:d={dur}:r=30" if color == "testsrc2" else f"color=c={color}:s={size}:d={dur}:r=30"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={dur}", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(path)], check=True)


async def fake_render(html, out, *, width=1280, height=720, transparent=False):
    Image.new("RGBA", (width, height), (255, 255, 255, 0 if transparent else 255)).save(out)
    return out


@needs_ffmpeg
@pytest.mark.asyncio
async def test_full_edit_renders_reviews_revises_and_delivers(make_services, tmp_path, monkeypatch):
    monkeypatch.setitem(mt.FORMATS, "16:9", (640, 360))
    monkeypatch.setitem(mt.FORMATS, "9:16", (360, 640))
    src = tmp_path / "src"
    src.mkdir()
    make_clip(src / "talk.mp4", "640x360", 6, 300)
    make_clip(src / "broll.mp4", "360x640", 3, 500)
    Image.new("RGB", (400, 400), (200, 60, 60)).save(src / "photo.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=4",
                    str(src / "music.mp3")], check=True)
    plans, reviews = [], []

    def responder(messages):
        system = messages[0]["content"]
        if "помощник видеомонтажёра" in system:
            return json.dumps({"summary": "человек говорит в камеру", "shots": [{"from": 0, "to": 6, "desc": "лицо",
                                                                                   "quality": 8}], "subject_x": 0.4})
        if "видеомонтажёр" in system:
            user = messages[-1]["content"]
            assert "[0.5–2.0] Привет это мой ролик" in user and "c2" in user and "p1" in user and "m1" in user
            plans.append("НОВАЯ ВЕРСИЯ" in system)
            out = 4.5 if len(plans) == 1 else 4.9
            return json.dumps({"title": "Мой ролик", "summary": "крючок, паузы убраны", "format": "16:9", "color": "cinematic",
                               "segments": [{"clip": "c1", "in": 0.4, "out": out, "tighten": True, "zoom": "slow_in"},
                                            {"clip": "p1", "out": 1.5, "transition": "fadeblack", "trans_dur": 0.4}],
                               "broll": [{"clip": "c2", "in": 0, "out": 1.2, "segment": 1, "offset": 0.2}],
                               "titles": [{"text": "Главное", "style": "lower_third", "segment": 0, "offset": 0.2,
                                           "dur": 1.5}],
                               "captions": {"style": "bold"}, "music": {"source": "m1", "volume": 0.3},
                               "thumbnail": {"clip": "c1", "t": 1, "text": "Смотри до конца"},
                               "youtube": {"title": "Мой ролик", "description": "о главном", "tags": ["тест"]}})
        if "шеф-редактор" in system:
            reviews.append(1)
            return ('{"score": 5, "verdict": "конец обрезан", "fixes": ["дай договорить последнее слово"]}'
                    if len(reviews) == 1 else '{"score": 9, "verdict": "отлично", "fixes": []}')
        return "ok"

    s, _ = make_services([spec("v", "v", quality=8, comps=("coding", "reasoning", "writing", "vision"))],
                         FakeLLM(responder=responder))

    async def transcriber(path):
        return WORDS if path.name == "talk.mp4" else []
    from app.editor import VideoEditor
    ed = VideoEditor(s.manager, s.tasks, s.settings, s.settings.data_dir / "projects", renderer=fake_render,
                     transcriber=transcriber)
    s.executor.handlers["edit"] = ed.handle
    for name in ("talk.mp4", "broll.mp4", "photo.png", "music.mp3"):
        bin_add(s.db, OWNER, str(src / name))
    from app.dispatch import start_work
    msg = start_work(s, OWNER, "edit", "сделай динамичный ролик для YouTube")
    assert "из 4 файлов" in msg and bin_files(s.db, OWNER) == []
    tid = int(msg.split("#")[1].split()[0])
    s.executor.start()
    try:
        await s.executor.run_until_idle(300)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert plans == [False, True] and len(reviews) == 2                    # reviewed → revised → reviewed again
    cp = t["checkpoint"]
    info = await mt.probe(Path(cp["video"]))
    assert (info["width"], info["height"]) == (640, 360) and info["has_audio"]
    assert info["duration"] == pytest.approx(cp["render"]["total"], abs=0.3)
    assert "«Мой ролик» смонтирован" in t["result"] and "9/10" in t["result"] and f"/recut {tid}" in t["result"]
    import zipfile
    with zipfile.ZipFile(cp["zip"]) as z:
        assert {"edl.json", "subtitles.srt", "youtube.txt", "thumbnail.png"} <= set(z.namelist())
    assert (await mt.loudness(Path(cp["video"]))) > -20

    # /recut reuses the analysis: no new vision description, just a new plan with the owner's notes
    rid = s.tasks.create("короче и без титров", kind="edit", chat_id=OWNER)
    s.tasks.checkpoint(rid, {"base": tid})
    s.executor.start()
    try:
        await s.executor.run_until_idle(300)
    finally:
        await s.executor.stop()
    r = s.tasks.get(rid)
    assert r["status"] == "completed", r["error"]
    assert plans[-1] is True and r["checkpoint"]["analysis"] == cp["analysis"]


def test_shrink_and_probe(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    make_clip(tmp_path / "a.mp4", "640x360", 3, 300)
    out = asyncio.run(mt.shrink(tmp_path / "a.mp4", tmp_path / "small.mp4", 200_000, 3.0))
    assert out.stat().st_size < 260_000 and not list(tmp_path.glob("small*.log*"))


def test_caption_lines_never_overlap():
    import re
    ws = [{"word": f"w{i}", "start": i * 0.3, "end": i * 0.3 + 0.28} for i in range(12)]
    for style in ("bold", "clean"):
        ass = mt.captions_ass(ws, (1080, 1920), {"style": style})
        spans = []
        for a, b in re.findall(r"Dialogue: 0,([\d:.]+),([\d:.]+)", ass):
            to_s = lambda x: sum(float(p) * m for p, m in zip(x.split(":"), (3600, 60, 1)))  # noqa: E731
            spans.append((to_s(a), to_s(b)))
        spans.sort()
        assert all(spans[i][1] <= spans[i + 1][0] + 1e-6 for i in range(len(spans) - 1)), style


class FakeStock:
    def __init__(self, clip: Path):
        self.clip, self.calls = clip, []

    async def pixabay_videos(self, key, q, n=3):
        self.calls.append(("pv", key, q))
        return [{"site": "Pixabay", "type": "video", "url": "https://cdn/x.mp4", "page": "https://pixabay.com/v/1",
                 "title": "city, night", "author": "anna", "query": q, "ext": ".mp4"}]

    async def pixabay_photos(self, key, q, n=3):
        self.calls.append(("pp", key, q))
        return []

    async def giphy(self, key, q, n=2):
        self.calls.append(("g", key, q))
        return [{"site": "GIPHY", "type": "meme", "url": "https://media.giphy.com/x.mp4",
                 "page": "https://giphy.com/gifs/1", "title": "Facepalm", "author": "", "query": q, "ext": ".mp4"}]

    async def download(self, item, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.clip, dest)
        return dest


@needs_ffmpeg
@pytest.mark.asyncio
async def test_scout_adds_stock_and_memes_from_the_internet(make_services, tmp_path):
    from app.editor import VideoEditor
    from app.stock import credits
    make_clip(tmp_path / "web.mp4", "640x360", 2, 400)

    def responder(messages):
        if "ищешь кадры" in messages[0]["content"]:
            assert "МЕМ" not in messages[1]["content"] and "мемы/реакции" in messages[0]["content"]
            return json.dumps({"stock": [{"query": "city night", "type": "video", "why": "про город"}],
                               "memes": [{"query": "facepalm", "why": "после ошибки"}]})
        return "{}"
    s, _ = make_services([spec("v", "v", comps=("writing", "reasoning"))], FakeLLM(responder=responder))
    s.settings.pixabay_api_key, s.settings.giphy_api_key = "pk", "gk"
    fake = FakeStock(tmp_path / "web.mp4")
    ed = VideoEditor(s.manager, s.tasks, s.settings, tmp_path / "proj", stock_api=fake)
    tid = s.tasks.create("смонтируй смешной ролик с мемами", kind="edit", chat_id=OWNER)
    media = media_stub()
    got, notes = await ed._scout(s.tasks.get(tid), media, {}, tmp_path / "w")
    assert notes == [] and ("pv", "pk", "city night") in fake.calls and ("g", "gk", "facepalm") in fake.calls
    assert got["c2"]["source"]["site"] == "Pixabay" and got["c3"]["source"]["site"] == "GIPHY"
    inv = ed._inventory(got, {})
    assert "СТОК Pixabay" in inv and "МЕМ из GIPHY" in inv
    edl = normalize_edl({"segments": [{"clip": "c2", "in": 0, "out": 1.5}, {"clip": "c3", "in": 0, "out": 1}]},
                        got, {})
    assert all(seg["mute"] for seg in edl["segments"])
    cred = credits(got, {"c2", "c3"})
    assert "pixabay.com/v/1" in cred and "Powered by GIPHY" in cred
    # no meme words in the task → GIPHY is not asked; no keys → nothing is searched
    tid2 = s.tasks.create("смонтируй ролик", kind="edit", chat_id=OWNER)
    fake.calls.clear()
    s.settings.giphy_api_key = ""
    await ed._scout(s.tasks.get(tid2), media_stub(), {}, tmp_path / "w2")
    assert all(c[0] != "g" for c in fake.calls)
