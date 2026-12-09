"""Weakened tests and missing proof on a branch, read from git by AST (Part 6c-fixes-1b-v-1).

    uv run python scripts/push_checks.py evidence <head>   # exit 1 with what to paste, or 0

Tan ("All Code Is Slop (Except Mine)", AI Engineer 2026): agents write tests that pass on their own
bugs; in 1b-2 a Retry-After test compared against the same wrong number it checked. So a change
to a check that was already there is free only when it is on the list below; any other needs a
reason line the branch adds to a `docs/proof/<part>/README.md` `## Tests changed` section, which
the reviewers read. Product code is shown working (that folder's files) before it is trusted, and
every branch says which PR it follows (docs/follows.md: the revert-or-fix rate reads it).

Free (an allow list): an identical check, a new check, an assert's message, a longer string on
the needle side of `in`, an operand added to an `and`, a function moved with an identical body.
Findings, by kind: deleted · check removed · check changed · expected value changed (an exact
comparison's literal: the Retry-After class, said why) · decorator changed · early exit ·
module skip · pytest options · file deleted.
"""
from __future__ import annotations

import ast
import difflib
import posixpath
import re
import subprocess
import tomllib

from scripts.ledger import product

TEST_FILES = re.compile(r"^(tests/.*|.*\.(test|spec)\.[jt]sx?|frontend/e2e/.*)$")
EXITS = {"skip", "xfail", "importorskip"}
PROOF = re.compile(r"^docs/proof/[^/]+/README\.md$")
REASON = re.compile(r"^- `(?P<key>[^`]+)` \((?P<kind>[^)]+)\): (?P<why>\S.*)$")
LINK = re.compile(r"\]\(([^)\s]+)\)")
FOLLOWS = "docs/follows.md"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _show(rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def _exists(rev: str, path: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{rev}:{path}"], capture_output=True).returncode == 0


# ---- what a function checks ------------------------------------------------------------------

def _pytest_call(node: ast.AST, names: set[str] | None = None) -> str | None:
    """`pytest.<name>(...)` → name."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest"
            and (names is None or node.func.attr in names)):
        return node.func.attr
    return None


def _body_nodes(fn: ast.AST):
    """Every node of a function, not inside a nested def, class or lambda (their own units)."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield n
        stack.extend(ast.iter_child_nodes(n))


def _checks(fn: ast.AST) -> list[ast.AST]:
    """A function's checks in source order: assert tests (the message is free), pytest.raises /
    warns contexts, and the other pytest.* calls that are not early exits."""
    found = []
    for n in _body_nodes(fn):
        if isinstance(n, ast.Assert):
            found.append(n.test)
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            found.extend(i.context_expr for i in n.items if _pytest_call(i.context_expr))
        elif (name := _pytest_call(n)) and name not in EXITS | {"raises", "warns", "approx", "param"}:
            found.append(n)
    return sorted(found, key=lambda n: (n.lineno, n.col_offset))


def _exits(fn: ast.AST) -> int:
    return sum(1 for n in _body_nodes(fn) if isinstance(n, ast.Return) or _pytest_call(n, EXITS))


def _literal(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False


def _only_values(a: ast.AST, b: ast.AST) -> bool:
    """True when two expressions differ only in literal values outside keyword arguments (a
    keyword's literal is a tolerance or a pattern, `abs=`, `match=`: never an expected value)."""
    if ast.dump(a) == ast.dump(b) or (_literal(a) and _literal(b)):
        return True
    if type(a) is not type(b):
        return False
    for field in a._fields:
        x, y = getattr(a, field, None), getattr(b, field, None)
        if isinstance(a, ast.Call) and field == "keywords":
            if [ast.dump(k) for k in x] != [ast.dump(k) for k in y]:
                return False
        elif isinstance(x, list):
            if len(x) != len(y) or not all(
                    _only_values(p, q) if isinstance(p, ast.AST) else p == q for p, q in zip(x, y)):
                return False
        elif isinstance(x, ast.AST):
            if not isinstance(y, ast.AST) or not _only_values(x, y):
                return False
        elif x != y:
            return False
    return True


SEVERITY = ["expected value changed", "check changed", "check removed"]


def _kinds(old: list[ast.AST], new: list[ast.AST]) -> set[str]:
    """Align two lists of checks (or one `and`'s operands): a deleted one is removed, an added
    one free, a replaced one judged as a pair."""
    out = set()
    a, b = [ast.dump(x) for x in old], [ast.dump(x) for x in new]
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "delete":
            out.add("check removed")
        elif tag == "replace":
            for k in range(i2 - i1):
                if j1 + k < j2:
                    if kind := _pair_kind(old[i1 + k], new[j1 + k]):
                        out.add(kind)
                else:
                    out.add("check removed")
    return out


def _and(node: ast.AST) -> list[ast.AST]:
    return node.values if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) else [node]


def _pair_kind(old: ast.AST, new: ast.AST) -> str | None:
    """None when `new` is a free change of `old`, else the finding's kind."""
    if len(_and(old)) > 1 or len(_and(new)) > 1:   # `a and b`: each operand on its own
        return max(_kinds(_and(old), _and(new)), default=None, key=SEVERITY.index)
    if (isinstance(old, ast.Compare) and isinstance(new, ast.Compare) and len(old.ops) == len(new.ops) == 1
            and type(old.ops[0]) is type(new.ops[0])):
        (ol, orr), (nl, nr), op = (old.left, old.comparators[0]), (new.left, new.comparators[0]), old.ops[0]
        # a longer string on the needle side of `in` asks for more
        if (isinstance(op, ast.In) and ast.dump(orr) == ast.dump(nr)
                and isinstance(ol, ast.Constant) and isinstance(nl, ast.Constant)
                and isinstance(ol.value, str) and isinstance(nl.value, str) and ol.value in nl.value):
            return None
        # an exact comparison's expected value: neither looser nor tighter, said why
        if isinstance(op, (ast.Eq, ast.Is)) and _only_values(ol, nl) and _only_values(orr, nr):
            return "expected value changed"
    return "check changed"


def _compare(old_fn: ast.AST, new_fn: ast.AST) -> set[str]:
    kinds = _kinds(_checks(old_fn), _checks(new_fn))
    if [ast.dump(x) for x in old_fn.decorator_list] != [ast.dump(x) for x in new_fn.decorator_list]:
        kinds.add("decorator changed")
    if _exits(new_fn) > _exits(old_fn):
        kinds.add("early exit")
    return kinds


# ---- per file --------------------------------------------------------------------------------

def _functions(tree: ast.Module) -> dict[str, ast.AST]:
    out = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[n.name] = n
        elif isinstance(n, ast.ClassDef):
            out.update({f"{n.name}.{m.name}": m for m in n.body
                        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))})
    return out


