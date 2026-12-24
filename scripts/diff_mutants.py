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

Scope: lines added between `<base>`'s merge-base and HEAD in scripts/ and .githooks/ files that
are Python or have a shebang; never tests; in a GATED file only the lines outside the functions
mutmut mutates. Everything is read from HEAD (pinned at the start), never the work tree. Arid,
never mutated: blanks, comments, docstrings, heredoc bodies, block closers, message text. A
survivor that no test could tell apart is named in EQUIV with its reason. ponytail: a pure
deletion adds no line, so nothing here sees a removed guard (the hook's run test and review do).

A key is content-addressed: [file, its scope's sha, the mutated scope's sha, a label]; the scope
is the top-level statement (a shell file: the whole file). PR #73's audit: a key of one line's
text let a new identical line, or a second line's edit, pass unrun. Ceilings (ponytail): any edit
in a top-level def reruns its diff mutants; a kill in f stands when a helper f calls changes, or
when its test is weakened; a timeout under the pool's load reads as a kill (PIT's, mutmut's rule).
"""
from __future__ import annotations

import ast
import concurrent.futures
import copy
import functools
import hashlib
import json
import os
import re
import signal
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
                              worktree_need_gb, wt_tmp)
from scripts.push_checks import _bound, base_ref, doc_readers, importers  # noqa: E402

SCOPE = ("scripts/", ".githooks/")
EQUIV = "docs/mutation/diff_equivalents.json"
# the killed keys, as gate.json is mutmut's: a run writes them, --check (CI, the hook) reads HEAD's
RECORD = "docs/mutation/diff_kills.json"
CAP = 500   # mutants per run (~78 s each on 8 Mac workers); the rest the next run, from the record
# a file whose own tests aren't tests/test_<stem>.py: all run on each of its mutants (PR #73's
# record: the generator's helpers survived, their golden test naming only python_mutants)
OWN_TEST = {".githooks/pre-push": ("tests/test_pre_push_runs.py",),
            "scripts/live_check/up.sh": ("tests/test_live_check_up.py",),
            "scripts/diff_mutants.py": ("tests/test_diff_mutants.py", "tests/test_diff_mutants_run.py",
                                        "tests/test_diff_mutants_golden.py")}
MAIN = "__name__ == '__main__'"


def refuse(msg: str):
    print(f"diff_mutants: {msg}")
    raise SystemExit(2)


def git(root: Path, *a: str, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *a],
                          capture_output=True, text=True, check=check).stdout


@functools.cache
def tracked(root: Path, rev: str) -> dict[str, str]:
    """Every file at rev: its mode (100644, 100755; 120000 a symlink, never in scope)."""
    out = {}
    for rec in git(root, "ls-tree", "-rz", rev).split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            out[path] = meta.split()[0]
    return out


@functools.cache
def show(root: Path, rev: str, f: str) -> str:
    return git(root, "show", f"{rev}:{f}")


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Mutant:
    file: str
    line: int
    op: str
    token: str
    source: str               # the whole file, mutated
    scope: tuple[int, int]    # its top-level statement's lines in the original (shell: the file)

    def key(self, text: str, whole: bool = False) -> str:
        """[file, scope sha, mutated scope sha (the whole mutated file's when another scope has
        the same text), label] as JSON: one text, one key, wherever it moves."""
        orig, new = text.splitlines(keepends=True), self.source.splitlines(keepends=True)
        a, b = self.scope
        mutated = self.source if whole else "".join(new[a - 1:len(new) - (len(orig) - b)])
        label = f"{orig[self.line - 1].strip()} | {self.op} {self.token}"
        return json.dumps([self.file, _sha("".join(orig[a - 1:b])), _sha(mutated), label])


def in_scope(f: str, root: Path, rev: str) -> bool:
    """A tooling file at rev: under SCOPE, a regular file (git refuses /abs and ..), Python or a
    shebang."""
    return f.startswith(SCOPE) and tracked(root, rev).get(f) in ("100644", "100755") and (
        f.endswith(".py") or show(root, rev, f).startswith("#!"))


def added_lines(base: str, root: Path, rev: str) -> dict[str, set[int]]:
    """Per file in scope, the lines of rev that `base..rev` adds (base: a merge-base sha); a base
    `whole:A,B` is every line of A and B. Plumbing, so no user diff config reaches the parse; the
    count must match --numstat's or the run refuses (PR #73's audit: noprefix, colour, external
    diffs each parsed to no lines and a pass)."""
    if base.startswith("whole:"):
        names = base[6:].split(",")
        if bad := [f for f in names if not in_scope(f, root, rev)]:
            refuse(f"not a tooling file at {rev[:12]}: {', '.join(bad)}")
        return {f: set(range(1, len(show(root, rev, f).splitlines()) + 1)) for f in names}
    diff = git(root, "diff-tree", "-p", "-U0", "--no-renames", "--no-color", base, rev, "--",
               *SCOPE)
    out: dict[str, set[int]] = {}
    f, hunk = "", False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            hunk = False
        elif not hunk and line.startswith("+++ "):   # "+++ b/<path>"; a deletion's /dev/null:
            f = line[6:]                             # its hunks add +0,0, no line
        elif line.startswith("@@"):   # an added line starts "+", so never this
            hunk = True
            start, _, n = line.split("+", 1)[1].split(" ", 1)[0].partition(",")
            if (n := int(n or 1)) > 0:   # every hunk follows its file's +++ line
                out.setdefault(f, set()).update(range(int(start), int(start) + n))
    out = {f: ls for f, ls in out.items() if in_scope(f, root, rev)}
    num = git(root, "diff-tree", "--numstat", "-z", "--no-renames", base, rev, "--", *SCOPE)
    want = 0
    for rec in num.split("\0"):
        if rec.count("\t") == 2:
            added, _, path = rec.split("\t")
            if added != "-" and in_scope(path, root, rev):   # "-": a binary file
                want += int(added)
    if want != sum(map(len, out.values())):
        refuse(f"the diff parsed to {sum(map(len, out.values()))} added lines, git counts {want}")
    return out


# ---------------------------------------------------------------- shell

CLOSERS = {"fi", "done", "esac", ";;", "then", "else", "do", "}", ")"}
# a word: "$var", ${…}, $var, or a -x / --flag (inside a $(…) too); and each $(…) whole
WORD = re.compile(r'"\$[\w{}#%*@:-]+"|\$\{[^}]+\}|\$\w+|(?<=\s)--?[A-Za-z][\w-]*(?:=\S+)?')
SUBST = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)")
OPENERS = re.compile(r"^(if|for|while|until|case)\b")
ENDS = {"if": "fi", "for": "done", "while": "done", "until": "done", "case": "esac"}
# a heredoc's start and end word: never `<<<` (a here-string) nor `<<` in $((…)) (a shift)
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([^\s'\"<>;|&()]+)\1")


def _heredoc(line: str) -> str | None:
    return None if "$((" in line else (m.group(2) if (m := HEREDOC.search(line)) else None)


def arid_shell(lines: list[str]) -> set[int]:
    """1-based lines never mutated: blanks, comments, heredoc bodies, block closers. A heredoc
    open at the file's end is a refusal: its rule read the rest as text (PR #73's audit)."""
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
        end = _heredoc(raw)
    if end is not None:
        refuse(f"a heredoc ending {end!r} never ends: its end word or the rule is wrong")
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
            if word := _heredoc(lines[n]):   # its body is its own
                while n < len(lines) - 1:   # to its end word (arid_shell refuses one never ended)
                    n += 1
                    if lines[n].strip() == word:
                        break
        out.append((first + 1, n + 1))
        n += 1
    return out


def _parses(src: str) -> bool:
    return subprocess.run(["bash", "-n"], input=src, capture_output=True, text=True).returncode == 0


def shell_mutants(f: str, text: str, changed: set[int]) -> list[Mutant]:
    """Each mutant must parse (`bash -n`): one that doesn't fails every test that runs it, a kill
    no test earned. Decided here, so CI's bash 5 can only find more (UNRECORDED: fails closed)."""
    if not _parses(text):
        refuse(f"{f} fails bash -n at HEAD")
    lines = text.splitlines(keepends=True)
    arid, out, whole = arid_shell(lines), [], (1, len(lines))

    def put(n: int, op: str, token: str, new_line: str):
        if new_line != lines[n - 1]:   # `:` deleted is `:`: a mutant that changes nothing
            out.append(Mutant(f, n, op, token, "".join(lines[:n - 1] + [new_line] + lines[n:]),
                              whole))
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
            out.append(Mutant(f, a, "swap", lines[c - 1].strip()[:40], "".join(moved), whole))
    return [m for m in out if _parses(m.source)]


