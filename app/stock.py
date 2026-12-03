"""Footage from the internet for the video editor.

- Pixabay (PIXABAY_API_KEY): stock videos and photos. The Pixabay Content License allows commercial use without
  attribution; we still list the sources in credits.txt. Files are downloaded (Pixabay forbids hotlinking).
- GIPHY (GIPHY_API_KEY): reaction GIFs / memes as short mp4 clips. They are other people's content (films, TV,
  creators): fine for fun, risky on a monetised channel — the editor uses them only when the owner asks for memes
  and says so in the result. Credits name GIPHY and the page of each GIF.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

PIXABAY_VIDEOS = "https://pixabay.com/api/videos/"
PIXABAY_PHOTOS = "https://pixabay.com/api/"
GIPHY_SEARCH = "https://api.giphy.com/v1/gifs/search"
MAX_FILE = 80 * 1024 * 1024
MAX_CLIP_S = 40

MEME_RE = re.compile(r"мем|гиф|gif|реакци|прикол|угар|ржак|смешн|юмор|meme", re.I)
NO_STOCK_RE = re.compile(r"без сток|без чуж|только мо[йиё]|только из мо", re.I)


class StockError(RuntimeError):
    pass


def _client():
    import httpx
    return httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True,
                             headers={"User-Agent": "wayne-studio/1.0"})


async def _get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    async with _client() as c:
        r = await c.get(url, params=params)
    if r.status_code != 200:
        # never echo the request URL: it carries the key
        raise StockError(f"{url.split('/')[2]} ответил {r.status_code}")
    return r.json()


async def pixabay_videos(key: str, query: str, n: int = 3, max_w: int = 1920) -> list[dict[str, Any]]:
    data = await _get_json(PIXABAY_VIDEOS, {"key": key, "q": query[:100], "per_page": max(3, n * 2),
                                            "safesearch": "true", "order": "popular"})
    out = []
    for h in data.get("hits") or []:
        if float(h.get("duration") or 0) > MAX_CLIP_S:
            continue
        v = h.get("videos") or {}
        pick = None
        for size in ("large", "medium", "small"):  # the biggest that fits the output and is not huge
            x = v.get(size) or {}
            if x.get("url") and (x.get("width") or 0) <= max_w and (x.get("size") or 0) <= MAX_FILE:
                pick = x
                break
        if not pick:
            continue
        out.append({"site": "Pixabay", "type": "video", "url": pick["url"], "page": h.get("pageURL", ""),
                    "title": h.get("tags", ""), "author": h.get("user", ""), "duration": h.get("duration"),
                    "query": query, "ext": ".mp4"})
        if len(out) >= n:
            break
    return out


async def pixabay_photos(key: str, query: str, n: int = 3) -> list[dict[str, Any]]:
    data = await _get_json(PIXABAY_PHOTOS, {"key": key, "q": query[:100], "per_page": max(3, n * 2),
                                            "image_type": "photo", "safesearch": "true", "order": "popular"})
    out = []
    for h in (data.get("hits") or [])[:n]:
        url = h.get("largeImageURL") or h.get("webformatURL")
        if url:
            out.append({"site": "Pixabay", "type": "photo", "url": url, "page": h.get("pageURL", ""),
                        "title": h.get("tags", ""), "author": h.get("user", ""), "query": query,
                        "ext": Path(url.split("?")[0]).suffix.lower() or ".jpg"})
    return out


async def giphy(key: str, query: str, n: int = 2) -> list[dict[str, Any]]:
    data = await _get_json(GIPHY_SEARCH, {"api_key": key, "q": query[:50], "limit": n * 2, "rating": "pg-13",
                                          "lang": "en"})
    out = []
    for g in data.get("data") or []:
        mp4 = ((g.get("images") or {}).get("original") or {}).get("mp4")
        if mp4:
            out.append({"site": "GIPHY", "type": "meme", "url": mp4, "page": g.get("url", ""),
                        "title": g.get("title", ""), "author": g.get("username", ""), "query": query, "ext": ".mp4"})
        if len(out) >= n:
            break
    return out


async def download(item: dict[str, Any], dest: Path) -> Path:
    from .web_agent import is_internal
    if is_internal(item["url"]):
        raise StockError("внутренний адрес")
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    async with _client() as c:
        async with c.stream("GET", item["url"]) as r:
            if r.status_code != 200:
                raise StockError(f"файл не скачался ({r.status_code})")
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    size += len(chunk)
                    if size > MAX_FILE:
                        raise StockError("файл слишком большой")
                    f.write(chunk)
    return dest


def credits(media: dict[str, dict[str, Any]], used: set[str]) -> str:
    lines = []
    for mid, m in media.items():
        src = m.get("source")
        if mid in used and src:
            lines.append(f"{src['site']}: {src.get('title') or src.get('query')} — {src.get('author') or 'автор'} "
                         f"— {src.get('page')}")
    if any(m.get("source", {}).get("site") == "GIPHY" for k, m in media.items() if k in used):
        lines.append("Powered by GIPHY. GIF — чужой контент: на монетизированном канале возможны жалобы.")
    if any(m.get("source", {}).get("site") == "Pixabay" for k, m in media.items() if k in used):
        lines.append("Pixabay Content License: бесплатно, в том числе для коммерции, указание автора не обязательно.")
    return "\n".join(lines)
