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


def _key(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _owner(node) -> str | None:
    """The name of what is read from: `roles` for `roles[...]`, `ctx.roles[...]`, `roles.get` and
    `in roles.keys()`."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("keys", "values", "items")):
        node = node.func.value
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def readers(field: str, of: str | None = None, *, files: list[str] | None = None,
            root: Path = ROOT) -> set[tuple[str, str, int]]:
    """(file, innermost function, line) of every read of `field` in product code: `x.field`,
    `x["field"]`, `x.get("field")`, `"field" in x`; `of`: only reads from an object so named (`roles`).
    D1-38 (Part 2-tools): who reads a field was a regex over a hand list of files
    (test_one_definition's SHARED: agents, guardrails, domain_pack), so a reader anywhere else,
    or split across lines, was never seen. Product is ledger's rule, .py only."""
    from scripts.ledger import product
    if files is None:
        files = subprocess.run(["git", "ls-files", "*.py"], cwd=root, capture_output=True,
                               text=True, check=True).stdout.split()
        assert files, "git lists no files here: this guard can't run in mutmut's copy (SOURCE_GUARDS)"
    found = set()
    for rel in files:
        if rel.startswith("tests/") or rel == SELF or not product(rel):
            continue
        src = (root / rel).read_text()
        if field not in src:
            continue

        def visit(node, where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                where = node.name
            read_of = None
            if isinstance(node, ast.Attribute) and node.attr == field and isinstance(node.ctx, ast.Load):
                read_of = node.value
            elif isinstance(node, ast.Subscript) and _key(node.slice) == field:
                read_of = node.value
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "get" and node.args and _key(node.args[0]) == field):
                read_of = node.func.value
            elif (isinstance(node, ast.Compare) and _key(node.left) == field
                  and isinstance(node.ops[0], (ast.In, ast.NotIn))):
                read_of = node.comparators[0]
            # `of` ends the owner's name, as the regex it replaced read (`pack_roles[...]`)
            if read_of is not None and (of is None or (_owner(read_of) or "").endswith(of)):
                found.add((rel, where or "<module>", node.lineno))
            for child in ast.iter_child_nodes(node):
                visit(child, where)
        visit(ast.parse(src), None)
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


if __name__ == "__main__":
    # a fix commit's `Readers:` line, from the AST (D1-38):
    #   uv run python scripts/references.py readers ended [--of roles]
    import argparse
    import sys
    sys.path.insert(0, str(ROOT))
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["readers"])
    ap.add_argument("field")
    ap.add_argument("--of", help="only reads from an object so named")
    args = ap.parse_args()
    got = sorted(readers(args.field, args.of))
    print("Readers: " + ("; ".join(f"{f}::{fn}" for f, fn in dict.fromkeys((f, fn) for f, fn, _ in got))
                         or "none"))