# ---------------------------------------------------------------- python

CMP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE,
       ast.GtE: ast.Gt, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
SYM = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
       ast.In: "in", ast.NotIn: "not in", ast.Is: "is", ast.IsNot: "is not"}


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
    """(target node, op, token, edit) per mutant of a statement; _apply makes the edit's text."""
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
        if isinstance(n, (ast.List, ast.Tuple, ast.Set)) and len(n.elts) > 1:   # a store's: the
            # guard drops it (its text parses as a load)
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


def _seg(text: str, n: ast.AST) -> str:
    s = ast.get_source_segment(text, n)
    if s is None:
        raise ValueError("no source")
    return s if isinstance(n, ast.Starred) else f"({s})"


def _apply(n, edit: tuple, text: str) -> tuple[ast.AST, str]:
    """(the node of the file whose text the edit replaces, its new text). The new text is built
    from the original segments, so every other character stays: comments, quotes, a shebang (a
    test reading the source failed on every whole-file unparse: PR #73's audit). Raises
    ValueError when the text isn't the edit (a wrong position, as f-strings on 3.11 give)."""
    kind = edit[0]
    simple = {"test": lambda: (n.test, repr(edit[1])),
              "ifs": lambda: (n.ifs[edit[1]], repr(edit[2])),
              "cmpstr": lambda: ([n.left, *n.comparators][edit[1]], repr(edit[2])),
              "arg0": lambda: (n.args[0], repr(edit[1]))}
    if kind in simple:
        node, new = simple[kind]()
        _seg(text, node)
        return node, new
    if kind == "pass":
        return n, "pass"
    c = copy.deepcopy(n)
    if kind == "values":
        c.values = [v for i, v in enumerate(n.values) if i != edit[1]]
        new = (" and " if isinstance(n.op, ast.And) else " or ").join(_seg(text, v)
                                                                       for v in c.values)
    elif kind == "ops":
        c.ops[edit[1]] = CMP[type(n.ops[edit[1]])]()
        new = " ".join([_seg(text, c.left)] + [f"{SYM[type(o)]} {_seg(text, x)}"
                                                 for o, x in zip(c.ops, c.comparators)])
    else:   # "elts"
        del c.elts[edit[1]]
        inner = ", ".join(_seg(text, e) for e in c.elts)
        new = (f"[{inner}]" if isinstance(n, ast.List) else f"{{{inner}}}" if isinstance(
            n, ast.Set) else f"({inner}{',' if len(c.elts) == 1 else ''})")
    want = c.values[0] if kind == "values" and len(c.values) == 1 else c   # `a or b` less a: b
    if ast.dump(ast.parse(new, mode="eval").body) != ast.dump(want):   # the text is the edit
        raise ValueError("text differs from the edit")
    return n, new


