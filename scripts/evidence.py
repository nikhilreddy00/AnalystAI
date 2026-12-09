"""Weakened tests and missing proof on a branch, read from git by AST (Part 6c-fixes-1b-v-1).

    uv run python scripts/push_checks.py evidence <head>   # exit 1 with what to paste, 2 unreadable, or 0

Tan ("All Code Is Slop (Except Mine)", AI Engineer 2026): agents write tests that pass on their own
bugs; in 1b-2 a Retry-After test compared against the same wrong number it checked. So a change
to a check that was already there is free only when it is on the list below; any other needs a
reason line the branch adds to a `docs/proof/<part>/README.md` `## Tests changed` section, which
the reviewers read. Product code is shown working (a file in that folder the branch added) before
it is trusted, and every branch says which PR it follows (docs/follows.md: the revert-or-fix rate).

Free (an allow list): an identical check under the same if/for/while/with/try headers, a new
check, an assert's message, a longer string on the needle side of `in`, an operand added to an
`and`, a parametrize case added, a test moved with an identical body to where pytest still
collects it as a test, new expected data. Findings, by kind: deleted · file deleted · check
removed · check changed · expected value changed (an exact comparison's literal, or expected data
a test or an eval case reads: the Retry-After class, said why) · decorator changed · early exit ·
module skip · pytest options.
"""
from __future__ import annotations

import ast
import difflib
import posixpath
import re
import subprocess
import tomllib

from scripts.ledger import product

TS_TEST = re.compile(r"(^frontend/e2e/|\.(test|spec)\.[jt]sx?$)")
DATA = re.compile(r"^(tests/.*(?<!\.py)|evals/cases/.*)$")   # expected values a test or a case reads
INI = ("pytest.ini", "tox.ini", "setup.cfg")
EXITS = {"skip", "xfail", "importorskip"}
SKIP_NAMES = {"pytestmark", "collect_ignore", "collect_ignore_glob"}
PROOF = re.compile(r"^docs/proof/[^/]+/README\.md$")
REASON = re.compile(r"^- `(?P<key>[^`]+)` \((?P<kind>[^)]+)\): (?P<why>\S.*)$")
PLACEHOLDER = "<why>"
LINK = re.compile(r"\]\(([^)\s]+)\)")
FOLLOWS = "docs/follows.md"
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
BLOCKS = ("body", "orelse", "finalbody", "handlers", "cases")


