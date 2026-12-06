"""YouTube videos on free tools, without Claude (`/video тема`): 1080p, ready to upload.

Each scene shows REAL video footage (Pixabay stock clips, free key PIXABAY_API_KEY) under the narration, cut
every few seconds between several clips, with its headline on screen; a designed slide (with a slow zoom) is
only the fallback when there is no key or no clip for a scene.

Pipeline, each stage saved in the task checkpoint so a restart, a deferral or a switch to another
model continues where it stopped:
1. script  — a model writes the title, description, tags, the music mood and 8–16 scenes;
2. voice   — each scene's narration is spoken with Microsoft Edge neural voices (edge-tts, free, no key);
3. footage — each scene gets up to 3 stock clips found by its English search words (or a slide);
4. music   — background music under CC0 / CC BY from Openverse (app/assets.py), credited in the description;
5. montage — ffmpeg: 1920×1080 30 fps, voice cleaned and compressed, music ducked under the voice, loudness
   −14 LUFS (YouTube's level), burned-in subtitles plus subtitles.srt, chapters and credits in youtube.txt,
   a thumbnail made from the footage.

The result is a file for the owner to check and upload; KARA does not publish to YouTube itself.
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import math
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

from . import frame_selection_stats, montage, tts_errors
from .frame_selection_stats import record
from .executor import PermanentError
from .screenshot import render_html

MIN_QUALITY = 6
SCENE_PAUSE_S = 3.0
# Dmitry has recently returned NoAudioReceived consistently, so keep him as a last-resort Russian voice.
VOICES = ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural")
VOICES_EN = ("en-US-GuyNeural", "en-US-AriaNeural")
GOOGLE_TTS = "https://translate.google.com/translate_tts"
GOOGLE_CHUNK = 180  # Google's voice speaks at most ~200 characters per request
MAX_SCENES = 20
W, H, FPS = 1920, 1080, 30
SEG_S = 5.0            # a new stock clip every ~5 s inside a scene
CLIPS_PER_SCENE = 3
X264 = ["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p"]
AAC = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
VOICE_AF = "highpass=f=80,acompressor=threshold=-20dB:ratio=3:attack=5:release=120,apad"
NO_SUBS_RE = re.compile(r"без субтитр|без титр|no subtitles", re.I)
TELEGRAM_VIDEO_LIMIT = 49 * 1024 * 1024
log = logging.getLogger(__name__)


class VideoAudioMissingError(Exception):
    pass


FOOTAGE_REVIEW_PROMPT = (
    "Проверь, соответствует ли изображённое в кадре теме конкретной сцены ролика. "
    "Учитывай заголовок, текст озвучки и запрос поиска. Не требуй буквального совпадения: "
    "кадр может быть подходящей иллюстрацией темы. Ставь relevant=false только при явном смысловом "
    "несоответствии; если кадр нейтральный или сомнительный — relevant=true. "
    'Ответь только JSON: {"relevant": true|false, "reason": "короткая причина"}'
)

SCRIPT_PROMPT = (
    "Ты — сценарист популярного YouTube-канала. Напиши сценарий ролика по запросу: длительность — как просят, "
    "иначе 3–5 минут. Сильный хук в первые 10 секунд (вопрос, неожиданный факт, обещание), дальше — факты, "
    "примеры и истории, без воды и повторов, в конце — вывод и призыв подписаться. "
    "Текст озвучки — живой, разговорный, без ремарок и без эмодзи, по-русски (если не просят другой язык). "
    "Ответь ТОЛЬКО JSON: "
    '{"title":"цепляющее название до 70 символов","description":"описание для YouTube, 2–4 предложения",'
    '"tags":["5–10 тегов"],"music":"2–4 английских слова о фоновой музыке (например calm ambient piano)",'
    '"scenes":[{"narration":"текст озвучки сцены, 3–6 предложений",'
    '"headline":"короткий заголовок на экране, до 6 слов","bullets":["0–3 коротких пункта"],'
    '"icon":"один эмодзи для сцены","footage":"2–4 английских слова для поиска видеокадров к сцене, '
    'то, что зритель видит (например: city night traffic)"}]}. Сцен 8–16 (для короткого ролика меньше), первая — хук, последняя — вывод и призыв подписаться.'
)

REVIEW_PROMPT = (
    "Ты главный редактор YouTube-канала с миллионом подписчиков. Оцени сценарий строго, 0–10: хук в первые "
    "10 секунд, польза и конкретные факты (без воды и общих слов), темп и удержание, ясность, концовка с "
    "призывом; видеокадры (footage) должны точно показывать то, о чём говорят. "
    'Ответь ТОЛЬКО JSON: {"score": 0-10, "fixes": ["конкретное исправление", "..."]}'
)
REVIEW_PASS = 8

PALETTES = [("#0f1226", "#7cf3ff", "#c06bff"), ("#12091f", "#ff7ab6", "#ffb86b"),
            ("#071a16", "#5ff2b0", "#3fa7ff"), ("#1a0f08", "#ffcf5a", "#ff6b6b")]


def parse_script(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("модель не вернула JSON")
    data = json.loads(m.group(0))
    scenes = []
    for sc in (data.get("scenes") or [])[:MAX_SCENES]:
        if not isinstance(sc, dict) or not str(sc.get("narration") or "").strip():
            continue
        scenes.append({"narration": str(sc["narration"]).strip()[:1200],
                       "headline": str(sc.get("headline") or "").strip()[:80],
                       "bullets": [str(b)[:90] for b in (sc.get("bullets") or [])[:3]],
                       "icon": str(sc.get("icon") or "")[:4],
                       "footage": str(sc.get("footage") or "").strip()[:80]})
    if len(scenes) < 2:
        raise ValueError("в сценарии меньше двух сцен")
    return {"title": str(data.get("title") or "Ролик")[:100], "description": str(data.get("description") or ""),
            "tags": [str(t)[:40] for t in (data.get("tags") or [])[:15]], "scenes": scenes,
            "music": str(data.get("music") or "").strip()[:80]}


def zoomed(page: str, zoom: float = 1.5) -> str:
    """The slide pages are laid out for 1280×720: zoom them to render sharp at 1920×1080."""
    return page.replace("<head>", f"<head><style>html{{zoom:{zoom}}}</style>", 1)


def fmt_ts(t: float, srt: bool = True) -> str:
    t = max(0.0, t)
    h, m, sec = int(t // 3600), int(t % 3600 // 60), t % 60
    if srt:
        return f"{h:02}:{m:02}:{int(sec):02},{int(round((sec - int(sec)) * 1000)) % 1000:03}"
    return f"{h}:{m:02}:{int(sec):02}" if h else f"{m}:{int(sec):02}"


def caption_chunks(text: str, max_len: int = 84) -> list[str]:
    """Narration → subtitle lines: by sentences, long ones split by words (two lines of ~42 characters)."""
    out = []
    for sent in re.split(r"(?<=[.!?…])\s+", text.strip()):
        cur = ""
        for w in sent.split():
            if cur and len(cur) + 1 + len(w) > max_len:
                out.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            out.append(cur)
    return out


def build_srt(scenes: list[dict[str, Any]], starts: list[float], voices: list[float]) -> str:
    """Subtitles timed by characters inside each scene's voice track (no word timings from Edge TTS needed)."""
    rows, n = [], 1
    for sc, t0, dur in zip(scenes, starts, voices):
        chunks = caption_chunks(sc["narration"])
        total = sum(len(c) for c in chunks) or 1
        t = t0
        for c in chunks:
            d = dur * len(c) / total
            rows.append(f"{n}\n{fmt_ts(t)} --> {fmt_ts(t + d - 0.05)}\n{c}\n")
            t += d
            n += 1
    return "\n".join(rows)


