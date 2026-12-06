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


@pytest.mark.parametrize("black_check_fails", [False, True])
@pytest.mark.skipif(not (CHROME and shutil.which("ffmpeg")), reason="needs Chromium and ffmpeg")
async def test_video_pipeline_end_to_end(make_services, monkeypatch, black_check_fails):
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

    async def inspect_black(_path):
        if black_check_fails:
            raise RuntimeError("blackdetect unavailable")
        return [{"start": 1.0, "end": 1.7, "duration": 0.7}]

    monkeypatch.setattr("app.video.black_segments", inspect_black)

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("ролик про космос", kind="video", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(180)  # 1080p with subtitles and loudness takes ~15 s here
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    video = Path(t["checkpoint"]["video"])
    assert video.exists() and video.stat().st_size > 10_000
    assert Path(t["checkpoint"]["screenshot"]).exists()
    assert tts_calls == ["Первая сцена.", "Вторая сцена."]
    assert "Факты о космосе" in t["result"]
    if black_check_fails:
        assert t["checkpoint"]["black_check_error"] == "blackdetect unavailable"
        assert "не удалось проверить" in t["result"].lower()
    else:
        assert t["checkpoint"]["black_segments"] == [{"start": 1.0, "end": 1.7, "duration": 0.7}]
        assert "чёрные участки" in t["result"] and "0:01–0:01" in t["result"]
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(video)], capture_output=True, text=True).stdout)
    assert 2.5 < dur < 5


async def test_tts_falls_back_to_next_voice(tmp_path, monkeypatch):
    import edge_tts

    from app import video

    class Fake:
        def __init__(self, text, voice):
            self.voice = voice

        async def save(self, path):
            if self.voice == "bad":
                raise edge_tts.exceptions.NoAudioReceived("no audio")
            Path(path).write_bytes(b"ID3data")

    monkeypatch.setattr(edge_tts, "Communicate", Fake)

    async def nosleep(s):
        pass
    monkeypatch.setattr(video.asyncio, "sleep", nosleep)
    out = tmp_path / "a.mp3"
    await video.edge_tts("текст", out, voices=("bad", "good"))
    assert out.read_bytes() == b"ID3data"
    with pytest.raises(RuntimeError, match="bad: NoAudioReceived"):
        await video.edge_tts("текст", tmp_path / "b.mp3", voices=("bad",))


async def test_edge_tts_retries_after_rate_limit(tmp_path, monkeypatch):
    import sys
    import types
    from app.video import edge_tts
    calls = []

    class Communicate:
        def __init__(self, text, voice):
            self.voice = voice

        async def save(self, path):
            calls.append(self.voice)
            if len(calls) < 3:
                raise RuntimeError("NoAudioReceived")
            open(path, "wb").write(b"mp3")
    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))
    waits = []

    async def sleep(s):
        waits.append(s)
    await edge_tts("привет", tmp_path / "a.mp3", sleep=sleep)
    assert calls == ["ru-RU-SvetlanaNeural"] * 3 and waits == [5.0, 10.0]


def test_voice_requests_route_to_video():
    from app.intent import quick_intent
    assert quick_intent("напиши и озвучь поздравление") == "video"


