"""The models' own generators (the owner, 05.12.2026: «если возможности KARA по генерации видео, аудио,
изображений, музыки и звуков хуже, чем у модели, пусть модель использует свои методы»).

What is better than KARA's own pipeline and free on the owner's Gemini key (checked on A1, 05.12.2026, Free Tier):

  voice  — Gemini TTS (gemini-3.8-flash-tts): a natural voice, better than Edge TTS / Google Translate's voice.
           Works free.
  music  — Lyria RealTime (lyria-realtime-exp, a websocket stream, 48 kHz stereo): better than MusicGen on the
           Kaggle GPU (no GPU boot, no non-commercial licence) and fits a video's mood better than a library track.
           Works free.
  image  — Gemini image models (gemini-3.1-flash-image …): better than SDXL on the GPU, but the free tier gives
           them 0 requests now. They are tried first anyway and rest for a day after «limit: 0», so they start
           working by themselves the day Google opens them.
  video  — Veo is not on the key: KARA's own video (stock footage + voice, or the GPU) stays.
  sounds — no free model makes sound effects: KARA's own (Openverse library, WebAudio in games) stays.

Every generator here rests after a refusal (a day for «limit: 0», a few minutes for a burst limit) and the caller
falls back to KARA's own way; nothing here is paid (the key is Free Tier: Google refuses, never bills).
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import re
import time
import wave
from pathlib import Path
from typing import Any, AsyncIterator, Callable

GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
LYRIA_WS = ("wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateMusic?key={}")
TTS_MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-2.5-flash-preview-tts")
IMAGE_MODELS = ("gemini-3.1-flash-image", "gemini-3.1-flash-lite-image", "gemini-2.5-flash-image")
MUSIC_MODEL = "lyria-realtime-exp"
VOICE = "Kore"
LYRIA_RATE, LYRIA_CH = 48000, 2
MAX_MUSIC_S = 180
REST_ZERO_S = 24 * 3600   # «limit: 0»: not on this tier, look again tomorrow
REST_BURST_S = 15 * 60    # a burst/day limit
REST_ERROR_S = 120
# the order of what is better, shown in the «Лимиты» / «Модели» notes and the HANDOFF
RANKING = {
    "voice": ["Gemini TTS", "Edge TTS", "голос Google Translate"],
    "music": ["Lyria RealTime", "MusicGen на видеокарте", "библиотека Openverse"],
    "image": ["Gemini (картинки)", "SDXL на видеокарте"],
    "video": ["своё у KARA: видеокадры + голос / видеокарта (Veo на ключе нет)"],
    "sounds": ["своё у KARA: библиотека Openverse, WebAudio в играх (бесплатной модели нет)"],
}
# the owner asked for KARA's own tool by name: then it is not replaced
OWN_TOOL_RE = re.compile(r"sdxl|stable diffusion|musicgen|видеокарт|kaggle|gpu", re.I)


class NativeError(RuntimeError):
    pass


def wav_bytes(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def as_wav(data: bytes, mime: str) -> bytes:
    """Gemini TTS answers audio/wav (3.8) or raw PCM «audio/L16;codec=pcm;rate=24000» (2.5)."""
    if data[:4] == b"RIFF":
        return data
    m = re.search(r"rate=(\d+)", mime or "")
    return wav_bytes(data, int(m.group(1)) if m else 24000)


async def lyria_stream(key: str, prompt: str, bpm: int | None) -> AsyncIterator[bytes]:
    """Lyria RealTime over a websocket: PCM chunks (48 kHz, stereo, 16 bit) as they are generated."""
    import aiohttp
    async with aiohttp.ClientSession() as ses:
        async with ses.ws_connect(LYRIA_WS.format(key), timeout=30, max_msg_size=0) as ws:
            await ws.send_json({"setup": {"model": f"models/{MUSIC_MODEL}"}})
            await ws.receive(timeout=30)  # setupComplete
            await ws.send_json({"clientContent": {"weightedPrompts": [{"text": prompt[:500], "weight": 1.0}]}})
            if bpm:
                await ws.send_json({"musicGenerationConfig": {"bpm": max(60, min(200, int(bpm)))}})
            await ws.send_json({"playbackControl": "PLAY"})
            while True:
                msg = await ws.receive(timeout=60)
                if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    raise NativeError(f"Lyria закрыла соединение: {msg.data} {msg.extra or ''}"[:300])
                d = json.loads(msg.data)
                for ch in (d.get("serverContent") or {}).get("audioChunks") or []:
                    yield base64.b64decode(ch["data"])


class NativeMedia:
    def __init__(self, db, key: str, *, client=None, stream: Callable | None = None, sleep=None):
        self.db, self.key = db, key or ""
        self._client = client
        self._stream = stream or lyria_stream
        self._sleep = sleep or asyncio.sleep

    def ready(self) -> bool:
        return bool(self.key)

    # ---- rests --------------------------------------------------------------------------------------------
    def resting(self, model: str, now: float | None = None) -> bool:
        return float(self.db.get_setting(f"native_rest:{model}") or 0) > (now or time.time())

    def _rest(self, model: str, seconds: float, why: str) -> None:
        self.db.set_setting(f"native_rest:{model}", time.time() + seconds)
        self.db.set_setting(f"native_why:{model}", why[:300])

    async def _validate_audio(self, path: Path) -> None:
        """Reject missing, undecodable, silent, or zero-duration audio files."""
        try:
            if not path.is_file() or path.stat().st_size == 0:
                raise NativeError(f"аудиофайл {path.name} отсутствует или пуст")

            async def run(*cmd: str) -> tuple[str, str]:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                try:
                    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
                except TimeoutError:
                    proc.kill()
                    await proc.communicate()
                    raise NativeError(f"{cmd[0]}: таймаут проверки аудио") from None
                if proc.returncode:
                    detail = stderr.decode(errors="replace").strip()[-200:]
                    raise NativeError(f"{cmd[0]}: аудио не читается{': ' + detail if detail else ''}")
                return stdout.decode(errors="replace"), stderr.decode(errors="replace")

            raw, _ = await run("ffprobe", "-v", "error", "-show_entries",
                               "stream=codec_type,duration:format=duration", "-of", "json", str(path))
            info = json.loads(raw)
            streams = info.get("streams") or []
            audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
            if not audio_streams:
                raise NativeError(f"в аудиофайле {path.name} нет звукового потока")
            duration = audio_streams[0].get("duration") or (info.get("format") or {}).get("duration")
            duration = float(duration or 0)
            if not math.isfinite(duration) or duration <= 0:
                raise NativeError(f"аудиофайл {path.name} имеет нулевую длительность")

            _, stderr = await run("ffmpeg", "-hide_banner", "-nostats", "-xerror", "-i", str(path),
                                  "-map", "0:a:0", "-af", "astats=metadata=1:reset=0", "-f", "null", "-")
            levels = re.findall(r"Peak level dB:\s*(-?inf|[-+]?(?:\d+(?:\.\d*)?|\.\d+))", stderr, re.I)
            if not levels or not any(math.isfinite(float(level)) for level in levels):
                raise NativeError(f"аудиофайл {path.name} не содержит звука (нулевая амплитуда)")
        except NativeError:
            raise
        except (OSError, TypeError, ValueError) as e:
            raise NativeError(f"не удалось проверить аудиофайл {path.name}: {type(e).__name__}") from e

    def status(self) -> dict[str, Any]:
        now = time.time()
        out = {}
        for m in (*TTS_MODELS, *IMAGE_MODELS, MUSIC_MODEL):
            until = float(self.db.get_setting(f"native_rest:{m}") or 0)
            out[m] = {"resting_until": until if until > now else None,
                      "why": self.db.get_setting(f"native_why:{m}") if until > now else None}
        return out

    # ---- Gemini generateContent ----------------------------------------------------------------------------
    async def _post(self, model: str, body: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
        import httpx
        own = self._client is None
        client = self._client or httpx.AsyncClient(timeout=timeout)
        try:
            r = await client.post(GEMINI.format(model), params={"key": self.key}, json=body)
        finally:
            if own:
                await client.aclose()
        if r.status_code == 200:
            return r.json()
        text = r.text
        if r.status_code == 429:
            if "limit: 0" in text:
                self._rest(model, REST_ZERO_S, "нет на бесплатном тарифе (limit: 0)")
                raise NativeError(f"{model}: нет на бесплатном тарифе")
            m = re.search(r'"retryDelay":\s*"(\d+)', text)
            raise _Burst(model, int(m.group(1)) if m else 0)
        self._rest(model, REST_ZERO_S if r.status_code in (400, 403, 404) else REST_ERROR_S,
                   f"HTTP {r.status_code}")
        raise NativeError(f"{model}: HTTP {r.status_code} {text[:200]}")

    async def _try(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        """A burst limit with a short «retryDelay» is waited out (twice at most), a longer one rests the model."""
        for n in range(3):
            try:
                return await self._post(model, body)
            except _Burst as b:
                if n == 2 or not b.delay or b.delay > 60:
                    self._rest(model, REST_BURST_S, "лимит запросов")
                    raise NativeError(f"{model}: лимит запросов") from None
                await self._sleep(b.delay + 1)
        raise NativeError(model)

    async def speech(self, text: str, out: Path, voice: str = VOICE) -> str:
        """Speak `text` into a WAV file with the first Gemini TTS model that is not resting; the model's id."""
        errors = []
        for model in TTS_MODELS:
            if self.resting(model):
                continue
            try:
                d = await self._try(model, {
                    "contents": [{"parts": [{"text": text}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}})
                part = d["candidates"][0]["content"]["parts"][0]["inlineData"]
                data = base64.b64decode(part["data"])
                if len(data) < 1000:
                    raise NativeError(f"{model}: пустой звук")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(as_wav(data, part.get("mimeType", "")))
                try:
                    await self._validate_audio(out)
                except NativeError as e:
                    try:
                        out.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        raise NativeError(f"{e}; не удалось удалить файл {out.name}") from cleanup_error
                    raise
                return model
            except NativeError as e:
                errors.append(str(e))
            except (KeyError, IndexError, ValueError) as e:
                self._rest(model, REST_ERROR_S, "непонятный ответ")
                errors.append(f"{model}: непонятный ответ ({type(e).__name__})")
        raise NativeError("; ".join(errors) or "все голоса Gemini отдыхают")

    async def image(self, prompt: str, out_dir: Path, count: int = 1) -> tuple[list[Path], str]:
        """Pictures from the first Gemini image model that is not resting: the files and the model's id."""
        errors = []
        for model in IMAGE_MODELS:
            if self.resting(model):
                continue
            files: list[Path] = []
            try:
                for k in range(max(1, min(4, count))):
                    d = await self._try(model, {"contents": [{"parts": [{"text": prompt}]}],
                                                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}})
                    for p in d["candidates"][0]["content"]["parts"]:
                        if "inlineData" in p:
                            ext = ".jpg" if "jpeg" in p["inlineData"].get("mimeType", "") else ".png"
                            f = out_dir / f"image_{len(files) + 1}{ext}"
                            out_dir.mkdir(parents=True, exist_ok=True)
                            f.write_bytes(base64.b64decode(p["inlineData"]["data"]))
                            files.append(f)
                            break
                if files:
                    return files, model
                errors.append(f"{model}: без картинки")
            except NativeError as e:
                if files:
                    return files, model
                errors.append(str(e))
            except (KeyError, IndexError, ValueError) as e:
                errors.append(f"{model}: непонятный ответ ({type(e).__name__})")
        raise NativeError("; ".join(errors) or "картинки Gemini отдыхают")

    async def music(self, prompt: str, seconds: float, out: Path, bpm: int | None = None) -> str:
        """`seconds` of music from Lyria RealTime into a WAV file (generated in real time: 60 s take ~60 s)."""
        if self.resting(MUSIC_MODEL):
            raise NativeError("Lyria отдыхает")
        need = int(max(5, min(MAX_MUSIC_S, seconds)) * LYRIA_RATE * LYRIA_CH * 2)
        pcm = bytearray()

        async def collect():
            async for chunk in self._stream(self.key, prompt, bpm):
                pcm.extend(chunk)
                if len(pcm) >= need:
                    return
        try:
            await asyncio.wait_for(collect(), timeout=seconds * 3 + 60)
        except Exception as e:  # noqa: BLE001 — a refusal, a closed socket, a timeout
            if len(pcm) < need // 2:
                why = str(e) or type(e).__name__
                self._rest(MUSIC_MODEL, REST_ZERO_S if "quota" in why.lower() or "limit" in why.lower()
                           else REST_ERROR_S, why)
                raise NativeError(f"Lyria: {why[:200]}") from e
        if len(pcm) < need // 2:
            self._rest(MUSIC_MODEL, REST_ERROR_S, "мало звука")
            raise NativeError("Lyria: мало звука")
        out.parent.mkdir(parents=True, exist_ok=True)
        frame = LYRIA_CH * 2
        out.write_bytes(wav_bytes(bytes(pcm[:len(pcm) // frame * frame]), LYRIA_RATE, LYRIA_CH))
        return MUSIC_MODEL


class _Burst(Exception):
    def __init__(self, model: str, delay: int):
        super().__init__(model)
        self.delay = delay
