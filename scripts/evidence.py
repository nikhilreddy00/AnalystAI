"""Weakened tests and missing proof on a branch, read from git by AST (Part 6c-fixes-1b-v-1).

    uv run python scripts/push_checks.py evidence <head>   # exit 1 with what to paste, 2 unreadable, or 0

Tan ("All Code Is Slop (Except Mine)", AI Engineer 2026): agents write tests that pass on their own
bugs; in 1b-2 a Retry-After test compared against the same wrong number it checked. So in a test
file that was already there, ONE rule: a change is free only when it is on the list below; any
other changed statement is a finding, explained by a reason line the branch adds to a
`docs/proof/<part>/README.md` `## Tests changed` section, which the reviewers read. (Two review
rounds modelled what weakens a test, exits, headers, skips, and each round found the next
spelling: the list of what is free is short and closed; what weakens is not.)

Free: a new assert or `with pytest.raises/warns` block; an assert's message; a check that asks for
more (a longer needle on the left of `in`, an operand added to an `and`); a parametrize case
added; a docstring; an import; a new test or helper (not a fixture that runs itself, a hook or a
setup); a test moved with an identical body to where pytest still collects it; new expected data.
Findings, by kind: deleted · file deleted · check removed · check changed · expected value changed
(an exact comparison's literal, or expected data a test or eval case reads, said why) · body
changed · early exit (a return, raise or skip where there was none) · decorator changed · module
changed · module skip · pytest options. Product code is shown working (a file this branch added to
that folder) before it is trusted, and every branch says which PR it follows (docs/follows.md).
"""
from __future__ import annotations

import ast
import builtins
import copy
import difflib
import posixpath
import re
import subprocess
import tomllib
import warnings
from collections import Counter

from scripts.ledger import product

TS_TEST = re.compile(r"(^frontend/e2e/|\.(test|spec)\.[jt]sx?$)")
# expected values a test or a case reads; and a frontend test or e2e helper (a global setup reaches
# every spec), compared whole (no TS parser; 1b-v-2: a modified one went unread). A constant: the
# mutation gate hashes functions only, so its tests (test_a_changed_frontend_test_is_compared_whole)
# and the hand plants in docs/proof/1b-v-2 are its check
DATA = re.compile(r"^(tests/.*(?<!\.py)|evals/cases/.*|frontend/e2e/.*|frontend/.*\.(test|spec)\.[jt]sx?)$")
INI = ("pytest.ini", "tox.ini", "setup.cfg")
EXITS = {"skip", "xfail", "importorskip", "exit"}
SKIP_NAMES = {"pytestmark", "collect_ignore", "collect_ignore_glob", "__test__"}
PROOF = re.compile(r"^docs/proof/[^/]+/README\.md$")
REASON = re.compile(r"^- `(?P<key>[^`]+)` \((?P<kind>[^)]+)\): (?P<why>\S.*)$")
PLACEHOLDER = "<why>"
LINK = re.compile(r"\]\(([^)\s]+)\)")
FOLLOWS = "docs/follows.md"
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
BUILTINS = set(dir(builtins))
GIT = "git"
# what `git diff --name-status -M` prints for a committed range (C needs -C; U, X and B never come):
# any other letter is refused, never parsed (a C row read as two fields shifts every later path)
STATUSES = {"A", "M", "D", "R", "T"}


class Unreadable(Exception):
    """A file the check must read and can't: the push stops in words, never passes."""


def git(*args: str) -> str:
    try:
        return subprocess.run([GIT, *args], capture_output=True, text=True, check=True).stdout
    except UnicodeDecodeError as e:   # a file or path not UTF-8: words, never a traceback
        raise Unreadable(f"git {' '.join(args)}: not UTF-8 ({e.reason})") from e


def _blob(rev: str, path: str) -> str:
    """The file's blob id: equal bytes, equal id (binary data is never read as text)."""
    return git("rev-parse", f"{rev}:{path}").strip()


def _exists(rev: str, path: str) -> bool:
    return subprocess.run([GIT, "cat-file", "-e", f"{rev}:{path}"], capture_output=True).returncode == 0


def changes(base: str, head: str) -> list[tuple[str, str, str]]:
    """(status letter, old path, new path) of each file the branch changed, renames paired; -z so
    a path git would quote (non-ASCII, a tab) reads as itself."""
    fields, out, i = git("diff", "--name-status", "-z", "-M", f"{base}...{head}").split("\0"), [], 0
    while i < len(fields) - 1:
        status = fields[i][0]
        if status not in STATUSES:
            raise Unreadable(f"git diff says {fields[i]} for {fields[i + 1]}: not a status this check reads")
        if status == "R":
            out.append((status, fields[i + 1], fields[i + 2]))
            i += 3
        else:
            out.append((status, fields[i + 1], fields[i + 1]))
            i += 2
    return out


