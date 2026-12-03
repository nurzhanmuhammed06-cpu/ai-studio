"""AI video editor (/edit): the owner's own footage → a finished, polished video.

Stages (each saved in the checkpoint, so a restart, a deferral or a switch of model continues where it was):
1. ingest   — clips the owner sent to the editing bin (Telegram) or links (Google Drive, direct links);
2. analyse  — per clip: speech with word timings (Groq Whisper, or Whisper on the Kaggle GPU), pauses, scene
              changes, and a contact sheet of frames that a vision model describes (shots, quality, where the
              subject is — for vertical framing);
3. plan     — the strongest available model (Antigravity first) acts as the editor and writes an edit decision
              list: the best moments in a strong order, hook first, pauses cut (jump cuts), zooms for rhythm,
              b-roll, transitions, titles, word-timed captions, music with ducking, colour grade, thumbnail;
4. render   — app/montage.py does exactly that with ffmpeg;
5. review   — a vision model watches frames of the result, automatic checks look for black frames, silence and
              loudness; weak cuts go back to the editor for one more version (up to MAX_ROUNDS);
6. deliver  — the video (a ≤50 MB copy for Telegram), thumbnail, subtitles, the EDL and YouTube texts.
/recut ID правка — a new version from the same analysis with the owner's notes.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
from pathlib import Path
from typing import Any

from . import critic, montage as mt
from .executor import PermanentError
from .stock import MEME_RE, NO_STOCK_RE

MAX_ROUNDS = 2              # renders per edit: the first cut + one fix after review
PASS_SCORE = 7
MAX_SOURCE_S = 90 * 60      # total footage
MAX_DOWNLOAD = 2 * 1024 ** 3
TELEGRAM_LIMIT = 49 * 1024 * 1024
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".3gp"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus"}

DESCRIBE_PROMPT = (
    "Ты помощник видеомонтажёра. На картинке — кадры одного клипа с подписями времени (секунды). Опиши, что "
    "в клипе, по планам. Ответь ТОЛЬКО JSON: "
    '{"summary":"о чём клип","shots":[{"from":0,"to":5.5,"desc":"что в кадре","quality":8,'
    '"issues":"тряска/темно/размыто/пусто или пусто"}],"subject_x":0.5,"subject_y":0.45}'
    " — subject_x/y: где обычно главный объект или лицо (0 — левый/верхний край, 1 — правый/нижний).")

PLAN_PROMPT = (
    "Ты — топовый видеомонтажёр YouTube и Shorts/Reels. Смонтируй ролик из материала владельца по его задаче. "
    "Правила хорошего монтажа: первые 2–3 секунды — самый сильный крючок; убирай паузы, оговорки, повторы, "
    "слова-паразиты и скучное (tighten:true даёт jump-cut по паузам); держи ритм — смена плана или зум каждые "
    "3–7 с (zoom punch/slow_in на важных словах); не режь посреди фразы; плохие кадры (трясёт, темно, размыто) "
    "не бери или закрывай b-roll; b-roll и фото — иллюстрации к словам; титры коротко; финал — вывод и призыв. "
    "Формат: 9:16 для Shorts/Reels/TikTok, 16:9 для YouTube, 1:1 или 4:5 для ленты — по задаче (по умолчанию "
    "16:9; если весь материал вертикальный — 9:16). Для горизонтального клипа в вертикальном ролике: fit "
    "\"crop\" и focus_x на объекте, если объект один, иначе fit \"blur\".\n"
    "Сегменты — куски клипов по порядку в ролике: clip (id), in/out (секунды исходника), speed 0.5–2, "
    "zoom none|punch|slow_in|slow_out, fit crop|blur|fit, focus_x/focus_y 0–1, transition (переход В этот "
    "сегмент: cut|fade|fadeblack|dissolve|slideleft|slideright|slideup|wipeleft|smoothleft|circleopen|zoomin), "
    "trans_dur 0.2–1, tighten, mute (без звука исходника), stabilize (тряска), denoise (шумная картинка), "
    "color (своя цветокоррекция). Фото (id p…) — тоже сегмент: in 0, out — сколько секунд показывать. "
    "Переходы кроме cut — редко, на смене темы; внутри речи — cut.\n"
    "Ответь ТОЛЬКО JSON: "
    '{"title":"название ролика","summary":"что и почему ты сделал, 2–3 предложения","format":"16:9",'
    '"color":"none|natural|vivid|warm|cool|cinematic|moody|bw|retro",'
    '"segments":[{"clip":"c1","in":0,"out":5,"zoom":"none","transition":"cut","tighten":true}],'
    '"broll":[{"clip":"c2","in":3,"out":6,"segment":2,"offset":0.5}],'
    '"titles":[{"text":"коротко","sub":"","style":"title|lower_third|big","segment":0,"offset":0.3,"dur":2.5}],'
    '"captions":{"style":"bold|clean|none","position":"bottom|middle","highlight":"#FFD400"},'
    '"music":{"source":"m1|generate|none","prompt":"для generate: жанр, настроение по-английски",'
    '"volume":0.2,"duck":true},'
    '"thumbnail":{"clip":"c1","t":3.2,"text":"2–4 слова для обложки"},'
    '"youtube":{"title":"до 70 символов","description":"2–4 предложения","tags":["…"]}}')

SCOUT_PROMPT = (
    "Ты ищешь кадры для монтажа ролика в интернете. По задаче владельца и его материалу реши, что украсит "
    "ролик: стоковые видео и фото (Pixabay) как b-roll к словам и как фон, {memes}. Запросы — по-английски, 1–3 "
    "слова, конкретно и визуально (\"city night traffic\", \"typing keyboard closeup\"). Не больше {n} стоковых "
    "запросов; если материала владельца хватает и стоки не нужны — пустой список. Ответь ТОЛЬКО JSON: "
    '{{"stock":[{{"query":"…","type":"video|photo","why":"к какому месту ролика"}}],'
    '"memes":[{{"query":"…","why":"после какой фразы"}}]}}')
SCOUT_MEMES = ("мемы/реакции (GIPHY: \"facepalm\", \"mind blown\", \"surprised cat\") — коротко, 1–2 с, в смешных "
               "местах, не больше 4")
SCOUT_NO_MEMES = "мемы не нужны (memes — пустой список)"

REVISE_NOTE = ("\n\nЭТО НОВАЯ ВЕРСИЯ. Вот прошлый план монтажа и замечания к нему — исправь их все, остальное "
               "сохрани, если оно хорошее. Ответь полным новым JSON того же вида.")

REVIEW_PROMPT = (
    "Ты строгий шеф-редактор видео. На картинке — кадры готового ролика с подписями времени. Оцени монтаж по "
    "задаче владельца: крючок в начале, ритм, кадрирование (не обрезаны ли головы и важное), читаемость "
    "субтитров и титров (не перекрывают ли друг друга и лица), цвет, нет ли чёрных/пустых/смазанных кадров, "
    "уместность b-roll. Ответь ТОЛЬКО JSON: "
    '{"score":8,"verdict":"коротко","fixes":["конкретно что поменять в плане монтажа"]}')

THUMB_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;width:{w}px;height:{h}px;overflow:hidden;font-family:'Noto Sans','DejaVu Sans',sans-serif}}
.bg{{position:absolute;inset:0;background:url(data:image/jpeg;base64,{img}) center/cover;filter:saturate(1.25) contrast(1.08)}}
.sh{{position:absolute;inset:0;background:linear-gradient({dir},rgba(0,0,0,.75),rgba(0,0,0,0) 62%)}}
.t{{position:absolute;{pos};color:#fff;font-weight:900;font-size:{fs}px;line-height:1.02;letter-spacing:-.02em;
 text-transform:uppercase;text-shadow:0 6px 0 #000,0 0 40px rgba(0,0,0,.6);-webkit-text-stroke:3px #000}}
.t span{{color:#FFD400}}
</style></head><body><div class="bg"></div><div class="sh"></div><div class="t">{text}</div></body></html>"""


