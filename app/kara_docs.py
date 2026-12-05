"""KARA's full documentation and code for every model that wants to read it (the owner, 05.12.2026: «если модель
захочет, то сможет прочитать полную документацию и все файлы KARA»).

At startup a read-only copy of KARA's own files goes into the sandbox's shared folder (projects/_kara, seen in
the sandbox as /work/_kara): the docs, AGENTS.md, the code (app, scripts, worker, tests, sandbox, deploy…), the
model list, plus INDEX.md — where to start and a one-line map of every module (app/codemap.py). Every model
with a terminal reads it with cat / grep: the CLI agents through their `run` tool, the free models in chat
through <run>, the free-model coder through its "run" tool.

No secrets get there: only files of the repository, never .env, keys, certificates or the data folder's
private files; every text is also passed through monitor.mask, which hides the values of the keys KARA knows.
It is a copy: a model writing into it changes nothing in KARA, and the next start replaces it.
"""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from . import monitor

log = logging.getLogger(__name__)

SANDBOX_PATH = "/work/_kara"
DIRS = ("app", "docs", "scripts", "worker", "tests", "sandbox", "deploy", "desktop", "ops", "azure", "data")
FILES = ("AGENTS.md", "SELF.md", "README.md", "CLAUDE.md", "docker-compose.yml", "Dockerfile", "requirements.txt",
         "requirements-dev.txt", "pytest.ini")
TEXT_EXT = {".py", ".md", ".yaml", ".yml", ".json", ".txt", ".sh", ".js", ".html", ".css", ".toml", ".ini",
            ".cfg", ".ps1", ".service", ".conf", ".xml", ".csv", ""}
DATA_EXT = {".yaml", ".yml", ".md"}  # the data folder: only the model list, resources and notes
SKIP_PARTS = {"__pycache__", ".git", "node_modules", ".venv", ".pytest_cache", ".upgrade"}
SECRET_NAME = re.compile(r"(^\.env)|(\.(key|pem|p12|pfx|age|kdbx)$)|(^id_(rsa|ed25519|ecdsa))|credentials|"
                         r"(^|[_.-])secrets?([_.-]|$)", re.I)
MAX_FILE = 600_000


def allowed(rel: Path) -> bool:
    if any(p in SKIP_PARTS for p in rel.parts) or SECRET_NAME.search(rel.name):
        return False
    ext = rel.suffix.lower()
    if rel.parts[0] == "data":
        return ext in DATA_EXT
    return ext in TEXT_EXT or rel.name in ("Dockerfile", "Caddyfile")


def index_text(src: Path, files: list[str]) -> str:
    from . import codemap
    try:
        cmap = codemap.build_map(src)
    except Exception:  # noqa: BLE001 — the index still lists the files
        cmap = ""
    docs = sorted(f for f in files if f.startswith("docs/"))
    return (
        "# KARA: полная документация и код (копия только для чтения, без секретов)\n\n"
        "Начни с: AGENTS.md (правила для агентов), docs/HANDOFF.md (архитектура и история), "
        "data/models.yaml (модели), app/ (код), tests/ (тесты).\n"
        "Искать: `grep -rn 'слово' " + SANDBOX_PATH + "`; читать: `cat " + SANDBOX_PATH + "/путь`.\n\n"
        "## Документы\n" + "\n".join(f"- {d}" for d in docs) + "\n\n"
        "## Карта кода\n" + cmap + f"\n\n## Все файлы ({len(files)})\n" + "\n".join(files) + "\n")


def snapshot(src: Path, dest: Path) -> int:
    """Copy KARA's files from `src` into `dest` (replacing the old copy); the number of files copied."""
    src, dest = Path(src), Path(dest)
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    copied: list[str] = []
    roots = [src / d for d in DIRS if (src / d).is_dir()] + [src / f for f in FILES if (src / f).is_file()]
    for r in roots:
        for f in ([r] if r.is_file() else sorted(r.rglob("*"))):
            if not f.is_file() or f.is_symlink():
                continue
            rel = f.relative_to(src)
            if not allowed(rel) or f.stat().st_size > MAX_FILE:
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            out = tmp / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(monitor.mask(text), encoding="utf-8")
            copied.append(rel.as_posix())
    (tmp / "INDEX.md").write_text(monitor.mask(index_text(src, copied)), encoding="utf-8")
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return len(copied)


def refresh(src: Path, projects_dir: Path) -> None:
    try:
        n = snapshot(src, Path(projects_dir) / "_kara")
        log.info("KARA docs for the models: %d files in %s", n, SANDBOX_PATH)
    except Exception:  # noqa: BLE001 — never block the start
        log.exception("KARA docs snapshot failed")


NOTE = (f"Полная документация и весь код KARA (копия только для чтения, без секретов) — в папке {SANDBOX_PATH} "
        f"(начни с {SANDBOX_PATH}/INDEX.md; ищи `grep -rn`). Читай, если нужно понять, как устроена KARA.")