def _parse(rev: str, path: str) -> ast.Module:
    try:
        with warnings.catch_warnings():   # an old file's invalid escape is not this check's news
            warnings.simplefilter("ignore")   # 3.11 says DeprecationWarning, 3.12 SyntaxWarning
            return ast.parse(git("show", f"{rev}:{path}"))
    except (SyntaxError, ValueError) as e:
        raise Unreadable(f"{path} at {rev[:7]} can't be parsed: {e}") from e


# ---- what pytest collects --------------------------------------------------------------------

def collected(path: str) -> bool:
    name = posixpath.basename(path)
    return path.startswith("tests/") and re.fullmatch(r"test_.*\.py|.*_test\.py", name) is not None


def _is_test(path: str, qualname: str) -> bool:
    *cls, name = qualname.split(".")
    return collected(path) and name.startswith("test") and all(c.startswith("Test") for c in cls)


def _file_role(path: str) -> str | None:
    if collected(path):
        return "test file"
    if TS_TEST.search(path):
        return "ts test"
    return "tests helper" if path.startswith("tests/") and path.endswith(".py") else None


# ---- one changed statement -------------------------------------------------------------------

def _pytest_call(node: ast.AST, names: set[str]) -> str | None:
    """`pytest.<name>(...)` for one of `names` → name."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest"
            and node.func.attr in names):
        return node.func.attr
    return None


class _NoMessages(ast.NodeTransformer):
    def visit_Assert(self, node: ast.Assert) -> ast.Assert:
        return ast.Assert(test=node.test, msg=None)


def _norm(stmt: ast.AST) -> str:
    """A statement's identity: an assert's message is free, at any depth (a loop's asserts too)."""
    return ast.dump(_NoMessages().visit(copy.deepcopy(stmt)))


def _count_checks(stmt: ast.AST) -> int:
    return sum(1 for n in ast.walk(stmt) if isinstance(n, ast.Assert) or (
        isinstance(n, (ast.With, ast.AsyncWith)) and _new_check(n)))


def _doc(stmt: ast.AST) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _new_check(stmt: ast.AST) -> bool:
    """A statement that only adds a check: an assert, a `with pytest.raises/warns` block."""
    return isinstance(stmt, ast.Assert) or (isinstance(stmt, (ast.With, ast.AsyncWith)) and all(
        _pytest_call(i.context_expr, {"raises", "warns"}) for i in stmt.items))


def _has_check(stmt: ast.AST) -> bool:
    return any(isinstance(n, ast.Assert) or (isinstance(n, (ast.With, ast.AsyncWith)) and _new_check(n))
               for n in ast.walk(stmt))


def _exits(stmt: ast.AST) -> int:
    """Returns, raises and skips in a statement, by any spelling (`skip()`, `pytest.skip()`)."""
    return sum(1 for n in ast.walk(stmt) if isinstance(n, (ast.Return, ast.Raise)) or (
        isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) in EXITS))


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
        x, y = getattr(a, field), getattr(b, field)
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


def _and(node: ast.AST) -> list[ast.AST]:
    return node.values if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) else [node]


def _pair_kind(old: ast.AST, new: ast.AST) -> str | None:
    """Two check expressions at one place: None when `new` asks for at least as much, else the kind."""
    if len(_and(old)) > 1 or len(_and(new)) > 1:   # `a and b`: each operand on its own
        a, b = [ast.dump(x) for x in _and(old)], [ast.dump(x) for x in _and(new)]
        kinds = set()
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag in ("delete", "replace"):
                for k in range(i2 - i1):
                    kinds.add(_pair_kind(_and(old)[i1 + k], _and(new)[j1 + k]) if j1 + k < j2 else "check removed")
        return max(kinds - {None}, default=None, key=SEVERITY.index)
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


def _stmt_kind(old: ast.AST | None, new: ast.AST | None) -> str | None:
    """One statement of an existing function, replaced (old and new), added (old None) or
    removed (new None): None when free, else the finding's kind."""
    if old is None:   # free only when inert: no exit in it (a raises block's body), nothing bound
        if _exits(new):
            return "early exit"
        binds = any(isinstance(n, ast.NamedExpr) for n in ast.walk(new))
        return None if _new_check(new) and not binds else "body changed"
    if new is None:
        return "check removed" if _has_check(old) else "body changed"
    if _exits(new) > _exits(old):
        return "early exit"
    if isinstance(old, ast.Assert) and isinstance(new, ast.Assert):
        return _pair_kind(old.test, new.test)
    if _has_check(old):   # a block holding checks: fewer of them is a removal (a raises block's args: changed)
        return "check removed" if _count_checks(new) < _count_checks(old) else "check changed"
    return "body changed"


