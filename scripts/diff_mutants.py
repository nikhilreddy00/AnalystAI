"""Mutants on the lines a branch adds to the tooling mutmut can't reach, each run against the
tests that read its file (retro 1b-3d-2, P58-136 recurrence 5).

    uv run python scripts/diff_mutants.py <base>            # run the unrecorded; kills to RECORD
    uv run python scripts/diff_mutants.py <base> --check    # CI, the hook: every mutant recorded
    uv run python scripts/diff_mutants.py <base> --list     # the mutants, none run
    uv run python scripts/diff_mutants.py whole:A,B         # every line of A and B, not a diff

A run exits 1 on a survivor, an untested line or mutants left past CAP, 2 on an error.

Why: five post-green audits in a row found survivors in the hook and scripts/ (11 of 11 at
1296b6d7). Each fix was a rule for the author ("a plant per minor", "a test per silent guard"),
so the lines stayed the author's pick, and mutmut reads only GATED Python and can't run these
files' tests (SOURCE_GUARDS). Here the diff picks the lines (Petrović & Ivanković, "State of
Mutation Testing at Google", ICSE-SEIP 2018: mutants on changed lines, arid lines skipped).

Scope: lines added in `<base>...HEAD` in scripts/ and .githooks/ files that are Python or have a
shebang; never tests; in a GATED file only the lines outside the functions mutmut mutates. Arid,
never mutated: blanks, comments, docstrings, heredoc bodies, block closers, message text. A
survivor that no test could tell apart is named in EQUIV with its reason. ponytail: a pure
deletion adds no line, so nothing here sees a removed guard (the hook's run test and review do).
"""
from __future__ import annotations

import ast
import concurrent.futures
import functools
import json
import os
import re
import subprocess
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:   # run as a script
    sys.path.insert(0, str(ROOT))
from scripts.mutation import (GATED, _defs as _defs_of, basetemp, child_env,  # noqa: E402
                              free_gb, functions_touching, in_worktree, worktree,
                              worktree_need_gb)
from scripts.push_checks import _bound, doc_readers, importers  # noqa: E402

SCOPE = ("scripts/", ".githooks/")
EQUIV = "docs/mutation/diff_equivalents.json"
# the killed keys, as gate.json is mutmut's: a run writes them, --check (CI, the hook) reads them.
# A key holds its line's text, so a changed line is a new key, unrecorded until a run kills it.
RECORD = "docs/mutation/diff_kills.json"
CAP = 500   # mutants per run (~78 s each on 8 Mac workers); the rest the next run, from the record
# a file whose test isn't tests/test_<stem>.py
OWN_TEST = {".githooks/pre-push": "tests/test_pre_push_runs.py",
            "scripts/live_check/up.sh": "tests/test_live_check_up.py"}


@dataclass(frozen=True)
class Mutant:
    file: str
    line: int
    op: str
    token: str
    source: str   # the whole file, mutated

    def key(self, text: str) -> str:
        """The mutant by what it is, not where: file, line text, operator, token, each a JSON
        string (a line may hold any separator), so a move down the file keeps its equivalent."""
        return json.dumps([self.file, text.splitlines()[self.line - 1].strip(), self.op,
                           self.token])


def added_lines(base: str, root: Path = ROOT) -> dict[str, set[int]]:
    """Per file in scope, the HEAD lines `<base>...HEAD` adds (a deletion adds none); a base
    `whole:A,B` is every line of A and B (a file the diff never brought in whole)."""
    if base.startswith("whole:"):
        return {f: set(range(1, len((root / f).read_text().splitlines()) + 1))
                for f in base[6:].split(",") if in_scope(f, root)}
    diff = subprocess.run(["git", "-C", str(root), "diff", "-U0", f"{base}...HEAD", "--", *SCOPE],
                          capture_output=True, text=True, check=True).stdout
    out: dict[str, set[int]] = {}
    f = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):   # "+++ b/<path>"; a deleted file's "+++ /dev/null" adds none
            f = line[6:]
        elif line.startswith("@@"):
            start, _, n = line.split("+", 1)[1].split(" ", 1)[0].partition(",")
            if (n := int(n or 1)) > 0:
                out.setdefault(f, set()).update(range(int(start), int(start) + n))
    return {f: ls for f, ls in out.items() if in_scope(f, root)}