def _json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    return json.loads(m.group(0))


def _num(v: Any, default: float, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    return min(hi, max(lo, x))


def drive_url(url: str) -> str:
    """A Google Drive share link → a direct download (confirm=t skips the virus-scan page for big files)."""
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:export=download&)?id=)([\w-]{20,})", url)
    return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t" if m else url


def normalize_edl(raw: dict[str, Any], media: dict[str, dict[str, Any]], analysis: dict[str, Any]) -> dict[str, Any]:
    """Make the model's plan safe and exact: real clips, times inside them, cuts out of the middle of words,
    pauses turned into jump cuts, known transitions/grades, sane counts."""
    fmt = raw.get("format") if raw.get("format") in mt.FORMATS else "16:9"
    W, H = mt.FORMATS[fmt]
    words = {k: (analysis.get(k) or {}).get("words") or [] for k in media}
    quiet = {k: (analysis.get(k) or {}).get("silences") or [] for k in media}
    segs: list[dict[str, Any]] = []
    for s in (raw.get("segments") or [])[:150]:
        if not isinstance(s, dict) or s.get("clip") not in media or media[s["clip"]]["kind"] == "audio":
            continue
        m = media[s["clip"]]
        a = analysis.get(s["clip"]) or {}
        if m["kind"] == "image":
            a_in, a_out = 0.0, _num(s.get("out"), 3.0, 1.0, 10.0)
        else:
            dur = float(m["info"]["duration"])
            a_in = _num(s.get("in"), 0, 0, max(0.0, dur - 0.3))
            a_out = _num(s.get("out"), dur, a_in + 0.3, dur)
            a_in, a_out = mt.snap(a_in, words[s["clip"]], "in"), min(dur, mt.snap(a_out, words[s["clip"]], "out"))
            if a_out - a_in < 0.3:
                continue
        src_ar = (m["info"].get("width") or 16) / (m["info"].get("height") or 9)
        default_fit = "crop" if abs(src_ar - W / H) < 0.35 else ("blur" if H > W else "crop")
        seg = {"clip": s["clip"], "in": round(a_in, 3), "out": round(a_out, 3),
               "speed": _num(s.get("speed"), 1.0, 0.5, 2.0),
               "zoom": s.get("zoom") if s.get("zoom") in ("none", "punch", "slow_in", "slow_out") else
               ("slow_in" if m["kind"] == "image" else "none"),
               "fit": s.get("fit") if s.get("fit") in ("crop", "blur", "fit") else default_fit,
               "focus_x": _num(s.get("focus_x"), a.get("subject_x", 0.5), 0, 1),
               "focus_y": _num(s.get("focus_y"), a.get("subject_y", 0.45), 0, 1),
               "transition": s.get("transition") if s.get("transition") in mt.TRANSITIONS else "cut",
               "trans_dur": _num(s.get("trans_dur"), 0.5, 0.2, 1.0),
               "mute": bool(s.get("mute")) or (bool(m.get("source")) and s.get("mute") is not False),
               "stabilize": bool(s.get("stabilize")), "denoise": bool(s.get("denoise"))}
        if s.get("color") in mt.GRADES:
            seg["color"] = s["color"]
        if s.get("tighten") and m["kind"] == "video":
            segs += mt.tighten(seg, quiet[s["clip"]])
        else:
            segs.append(seg)
    if not segs:
        raise ValueError("в плане нет ни одного годного сегмента")
    segs = segs[:200]
    segs[0]["transition"] = "cut"
    n = len(segs)
    broll = []
    for b in (raw.get("broll") or [])[:20]:
        if not isinstance(b, dict) or b.get("clip") not in media or media[b["clip"]]["kind"] == "audio":
            continue
        k = int(_num(b.get("segment"), 0, 0, n - 1))
        m = media[b["clip"]]
        if m["kind"] == "image":
            b_in, b_out = 0.0, _num(b.get("out"), 2.5, 1.0, 6.0)
        else:
            dur = float(m["info"]["duration"])
            b_in = _num(b.get("in"), 0, 0, max(0.0, dur - 0.5))
            b_out = _num(b.get("out"), b_in + 3, b_in + 0.5, min(dur, b_in + 8))
        broll.append({"clip": b["clip"], "in": round(b_in, 3), "out": round(b_out, 3), "segment": k,
                      "offset": _num(b.get("offset"), 0, 0, 30), "focus_x": _num(b.get("focus_x"), 0.5, 0, 1)})
    titles = []
    for t in (raw.get("titles") or [])[:10]:
        if isinstance(t, dict) and str(t.get("text") or "").strip():
            titles.append({"text": str(t["text"]).strip()[:60], "sub": str(t.get("sub") or "").strip()[:80],
                           "style": t.get("style") if t.get("style") in ("title", "lower_third", "big") else "title",
                           "segment": int(_num(t.get("segment"), 0, 0, n - 1)), "offset": _num(t.get("offset"), 0.3, 0, 30),
                           "dur": _num(t.get("dur"), 2.5, 1.2, 6)})
    cap = raw.get("captions") if isinstance(raw.get("captions"), dict) else {}
    has_words = any(words[k] for k in words)
    captions = {"style": cap.get("style") if cap.get("style") in ("bold", "clean", "none") else ("bold" if H > W else "clean"),
                "position": cap.get("position") if cap.get("position") in ("bottom", "middle") else "bottom",
                "highlight": cap.get("highlight") if re.fullmatch(r"#[0-9a-fA-F]{6}", str(cap.get("highlight") or "")) else "#FFD400"}
    if not has_words:
        captions["style"] = "none"
    mus = raw.get("music") if isinstance(raw.get("music"), dict) else {}
    src = mus.get("source")
    if src not in media or media[src]["kind"] != "audio":
        src = "generate" if src == "generate" and str(mus.get("prompt") or "").strip() else "none"
    music = {"source": src, "prompt": str(mus.get("prompt") or "")[:300], "volume": _num(mus.get("volume"), 0.2, 0.03, 1.0),
             "duck": mus.get("duck", True) is not False}
    th = raw.get("thumbnail") if isinstance(raw.get("thumbnail"), dict) else {}
    vids = [k for k, m in media.items() if m["kind"] == "video"]
    t_clip = th.get("clip") if th.get("clip") in vids else (vids[0] if vids else None)
    thumb = {"clip": t_clip, "t": _num(th.get("t"), 1.0, 0, float(media[t_clip]["info"]["duration"]) - 0.1) if t_clip else 0,
             "text": str(th.get("text") or raw.get("title") or "")[:40]}
    yt = raw.get("youtube") if isinstance(raw.get("youtube"), dict) else {}
    return {"title": str(raw.get("title") or "Ролик")[:100], "summary": str(raw.get("summary") or "")[:600],
            "format": fmt, "color": raw.get("color") if raw.get("color") in mt.GRADES else "natural",
            "segments": segs, "broll": broll, "titles": titles, "captions": captions, "music": music,
            "thumbnail": thumb, "youtube": {"title": str(yt.get("title") or raw.get("title") or "")[:100],
                                            "description": str(yt.get("description") or "")[:3000],
                                            "tags": [str(x)[:40] for x in (yt.get("tags") or [])][:15]}}