def _body_kinds(old: list[ast.AST], new: list[ast.AST]) -> set[str]:
    old, new = [s for s in old if not _doc(s)], [s for s in new if not _doc(s)]
    out = set()
    a, b = [_norm(s) for s in old], [_norm(s) for s in new]
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            for k in range(max(i2 - i1, j2 - j1)):
                out.add(_stmt_kind(old[i1 + k] if i1 + k < i2 else None, new[j1 + k] if j1 + k < j2 else None))
    return out - {None}


def _more_cases(old: ast.AST, new: ast.AST) -> bool:
    """`@pytest.mark.parametrize(names, [..])` that keeps every old case, in order, and adds some."""
    if not (isinstance(old, ast.Call) and isinstance(new, ast.Call) and ast.dump(old.func) == ast.dump(new.func)
            and ast.unparse(old.func).endswith("mark.parametrize") and len(old.args) == len(new.args) == 2
            and ast.dump(old.args[0]) == ast.dump(new.args[0])
            and [ast.dump(k) for k in old.keywords] == [ast.dump(k) for k in new.keywords]
            and isinstance(old.args[1], (ast.List, ast.Tuple)) and isinstance(new.args[1], (ast.List, ast.Tuple))):
        return False
    it = iter([ast.dump(x) for x in new.args[1].elts])
    return all(ast.dump(x) in it for x in old.args[1].elts)


def _compare(old_fn: ast.AST, new_fn: ast.AST) -> set[str]:
    kinds = _body_kinds(old_fn.body, new_fn.body)
    old_d, new_d = old_fn.decorator_list, new_fn.decorator_list
    if not (len(old_d) == len(new_d) and all(ast.dump(x) == ast.dump(y) or _more_cases(x, y)
                                             for x, y in zip(old_d, new_d))):
        kinds.add("decorator changed")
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
    """Each class's decorators and the statements of its body that are not methods."""
    return {n.name: [ast.dump(x) for x in n.decorator_list + n.bases + n.keywords]
            + [_norm(s) for s in n.body if not isinstance(s, DEFS) and not _doc(s)]
            for n in tree.body if isinstance(n, ast.ClassDef)}


def _module(tree: ast.Module) -> list[ast.AST]:
    """Module-level statements that are not defs, imports or the docstring."""
    return [s for s in tree.body if not isinstance(s, (*DEFS, ast.Import, ast.ImportFrom)) and not _doc(s)]


def _runs_itself(fn: ast.AST) -> bool:
    """A function pytest runs before tests (it can skip them): a hook, a setup or teardown, a
    class's __init__ (the class is then never collected), an autouse fixture."""
    return (fn.name.lower().startswith(("pytest_", "setup", "teardown")) or fn.name in ("__init__", "__new__")
            or any("autouse" in ast.dump(d) for d in fn.decorator_list))


def _bindings(stmts: list[ast.stmt]) -> Counter:
    """How many of these module-level statements bind each name (defs, classes, imports,
    assignments); `*` counts star imports."""
    out = Counter()
    for s in stmts:
        if isinstance(s, DEFS):
            out[s.name] += 1
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            out.update(a.asname or a.name.split(".")[0] for a in s.names)
        else:
            out.update(t.id for t in _targets(s) if isinstance(t, ast.Name))
    return out


def _targets(stmt: ast.AST) -> list:
    return getattr(stmt, "targets", None) or [getattr(stmt, "target", None)]