def in_scope(f: str, root: Path = ROOT) -> bool:
    p = root / f   # SCOPE holds no test; a file the work tree no longer has is none
    if not p.is_file():
        return False
    return f.endswith(".py") or p.read_text(errors="replace").startswith("#!")


# ---------------------------------------------------------------- shell

CLOSERS = {"fi", "done", "esac", ";;", "then", "else", "do", "}", ")"}
# a word: "$var", ${…}, $var, or a -x / --flag (inside a $(…) too); and each $(…) whole
WORD = re.compile(r'"\$[\w{}#%*@:-]+"|\$\{[^}]+\}|\$\w+|(?<=\s)--?[A-Za-z][\w-]*(?:=\S+)?')
SUBST = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)")
OPENERS = re.compile(r"^(if|for|while|until|case)\b")
ENDS = {"if": "fi", "for": "done", "while": "done", "until": "done", "case": "esac"}


def arid_shell(lines: list[str]) -> set[int]:
    """1-based lines never mutated: blanks, comments, heredoc bodies, block closers."""
    arid, end = set(), None
    for n, raw in enumerate(lines, 1):
        s = raw.strip()
        if end is not None:
            arid.add(n)
            if s == end:
                end = None
            continue
        # a closer alone, or a line opening with one (`done | sort`, `else …`); `{ echo …; }` is code
        if not s or s.startswith("#") or s in CLOSERS or s.split()[0] in CLOSERS - {"}", ")"}:
            arid.add(n)
        if m := re.search(r"<<-?\s*['\"]?(\w+)['\"]?", raw):
            end = m.group(1)
    return arid


def _statements(lines: list[str]) -> list[tuple[int, int]]:
    """Top-level statements as (first, last) 1-based lines: a `\\` line runs on, an if/for/while/
    case block runs to its closer at column 0; comments and blanks are none."""
    out, n = [], 0
    while n < len(lines):
        s = lines[n].rstrip("\n")
        if not s.strip() or s.lstrip().startswith("#") or s[:1].isspace():
            n += 1
            continue
        first, m = n, OPENERS.match(s)
        if m:
            end = ENDS[m.group(1)]
            while n < len(lines) - 1 and not re.match(rf"^{end}\b", lines[n]):
                n += 1   # an unclosed block ends with the file
        else:
            while n < len(lines) - 1 and lines[n].rstrip("\n").endswith("\\"):
                n += 1
            if h := re.search(r"<<-?\s*['\"]?(\w+)['\"]?", lines[n]):   # its body is its own
                while n < len(lines) - 1:   # to its end word, or the file's end
                    n += 1
                    if lines[n].strip() == h.group(1):
                        break
        out.append((first + 1, n + 1))
        n += 1
    return out


def shell_mutants(f: str, text: str, changed: set[int]) -> list[Mutant]:
    lines = text.splitlines(keepends=True)
    arid, out = arid_shell(lines), []

    def put(n: int, op: str, token: str, new_line: str):
        if new_line != lines[n - 1]:   # `:` deleted is `:`: a mutant that changes nothing
            out.append(Mutant(f, n, op, token, "".join(lines[:n - 1] + [new_line] + lines[n:])))
    for n in sorted(changed - arid):
        raw = lines[n - 1]
        body, nl = raw.rstrip("\n"), raw[len(raw.rstrip("\n")):]
        indent = body[:len(body) - len(body.lstrip())]
        cont_tail = n > 1 and lines[n - 2].rstrip("\n").endswith("\\")
        talk = re.match(r"\s*(echo|printf)\b", body)
        if not cont_tail:
            put(n, "delete", "", indent + ":" + (" \\" if body.endswith("\\") else "") + nl)
        subs = list(SUBST.finditer(body))
        # an echo's own text is never a word: only its $(…) and the words inside them
        words = [w for w in WORD.finditer(body)
                 if not talk or any(s.start() < w.start() < s.end() for s in subs)]
        for m in sorted(subs + words, key=lambda x: x.start()):   # no two start at one place
            cut = body[:m.start()].rstrip(" ") + (" " if m.end() < len(body) and
                                                   body[:m.start()].endswith(" ") else "")
            put(n, "drop-word", m.group(0), cut + body[m.end():].lstrip(" ") + nl)
        for m in re.finditer(r"\bexit [1-9]\d*", body):
            put(n, "exit", m.group(0), body[:m.start()] + "exit 0" + body[m.end():] + nl)
        if (m := re.match(r"(\s*(?:if|elif|until|while) )(?!!)", body)):
            put(n, "negate", "", m.group(1) + "! " + body[m.end():] + nl)
    stmts = _statements(lines)
    for (a, b), (c, d) in zip(stmts, stmts[1:]):
        if changed & set(range(a, b + 1)):
            moved = lines[:a - 1] + lines[c - 1:d] + lines[b:c - 1] + lines[a - 1:b] + lines[d:]
            out.append(Mutant(f, a, "swap", lines[c - 1].strip()[:40], "".join(moved)))
    return out


