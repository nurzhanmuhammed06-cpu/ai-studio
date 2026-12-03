"""YouTube-style videos on free tools, without Claude (`/video тема`).

Each scene shows REAL video footage (Pixabay stock clips, free key PIXABAY_API_KEY) under the narration with
its headline on screen; a designed slide is only the fallback when there is no key or no clip for a scene.

Pipeline, each stage saved in the task checkpoint so a restart, a deferral or a switch to another
model continues where it stopped:
1. script  — a model writes the title, description, tags and 5–10 scenes (narration + on-screen text);
2. voice   — each scene's narration is spoken with Microsoft Edge neural voices (edge-tts, free, no key);
3. footage — each scene gets a stock clip found by its English search words (or a 1280×720 slide);
4. montage — ffmpeg joins slides and voice into an MP4 (with short fades) and a thumbnail.

The result is a file for the owner to check and upload; Wayne does not publish to YouTube itself.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import shutil
from pathlib import Path
from typing import Any

from .executor import PermanentError
from .screenshot import render_html

MIN_QUALITY = 6
SCENE_PAUSE_S = 3.0
VOICES = ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural", "en-US-GuyNeural")
MAX_SCENES = 12
TELEGRAM_VIDEO_LIMIT = 49 * 1024 * 1024

SCRIPT_PROMPT = (
    "Ты — сценарист YouTube-роликов. Напиши сценарий ролика на 1–3 минуты по запросу. "
    "Текст озвучки — живой, разговорный, без ремарок и без эмодзи, по-русски (если не просят другой язык). "
    "Ответь ТОЛЬКО JSON: "
    '{"title":"цепляющее название до 70 символов","description":"описание для YouTube, 2–4 предложения",'
    '"tags":["5–10 тегов"],"scenes":[{"narration":"текст озвучки сцены, 2–4 предложения",'
    '"headline":"короткий заголовок на экране, до 6 слов","bullets":["0–3 коротких пункта"],'
    '"icon":"один эмодзи для сцены","footage":"2–4 английских слова для поиска видеокадров к сцене, '
    'то, что зритель видит (например: city night traffic)"}]}. Сцен 5–10, первая — интригующее начало, последняя — вывод и призыв подписаться.'
)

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
            "tags": [str(t)[:40] for t in (data.get("tags") or [])[:15]], "scenes": scenes}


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


def thumbnail_html(title: str, icon: str) -> str:
    bg, a1, a2 = PALETTES[0]
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{margin:0}}body{{width:1280px;height:720px;overflow:hidden;font-family:'Segoe UI','DejaVu Sans',Arial,sans-serif;
background:radial-gradient(circle at 30% 30%,{a1}55,transparent 50%),radial-gradient(circle at 80% 80%,{a2}66,transparent 55%),{bg};
display:flex;align-items:center;justify-content:center;flex-direction:column;gap:30px;text-align:center}}
.i{{font-size:150px}}h1{{font-size:88px;font-weight:900;color:#fff;max-width:1150px;line-height:1.05;
text-shadow:0 6px 30px #000a}}</style></head><body><div class="i">{html.escape(icon)}</div>
<h1>{html.escape(title)}</h1></body></html>"""


async def run(cmd: list[str], timeout: float = 600) -> str:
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


async def edge_tts(text: str, out: Path, voices: tuple[str, ...] = VOICES, *, tries: int = 4,
                   backoff_s: float = 5.0, sleep=None) -> None:
    """Speak `text` with Edge TTS. Microsoft rate-limits bursts and answers NoAudioReceived, so each voice is
    retried with a growing pause (5, 10, 15 s) before the next voice is tried."""
    try:
        import edge_tts as et
    except ImportError as e:
        raise PermanentError("Не установлен edge-tts (озвучка). Обновите контейнер.") from e
    out.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    for voice in voices:
        for n in range(tries):
            try:
                await et.Communicate(text, voice).save(str(out))
                if out.exists() and out.stat().st_size > 0:
                    return
                errors.append(f"{voice}: пустой файл")
            except Exception as e:  # noqa: BLE001 — e.g. NoAudioReceived (rate limit): wait and retry
                errors.append(f"{voice}: {type(e).__name__}")
            if n < tries - 1:
                await (sleep or asyncio.sleep)(backoff_s * (n + 1))
    raise RuntimeError("озвучка не удалась: " + "; ".join(errors))


FONT = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                          "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf") if Path(f).exists()), "")


def footage_filter(headline: str, text_file: Path, d: float) -> str:
    """Stock clip → 1280×720, 24 fps, fades, the scene's headline as a lower third (if a font is there)."""
    vf = ("scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=24,"
          f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(d - 0.4, 0):.2f}:d=0.4")
    if headline and FONT:
        text_file.write_text(headline, encoding="utf-8")  # a file: no escaping trouble with quotes or colons
        vf += (f",drawbox=x=0:y=ih-150:w=iw:h=150:color=black@0.45:t=fill,drawtext=fontfile={FONT}:"
               f"textfile={text_file}:fontcolor=white:fontsize=52:x=60:y=h-110")
    return vf + ",format=yuv420p"