def _splice(text: str, n: ast.AST, new: str) -> str:
    """text with node n's span (UTF-8 byte columns, as ast gives them) replaced by new, its line
    count kept (an expression padded inside parentheses, a statement after it), so a test reading
    a later line number reads the same line."""
    raw = text.encode()
    starts = [0]
    for line in raw.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    a = starts[n.lineno - 1] + n.col_offset
    b = starts[n.end_lineno - 1] + n.end_col_offset
    if (pad := "\n" * (n.end_lineno - n.lineno)):
        new = new + pad if isinstance(n, ast.stmt) else f"({new}{pad})"
    return (raw[:a] + new.encode() + raw[b:]).decode()


def _top(tree: ast.Module, line: int) -> tuple[int, int]:
    """The top-level statement holding line, decorators included: a key's scope."""
    for s in tree.body:
        first = min([s.lineno] + [d.lineno for d in getattr(s, "decorator_list", [])])
        if first <= line <= s.end_lineno:  # pyright: ignore[reportOperatorIssue] (parse sets it)
            return first, s.end_lineno
    raise ValueError(f"line {line} is in no top-level statement")


def python_mutants(f: str, text: str, changed: set[int]) -> list[Mutant]:
    tree = ast.parse(text)
    same = ast.dump(tree)
    # a GATED file's functions mutmut mutates are its; the rest (module level, __main__) is ours
    theirs = {n for name in (functions_touching(text, changed) if f in GATED else [])
              for d_name, d in _defs_of(text) if d_name == name
              for n in range(d.lineno, d.end_lineno + 1)}
    out = []
    for s in (x for x in ast.walk(tree) if isinstance(x, ast.stmt)):
        if not (changed & _lines(s)) or s.lineno in theirs:   # a docstring has no edit
            continue
        for target, op, token, edit in _edits(s):
            if edit in (("test", True), ("ops", 0)) and isinstance(s, ast.If) and ast.unparse(
                    s.test) == MAIN:   # it exits on import: pytest's INTERNALERROR, no verdict
                continue
            try:
                src = _splice(text, *_apply(target, edit, text))
                mutated = ast.parse(src)
            except (ValueError, SyntaxError):
                continue
            if ast.dump(mutated) != same:   # `while True` made True changes nothing
                out.append(Mutant(f, s.lineno, op, token, src, _top(tree, s.lineno)))
    return out