def _module_kinds(path: str, old: ast.Module | None, new: ast.Module) -> set[tuple[str, str]]:
    """A test file's module level: any statement changed (constants, rebinding a test, skips), a new
    def, class or import rebinding a name already bound (a test, a helper, a builtin like `len`),
    and any new function that runs itself. A new conftest or helper file is judged against nothing,
    for what skips only (its constants are new, not changed)."""
    key, out = f"{path}::<module>", set()
    old_stmts = {_norm(s) for s in _module(old)} if old else set()
    changed = [s for s in _module(new) if _norm(s) not in old_stmts]
    gone = len(old_stmts - {_norm(s) for s in _module(new)})
    names = {x.id for s in changed for x in ast.walk(s) if isinstance(x, ast.Name)}
    if names & SKIP_NAMES or any(_exits(s) for s in changed):
        out.add((key, "module skip"))
    elif old and (changed or gone):
        out.add((key, "module changed"))
    if old:
        before, after = _bindings(old.body), _bindings(new.body)
        imported = _bindings([s for s in old.body if isinstance(s, (ast.Import, ast.ImportFrom))])
        if any(n > before[name] and (before[name] or name in BUILTINS or name == "*")
               for name, n in after.items()) or any(   # an import's name now a local def (a fake)
                isinstance(s, DEFS) and imported[s.name] == before[s.name] > 0 for s in new.body):
            out.add((key, "module changed"))
    old_fns = _functions(old) if old else {}
    if any(_runs_itself(fn) for q, fn in _functions(new).items() if q not in old_fns):
        out.add((key, "module skip"))
    return out


def _body(fn: ast.AST) -> tuple[str, ...]:
    return tuple(ast.dump(x) for x in fn.decorator_list + fn.body)


def _pytest_options(rev: str) -> dict:
    text = git("show", f"{rev}:pyproject.toml") if _exists(rev, "pyproject.toml") else ""
    try:
        return tomllib.loads(text).get("tool", {}).get("pytest", {})   # "" (no file) loads as {}
    except tomllib.TOMLDecodeError as e:
        raise Unreadable(f"pyproject.toml at {rev[:7]} can't be parsed: {e}") from e


def findings(base: str, head: str) -> list[tuple[str, str]]:
    """(key, kind) for each change to a test or its expected data that was already there and is
    not on the free list. A renamed file only maps its old path to the new one: its tests are
    still compared one by one, and a rename pytest no longer collects deletes them."""
    out: set[tuple[str, str]] = set()
    head_bodies: set[tuple[bool, str, tuple]] = set()   # (is a test, name, body) in the branch's test files
    pairs = []
    if _pytest_options(base) != _pytest_options(head):   # pyproject changed, added, deleted or renamed away
        out.add(("pyproject.toml::tool.pytest", "pytest options"))
    for status, old_path, new_path in changes(base, head):
        if new_path in INI or old_path in INI:
            out.add((new_path, "pytest options"))
        old_role = _file_role(old_path)
        if status == "D" or (status == "R" and old_role and old_role != _file_role(new_path)) or (
                status == "R" and DATA.match(old_path) and not DATA.match(new_path)):   # data moved out of reach
            if old_role or DATA.match(old_path):
                out.add((old_path, "file deleted"))
            continue
        if status != "A" and DATA.match(new_path):   # M, R or T (a symlink now): only a new file is free
            if _blob(base, old_path) != _blob(head, new_path):
                out.add((new_path, "expected value changed"))
            continue
        if not (new_path.startswith("tests/") and new_path.endswith(".py")):
            continue
        new_tree = _parse(head, new_path)
        head_bodies.update((_is_test(new_path, q), q.split(".")[-1], _body(fn))
                           for q, fn in _functions(new_tree).items())
        if status != "A":
            pairs.append((old_path, new_path, _parse(base, old_path), new_tree))
        elif not collected(new_path):   # a new conftest or helper reaches other files' tests
            out |= _module_kinds(new_path, None, new_tree)
    for old_path, new_path, old_tree, new_tree in pairs:
        out |= _module_kinds(new_path, old_tree, new_tree)
        new_classes = _classes(new_tree)
        out.update((f"{new_path}::{c}", "decorator changed") for c, sig in _classes(old_tree).items()
                   if c in new_classes and new_classes[c] != sig)
        new_fns = _functions(new_tree)
        for name, fn in _functions(old_tree).items():
            if name in new_fns:
                out.update((f"{new_path}::{name}", k) for k in _compare(fn, new_fns[name]))
            elif (_is_test(old_path, name), name.split(".")[-1], _body(fn)) not in head_bodies:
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
        for i, line in enumerate(git("show", f"{head}:{path}").splitlines(), 1):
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
        links = [x.split("#")[0] for x in LINK.findall(git("show", f"{head}:{path}")) if not re.match(r"[a-z]+:|#", x)]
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
        if not last_code or subprocess.run([GIT, "merge-base", "--is-ancestor", last_code, last_proof]).returncode == 0:
            return []   # (no commit names the code: it came in a merge's resolution, proof stands)
    return [f"stale proof: {linked[0]} last changed before the product change {last_code[:7]}"]


PLANTS_FILE = re.compile(r"^docs/proof/[^/]+/plants\.py$")


