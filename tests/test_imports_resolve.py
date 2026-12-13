"""P58-37, third time (retro 1b-v-2): the editor's Pyright can't see a module made mid-session (Claude
Code's LSP client sends no `didChangeWatchedFiles`, anthropics/claude-code#85225), so every new file
flooded each edit with false "could not be resolved". Its `reportMissingImports` is off, and this is
the import check instead, in CI, where Pyright never ran: every absolute import in a tracked `.py`,
at module level or inside a function (some 337 that pytest's collection never executes, and the
hand-run `scripts/live_check`, `scripts/ui_check`), names a module that exists. Repo modules by
file, third-party ones by `importlib.util.find_spec` on the full dotted name. An import under
`except ImportError` / `ModuleNotFoundError` is optional by design and skipped."""
import ast
import importlib.util
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPTIONAL = {"ImportError", "ModuleNotFoundError"}


def _optional(tree: ast.AST) -> set[int]:
    """ids of the imports placed directly in a `try` whose handler catches an import failure by
    name (not everything under it: a nested function's imports are no fallback)."""
    out = set()
    for t in ast.walk(tree):
        if isinstance(t, ast.Try):
            caught = {n.id for h in t.handlers if h.type
                      for n in ast.walk(h.type) if isinstance(n, ast.Name)}
            if caught & OPTIONAL:
                out |= {id(s) for s in t.body if isinstance(s, ast.Import | ast.ImportFrom)}
    return out


def _repo_package(name: str) -> Path | None:
    first, *rest = name.split(".")
    for base in (ROOT, ROOT / "tests"):
        if (base / first).is_dir():
            path = base.joinpath(first, *rest)
            return path if path.is_dir() else None
    return None


def _from_names(node: ast.ImportFrom, path: str) -> list[str]:
    """What an ImportFrom needs: its module (relative ones from the file's package) and, from a
    repo package, each name as a submodule unless the package's __init__ defines it."""
    if node.level:
        pkg = Path(path).parent.parts[:len(Path(path).parent.parts) - (node.level - 1)]
        module = ".".join([*pkg, *([node.module] if node.module else [])])
    else:
        module = node.module or ""
    out = [module] if module else []
    if (pkg_dir := _repo_package(module)) is not None:
        init = (pkg_dir / "__init__.py").read_text() if (pkg_dir / "__init__.py").exists() else ""
        out += [f"{module}.{a.name}" for a in node.names if a.name != "*"
                and not re.search(rf"\b{re.escape(a.name)}\b", init)]
    return out


def _exists(name: str) -> bool:
    first, *rest = name.split(".")
    for base in (ROOT, ROOT / "tests"):   # pytest puts tests/ on the path (test_oracle)
        if (base / first).is_dir() or (base / f"{first}.py").is_file():
            path = base.joinpath(first, *rest)
            return not rest or path.is_dir() or path.with_suffix(".py").is_file()
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):   # a parent that isn't a package, or isn't there
        return False


def unresolved(src: str, path: str) -> list[str]:
    tree = ast.parse(src)
    skip = _optional(tree)
    out = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = _from_names(node, path)
        else:
            continue
        out += [f"{path}:{node.lineno} {n}" for n in names if not _exists(n)]
    return sorted(out)


def test_an_import_nothing_runs_still_has_to_resolve():
    assert unresolved("def f():\n    import nosuchpkg\n", "x.py") == ["x.py:2 nosuchpkg"]
    assert unresolved("from sqlalchemy.nope import x\n", "x.py") == ["x.py:1 sqlalchemy.nope"]
    # an ungated module: naming a gated one makes this a mutation caller, run where git lists nothing
    assert unresolved("from scripts.nosuch import x\nfrom evals.snapshot import x\n", "x.py") == [
        "x.py:1 scripts.nosuch"]
    assert unresolved("import sqlalchemy.engine\nfrom test_oracle import x\n", "x.py") == []
    assert unresolved("try:\n    import nosuchpkg\nexcept ImportError:\n    pass\n", "x.py") == []
    assert unresolved("try:\n    import nosuchpkg\nexcept Exception:\n    pass\n", "x.py") == ["x.py:2 nosuchpkg"]
    # a new sibling module, the P58-37 case; relative ones; a function inside an optional try
    assert unresolved("from scripts import nosuch, ledger\n", "x.py") == ["x.py:1 scripts.nosuch"]
    assert unresolved("from .nosuch import x\nfrom . import ledger\n", "scripts/x.py") == [
        "scripts/x.py:1 scripts.nosuch"]
    assert unresolved("try:\n    import yaml\n    def f():\n        import nosuchpkg\nexcept ImportError:\n"
                      "    pass\n", "x.py") == ["x.py:4 nosuchpkg"]


def test_every_import_in_the_repo_resolves():
    files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.py"], capture_output=True, text=True,
                           check=True).stdout.split()
    assert len(files) > 200   # no vacuous pass
    assert [u for f in files for u in unresolved((ROOT / f).read_text(), f)] == []