@pytest.mark.skipif(not (CHROME and shutil.which("ffmpeg")), reason="needs Chromium and ffmpeg")
async def test_video_uses_real_footage_not_slides(make_services, monkeypatch, tmp_path):
    """«Сделай видео» used to give a slideshow; with a Pixabay key every scene shows a real stock clip."""
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    from app import stock

    def responder(messages):
        return json.dumps({"title": "Ночной город", "description": "д", "tags": ["город"],
                           "scenes": [{"narration": "Первая.", "headline": "Огни: «города»", "footage": "city night"},
                                      {"narration": "Вторая.", "headline": "Итог", "footage": "nothing here"}]})
    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    original_ask = s.manager._ask
    vision_checks = []

    async def fail_vision(task, messages, *, competency, **kwargs):
        if competency == "vision":
            vision_checks.append(competency)
            raise RuntimeError("analyzer unavailable")
        return await original_ask(task, messages, competency=competency, **kwargs)

    monkeypatch.setattr(s.manager, "_ask", fail_vision)
    src = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=2", str(src)],
                   capture_output=True, check=True)
    asked = []

    async def videos(key, q, n=3, max_w=1920):
        asked.append(q)
        return [{"url": "https://cdn/x.mp4", "author": "Анна", "page": "p"}] if q == "city night" else []

    async def download(item, dest):
        shutil.copy(src, dest)
        return dest
    monkeypatch.setattr(stock, "pixabay_videos", videos)
    monkeypatch.setattr(stock, "download", download)

    async def fake_tts(text, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(out)],
                       capture_output=True, check=True)
    s.videos.tts, s.videos.stock_key = fake_tts, "pk"

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("видео про ночной город", kind="video", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(180)  # 1080p with subtitles and loudness takes ~15 s here
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    clips = t["checkpoint"]["clips"]
    assert clips["1"]["query"] == "city night" and clips["2"] is None  # no clip: that scene keeps a slide
    assert "видеокадры в 1 из 2 сцен" in t["result"] and "Анна" in t["result"]
    assert Path(t["checkpoint"]["video"]).stat().st_size > 10_000
    assert vision_checks == ["vision"]  # a failed optional analysis does not prevent the video from rendering


async def test_footage_rejects_irrelevant_clip_and_tries_next(make_services, monkeypatch, tmp_path):
    from app import montage, stock

    s, _ = make_services([spec("p", "p")])
    s.videos.stock_key = "test-key"
    task = s.tasks.get(s.tasks.create("ролик про космос", kind="video"))
    answers = iter(['{"relevant":false,"reason":"кадр о футболе"}', '{"relevant":true,"reason":"космос"}'])
    frames = []

    async def videos(key, query, n=3, max_w=1920):
        return [{"url": "https://cdn/one.mp4", "title": "first", "author": "A", "page": "p1"},
                {"url": "https://cdn/two.mp4", "title": "second", "author": "B", "page": "p2"}]

    async def download(item, dest):
        dest.write_text(item["title"])
        return dest

    async def frame(clip, at, out, width=480):
        frames.append((clip, at))
        out.write_bytes(clip.read_bytes())
        return out

    async def review(_task, messages, *, competency, **kwargs):
        assert competency == "vision"
        return next(answers), "test-vision"

    monkeypatch.setattr(stock, "pixabay_videos", videos)
    monkeypatch.setattr(stock, "download", download)
    monkeypatch.setattr(montage, "frame", frame)
    monkeypatch.setattr(s.manager, "_ask", review)

    dest = tmp_path / "c01.mp4"
    clip = await s.videos._footage({"footage": "космос", "headline": "Звёзды"}, dest, "Ролик", task=task)

    accepted = dest.with_name("c01_1.mp4")
    assert clip and clip["paths"] == [str(accepted)] and clip["author"] == "B"
    assert not dest.exists() and accepted.read_text() == "second"
    assert frames == [(dest, 1.0), (accepted, 1.0)]


def test_russian_text_is_cut_into_pieces_google_speaks():
    from app import video
    assert video.is_russian("Привет, мир! Hello") and not video.is_russian("Hello world, привет")
    text = "Первое предложение про космос. " * 12 + "x" * 400
    parts = video.tts_chunks(text)
    assert all(0 < len(p) <= video.GOOGLE_CHUNK for p in parts)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "")
    assert parts[0].endswith(".")  # whole sentences where possible


async def test_speak_falls_back_to_google_when_edge_gives_no_audio(tmp_path, monkeypatch):
    from app import video
    tried = []

    async def edge(text, out, voices, **kw):
        tried.append(voices)
        raise RuntimeError("озвучка не удалась: ru-RU-SvetlanaNeural: NoAudioReceived")

    async def google(text, out, lang="ru", **kw):
        tried.append(lang)
        out.write_bytes(b"mp3")
    monkeypatch.setattr(video, "edge_tts", edge)
    monkeypatch.setattr(video, "google_tts", google)
    await video.speak("Короткий текст для ролика.", tmp_path / "a.mp3")
    assert tried == [video.VOICES, "ru"] and (tmp_path / "a.mp3").read_bytes() == b"mp3"
    assert video.VOICES == ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural")