# ---------------------------------------------------------------- python

CMP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE,
       ast.GtE: ast.Gt, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}


def _header(s: ast.stmt) -> list[ast.AST]:
    """The expressions a statement owns (a compound one's header, never its body)."""
    if isinstance(s, (ast.If, ast.While)):
        return [s.test]
    if isinstance(s, (ast.For, ast.AsyncFor)):
        return [s.iter]
    if isinstance(s, (ast.With, ast.AsyncWith)):
        return [i.context_expr for i in s.items]
    if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Try)):
        return []
    if isinstance(s, ast.AnnAssign):   # its annotation is a type, never run
        return [s.value] if s.value else []
    return [s]


def _lines(s: ast.stmt) -> set[int]:
    """A statement's own lines: a compound one's header, up to its body."""
    body = getattr(s, "body", None)   # every compound statement's is a non-empty list
    last = body[0].lineno - 1 if body else s.end_lineno
    return set(range(s.lineno, max(last, s.lineno) + 1))


def _edits(s: ast.stmt):
    """(op, token, path-free edit) per mutant of a statement: edit(node_copy) mutates in place
    the node at the same walk index in a copy of the tree."""
    owned = [n for h in _header(s) for n in ast.walk(h)]   # a header holds no statement
    for n in [s, *owned]:   # s: an if/while's own test; any other statement matches no rule
        if isinstance(n, (ast.If, ast.While, ast.IfExp)):
            for v in (True, False):
                yield n, "cond", f"{ast.unparse(n.test)[:50]}={v}", ("test", v)
        if isinstance(n, ast.comprehension):
            for i, c in enumerate(n.ifs):
                for v in (True, False):
                    yield n, "cond", f"{ast.unparse(c)[:50]}={v}", ("ifs", i, v)
        if isinstance(n, ast.BoolOp):   # always two values or more
            for i, v in enumerate(n.values):
                yield n, "drop-conj", ast.unparse(v)[:50], ("values", i)
        if isinstance(n, ast.Compare):   # each operator of a chain its own; CMP holds every one
            for i, o in enumerate(n.ops):
                yield n, "cmp", type(o).__name__, ("ops", i)
        if isinstance(n, (ast.List, ast.Tuple, ast.Set)) and len(n.elts) > 1 and \
                isinstance(getattr(n, "ctx", ast.Load()), ast.Load):
            for i, e in enumerate(n.elts):
                if not isinstance(e, ast.Starred):
                    yield n, "drop-elt", ast.unparse(e)[:50], ("elts", i)
        if isinstance(n, ast.Compare):
            for i, c in enumerate([n.left, *n.comparators]):
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    yield from _str_edits(n, c, ("cmpstr", i))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in (
                "startswith", "endswith") and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str):
            yield from _str_edits(n, n.args[0], ("arg0",))
    if isinstance(s, (ast.Return, ast.Continue, ast.Break, ast.Raise)) or (
            isinstance(s, ast.Expr) and isinstance(s.value, (ast.Call, ast.Await))):
        yield s, "stmt", type(s).__name__, ("pass",)


