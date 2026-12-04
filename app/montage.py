"""Montage engine: analysis of footage and a deterministic ffmpeg renderer for an edit decision list (EDL).

The AI editor (app/editor.py) decides WHAT to do — which moments, in what order, with which framing, zooms,
transitions, titles, captions, music and colour — and writes it as an EDL. This module does it exactly:
1. each segment is cut, sped up or slowed down, framed for the target format (crop on the subject, or fit on
   a blurred copy of itself), zoomed (punch-in or slow Ken Burns), stabilised, colour-graded, its voice
   cleaned, and encoded to a uniform intermediate (same size, 30 fps, 48 kHz stereo);
2. the segments are joined with cuts or crossfades (xfade + acrossfade);
3. b-roll, title cards (HTML → transparent PNG in Chromium) and word-timed captions (ASS, libass) go on top,
   music is mixed under the voice with ducking (sidechain), and the whole mix is normalised to −14 LUFS.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from pathlib import Path
from typing import Any

FORMATS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
FPS = 30
TRANSITIONS = {"cut", "fade", "fadeblack", "fadewhite", "dissolve", "slideleft", "slideright", "slideup",
               "wipeleft", "wiperight", "smoothleft", "smoothright", "circleopen", "zoomin", "radial"}
GRADES = {
    "none": "",
    "natural": "eq=contrast=1.04:saturation=1.08",
    "vivid": "eq=contrast=1.08:saturation=1.3:brightness=0.01",
    "warm": "colorbalance=rs=0.06:gs=0.01:bs=-0.06:rm=0.04:bm=-0.04,eq=saturation=1.1",
    "cool": "colorbalance=rs=-0.05:bs=0.06:bm=0.04,eq=saturation=1.05",
    "cinematic": "curves=preset=medium_contrast,colorbalance=rs=-0.04:gs=-0.01:bs=0.06:rh=0.06:gh=0.02:bh=-0.05,"
                 "eq=saturation=0.92,vignette=angle=PI/5",
    "moody": "curves=preset=strong_contrast,eq=saturation=0.75:brightness=-0.02,vignette=angle=PI/4",
    "bw": "hue=s=0,curves=preset=medium_contrast",
    "retro": "curves=preset=vintage,eq=saturation=0.85",
}


class FFmpegError(RuntimeError):
    pass


async def sh(cmd: list[str], timeout: float = 3600) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return -9, "", f"{cmd[0]}: таймаут {int(timeout)} с"
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


async def ffmpeg(args: list[str], timeout: float = 3600) -> None:
    code, _, err = await sh(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], timeout)
    if code:
        raise FFmpegError(err.strip()[-1500:] or f"ffmpeg код {code}")


# --- analysis ------------------------------------------------------------------------------------------------
async def probe(path: Path) -> dict[str, Any]:
    code, out, err = await sh(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], 120)
    if code:
        raise FFmpegError(f"не читается {path.name}: {err[-300:]}")
    d = json.loads(out or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float((d.get("format") or {}).get("duration") or (v or a or {}).get("duration") or 0)
    info: dict[str, Any] = {"duration": round(dur, 3), "has_video": bool(v), "has_audio": bool(a)}
    if v:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        rot = 0
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
        rot = rot or int((v.get("tags") or {}).get("rotate") or 0)
        if abs(rot) % 180 == 90:  # phone videos: ffmpeg turns them upright when decoding
            w, h = h, w
        num, _, den = str(v.get("avg_frame_rate") or "30/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 30.0
        info.update(width=w, height=h, fps=round(fps, 2))
    return info


async def silences(path: Path, noise_db: float = -35, min_s: float = 0.35) -> list[tuple[float, float]]:
    code, _, err = await sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af",
                             f"silencedetect=noise={noise_db}dB:d={min_s}", "-f", "null", "-"], 1800)
    out, start = [], None
    for line in err.splitlines():
        if m := re.search(r"silence_start: (-?[\d.]+)", line):
            start = max(0.0, float(m.group(1)))
        elif (m := re.search(r"silence_end: ([\d.]+)", line)) and start is not None:
            out.append((round(start, 3), round(float(m.group(1)), 3)))
            start = None
    return out


async def scene_cuts(path: Path, threshold: float = 0.32, limit: int = 200) -> list[float]:
    code, _, err = await sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
                             f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"], 1800)
    return [round(float(m), 2) for m in re.findall(r"pts_time:([\d.]+)", err)][:limit]


async def frame(path: Path, t: float, out: Path, width: int = 480) -> Path | None:
    try:
        await ffmpeg(["-ss", f"{max(0.0, t):.3f}", "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:-2",
                      "-q:v", "3", str(out)], 120)
    except FFmpegError:
        return None
    return out if out.exists() else None


def contact_sheet(items: list[tuple[Path, str]], out: Path, cols: int = 4, cell_w: int = 360) -> Path | None:
    """A grid of frames with a time label on each: one picture a vision model can read in one look."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    imgs = []
    for p, label in items:
        try:
            im = Image.open(p).convert("RGB")
        except OSError:
            continue
        im = im.resize((cell_w, max(1, round(im.height * cell_w / im.width))))
        imgs.append((im, label))
    if not imgs:
        return None
    cell_h = max(im.height for im, _ in imgs)
    rows = math.ceil(len(imgs) / cols)
    sheet = Image.new("RGB", (cols * cell_w, rows * (cell_h + 22)), (18, 18, 18))
    d = ImageDraw.Draw(sheet)
    for i, (im, label) in enumerate(imgs):
        x, y = (i % cols) * cell_w, (i // cols) * (cell_h + 22)
        sheet.paste(im, (x, y + 22))
        d.text((x + 4, y + 4), label, fill=(255, 220, 0))
    sheet.save(out, quality=85)
    return out


async def loudness(path: Path) -> float | None:
    code, _, err = await sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "ebur128",
                             "-f", "null", "-"], 1800)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    return float(m[-1]) if m else None


