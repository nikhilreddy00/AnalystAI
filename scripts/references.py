"""Who names a function, and whether a named check exists: the two reads the guard tables share
(docs/channels.md through tests/test_channels.py, the retro ledger's enforced-by, the prose audit).

Moved from tests/test_reader_guards.py and tests/test_retro_ledger.py in Part 6c-fixes-1b-v-2: a
table of callers kept as prose went stale (D1-38, 18 recurrences); kept as rows a test compares
with these, it can't."""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF = "scripts/references.py"   # its own strings name what it looks for
PLANTED_IN = "evals/run.py"      # where a test's planted code is added


def references(name: str, *, planted: str = "") -> set[tuple[str, str]]:
    """(file, innermost function) of every reference to `name` outside tests/, by name, by alias
    or by a string naming it inside a function (a getattr). A reference at module level is
    `(file, "<module>")`, its own file's too (an alias there reaches it by another name; review
    1b-v-2: the old exemption for the defining file hid nothing and would have hidden that).
    Untracked files count: a caller not yet `git add`ed is still a caller. `planted` is code added
    to evals/run.py."""
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.py"],
                           cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    assert files, "git lists no files here: this guard can't run in mutmut's copy (SOURCE_GUARDS)"
    found = set()
    for rel in files:
        if rel.startswith("tests/") or rel == SELF:
            continue
        src = (ROOT / rel).read_text() + (planted if rel == PLANTED_IN else "")
        if name not in src:
            continue
        tree = ast.parse(src)
        names = {name} | {a.asname for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                          for a in n.names if a.name == name and a.asname}

        def visit(node, where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                where = node.name
            named = ((isinstance(node, ast.Name) and node.id in names)
                     or (isinstance(node, ast.Attribute) and node.attr == name)
                     or (isinstance(node, ast.Constant) and node.value == name
                         and where is not None))
            if named:
                found.add((rel, where or "<module>"))
            for child in ast.iter_child_nodes(node):
                visit(child, where)
        visit(tree, None)
    return found


def missing_checks(refs: str) -> list[str]:
    """Each problem with a `; `-joined list of backticked checks (`path` or `path::name`): not
    backticked, no such file (a directory names no check), no such def in it. [] when every one
    exists."""
    out = []
    for ref in refs.split("; "):
        if not re.fullmatch(r"`[^`]+`", ref):
            out.append(f"not a `check`: {ref!r}")
            continue
        path, _, name = ref.strip("`").partition("::")
        name = name.split("[")[0]
        if not (ROOT / path).is_file():
            out.append(f"no {path}")
        elif name and not re.search(rf"\bdef {re.escape(name)}\b", (ROOT / path).read_text()):
            out.append(f"no {name} in {path}")
    return out