async def test_speak_sanitizes_input_text_for_tts(tmp_path, monkeypatch):
    from app import video
    calls = []

    async def edge(text, out, voices, **kwargs):
        calls.append((text, voices))
        out.write_bytes(b"mp3")

    monkeypatch.setattr(video, "edge_tts", edge)
    await video.speak(
        '# **Космос** & <break time="bad"/> [звёзды](https://example.test) — 🚀\n`мир`',
        tmp_path / "sanitized.mp3",
    )

    assert calls == [("Космос звёзды - мир", video.VOICES)]
    assert (tmp_path / "sanitized.mp3").read_bytes() == b"mp3"


async def test_speak_uses_safe_fallback_for_punctuation_only_input(tmp_path, monkeypatch):
    from app import video
    calls = []

    async def edge(text, out, voices, **kwargs):
        calls.append(text)
        out.write_bytes(b"mp3")

    monkeypatch.setattr(video, "edge_tts", edge)
    await video.speak("— … ** ~~", tmp_path / "fallback.mp3")

    assert calls == ["Pause."]
    assert (tmp_path / "fallback.mp3").read_bytes() == b"mp3"


async def test_google_tts_joins_the_pieces(tmp_path):
    import httpx

    from app import video
    seen = []

    def handler(req):
        seen.append(req.url.params["q"])
        return httpx.Response(200, content=b"F" + str(len(seen)).encode(), headers={"content-type": "audio/mpeg"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        await video.google_tts("Раз два три. " * 30, tmp_path / "g.mp3", client=c)
    assert len(seen) > 1 and (tmp_path / "g.mp3").read_bytes().startswith(b"F1F2")


async def test_footage_ignores_only_generic_title_and_keeps_slide(make_services, monkeypatch, tmp_path):
    from app import stock, video

    s, _ = make_services([spec("p", "p")])
    s.videos.stock_key = "test-key"
    asked = []

    async def videos(key, query, n=3, max_w=1920):
        asked.append(query)
        if query == "Общий заголовок":
            return [{"url": "https://cdn/x.mp4", "author": "Автор", "page": "p"}]
        return []

    async def download(item, dest):
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(stock, "pixabay_videos", videos)
    monkeypatch.setattr(stock, "download", download)
    dest = tmp_path / "c01.mp4"
    clip = await s.videos._footage({"footage": "точный запрос сцены", "headline": "Заголовок сцены"},
                                   dest, "Общий заголовок")

    assert clip is None
    assert asked == ["точный запрос сцены", "Заголовок сцены"]

    async def duration(_path):
        return 1.0

    commands = []

    async def fake_run(command, *_args, **_kwargs):
        commands.append(command)
        Path(command[-1]).write_bytes(b"rendered slide")

    monkeypatch.setattr(video, "duration_s", duration)
    monkeypatch.setattr(video, "run", fake_run)
    (tmp_path / "s01.png").write_bytes(b"slide")
    (tmp_path / "s01.mp3").write_bytes(b"voice")
    part = await s.videos._part(tmp_path, 1, {"headline": "Заголовок сцены"}, clip)
    assert part.read_bytes() == b"rendered slide"
    assert "-loop" in commands[0] and str(tmp_path / "s01.png") in commands[0]


async def test_footage_uses_scene_query(make_services, monkeypatch, tmp_path):
    from app import stock

    s, _ = make_services([spec("p", "p")])
    s.videos.stock_key = "test-key"
    asked = []

    async def videos(key, query, n=3, max_w=1920):
        asked.append(query)
        return ([{"url": "https://cdn/x.mp4", "author": "Автор", "page": "p"}]
                if query == "точный запрос сцены" else [])

    async def download(item, dest):
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(stock, "pixabay_videos", videos)
    monkeypatch.setattr(stock, "download", download)
    clip = await s.videos._footage({"footage": "точный запрос сцены", "headline": "Заголовок сцены"},
                                   tmp_path / "c01.mp4", "Общий заголовок")
    assert clip and clip["query"] == "точный запрос сцены"
    assert asked == ["точный запрос сцены"]


async def test_edge_tts_retries_empty_output_and_succeeds(tmp_path, monkeypatch):
    import sys
    import types
    from app import video

    calls, waits = [], []

    class Communicate:
        def __init__(self, text, voice):
            pass

        async def save(self, path):
            calls.append(path)
            if len(calls) > 1:
                Path(path).write_bytes(b"valid audio")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))

    async def sleep(seconds):
        waits.append(seconds)

    out = tmp_path / "empty-then-audio.mp3"
    out.write_bytes(b"stale audio from an earlier task")
    await video.edge_tts("текст", out, tries=3, sleep=sleep)
    assert len(calls) == 2 and waits == [5.0]
    assert out.read_bytes() == b"valid audio"