class VideoBuilder:
    def __init__(self, manager, tasks, base_dir: Path, *, tts=edge_tts, renderer=render_html, stock_key: str = ""):
        self.stock_key = stock_key  # Pixabay: real footage for each scene
        self.m = manager
        self.tasks = tasks
        self.base = Path(base_dir)
        self.tts = tts
        self.render = renderer

    @property
    def handlers(self):
        return {"video": self.handle_video}

    async def _footage(self, scene: dict[str, Any], dest: Path, title: str) -> dict[str, Any] | None:
        """A real video clip for the scene (Pixabay), or None: the scene then gets a slide."""
        if not self.stock_key:
            return None
        from . import stock
        for q in [scene.get("footage"), scene.get("headline"), title]:
            q = str(q or "").strip()
            if not q:
                continue
            try:
                found = await stock.pixabay_videos(self.stock_key, q, 1, max_w=1920)
                if found:
                    await stock.download(found[0], dest)
                    return {"path": str(dest), "query": q, "author": found[0].get("author", ""),
                            "page": found[0].get("page", "")}
            except Exception:  # noqa: BLE001 — no clip is not a failure: the slide stays
                continue
        return None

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
            self.tasks.update_checkpoint(tid, script=script, voiced=[], slides=[])
            self.tasks.note(tid, "video_script", f"{script['title']}: {len(script['scenes'])} сцен")

        scenes, total = script["scenes"], len(script["scenes"])
        voiced, slides = list(cp.get("voiced") or []), list(cp.get("slides") or [])
        palette = tid % len(PALETTES)
        for i, sc in enumerate(scenes, 1):
            if i not in voiced:
                if voiced and self.tts is edge_tts:
                    await asyncio.sleep(SCENE_PAUSE_S)  # Edge TTS throttles back-to-back requests
                await self.tts(sc["narration"], root / f"s{i:02}.mp3")
                voiced.append(i)
                self.tasks.update_checkpoint(tid, voiced=voiced)
            if i not in slides:
                if not await self.render(slide_html(sc, i, total, script["title"], palette), root / f"s{i:02}.png"):
                    raise PermanentError("Не удалось нарисовать слайды: в контейнере нет браузера (INSTALL_BROWSER=1).")
                slides.append(i)
                self.tasks.update_checkpoint(tid, slides=slides)
            clips = dict(cp.get("clips") or {})
            if str(i) not in clips:
                clips[str(i)] = await self._footage(sc, root / f"c{i:02}.mp4", script["title"])
                cp = self.tasks.update_checkpoint(tid, clips=clips)
            self.tasks.note(tid, "video_scene", f"сцена {i}/{total}: "
                            + ("видеокадры «" + clips[str(i)]["query"] + "»" if clips[str(i)] else "слайд"))

        thumb = root / "thumbnail.png"
        if not thumb.exists():
            await self.render(thumbnail_html(script["title"], scenes[0].get("icon") or "🎬"), thumb)

        parts = []
        for i in range(1, total + 1):
            part = root / f"p{i:02}.mp4"
            clip = (cp.get("clips") or {}).get(str(i))
            if not part.exists() and clip and Path(clip["path"]).exists():
                d = await duration_s(root / f"s{i:02}.mp3") + 0.6
                await run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", clip["path"], "-i", str(root / f"s{i:02}.mp3"),
                           "-t", f"{d:.2f}", "-map", "0:v", "-map", "1:a",
                           "-vf", footage_filter(scenes[i - 1].get("headline") or "", root / f"h{i:02}.txt", d),
                           "-af", "apad", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                           "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(part)])
            if not part.exists():
                d = await duration_s(root / f"s{i:02}.mp3") + 0.6
                await run(["ffmpeg", "-y", "-loop", "1", "-framerate", "24", "-i", str(root / f"s{i:02}.png"),
                           "-i", str(root / f"s{i:02}.mp3"), "-t", f"{d:.2f}",
                           "-vf", f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(d - 0.4, 0):.2f}:d=0.4,format=yuv420p",
                           "-af", "apad", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
                           "-crf", "28", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                           str(part)])
            parts.append(part)
        listing = root / "parts.txt"
        listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        final = root / "video.mp4"
        await run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
                   "-movflags", "+faststart", str(final)])
        length = await duration_s(final)
        (root / "youtube.txt").write_text(
            f"{script['title']}\n\n{script['description']}\n\n{', '.join(script['tags'])}\n", encoding="utf-8")
        self.tasks.update_checkpoint(tid, video=str(final), screenshot=str(thumb) if thumb.exists() else None)
        size_mb = final.stat().st_size / 1024 / 1024
        note = "" if final.stat().st_size <= TELEGRAM_VIDEO_LIMIT else \
            f"\n⚠️ Видео {size_mb:.0f} МБ — больше лимита Telegram, лежит на сервере: {final}"
        used = [c for c in (cp.get("clips") or {}).values() if c]
        how = (f"видеокадры в {len(used)} из {total} сцен (Pixabay, авторы: "
               + ", ".join(sorted({c["author"] for c in used if c.get("author")}))[:200] + ")" if used else
               "слайды (видеокадров нет: " + ("добавьте PIXABAY_API_KEY — /setenv PIXABAY_API_KEY …" if not self.stock_key
                                               else "по сценам ничего не нашлось") + ")")
        return (f"🎬 Ролик готов: «{script['title']}» · {int(length // 60)}:{int(length % 60):02} · "
                f"{total} сцен · {size_mb:.1f} МБ · {how}\n\nОписание для YouTube:\n{script['description']}\n\n"
                f"Теги: {', '.join(script['tags'])}\n\nОбложка — на скриншоте. Загружаете на YouTube вы сами."
                + note)
