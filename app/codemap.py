"""KARA's map of his own code, built without a model before every self-improvement cycle.

Layer 1: one line per file with its purpose (the docstring), its classes and functions, what it imports from
KARA and who imports it; the planner and the coding agent get the whole map, so a change is chosen and written
knowing the whole system, not only the files somebody happened to open.
Layer 2: for the files a change touches, the files it must read in full first: the guides (AGENTS.md,
docs/HANDOFF.md, SELF.md), the files themselves, what they import, what imports them and their tests.
"""
from __future__ import annotations

import ast
from pathlib import Path

CODE_DIRS = ("app", "scripts", "sandbox", "worker", "tests")
GUIDES = ("AGENTS.md", "docs/HANDOFF.md", "SELF.md")
MAX_NAMES = 14  # functions listed per file; the rest are counted


def _py_files(root: Path) -> list[Path]:
    out = []
    for d in CODE_DIRS:
        base = root / d
        if base.is_dir():
            out += [f for f in base.rglob("*.py") if "__pycache__" not in f.parts and ".upgrade" not in f.parts]
    return sorted(out)


def _module_of(rel: str) -> str:
    return rel[:-3].replace("/", ".").removesuffix(".__init__")


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError):
        return None


def _imports(tree: ast.Module, module: str, known: set[str]) -> set[str]:
    """KARA's own modules this one imports (relative imports resolved), as module names."""
    pkg = module.rsplit(".", 1)[0] if "." in module else ""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = pkg.split(".") if pkg else []
                parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
                head = ".".join(p for p in parts + ([node.module] if node.module else []) if p)
            else:
                head = node.module or ""
            subs = [f"{head}.{a.name}" if head else a.name for a in node.names]
            # `from app import bugs` uses app.bugs, not app/__init__: the package counts only for names defined in it
            names = subs + ([head] if not all(x in known for x in subs) else [])
        else:
            continue
        for n in names:
            while n:  # `from app import bugs` names app.bugs; `import app.x.y` names app.x.y
                if n in known and n != module:
                    found.add(n)
                    break
                n = n.rsplit(".", 1)[0] if "." in n else ""
    return found


def scan(root: str | Path) -> dict[str, dict]:
    """{rel path: {doc, lines, classes: [(name, [methods])], functions, imports: {rel}, used_by: {rel}}}."""
    root = Path(root)
    files = _py_files(root)
    rels = {f: f.relative_to(root).as_posix() for f in files}
    by_module = {_module_of(r): r for r in rels.values()}
    info: dict[str, dict] = {}
    for f, rel in rels.items():
        tree = _parse(f)
        text = f.read_text(encoding="utf-8", errors="replace")
        entry = {"doc": "", "lines": text.count("\n"), "classes": [], "functions": [], "imports": set(),
                 "used_by": set()}
        if tree is not None:
            doc = ast.get_docstring(tree) or ""
            entry["doc"] = " ".join(doc.split("\n\n")[0].split())
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    entry["classes"].append((node.name, [n.name for n in node.body if isinstance(
                        n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")]))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    entry["functions"].append(node.name)
            entry["imports"] = {by_module[m] for m in _imports(tree, _module_of(rel), set(by_module))}
        info[rel] = entry
    for rel, e in info.items():
        for dep in e["imports"]:
            info[dep]["used_by"].add(rel)
    return info


def _names(xs: list[str]) -> str:
    return ", ".join(xs[:MAX_NAMES]) + (f" …(+{len(xs) - MAX_NAMES})" if len(xs) > MAX_NAMES else "")


def _short(rels) -> str:
    return ", ".join(sorted(r.removesuffix(".py") for r in rels))


def build_map(root: str | Path, info: dict[str, dict] | None = None) -> str:
    """The whole code map as text. Code files in full detail; tests one line each (what they cover)."""
    info = info if info is not None else scan(root)
    out = ["# Карта кода KARA (собрана автоматически перед циклом)",
           "Формат: файл (строк) — назначение | классы(методы) | функции | импортирует → | ← кто использует"]
    tests = []
    for rel, e in info.items():
        if rel.startswith("tests/"):
            tests.append(f"- {rel} ({e['lines']}) — {e['doc'][:120]} | проверяет: "
                         f"{_short(i for i in e['imports'] if not i.startswith('tests/')) or '—'}")
            continue
        parts = [f"- {rel} ({e['lines']}) — {e['doc'][:220] or 'без описания'}"]
        if e["classes"]:
            parts.append("классы: " + "; ".join(f"{c}({_names(m)})" for c, m in e["classes"]))
        if e["functions"]:
            parts.append("функции: " + _names(e["functions"]))
        if e["imports"]:
            parts.append("→ " + _short(e["imports"]))
        users = [u for u in e["used_by"] if not u.startswith("tests/")]
        if users:
            parts.append("← " + _short(users))
        out.append(" | ".join(parts))
    if tests:
        out.append("\n## Тесты")
        out += tests
    return "\n".join(out)


def related(root: str | Path, files: list[str], info: dict[str, dict] | None = None, limit: int = 30) -> list[str]:
    """What must be read in full before changing `files`: the guides, the files, what they import, what imports
    them, and their tests. The files themselves and their tests come first; the list is cut at `limit`."""
    root = Path(root)
    info = info if info is not None else scan(root)
    named = [f.strip().lstrip("./") for f in files if f and f.strip()]
    first, own, deps, users, tests = [], [], [], [], []
    for f in named:
        if f in info or (root / f).is_file():
            first.append(f)
        e = info.get(f)
        if not e:
            continue
        deps += sorted(e["imports"])
        for u in sorted(e["used_by"]):
            (tests if u.startswith("tests/") else users).append(u)
        guess = f"tests/test_{Path(f).stem}.py"
        if guess in info:
            own.append(guess)
    seen, out = set(), []
    for f in [g for g in GUIDES if (root / g).is_file()] + first + own + deps + tests + users:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out[:limit]