def _str_edits(n, c, where):
    yield n, "str", f"{c.value!r}->''", (*where, "")
    if len(c.value) == 1:
        yield n, "str", f"{c.value!r}->{c.value * 2!r}", (*where, c.value * 2)


def _apply(n: ast.AST, edit: tuple) -> ast.AST | None:
    """The edit on node n (a copy); the node to put in its place, if it is replaced."""
    kind = edit[0]
    if kind == "test":
        n.test = ast.Constant(edit[1])
    elif kind == "ifs":
        n.ifs[edit[1]] = ast.Constant(edit[2])
    elif kind == "values":
        rest = [v for i, v in enumerate(n.values) if i != edit[1]]
        return ast.BoolOp(n.op, rest)   # one value left unparses as that value
    elif kind == "ops":
        n.ops[edit[1]] = CMP[type(n.ops[edit[1]])]()
    elif kind == "elts":
        del n.elts[edit[1]]
    elif kind == "cmpstr":
        parts = [n.left, *n.comparators]
        parts[edit[1]] = ast.Constant(edit[2])
        n.left, n.comparators = parts[0], parts[1:]
    elif kind == "arg0":
        n.args[0] = ast.Constant(edit[1])
    else:   # "pass"
        return ast.Pass()


def python_mutants(f: str, text: str, changed: set[int]) -> list[Mutant]:
    tree = ast.parse(text)
    nodes = list(ast.walk(tree))
    index = {id(n): i for i, n in enumerate(nodes)}
    # a GATED file's functions mutmut mutates are its; the rest (module level, __main__) is ours
    theirs = {n for name in (functions_touching(text, changed) if f in GATED else [])
              for d_name, d in _defs_of(text) if d_name == name
              for n in range(d.lineno, d.end_lineno + 1)}
    out, same = [], ast.unparse(tree) + "\n"   # a mutant that unparses to this changes nothing
    for s in (x for x in nodes if isinstance(x, ast.stmt)):
        if not (changed & _lines(s)) or s.lineno in theirs:   # a docstring has no edit
            continue
        for target, op, token, edit in _edits(s):
            twin = ast.parse(text)   # the same walk order as `tree`, cheaper than a deepcopy
            node = list(ast.walk(twin))[index[id(target)]]
            new = _apply(node, edit)
            if new is not None:
                _replace(twin, node, new)
            src = ast.unparse(ast.fix_missing_locations(twin)) + "\n"
            try:
                compile(src, f, "exec")
            except SyntaxError:
                continue
            if src != same:
                out.append(Mutant(f, s.lineno, op, token, src))
    return out


def _replace(tree: ast.AST, old: ast.AST, new: ast.AST) -> None:
    for parent in ast.walk(tree):
        for field, value in ast.iter_fields(parent):
            if value is old:
                setattr(parent, field, new)
            elif isinstance(value, list):
                setattr(parent, field, [new if v is old else v for v in value])


# ---------------------------------------------------------------- the run

def mutants(base: str, root: Path = ROOT) -> list[Mutant]:
    out = []
    for f, changed in sorted(added_lines(base, root).items()):
        text = (root / f).read_text()
        out += python_mutants(f, text, changed) if f.endswith(".py") else shell_mutants(
            f, text, changed)
    return out


@functools.cache
def _tests(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.glob("tests/test_*.py"))}


@functools.cache
def tests_for(f: str, root: Path = ROOT, line: int | None = None) -> list[str]:
    """The file's own test first, then its importers (Python) or the tests naming it. A function
    no test names (reached through its callers) gets every importer: never untested for that."""
    tests = _tests(root)
    stem = Path(f).stem.replace('-', '_')
    picked = [t for t in (OWN_TEST.get(f), f"tests/test_{stem}.py", f"tests/test_{stem}_script.py")
              if t in tests][:1]
    if f.endswith(".py"):
        top = next((s for s in ast.parse((root / f).read_text()).body
                    if s.lineno <= line <= s.end_lineno), None) if line else None
        names = _bound(top) if top else None   # None: every importer (importers' own rule)
        picked += importers([f], tests, {f: set(names) if names else None}) or importers(
            [f], tests)
    else:
        picked += doc_readers([f], tests)
    return list(dict.fromkeys(picked))


