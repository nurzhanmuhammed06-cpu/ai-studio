"""KARA's map of his own code (layer 1) and the files to read in full before a change (layer 2)."""
from pathlib import Path

from app import codemap

ROOT = Path(__file__).resolve().parents[1]


def make(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "core.py").write_text('"""Core: adds numbers.\n\nMore text."""\n\n\nclass Calc:\n'
                                              "    def add(self, a, b):\n        return a + b\n\n\n"
                                              "def helper():\n    pass\n")
    (tmp_path / "app" / "api.py").write_text('"""The API on top of core."""\nfrom . import core\n\n\n'
                                             "def serve():\n    return core.Calc()\n")
    (tmp_path / "app" / "other.py").write_text('"""Unrelated."""\nimport json\n')
    (tmp_path / "tests" / "test_core.py").write_text('"""Core works."""\nfrom app.core import Calc\n')
    (tmp_path / "tests" / "test_api.py").write_text('"""API works."""\nfrom app import api\n')
    (tmp_path / "AGENTS.md").write_text("rules")
    return tmp_path


def test_map_has_purpose_names_and_both_directions_of_imports(tmp_path):
    m = codemap.build_map(make(tmp_path))
    core = next(line for line in m.splitlines() if line.startswith("- app/core.py"))
    assert "Core: adds numbers." in core and "More text" not in core
    assert "Calc(add)" in core and "helper" in core and "← app/api" in core
    api = next(line for line in m.splitlines() if line.startswith("- app/api.py"))
    assert "→ app/core" in api and "app/__init__" not in api  # `from . import core` is core, not the package
    assert "- tests/test_core.py" in m and "проверяет: app/core" in m


def test_related_lists_guides_the_file_its_tests_deps_and_users(tmp_path):
    got = codemap.related(make(tmp_path), ["app/core.py"])
    assert got[:3] == ["AGENTS.md", "app/core.py", "tests/test_core.py"]
    assert "app/api.py" in got and "tests/test_api.py" not in got  # api imports core; api's test is not core's
    assert "app/other.py" not in got
    assert codemap.related(tmp_path, ["app/api.py"])[:3] == ["AGENTS.md", "app/api.py", "tests/test_api.py"]
    assert "app/core.py" in codemap.related(tmp_path, ["app/api.py"])
    assert codemap.related(tmp_path, ["app/new_file.py"]) == ["AGENTS.md"]  # a new file: just the guides


def test_the_real_map_fits_the_prompt():
    m = codemap.build_map(ROOT)
    assert "app/upgrade.py" in m and "app/codemap.py" in m
    assert len(m) < 60_000  # ~15k tokens: given to the planner in full every cycle