def chapters(scenes: list[dict[str, Any]], starts: list[float]) -> str:
    """YouTube chapters: the first at 0:00, each at least 10 s long; fewer than three — none."""
    marks, last = [], -100.0
    for sc, t in zip(scenes, starts):
        if (not marks or t - last >= 10) and sc.get("headline"):
            marks.append((0.0 if not marks else t, sc["headline"]))
            last = t
    return "\n".join(f"{fmt_ts(t, srt=False)} {h}" for t, h in marks) if len(marks) >= 3 else ""


def slide_html(scene: dict[str, Any], n: int, total: int, title: str, palette_i: int = 0) -> str:
    bg, a1, a2 = PALETTES[palette_i % len(PALETTES)]
    bullets = "".join(f"<li>{html.escape(b)}</li>" for b in scene.get("bullets") or [])
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{margin:0;box-sizing:border-box}}
body{{width:1280px;height:720px;overflow:hidden;font-family:'Segoe UI','DejaVu Sans',Arial,sans-serif;color:#f4f6ff;
background:radial-gradient(circle at 25% 20%,{a1}33,transparent 45%),radial-gradient(circle at 85% 90%,{a2}33,transparent 50%),{bg};}}
.wrap{{position:absolute;inset:70px 90px;display:flex;flex-direction:column;justify-content:center;gap:34px}}
.icon{{font-size:84px;line-height:1}}
h1{{font-size:68px;line-height:1.08;font-weight:800;max-width:1000px;
background:linear-gradient(90deg,{a1},{a2});-webkit-background-clip:text;color:transparent}}
ul{{list-style:none;display:flex;flex-direction:column;gap:16px}}
li{{font-size:34px;padding-left:34px;position:relative;opacity:.92}}
li:before{{content:'';position:absolute;left:0;top:15px;width:14px;height:14px;border-radius:50%;background:{a1}}}
.bar{{position:absolute;left:90px;right:90px;bottom:42px;height:5px;background:#ffffff18;border-radius:3px}}
.bar i{{display:block;height:100%;width:{100 * n // total}%;background:linear-gradient(90deg,{a1},{a2});border-radius:3px}}
.top{{position:absolute;left:90px;right:90px;top:38px;display:flex;justify-content:space-between;font-size:20px;opacity:.55}}
</style></head><body><div class="top"><span>{html.escape(title)}</span><span>{n}/{total}</span></div>
<div class="wrap"><div class="icon">{html.escape(scene.get('icon') or '')}</div>
<h1>{html.escape(scene.get('headline') or '')}</h1><ul>{bullets}</ul></div><div class="bar"><i></i></div></body></html>"""


def thumbnail_html(title: str, icon: str, photo: str = "") -> str:
    """photo: a data: URL of a frame from the video — then the title sits on the real footage."""
    if photo:
        return f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{margin:0}}body{{width:1280px;height:720px;overflow:hidden;font-family:'Segoe UI','DejaVu Sans',Arial,sans-serif;
background:url('{photo}') center/cover}}
.s{{position:absolute;inset:0;background:linear-gradient(90deg,#000d 0%,#0008 55%,#0000 100%)}}
h1{{position:absolute;left:60px;top:50%;transform:translateY(-50%);max-width:820px;font-size:92px;font-weight:900;
line-height:1.02;color:#fff;text-transform:uppercase;text-shadow:0 6px 24px #000c}}
h1 b{{color:#ffd23f}}</style></head><body><div class="s"></div><h1>{_accent(title)}</h1></body></html>"""
    bg, a1, a2 = PALETTES[0]
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{margin:0}}body{{width:1280px;height:720px;overflow:hidden;font-family:'Segoe UI','DejaVu Sans',Arial,sans-serif;
background:radial-gradient(circle at 30% 30%,{a1}55,transparent 50%),radial-gradient(circle at 80% 80%,{a2}66,transparent 55%),{bg};
display:flex;align-items:center;justify-content:center;flex-direction:column;gap:30px;text-align:center}}
.i{{font-size:150px}}h1{{font-size:88px;font-weight:900;color:#fff;max-width:1150px;line-height:1.05;
text-shadow:0 6px 30px #000a}}</style></head><body><div class="i">{html.escape(icon)}</div>
<h1>{html.escape(title)}</h1></body></html>"""


def _accent(title: str) -> str:
    """The thumbnail's title with its longest word in yellow."""
    words = title.split()
    if not words:
        return ""
    k = max(range(len(words)), key=lambda i: len(words[i]))
    return " ".join(f"<b>{html.escape(w)}</b>" if i == k else html.escape(w) for i, w in enumerate(words))


async def run(cmd: list[str], timeout: float = 900) -> str:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        raise RuntimeError(f"{cmd[0]}: таймаут") from None
    if proc.returncode:
        raise RuntimeError(f"{cmd[0]}: {err.decode(errors='replace')[-400:]}")
    return out.decode(errors="replace")


async def duration_s(path: Path) -> float:
    out = await run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], 60)
    return float(out.strip() or 0)


async def validate_audio(path: Path) -> None:
    """Reject narration files that ffprobe cannot read, do not contain audio, or have no duration."""
    try:
        raw = await run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], 60)
        info = json.loads(raw)
        streams = info.get("streams") or []
        has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
        duration = float((info.get("format") or {}).get("duration") or 0)
    except Exception as e:  # noqa: BLE001 — an unreadable narration must stop the render
        raise RuntimeError(f"Не удалось проверить аудиодорожку {path.name}: {e}") from e
    if not has_audio:
        raise RuntimeError(f"В аудиофайле {path.name} нет аудиопотока.")
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(f"Аудиофайл {path.name} пустой или имеет нулевую длительность.")


async def black_segments(path: Path) -> list[dict[str, float]]:
    """Find black sections at least half a second long in the finished video."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.10",
        "-an", "-f", "null", "-", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), 900)
    except TimeoutError:
        proc.kill()
        await proc.communicate()
        raise RuntimeError("ffmpeg blackdetect: таймаут") from None
    if proc.returncode:
        raise RuntimeError(f"ffmpeg blackdetect: {stderr.decode(errors='replace')[-400:]}")
    output = stderr.decode(errors="replace")
    found = []
    for match in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", output):
        start, end, duration = map(float, match.groups())
        if duration >= 0.5:
            found.append({"start": start, "end": end, "duration": duration})
    return found


def _format_tts_error_reason(error: Exception) -> str:
    """Keep useful provider diagnostics while removing common credential forms."""
    reason = str(error).replace("\n", " ").replace("\r", " ")[:240]
    reason = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[скрыто]", reason)
    reason = re.sub(r"(?i)(\b(?:api[_-]?key|token|password|secret)\s*[=:]\s*)[^\s,;&]+",
                    r"\1[скрыто]", reason)
    reason = re.sub(r"([?&][^=&#\s]+=)[^&#\s]+", r"\1[скрыто]", reason)
    return f"{type(error).__name__}: {reason}" if reason else type(error).__name__


def _provider_tts_error_reason(provider: str, error: Exception) -> str:
    reason = _format_tts_error_reason(error)
    error_name = type(error).__name__
    error_text = str(error).lower()
    if error_name == "NoAudioReceived" or "noaudioreceived" in error_text:
        error_type = "no_audio"
    elif error_name == "TTSAudioInvalidError" or "invalid audio" in error_text:
        error_type = "invalid_audio"
    else:
        error_type = "provider_error"
    tts_errors.record(provider, error_type)
    return reason


def get_tts_error_stats() -> dict[str, int]:
    """Return a snapshot of TTS errors grouped by provider."""
    return tts_errors.get_stats()


def get_frame_selection_stats() -> dict[str, int]:
    """Return a snapshot of video-frame selection counts."""
    return frame_selection_stats.get_stats()


def _sanitize_tts_text(text: str) -> str:
    """Keep narration readable while removing markup and characters unsafe for plain-text TTS."""
    text = unicodedata.normalize("NFKC", html.unescape(text))
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(r"</?[A-Za-z][^>]*>", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"(?m)^\s{0,3}>\s?", "", text)
    text = re.sub(r"(?m)^\s*(?:[-+*]|\d+[.)])\s+", "", text)
    text = re.sub(r"[*_~`|]+", " ", text)
    text = text.translate(str.maketrans({
        "…": "...", "—": "-", "–": "-", "―": "-", "−": "-",
        "“": '"', "”": '"', "„": '"', "‘": "'", "’": "'",
        "•": " ", "‣": " ",
    }))
    readable = []
    for char in text:
        category = unicodedata.category(char)
        readable.append(char if char not in "<>&" and (char.isspace() or category[0] in "LMNPZ") else " ")
    return re.sub(r"\s+", " ", "".join(readable)).strip()


async def edge_tts(text: str, out: Path, voices: tuple[str, ...] = VOICES, *, tries: int = 4,
                   backoff_s: float = 5.0, sleep=None) -> None:
    """Speak `text` with Edge TTS. Microsoft rate-limits bursts and answers NoAudioReceived, so each voice is
    retried with an exponential pause before the next voice is tried."""
    try:
        import edge_tts as et
    except ImportError as e:
        raise PermanentError("Не установлен edge-tts (озвучка). Обновите контейнер.") from e
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    errors = []
    for voice in voices:
        for n in range(tries):
            try:
                out.unlink(missing_ok=True)
                await et.Communicate(text, voice).save(str(out))
                if out.exists() and out.stat().st_size > 0:
                    return
                errors.append(f"{voice}: пустой файл")
            except Exception as e:  # noqa: BLE001 — e.g. NoAudioReceived (rate limit): wait and retry
                errors.append(f"{voice}: {_format_tts_error_reason(e)}")
            if n < tries - 1:
                await (sleep or asyncio.sleep)(backoff_s * (2 ** n))
    raise RuntimeError("озвучка не удалась: " + "; ".join(errors))


def is_russian(text: str) -> bool:
    cyr = sum("а" <= c.lower() <= "я" or c.lower() == "ё" for c in text)
    return cyr > 0 and cyr * 2 >= sum(c.isalpha() for c in text)


def tts_chunks(text: str, limit: int = GOOGLE_CHUNK) -> list[str]:
    """Split into pieces Google's voice accepts: whole sentences where possible, else at spaces."""
    words = []
    for w in " ".join(text.split()).split(" "):
        words += [w[i:i + limit] for i in range(0, len(w), limit)] or [""]
    parts, cur = [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > limit:
            parts.append(cur)
            cur = ""
        cur = f"{cur} {w}".strip()
        if cur.endswith((".", "!", "?", "…")) and len(cur) > limit // 2:
            parts.append(cur)
            cur = ""
    parts.append(cur)
    return [p for p in parts if p]


async def google_tts(text: str, out: Path, lang: str = "ru", *, client=None) -> None:
    """Google Translate's voice (no key): the fallback when Edge TTS gives no audio. MP3 pieces are joined
    frame by frame (MP3 frames can simply follow each other)."""
    import httpx
    own = client is None
    client = client or httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    try:
        audio = b""
        for piece in tts_chunks(text):
            r = await client.get(GOOGLE_TTS, params={"ie": "UTF-8", "client": "tw-ob", "tl": lang, "q": piece})
            r.raise_for_status()
            if not r.content or "audio" not in r.headers.get("content-type", "audio"):
                raise RuntimeError("Google TTS: не аудио")
            audio += r.content
    finally:
        if own:
            await client.aclose()
    if not audio:
        raise RuntimeError("Google TTS: пустой ответ")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(audio)


async def speak(text: str, out: Path, *, sleep=None) -> None:
    """KARA's voice: retry Edge TTS with exponential pauses, then use Google TTS if all voices fail."""
    text = _sanitize_tts_text(text)
    if not any(char.isalnum() for char in text):
        text = "Пауза." if is_russian(text) else "Pause."
    ru = is_russian(text)
    try:
        await edge_tts(text, out, VOICES if ru else VOICES_EN, tries=4, backoff_s=10.0, sleep=sleep)
        return
    except PermanentError:
        raise
    except Exception as e:  # noqa: BLE001
        first = _provider_tts_error_reason("edge", e)
        log.warning("Edge TTS failed (%s); switching to Google TTS", first)
    try:
        await google_tts(text, out, "ru" if ru else "en")
    except Exception as e:  # noqa: BLE001
        fallback = _provider_tts_error_reason("google", e)
        log.error("Edge TTS and Google TTS failed (Edge: %s; Google: %s)", first, fallback)
        raise RuntimeError(f"Edge TTS: {first}; запасной голос Google: {fallback}") from e
    log.info("Google TTS supplied narration after Edge TTS failed")


FONT = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                          "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf") if Path(f).exists()), "")