# ---------------------------------------------------------------- the run

def mutants(base: str, root: Path, rev: str) -> list[Mutant]:
    out = []
    for f, changed in sorted(added_lines(base, root, rev).items()):
        text = show(root, rev, f)
        out += python_mutants(f, text, changed) if f.endswith(".py") else shell_mutants(
            f, text, changed)
    return out


@functools.cache
def _tests(root: Path, rev: str) -> dict[str, str]:
    return {f: show(root, rev, f) for f in sorted(tracked(root, rev))
            if re.fullmatch(r"tests/test_[^/]*\.py", f)}


@functools.cache
def tests_for(f: str, root: Path, line: int | None, rev: str) -> list[str]:
    """The file's own test first, then its importers (Python) or the tests naming it. A function
    no test names (reached through its callers) gets every importer: never untested for that."""
    tests = _tests(root, rev)
    stem = Path(f).stem.replace('-', '_')
    picked = [t for t in OWN_TEST.get(f, ()) if t in tests] or [
        t for t in (f"tests/test_{stem}.py", f"tests/test_{stem}_script.py") if t in tests][:1]
    if f.endswith(".py"):
        top = next((s for s in ast.parse(show(root, rev, f)).body
                    if s.lineno <= line <= s.end_lineno), None) if line else None
        names = _bound(top)   # None (no top, or one a name can't reach): every importer
        picked += importers([f], tests, {f: set(names) if names else None}) or importers(
            [f], tests)
    else:
        picked += doc_readers([f], tests)
    return list(dict.fromkeys(picked))


def keyed(ms: list[Mutant], root: Path, rev: str) -> dict[str, Mutant]:
    """Each mutant by its key; two scopes of one file with the same text key on the whole
    mutated file instead (else a copy's mutants would match the original's kills)."""
    dup: dict[str, set[str]] = {}
    for f in {m.file for m in ms}:
        shas = _scope_shas(root, rev, f)
        dup[f] = {s for s in shas if shas.count(s) > 1}
    out = {}
    for m in ms:
        text = show(root, rev, m.file)
        lines = text.splitlines(keepends=True)
        whole = _sha("".join(lines[m.scope[0] - 1:m.scope[1]])) in dup[m.file]
        out.setdefault(m.key(text, whole), m)   # one text, one mutant
    return out


@functools.cache
def _scope_shas(root: Path, rev: str, f: str) -> tuple[str, ...]:
    text = show(root, rev, f)
    if not f.endswith(".py"):
        return (_sha(text),)
    lines, tree = text.splitlines(keepends=True), ast.parse(text)
    return tuple(_sha("".join(lines[a - 1:b])) for a, b in (_top(tree, s.lineno) for s in tree.body))