async def test_speak_retries_edge_no_audio_then_returns_edge_audio(tmp_path, monkeypatch):
    import sys
    import types
    from app import video
    calls, waits, google = [], [], []

    class NoAudioReceived(Exception):
        pass

    class Communicate:
        def __init__(self, text, voice):
            pass

        async def save(self, path):
            calls.append(path)
            if len(calls) < 3:
                raise NoAudioReceived("provider returned no audio")
            Path(path).write_bytes(b"valid audio")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(
        Communicate=Communicate, exceptions=types.SimpleNamespace(NoAudioReceived=NoAudioReceived)))

    async def sleep(seconds):
        waits.append(seconds)

    async def google_tts(*args, **kwargs):
        google.append(True)

    monkeypatch.setattr(video, "google_tts", google_tts)
    out = tmp_path / "retry.mp3"
    await video.speak("Привет", out, sleep=sleep)
    assert len(calls) == 3 and waits == [10.0, 20.0]
    assert out.read_bytes() == b"valid audio" and not google


async def test_speak_falls_back_to_google_after_edge_no_audio(tmp_path, monkeypatch):
    import sys
    import types
    from app import video
    calls, waits, google = [], [], []

    class NoAudioReceived(Exception):
        pass

    class Communicate:
        def __init__(self, text, voice):
            self.voice = voice

        async def save(self, path):
            calls.append(self.voice)
            raise NoAudioReceived("Edge had no audio")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(
        Communicate=Communicate, exceptions=types.SimpleNamespace(NoAudioReceived=NoAudioReceived)))

    async def sleep(seconds):
        waits.append(seconds)

    async def google_tts(text, out, lang):
        google.append((text, lang))
        out.write_bytes(b"Google audio")

    monkeypatch.setattr(video, "google_tts", google_tts)
    out = tmp_path / "fallback.mp3"
    await video.speak("Привет", out, sleep=sleep)
    assert calls == [video.VOICES[0]] * 4 + [video.VOICES[1]] * 4
    assert waits == [10.0, 20.0, 40.0] * 2
    assert google == [("Привет", "ru")] and out.read_bytes() == b"Google audio"


async def test_speak_tries_an_alternate_edge_voice_before_google(tmp_path, monkeypatch):
    import sys
    import types
    from app import video
    calls, waits, google = [], [], []

    class NoAudioReceived(Exception):
        pass

    class Communicate:
        def __init__(self, text, voice):
            self.voice = voice

        async def save(self, path):
            calls.append(self.voice)
            if self.voice == video.VOICES[0]:
                raise NoAudioReceived("no audio")
            Path(path).write_bytes(b"alternate voice")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))

    async def sleep(seconds):
        waits.append(seconds)

    async def google_tts(*args, **kwargs):
        google.append(True)

    monkeypatch.setattr(video, "google_tts", google_tts)
    out = tmp_path / "alternate.mp3"
    await video.speak("Привет", out, sleep=sleep)

    assert calls == [video.VOICES[0]] * 4 + [video.VOICES[1]]
    assert waits == [10.0, 20.0, 40.0] and not google
    assert out.read_bytes() == b"alternate voice"


async def test_speak_retries_edge_timeout_with_exponential_backoff(tmp_path, monkeypatch):
    import sys
    import types
    from app import video
    calls, waits, google = [], [], []

    class Communicate:
        def __init__(self, text, voice):
            pass

        async def save(self, path):
            calls.append(path)
            if len(calls) < 3:
                raise TimeoutError("Edge TTS timed out")
            Path(path).write_bytes(b"recovered audio")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))

    async def sleep(seconds):
        waits.append(seconds)

    async def google_tts(*args, **kwargs):
        google.append(True)

    monkeypatch.setattr(video, "google_tts", google_tts)
    out = tmp_path / "timeout.mp3"
    await video.speak("Привет", out, sleep=sleep)

    assert len(calls) == 3 and waits == [10.0, 20.0] and not google
    assert out.read_bytes() == b"recovered audio"


