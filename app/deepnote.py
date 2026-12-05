"""Deepnote (GitHub Student Pack) as KARA's heavy Python machine: 2 vCPU and 5 GB RAM in the cloud, ten times the
sandbox's memory. The coding agents call it through their `deepnote_python` tool (app/agent_tools.py): data
processing, pandas over big files, plots, light model inference without a GPU.

How (Deepnote API v2, key DEEPNOTE_API_KEY set with /setenv): KARA keeps one project «KARA» with one notebook and
one code block (their ids live in the db settings). Each call writes the code into that block, starts a run on the
machine `lake` (CPU, 5 GiB) and waits for the result: text, errors, and the pictures the code shows (saved as PNG).
Runs go one at a time. Deepnote stops an idle machine after ~15 minutes; the first run after that starts it again
(about a minute). The plan is for study, not commercial use, and not a remote desktop.
"""
from __future__ import annotations

import asyncio
import base64
import time
from pathlib import Path
from typing import Any

import aiohttp

API = "https://api.deepnote.com/v2"
MACHINE = "lake"
PROJECT_NAME = "KARA"
DONE = ("success", "error", "internal_error", "stopped", "failed", "cancelled")
MAX_TIMEOUT_S = 1800


class DeepnoteError(RuntimeError):
    pass


def _id(r: dict[str, Any], *names: str) -> str:
    for n in ("id", *names):
        v = r.get(n)
        if v:
            return str(v)
    for v in r.values():  # {"project": {"id": ...}}
        if isinstance(v, dict) and v.get("id"):
            return str(v["id"])
    raise DeepnoteError(f"Deepnote не вернул id: {str(r)[:300]}")


def outputs_text(blocks: list[dict[str, Any]]) -> tuple[str, list[bytes], bool]:
    """Jupyter-style outputs of the snapshot's blocks → (text, PNG pictures, had an error)."""
    text, images, err = [], [], False
    for b in blocks or []:
        for o in b.get("outputs") or []:
            kind = o.get("output_type")
            if kind == "stream":
                t = o.get("text")
                text.append("".join(t) if isinstance(t, list) else str(t or ""))
            elif kind in ("execute_result", "display_data"):
                data = o.get("data") or {}
                if data.get("image/png"):
                    try:
                        images.append(base64.b64decode("".join(data["image/png"]) if isinstance(
                            data["image/png"], list) else data["image/png"]))
                    except ValueError:
                        pass
                elif "text/plain" in data:
                    t = data["text/plain"]
                    text.append(("".join(t) if isinstance(t, list) else str(t)) + "\n")
            elif kind == "error":
                err = True
                text.append(f"{o.get('ename', 'Error')}: {o.get('evalue', '')}\n")
    return "".join(text), images, err


class Deepnote:
    def __init__(self, key: str, db, api: str = API, poll: float = 3.0):
        self.key, self.db, self.api, self.poll = key, db, api.rstrip("/"), poll
        self.lock = asyncio.Lock()

    async def _req(self, http: aiohttp.ClientSession, method: str, path: str, body: dict | None = None) -> dict:
        async with http.request(method, self.api + path, json=body,
                                headers={"Authorization": f"Bearer {self.key}"}) as r:
            raw = await r.text()
            if r.status >= 400:
                raise DeepnoteError(f"Deepnote {method} {path.split('?')[0]}: HTTP {r.status} {raw[:300]}")
            try:
                return await r.json(content_type=None) if raw else {}
            except ValueError:
                return {}

    async def _ensure(self, http: aiohttp.ClientSession) -> tuple[str, str]:
        """The project «KARA», its notebook and its one code block (made once, ids kept in the db)."""
        project = self.db.get_setting("deepnote_project")
        notebook = self.db.get_setting("deepnote_notebook")
        block = self.db.get_setting("deepnote_block")
        if not project:
            project = _id(await self._req(http, "POST", "/projects", {"name": PROJECT_NAME}), "projectId")
            self.db.set_setting("deepnote_project", project)
            notebook = block = None
        if not notebook:
            notebook = _id(await self._req(http, "POST", "/notebooks", {"projectId": project, "name": "agent"}),
                           "notebookId")
            self.db.set_setting("deepnote_notebook", notebook)
            block = None
        if not block:
            block = _id(await self._req(http, "POST", "/blocks", {"notebookId": notebook, "type": "code",
                                                                  "content": "print('KARA')"}), "blockId")
            self.db.set_setting("deepnote_block", block)
        return notebook, block

    async def run(self, code: str, timeout: float = 900) -> dict[str, Any]:
        """Run Python on the 5 GB machine. → {"status", "text", "images": [png bytes], "error": bool, "seconds"}."""
        timeout = max(30.0, min(float(timeout), MAX_TIMEOUT_S))
        t0 = time.time()
        async with self.lock, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
            try:
                notebook, block = await self._ensure(http)
                await self._req(http, "PATCH", f"/blocks/{block}", {"content": code})
            except DeepnoteError as e:
                if "HTTP 404" not in str(e):
                    raise
                for k in ("deepnote_project", "deepnote_notebook", "deepnote_block"):  # deleted by hand: remake
                    self.db.set_setting(k, "")
                notebook, block = await self._ensure(http)
                await self._req(http, "PATCH", f"/blocks/{block}", {"content": code})
            run = _id(await self._req(http, "POST", "/runs", {"notebookId": notebook, "detached": True,
                                                              "machineType": MACHINE}), "runId")
            r: dict[str, Any] = {}
            while time.time() - t0 < timeout:
                r = await self._req(http, "GET", f"/runs/{run}?snapshotDelivery=blocks&fullOutputs=true")
                r = r.get("run") if isinstance(r.get("run"), dict) else r  # {"run": {...}}
                if str(r.get("status") or "").lower() in DONE and r.get("snapshotStatus") not in ("pending",
                                                                                                    "processing"):
                    break
                await asyncio.sleep(self.poll)
            else:
                return {"status": "timeout", "text": f"не уложилось в {int(timeout)} с (запуск {run})",
                        "images": [], "error": True, "seconds": round(time.time() - t0)}
        text, images, err = outputs_text(r.get("snapshotBlocks") or [])
        status = str(r.get("status") or "")
        return {"status": status, "text": text, "images": images, "error": err or status != "success",
                "seconds": round(time.time() - t0)}


def save_images(data_dir: str | Path, tag: str, images: list[bytes]) -> list[str]:
    if not images:
        return []
    out = Path(data_dir) / "projects" / f"{tag}-deepnote"
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, png in enumerate(images, 1):
        p = out / f"plot{i}.png"
        p.write_bytes(png)
        paths.append(str(p))
    return paths
