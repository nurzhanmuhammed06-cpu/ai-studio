"""Free, legally reusable media for games and videos, before anything is drawn or modelled by a script.

- Openverse (api.openverse.org, no key): music and sound effects under licences that allow commercial use
  (CC0, CC BY, public domain). CC BY needs attribution: every item carries `credit`, and the caller lists it
  (YouTube description, credits.txt in a game).
- Poly Haven (api.polyhaven.com, no key, CC0): photo-scanned 3D models with textures (furniture, props, nature,
  buildings), as FBX with 1k textures — for Unity and Blender.

A miss is not an error: the caller falls back to generation (Blender script, SDXL, synthesized sound).
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

OPENVERSE_AUDIO = "https://api.openverse.org/v1/audio/"
POLYHAVEN = "https://api.polyhaven.com"
AUDIO_EXT = {"mp3", "ogg", "wav"}  # what both ffmpeg and Unity read (Unity does not import flac)
MAX_AUDIO = 25 * 1024 * 1024
MAX_MODEL = 8 * 1024 * 1024    # all files of one model (the Unity job carries them inline)
OK_LICENSES = {"cc0", "by", "pdm"}
_PH_CACHE: dict[str, Any] = {}
STOP = {"the", "a", "an", "of", "and", "with", "for", "in", "on", "low", "poly", "model", "3d", "game", "asset"}


def _client():
    import httpx
    return httpx.AsyncClient(timeout=60, follow_redirects=True, headers={"User-Agent": "kara-studio/1.0"})


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2 and w not in STOP}


def credit(item: dict[str, Any]) -> str:
    lic = (item.get("license") or "").upper()
    lic = "CC0" if lic == "CC0" else "Public Domain" if lic == "PDM" else f"CC {lic} {item.get('license_version') or ''}".strip()
    return f"«{item.get('title') or 'без названия'}» — {item.get('creator') or 'неизвестный автор'} ({lic}), {item.get('page') or ''}".strip()


async def openverse_audio(query: str, kind: str = "music", *, min_s: float = 0, max_s: float = 0,
                          n: int = 5) -> list[dict[str, Any]]:
    """kind: music | sound_effect. Returns items with url, title, creator, license, page, duration (s), ext."""
    params = {"q": query[:120], "license": ",".join(sorted(OK_LICENSES)), "category": kind,
              "page_size": 20, "mature": "false"}
    async with _client() as c:
        r = await c.get(OPENVERSE_AUDIO, params=params)
        r.raise_for_status()
        data = r.json()
    out = []
    for x in data.get("results") or []:
        ext = str(x.get("filetype") or "").lower()
        dur = float(x.get("duration") or 0) / 1000
        if ext not in AUDIO_EXT or not x.get("url") or str(x.get("license") or "").lower() not in OK_LICENSES:
            continue
        if (min_s and dur and dur < min_s) or (max_s and dur and dur > max_s):
            continue
        if x.get("filesize") and int(x["filesize"]) > MAX_AUDIO:
            continue
        item = {"url": x["url"], "title": x.get("title") or "", "creator": x.get("creator") or "",
                "license": str(x.get("license") or "").lower(), "license_version": x.get("license_version") or "",
                "page": x.get("foreign_landing_url") or "", "duration": dur, "ext": "." + ext,
                "source": x.get("source") or ""}
        item["credit"] = credit(item)
        out.append(item)
        if len(out) >= n:
            break
    return out


async def download(url: str, dest: Path, limit: int = MAX_AUDIO) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    async with _client() as c, c.stream("GET", url) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            async for chunk in r.aiter_bytes(1 << 16):
                size += len(chunk)
                if size > limit:
                    raise ValueError("файл слишком большой")
                f.write(chunk)
    if size < 1000:
        raise ValueError("пустой файл")
    return dest


async def polyhaven_models() -> dict[str, Any]:
    cached = _PH_CACHE.get("models")
    if cached and time.time() - cached[0] < 24 * 3600:
        return cached[1]
    async with _client() as c:
        r = await c.get(f"{POLYHAVEN}/assets", params={"t": "models"})
        r.raise_for_status()
        data = r.json()
    _PH_CACHE["models"] = (time.time(), data)
    return data


def best_model(models: dict[str, Any], query: str) -> tuple[str, float] | None:
    """The Poly Haven model whose name, tags and categories cover the query's words best (None: nothing close)."""
    q = words(query)
    if not q:
        return None
    best = None
    for mid, m in models.items():
        name = words(m.get("name") or mid) | words(mid.replace("_", " "))
        tags = words(" ".join(m.get("tags") or []) + " " + " ".join(m.get("categories") or []))
        score = (2 * len(q & name) + len(q & tags)) / (2 * len(q))
        if score > (best[1] if best else 0):
            best = (mid, score)
    return best if best and best[1] >= 0.5 else None


async def polyhaven_fbx(model_id: str, dest_dir: Path, name: str, res: str = "1k") -> dict[str, Path]:
    """Download <name>.fbx and its textures (textures/…) into dest_dir. Returns {relative path: file}."""
    async with _client() as c:
        r = await c.get(f"{POLYHAVEN}/files/{model_id}")
        r.raise_for_status()
        files = r.json()
    fbx = ((files.get("fbx") or {}).get(res) or {}).get("fbx")
    if not fbx:
        raise ValueError("у модели нет FBX")
    total = fbx.get("size", 0) + sum(v.get("size", 0) for v in (fbx.get("include") or {}).values())
    if total > MAX_MODEL:
        raise ValueError(f"модель слишком большая ({total // 1024 // 1024} МБ)")
    out = {f"{name}.fbx": await download(fbx["url"], dest_dir / f"{name}.fbx", MAX_MODEL)}
    for rel, v in (fbx.get("include") or {}).items():
        rel = rel.replace("\\", "/")
        if ".." in rel.split("/"):
            continue
        out[rel] = await download(v["url"], dest_dir / rel, MAX_MODEL)
    return out