async def test_video_task_completes_when_google_replaces_failed_edge(make_services, monkeypatch, tmp_path, caplog):
    from app import video

    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("ролик", kind="video")
    edge_calls, google_calls = [], []

    async def edge_failure(text, out, voices, **kwargs):
        edge_calls.append(voices)
        raise RuntimeError("NoAudioReceived")

    async def google_success(text, out, lang):
        google_calls.append((text, lang))
        out.write_bytes(b"Google audio")

    async def handle(task):
        await s.videos._say(task["id"], [{"narration": "Привет"}], [], 1, tmp_path)
        return "готово"

    monkeypatch.setattr(video, "edge_tts", edge_failure)
    monkeypatch.setattr(video, "google_tts", google_success)
    s.executor.handlers["video"] = handle
    await s.executor._run_one(s.tasks.get(tid))

    assert s.tasks.get(tid)["status"] == "completed"
    assert edge_calls == [video.VOICES]
    assert google_calls == [("Привет", "ru")]
    assert (tmp_path / "s01.mp3").read_bytes() == b"Google audio"
    assert "switching to Google TTS" in caplog.text


async def test_speak_reports_sanitized_edge_and_google_errors(tmp_path, monkeypatch):
    from app import video

    async def edge_failure(*args, **kwargs):
        raise RuntimeError("NoAudioReceived api_key=EDGE_SECRET")

    async def google_failure(*args, **kwargs):
        raise ValueError("HTTP 503 token=GOOGLE_SECRET")

    monkeypatch.setattr(video, "edge_tts", edge_failure)
    monkeypatch.setattr(video, "google_tts", google_failure)
    with pytest.raises(RuntimeError) as err:
        await video.speak("Привет", tmp_path / "failed.mp3")
    message = str(err.value)
    assert "NoAudioReceived" in message and "HTTP 503" in message
    assert "[скрыто]" in message
    assert "EDGE_SECRET" not in message and "GOOGLE_SECRET" not in message


async def test_blackdetect_parses_only_sections_at_least_half_a_second(tmp_path, monkeypatch):
    from app import video

    class Proc:
        returncode = 0

        async def communicate(self):
            return b"", (b"black_start:1.250 black_end:2.000 black_duration:0.750\n"
                          b"black_start:3.000 black_end:3.400 black_duration:0.400\n")

    async def create(*args, **kwargs):
        assert "blackdetect=d=0.5:pix_th=0.10" in args
        return Proc()

    monkeypatch.setattr(video.asyncio, "create_subprocess_exec", create)
    assert await video.black_segments(tmp_path / "finished.mp4") == [
        {"start": 1.25, "end": 2.0, "duration": 0.75}]


async def test_blackdetect_command_error_is_reported_for_quality_handling(tmp_path, monkeypatch):
    from app import video

    class Proc:
        returncode = 1

        async def communicate(self):
            return b"", b"ffmpeg check failed"

    async def create(*args, **kwargs):
        return Proc()

    monkeypatch.setattr(video.asyncio, "create_subprocess_exec", create)
    with pytest.raises(RuntimeError, match="ffmpeg check failed"):
        await video.black_segments(tmp_path / "finished.mp4")