def phrases(words: list[dict[str, Any]], gap: float = 0.6) -> list[str]:
    """Transcript as timed phrases for the editor: '[12.3–15.8] text'."""
    out, cur = [], []
    for w in words + [None]:  # type: ignore[list-item]
        if cur and (w is None or w["start"] - cur[-1]["end"] > gap or len(cur) >= 18):
            out.append(f"[{cur[0]['start']:.1f}–{cur[-1]['end']:.1f}] " + " ".join(x["word"].strip() for x in cur))
            cur = []
        if w is not None:
            cur.append(w)
    return out


async def transcribe_groq(audio: Path, key: str, offset: float = 0.0) -> list[dict[str, Any]]:
    import httpx
    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post("https://api.groq.com/openai/v1/audio/transcriptions",
                         headers={"Authorization": f"Bearer {key}"},
                         files={"file": (audio.name, audio.read_bytes(), "audio/mpeg")},
                         data={"model": "whisper-large-v3-turbo", "response_format": "verbose_json",
                               "timestamp_granularities[]": "word"})
    if r.status_code != 200:
        raise RuntimeError(f"Groq Whisper {r.status_code}: {r.text[:200]}")
    return [{"word": str(w.get("word") or "").strip(), "start": round(float(w["start"]) + offset, 3),
             "end": round(float(w["end"]) + offset, 3)} for w in r.json().get("words") or [] if "start" in w]


def bin_files(db, chat_id: int) -> list[str]:
    """The editing bin: files the owner sent without a task yet; /edit takes them all."""
    return [p for p in (db.get_setting(f"edit_bin:{chat_id}", []) or []) if Path(p).exists()]


def bin_add(db, chat_id: int, path: str) -> int:
    files = bin_files(db, chat_id) + [path]
    db.set_setting(f"edit_bin:{chat_id}", files[-30:])
    return len(files[-30:])


def bin_clear(db, chat_id: int) -> None:
    db.set_setting(f"edit_bin:{chat_id}", [])


