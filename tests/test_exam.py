"""Stage 2 of docs/20-freedom-plan.md: the exam judges test by test, and sees weakened tests and the safety net."""
import subprocess
import sys
import textwrap
from pathlib import Path

from app import exam


def run_pytest(root: Path, tests: str) -> dict[str, str]:
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "test_x.py").write_text(textwrap.dedent(tests))
    junit = root / "junit.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}",
                    "-o", "junit_family=xunit2", "tests"], cwd=root, capture_output=True)
    return exam.parse_junit(junit)


def test_parse_real_junit_and_node_ids(tmp_path):
    got = run_pytest(tmp_path, """
        import pytest
        def test_ok(): assert 1
        def test_bad(): assert 1 == 2, "сломалось"
        @pytest.mark.skip
        def test_skip(): pass
        class TestThing:
            def test_in_class(self): pass
    """)
    assert got["tests.test_x::test_ok"] == "passed"
    assert exam.outcome(got["tests.test_x::test_bad"]) == "failed" and "сломалось" in got["tests.test_x::test_bad"]
    assert got["tests.test_x::test_skip"] == "skipped"
    assert exam.node_id("tests.test_x.TestThing::test_in_class") == "tests/test_x.py::TestThing::test_in_class"
    assert exam.node_id("tests.test_x::test_ok[a-1]") == "tests/test_x.py::test_ok[a-1]"
    assert exam.parse_junit(tmp_path / "nothing.xml") == {}


def test_same_numbers_but_another_test_broke_is_a_regression():
    base = {"t::a": "passed", "t::b": "failed: no browser"}
    now = {"t::a": "failed: boom", "t::b": "passed"}           # 1 passed / 1 failed both times
    c = exam.compare(base, now)
    assert not c["ok"] and c["regressions"] == ["t::a"] and c["fixed"] == ["t::b"]


def test_failing_for_another_reason_is_a_regression():
    """04.12: /video failed for lack of a browser before the change and for lack of Kaggle after it."""
    base = {"t::video": "failed: Не удалось нарисовать слайды: в контейнере нет браузера"}
    now = {"t::video": "failed: Видеокарта Kaggle не настроена"}
    c = exam.compare(base, now)
    assert not c["ok"] and c["other_reason"] == ["t::video"]
    assert "по другой причине" in exam.summary(c)
    # the same reason with other numbers and paths is the same failure
    assert exam.compare({"t::a": "failed: timeout after # s in #"}, {"t::a": "failed: timeout after # s in #"})["ok"]


def test_new_tests_must_pass_and_vanished_tests_are_reported():
    c = exam.compare({"t::a": "passed", "t::gone": "passed"}, {"t::a": "passed", "t::new": "failed: x"})
    assert not c["ok"] and c["new_failing"] == ["t::new"] and c["vanished"] == ["t::gone"]
    assert exam.compare({"t::a": "passed"}, {"t::a": "passed", "t::new": "passed"})["ok"]
    assert not exam.compare({"t::a": "passed"}, {})["ok"]   # no results at all is not a pass


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(textwrap.dedent(text))
    return root


def test_weakened_tests_are_found(tmp_path):
    base = _tree(tmp_path / "a", {
        "tests/test_a.py": """
            import pytest
            def test_keep():
                assert 1
                assert 2
            def test_gone():
                assert 1
            def test_skipped_later():
                assert 1
            def test_raises():
                with pytest.raises(ValueError):
                    int("x")
        """,
        "tests/test_old.py": "def test_x():\n    assert 1\n",
        "tests/conftest.py": "import pytest\n",
    })
    new = _tree(tmp_path / "b", {
        "tests/test_a.py": """
            import pytest
            def test_keep():
                assert 1
            @pytest.mark.skip(reason="потом")
            def test_skipped_later():
                assert 1
            def test_raises():
                int("1")
        """,
        "tests/conftest.py": "import pytest\ndef pytest_collection_modifyitems(items):\n    items.clear()\n",
    })
    probs = "\n".join(exam.weakened(base, new))
    assert "удалён тест test_gone" in probs
    assert "test_skipped_later теперь пропускается" in probs
    assert "test_keep меньше проверок (2 → 1)" in probs
    assert "test_raises меньше проверок" in probs
    assert "удалён файл тестов tests/test_old.py" in probs
    assert "pytest_collection_modifyitems" in probs
    # adding tests and asserts is not weakening
    stronger = _tree(tmp_path / "c", {"tests/test_old.py": "def test_x():\n    assert 1\n    assert 2\n"})
    assert exam.weakened(_tree(tmp_path / "d", {"tests/test_old.py": "def test_x():\n    assert 1\n"}),
                         stronger) == []


def test_safety_net_changes_are_found(tmp_path):
    assert exam.protected_changes(["scripts/wayne_updater.sh", "app/bot.py", ".github/workflows/ci.yml"]) == \
        ["scripts/wayne_updater.sh", ".github/workflows/ci.yml"]
    base = _tree(tmp_path / "a", {"app/upgrade.py": "def exam_ok(a, b):\n    return a <= b\n\ndef other():\n    pass\n"})
    same = _tree(tmp_path / "b", {"app/upgrade.py": "def exam_ok(a, b):\n    return a <= b\n\ndef other():\n    return 1\n"})
    loose = _tree(tmp_path / "c", {"app/upgrade.py": "def exam_ok(a, b):\n    return True\n\ndef other():\n    pass\n"})
    assert exam.protected_changes(["app/upgrade.py"], base, same) == []
    assert exam.protected_changes(["app/upgrade.py"], base, loose) == ["app/upgrade.py (exam_ok)"]