def _plant_rows(rev: str, path: str) -> list[dict] | str:
    """A plant list's rows, read as a literal (mutation.py's `load_plants`, from a revision), or
    why the gate can't read them (second review: a list that didn't parse was a traceback)."""
    try:
        body = ast.parse(git("show", f"{rev}:{path}")).body
    except SyntaxError:
        return "it doesn't parse"
    for node in body:
        target = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
            node, ast.AnnAssign) and node.value else []
        if [getattr(t, "id", None) for t in target] == ["PLANTS"]:
            try:
                rows = ast.literal_eval(node.value)
            except ValueError:
                return "its PLANTS isn't a literal"
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                return "its PLANTS isn't a list of rows"
            if not all(isinstance(r.get("tests", []), list) for r in rows):
                return "a row's tests aren't a list"
            return rows
    return []


def _child_defs(text: str) -> dict[str, ast.AST]:
    """Top-level functions decorated `@_runs_in_child` (or through its module): mutmut never
    mutates them."""
    try:
        body = ast.parse(text).body
    except SyntaxError:
        return {}
    return {n.name: n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("_runs_in_child" in (getattr(d, "id", None), getattr(d, "attr", None))
                    for d in n.decorator_list)}


def _plants(base: str, head: str, rows_changed: list[tuple[str, str, str]]) -> list[str]:
    """1b-3c pre-merge audit (the S12 holdout MISSED a branch in `_child`; "0 survivors" never
    covered it): a child function this branch changed (by ast.dump: a comment or a move needs
    nothing) needs a row of a plant list the branch changed whose `old` lies inside it; and each
    such list's plants.txt is newer (by ancestry) than every file its rows name. ponytail: `old`
    inside the function's text is enough (a comment's words count); a decorated method isn't read."""
    present = {new for status, _, new in rows_changed if status != "D"}
    lists = sorted(p for p in present if PLANTS_FILE.match(p))
    read = {p: _plant_rows(head, p) for p in lists}
    out = [f"unreadable plants: {p} ({why})" for p, why in read.items() if isinstance(why, str)]
    rows = [r for got in read.values() if not isinstance(got, str) for r in got]
    for _, was, path in (x for x in rows_changed if x[0] != "D" and x[2].endswith(".py")
                         and product(x[2])):
        new_text = git("show", f"{head}:{path}")
        old = _child_defs(git("show", f"{base}:{was}")) if _exists(base, was) else {}
        lines = new_text.splitlines(keepends=True)
        for name, fn in _child_defs(new_text).items():
            if name in old and ast.dump(old[name]) == ast.dump(fn):
                continue
            src = "".join(lines[fn.lineno - 1:fn.end_lineno])
            if not any(r.get("file") == path and isinstance(r.get("old"), str) and r["old"] in src
                       for r in rows):
                out.append(f"child code without a plant: {path}::{name} changed (mutmut never "
                           "mutates `@_runs_in_child`); add a row to this branch's "
                           "docs/proof/<part>/plants.py whose `old` lies inside it, and run it")
    for p, got in read.items():
        if isinstance(got, str):
            continue
        txt = p[:-3] + ".txt"
        named = sorted({f for r in got for f in [r.get("file"), *r.get("tests", [])]
                        if isinstance(f, str)} | {p})
        ran = git("rev-list", "-1", head, "--", txt).strip()   # no range: `moved` is the branch's
        for f in named:
            moved = git("rev-list", "-1", f"{base}..{head}", "--", f.split("::")[0]).strip()
            if moved and (not ran or subprocess.run([GIT, "merge-base", "--is-ancestor", moved, ran]).returncode):
                out.append(f"stale plants: {txt} last changed before {f.split('::')[0]}, which {p} "
                           "names: run it again")
                break
    return out


def _new_follows_row(base: str, head: str) -> bool:
    """A row the branch added to docs/follows.md, naming its branch: not an edited row, the header,
    its rule, or a row with no branch."""
    lines = git("diff", "-U0", f"{base}...{head}", "--", FOLLOWS).splitlines()

    def first_cell(line: str) -> str:
        return line[1:].strip().strip("|").split("|")[0].strip()
    removed = {first_cell(x) for x in lines if x.startswith("-|")}
    return any(x.startswith("+|") and (cell := first_cell(x)) and cell not in removed | {"branch"}
               and not re.fullmatch(r"[-:]+", cell) for x in lines)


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
    problems += _plants(base, head, rows)   # a plant list is read on a docs-only branch too
    if not _new_follows_row(base, head):
        problems.append(f"no follows row: add `| <branch> | #<PR it follows> or — | "
                        f"feature/fix/retro/proof/revert |` to {FOLLOWS}")
    return problems