def orphans(keys, root: Path, rev: str) -> list[str]:
    """Keys (equivalents' or the record's) whose scope's text is no longer one of its file's."""
    bad = []
    for k in keys:
        f, scope_sha = json.loads(k)[:2]
        if not in_scope(f, root, rev) or scope_sha not in _scope_shas(root, rev, f):
            bad.append(k)
    return bad


DISK_FULL = "No space left on device"


def _pytest(wt: Path, tests: list[str], timeout: float | None) -> tuple[int, float, str]:
    """(exit, seconds, output) of the tests in a worktree; a timeout is exit -1, its whole
    process group killed (a hook test's bash would go on writing in the worktree). The output
    goes to a file beside the worktree: a grandchild holding a pipe would hang the read."""
    t, log = time.monotonic(), wt_tmp(wt) / "pytest.out"
    with open(log, "w") as out:
        p = subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings",
                              "-p", "no:cacheprovider", basetemp(wt), *tests], cwd=wt,
                             env=in_worktree(child_env(), wt), stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            code = -1
    return code, time.monotonic() - t, log.read_text(errors="replace")


def verdict(code: int, out: str) -> str:
    """KILLED only when the mutation made a test fail (or hang); any other red is ERROR, never a
    kill (PR #73's audit: a signal, a usage error, an internal error read KILLED)."""
    if code == -1:
        return "KILLED"
    if code == 0:
        return "SURVIVED"
    if code in (1, 2) and any(ln.startswith(("FAILED", "ERROR")) for ln in out.splitlines()):
        return "KILLED"
    return "ERROR"


def reset(wt: Path, rev: str):
    """The worktree back to rev: the mutated file, anything a test wrote or committed, its
    __pycache__ (a same-size mutant restored within a second would reuse its .pyc). Its temp
    folder is beside it, so -x can't reach it."""
    subprocess.run(["git", "-C", str(wt), "reset", "-q", "--hard", rev], check=True)
    subprocess.run(["git", "-C", str(wt), "clean", "-fdxq"], check=True)