def footage_filter(headline: str, text_file: Path, d: float) -> str:
    """Joined stock clips → fades and the scene's headline as a title card at the top left (the subtitles
    are at the bottom), shown for the first 4.5 s."""
    vf = f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(d - 0.4, 0):.2f}:d=0.4"
    if headline and FONT:
        text_file.write_text(headline, encoding="utf-8")  # a file: no escaping trouble with quotes or colons
        vf += (f",drawtext=fontfile={FONT}:textfile={text_file}:fontcolor=white:fontsize=58:x=90:y=80:"
               "box=1:boxcolor=black@0.55:boxborderw=26:enable='lt(t,4.5)'")
    return vf + ",format=yuv420p"


def clip_paths(clip: dict[str, Any] | None) -> list[str]:
    if not clip:
        return []
    paths = clip.get("paths") or ([clip["path"]] if clip.get("path") else [])
    return [p for p in paths if Path(p).exists()]


class VideoBuilder:
    def __init__(self, manager, tasks, base_dir: Path, *, tts=speak, renderer=render_html, stock_key: str = ""):
        self.stock_key = stock_key  # Pixabay: real footage for each scene
        self.m = manager
        self.tasks = tasks
        self.base = Path(base_dir)
        self.tts = tts
        self.render = renderer
        self.native = None  # NativeMedia: Gemini's voice and Lyria's music go first when they work (services.py)

    @staticmethod
    def _tts_error_reason(provider: str, error: Exception) -> str:
        return _provider_tts_error_reason(provider, error)

    async def _has_audio(self, path: str) -> bool:
        info = await montage.probe(Path(path))
        return bool(info["has_audio"])

    @property
    def handlers(self):
        return {"video": self.handle_video}

    async def _footage(self, scene: dict[str, Any], dest: Path, title: str,
                       task: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Up to CLIPS_PER_SCENE real video clips for the scene (Pixabay), or None: the scene then gets a slide."""
        if not self.stock_key:
            return None
        from . import stock
        checked = 0
        downloaded = 0
        for q in [scene.get("footage"), scene.get("headline")]:
            q = str(q or "").strip()
            if not q or checked >= CLIPS_PER_SCENE:
                continue
            try:
                found = await stock.pixabay_videos(self.stock_key, q, CLIPS_PER_SCENE, max_w=1920)
            except Exception:  # noqa: BLE001 — no clip is not a failure: the slide stays
                continue
            got = []
            for item in found[:CLIPS_PER_SCENE]:
                if checked >= CLIPS_PER_SCENE:
                    break
                path = dest.with_name(f"{dest.stem}_{downloaded}{dest.suffix}") if downloaded else dest
                downloaded += 1
                try:
                    await stock.download(item, path)
                except Exception:  # noqa: BLE001
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        log.warning("could not remove incomplete stock clip (%s)", type(cleanup_error).__name__)
                    continue
                checked += 1
                if task and not await self._footage_relevant(task, scene, q, path):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        log.warning("could not remove irrelevant stock clip (%s)", type(cleanup_error).__name__)
                    continue
                got.append((str(path), item))
            if got:
                return {"path": got[0][0], "paths": [g[0] for g in got], "query": q,
                        "author": got[0][1].get("author", ""), "authors": [g[1].get("author", "") for g in got],
                        "page": got[0][1].get("page", ""), "pages": [g[1].get("page", "") for g in got]}
        return None

    async def _choose_clip(self, scene: dict[str, Any], dest: Path, title: str,
                           task: dict[str, Any] | None = None) -> dict[str, Any] | None:
        clip = await self._footage(scene, dest, title, task=task)
        record(success=bool(clip))
        return clip

    async def _footage_relevant(self, task: dict[str, Any], scene: dict[str, Any], query: str,
                               clip: Path) -> bool:
        """Only reject a clip on an explicit mismatch; frame or model failures keep generation moving."""
        from . import montage

        sample = clip.with_name(f"{clip.stem}.sample.jpg")
        try:
            frame = await montage.frame(clip, 1.0, sample)
            if frame is None:
                log.warning("could not extract stock clip sample frame; keeping clip")
                return True
            image = base64.b64encode(frame.read_bytes()).decode("ascii")
            scene_text = (f"Заголовок: {scene.get('headline') or '—'}\n"
                          f"Озвучка: {str(scene.get('narration') or '')[:800]}\n"
                          f"Запрос стокового поиска: {query}")
            messages = [{"role": "system", "content": FOOTAGE_REVIEW_PROMPT},
                        {"role": "user", "content": [{"type": "text", "text": scene_text},
                                                     {"type": "image_url", "image_url": {
                                                         "url": f"data:image/jpeg;base64,{image}"}}]}]
            raw, _ = await self.m._ask(task, messages, competency="vision", sensitive=False,
                                       allow_claude=False, max_tokens=250, timeout_s=30)
            match = re.search(r"\{.*\}", raw, re.S)
            verdict = json.loads(match.group(0)) if match else {}
            relevant = verdict.get("relevant")
            if not isinstance(relevant, bool):
                raise ValueError("reviewer returned no boolean relevance verdict")
            return relevant
        except Exception as e:  # noqa: BLE001 — checking is a quality aid, not a video-generation dependency
            log.warning("stock frame relevance check failed (%s); keeping clip", type(e).__name__)
            return True
        finally:
            try:
                sample.unlink(missing_ok=True)
            except OSError as e:
                log.warning("could not remove stock sample frame (%s)", type(e).__name__)

    async def _edit(self, task: dict[str, Any], script: dict[str, Any]) -> dict[str, Any]:
        """The editor-in-chief reads the script; a weak one is rewritten once with the remarks."""
        from . import critic
        body = json.dumps(script, ensure_ascii=False)
        try:
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": REVIEW_PROMPT},
                                                         {"role": "user", "content": f"Запрос: {task['request']}\n\n"
                                                                                     f"Сценарий: {body}"}],
                                          competency="writing", sensitive=False, max_tokens=800)
            review = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
            score = int(review["score"])
        except Exception:  # noqa: BLE001 — no reviewer now: the script stays as it is
            return script
        script["review"] = {"score": score, "fixes": [str(f)[:200] for f in review.get("fixes") or []][:8]}
        if score >= REVIEW_PASS or not script["review"]["fixes"]:
            return script
        try:
            raw, _ = await self.m._ask(task, [{"role": "system", "content": SCRIPT_PROMPT},
                                              {"role": "user", "content": f"Запрос: {task['request']}\n\nЧерновик: "
                                               f"{body}\n\nРедактор поставил {score}/10. Перепиши сценарий целиком, "
                                               "исправив: " + "; ".join(script["review"]["fixes"])}],
                                       competency="writing", sensitive=False, allow_claude=False,
                                       max_tokens=4000, min_quality=MIN_QUALITY, timeout_s=120)
            better = parse_script(raw)
        except Exception:  # noqa: BLE001 — the first draft is still a working script
            return script
        better["review"] = {**script["review"], "rewritten": True}
        return better

    def _native_ok(self) -> bool:
        return self.native is not None and self.native.ready() and self.tts is speak

    async def _say(self, tid: int, scenes: list[dict[str, Any]], voiced: list[int], i: int, root: Path) -> None:
        """Scene i's narration into s{i}.mp3. Gemini's voice is better than KARA's own (Edge TTS), so it goes first;
        one video keeps one voice: if Gemini stops answering midway, the scenes already spoken are re-spoken with
        KARA's own voice."""
        cp = (self.tasks.get(tid) or {}).get("checkpoint") or {}
        out = root / f"s{i:02}.mp3"
        text = scenes[i - 1]["narration"]
        if self._native_ok() and cp.get("voice") != "own":
            wav = out.with_suffix(".wav")
            try:
                model = await self.native.speech(text, wav)
                await run(["ffmpeg", "-y", "-i", str(wav), "-b:a", "192k", str(out)], 120)
                wav.unlink(missing_ok=True)
                if cp.get("voice") != "gemini":
                    self.tasks.update_checkpoint(tid, voice="gemini")
                    self.tasks.note(tid, "video_voice", f"голос: Gemini ({model})")
                return
            except PermanentError:
                raise
            except Exception as e:  # noqa: BLE001 — KARA's own voice takes over
                reason = self._tts_error_reason("gemini", e)
                self.tasks.update_checkpoint(tid, voice="own")
                log.warning("Gemini TTS failed for video task %s (%s); switching to Edge TTS", tid, reason)
                self.tasks.note(tid, "video_voice",
                                f"голос Gemini недоступен ({reason}): Edge TTS (при сбое — Google TTS)")
                for j in voiced:  # one voice per video
                    await self.tts(scenes[j - 1]["narration"], root / f"s{j:02}.mp3")
                    await asyncio.sleep(SCENE_PAUSE_S)
        elif voiced and self.tts in (edge_tts, speak):
            await asyncio.sleep(SCENE_PAUSE_S)  # Edge TTS throttles back-to-back requests
        await self.tts(text, out)

    async def _music(self, script: dict[str, Any], root: Path) -> dict[str, Any] | None:
        """Background music: Lyria RealTime writes it for the video's mood (better than a library track, free on
        the Gemini key); else a track under CC0 / CC BY (Openverse); else None (the video has voice only)."""
        from . import assets
        if self._native_ok():
            wav, mp3 = root / "music.wav", root / "music.mp3"
            try:
                await self.native.music(f"{script.get('music') or 'calm background music'}, instrumental, "
                                        "background for a YouTube video", 60, wav)
                await run(["ffmpeg", "-y", "-i", str(wav), "-b:a", "192k", str(mp3)], 120)
                wav.unlink(missing_ok=True)
                return {"path": str(mp3), "credit": "сгенерирована Google Lyria RealTime для этого ролика",
                        "license": "generated"}
            except Exception:  # noqa: BLE001 — the library below
                wav.unlink(missing_ok=True)
        for q in [script.get("music"), "calm background music", "ambient"]:
            if not q:
                continue
            try:
                found = await assets.openverse_audio(q, "music", min_s=60, n=4)
            except Exception:  # noqa: BLE001 — the library is down: no music
                return None
            for item in found:
                path = root / f"music{item['ext']}"
                try:
                    await assets.download(item["url"], path)
                    await duration_s(path)  # a file ffmpeg cannot read is skipped
                except Exception:  # noqa: BLE001
                    path.unlink(missing_ok=True)
                    continue
                return {"path": str(path), "credit": item["credit"], "license": item["license"]}
        return None

    async def _part(self, root: Path, i: int, sc: dict[str, Any], clip: dict[str, Any] | None) -> Path:
        part = root / f"p{i:02}.mp4"
        if part.exists():
            return part
        voice = root / f"s{i:02}.mp3"
        d = await duration_s(voice) + 0.6
        paths = clip_paths(clip)
        if paths:
            k = max(1, min(len(paths), math.ceil(d / SEG_S)))
            seg = d / k
            cmd = ["ffmpeg", "-y"]
            for p in paths[:k]:
                cmd += ["-stream_loop", "-1", "-t", f"{seg + 0.1:.2f}", "-i", p]
            cmd += ["-i", str(voice)]
            chain = "".join(f"[{n}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
                            f"setsar=1,trim=duration={seg:.3f},setpts=PTS-STARTPTS[v{n}];" for n in range(k))
            chain += "".join(f"[v{n}]" for n in range(k)) + f"concat=n={k}:v=1:a=0[cat];"
            chain += f"[cat]{footage_filter(sc.get('headline') or '', root / f'h{i:02}.txt', d)}[v];"
            chain += f"[{k}:a]{VOICE_AF}[a]"
            await run(cmd + ["-filter_complex", chain, "-map", "[v]", "-map", "[a]", "-t", f"{d:.2f}",
                             *X264, *AAC, str(part)])
        else:
            n = max(1, int(d * FPS))
            vf = (f"scale={W}:{H},zoompan=z='1+0.05*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:"
                  f"s={W}x{H}:fps={FPS},fade=t=in:st=0:d=0.4,fade=t=out:st={max(d - 0.4, 0):.2f}:d=0.4,"
                  "format=yuv420p")
            await run(["ffmpeg", "-y", "-loop", "1", "-framerate", str(FPS), "-i", str(root / f"s{i:02}.png"),
                       "-i", str(voice), "-t", f"{d:.2f}", "-vf", vf, "-af", VOICE_AF, *X264, "-tune", "stillimage",
                       *AAC, str(part)])
        return part

    async def _thumbnail(self, root: Path, script: dict[str, Any], clips: dict[str, Any]) -> Path:
        import base64
        thumb = root / "thumbnail.png"
        if thumb.exists():
            return thumb
        photo = ""
        first = next((clip_paths(clips.get(str(n))) for n in range(1, len(script["scenes"]) + 1)
                      if clip_paths(clips.get(str(n)))), [])
        if first:
            frame = root / "thumb_frame.jpg"
            try:
                await run(["ffmpeg", "-y", "-ss", "1", "-i", first[0], "-frames:v", "1", "-vf",
                           "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720", "-q:v", "3",
                           str(frame)], 120)
                photo = "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()
            except Exception:  # noqa: BLE001 — the designed thumbnail instead
                photo = ""
        await self.render(thumbnail_html(script["title"], script["scenes"][0].get("icon") or "🎬", photo), thumb)
        return thumb

    def dir_for(self, tid: int) -> Path:
        return self.base / str(tid)

    async def handle_video(self, task: dict[str, Any]) -> str:
        if not shutil.which("ffmpeg"):
            raise PermanentError("На сервере нет ffmpeg — обновите контейнер.")
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        root = self.dir_for(tid)
        root.mkdir(parents=True, exist_ok=True)

        script = cp.get("script")
        if not script:
            raw, _ = await self.m._ask(task, [{"role": "system", "content": SCRIPT_PROMPT},
                                              {"role": "user", "content": task["request"]}],
                                       competency="writing", sensitive=False, allow_claude=False,
                                       max_tokens=4000, min_quality=MIN_QUALITY, timeout_s=120)
            try:
                script = parse_script(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise RuntimeError(f"не удалось разобрать сценарий: {e}") from e  # retried
            script = await self._edit(task, script)
            self.tasks.update_checkpoint(tid, script=script, voiced=[], slides=[])
            self.tasks.note(tid, "video_script", f"{script['title']}: {len(script['scenes'])} сцен")

        scenes, total = script["scenes"], len(script["scenes"])
        voiced, slides = list(cp.get("voiced") or []), list(cp.get("slides") or [])
        palette = tid % len(PALETTES)
        for i, sc in enumerate(scenes, 1):
            if i not in voiced:
                await self._say(tid, scenes, voiced, i, root)
                voiced.append(i)
                self.tasks.update_checkpoint(tid, voiced=voiced)
            if i not in slides:
                if not await self.render(zoomed(slide_html(sc, i, total, script["title"], palette)),
                                         root / f"s{i:02}.png", width=W, height=H):
                    raise PermanentError("Не удалось нарисовать слайды: в контейнере нет браузера (INSTALL_BROWSER=1).")
                slides.append(i)
                self.tasks.update_checkpoint(tid, slides=slides)
            clips = dict(cp.get("clips") or {})
            if str(i) not in clips:
                clips[str(i)] = await self._choose_clip(sc, root / f"c{i:02}.mp4", script["title"], task=task)
                cp = self.tasks.update_checkpoint(tid, clips=clips)
            self.tasks.note(tid, "video_scene", f"сцена {i}/{total}: "
                            + ("видеокадры «" + clips[str(i)]["query"] + "»" if clips[str(i)] else "слайд"))

        clips = cp.get("clips") or {}
        thumb = await self._thumbnail(root, script, clips)
        if "music" not in cp:
            cp = self.tasks.update_checkpoint(tid, music=await self._music(script, root))
        music = cp.get("music")
        for i in range(1, total + 1):
            await validate_audio(root / f"s{i:02}.mp3")
        parts = [await self._part(root, i, scenes[i - 1], clips.get(str(i))) for i in range(1, total + 1)]
        listing = root / "parts.txt"
        listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        joined = root / "joined.mp4"
        await run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
        starts, t = [], 0.0
        for p in parts:
            starts.append(t)
            t += await duration_s(p)
        voices = [await duration_s(root / f"s{i:02}.mp3") for i in range(1, total + 1)]
        srt = root / "subtitles.srt"
        srt.write_text(build_srt(scenes, starts, voices), encoding="utf-8")
        final = root / "video.mp4"
        burn = not NO_SUBS_RE.search(task.get("request") or "")
        await self._final(joined, final, srt if burn else None, Path(music["path"]) if music else None, t)
        if not await self._has_audio(str(final)):
            raise VideoAudioMissingError(f"Rendered video {final} содержит только видеодорожку")
        length = await duration_s(final)
        black_warning = ""
        try:
            black = await black_segments(final)
            self.tasks.update_checkpoint(tid, black_segments=black)
            if black:
                spans = ", ".join(f"{fmt_ts(item['start'], srt=False)}–{fmt_ts(item['end'], srt=False)}"
                                   for item in black)
                black_warning = f"⚠️ Найдены чёрные участки (от 0,5 с): {spans}"
        except Exception as e:  # noqa: BLE001 — quality checks must not discard a completed render
            reason = str(e).replace("\n", " ").replace("\r", " ")[:240]
            self.tasks.update_checkpoint(tid, black_segments=[], black_check_error=reason)
            black_warning = "⚠️ Не удалось проверить видео на чёрные участки"
        used = [c for c in clips.values() if c]
        chap = chapters(scenes, starts)
        credits = []
        if music:
            credits.append(f"Музыка: {music['credit']}")
        if used:
            authors = sorted({a for c in used for a in (c.get("authors") or [c.get("author", "")]) if a})
            credits.append("Видео: Pixabay — " + ", ".join(authors))
        (root / "youtube.txt").write_text(
            f"{script['title']}\n\n{script['description']}\n\n" + (f"{chap}\n\n" if chap else "")
            + ("\n".join(credits) + "\n\n" if credits else "") + f"{', '.join(script['tags'])}\n", encoding="utf-8")
        self.tasks.update_checkpoint(tid, video=str(final), screenshot=str(thumb) if thumb.exists() else None)
        size_mb = final.stat().st_size / 1024 / 1024
        note = "" if final.stat().st_size <= TELEGRAM_VIDEO_LIMIT else \
            f"\n⚠️ Видео {size_mb:.0f} МБ — больше лимита Telegram, лежит на сервере: {final}"
        how = (f"видеокадры в {len(used)} из {total} сцен (Pixabay, авторы: "
               + ", ".join(sorted({c["author"] for c in used if c.get("author")}))[:200] + ")" if used else
               "слайды (видеокадров нет: " + ("добавьте PIXABAY_API_KEY — /setenv PIXABAY_API_KEY …" if not self.stock_key
                                               else "по сценам ничего не нашлось") + ")")
        from .projects import make_zip
        pack = root / "upload"
        pack.mkdir(exist_ok=True)
        for f in (thumb, srt, root / "youtube.txt"):  # the video itself comes separately (it is big)
            if f.exists():
                shutil.copyfile(f, pack / f.name)
        self.tasks.update_checkpoint(tid, zip=str(make_zip(pack, root / "youtube-upload.zip")))
        rv = script.get("review") or {}
        extra = ([f"сценарий: редактор {rv['score']}/10" + (" → переписан по замечаниям" if rv.get("rewritten") else "")]
                 if rv else []) + ["1080p 30 к/с", "громкость −14 LUFS (как требует YouTube)",
                 "субтитры вшиты + файл subtitles.srt" if burn else "субтитры — файлом subtitles.srt",
                 f"музыка: {music['credit']}" if music else "без музыки (библиотека не ответила)"]
        if chap:
            extra.append("главы для YouTube — в описании")
        quality_note = black_warning or "проверка чёрных участков: не найдены"
        return (f"🎬 Ролик готов: «{script['title']}» · {int(length // 60)}:{int(length % 60):02} · "
                f"{total} сцен · {size_mb:.1f} МБ · {how}\n" + " · ".join(extra) +
                f"\n\nОписание для YouTube:\n{script['description']}\n\n" + (f"{chap}\n\n" if chap else "")
                + f"Теги: {', '.join(script['tags'])}\n\nВ архиве: обложка, субтитры, описание с главами и авторами "
                "(для CC BY авторов нужно указать — уже в описании). Загружаете на YouTube вы сами."
                + f"\n\n{quality_note}" + note)

    async def _final(self, joined: Path, final: Path, srt: Path | None, music: Path | None, length: float) -> None:
        """One last pass: music ducked under the voice, loudness −14 LUFS, subtitles burned in."""
        cmd = ["ffmpeg", "-y", "-filter_threads", "1", "-filter_complex_threads", "1", "-i", str(joined)]
        if music:
            cmd += ["-stream_loop", "-1", "-i", str(music)]
            fade = max(length - 3, 0)
            af = ("[0:a]asplit=2[vo][sc];[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume=0.35,"
                  f"afade=t=in:d=2,afade=t=out:st={fade:.2f}:d=3[m];"
                  "[m][sc]sidechaincompress=threshold=0.02:ratio=8:attack=30:release=500[duck];"
                  "[vo][duck]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[a]")
        else:
            af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11[a]"
        if srt:
            style = ("FontName=DejaVu Sans,FontSize=12,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                     "BorderStyle=1,Outline=1.6,Shadow=0,MarginV=34")
            path = str(srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
            af += f";[0:v]subtitles='{path}':force_style='{style}'[v]"
            maps, vcodec = ["-map", "[v]"], [*X264, "-threads", "1"]
        else:
            maps, vcodec = ["-map", "0:v"], ["-c:v", "copy"]
        await run(cmd + ["-filter_complex", af, *maps, "-map", "[a]", "-t", f"{length:.2f}", *vcodec, *AAC,
                         "-movflags", "+faststart", str(final)], 3600)