def _module_skips(tree: ast.Module) -> list[str]:
    """Module-level statements that skip the file: `pytestmark = …`, `pytest.importorskip(…)`."""
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        targets = getattr(n, "targets", None) or [getattr(n, "target", None)]
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) or \
                any(_pytest_call(x, EXITS) for x in ast.walk(n)):
            out.append(ast.dump(n))
    return out


def _body(fn: ast.AST) -> str:
    return "".join(ast.dump(x) for x in fn.decorator_list + fn.body)


def _pytest_options(rev: str) -> dict:
    text = _show(rev, "pyproject.toml")
    return tomllib.loads(text).get("tool", {}).get("pytest", {}) if text else {}


def findings(base: str, head: str) -> list[tuple[str, str]]:
    """(key, kind) for each change to a test that was already there and is not on the free list.
    A renamed file only maps its old path to the new one: its tests are still compared one by one."""
    out: set[tuple[str, str]] = set()
    head_bodies: dict[str, set[str]] = {}   # a function's name → its bodies in the branch's files
    pairs = []
    for row in (ln.split("\t") for ln in git("diff", "--name-status", "-M", f"{base}...{head}").splitlines()):
        status, old_path, new_path = row[0], row[1], row[-1]
        if status.startswith("D"):
            if TEST_FILES.match(old_path):
                out.add((old_path, "file deleted"))
            continue
        if new_path == "pyproject.toml" and _pytest_options(base) != _pytest_options(head):
            out.add(("pyproject.toml::tool.pytest", "pytest options"))
        if not (new_path.startswith("tests/") and new_path.endswith(".py")):
            continue
        new_tree = ast.parse(_show(head, new_path) or "")
        for name, fn in _functions(new_tree).items():
            head_bodies.setdefault(name.split(".")[-1], set()).add(_body(fn))
        if status.startswith(("M", "R")):
            pairs.append((old_path, new_path, ast.parse(_show(base, old_path) or ""), new_tree))
    for old_path, new_path, old_tree, new_tree in pairs:
        if _module_skips(old_tree) != _module_skips(new_tree):
            out.add((f"{new_path}::<module>", "module skip"))
        new_fns = _functions(new_tree)
        for name, fn in _functions(old_tree).items():
            if name in new_fns:
                out.update((f"{new_path}::{name}", k) for k in _compare(fn, new_fns[name]))
            elif _body(fn) not in head_bodies.get(name.split(".")[-1], set()):
                out.add((f"{old_path}::{name}", "deleted"))
    return sorted(out)