async def black_spans(path: Path) -> list[tuple[float, float]]:
    code, _, err = await sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
                             "scale=320:-2,blackdetect=d=0.4:pix_th=0.08", "-f", "null", "-"], 1800)
    return [(float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", err)]


# --- timeline ------------------------------------------------------------------------------------------------
def seg_duration(seg: dict[str, Any]) -> float:
    return max(0.05, (float(seg["out"]) - float(seg["in"])) / float(seg.get("speed") or 1.0))


def timeline(segments: list[dict[str, Any]]) -> tuple[list[float], list[float], float]:
    """Start time of every segment in the output, the crossfade into each, and the total length."""
    starts, fades, t = [], [], 0.0
    for i, seg in enumerate(segments):
        d = seg_duration(seg)
        x = 0.0
        if i and seg.get("transition", "cut") != "cut":
            x = min(float(seg.get("trans_dur") or 0.5), d / 2, seg_duration(segments[i - 1]) / 2, 1.5)
        starts.append(round(t - x, 3))
        fades.append(round(x, 3))
        t = t - x + d
    return starts, fades, round(t, 3)


def tighten(seg: dict[str, Any], quiet: list[tuple[float, float]], min_gap: float = 0.45,
            pad: float = 0.1) -> list[dict[str, Any]]:
    """Jump cuts: drop the pauses longer than min_gap inside a segment (keeps pad of air at each side)."""
    a, b = float(seg["in"]), float(seg["out"])
    parts, cur = [], a
    for s, e in quiet:
        if e - s < min_gap or e <= a or s >= b:
            continue
        cut_from, cut_to = max(a, s + pad), min(b, e - pad)
        if cut_to - cut_from < min_gap - 2 * pad:
            continue
        if cut_from - cur > 0.25:
            parts.append((cur, cut_from))
        cur = cut_to
    if b - cur > 0.25:
        parts.append((cur, b))
    if len(parts) <= 1:
        return [seg]
    out = []
    for k, (s, e) in enumerate(parts):
        p = {**seg, "in": round(s, 3), "out": round(e, 3)}
        if k:
            p["transition"], p["zoom"] = "cut", ("punch" if k % 2 and seg.get("zoom", "none") == "none" else seg.get("zoom"))
        out.append(p)
    return out


def snap(t: float, words: list[dict[str, Any]], side: str) -> float:
    """Move a cut out of the middle of a word: an in-point to just before the word, an out-point just after."""
    for w in words:
        if w["start"] < t < w["end"]:
            return round(max(0.0, w["start"] - 0.05), 3) if side == "in" else round(w["end"] + 0.08, 3)
    return t


def output_words(segments: list[dict[str, Any]], words: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Words of the kept moments, moved to output time (for captions)."""
    starts, _, _ = timeline(segments)
    out = []
    for seg, t0 in zip(segments, starts):
        if seg.get("mute"):
            continue
        sp = float(seg.get("speed") or 1.0)
        for w in words.get(seg["clip"], []):
            if w["start"] >= seg["in"] - 0.02 and w["end"] <= seg["out"] + 0.05:
                out.append({"word": w["word"], "start": round(t0 + (w["start"] - seg["in"]) / sp, 3),
                            "end": round(t0 + (min(w["end"], seg["out"]) - seg["in"]) / sp, 3)})
    return out


# --- captions (ASS) --------------------------------------------------------------------------------------------
def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = (hex_rgb or "#FFFFFF").lstrip("#")
    h = h if re.fullmatch(r"[0-9a-fA-F]{6}", h) else "FFFFFF"
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _esc(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def captions_ass(words: list[dict[str, Any]], size: tuple[int, int], style: dict[str, Any]) -> str:
    """'bold': 1–3 big words at a time, the spoken word highlighted (shorts style); 'clean': subtitle lines."""
    w, h = size
    kind = style.get("style", "bold")
    vertical = h > w
    fs = int((h * (0.052 if vertical else 0.062)) if kind == "bold" else h * 0.042)
    pos = style.get("position", "bottom")
    margin_v = int(h * (0.42 if pos == "middle" else 0.2 if vertical else 0.08))
    hl = _ass_color(style.get("highlight") or "#FFD400")
    upper = bool(style.get("uppercase", kind == "bold"))
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
            "SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
            "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Cap,Noto Sans,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,"
            f"{max(2, fs // 11)},{max(1, fs // 22)},2,{int(w * 0.08)},{int(w * 0.08)},{margin_v},1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lines = []
    if kind == "bold":
        chunk: list[dict[str, Any]] = []
        groups = []
        for wd in words:
            if chunk and (len(chunk) >= 3 or wd["start"] - chunk[-1]["end"] > 0.6
                          or sum(len(x["word"]) for x in chunk) > 16):
                groups.append(chunk)
                chunk = []
            chunk.append(wd)
        if chunk:
            groups.append(chunk)
        for gi, g in enumerate(groups):
            texts = [_esc(x["word"].strip()) for x in g]
            texts = [t.upper() for t in texts] if upper else texts
            nxt = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else 1e9
            for k, wd in enumerate(g):
                end = g[k + 1]["start"] if k + 1 < len(g) else min(wd["end"] + 0.25, nxt)  # never two lines at once
                txt = " ".join((f"{{\\c{hl}\\fscx108\\fscy108}}{t}{{\\r}}" if j == k else t)
                               for j, t in enumerate(texts))
                pop = "{\\fad(40,0)}" if k == 0 else ""
                lines.append(f"Dialogue: 0,{_ass_time(wd['start'])},{_ass_time(end)},Cap,,0,0,0,,{pop}{txt}")
    else:
        cur: list[dict[str, Any]] = []
        for wd in words + [None]:  # type: ignore[list-item]
            if cur and (wd is None or len(" ".join(x["word"] for x in cur)) > 38 or wd["start"] - cur[-1]["end"] > 0.8):
                text = _esc(" ".join(x["word"].strip() for x in cur))
                end = min(cur[-1]["end"] + 0.2, wd["start"]) if wd is not None else cur[-1]["end"] + 0.2
                lines.append(f"Dialogue: 0,{_ass_time(cur[0]['start'])},{_ass_time(end)},Cap,,0,0,0,,"
                             f"{text.upper() if upper else text}")
                cur = []
            if wd is not None:
                cur.append(wd)
    return head + "\n".join(lines) + "\n"


def srt(words: list[dict[str, Any]]) -> str:
    out, cur, n = [], [], 0

    def ts(t: float) -> str:
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    for wd in words + [None]:  # type: ignore[list-item]
        if cur and (wd is None or len(" ".join(x["word"] for x in cur)) > 40 or wd["start"] - cur[-1]["end"] > 0.8):
            n += 1
            out.append(f"{n}\n{ts(cur[0]['start'])} --> {ts(cur[-1]['end'])}\n{' '.join(x['word'].strip() for x in cur)}\n")
            cur = []
        if wd is not None:
            cur.append(wd)
    return "\n".join(out)


# --- rendering -------------------------------------------------------------------------------------------------
def _framing(info: dict[str, Any], seg: dict[str, Any], size: tuple[int, int]) -> str:
    """Video filters that bring a clip to the output size: crop on the subject, or fit over a blurred copy."""
    W, H = size
    fit = seg.get("fit") or "crop"
    fx = min(1.0, max(0.0, float(seg.get("focus_x", 0.5))))
    fy = min(1.0, max(0.0, float(seg.get("focus_y", 0.5))))
    if fit == "blur":
        return (f"split=2[bg][fg];[bg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                f"gblur=sigma=40,eq=brightness=-0.08[bgb];[fg]scale={W}:{H}:force_original_aspect_ratio=decrease"
                f"[fgs];[bgb][fgs]overlay=(W-w)/2:(H-h)/2")
    if fit == "fit":
        return f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black"
    return (f"scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H}:(iw-{W})*{fx:.3f}:(ih-{H})*{fy:.3f}")


def _zoom(seg: dict[str, Any], size: tuple[int, int], dur: float) -> str:
    W, H = size
    z = seg.get("zoom") or "none"
    if z == "punch":
        return f"scale={round(W * 1.15)}:{round(H * 1.15)},crop={W}:{H}"
    if z in ("slow_in", "slow_out"):
        frames = max(1, int(dur * FPS))
        step = 0.12 / frames
        expr = f"1+{step:.6f}*on" if z == "slow_in" else f"1.12-{step:.6f}*on"
        # rendered at 1.5x first: zoompan on a bigger picture does not shake
        return (f"scale={W * 3 // 2 // 2 * 2}:{H * 3 // 2 // 2 * 2},zoompan=z='{expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:"
                f"s={W}x{H}:fps={FPS}")
    return ""


async def render_segment(src: Path, info: dict[str, Any], seg: dict[str, Any], size: tuple[int, int], grade: str,
                         out: Path, *, audio: bool = True, still_s: float = 0) -> Path:
    W, H = size
    sp = min(2.0, max(0.5, float(seg.get("speed") or 1.0)))
    dur = seg_duration(seg)
    chain = []
    if seg.get("stabilize"):
        chain.append("deshake")
    chain.append(_framing(info, seg, size))
    if z := _zoom(seg, size, dur):
        chain.append(z)
    if g := GRADES.get(seg.get("color") or grade, ""):
        chain.append(g)
    if seg.get("denoise"):
        chain.append("hqdn3d=1.5:1.5:6:6")
    chain += ["unsharp=5:5:0.4", f"setpts=(PTS-STARTPTS)/{sp}", f"fps={FPS}", "setsar=1", "format=yuv420p"]
    vf = ",".join(chain)
    args = []
    if still_s:  # a photo: shown for still_s seconds
        args += ["-loop", "1", "-t", f"{still_s:.3f}", "-i", str(src)]
    else:
        args += ["-ss", f"{float(seg['in']):.3f}", "-to", f"{float(seg['out']):.3f}", "-i", str(src)]
    use_src_audio = audio and info.get("has_audio") and not seg.get("mute") and not still_s
    if not use_src_audio:
        args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    graph = f"[0:v]{vf}[v]"
    if use_src_audio:
        af = ["asetpts=PTS-STARTPTS"]
        if abs(sp - 1.0) > 0.01:
            af.append(f"atempo={sp}")
        if seg.get("voice_clean", True):
            af += ["highpass=f=70", "afftdn=nf=-28", "acompressor=threshold=-20dB:ratio=3:attack=8:release=120"]
        af += ["aresample=48000", "aformat=channel_layouts=stereo"]
        graph += f";[0:a]{','.join(af)}[a]"
        amap = "[a]"
    else:
        amap = "1:a"
    await ffmpeg([*args, "-filter_complex", graph, "-map", "[v]", "-map", amap, "-t", f"{dur:.3f}",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-c:a", "aac", "-b:a", "192k",
                  "-ar", "48000", "-ac", "2", str(out)])
    return out


async def join(parts: list[Path], segments: list[dict[str, Any]], out: Path) -> float:
    """Cuts and crossfades between rendered segments; returns the output length."""
    starts, fades, total = timeline(segments)
    if len(parts) == 1:
        await ffmpeg(["-i", str(parts[0]), "-c", "copy", str(out)])
        return total
    args, graph = [], []
    for p in parts:
        args += ["-i", str(p)]
    for i in range(len(parts)):
        # fps= on every input and after every concat: newer ffmpeg (Debian trixie, the server) refuses xfade on a
        # stream whose frame rate is unknown; setpts and concat drop it there ("current rate of 1/0 is invalid"), so fps= last
        graph.append(f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS,fps={FPS}[v{i}];[{i}:a]asetpts=PTS-STARTPTS[a{i}]")
    v, a, t = "v0", "a0", seg_duration(segments[0])
    for i in range(1, len(parts)):
        kind = segments[i].get("transition", "cut")
        x = fades[i]
        if kind == "cut" or x <= 0:
            graph.append(f"[{v}][{a}][v{i}][a{i}]concat=n=2:v=1:a=1[cc{i}][ca{i}];[cc{i}]fps={FPS}[cv{i}]")
        else:
            name = "fade" if kind not in TRANSITIONS else kind
            graph.append(f"[{v}][v{i}]xfade=transition={name}:duration={x:.3f}:offset={t - x:.3f}[cv{i}];"
                         f"[{a}][a{i}]acrossfade=d={x:.3f}[ca{i}]")
        v, a = f"cv{i}", f"ca{i}"
        t = t - x + seg_duration(segments[i])
    await ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", f"[{v}]", "-map", f"[{a}]",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-c:a", "aac", "-b:a", "192k", str(out)])
    return total


async def finish(main: Path, out: Path, size: tuple[int, int], total: float, *, overlays: list[dict[str, Any]],
                 captions: Path | None, music: dict[str, Any] | None, fonts_dir: str | None = None) -> Path:
    """Overlays (b-roll videos, title PNGs), captions, music with ducking, loudness; the final encode."""
    args = ["-i", str(main)]
    graph = ["[0:v]settb=AVTB,setpts=PTS-STARTPTS[base0]"]
    cur, n = "base0", 1
    for k, ov in enumerate(overlays):
        at, dur = float(ov["at"]), float(ov["dur"])
        if ov["kind"] == "image":
            args += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(ov["path"])]
            fade = min(0.35, dur / 4)
            graph.append(f"[{n}:v]format=rgba,fade=in:st=0:d={fade:.2f}:alpha=1,"
                         f"fade=out:st={dur - fade:.2f}:d={fade:.2f}:alpha=1,setpts=PTS-STARTPTS+{at:.3f}/TB[o{k}]")
        else:
            args += ["-i", str(ov["path"])]
            graph.append(f"[{n}:v]settb=AVTB,setpts=PTS-STARTPTS+{at:.3f}/TB[o{k}]")
        graph.append(f"[{cur}][o{k}]overlay=0:0:eof_action=pass:enable='between(t,{at:.3f},{at + dur:.3f})'[b{k}]")
        cur, n = f"b{k}", n + 1
    if captions is not None:
        cpath = str(captions).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        fd = f":fontsdir='{fonts_dir}'" if fonts_dir else ""
        graph.append(f"[{cur}]ass='{cpath}'{fd}[capd]")
        cur = "capd"
    graph.append(f"[{cur}]format=yuv420p[vout]")
    voice = "[0:a]"
    if music and music.get("path"):
        args += ["-stream_loop", "-1", "-i", str(music["path"])]
        vol = min(1.0, max(0.02, float(music.get("volume", 0.22))))
        fin, fout = float(music.get("fade_in", 1.5)), float(music.get("fade_out", 2.5))
        graph.append(f"[{n}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
                     f"aformat=channel_layouts=stereo,volume={vol},afade=t=in:d={fin},"
                     f"afade=t=out:st={max(0.0, total - fout):.3f}:d={fout}[mus]")
        if music.get("duck", True):
            graph.append("[0:a]asplit=2[vo][sc];[mus][sc]sidechaincompress=threshold=0.04:ratio=8:attack=15:"
                         "release=350[duck];[vo][duck]amix=inputs=2:duration=first:normalize=0[mix]")
        else:
            graph.append("[0:a][mus]amix=inputs=2:duration=first:normalize=0[mix]")
        voice = "[mix]"
    graph.append(f"{voice}loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    await ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", "[vout]", "-map", "[aout]",
                  "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high",
                  "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)])
    return out


async def shrink(src: Path, out: Path, limit_bytes: int, duration: float) -> Path:
    """A copy that fits a size limit (Telegram's 50 MB for bots): bitrate from the length, two passes."""
    kbps = max(250, int(limit_bytes * 8 / max(duration, 1) / 1000 * 0.92) - 128)
    vf = "scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'"
    passlog = str(out.with_suffix(""))
    await ffmpeg(["-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-b:v", f"{kbps}k",
                  "-pass", "1", "-passlogfile", passlog, "-an", "-f", "mp4", "/dev/null"])
    await ffmpeg(["-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-b:v", f"{kbps}k",
                  "-pass", "2", "-passlogfile", passlog, "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                  str(out)])
    for f in out.parent.glob(Path(passlog).name + "*.log*"):
        f.unlink(missing_ok=True)
    return out


TITLE_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;width:{w}px;height:{h}px;background:transparent;overflow:hidden;
 font-family:'Noto Sans','DejaVu Sans',sans-serif}}
.t{{position:absolute;{pos};color:#fff;text-shadow:0 4px 24px rgba(0,0,0,.55)}}
.big{{font-size:{big}px;font-weight:900;letter-spacing:-.02em;line-height:1.05;text-align:center;text-wrap:balance}}
.sub{{font-size:{sub}px;font-weight:600;opacity:.92;margin-top:{gap}px;text-align:center}}
.lt{{background:linear-gradient(90deg,{accent} 0 10px,rgba(10,10,14,.78) 10px);padding:{pad}px {padx}px;
 border-radius:6px;box-shadow:0 10px 30px rgba(0,0,0,.35)}}
.lt .big{{font-size:{ltbig}px;text-align:left}} .lt .sub{{font-size:{ltsub}px;text-align:left;margin-top:4px}}
.band{{background:rgba(0,0,0,.35);backdrop-filter:blur(6px);padding:{pad}px {padx}px;border-radius:18px}}
</style></head><body><div class="t {cls}"><div class="big">{text}</div>{subhtml}</div></body></html>"""


def title_html(text: str, sub: str, style: str, size: tuple[int, int], accent: str = "#FFD400") -> str:
    import html as h
    W, H = size
    u = min(W, H)
    if style == "lower_third":
        pos, cls = f"left:{int(W * 0.06)}px;bottom:{int(H * (0.2 if H > W else 0.12))}px", "lt"
    else:
        pos, cls = f"left:{int(W * 0.08)}px;right:{int(W * 0.08)}px;top:50%;transform:translateY(-50%)", \
            "band" if style == "title" else ""
    subhtml = f'<div class="sub">{h.escape(sub)}</div>' if sub else ""
    return TITLE_HTML.format(w=W, h=H, pos=pos, cls=cls, big=int(u * 0.11), sub=int(u * 0.045), gap=int(u * 0.02),
                             pad=int(u * 0.02), padx=int(u * 0.035), ltbig=int(u * 0.05), ltsub=int(u * 0.032),
                             accent=accent if re.fullmatch(r"#[0-9a-fA-F]{6}", accent or "") else "#FFD400",
                             text=_nbsp(h.escape(text)), subhtml=subhtml)


def _nbsp(s: str) -> str:
    """Keep numbers and short words with what follows them ('30 000', 'в 2024') on one line."""
    s = re.sub(r"(\d) (?=\d)", "\\1&nbsp;", s)
    return re.sub(r"(^|\s)(\w{1,2}) ", "\\1\\2&nbsp;", s)
