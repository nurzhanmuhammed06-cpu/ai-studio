"""The self-improvement exam judged test by test (stage 2 of docs/20-freedom-plan.md).

Counting passed/failed tests let a change through when it broke one test that had been failing for another
reason (04.12: /video tests failed in the sandbox for lack of a browser before the change and for lack of
Kaggle after it — same numbers, the change shipped and /video broke). Here every test is compared by name:
- a regression is a test that passed before the change and does not pass now — the exam fails;
- a new test (not in the baseline) must pass;
- a test that failed before and passes now is a fix (reported, never required);
- a test that failed before and now fails for ANOTHER reason is a regression too: 04.12 the /video tests failed
  for lack of a browser before the change and for lack of Kaggle after it — by name alone that is
  "failed → failed", only the reason shows that the change broke /video.
Weakening the tests themselves (deleting a test, adding skip/xfail, dropping asserts, rewiring pytest) and
touching the safety net (the watchdog, the exam, the canary, the server's hands) are found here too: such a
change is not refused — the agents are free to make it — but it ships only after the owner's «Да».
"""
from __future__ import annotations

import ast
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

PASS = "passed"

# Files whose change needs the owner's «Да»: they are what makes the agents' freedom safe.
PROTECTED = ("scripts/wayne_updater.sh", "scripts/install_updater.sh", "scripts/bruce_host.sh", "app/exam.py",
             "app/host.py", "pytest.ini", ".github/")
# Functions of app/upgrade.py that form the exam, the review and the canary.
PROTECTED_FUNCS = {"app/upgrade.py": ("exam_ok", "patch_problems", "review_verdict", "failure_rate", "tick",
                                       "make_patch", "EXAM_SH", "SECRET_RE", "MAX_PATCH_LINES", "CANARY_S")}


def outcome(value: str) -> str:
    """"failed: reason" → "failed"."""
    return str(value).split(":", 1)[0]


def reason(value: str) -> str:
    return str(value).split(":", 1)[1].strip() if ":" in str(value) else ""


def _norm(text: str) -> str:
    """The reason a test failed, without what changes from run to run (numbers, paths, addresses, times)."""
    first = next((ln for ln in (text or "").splitlines() if ln.strip()), "")
    first = re.sub(r"0x[0-9a-f]+|/[\w./-]+|\d+(\.\d+)?", "#", first, flags=re.I)
    return re.sub(r"\s+", " ", first).strip()[:160]