@pytest.mark.parametrize("probe_result, error", [
    ('{"streams":[{"codec_type":"audio"}],"format":{"duration":"1.25"}}', None),
    ('{"streams":[{"codec_type":"audio"}],"format":{"duration":"0"}}', "нулевую длительность"),
    ('{"streams":[{"codec_type":"video"}],"format":{"duration":"1.25"}}', "нет аудиопотока"),
    (RuntimeError("ffprobe не смог прочитать файл"), "Не удалось проверить аудиодорожку"),
])
async def test_validate_audio_checks_probe_stream_and_duration(tmp_path, monkeypatch, probe_result, error):
    from app import video

    calls = []

    async def probe(command, timeout=900):
        calls.append(command)
        if isinstance(probe_result, Exception):
            raise probe_result
        return probe_result

    monkeypatch.setattr(video, "run", probe)
    audio = tmp_path / "voice.mp3"
    audio.write_bytes(b"mock file")
    if error:
        with pytest.raises(RuntimeError, match=error):
            await video.validate_audio(audio)
    else:
        await video.validate_audio(audio)
    assert calls == [["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(audio)]]


@pytest.mark.parametrize(("probe_result", "expected_error", "empty_file"), [
    ('{"streams":[{"codec_type":"audio"}],"format":{"duration":"0"}}',
     "нулевую длительность", True),
    ('{"streams":[{"codec_type":"video"}],"format":{"duration":"1.0"}}',
     "нет аудиопотока", False),
    (RuntimeError("Invalid data found"), "Не удалось проверить аудиодорожку", False),
])
async def test_invalid_scene_audio_stops_before_final_render(
        make_services, monkeypatch, tmp_path, probe_result, expected_error, empty_file):
    from app import video

    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("ролик", kind="video")
    scenes = [{"narration": "Первая."}, {"narration": "Вторая."}]
    script = {"title": "Проверка", "description": "Описание", "tags": [], "scenes": scenes}
    s.tasks.update_checkpoint(tid, script=script, voiced=[1, 2], slides=[1, 2], clips={"1": None, "2": None}, music=None)
    root = s.videos.dir_for(tid)
    root.mkdir(parents=True, exist_ok=True)
    (root / "s01.mp3").write_bytes(b"" if empty_file else b"corrupt audio")
    (root / "s02.mp3").write_bytes(b"valid")

    async def probe(command, timeout=900):
        assert command[-1].endswith("s01.mp3")
        if isinstance(probe_result, Exception):
            raise probe_result
        return probe_result

    async def forbidden(*args, **kwargs):
        raise AssertionError("render must not start when narration is invalid")

    async def fake_thumb(*args):
        thumb = tmp_path / "thumb.png"
        thumb.write_bytes(b"thumbnail")
        return thumb

    monkeypatch.setattr(s.videos, "_thumbnail", fake_thumb)
    monkeypatch.setattr(video, "run", probe)
    monkeypatch.setattr(s.videos, "_part", forbidden)
    monkeypatch.setattr(s.videos, "_final", forbidden)
    with pytest.raises(RuntimeError, match=expected_error):
        await s.videos.handle_video(s.tasks.get(tid))


async def test_valid_scene_audio_reaches_final_render(make_services, monkeypatch, tmp_path):
    from app import montage, video

    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("ролик", kind="video")
    scenes = [{"narration": "Первая."}, {"narration": "Вторая."}]
    script = {"title": "Проверка", "description": "Описание", "tags": ["тест"], "scenes": scenes}
    s.tasks.update_checkpoint(tid, script=script, voiced=[1, 2], slides=[1, 2], clips={"1": None, "2": None}, music=None)
    root = s.videos.dir_for(tid)
    root.mkdir(parents=True, exist_ok=True)
    for i in range(1, 3):
        (root / f"s{i:02}.mp3").write_bytes(b"valid mock audio")

    async def probe_or_concat(command, timeout=900):
        if command[0] == "ffprobe":
            return '{"streams":[{"codec_type":"audio"}],"format":{"duration":"1.0"}}'
        Path(command[-1]).write_bytes(b"joined")
        return ""

    async def thumb(*args):
        path = tmp_path / "thumb.png"
        path.write_bytes(b"thumbnail")
        return path

    async def part(_root, i, _scene, _clip):
        path = _root / f"p{i:02}.mp4"
        path.write_bytes(b"part")
        return path

    async def duration(_path):
        return 1.0

    final_calls = []

    async def final(_joined, final_path, _srt, _music, _length):
        final_calls.append(final_path)
        final_path.write_bytes(b"rendered video")

    async def no_black(_path):
        return []

    async def has_audio(_path):
        return {"has_audio": True}

    monkeypatch.setattr(s.videos, "_thumbnail", thumb)
    monkeypatch.setattr(s.videos, "_part", part)
    monkeypatch.setattr(s.videos, "_final", final)
    monkeypatch.setattr(montage, "probe", has_audio)
    monkeypatch.setattr(video, "run", probe_or_concat)
    monkeypatch.setattr(video, "duration_s", duration)
    monkeypatch.setattr(video, "black_segments", no_black)
    result = await s.videos.handle_video(s.tasks.get(tid))
    assert final_calls == [root / "video.mp4"]
    assert (root / "video.mp4").read_bytes() == b"rendered video"
    assert "Ролик готов" in result