# ---- the whole check -------------------------------------------------------------------------

def _added_lines(base: str, head: str, path: str) -> set[int]:
    out = set()
    for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", git("diff", "-U0", f"{base}...{head}", "--", path), re.M):
        start = int(m[1])
        out.update(range(start, start + (int(m[2]) if m[2] is not None else 1)))
    return out


def added_reasons(base: str, head: str, readmes: list[str]) -> list[tuple[str, str]]:
    """(key, kind) of each reason line this branch added inside a `## Tests changed` section:
    an older README's lines explain nothing here (a later branch may edit it)."""
    out = []
    for path in readmes:
        added, section = _added_lines(base, head, path), False
        for i, line in enumerate((_show(head, path) or "").splitlines(), 1):
            if line.startswith("## "):
                section = line.strip() == "## Tests changed"
            elif section and i in added and (m := REASON.match(line)):
                out.append((m["key"], m["kind"]))
    return out


def _covers(reason: tuple[str, str], finding: tuple[str, str]) -> bool:
    key, kind = reason
    return kind == finding[1] and (key == finding[0] or (
        key.endswith("::*") and finding[0].split("::")[0] == key[:-3]))


def _proof(base: str, head: str, code: list[str], readmes: list[str]) -> list[str]:
    """Product code changed: a README changed here links a file in its own folder, every link
    resolves, and it changed after the last product commit (by ancestry, never by date)."""
    linked = []
    for path in readmes:
        folder = path.rsplit("/", 1)[0]
        links = [x for x in LINK.findall(_show(head, path) or "") if not re.match(r"[a-z]+:|#", x)]
        bad = [x for x in links if not ((p := posixpath.normpath(f"{folder}/{x.split('#')[0]}"))
                                        .startswith(folder + "/") and _exists(head, p))]
        if bad:
            return [f"broken link: {path} → {b}" for b in bad]
        if links:
            linked.append(path)
    if not linked:
        return [f"no proof: product files changed ({', '.join(code[:3])}{' …' if len(code) > 3 else ''}) "
                "and no docs/proof/<part>/README.md changed here links a file in its own folder"]
    last_code = git("log", "-1", "--format=%H", f"{base}..{head}", "--", *code).strip()
    for path in linked:
        last_proof = git("log", "-1", "--format=%H", f"{base}..{head}", "--", path).strip()
        if subprocess.run(["git", "merge-base", "--is-ancestor", last_code, last_proof]).returncode == 0:
            return []
    return [f"stale proof: {linked[0]} last changed before the product change {last_code[:7]}"]


def check(head: str, pull_request: bool, base: str | None = None) -> list[str]:
    """What stops this branch, in words, or []. The base is where `head` left origin/main, so a
    main that moved on since never reads as this branch's change (CI checks out a merge commit:
    it passes the PR's own head). `base` is given only to replay a merged PR's range."""
    base = base or git("merge-base", head, "origin/main").strip()
    if not git("rev-list", f"{base}..{head}").strip():   # main itself, the nightly, a dispatch
        return [f"empty range: {head[:7]} has nothing past origin/main"] if pull_request else []
    rows = [ln.split("\t") for ln in git("diff", "--name-status", f"{base}...{head}").splitlines()]
    readmes = [r[-1] for r in rows if not r[0].startswith("D") and PROOF.match(r[-1])]
    fs, reasons = findings(base, head), added_reasons(base, head, readmes)
    problems = [f"- `{k}` ({kind}): <why>" for k, kind in fs if not any(_covers(r, (k, kind)) for r in reasons)]
    problems += [f"reason with no finding: `{k}` ({kind})" for k, kind in reasons
                 if not any(_covers((k, kind), f) for f in fs)]
    if code := sorted({p for r in rows for p in r[1:] if product(p)}):
        problems += _proof(base, head, code, readmes)
    added = git("diff", "-U0", f"{base}...{head}", "--", FOLLOWS).splitlines()
    if not any(a.startswith("+| ") and not a.startswith(("+| branch ", "+|---")) for a in added):
        problems.append(f"no follows row: add `| <branch> | #<PR it follows> or — | "
                        f"feature/fix/retro/proof/revert |` to {FOLLOWS}")
    return problems
