"""The owner (05.12.2026): «если модель захочет, то сможет прочитать полную документацию и все файлы KARA».
A read-only copy of KARA's files for the sandbox (/work/_kara) — without a single secret."""
from pathlib import Path

from app import kara_docs, monitor

ROOT = Path(__file__).resolve().parents[1]


def test_the_copy_has_the_docs_and_code_but_no_secrets(tmp_path, monkeypatch):
    src = tmp_path / "kara"
    (src / "app").mkdir(parents=True)
    (src / "docs").mkdir()
    (src / "data").mkdir()
    (src / "app" / "x.py").write_text('"""A module."""\nKEY = "sk-live-123456789"\n')
    (src / "docs" / "HANDOFF.md").write_text("# Архитектура")
    (src / "AGENTS.md").write_text("правила")
    (src / "data" / "models.yaml").write_text("providers: {}")
    (src / "data" / "studio.db").write_bytes(b"SQLite private")
    (src / "data" / "notes.txt").write_text("private")
    for secret in (".env", ".env.local", "server.key", "id_ed25519", "secrets.json"):
        (src / "app" / secret).write_text("TOKEN=sk-live-123456789")
    monkeypatch.setattr(monitor, "SECRETS", ["sk-live-123456789"])
    dest = tmp_path / "projects" / "_kara"
    dest.mkdir(parents=True)
    (dest / "stale.txt").write_text("old")
    n = kara_docs.snapshot(src, dest)
    files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert files == ["AGENTS.md", "INDEX.md", "app/x.py", "data/models.yaml", "docs/HANDOFF.md"] and n == 4
    every = "".join(p.read_text() for p in dest.rglob("*") if p.is_file())
    assert "sk-live-123456789" not in every  # the key's value masked even inside code
    index = (dest / "INDEX.md").read_text()
    assert "docs/HANDOFF.md" in index and "app/x.py" in index and "A module." in index


def test_kara_itself_fits_and_every_model_is_told_where_it_is(tmp_path):
    n = kara_docs.snapshot(ROOT, tmp_path / "_kara")
    assert n > 100 and (tmp_path / "_kara" / "docs" / "HANDOFF.md").exists()
    assert (tmp_path / "_kara" / "app" / "kara_docs.py").exists()
    assert (tmp_path / "_kara" / "app" / "tts_errors.py").exists()
    assert not list((tmp_path / "_kara").rglob(".env*"))
    from app import coder, manager, sandbox_mcp
    for text in (manager.TERMINAL_RULES, coder.SYSTEM, sandbox_mcp.TOOL["description"]):
        assert "/work/_kara" in text
