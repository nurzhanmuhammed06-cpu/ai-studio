"""The models' own generators (app/native_media.py): Gemini's voice and pictures, Lyria's music go first when they
are better than KARA's own and work on the free key; refusals rest them and KARA's own way takes over."""
import asyncio
import base64
import json
import subprocess
import wave
from pathlib import Path

import httpx
import pytest

from app import native_media as nm
from app.native_media import NativeError, NativeMedia

from .conftest import OWNER, FakeLLM, spec


def gemini(handler):
    async def h(request: httpx.Request):
        model = request.url.path.split("/")[-1].split(":")[0]
        return handler(model, json.loads(request.content))
    return httpx.AsyncClient(transport=httpx.MockTransport(h))


def zero(model):
    return httpx.Response(429, text='{"error":{"message":"Quota exceeded for metric: generativelanguage.googleapis.com/'
                                    f'generate_content_free_tier_requests, limit: 0, model: {model}"}}}}')


def audio(pcm=b"\x01\x00" * 24000, mime="audio/L16;codec=pcm;rate=24000"):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(pcm).decode()}}]}}]})


async def test_gemini_voice_speaks_and_a_model_off_the_free_tier_rests_a_day(db, tmp_path):
    seen = []

    def h(model, body):
        seen.append(model)
        assert body["generationConfig"]["responseModalities"] == ["AUDIO"]
        return zero(model) if model == nm.TTS_MODELS[0] else audio()
    n = NativeMedia(db, "k", client=gemini(h))
    out = tmp_path / "v.wav"
    assert await n.speech("Привет", out) == nm.TTS_MODELS[1]
    with wave.open(str(out)) as w:  # raw PCM got a WAV header (24 kHz, mono)
        assert w.getframerate() == 24000 and w.getnframes() == 24000
    assert n.resting(nm.TTS_MODELS[0]) and n.status()[nm.TTS_MODELS[0]]["why"].startswith("нет на бесплатном")
    seen.clear()
    await n.speech("Ещё", out)
    assert seen == [nm.TTS_MODELS[1]]  # the resting one is not asked again today


async def test_a_short_burst_limit_is_waited_out(db, tmp_path):
    calls, slept = [], []

    def h(model, body):
        calls.append(model)
        if len(calls) == 1:
            return httpx.Response(429, text='{"error":{"details":[{"retryDelay": "7s"}]}}')
        return audio(nm.wav_bytes(b"\x01\x00" * 24000, 24000), "audio/wav")

    async def sleep(s):
        slept.append(s)
    n = NativeMedia(db, "k", client=gemini(h), sleep=sleep)
    assert await n.speech("x", tmp_path / "a.wav") == nm.TTS_MODELS[0]
    assert slept == [8] and calls == [nm.TTS_MODELS[0]] * 2


@pytest.mark.parametrize("data", [b"", b"not an audio file"])
async def test_native_media_validation_rejects_empty_or_invalid_files(db, tmp_path, data):
    path = tmp_path / "broken.wav"
    path.write_bytes(data)
    n = NativeMedia(db, "k")

    with pytest.raises(NativeError):
        await n._validate_audio(path)


async def test_speech_rejects_silent_audio_instead_of_returning_a_file(db, tmp_path):
    seen = []

    def h(model, _body):
        seen.append(model)
        return audio(b"\x00\x00" * 24000)

    n = NativeMedia(db, "k", client=gemini(h))
    out = tmp_path / "silent.wav"
    with pytest.raises(NativeError, match="амплитуд"):
        await n.speech("Привет", out)

    assert seen == list(nm.TTS_MODELS)
    assert not out.exists()


async def test_pictures_off_the_free_tier_leave_the_work_to_the_gpu(db, tmp_path):
    n = NativeMedia(db, "k", client=gemini(lambda m, b: zero(m)))
    try:
        await n.image("a fox", tmp_path)
        raise AssertionError("no picture expected")
    except NativeError as e:
        assert "бесплатном" in str(e)
    assert all(n.resting(m) for m in nm.IMAGE_MODELS)