def keyed(ms: list[Mutant], root: Path = ROOT) -> dict[str, Mutant]:
    out, texts = {}, {}
    for m in ms:
        text = texts.setdefault(m.file, (root / m.file).read_text())
        k, i = m.key(text), 2
        while k in out:   # the same token twice on a line: the second is "<token>#2"
            k = json.dumps([*json.loads(m.key(text))[:3], f"{m.token}#{i}"])
            i += 1
        out[k] = m
    return out


def orphans(equiv, root: Path = ROOT) -> list[str]:
    """Keys (equivalents' or the record's) whose line is no longer in its file."""
    bad = []
    for k in equiv:
        f, line = json.loads(k)[:2]
        p = root / f
        if not p.is_file() or line not in {x.strip() for x in p.read_text().splitlines()}:
            bad.append(k)
    return bad


DISK_FULL = "No space left on device"


def _pytest(wt: Path, tests: list[str], timeout: float | None) -> tuple[int, float, str]:
    """(exit, seconds, output) of the tests in a worktree; a timeout is exit -1."""
    t = time.monotonic()
    try:
        got = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings",
                              "-p", "no:cacheprovider", basetemp(wt), *tests], cwd=wt,
                             env=in_worktree(child_env(), wt), capture_output=True, text=True,
                             timeout=timeout)
        code, out = got.returncode, got.stdout + got.stderr
    except subprocess.TimeoutExpired:
        code, out = -1, ""
    return code, time.monotonic() - t, out