class VideoEditor:
    def __init__(self, manager, tasks, settings, base: Path, gpu=None, renderer=None, transcriber=None,
                 stock_api=None):
        from . import stock
        from .screenshot import render_html
        self.m, self.tasks, self.s, self.base = manager, tasks, settings, Path(base)
        self.stock = stock_api or stock  # tests pass a fake with the same functions
        self.gpu, self.render_html = gpu, renderer or render_html
        self.transcriber = transcriber  # tests; otherwise Groq, then the Kaggle GPU
        self.notify = None

    def handlers(self):
        return {"edit": self.handle}

    async def _progress(self, task: dict[str, Any], text: str, shot: str | None = None) -> None:
        self.tasks.note(task["id"], "edit", text[:200])
        if self.notify and task.get("chat_id"):
            await self.notify({"id": task["id"], "chat_id": task["chat_id"], "progress": text, "screenshot": shot,
                               "kind": "edit", "status": "running", "checkpoint": {}})

    # --- 1. ingest -------------------------------------------------------------------------------------------
    async def _download(self, url: str, dest_dir: Path, n: int) -> Path:
        import httpx
        from .web_agent import is_internal
        if is_internal(url):
            raise PermanentError("внутренние адреса открывать нельзя")
        real = drive_url(url)
        dest_dir.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=600), follow_redirects=True) as c:
            async with c.stream("GET", real) as r:
                if r.status_code != 200:
                    raise PermanentError(f"не скачалось ({r.status_code}): {url[:120]}")
                ctype = r.headers.get("content-type", "")
                if "text/html" in ctype:
                    raise PermanentError(f"по ссылке страница, а не файл (откройте доступ «всем, у кого есть "
                                         f"ссылка»): {url[:120]}")
                name = re.findall(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', r.headers.get("content-disposition", ""))
                ext = Path(name[0]).suffix.lower() if name else (Path(real.split("?")[0]).suffix.lower() or ".mp4")
                path = dest_dir / f"link{n}{ext if len(ext) <= 5 else '.mp4'}"
                size = 0
                with open(path, "wb") as f:
                    async for chunk in r.aiter_bytes(1 << 20):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise PermanentError("файл по ссылке больше 2 ГБ")
                        f.write(chunk)
        return path

    async def _ingest(self, task: dict[str, Any], root: Path) -> dict[str, dict[str, Any]]:
        cp = task.get("checkpoint") or {}
        paths = [Path(p) for p in cp.get("files") or [] if Path(p).exists()]
        for i, url in enumerate(re.findall(r"https?://\S+", task["request"])[:10]):
            paths.append(await self._download(url.rstrip(").,"), root / "src", i + 1))
        if not paths:
            raise PermanentError("Нет материала. Пришлите боту видео (можно несколько, они попадут в монтажную "
                                 "корзину), затем /edit что сделать. Большие файлы — ссылкой на Google Drive "
                                 "(доступ «всем, у кого есть ссылка») прямо в тексте /edit.")
        media: dict[str, dict[str, Any]] = {}
        counters = {"video": 0, "image": 0, "audio": 0}
        total = 0.0
        for p in paths:
            ext = p.suffix.lower()
            try:
                info = await mt.probe(p)
            except mt.FFmpegError:
                continue
            if ext in IMAGE_EXT or (info["has_video"] and info["duration"] < 0.5 and not info["has_audio"]):
                kind = "image"
            elif info["has_video"] and ext not in AUDIO_EXT:
                kind = "video"
                total += info["duration"]
            elif info["has_audio"]:
                kind = "audio"
            else:
                continue
            counters[kind] += 1
            mid = {"video": "c", "image": "p", "audio": "m"}[kind] + str(counters[kind])
            media[mid] = {"kind": kind, "path": str(p), "name": p.name, "info": info}
        if not any(m["kind"] in ("video", "image") for m in media.values()):
            raise PermanentError("Среди присланного нет видео или фото, из которых можно смонтировать ролик.")
        if total > MAX_SOURCE_S:
            raise PermanentError(f"Материала {total / 60:.0f} мин — больше {MAX_SOURCE_S // 60} мин за раз.")
        return media

    # --- 2. analyse ------------------------------------------------------------------------------------------
    async def _words(self, task: dict[str, Any], mid: str, m: dict[str, Any], root: Path) -> list[dict[str, Any]]:
        if self.transcriber:
            return await self.transcriber(Path(m["path"]))
        audio = root / "an" / f"{mid}.mp3"
        audio.parent.mkdir(parents=True, exist_ok=True)
        dur = float(m["info"]["duration"])
        if self.s.groq_api_key:
            words: list[dict[str, Any]] = []
            chunk = 20 * 60
            try:
                for k, start in enumerate(range(0, int(dur) + 1, chunk)):
                    part = audio.with_name(f"{mid}-{k}.mp3")
                    await mt.ffmpeg(["-ss", str(start), "-t", str(chunk), "-i", m["path"], "-vn", "-ac", "1",
                                     "-ar", "16000", "-b:a", "48k", str(part)])
                    words += await transcribe_groq(part, self.s.groq_api_key, float(start))
                return words
            except (RuntimeError, OSError, mt.FFmpegError) as e:
                self.tasks.note(task["id"], "edit", f"Groq Whisper не сработал: {str(e)[:150]}")
        if self.gpu is not None and self.gpu.k is not None and self.gpu.k.configured():
            job = await self.gpu._job(task, {"op": "subs", "inputs": [Path(m["path"]).name], "words": True},
                                      f"gpu-words:{task['id']}:{mid}", [Path(m["path"])])
            wf = self.gpu.hub.job_dir(job["id"]) / "words.json"
            if job["status"] == "done" and wf.exists():
                return json.loads(wf.read_text(encoding="utf-8"))
        return []

    async def _describe(self, task: dict[str, Any], mid: str, m: dict[str, Any], cuts: list[float],
                        root: Path) -> dict[str, Any]:
        dur = float(m["info"]["duration"])
        n = int(min(16, max(6, dur / 4)))
        times = sorted({round(dur * (i + 0.5) / n, 1) for i in range(n)} | {round(c + 0.3, 1) for c in cuts[:8]})[:20]
        d = root / "an" / mid
        d.mkdir(parents=True, exist_ok=True)
        items = []
        for t in times:
            f = await mt.frame(Path(m["path"]), t, d / f"{t:07.1f}.jpg", 360)
            if f:
                items.append((f, f"{t:.1f}s"))
        sheet = mt.contact_sheet(items, d / "sheet.jpg")
        if sheet is None:
            return {}
        img = base64.b64encode(sheet.read_bytes()).decode()
        msgs = [{"role": "system", "content": DESCRIBE_PROMPT},
                {"role": "user", "content": [{"type": "text", "text": f"Клип {mid}, длина {dur:.1f} с."},
                                             {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}]
        try:
            raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=1500)
            v = _json(raw)
        except Exception:  # noqa: BLE001 — no vision model now: the editor works from speech and numbers
            return {}
        return {"summary": str(v.get("summary") or "")[:400], "shots": (v.get("shots") or [])[:30],
                "subject_x": _num(v.get("subject_x"), 0.5, 0, 1), "subject_y": _num(v.get("subject_y"), 0.45, 0, 1)}

    async def _analyze(self, task: dict[str, Any], media: dict[str, dict[str, Any]], root: Path) -> dict[str, Any]:
        tid = task["id"]
        an = dict((self.tasks.get(tid) or task).get("checkpoint", {}).get("analysis") or {})
        for mid, m in media.items():
            if mid in an or m["kind"] == "audio":
                continue
            if m["kind"] == "image":
                an[mid] = {}
                continue
            await self._progress(task, f"🎞 #{tid} · изучаю {m['name']} ({m['info']['duration']:.0f} с): речь, паузы, кадры")
            a: dict[str, Any] = {}
            p = Path(m["path"])
            if m["info"]["has_audio"]:
                a["silences"] = await mt.silences(p)
                a["words"] = await self._words(task, mid, m, root)
            cuts = await mt.scene_cuts(p)
            a["scenes"] = cuts
            a.update(await self._describe(task, mid, m, cuts, root))
            an[mid] = a
            self.tasks.update_checkpoint(tid, analysis=an)  # a deferral (GPU) or restart keeps finished clips
        return an

    def _inventory(self, media: dict[str, dict[str, Any]], an: dict[str, Any]) -> str:
        parts = []
        budget = 60_000 // max(1, sum(1 for m in media.values() if m["kind"] == "video"))
        for mid, m in media.items():
            i, a = m["info"], an.get(mid) or {}
            if m["kind"] == "audio":
                parts.append(f"## {mid}: аудио «{m['name']}», {i['duration']:.0f} с (можно как музыку)")
                continue
            src = m.get("source")
            label = ""
            if src and src["site"] == "GIPHY":
                label = f" — МЕМ из GIPHY по запросу «{src['query']}» ({src.get('why') or ''}): короткая вставка 1–2 с"
            elif src:
                label = f" — СТОК Pixabay по запросу «{src['query']}» ({src.get('why') or ''}): как b-roll, без звука"
            if m["kind"] == "image":
                parts.append(f"## {mid}: фото «{m['name']}» {i.get('width')}×{i.get('height')}{label}")
                continue
            lines = [f"## {mid}: видео «{m['name']}», {i['duration']:.1f} с, {i.get('width')}×{i.get('height')}, "
                     f"{'со звуком' if i['has_audio'] else 'без звука'}{label}"]
            if a.get("summary"):
                lines.append(f"О чём: {a['summary']}")
            for sh in a.get("shots") or []:
                lines.append(f"- план {sh.get('from')}–{sh.get('to')} с: {sh.get('desc')} (качество {sh.get('quality')}"
                             + (f", {sh['issues']}" if sh.get("issues") else "") + ")")
            if a.get("words"):
                text = "\n".join(phrases(a["words"]))
                lines.append("Речь (время в секундах исходника):\n" + text[:budget])
            elif i["has_audio"]:
                lines.append("Речь: не распознана (паузы: "
                             + ", ".join(f"{s:.1f}–{e:.1f}" for s, e in (a.get("silences") or [])[:30]) + ")")
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    # --- 2b. footage from the internet ----------------------------------------------------------------------
    async def _scout(self, task: dict[str, Any], media: dict[str, dict[str, Any]], an: dict[str, Any],
                     root: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Stock b-roll (Pixabay) and, when the owner asks for them, memes (GIPHY): queries from the editor's
        reading of the footage, then downloaded into the project like the owner's own clips."""
        req = task["request"]
        has_stock = bool(self.s.pixabay_api_key) and not NO_STOCK_RE.search(req)
        want_memes = bool(MEME_RE.search(req))
        notes: list[str] = []
        if want_memes and not self.s.giphy_api_key:
            notes.append("мемы не добавлены: нет GIPHY_API_KEY")
        has_memes = want_memes and bool(self.s.giphy_api_key)
        if not has_stock and not has_memes:
            return media, notes
        own_s = sum(float(m["info"]["duration"]) for m in media.values() if m["kind"] == "video")
        n = 6 if own_s > 120 else 4
        system = SCOUT_PROMPT.format(memes=SCOUT_MEMES if has_memes else SCOUT_NO_MEMES, n=n if has_stock else 0)
        user = f"Задача владельца: {req}\n\nМатериал:\n{self._inventory(media, an)[:20_000]}"
        try:
            raw, _ = await self.m._ask(task, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                       competency="writing", sensitive=False, max_tokens=1200)
            plan = _json(raw)
        except Exception as e:  # noqa: BLE001 — no stock is not a reason to fail the edit
            return media, notes + [f"поиск кадров в интернете не удался: {str(e)[:100]}"]
        found: list[dict[str, Any]] = []
        errors = 0
        for q in (plan.get("stock") or [])[:n] if has_stock else []:
            if not isinstance(q, dict) or not str(q.get("query") or "").strip():
                continue
            try:
                fn = self.stock.pixabay_photos if q.get("type") == "photo" else self.stock.pixabay_videos
                hits = await fn(self.s.pixabay_api_key, str(q["query"]), 2)
            except Exception:  # noqa: BLE001
                errors += 1
                continue
            found += [{**h, "why": str(q.get("why") or "")[:120]} for h in hits]
        for q in (plan.get("memes") or [])[:4] if has_memes else []:
            if not isinstance(q, dict) or not str(q.get("query") or "").strip():
                continue
            try:
                hits = await self.stock.giphy(self.s.giphy_api_key, str(q["query"]), 1)
            except Exception:  # noqa: BLE001
                errors += 1
                continue
            found += [{**h, "why": str(q.get("why") or "")[:120]} for h in hits]
        if errors:
            notes.append(f"поиск в интернете: {errors} запрос(ов) не ответили")
        media = dict(media)
        counters = {k: sum(1 for x in media if x.startswith(k)) for k in ("c", "p")}
        got = 0
        for k, item in enumerate(found[:14]):
            dest = root / "web" / f"{item['site'].lower()}{k + 1}{item['ext'] if len(item['ext']) <= 5 else '.mp4'}"
            try:
                await self.stock.download(item, dest)
                info = await mt.probe(dest)
            except Exception:  # noqa: BLE001
                continue
            kind = "image" if item["type"] == "photo" else "video"
            if kind == "video" and not info["has_video"]:
                continue
            pre = "p" if kind == "image" else "c"
            counters[pre] += 1
            src = {x: item.get(x) for x in ("site", "page", "title", "author", "query", "why")}
            media[f"{pre}{counters[pre]}"] = {"kind": kind, "path": str(dest), "name": dest.name, "info": info,
                                              "source": src}
            got += 1
        if got:
            await self._progress(task, f"🎞 #{task['id']} · нашёл в интернете {got} кадров"
                                       + (" (включая мемы)" if any(f["site"] == "GIPHY" for f in found) else ""))
        return media, notes

    # --- 3. plan ---------------------------------------------------------------------------------------------
    async def _plan(self, task: dict[str, Any], media, an, prev: dict[str, Any] | None = None,
                    fixes: list[str] | None = None) -> dict[str, Any]:
        user = f"Задача владельца: {task['request']}\n\nМатериал:\n{self._inventory(media, an)}"
        system = PLAN_PROMPT
        if prev is not None:
            system += REVISE_NOTE
            user += (f"\n\nПрошлый план:\n{json.dumps(prev, ensure_ascii=False)[:30_000]}\n\nЗамечания:\n"
                     + "\n".join(f"- {f}" for f in fixes or []))
        last = None
        for _ in range(2):
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": system},
                                                         {"role": "user", "content": user}],
                                          competency="reasoning", sensitive=False, max_tokens=8000, heavy=True)
            try:
                return normalize_edl(_json(raw), media, an)
            except (ValueError, json.JSONDecodeError) as e:
                last = e
                user += f"\n\nПрошлый ответ не годится ({e}). Ответь строго JSON по схеме."
        raise RuntimeError(f"план монтажа не по формату: {last}")

    # --- 4. render -------------------------------------------------------------------------------------------
    async def _music(self, task: dict[str, Any], edl: dict[str, Any], media, total: float) -> dict[str, Any] | None:
        mus = edl["music"]
        if mus["source"] in media:
            return {**mus, "path": media[mus["source"]]["path"]}
        if mus["source"] == "generate" and self.gpu is not None and self.gpu.k is not None and self.gpu.k.configured():
            job = await self.gpu._job(task, {"op": "music", "prompt": mus["prompt"],
                                             "seconds": int(min(30, max(8, total)))},
                                      f"gpu-music:{task['id']}:{abs(hash(mus['prompt'])) % 10 ** 8}", [])
            f = self.gpu.hub.job_dir(job["id"]) / "music.wav"
            if job["status"] == "done" and f.exists():
                return {**mus, "path": str(f)}
        return None

    async def _render(self, task: dict[str, Any], media, an, edl: dict[str, Any], rnd: int, root: Path) -> dict[str, Any]:
        tid = task["id"]
        size = mt.FORMATS[edl["format"]]
        d = root / f"r{rnd}"
        d.mkdir(parents=True, exist_ok=True)
        segs = edl["segments"]
        parts = []
        for i, seg in enumerate(segs):
            out = d / f"seg{i:03d}.mp4"
            if not out.exists():
                if i % 5 == 0:
                    self.tasks.note(tid, "edit", f"рендер сегментов {i + 1}/{len(segs)}")
                m = media[seg["clip"]]
                tmp = out.with_suffix(".tmp.mp4")
                await mt.render_segment(Path(m["path"]), m["info"], seg, size, edl["color"], tmp,
                                        still_s=mt.seg_duration(seg) if m["kind"] == "image" else 0)
                tmp.rename(out)
            parts.append(out)
        main = d / "main.mp4"
        total = await mt.join(parts, segs, main) if not main.exists() else mt.timeline(segs)[2]
        starts, _, _ = mt.timeline(segs)
        overlays = []
        for k, b in enumerate(edl["broll"]):
            at = starts[b["segment"]] + b["offset"]
            if at >= total - 0.3:
                continue
            m = media[b["clip"]]
            bseg = {"clip": b["clip"], "in": b["in"], "out": min(b["out"], b["in"] + total - at), "fit": "crop",
                    "focus_x": b["focus_x"], "zoom": "slow_in", "voice_clean": False}
            f = d / f"broll{k}.mp4"
            if not f.exists():
                await mt.render_segment(Path(m["path"]), m["info"], bseg, size, edl["color"], f, audio=False,
                                        still_s=mt.seg_duration(bseg) if m["kind"] == "image" else 0)
            overlays.append({"kind": "video", "path": f, "at": at, "dur": mt.seg_duration(bseg)})
        for k, t in enumerate(edl["titles"]):
            at = starts[t["segment"]] + t["offset"]
            if at >= total - 0.5:
                continue
            png = d / f"title{k}.png"
            if not png.exists():
                got = await self.render_html(mt.title_html(t["text"], t["sub"], t["style"], size), png,
                                             width=size[0], height=size[1], transparent=True)
                if got is None:
                    continue
            overlays.append({"kind": "image", "path": png, "at": at, "dur": min(t["dur"], total - at)})
        overlays.sort(key=lambda o: 0 if o["kind"] == "video" else 1)  # titles above b-roll
        words = mt.output_words(segs, {k: (an.get(k) or {}).get("words") or [] for k in media})
        captions = None
        if edl["captions"]["style"] != "none" and words:
            captions = d / "captions.ass"
            captions.write_text(mt.captions_ass(words, size, edl["captions"]), encoding="utf-8")
        (d / "captions.srt").write_text(mt.srt(words), encoding="utf-8")
        music = await self._music(task, edl, media, total)
        final = d / "final.mp4"
        if not final.exists():
            await self._progress(task, f"🎞 #{tid} · свожу ролик: {len(segs)} склеек, {len(overlays)} вставок, "
                                       f"{'субтитры, ' if captions else ''}{'музыка, ' if music else ''}{total:.0f} с")
            tmp = d / "final.tmp.mp4"
            await mt.finish(main, tmp, size, total, overlays=overlays, captions=captions, music=music)
            tmp.rename(final)
        return {"final": str(final), "total": total, "dir": str(d), "music": bool(music), "captions": bool(captions)}

    # --- 5. review -------------------------------------------------------------------------------------------
    async def _review(self, task: dict[str, Any], edl: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
        final, total, d = Path(r["final"]), float(r["total"]), Path(r["dir"])
        hard = []
        info = await mt.probe(final)
        if abs(info["duration"] - total) > 1.5:
            hard.append(f"длина ролика {info['duration']:.1f} с вместо {total:.1f} с")
        for a, b in await mt.black_spans(final):
            hard.append(f"чёрный экран {a:.1f}–{b:.1f} с — убери или закрой")
        lufs = await mt.loudness(final)
        if lufs is not None and lufs < -30:
            hard.append("почти нет звука — проверь, что выбраны куски с речью и не стоит mute")
        n = int(min(12, max(6, total / 5)))
        items = []
        for i in range(n):
            t = total * (i + 0.5) / n
            f = await mt.frame(final, t, d / f"qa{i:02d}.jpg", 400)
            if f:
                items.append((f, f"{t:.1f}s"))
        sheet = mt.contact_sheet(items, d / "qa.jpg", cols=4, cell_w=300 if edl["format"] == "9:16" else 400)
        verdict = {"score": 8, "verdict": "автоматические проверки", "fixes": []}
        if sheet is not None:
            img = base64.b64encode(sheet.read_bytes()).decode()
            text = (f"Задача: {task['request']}\nФормат {edl['format']}, {total:.0f} с, склеек {len(edl['segments'])}. "
                    f"План монтажа: {edl['summary']}")
            msgs = [{"role": "system", "content": REVIEW_PROMPT},
                    {"role": "user", "content": [{"type": "text", "text": text},
                                                 {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}]
            try:
                raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=1200)
                v = _json(raw)
                verdict = {"score": int(_num(v.get("score"), 7, 0, 10)), "verdict": str(v.get("verdict") or "")[:400],
                           "fixes": [str(x)[:300] for x in (v.get("fixes") or [])][:10]}
            except Exception:  # noqa: BLE001
                pass
        if hard:
            verdict["score"] = min(verdict["score"], 5)
            verdict["fixes"] = hard + verdict["fixes"]
        verdict["sheet"] = str(sheet) if sheet else None
        verdict["lufs"] = lufs
        return verdict

    # --- 6. deliver ------------------------------------------------------------------------------------------
    async def _thumbnail(self, edl: dict[str, Any], media, d: Path) -> Path | None:
        th = edl["thumbnail"]
        if not th.get("clip"):
            return None
        W, H = (1280, 720) if edl["format"] != "9:16" else (1080, 1920)
        f = await mt.frame(Path(media[th["clip"]]["path"]), th["t"], d / "thumb-frame.jpg", 1600)
        if f is None:
            return None
        import html as h
        words = h.escape(th["text"].strip()).split()
        text = " ".join(words[:-1] + [f"<span>{words[-1]}</span>"]) if words else ""
        page = THUMB_HTML.format(w=W, h=H, img=base64.b64encode(f.read_bytes()).decode(), text=text,
                                 fs=int(min(W, H) * 0.16), dir="0deg" if H > W else "90deg",
                                 pos=f"left:{int(W * 0.05)}px;right:{int(W * 0.05)}px;bottom:{int(H * 0.08)}px"
                                 if H > W else f"left:{int(W * 0.05)}px;top:{int(H * 0.08)}px;width:{int(W * 0.55)}px")
        return await self.render_html(page, d / "thumbnail.png", width=W, height=H)

    async def _deliver(self, task: dict[str, Any], edl, media, r, review, rounds: int) -> str:
        tid = task["id"]
        d, final = Path(r["dir"]), Path(r["final"])
        out = self.base / f"{tid}-edit"
        out.mkdir(parents=True, exist_ok=True)
        video = final
        if final.stat().st_size > TELEGRAM_LIMIT:
            video = d / "telegram.mp4"
            if not video.exists():
                await mt.shrink(final, video, TELEGRAM_LIMIT - 2 * 1024 * 1024, float(r["total"]))
        thumb = await self._thumbnail(edl, media, d)
        (out / "edl.json").write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
        shutil.copyfile(d / "captions.srt", out / "subtitles.srt")
        yt = edl["youtube"]
        (out / "youtube.txt").write_text(f"{yt['title']}\n\n{yt['description']}\n\n{', '.join(yt['tags'])}\n",
                                         encoding="utf-8")
        if thumb:
            shutil.copyfile(thumb, out / thumb.name)
        used = {s["clip"] for s in edl["segments"]} | {b["clip"] for b in edl["broll"]}
        from .stock import credits
        cred = credits(media, used)
        if cred:
            (out / "credits.txt").write_text(cred + "\n", encoding="utf-8")
        keep = self.base / f"{tid}-final.mp4"
        shutil.copyfile(final, keep)
        from .projects import make_zip
        z = make_zip(out, self.base / f"{tid}-edit.zip")
        self.tasks.update_checkpoint(tid, video=str(video), zip=str(z), screenshot=str(thumb) if thumb else None,
                                     final=str(keep))
        mb = final.stat().st_size / 1024 / 1024
        lines = [f"🎬 «{edl['title']}» смонтирован: {edl['format']}, {r['total']:.0f} с, склеек {len(edl['segments'])}"
                 + (f", b-roll {len(edl['broll'])}" if edl["broll"] else "") + (f", титров {len(edl['titles'])}" if edl["titles"] else "")
                 + (", субтитры" if r["captions"] else "") + (", музыка" if r["music"] else "") + f", цвет {edl['color']}.",
                 edl["summary"],
                 f"Проверка шеф-редактора: {review['score']}/10 — {review['verdict']} (версий: {rounds})."]
        if review.get("lufs") is not None:
            lines.append(f"Громкость {review['lufs']:.1f} LUFS (норма YouTube −14).")
        if video != final:
            lines.append(f"Полное качество ({mb:.0f} МБ) больше лимита Telegram — прислал сжатую копию; "
                         f"оригинал на сервере: {keep}")
        web = [m["source"]["site"] for k, m in media.items() if k in used and m.get("source")]
        if web:
            lines.append(f"Из интернета: стоков Pixabay {web.count('Pixabay')}, мемов GIPHY {web.count('GIPHY')} "
                         "(источники — в credits.txt" + ("; мемы — чужой контент, на монетизируемом канале возможны "
                                                         "жалобы" if "GIPHY" in web else "") + ").")
        for note in ((self.tasks.get(tid) or {}).get("checkpoint") or {}).get("web_notes") or []:
            lines.append(f"⚠️ {note}")
        if review["score"] < PASS_SCORE and review["fixes"]:
            lines.append("Что ещё можно улучшить: " + "; ".join(review["fixes"][:4]))
        lines.append(f"В архиве: субтитры .srt, обложка, тексты для YouTube, план монтажа. Правки: /recut {tid} что поменять")
        return "\n".join(x for x in lines if x)

    # --- the task --------------------------------------------------------------------------------------------
    async def handle(self, task: dict[str, Any]) -> str:
        if not shutil.which("ffmpeg"):
            raise PermanentError("На сервере нет ffmpeg — обновите контейнер.")
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        root = self.base / f"{tid}-work"
        root.mkdir(parents=True, exist_ok=True)
        if cp.get("base") and not cp.get("media"):  # /recut: reuse the analysis of the earlier edit
            b = (self.tasks.get(int(cp["base"])) or {}).get("checkpoint") or {}
            if not b.get("media"):
                raise PermanentError(f"У задачи #{cp['base']} нет материала для перемонтажа.")
            cp = self.tasks.update_checkpoint(tid, media=b["media"], analysis=b.get("analysis") or {},
                                              base_edl=b.get("edl"), scouted=True)
        media = cp.get("media")
        if not media:
            await self._progress(task, f"🎞 #{tid} · собираю материал")
            media = await self._ingest(task, root)
            cp = self.tasks.update_checkpoint(tid, media=media)
        an = await self._analyze(task, media, root)
        cp = self.tasks.update_checkpoint(tid, analysis=an)
        if not cp.get("scouted"):
            media, notes = await self._scout(task, media, an, root)
            cp = self.tasks.update_checkpoint(tid, media=media, scouted=True, web_notes=notes)
            an = await self._analyze(task, media, root)
            cp = self.tasks.update_checkpoint(tid, analysis=an)
        edl = cp.get("edl")
        if not edl:
            await self._progress(task, f"🎞 #{tid} · режиссёр монтажа составляет план")
            if cp.get("base_edl"):
                edl = await self._plan(task, media, an, cp["base_edl"], [f"Правка владельца: {task['request']}"])
            else:
                edl = await self._plan(task, media, an)
            cp = self.tasks.update_checkpoint(tid, edl=edl, round=0)
        while True:
            rnd = int(cp.get("round", 0))
            r = cp.get("render")
            if not r:
                r = await self._render(task, media, an, edl, rnd, root)
                cp = self.tasks.update_checkpoint(tid, render=r)
            review = cp.get("review") or await self._review(task, edl, r)
            cp = self.tasks.update_checkpoint(tid, review=review)
            if review["score"] >= PASS_SCORE or rnd + 1 >= MAX_ROUNDS:
                return await self._deliver(task, edl, media, r, review, rnd + 1)
            await self._progress(task, f"🎞 #{tid} · версия {rnd + 1}: {review['score']}/10 — {review['verdict']}\n"
                                       "Исправляю: " + "; ".join(review["fixes"][:4]), review.get("sheet"))
            edl = await self._plan(task, media, an, edl, review["fixes"])
            cp = self.tasks.update_checkpoint(tid, edl=edl, round=rnd + 1, render=None, review=None)