async def test_lyria_music_is_collected_into_a_wav_of_the_asked_length(db, tmp_path):
    async def stream(key, prompt, bpm):
        assert key == "k" and "piano" in prompt
        for _ in range(100):
            yield b"\x00\x00" * nm.LYRIA_CH * 4800  # 0.1 s
    n = NativeMedia(db, "k", stream=stream)
    out = tmp_path / "m.wav"
    assert await n.music("calm piano", 5, out) == nm.MUSIC_MODEL
    with wave.open(str(out)) as w:
        assert w.getframerate() == 48000 and w.getnchannels() == 2 and abs(w.getnframes() / 48000 - 5) < 0.2


async def test_music_task_uses_lyria_without_starting_the_gpu(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("writing",))],
                         FakeLLM(responder=lambda m: '{"prompt":"calm lofi, 80 BPM","seconds":12,"title":"Лоуфай"}'))

    async def stream(key, prompt, bpm):
        while True:
            yield b"\x00\x00" * nm.LYRIA_CH * 4800
            await asyncio.sleep(0)
    s.gpu.native = NativeMedia(s.db, "k", stream=stream)
    tid = s.tasks.create("сочини лоуфай", kind="music", chat_id=OWNER)
    text = await s.gpu.handle(s.tasks.get(tid))
    t = s.tasks.get(tid)
    assert "Lyria" in text and "Лоуфай" in text and t["checkpoint"]["audio"].endswith(".mp3")
    assert Path(t["checkpoint"]["audio"]).exists() and not s.workers.active()  # no GPU job


async def test_when_lyria_fails_the_gpu_takes_the_music_and_the_owner_can_name_the_gpu(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing",))],
                         FakeLLM(responder=lambda m: '{"prompt":"lofi","seconds":5,"title":"x"}'))

    async def broken(key, prompt, bpm):
        raise NativeError("Lyria закрыла соединение: quota")
        yield b""
    s.gpu.native = NativeMedia(s.db, "k", stream=broken)
    tid = s.tasks.create("сочини лоуфай", kind="music", chat_id=OWNER)
    assert await s.gpu._native(s.tasks.get(tid), "music", {"prompt": "lofi", "seconds": 5}) is None
    assert s.tasks.get(tid)["checkpoint"]["native_failed"] and s.gpu.native.resting(nm.MUSIC_MODEL)
    s.gpu.native = NativeMedia(s.db, "k2")
    tid = s.tasks.create("сочини на видеокарте через MusicGen", kind="music", chat_id=OWNER)
    assert await s.gpu._native(s.tasks.get(tid), "music", {"prompt": "x"}) is None  # the owner named the GPU


async def test_a_video_keeps_one_voice_when_gemini_stops_midway(make_services, tmp_path, monkeypatch):
    from app import video
    s, _ = make_services([spec("p", "p")])
    vb = s.videos
    own = []

    async def my_speak(text, out, *, sleep=None):
        own.append(text)
        out.write_bytes(b"mp3")
    monkeypatch.setattr(video, "speak", my_speak)  # KARA's own voice, without the network
    vb.tts = my_speak
    answers = iter(["ok", "ok", "fail"])

    class Fake:
        def ready(self):
            return True

        async def speech(self, text, out):
            if next(answers) == "fail":
                raise NativeError("лимит")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=0.2",
                            str(out)], check=True)
            return "gemini-3.8-flash-tts"
    vb.native = Fake()
    real_sleep = asyncio.sleep

    async def no_wait(_s):
        await real_sleep(0)
    monkeypatch.setattr(video.asyncio, "sleep", no_wait)
    tid = s.tasks.create("ролик", kind="video", chat_id=OWNER)
    scenes = [{"narration": f"сцена {i}"} for i in (1, 2, 3)]
    voiced = []
    for i in (1, 2):
        await vb._say(tid, scenes, voiced, i, tmp_path)
        voiced.append(i)
    assert s.tasks.get(tid)["checkpoint"]["voice"] == "gemini" and not own
    assert (tmp_path / "s01.mp3").stat().st_size > 1000  # Gemini's voice, converted to mp3
    await vb._say(tid, scenes, voiced, 3, tmp_path)
    # Gemini stopped at scene 3: scenes 1-2 are re-spoken with KARA's own voice, then 3 — one voice per video
    assert s.tasks.get(tid)["checkpoint"]["voice"] == "own" and own == ["сцена 1", "сцена 2", "сцена 3"]
    await vb._say(tid, scenes, [1, 2, 3], 1, tmp_path)
    assert own[-1] == "сцена 1"  # the video stays on its own voice