def parse_junit(path: Path) -> dict[str, str]:
    """{test id: passed | skipped | "failed: reason" | "error: reason"} from pytest's --junitxml file;
    {} when there is none."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {}
    out: dict[str, str] = {}
    for case in root.iter("testcase"):
        cls, name = case.get("classname", ""), case.get("name", "")
        tid = f"{cls}::{name}" if cls else name
        bad = next((c for c in case if c.tag in ("failure", "error")), None)
        if bad is not None:
            kind = "failed" if bad.tag == "failure" else "error"
            out[tid] = f"{kind}: {_norm(bad.get('message') or bad.text or '')}"
        else:
            out[tid] = "skipped" if any(c.tag == "skipped" for c in case) else PASS
    return out


def node_id(test_id: str) -> str:
    """junit "tests.test_x::test_y[param]" → pytest node id "tests/test_x.py::test_y[param]"."""
    mod, _, name = test_id.partition("::")
    parts = mod.split(".")
    # classname may end with a test class: tests.test_x.TestThing
    for k in range(len(parts), 0, -1):
        if parts[k - 1].startswith("test_"):
            path = "/".join(parts[:k]) + ".py"
            rest = parts[k:]
            return "::".join([path, *rest, name])
    return test_id


def compare(base: dict[str, str], now: dict[str, str]) -> dict[str, Any]:
    bad = ("failed", "error")
    regressions = sorted(t for t, o in base.items() if t in now and outcome(o) == PASS and now[t] != PASS)
    other_reason = sorted(t for t, o in base.items() if t in now and outcome(o) in bad and outcome(now[t]) in bad
                          and reason(o) != reason(now[t]))
    vanished = sorted(t for t, o in base.items() if o == PASS and t not in now)
    new_failing = sorted(t for t, o in now.items() if t not in base and outcome(o) in bad)
    fixed = sorted(t for t, o in now.items() if outcome(base.get(t, "")) in bad and o == PASS)
    new_passing = sorted(t for t, o in now.items() if t not in base and o == PASS)
    return {"regressions": regressions, "other_reason": other_reason, "vanished": vanished,
            "new_failing": new_failing, "fixed": fixed, "new_passing": new_passing,
            "ok": bool(now) and not regressions and not new_failing and not other_reason}


def summary(c: dict[str, Any], limit: int = 12) -> str:
    lines = []
    for key, label in (("regressions", "сломались (прошли до правки)"), ("new_failing", "новые тесты не проходят"),
                       ("other_reason", "падают по другой причине, чем до правки"),
                       ("vanished", "пропали (были зелёными)"), ("fixed", "починились"),
                       ("new_passing", "новые зелёные тесты")):
        items = c.get(key) or []
        if items:
            lines.append(f"{label}: {len(items)}")
            lines += [f"  - {t}" for t in items[:limit]]
    return "\n".join(lines) or "тесты те же, ничего не изменилось"


# --- weakening the tests --------------------------------------------------------------------------------------
_SKIP = re.compile(r"\b(skip|skipif|xfail)\b")


def _test_funcs(src: str) -> dict[str, dict[str, Any]]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            decos = " ".join(ast.unparse(d) for d in node.decorator_list)
            body = ast.unparse(node)
            out[node.name] = {"asserts": sum(isinstance(n, ast.Assert) for n in ast.walk(node))
                              + body.count("pytest.raises"),
                              "skip": bool(_SKIP.search(decos)) or "pytest.skip(" in body or "pytest.xfail(" in body}
    return out


def _hooks(src: str) -> set[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("pytest_")}


def weakened(base: Path, new: Path) -> list[str]:
    """How the change makes the test suite less strict (empty: it does not)."""
    probs: list[str] = []
    base, new = Path(base), Path(new)
    for f in sorted((base / "tests").rglob("*.py")):
        rel = f.relative_to(base).as_posix()
        g = new / rel
        old_src = f.read_text(encoding="utf-8", errors="replace")
        if not g.exists():
            if _test_funcs(old_src):
                probs.append(f"удалён файл тестов {rel}")
            continue
        new_src = g.read_text(encoding="utf-8", errors="replace")
        if f.name == "conftest.py":
            added = _hooks(new_src) - _hooks(old_src)
            if added:
                probs.append(f"{rel}: новые хуки pytest {', '.join(sorted(added))} (могут менять итог тестов)")
        a, b = _test_funcs(old_src), _test_funcs(new_src)
        for name, info in a.items():
            if name not in b:
                probs.append(f"{rel}: удалён тест {name}")
            elif b[name]["skip"] and not info["skip"]:
                probs.append(f"{rel}: тест {name} теперь пропускается (skip/xfail)")
            elif b[name]["asserts"] < info["asserts"]:
                probs.append(f"{rel}: в тесте {name} меньше проверок ({info['asserts']} → {b[name]['asserts']})")
    return probs


def protected_changes(changed: list[str], base: Path | None = None, new: Path | None = None) -> list[str]:
    """Changed files (or parts of app/upgrade.py) that belong to the safety net."""
    out = [c for c in changed if any(c == p or (p.endswith("/") and c.startswith(p)) for p in PROTECTED)]
    if base is not None and new is not None:
        for rel, names in PROTECTED_FUNCS.items():
            if rel not in changed:
                continue
            a, b = _defs(Path(base) / rel), _defs(Path(new) / rel)
            touched = [n for n in names if a.get(n) != b.get(n)]
            if touched:
                out.append(f"{rel} ({', '.join(touched)})")
    return out


def _defs(path: Path) -> dict[str, str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return {}
    out = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[n.name] = ast.unparse(n)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    out[t.id] = ast.unparse(n)
    return out