class Unreadable(Exception):
    """A file the check must read and can't: the push stops in words, never passes."""


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _show(rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def _exists(rev: str, path: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{rev}:{path}"], capture_output=True).returncode == 0


def changes(base: str, head: str) -> list[tuple[str, str, str]]:
    """(status letter, old path, new path) of each file the branch changed, renames paired; -z so
    a path git would quote (non-ASCII, a tab) reads as itself."""
    fields, out = git("diff", "--name-status", "-z", "-M", f"{base}...{head}").split("\0"), []
    i = 0
    while i < len(fields) - 1:
        status = fields[i]
        if status[0] in "RC":
            out.append((status[0], fields[i + 1], fields[i + 2]))
            i += 3
        else:
            out.append((status[0], fields[i + 1], fields[i + 1]))
            i += 2
    return out


def _parse(rev: str, path: str) -> ast.Module:
    try:
        return ast.parse(_show(rev, path) or "")
    except (SyntaxError, ValueError) as e:
        raise Unreadable(f"{path} at {rev[:7]} can't be parsed: {e}") from e


# ---- what pytest collects --------------------------------------------------------------------

def collected(path: str) -> bool:
    name = posixpath.basename(path)
    return path.startswith("tests/") and (re.fullmatch(r"test_.*\.py|.*_test\.py", name) is not None)


def _role(path: str, qualname: str) -> str:
    *cls, name = qualname.split(".")
    is_test = collected(path) and name.startswith("test") and all(c.startswith("Test") for c in cls)
    return "test" if is_test else "helper"


def _file_role(path: str) -> str | None:
    if collected(path):
        return "test file"
    if TS_TEST.search(path):
        return "ts test"
    return "tests helper" if path.startswith("tests/") and path.endswith(".py") else None


# ---- what a function checks ------------------------------------------------------------------

def _pytest_call(node: ast.AST, names: set[str] | None = None) -> str | None:
    """`pytest.<name>(...)` → name."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest"
            and (names is None or node.func.attr in names)):
        return node.func.attr
    return None


def _head(node: ast.AST) -> str:
    """A block statement without its blocks: the condition, loop, context or handlers a check sits under."""
    if isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
        return "".join(ast.dump(h.type) if h.type else "bare" for h in node.handlers)
    return "".join(ast.dump(v) if isinstance(v, ast.AST) else "".join(ast.dump(x) for x in v)
                   for f, v in ast.iter_fields(node) if f not in BLOCKS and isinstance(v, (ast.AST, list)))


def _nodes(fn: ast.AST) -> list[tuple[tuple[str, ...], ast.AST]]:
    """(the block headers above it, node) for every node of a function, in source order, not inside
    a nested def, class or lambda (their own units)."""
    out = []

    def visit(node: ast.AST, ctx: tuple[str, ...]) -> None:
        for field, value in ast.iter_fields(node):
            for kid in value if isinstance(value, list) else [value]:
                if not isinstance(kid, ast.AST) or isinstance(kid, SCOPES):
                    continue
                c = ctx + (f"{type(node).__name__}.{field}:{_head(node)}",) \
                    if field in BLOCKS and node is not fn else ctx
                out.append((c, kid))
                visit(kid, c)
    visit(fn, ())
    return sorted(out, key=lambda p: (getattr(p[1], "lineno", 0), getattr(p[1], "col_offset", 0)))


def _checks(fn: ast.AST) -> list[tuple[tuple[str, ...], ast.AST]]:
    """A function's checks in source order, each with its block headers: assert tests (the message
    is free), pytest.raises / warns contexts, the other pytest.* calls that are not early exits."""
    found = []
    for ctx, n in _nodes(fn):
        if isinstance(n, ast.Assert):
            found.append((ctx, n.test))
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            found.extend((ctx, i.context_expr) for i in n.items if _pytest_call(i.context_expr))
        elif (name := _pytest_call(n)) and name not in EXITS | {"raises", "warns", "approx", "param"}:
            found.append((ctx, n))
    return found


def _first_exit(fn: ast.AST) -> tuple[int, int]:
    """(checks before the first exit, checks in all): an exit is a return or pytest.skip / xfail /
    importorskip; one with no check after it skips nothing."""
    checks = {id(n) for _, n in _checks(fn)}
    seen, first = 0, None
    for _, n in _nodes(fn):
        if first is None and (isinstance(n, ast.Return) or _pytest_call(n, EXITS)):
            first = seen
        seen += id(n) in checks
    return (seen if first is None else first, seen)


def _early_exit(old_fn: ast.AST, new_fn: ast.AST) -> bool:
    (old_at, _), (new_at, new_total) = _first_exit(old_fn), _first_exit(new_fn)
    return new_at < old_at and new_at < new_total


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


def _kinds(old: list, new: list) -> set[str]:
    """Align two lists of (headers, check) (or one `and`'s operands, headers empty): a deleted one
    is removed, an added one free, a replaced one judged as a pair."""
    out = set()
    a = [(c, ast.dump(x)) for c, x in old]
    b = [(c, ast.dump(x)) for c, x in new]
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "delete":
            out.add("check removed")
        elif tag == "replace":
            for k in range(i2 - i1):
                if j1 + k >= j2:
                    out.add("check removed")
                elif old[i1 + k][0] != new[j1 + k][0]:   # moved under another if/for/with/try
                    out.add("check changed")
                elif kind := _pair_kind(old[i1 + k][1], new[j1 + k][1]):
                    out.add(kind)
    return out


def _and(node: ast.AST) -> list:
    vals = node.values if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) else [node]
    return [((), v) for v in vals]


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


def _more_cases(old: ast.AST, new: ast.AST) -> bool:
    """`@pytest.mark.parametrize(names, [..])` that keeps every old case, in order, and adds some."""
    if not (isinstance(old, ast.Call) and isinstance(new, ast.Call) and ast.dump(old.func) == ast.dump(new.func)
            and ast.unparse(old.func).endswith("mark.parametrize") and len(old.args) == len(new.args) == 2
            and ast.dump(old.args[0]) == ast.dump(new.args[0])
            and [ast.dump(k) for k in old.keywords] == [ast.dump(k) for k in new.keywords]
            and isinstance(old.args[1], (ast.List, ast.Tuple)) and isinstance(new.args[1], (ast.List, ast.Tuple))):
        return False
    a, b = [ast.dump(x) for x in old.args[1].elts], [ast.dump(x) for x in new.args[1].elts]
    it = iter(b)
    return all(x in it for x in a)


def _decorators_free(old: list[ast.AST], new: list[ast.AST]) -> bool:
    return len(old) == len(new) and all(
        ast.dump(x) == ast.dump(y) or _more_cases(x, y) for x, y in zip(old, new))


def _compare(old_fn: ast.AST, new_fn: ast.AST) -> set[str]:
    kinds = _kinds(_checks(old_fn), _checks(new_fn))
    if not _decorators_free(old_fn.decorator_list, new_fn.decorator_list):
        kinds.add("decorator changed")
    if _early_exit(old_fn, new_fn):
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


def _classes(tree: ast.Module) -> dict[str, list[str]]:
    """Each class's decorators and its body's `pytestmark`: what skips every test in it."""
    return {n.name: [ast.dump(d) for d in n.decorator_list] + [
        ast.dump(s) for s in n.body if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign))
        and any(isinstance(t, ast.Name) and t.id in SKIP_NAMES for t in _targets(s))]
        for n in tree.body if isinstance(n, ast.ClassDef)}


def _targets(stmt: ast.AST) -> list[ast.AST]:
    return getattr(stmt, "targets", None) or [getattr(stmt, "target", None)]


def _module_skips(tree: ast.Module) -> list[str]:
    """What decides, at module level, whether tests run: `pytestmark`, `collect_ignore(_glob)`
    (assigned or appended), pytest.skip / importorskip, and every `pytest_*` hook."""
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if n.name.startswith("pytest_"):
                out.append(ast.dump(n))
            continue
        if isinstance(n, ast.ClassDef):
            continue
        names = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}
        if names & SKIP_NAMES or any(_pytest_call(x, EXITS) for x in ast.walk(n)):
            out.append(ast.dump(n))
    return out


def _body(fn: ast.AST) -> str:
    return "".join(ast.dump(x) for x in fn.decorator_list + fn.body)


def _pytest_options(rev: str) -> dict:
    text = _show(rev, "pyproject.toml")
    try:
        return tomllib.loads(text).get("tool", {}).get("pytest", {}) if text else {}
    except tomllib.TOMLDecodeError as e:
        raise Unreadable(f"pyproject.toml at {rev[:7]} can't be parsed: {e}") from e


def findings(base: str, head: str) -> list[tuple[str, str]]:
    """(key, kind) for each change to a test or its expected data that was already there and is
    not on the free list. A renamed file only maps its old path to the new one: its tests are
    still compared one by one, and a rename pytest no longer collects deletes them."""
    out: set[tuple[str, str]] = set()
    head_bodies: set[tuple[str, str, str]] = set()   # (role, name, body) in the branch's test files
    pairs = []
    for status, old_path, new_path in changes(base, head):
        if new_path in INI or old_path in INI:
            out.add((new_path, "pytest options"))
        if new_path == "pyproject.toml" and status != "D" and _pytest_options(base) != _pytest_options(head):
            out.add(("pyproject.toml::tool.pytest", "pytest options"))
        old_role = _file_role(old_path)
        if status == "D" or (status == "R" and old_role and old_role != _file_role(new_path)):
            if old_role or DATA.match(old_path):
                out.add((old_path, "file deleted"))
            continue
        if status in "MR" and DATA.match(new_path) and not new_path.endswith(".py"):
            if status == "M" or _show(base, old_path) != _show(head, new_path):
                out.add((new_path, "expected value changed"))
            continue
        if not (new_path.startswith("tests/") and new_path.endswith(".py")):
            continue
        new_tree = _parse(head, new_path)
        head_bodies.update((_role(new_path, q), q.split(".")[-1], _body(fn))
                           for q, fn in _functions(new_tree).items())
        if status in "MR":
            pairs.append((old_path, new_path, _parse(base, old_path), new_tree))
        elif posixpath.basename(new_path) == "conftest.py" and _module_skips(new_tree):
            out.add((f"{new_path}::<module>", "module skip"))   # a new conftest that skips
    for old_path, new_path, old_tree, new_tree in pairs:
        if _module_skips(old_tree) != _module_skips(new_tree):
            out.add((f"{new_path}::<module>", "module skip"))
        new_classes = _classes(new_tree)
        out.update((f"{new_path}::{c}", "decorator changed") for c, sig in _classes(old_tree).items()
                   if c in new_classes and new_classes[c] != sig)
        new_fns = _functions(new_tree)
        for name, fn in _functions(old_tree).items():
            if name in new_fns:
                out.update((f"{new_path}::{name}", k) for k in _compare(fn, new_fns[name]))
            elif (_role(old_path, name), name.split(".")[-1], _body(fn)) not in head_bodies:
                out.add((f"{old_path}::{name}", "deleted"))
    return sorted(out)


# ---- the whole check -------------------------------------------------------------------------

def _added_lines(base: str, head: str, path: str) -> set[int]:
    out = set()
    for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", git("diff", "-U0", f"{base}...{head}", "--", path), re.M):
        start = int(m[1])
        out.update(range(start, start + (int(m[2]) if m[2] is not None else 1)))
    return out


def added_reasons(base: str, head: str, readmes: list[str]) -> list[tuple[str, str, str]]:
    """(key, kind, why) of each reason line this branch added inside a `## Tests changed` section:
    an older README's lines explain nothing here (a later branch may edit it)."""
    out = []
    for path in readmes:
        added, section = _added_lines(base, head, path), False
        for i, line in enumerate((_show(head, path) or "").splitlines(), 1):
            if line.startswith("## "):
                section = line.strip() == "## Tests changed"
            elif section and i in added and (m := REASON.match(line)):
                out.append((m["key"], m["kind"], m["why"].strip()))
    return out


def _covers(reason: tuple[str, str], finding: tuple[str, str]) -> bool:
    key, kind = reason
    return kind == finding[1] and (key == finding[0] or (
        key.endswith("::*") and finding[0].split("::")[0] == key[:-3]))


def _proof(base: str, head: str, code: list[str], readmes: list[str], changed: set[str]) -> list[str]:
    """Product code changed: a README changed here links a file in its own folder that this branch
    added or changed (never the README itself), every link resolves, and it changed after the
    last product commit (by ancestry, never by date)."""
    linked = []
    for path in readmes:
        folder = path.rsplit("/", 1)[0]
        links = [x.split("#")[0] for x in LINK.findall(_show(head, path) or "") if not re.match(r"[a-z]+:|#", x)]
        targets = [posixpath.normpath(f"{folder}/{x}") for x in links]
        bad = [x for x, t in zip(links, targets) if not (t.startswith(folder + "/") and _exists(head, t))]
        if bad:
            return [f"broken link: {path} → {b}" for b in bad]
        if any(t != path and t in changed for t in targets):
            linked.append(path)
    if not linked:
        return [f"no proof: product files changed ({', '.join(code[:3])}{' …' if len(code) > 3 else ''}) "
                "and no docs/proof/<part>/README.md changed here links a file this branch added to its folder"]
    last_code = git("log", "-1", "--format=%H", f"{base}..{head}", "--", *code).strip()
    for path in linked:
        last_proof = git("log", "-1", "--format=%H", f"{base}..{head}", "--", path).strip()
        if not last_code or subprocess.run(["git", "merge-base", "--is-ancestor", last_code, last_proof]).returncode == 0:
            return []   # (no commit names the code: it came in a merge's resolution, proof stands)
    return [f"stale proof: {linked[0]} last changed before the product change {last_code[:7]}"]


def _new_follows_row(base: str, head: str) -> bool:
    """A row the branch added to docs/follows.md, not an edited one, the header or its rule."""
    lines = git("diff", "-U0", f"{base}...{head}", "--", FOLLOWS).splitlines()

    def first_cell(line: str) -> str:
        return line[1:].strip().strip("|").split("|")[0].strip()
    removed = {first_cell(x) for x in lines if x.startswith("-|")}
    return any(x.startswith("+|") and first_cell(x) not in removed | {"branch"}
               and not re.fullmatch(r"[-:| ]+", x[1:]) for x in lines)


def check(head: str, pull_request: bool, base: str | None = None) -> list[str]:
    """What stops this branch, in words, or []. The base is where `head` left origin/main, so a
    main that moved on since never reads as this branch's change (CI checks out a merge commit:
    it passes the PR's own head). `base` is given only to replay a merged PR's range."""
    base = base or git("merge-base", head, "origin/main").strip()
    if not git("rev-list", f"{base}..{head}").strip():   # main itself, the nightly, a dispatch
        return [f"empty range: {head[:7]} has nothing past origin/main"] if pull_request else []
    rows = changes(base, head)
    present = {new for status, _, new in rows if status != "D"}
    readmes = sorted(p for p in present if PROOF.match(p))
    fs = findings(base, head)
    reasons = added_reasons(base, head, readmes)
    written = [(k, kind) for k, kind, why in reasons if why != PLACEHOLDER]
    problems = [f"- `{k}` ({kind}): {PLACEHOLDER}" for k, kind in fs if not any(_covers(r, (k, kind)) for r in written)]
    problems += [f"reason with no finding: `{k}` ({kind})" for k, kind in written
                 if not any(_covers((k, kind), f) for f in fs)]
    problems += [f"reason not written: `{k}` ({kind}) still says {PLACEHOLDER}" for k, kind, why in reasons
                 if why == PLACEHOLDER]
    if code := sorted({p for _, old, new in rows for p in (old, new) if product(p)}):
        problems += _proof(base, head, code, readmes, present)
    if not _new_follows_row(base, head):
        problems.append(f"no follows row: add `| <branch> | #<PR it follows> or — | "
                        f"feature/fix/retro/proof/revert |` to {FOLLOWS}")
    return problems