def workers_for(free_gb: float, cpus: int) -> int:
    """As many worktrees as the CPUs and the disk hold, at most 8 (each one checkout and its
    tests' temp files: WORKTREE_NEED_GB)."""
    return max(0, min(cpus, 8, int(free_gb // worktree_need_gb())))


def _load(root: Path, name: str, empty):
    return json.loads((root / name).read_text()) if (root / name).is_file() else empty


def check(base: str, root: Path = ROOT) -> int:
    """CI's and the hook's step: every mutant of the diff killed in the record or named an
    equivalent (generation only, ~1 min; the runs are the author's, on their machine)."""
    keys = keyed(mutants(base, root), root)
    equiv, kills = _load(root, EQUIV, {}), set(_load(root, RECORD, []))
    left = [k for k in keys if k not in kills and k not in equiv]
    bad = orphans(equiv, root)
    for k in bad:
        print(f"ORPHAN  {k}: its line is gone; delete it from {EQUIV}")
    for k in left[:20]:
        print(f"UNRECORDED  {k}")
    if left:
        print(f"diff_mutants: {len(left)} of {len(keys)} mutants neither killed in {RECORD} nor "
              f"named in {EQUIV}: uv run python scripts/diff_mutants.py {base}")
    else:
        print(f"diff_mutants: {len(keys)} mutants, each killed or named")
    return 1 if left or bad else 0


def run(base: str, root: Path = ROOT, workers: int | None = None) -> int:
    ms = mutants(base, root)
    if not ms:
        print("diff_mutants: no changed tooling lines")
        return 0
    equiv, kills = _load(root, EQUIV, {}), set(_load(root, RECORD, []))
    every = keyed(ms, root)
    todo = [k for k in every if k not in kills and k not in equiv]
    by_key = {k: every[k] for k in todo[:CAP]}   # never sampled: the rest the next run
    later = len(todo) - len(by_key)
    if not by_key:
        return check(base, root)
    sets = {k: tests_for(m.file, root, m.line) for k, m in by_key.items()}
    workers = workers or workers_for(free_gb(), os.cpu_count() or 2)
    if workers < 1:
        print(f"diff_mutants: {free_gb():.1f} GB free, one worktree needs "
              f"{worktree_need_gb():.1f} GB: free space first")
        return 2
    print(f"diff_mutants: {len(by_key)} mutants on {workers} worktrees "
          f"({free_gb():.1f} GB free)", flush=True)
    codes: dict[str, str] = {}
    import threading
    stop = threading.Event()   # the disk ran short: no verdict after it is trusted
    with ExitStack() as stack:
        pool = [stack.enter_context(worktree()) for _ in range(workers)]
        free: list[Path] = list(pool)
        lock = threading.Lock()

        def take() -> Path:
            with lock:
                return free.pop()

        def give(wt: Path):
            with lock:
                free.append(wt)
        clean: dict[tuple, float] = {}

        def clean_run(ts: tuple) -> tuple[tuple, int, float, str]:
            wt = take()
            try:
                return (ts, *_pytest(wt, list(ts), None))
            finally:
                give(wt)

        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for ts, code, secs, out in ex.map(clean_run, {tuple(t) for t in sets.values() if t}):
                if code != 0:   # which test: without it a red HEAD cost a rerun to read
                    print(f"diff_mutants: ERROR: {' '.join(ts)} fail on HEAD (pytest exit {code})\n"
                          + "\n".join(ln for ln in out.splitlines()
                                      if ln.startswith(("FAILED", "ERROR"))))
                    return 2
                clean[ts] = secs

        def one(k: str) -> tuple[str, str]:
            m, ts = by_key[k], tuple(sets[k])
            if not ts:
                return k, "UNTESTED"
            if stop.is_set():
                return k, "NOT RUN"
            if free_gb() < worktree_need_gb():   # watched as it goes: the floor is no start check
                stop.set()
                return k, "DISK"
            wt = take()
            path = wt / m.file
            was = path.read_text()
            try:
                path.write_text(m.source)
                code, _, out = _pytest(wt, list(ts), max(30.0, 3 * clean[ts]))
            finally:
                path.write_text(was)
                give(wt)
            # a full disk fails the tests: never a kill (P58-67). The words alone aren't one:
            # this file's own tests print them as data; a real one leaves pytest's basetemp
            # (kept past its session) and the disk still short
            if DISK_FULL in out and free_gb() < 2 * worktree_need_gb():
                stop.set()
                return k, "DISK"
            if code == 0:
                return k, "SURVIVED"   # a named equivalent never runs (todo)
            return k, "ERROR" if code in (4, 5) else "KILLED"

        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for k, verdict in ex.map(one, by_key):
                codes[k] = verdict
                if verdict not in ("KILLED", "NOT RUN"):
                    print(f"{verdict}  {k}", flush=True)
    if stop.is_set():
        print(f"diff_mutants: the disk ran short ({free_gb():.1f} GB free): the run stopped, "
              "no verdict stands; free space and run it again")
        return 2
    kills |= {k for k, v in codes.items() if v == "KILLED"}
    kills -= set(orphans(kills, root))   # a line that left its file: its kills with it
    (root / RECORD).parent.mkdir(parents=True, exist_ok=True)
    (root / RECORD).write_text(json.dumps(sorted(kills), indent=0) + "\n")
    if later:
        print(f"diff_mutants: {later} mutants left past this run's {CAP}: run it again")
    bad_equiv = orphans(equiv, root)
    for k in bad_equiv:
        print(f"ORPHAN  {k}: its line is gone; delete it from {EQUIV}")
    count = {v: list(codes.values()).count(v) for v in ("KILLED", "SURVIVED", "UNTESTED", "ERROR")}
    named = sum(k in equiv for k in every)   # the diff's equivalents: never run, a share to watch
    print("diff_mutants: " + ", ".join(f"{v.lower()} {n}" for v, n in count.items())
          + f" of {len(codes)}; named equivalents {named} of {len(every)}")
    if count["SURVIVED"] or count["UNTESTED"]:
        print(f"diff_mutants: a test for each, or its key in {EQUIV} with why no test can tell")
    return 2 if count["ERROR"] else 1 if (count["SURVIVED"] or count["UNTESTED"] or bad_equiv
                                          or later) else 0


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__.split("\n\n")[1])
        return 2
    if "--check" in argv[1:]:
        return check(argv[0])
    if "--list" in argv[1:]:
        for k, m in keyed(mutants(argv[0])).items():
            print(f"{k}  [{' '.join(tests_for(m.file, ROOT, m.line)) or 'UNTESTED'}]")
        return 0
    return run(argv[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