def workers_for(free_gb: float, cpus: int) -> int:
    """As many worktrees as the CPUs and the disk hold, at most 8 (each one checkout and its
    tests' temp files: WORKTREE_NEED_GB)."""
    return max(0, min(cpus, 8, int(free_gb // worktree_need_gb())))


def _load(root: Path, name: str, empty):
    return json.loads((root / name).read_text()) if (root / name).is_file() else empty


def _at_head(root: Path, rev: str, name: str, empty):
    """A record as committed: the hook checks what it pushes, never an uncommitted record."""
    return json.loads(show(root, rev, name)) if name in tracked(root, rev) else empty


def _dirty(root: Path):
    if git(root, "status", "--porcelain", "--", *SCOPE, "tests").strip():
        print("diff_mutants: uncommitted edits in scripts/, .githooks/ or tests/ are not "
              "mutated: HEAD is")


def check(base: str, root: Path, rev: str) -> int:
    """CI's and the hook's step: every mutant of the diff killed in HEAD's record or named an
    equivalent (generation only, ~1 min; the runs are the author's, on their machine)."""
    _dirty(root)
    keys = keyed(mutants(base, root, rev), root, rev)
    equiv, kills = _at_head(root, rev, EQUIV, {}), set(_at_head(root, rev, RECORD, []))
    left = [k for k in keys if k not in kills and k not in equiv]
    bad = orphans(equiv, root, rev)
    for k in bad:
        print(f"ORPHAN  {k}: its scope changed; delete it from {EQUIV} or re-key it")
    for k in left[:20]:
        print(f"UNRECORDED  {k}")
    if left:
        print(f"diff_mutants: {len(left)} of {len(keys)} mutants neither killed in {RECORD} nor "
              f"named in {EQUIV}: uv run python scripts/diff_mutants.py {base}")
    else:
        print(f"diff_mutants: {len(keys)} mutants, each killed or named")
    return 1 if left or bad else 0


def run(base: str, root: Path, rev: str, workers: int | None = None) -> int:
    _dirty(root)
    ms = mutants(base, root, rev)
    if not ms:
        print("diff_mutants: no changed tooling lines")
        return 0
    equiv, kills = _load(root, EQUIV, {}), set(_load(root, RECORD, []))
    every = keyed(ms, root, rev)
    todo = [k for k in every if k not in kills and k not in equiv]
    by_key = {k: every[k] for k in todo[:CAP]}   # never sampled: the rest the next run
    later = len(todo) - len(by_key)
    if not by_key:
        return check(base, root, rev)
    sets = {k: tests_for(m.file, root, m.line, rev) for k, m in by_key.items()}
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
        pool = [stack.enter_context(worktree(rev)) for _ in range(workers)]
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
                reset(wt, rev)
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
            try:
                for attempt in (0, 1):
                    (wt / m.file).write_text(m.source)
                    try:
                        code, _, out = _pytest(wt, list(ts), max(30.0, 3 * clean[ts]))
                    finally:
                        reset(wt, rev)
                    # a full disk fails the tests: never a kill (P58-67). Still short: stop. Free
                    # again: once more, then the words are a test's data (this file's own tests)
                    if code != 0 and (DISK_FULL in out or free_gb() < worktree_need_gb()):
                        if free_gb() < worktree_need_gb():
                            stop.set()
                            return k, "DISK"
                        if attempt == 0:
                            continue
                    return k, verdict(code, out)   # the second attempt always returns
            finally:
                give(wt)

        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for k, v in ex.map(one, by_key):
                codes[k] = v
                if v not in ("KILLED", "NOT RUN"):
                    print(f"{v}  {k}", flush=True)
    if stop.is_set():
        print(f"diff_mutants: the disk ran short ({free_gb():.1f} GB free): the run stopped, "
              "no verdict stands; free space and run it again")
        return 2
    kills |= {k for k, v in codes.items() if v == "KILLED"}
    kills -= set(orphans(kills, root, rev))   # a scope that changed: its kills with it
    (root / RECORD).parent.mkdir(parents=True, exist_ok=True)
    tmp = root / (RECORD + ".tmp")
    tmp.write_text(json.dumps(sorted(kills), indent=0) + "\n")
    os.replace(tmp, root / RECORD)
    if later:
        print(f"diff_mutants: {later} mutants left past this run's {CAP}: run it again")
    bad_equiv = orphans(equiv, root, rev)
    for k in bad_equiv:
        print(f"ORPHAN  {k}: its scope changed; delete it from {EQUIV} or re-key it")
    count = {v: list(codes.values()).count(v) for v in ("KILLED", "SURVIVED", "UNTESTED", "ERROR")}
    named = sum(k in equiv for k in every)   # the diff's equivalents: never run, a share to watch
    print("diff_mutants: " + ", ".join(f"{v.lower()} {n}" for v, n in count.items())
          + f" of {len(codes)}; named equivalents {named} of {len(every)}")
    if count["SURVIVED"] or count["UNTESTED"]:
        print(f"diff_mutants: a test for each, or its key in {EQUIV} with why no test can tell")
    return 2 if count["ERROR"] else 1 if (count["SURVIVED"] or count["UNTESTED"] or bad_equiv
                                          or later) else 0


def resolve(base: str, root: Path = ROOT) -> tuple[str, str]:
    """(base, rev): HEAD pinned once (a record run outlives commits), the base a merge-base sha:
    an empty or unknown one is a refusal, never an empty diff and a pass (PR #73's audit)."""
    rev = git(root, "rev-parse", "HEAD").strip()
    if base_ref(base).startswith("whole:"):
        return base, rev
    got = git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", check=False).strip()
    if not got:   # an empty base too: `^{commit}` names none
        refuse(f"{base!r} names no commit")
    return git(root, "merge-base", got, rev).strip(), rev


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__.split("\n\n")[1])
        return 2
    base, rev = resolve(argv[0])
    if "--check" in argv[1:]:
        return check(base, ROOT, rev)
    if "--list" in argv[1:]:
        for k, m in keyed(mutants(base, ROOT, rev), ROOT, rev).items():
            print(f"{k}  [{' '.join(tests_for(m.file, ROOT, m.line, rev)) or 'UNTESTED'}]")
        return 0
    return run(base, ROOT, rev)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
