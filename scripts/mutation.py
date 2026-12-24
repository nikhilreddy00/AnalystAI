"""Is this function's logic pinned by tests? Runs mutmut on the named functions, in a throwaway
worktree of HEAD (never in the repo: mutmut writes `mutants/` and rewrites sources there), with
the given tests, and prints each function's score: killed ÷ (killed + survived + no test).
A mutant no selected test reaches counts as not killed; timeouts are shown apart.

    uv run python scripts/mutation.py pack_columns --tests tests/test_pack_columns.py
    uv run python scripts/mutation.py window first_known --tests tests/test_spell.py \\
        tests/test_ledger.py --json /tmp/m.json
    uv run python scripts/mutation.py --changed-since origin/main --tests tests/test_spell.py
    uv run python scripts/mutation.py --status            # scores so far of a run still going
    uv run python scripts/mutation.py --plant domain_pack/kpi.py OLD NEW --tests \\
        tests/test_properties.py -k p2   # one hand-planted bug: exit 0 when a test catches it

`--changed-since REF` mutates every function in `[tool.mutmut] source_paths` whose lines the
diff REF...HEAD touches (and names the changed product files outside source_paths: not mutated); `--lines REF` then runs only their mutants on lines that diff changed
and lists each survivor by file:line (the 5.7b-2 gate: 0 survivors on changed lines but the
equivalents gate.json names, in any source file). `--plant` replaces the one exact occurrence of OLD
with NEW in a worktree and runs the tests: caught = they pass on HEAD and one fails with the
plant (a source guard is refused: the gate never runs it).

The pre-push gate (ROADMAP 5.7b-2 step 9): the hook can't run mutmut, so it runs
`--check "$(git merge-base HEAD origin/main)"` (< 1 s), which refuses a GATED function whose
code (its AST, docstring out: a comment is no change) differs from REF's unless
docs/mutation/gate.json holds its hash. `--record` (with `--lines REF`) writes those hashes after
a run whose every surviving mutant on a function's changed lines is one of its named
`equivalents` ({old, new, n, reason}, written into gate.json by hand first). Known limits: a module
constant or a pack's YAML changes behaviour without changing any function's hash; mutmut mutates
no decorated function (a @property, a pydantic validator), so neither run nor gate covers one:
its tests and plants are its check, and --changed-since lists it apart.

--tests drops the guards that read source files (SOURCE_GUARDS): mutmut's rewritten sources
fail them before any mutant runs. The worktree is HEAD, so a run refuses an
uncommitted source or test file it reads. $0: no model call. Config: `[tool.mutmut]` in pyproject.toml
(this script adds the test selection). Exit 2, before any mutant runs, when no selected test
reaches a named function (it prints the test files that name it). Exit 1 when a mutant survived
or no test reached it, or when mutmut itself fails."""
import argparse
import ast
import copy
import functools
import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KILLED, SURVIVED, NO_TESTS = {1, 3}, {0}, {5, 33}
TIMEOUT = {36, 24, -24, 152, 255}
PREFIX = "analystai-mutation-"   # --status finds running worktrees by it
TOTAL = ".mutation-total"        # in the worktree: the mutants a --lines run will run
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
ENV = {"ANALYSTAI_TODAY": "2026-11-01", "HYPOTHESIS_PROFILE": "mutation"}


def wt_tmp(wt: Path) -> Path:
    """A worktree's temp folder: beside it, inside worktree()'s TemporaryDirectory, so it goes
    with it and sits in no repo (a test tars untracked files). Retro 1b-3d-2, P58-67 recurrence 4:
    pytest's shared root held 43 GB, a killed session's folder locked there for 3 days."""
    (t := wt.parent / "tmp").mkdir(exist_ok=True)
    return t


def in_worktree(env: dict, wt: Path) -> dict:
    """THE env of every pytest or mutmut a runner starts in a worktree: pytest's temp root
    (every tmp_path, a killed session's locked folder) beside it, never in the machine's shared
    one (tests/test_mutation_script.py holds every runner to it). pytest's own variable, not
    TMPDIR: a longer TMPDIR put multiprocessing's socket past macOS's 104-char AF_UNIX limit."""
    return {**env, "PYTEST_DEBUG_TEMPROOT": str(wt_tmp(wt))}


def basetemp(wt: Path) -> str:
    """pytest's own temp dir for a run in a worktree: cleared at each start and never locked,
    so a killed session leaves nothing to pile up within a run either."""
    return f"--basetemp={wt_tmp(wt) / 'pt'}"


def child_env(extra: dict = ENV) -> dict:
    """THE environment of every pytest this run starts. Prose audit M2 (1b-3a): they run in a
    worktree with no .env, so the API refused to start without ENCRYPTION_KEY; "x" as CI and the
    AWS host set it, the caller's own key kept. No test bound unless one is given (the mutants'
    is mutant_env's): pyproject's per-test bound never stops the preflight or the stats run,
    whose instrumented calls run slower (AWS: 294 s)."""
    # never CI's shard or order (1b-3b-2-3 retro: a plant called from a sharded test deselected
    # the one test it ran); main() also pops them, a caller of plant() from a test doesn't
    return {"PYTEST_TIMEOUT": "0", **{k: v for k, v in os.environ.items() if k not in SELECTION_ENV},
            **extra, "ENCRYPTION_KEY": os.environ.get("ENCRYPTION_KEY") or "x"}


def budget_minutes(argv: list[str]) -> int:
    """live()'s budget (LIVE_MAX_MINUTES overrides it there). M2: a --record runs for hours (AWS:
    the stats phase alone ~3.5 h), past the 120 min that suits a narrow run."""
    return 600 if "--record" in argv else 120
# what changes which tests pytest selects or their order (tests/conftest.py): CI's shard, the
# nightly shuffle. A pytest started from code inherits them (PR #41's CI: a test's inner run was
# sharded and lost its slow test); a mutation run under them would read a subset, survivors unseen
SELECTION_ENV = ("CI_SHARD", "TEST_ORDER_SEED")


def whole_selection() -> list[str]:
    """Take SELECTION_ENV out of this process's environment (every pytest this run starts, and
    mutmut's in-process ones, read it): the names it removed."""
    return [name for name in SELECTION_ENV if os.environ.pop(name, None) is not None]
# grep the sources: mutmut rewrites them (and its copy is untracked: `git ls-files` lists nothing
# there; r2a: the reader guards failed a record's stats run before any mutant)
# Part 2-tools: measured, not guessed. Each file below failed (or, the two marked, passed only
# vacuously) in mutmut's own copy, sources rewritten into trampolines, no mutant active
# (docs/proof/2-tools/guards.txt has the run). mutmut's copy is no git repo: a test that lists,
# greps or clones the repo finds nothing there. A file whose own text does that is here by
# test_mutation_script's guard; one that reaches git through a script is here by the measurement,
# and a missed one turns the record's preflight (in the same copy) red in minutes.
SOURCE_GUARDS = {
    # their own text runs `git ls-files`, `git grep` or `git clone` on the repo
    "tests/test_evidence_history.py", "tests/test_imports_resolve.py", "tests/test_mutation_script.py",
    "tests/test_one_definition.py", "tests/test_push_checks.py", "tests/test_reader_guards.py",
    "tests/test_evals.py", "tests/test_public_http.py",   # pass vacuously there: grep finds nothing
    # through a script: references.py lists the repo (channels, references_readers); holdout.py
    # clones it; the hooks read `git log` (shell_edit_hook)
    "tests/test_channels.py", "tests/test_references_readers.py", "tests/test_holdout.py",
    "tests/test_shell_edit_hook.py",
    # the one not about git (m2 on AWS): its memory bounds are calibrated to the plain tree, and
    # the trampolines make the reader child's start heavier, so a bound fails as the wrong error
    # in the stats run, 2 h in (green in the Mac's copy). Its own CI runs check the bounds
    "tests/test_parser_bounds.py"}
# Prose audit M6 (1b-3a): a narrow --tests run refuses them: the oracle is ~6 of the 8.5 min the
# narrow files take, and a 4 h narrow run with it never finished (cut, its results were lost).
# A --record (the callers' own tests) and a --plant keep them.
NARROW_SLOW = {"tests/test_oracle.py", "tests/test_properties.py"}


def _holds_slow(test: str) -> bool:
    """A --tests entry naming a NARROW_SLOW file however it's spelled (./, absolute, a node id)
    or a directory holding one (1b-3a review: the raw string let `./tests/test_oracle.py` by)."""
    p = Path(test.split("::", 1)[0])
    p = (p if p.is_absolute() else ROOT / p).resolve()
    return any((ROOT / s).resolve() == p or (ROOT / s).resolve().is_relative_to(p) for s in NARROW_SLOW)
# the pre-push gate's files: spell, ledger, pack-column and scorer functions (kpi's _spell and
# rows' with_spell_events are spell functions: the 5.7b-1 baseline scored them); 5.7b-3: the
# typed claims and the bridge (story's `bridge`, read by the story and the chart)
GATED = ("domain_pack/spell.py", "domain_pack/ledger.py", "domain_pack/columns.py",
         "domain_pack/kpi.py", "domain_pack/rows.py", "evals/scoring.py", "agents/claims.py",
         "domain_pack/story.py",
         # retro Domain 7: the review's 7 recurrences all lived outside the gate (the time and
         # epoch rules, the PII check, the targeted answers), so "checks green" never read them
         "connectors/base.py", "guardrails.py", "agents/targeted_analysis_agent.py",
         # 5.8a: the dialect table, the connection-string guard, the result-to-frame rule
         "connectors/sql_connector.py",
         # 5.8b: the share-link download (its hops, cap and refusals)
         "connectors/link.py",
         # 5.8c: the import engine (hosts, failures, typing, refresh) and the file reader's bounds
         "connectors/imports.py", "connectors/csv_connector.py",
         # retro 1b-v-1: the gate that guards tests had none of its own (a review's 16 hand
         # mutations: 9 survived the suite called green); ledger.product is the rule it shares
         "scripts/evidence.py", "scripts/ledger.py")
GATE = "docs/mutation/gate.json"


def runnable(tests: list[str]) -> list[str]:
    """The --tests without the source guards (a node id reads as its file)."""
    return [t for t in tests if t.split("::", 1)[0] not in SOURCE_GUARDS]


def _function(key: str) -> str:
    """'domain_pack.spell.x_cohort_start__mutmut_3' → 'cohort_start'; a method 'xǁPackǁkpi' →
    'Pack.kpi'."""
    name = key.rsplit("__mutmut_", 1)[0].rsplit(".", 1)[-1]
    return ".".join(p for p in name.split("ǁ")[1:]) if "ǁ" in name else name[2:]


def scores(metas: list[dict]) -> dict[str, dict]:
    """Per function: killed, survived, no_tests, timeout and the score, from mutmut's .meta
    files (exit codes per mutant; None = not run in this session)."""
    out: dict[str, dict] = {}
    for meta in metas:
        for key, code in meta.get("exit_code_by_key", {}).items():
            if code is None:
                continue
            c = out.setdefault(_function(key), {"killed": 0, "survived": 0, "no_tests": 0,
                                                 "timeout": 0})
            kind = ("killed" if code in KILLED else "survived" if code in SURVIVED
                    else "no_tests" if code in NO_TESTS else "timeout" if code in TIMEOUT else None)
            if kind is None:
                raise ValueError(f"{key}: exit code {code} (suspicious, segfault or interrupted)")
            c[kind] += 1
    for c in out.values():
        judged = c["killed"] + c["survived"] + c["no_tests"]
        c["score"] = round(c["killed"] / judged, 4) if judged else None
    return out


@functools.lru_cache(maxsize=64)
def mutated(source: str) -> frozenset[str]:
    """The functions mutmut makes a mutant of, asked of mutmut itself: it skips a decorated one
    (a lone @staticmethod / @classmethod aside) and one with nothing to mutate (`return
    uuid.uuid4().hex`); either has no trampoline, so no test is ever seen to reach it. Retro
    5.8c: a copy of the decorator rule here gated such a function and failed a 2 h record."""
    from mutmut.mutation.file_mutation import mutate_file_contents
    return frozenset(_function(n) for n in mutate_file_contents("x.py", source).mutant_names)


def _defs(source: str, every: bool = False):
    """(name, node) per top-level function and method ('Pack.kpi') mutmut mutates (every: all of
    them), named as mutmut names them (a nested function belongs to the one it is in)."""
    keep = None if every else mutated(source)
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found = [(node.name, node)]
        elif isinstance(node, ast.ClassDef):
            found = [(f"{node.name}.{m.name}", m) for m in node.body
                     if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
        else:
            continue
        yield from ((n, d) for n, d in found if keep is None or n in keep)


def functions_touching(source: str, lines: set[int], every: bool = False) -> list[str]:
    """The top-level functions and methods whose span (decorators included) holds any line."""
    return [name for name, d in _defs(source, every)
            if any(min([d.lineno, *(x.lineno for x in d.decorator_list)]) <= n <= d.end_lineno
                   for n in lines)]


def function_hashes(source: str, every: bool = False) -> dict[str, str]:
    """Each function mutmut mutates (the gate's; every: all), its code as a hash: its AST with the
    docstring out, so a comment, a docstring or a move down the file is the same code, and a
    changed expression is not."""
    out = {}
    for name, d in _defs(source, every):
        node = copy.copy(d)
        if ast.get_docstring(d, clean=False) is not None:
            node.body = d.body[1:] or [ast.Pass()]
        out[name] = hashlib.sha256(ast.dump(node).encode()).hexdigest()[:16]
    return out


def _at(ref: str, file: str, root: Path) -> str:
    """The file's text at ref ("" when it isn't there)."""
    got = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{file}"], capture_output=True,
                         text=True)
    return got.stdout if got.returncode == 0 else ""


def check(ref: str, root: Path = ROOT) -> list[str]:
    """The pre-push gate, on HEAD's committed files: each GATED function whose code differs from
    ref's must have its hash in GATE, and every GATE key must name a function that exists."""
    text, old_text = _at("HEAD", GATE, root), _at(ref, GATE, root)
    gate, old_gate = (json.loads(t) if t else {} for t in (text, old_text))
    # the files whose own keys this branch added or changed (review, 1b-3d-2 env: a key recorded
    # for a function decorated earlier passed, its file unchanged; main held `_gate`'s)
    rekeyed = {k.split("::", 1)[0] for k, v in gate.items() if old_gate.get(k) != v}
    problems, exist = [], set()
    # a file outside GATED may hold named equivalents only (the --lines run reads them)
    for f in sorted({*GATED, *(k.split("::", 1)[0] for k in gate)}):
        head, was = _at("HEAD", f, root), _at(ref, f, root)
        exist |= {f"{f}::{name}" for name in function_hashes(head, every=True)}
        # asking mutmut costs seconds a file: changed files and re-keyed ones only (149 s for all)
        if f not in GATED or (head == was and f not in rekeyed):
            continue
        before, now = function_hashes(was, every=True), function_hashes(head)
        if head != was:
            for name, h in now.items():
                if before.get(name) != h and gate.get(key := f"{f}::{name}", {}).get("hash") != h:
                    problems.append(f"{key}: changed since {ref[:12]} with no clean mutation gate "
                                    f"recorded")
        # a hash for a function mutmut doesn't mutate (decorated) claims a gate it can't measure
        problems += [f"{k}: in {GATE}, but mutmut no longer mutates it (decorated?): delete its key"
                     for k, v in gate.items() if k.startswith(f"{f}::") and "hash" in v
                     and k in exist and k.split("::", 1)[1] not in now]
    problems += [f"{k}: in {GATE}, but no such function (renamed or deleted)"
                 for k in gate if k not in exist]
    return problems


def _grep(pattern: str, *paths: str, root: Path = ROOT) -> list[str]:
    got = subprocess.run(["git", "-C", str(root), "grep", "-l", *pattern.split("\0"), "--", *paths],
                         capture_output=True, text=True)
    return got.stdout.split()


def _named(name: str, root: Path) -> set[str]:
    """The test files that name a function, and those that import a module naming it (retro
    Domain 8: a hand-picked list missed one)."""
    tests: set[str] = set()
    for f in _grep(f"-w\0{name.rsplit('.', 1)[-1]}", "*.py", root=root):
        if f.startswith("tests/"):
            tests.add(f)
        else:
            tests.update(_grep(f"-F\0{f[:-3].replace('/', '.')}", "tests/*.py", root=root))
    return {t for t in tests if t.startswith("tests/test_")}


def homes(name: str, root: Path = ROOT) -> set[str]:
    """The source_paths files that define a function (bare or `Class.meth`)."""
    files = [g for p in source_paths(root) for g in ((root / p).rglob("*.py") if p.endswith("/")
                                                     else [root / p])]
    return {str(g.relative_to(root)) for g in files if g.is_file()
            and any(n == name or n.rsplit(".", 1)[-1] == name
                    for n, _ in _defs(g.read_text(), every=True))}


def caller_tests(names: list[str], root: Path = ROOT,
                 defined_in: dict[str, set[str]] | None = None) -> list[str]:
    """The test files that name a function or import a module naming it, kept only when their
    imports reach a file defining it (`defined_in`, else every source_paths file that does), so
    the gate's rerun runs as printed. 1b-3c: `check`, a bare name, pulled 111 test files into a
    record of scripts/evidence.py's `check` (~70 min of stats each time); one imports evidence.py.
    Measured on that record's stats (857 functions): no test that reached a function is dropped.
    A name no source_paths file defines keeps its named tests. ponytail: code built in a string
    that names no module (a computed import) is unseen; such a test needs its import spelled."""
    from scripts.push_checks import import_closure
    files = subprocess.run(["git", "-C", str(root), "ls-files", "*.py"], capture_output=True,
                           text=True, check=True).stdout.split()
    reach = import_closure({f: (root / f).read_text() for f in files if (root / f).is_file()})
    tests: set[str] = set()
    for name in names:
        where = (defined_in or {}).get(name) or homes(name, root)
        tests |= {t for t in _named(name, root) if not where or reach.get(t, set()) & where}
    return sorted(tests)


def defining(names: list[str], ref: str) -> dict[str, set[str]]:
    """Per named function, the files the diff ref...HEAD changes it in: the ones a --lines run
    mutates (a bare `check` is evidence.py's when only evidence.py's changed)."""
    out: dict[str, set[str]] = {}
    for f, lines in changed_lines(ref).items():
        for n in functions_touching((ROOT / f).read_text(), lines, every=True):
            for name in names:
                if name in (n, n.rsplit(".", 1)[-1]):
                    out.setdefault(name, set()).add(f)
    return out


def record_tests(names: list[str], given: list[str] | None, root: Path = ROOT,
                 ref: str | None = None) -> list[str]:
    """The tests a --record runs: every caller's test file (runnable under mutmut) and any extra
    given. A given list that leaves a caller's out is refused, naming it: a shorter list hides
    survivors the full one shows, so each hand-picked re-record found a different one (PR9-02
    recurred twice: the hint printed the callers, main still took any --tests). `ref`: the
    --lines REF, whose diff says which file each name is."""
    callers = runnable(caller_tests(names, root, defining(names, ref) if ref else None))
    if given is None:
        return callers
    if missing := [t for t in callers if t not in given]:
        raise ValueError(f"--record leaves out callers' tests: {' '.join(missing)} "
                         "(omit --tests to run them all)")
    return [*callers, *(t for t in given if t not in callers)]


def rerun(problems: list[str], ref: str) -> str | None:
    """The run that clears check's refusals: only the refused functions, never --changed-since
    (it mutates every changed function, gated or not), over their callers' tests; None when only
    orphans are left."""
    names = _refused(problems)
    return (f"run: uv run python scripts/mutation.py {' '.join(names)} --lines {ref} --record"
            if names else None)   # --record runs every caller's tests itself (record_tests)


def _refused(problems: list[str]) -> list[str]:
    return [p.split("::", 1)[1].split(":", 1)[0] for p in problems if "no clean mutation" in p]


def record_split(problems: list[str], names: list[str], ref: str = "REF") -> str | None:
    """The refusal of a --record naming only some of the functions the gate refuses; None when it
    names them all. Retro 1b-3b-2-3: each part selects its own callers' tests, so each pays
    mutmut's serial stats phase (~3.4 h on AWS for imports.py; its mutants took 2 min)."""
    if left := [n for n in _refused(problems) if n not in names]:
        return (f"--record leaves out {' '.join(left)}, which the gate also refuses: a second "
                f"record pays the stats phase again; name them all, as the gate prints it:\n"
                f"{rerun(problems, ref)}")
    return None


def unnamed(entry: dict, mutants: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """The left mutants ((kind, old line, new line)) a GATE entry's equivalents don't explain:
    any that isn't a survivor, and a survivor seen more times than it is named."""
    named = Counter()
    for e in entry.get("equivalents", []):
        named[e["old"], e["new"]] += e["n"]
    seen = Counter(m[1:] for m in mutants if m[0] == "survived")
    return [m for m in mutants if m[0] != "survived" or seen[m[1:]] > named[m[1:]]]


def recorded(gate: dict, hashes: dict[str, str],
             left: dict[str, list[tuple[str, str, str]]]) -> tuple[dict, dict]:
    """GATE with each run function's hash written when every mutant left on its changed lines
    ((kind, old line, new line), not killed) is a survivor named in its equivalents, as many
    times as named; and the functions with any other left mutant (no test, timeout), unrecorded."""
    new = {k: dict(v) for k, v in gate.items()}
    unexplained = {}
    for key, h in hashes.items():
        entry = new.setdefault(key, {})
        entry.setdefault("equivalents", [])
        if bad := unnamed(entry, left.get(key, [])):
            unexplained[key] = bad
            entry.pop("hash", None)
        else:
            entry["hash"] = h
    return new, unexplained


def source_paths(root: Path = ROOT) -> list[str]:
    return tomllib.loads((root / "pyproject.toml").read_text())["tool"]["mutmut"]["source_paths"]


def outside_source_paths(files: list[str], paths: list[str]) -> list[str]:
    """The product .py files mutmut never mutates (tests, scripts, the frontend and the oracle,
    checked against the generators, are never product files)."""
    def product(f):
        return (f.endswith(".py") and not f.startswith(("tests/", "scripts/", "frontend/"))
                and f != "evals/reference_kpis.py")
    return sorted(f for f in files if product(f)
                  and not any(f == p or (p.endswith("/") and f.startswith(p)) for p in paths))


def undefined(functions: list[str], paths: list[str], root: Path = ROOT) -> list[str]:
    """The named functions no source_paths file defines (mutmut would have no mutant of them)."""
    files = [g for p in paths for g in ((root / p).rglob("*.py") if p.endswith("/")
                                        else [root / p])]
    defined = {n for g in files for n, _ in _defs(g.read_text(), every=True)}
    return [f for f in functions if f not in defined]


def changed_lines(ref: str) -> dict[str, set[int]]:
    """Per source_paths file, the HEAD lines the diff ref...HEAD adds or changes."""
    paths = source_paths()
    diff = subprocess.run(["git", "-C", str(ROOT), "diff", "-U0", f"{ref}...HEAD", "--", *paths],
                          capture_output=True, text=True, check=True).stdout
    touched: dict[str, set[int]] = {}
    f = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            f = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@") and f and f.endswith(".py"):
            start, _, n = line.split("+", 1)[1].split(" ", 1)[0].partition(",")
            # a pure deletion (",0") names the line before it: still a change to that function
            touched.setdefault(f, set()).update(range(int(start), int(start) + max(int(n or 1), 1)))
    return touched


def changed_functions(ref: str, every: bool = False) -> list[str]:
    """Every source_paths function mutmut mutates (every: all) the diff ref...HEAD adds or
    changes lines in."""
    return sorted({name for f, lines in changed_lines(ref).items()
                   for name in functions_touching((ROOT / f).read_text(), lines, every)})


def mutant_lines(mutated: str, source: str) -> dict[str, tuple[int, str, str]]:
    """Each mutant in mutmut's generated file → (the source line it changes, that line before,
    after): its function's def line in `source` plus the first line where it differs from the
    unmutated copy (`…__mutmut_orig`). One parse per file, never a `mutmut show` per mutant."""
    lines = mutated.splitlines()
    spans = {}
    for node in ast.parse(mutated).body:
        for d in ([node] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                  else node.body if isinstance(node, ast.ClassDef) else []):
            if isinstance(d, (ast.FunctionDef, ast.AsyncFunctionDef)):
                spans[d.name] = lines[d.lineno - 1:d.end_lineno]
    defs = {}
    for node in ast.parse(source).body:   # the def line (a mutant copy has no decorators)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs[node.name] = node.lineno
        elif isinstance(node, ast.ClassDef):
            defs |= {f"{node.name}.{m.name}": m.lineno for m in node.body
                     if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out = {}
    for name, body in spans.items():
        base, _, n = name.rpartition("__mutmut_")
        orig = spans.get(f"{base}__mutmut_orig")
        if not base or n == "orig" or orig is None or _function(name) not in defs:
            continue
        a, b = [orig[0].replace(f"{base}__mutmut_orig", base), *orig[1:]], \
            [body[0].replace(name, base), *body[1:]]
        i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        out[name] = (defs[_function(name)] + i, *((x[i].strip() if i < len(x) else "")
                                                   for x in (a, b)))
    return out


# measured: a fresh fork's first test imports the mutated agents (~20 s on the Mac). 1b-v-m m2:
# AWS's m6a cores run the tests ~3.5× slower (the slowest call 294 s, 74 s on the Mac), so 30 s
# capped the bound at 390 s and refused the record after the 3 h stats run
COLD_START_S = 60
MUTMUT_MULTIPLIER = 15   # written into the worktree's config: ours, never mutmut's default
# mutmut's smallest wall limit for a mutant is (Σ its tests' calls + timeout_constant) ×
# timeout_multiplier (workers/isolation.py, ForkRunner). Outside the bound's timed call it also
# holds the fork's cold import, the hung test's setup and teardown and pytest's start: the cap
# leaves two cold starts for them (review round 3: one left ~10 s), or mutmut calls a hang a
# timeout first
BOUND_CAP_S = COLD_START_S * MUTMUT_MULTIPLIER - 2 * COLD_START_S
HANG_LOG = ".hang_killed"   # the worktree file the conftest hook names bound-killed mutants in
# the memory a mutant's test process may add past its fork (1b-v-m m2 on AWS: two `changes`
# mutants grew a list to 12 and 22 GB and the kernel OOM-killed them, exit -9, before the hang
# bound): past it the test fails with MemoryError, named in HANG_LOG like the bound's kills
MUTANT_MEMORY = 4 * 2**30


def hang_bound(stats: dict) -> int:
    """Seconds any one test's call may run under a mutant: 10× the slowest call mutmut itself
    measured (its stats time the call phase, over the mutated copies), at least 5, at most
    BOUND_CAP_S. Retro 5.8c Part 6b (Part 2's class again): a mutant made a loop ask a fake
    forever; mutmut counted a timeout, which can't be named, and a 2 h record was lost. Past the
    bound the test fails: the hang is killed. A selection whose slowest call needs more than half
    the cap is refused: its bound would be under 2× a real test (fake kills)."""
    # ponytail: refused after mutmut's stats hour (its timings are what the bound reads); check
    # the preflight's --durations first if a slow selection ever costs that hour
    slowest = max(stats.get("duration_by_test", {}).values(), default=0)
    if slowest * 2 > BOUND_CAP_S:
        raise SystemExit(f"the slowest selected test's call takes {slowest:.0f} s: the hang bound "
                         f"would sit under 2× it (its cap is {BOUND_CAP_S} s); narrow --tests or "
                         f"raise COLD_START_S")
    return min(BOUND_CAP_S, max(5, math.ceil(10 * slowest)))


def mutant_env(stats: dict, hang_log: Path) -> dict:
    """The mutant run's environment: the bound through pytest-timeout's own variable, never
    mutmut's config (it hashes `pytest_add_cli_args`: a change re-runs the stats hour, and the
    config bounds the stats run too, where the first bound failed a cold first test); and the
    file the conftest hook names each mutant the bound killed in (PR #40 review: a slow
    equivalent killed by the bound read as an ordinary kill)."""
    return {**ENV, "PYTEST_TIMEOUT": str(hang_bound(stats)), "ANALYSTAI_HANG_LOG": str(hang_log),
            "ANALYSTAI_MUTANT_MEMORY": str(MUTANT_MEMORY)}


def run_mutants(wt: Path, globs: list[str], stats: dict, log: bool):
    """mutmut over the mutants, each test bounded: (its run, the mutants killed only by the
    bound, by name, for a human to read before a record)."""
    hang_log = wt / HANG_LOG
    env = mutant_env(stats, hang_log)
    print(f"each test bounded at {env['PYTEST_TIMEOUT']} s (10× the slowest call mutmut measured)",
          flush=True)
    run = subprocess.run([str(ROOT / ".venv/bin/mutmut"), "run", *globs], cwd=wt,
                         env=in_worktree(child_env(env), wt), capture_output=log, text=True)
    killed = sorted(set(hang_log.read_text().split())) if hang_log.is_file() else []
    return run, killed


def copied(wt: Path) -> list[str]:
    """mutmut's `also_copy`: every top-level entry git tracks in the worktree (a fresh worktree
    holds nothing else), but a whole `source_paths` entry, which mutmut copies and mutates itself.
    Part 2-tools: a hand list here lost five records to a file a test read that it lacked
    (P58-67: the Dockerfile, the README, `.gitignore`, test_read_gate's ignores, frontend's)."""
    tracked = subprocess.run(["git", "-C", str(wt), "ls-files"], capture_output=True, text=True,
                             check=True).stdout.splitlines()
    tops = {f.split("/", 1)[0] + ("/" if "/" in f else "") for f in tracked}
    return sorted(tops - set(source_paths(wt)))


def worktree_config(text: str, tests: list[str], debug: bool = False,
                    copy: list[str] | None = None) -> str:
    """The throwaway worktree's pyproject: mutmut's test selection; its constant covering a
    fork's cold start (its limit is (Σ calls + constant) × 15; at the default 1 a few fast tests
    gave under the cold import, so a hang read as a timeout); pytest-timeout timing the call
    only, the phase mutmut's stats measure (retro 5.8c Part 6b: a setup-timed bound failed every
    fork's cold first test). `debug`: mutmut prints pytest's own output (the stats phase only:
    without it a failed stats run said "Failed to run pytest" and nothing of why, r2a). `copy`:
    mutmut's `also_copy` (`copied()`), never a hand list in pyproject."""
    if "[tool.mutmut]\n" not in text or "[tool.pytest.ini_options]\n" not in text:
        raise SystemExit("pyproject.toml needs its [tool.mutmut] and [tool.pytest.ini_options] tables")
    return text.replace(
        "[tool.mutmut]\n", "[tool.mutmut]\n" + ("debug = true\n" if debug else "") +
        (f"also_copy = {json.dumps(copy)}\n" if copy is not None else "") +
        f"pytest_add_cli_args_test_selection = {json.dumps(tests)}\n"
        f"timeout_constant = {COLD_START_S}\n"
        f"timeout_multiplier = {MUTMUT_MULTIPLIER}\n").replace(
        "[tool.pytest.ini_options]\n", "[tool.pytest.ini_options]\ntimeout_func_only = true\n")


TEST_DB_CONTAINERS = ("aai-mariadb", "aai-mssql")   # scripts/test_dbs.sh's


def killed_beside(since: float) -> str:
    """The test databases the kernel OOM-killed since `since` (docker events), said as the cause of
    a red run: something ran beside it in colima's 6 GiB VM (P58-83: a reviewer's memory probes beside
    a record killed SQL Server; the preflight said only that two parity tests failed). "" if none."""
    try:
        got = subprocess.run(["docker", "events", "--since", str(int(since)), "--until",
                              str(int(time.time()) + 1), "--filter", "event=oom", "--format",
                              "{{.Actor.Attributes.name}}"], capture_output=True, text=True,
                             timeout=30)
    except (OSError, subprocess.TimeoutExpired):   # no docker here: no container to name
        return ""
    names = sorted({n for n in got.stdout.split() if n in TEST_DB_CONTAINERS})
    return (f"{', '.join(names)} OOM-killed during this run: something ran beside it in colima's "
            "VM (P58-83)") if names else ""


def preflight(tests: list[str], cwd: Path, wt: Path | None = None) -> str | None:
    """The selected tests once, in parallel, before mutmut's stats phase runs them serially (~1 h)
    and dies on the first red one (5.8c Part 6a: twice, ~2 h). None when green; else the failures.
    Green, its slowest call goes through hang_bound's refusal now, not after the stats (1b-v-m m2
    on AWS: 294 s, refused 3.5 h in)."""
    started = time.time()
    # one worker per CPU this run may use (taskset), at most 8: more would time the contention
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    # this interpreter, never ROOT's .venv: inside a mutation worktree ROOT is the worktree (no .venv)
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", str(min(8, cpus or 1)),
                          "-p", "no:cacheprovider", "-rf", "--durations=0", basetemp(wt or cwd),
                          *tests], cwd=cwd, env=in_worktree(child_env(), wt or cwd),
                         capture_output=True, text=True)
    if run.returncode == 0:
        calls = [float(ln.split("s ", 1)[0]) for ln in run.stdout.splitlines()
                 if re.match(r"[\d.]+s call ", ln)]
        hang_bound({"duration_by_test": {"slowest": max(calls, default=0)}})   # refuses, or not
        return None
    failed = "\n".join(ln for ln in run.stdout.splitlines()
                       if ln.startswith(("FAILED", "ERROR"))) or run.stdout[-2000:]
    return "\n".join(filter(None, [failed, killed_beside(started)]))


@contextmanager
def mutmut_tree(wt: Path):
    """The tree mutmut's stats phase runs in (source_paths + also_copy + mutmut's defaults), built
    by mutmut's own copy functions beside `mutants/`, for the preflight, then removed. 1b-v-m m2
    (P58-67's class: P58-81, Dockerfile, README, then `.gitignore`): the preflight ran in the git
    worktree, so a file a test reads but mutmut doesn't copy passed it and killed the record an
    hour later. Stryker's dry run runs in its sandbox for the same reason."""
    tree = wt / ".preflight"
    subprocess.run([sys.executable, "-c", "from mutmut.utils.file_utils import copy_src_dir, "
                    "copy_also_copy_files as also; copy_src_dir(); also()"],
                   cwd=wt, check=True, capture_output=True)   # its own process: config() caches
    (wt / "mutants").rename(tree)   # same depth and git standing as mutants/, which mutmut rebuilds
    try:
        yield tree
    finally:
        shutil.rmtree(tree, ignore_errors=True)


STATS_CACHE = ROOT / ".live" / "stats"


def cached_stats(tests: list[str]) -> Path:
    """Where mutmut's stats for these tests at HEAD's tree on this host are kept (1b-v-m m2 on
    AWS: two failures after the 3 h stats run each repeated it; the worktree took the stats with
    it). The host is in the key: its timings set the hang bound (AWS ran 3.5× the Mac's). Any
    commit is a new key: mutmut never re-measures which tests reach a changed function."""
    tree = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"],
                          capture_output=True, text=True, check=True).stdout.strip()
    key = json.dumps([tests, tree, socket.gethostname(), os.cpu_count()])
    return STATS_CACHE / f"{hashlib.sha256(key.encode()).hexdigest()[:16]}.json"


# retro 1b-3b-2-3: the stats phase ran 3.4 h silent and its length was guessed (1-2 h) to the
# user; each phase's time is kept per host kind (an EC2 host's name changes every launch) and the
# phase's own output streams to stats_progress() (pytest's [ 45%])
STATS_TIMES = STATS_CACHE / "durations.jsonl"


def stats_progress() -> Path:
    """This run's stats log: two runs from one checkout never read each other's output."""
    return ROOT / ".live" / f"stats-progress-{os.getpid()}.log"


def stats_runs(path: Path) -> list[dict]:
    """The timed stats phases, a line each; a line a kill cut mid-append is skipped."""
    out = []
    for ln in path.read_text().splitlines() if path.is_file() else []:
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    return out


def note_stats_time(path: Path, reused: bool, wrote: bool, files: int, s: float) -> None:
    """Keep a stats phase's time, only when it ran (stats not reused) and wrote its stats."""
    if reused or not wrote:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"host": host_kind(), "files": files, "s": round(s)}) + "\n")


def host_kind() -> str:
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return f"{sys.platform}-{cpus}cpu"


def stats_estimate(runs: list[dict], host: str, files: int) -> str:
    """The stats phase's expected length for `files` test files, scaled from its last run on host."""
    last = next((r for r in reversed(runs) if r["host"] == host), None)
    if last is None:
        return "no stats phase measured on this host yet"
    def span(s: float) -> str:
        return f"{s / 3600:.1f} h" if s >= 3600 else f"{round(s / 60)} min"
    return (f"~{span(last['s'] / last['files'] * files)} ({last['files']} test files took "
            f"{span(last['s'])} on this host last time)")


MIN_FREE_GB = 20  # measured: a two-function --lines run took 17.5 GB of mutants and caches
# the stats phase alone (the tree copy, mutmut's mutants/ and caches) took 3 GB on 1b-3d-1's record
# (15 → 12 GB free, 2026-12-21; 2-tools ran one at 10.1 GB free): 2× that
STATS_FREE_GB = 6


WORKER_GB = 3   # a worktree's tests' temp files, measured 2026-12-23: checkout tar + its unpacked copy


def free_gb() -> float:
    return shutil.disk_usage(tempfile.gettempdir()).free / 2**30


@functools.cache
def worktree_need_gb() -> float:
    """One worktree and its tests' temp files: HEAD's tracked bytes (git ls-tree -l) + WORKER_GB."""
    out = subprocess.run(["git", "-C", str(ROOT), "ls-tree", "-rl", "HEAD"], capture_output=True,
                         text=True, check=True).stdout
    size = sum(int(f[3]) for ln in out.splitlines() if (f := ln.split(None, 4))[3] != "-")
    return size / 2**30 + WORKER_GB


def short_of_disk(placing: bool = True) -> str | None:
    """The refusal when the disk can't hold a run (5.8c retro: one died at 'No space left on
    device' after its hour). None when it can. A run placing mutants needs MIN_FREE_GB; a --lines
    run is asked again only once it knows it places any (2-tools: one placing none, or a stats
    phase alone, was refused at 10.1 GB free and ran fine)."""
    need = MIN_FREE_GB if placing else STATS_FREE_GB
    free = shutil.disk_usage(tempfile.gettempdir()).free / 2**30
    return None if free >= need else (
        f"{free:.1f} GB free, a run {'placing mutants ' if placing else ''}needs {need} GB: "
        f"free space first")


def short_once_placed(placed: dict) -> str | None:
    """A --lines run's second ask, after the stats phase: the mutant floor, only when it placed any."""
    return short_of_disk() if placed else None


def unreached(stats: dict, functions: list[str]) -> list[str]:
    """The functions no selected test calls, from mutmut's stats (each of their mutants would
    be no_tests): known before any mutant runs, so a narrow --tests list fails in minutes."""
    hit = {_function(k) for k, t in stats.get("tests_by_mangled_function_name", {}).items() if t}
    return [f for f in functions if f not in hit]


def naming(function: str, root: Path = ROOT) -> list[str]:
    """The test files that name the function: where to look for the tests that reach it."""
    word = function.rsplit(".", 1)[-1]
    out = subprocess.run(["git", "-C", str(root), "grep", "-lw", word, "--", "tests/*.py"],
                         capture_output=True, text=True).stdout
    return out.split()


def uncommitted(paths: list[str], root: Path = ROOT) -> list[str]:
    """The paths (a test node id reads as its file) that differ from HEAD or are untracked: the
    worktree is HEAD, so a run would silently read their committed copy, or none."""
    files = [p.split("::", 1)[0] for p in paths]
    out = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", *files],
                         capture_output=True, text=True, check=True).stdout
    return sorted(line[3:] for line in out.splitlines())


def _refuse_uncommitted(paths: list[str]) -> None:
    if dirty := uncommitted(paths):
        print("uncommitted (the run reads HEAD): commit first: " + " ".join(dirty), file=sys.stderr)
        raise SystemExit(2)   # 1 means a missed plant or a survivor


def planted(text: str, old: str, new: str) -> str:
    """text with its one occurrence of old replaced; a plant that matches 0 or 2+ times is an
    error, never a silent no-op."""
    if text.count(old) != 1:
        raise ValueError(f"OLD occurs {text.count(old)} times (needs exactly 1)")
    return text.replace(old, new)


LOCK = ".lock"   # held by a live run; the kernel frees it on any death, SIGKILL too
LOCKLESS_S = 6 * 3600   # a folder with no lock: a run from code before the lock, alive up to this


def sweep(root: Path) -> list[Path]:
    """Folders under `root` a killed run left (retro 1b-3d-1: 2.4 GB while a record was refused
    for disk): those whose lock is free, past a minute (mid-creation it may not be taken yet), and
    lockless ones past LOCKLESS_S (a run from code before the lock: main's pre-push, suite.py).
    Removed, and git's record of their worktrees pruned; the list returned. A folder it can't read
    is said and kept, never a crash of the worktree that swept."""
    import fcntl
    gone = []
    for d in root.glob(f"{PREFIX}*"):
        if not d.is_dir() or d.is_symlink():
            continue
        age = 0.0
        try:
            age = time.time() - d.stat().st_mtime
            if age < 60:
                continue
            with open(d / LOCK) as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)   # released when f closes
        except FileNotFoundError:
            if not d.exists() or age < LOCKLESS_S:
                continue   # its run removed it meanwhile (review), or a lockless run's, still young
        except BlockingIOError:
            continue   # a live run's
        except OSError as e:   # a lock that is a folder, or unreadable (post-green audit)
            print(f"mutation: {d} kept: its lock can't be read ({e})", file=sys.stderr)
            continue
        shutil.rmtree(d, ignore_errors=True)
        if d.exists():
            print(f"mutation: {d} a killed run left could not be removed", file=sys.stderr)
        else:
            gone.append(d)
    if gone:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "prune"], check=False)
        print(f"mutation: removed {len(gone)} worktree folder(s) a killed run left", file=sys.stderr)
    return gone


@contextmanager
def worktree(ref: str = "HEAD"):
    """A detached worktree of ref under the system temp dir, removed on exit; the folders a
    killed run left are swept first."""
    import fcntl
    sweep(Path(tempfile.gettempdir()))
    if (free := free_gb()) < (need := worktree_need_gb()):   # every runner's floor (P58-67 rec 4)
        raise SystemExit(f"{free:.1f} GB free, a worktree and its tests need {need:.1f} GB: "
                         "free space first")
    with tempfile.TemporaryDirectory(prefix=PREFIX) as tmp, open(Path(tmp) / LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        wt = Path(tmp) / "mut"
        subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(wt), ref],
                       check=True, capture_output=True)
        try:
            yield wt
        finally:
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(wt)],
                           check=False)


def progress(got: dict[str, dict], total: int | None) -> str:
    """One line for --status: mutants run so far (of the run's total on changed lines, when it
    wrote one) and how many no test killed."""
    done = sum(c[k] for c in got.values() for k in ("killed", "survived", "no_tests", "timeout"))
    left = sum(c["survived"] + c["no_tests"] for c in got.values())
    return f"done {done}" + (f" of {total}" if total else "") + f", {left} not killed"


def without_spinner(text: str) -> str:
    """mutmut's output without its progress frames (each a '\\r'-separated spinner line)."""
    return "\n".join(line for line in text.splitlines() if line.strip() and line[0] not in SPINNER)


def status() -> int:
    """Scores so far of every mutation run still going (read from its worktree's .meta files)."""
    runs = sorted(Path(tempfile.gettempdir()).glob(f"{PREFIX}*/mut/mutants"))
    if not runs:
        print("no mutation run is going")
    for m in runs:
        got = scores([json.loads(p.read_text()) for p in m.rglob("*.meta")])
        total = m.parent / TOTAL
        print(f"{m.parent}: {progress(got, int(total.read_text()) if total.is_file() else None)}")
        for f, c in got.items():
            print(f"  {f:28} {c['score']}  " + " ".join(f"{k}={v}" for k, v in c.items()
                                                        if k != "score"))
    return 0


def plant_verdict(clean: int, bugged: int, clean_out: str = "") -> tuple[str, int]:
    """(word, exit) from pytest's exit on HEAD and with the plant. Caught only when the tests
    pass without the plant: a test already red (a cold cache, an ordering bug) proves nothing
    (retro 5.7b-2c: a plant said 'caught' on a test that failed on its own). Nor do tests that
    all skipped there (1b-3b-2-4 retro: no jq in the Linux image read as MISSED)."""
    if clean:
        return f"ERROR: the tests fail without the plant (pytest exit {clean})", 2
    if clean_out and not re.search(r"\b\d+ passed\b", clean_out):
        return "ERROR: no selected test ran without the plant (all skipped)", 2
    return {1: ("caught", 0), 0: ("MISSED: every selected test passed", 1)}.get(
        bugged, (f"ERROR: pytest exit {bugged}", 2))


def failure_line(stdout: str) -> str | None:
    """pytest's first `E` line: what a plant's proof pastes (P58-108), absent from its tail."""
    return next((ln for ln in stdout.splitlines() if ln.startswith("E ")), None)


def _plant_run(file: str, old: str, new: str, tests: list[str],
               keyword: str | None) -> tuple[int, str, str]:
    """(exit, verdict word, pytest's output) for one plant in a worktree of HEAD."""
    # this interpreter: in a worktree (push_checks.py detached, suite.py) ROOT has no .venv
    with worktree() as wt:
        cmd = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings", basetemp(wt),
               *tests, *(["-k", keyword] if keyword else [])]
        clean = subprocess.run(cmd, cwd=wt, env=in_worktree(child_env(), wt),
                               capture_output=True, text=True)
        src = wt / file
        try:
            src.write_text(planted(src.read_text(), old, new))
        except (ValueError, OSError) as e:
            return 2, f"ERROR: {e}", ""
        run = subprocess.run(cmd, cwd=wt, env=in_worktree(child_env(), wt), capture_output=True,
                             text=True) if not clean.returncode else clean
    word, code = plant_verdict(clean.returncode, run.returncode, clean.stdout)
    return code, word, run.stdout


def plant(file: str, old: str, new: str, tests: list[str], keyword: str | None) -> int:
    """0 when the selected tests pass on HEAD and one fails on the planted bug, 1 when every
    test passes with it, 2 otherwise (an error is not a catch)."""
    if dropped := [t for t in tests if t not in runnable(tests)]:
        print("left out (the gate never runs them: they read the sources mutmut rewrites): "
              + " ".join(dropped))
    if not (tests := runnable(tests)):
        print(f"plant in {file}: ERROR: no --tests the gate runs; put the check in another file")
        return 2
    code, word, out = _plant_run(file, old, new, tests, keyword)
    print("\n".join(filter(None, [failure_line(out), *out.strip().splitlines()[-3:]])))
    print(f"plant in {file}: {word}")
    return code


PLANT_KEYS = {"name", "file", "old", "new", "tests"}


def load_plants(path: str) -> list:
    """A Part's committed plant list: `PLANTS = [{name, file, old, new, tests}, ...]`, its value
    read as a literal (nothing in the file runs, and no escaping rules)."""
    for node in ast.parse(Path(path).read_text()).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["PLANTS"]:
            return ast.literal_eval(node.value)
    raise SystemExit(f"--plants: {path} has no `PLANTS = [...]`")


def plants(path: str) -> int:
    """Every plant of a list, one line each: CAUGHT, MISSED or ERROR with its `E` line or reason
    (1b-3b-2-4: a scratch runner printed an empty line for plants that never ran). The source
    guards' tests run too (a plant is a worktree, never mutmut's copy). A bad row is an ERROR row
    and the run goes on. Exit: 0 when every row is caught, else the worst row's (1 missed, 2 error)."""
    rows = load_plants(path)
    if not rows:   # "0 of 0 caught" is no proof (1b-3b-2-4 retro audit)
        print(f"--plants: {path} plants nothing")
        return 2
    good = [r for r in rows if isinstance(r, dict) and set(r) == PLANT_KEYS
            and isinstance(r["tests"], list) and r["tests"]]   # no tests = the whole suite runs
    if good:
        _refuse_uncommitted(sorted({p for r in good for p in [r["file"], *r["tests"]]}))
    codes = []
    for r in rows:
        name = r.get("name", "?") if isinstance(r, dict) else "?"
        if r not in good:
            keys = sorted(r) if isinstance(r, dict) else type(r).__name__
            code, word = 2, "ERROR"
            why = (f"its keys are {keys}, not {sorted(PLANT_KEYS)}" if keys != sorted(PLANT_KEYS)
                   else "it names no tests (none would run the whole suite)")
        else:
            code, verdict, out = _plant_run(r["file"], r["old"], r["new"], r["tests"], None)
            word = {0: "CAUGHT", 1: "MISSED"}.get(code, "ERROR")
            why = (failure_line(out) if code == 0 else None) or verdict
        codes.append(code)
        print(f"{name}  {word}  {why}", flush=True)
    print(f"{codes.count(0)} of {len(codes)} caught")
    return max(codes, default=0)


def record(changed: dict[str, set[int]], metas: list[dict], placed: dict, functions: list[str]):
    """Writes GATE for the run's GATED functions (HEAD's code; the run is a worktree of HEAD):
    each one's hash when every mutant left on its changed lines is a named equivalent."""
    kinds = {c: kind for kind, codes in (("survived", SURVIVED), ("no_tests", NO_TESTS),
                                         ("timeout", TIMEOUT)) for c in codes}
    hashes, left = {}, {}
    for f in (f for f in GATED if f in changed):
        source = _at("HEAD", f, ROOT)
        run = set(functions_touching(source, changed[f])) & set(functions)
        hashes |= {f"{f}::{n}": h for n, h in function_hashes(source).items() if n in run}
    for m in metas:
        for k, c in m.get("exit_code_by_key", {}).items():
            if k in placed and c not in KILLED:
                f, _, old, new = placed[k]
                left.setdefault(f"{f}::{_function(k)}", []).append((kinds.get(c, "not run"), old, new))
    path = ROOT / GATE
    gate, unexplained = recorded(json.loads(path.read_text()) if path.is_file() else {}, hashes, left)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(gate, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"recorded in {GATE}: {' '.join(k for k in hashes if k not in unexplained) or '(none)'}"
          f" (commit {GATE} before --check: it reads HEAD's)")
    for k, bad in unexplained.items():
        print(f"NOT recorded {k}: {len(bad)} left mutants are no named equivalent")


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)   # budget_minutes reads `--record` whole
    ap.add_argument("functions", nargs="*", help="function names (any module)")
    ap.add_argument("--tests", nargs="+", help="test files or node ids to run")
    ap.add_argument("-k", dest="keyword", help="pytest -k over the tests (leave slow ones out)")
    ap.add_argument("--json", help="also write the scores here")
    from scripts.push_checks import base_ref   # here: __main__ puts ROOT on sys.path first
    ap.add_argument("--changed-since", metavar="REF", type=base_ref, help="add the functions REF...HEAD changed")
    ap.add_argument("--lines", metavar="REF", type=base_ref, help="fail only on survivors on lines REF...HEAD "
                                                   "changed (the 5.7b-2 gate)")
    ap.add_argument("--status", action="store_true", help="scores so far of a running run")
    ap.add_argument("--plant", nargs=3, metavar=("FILE", "OLD", "NEW"), help="one planted bug")
    ap.add_argument("--plants", metavar="FILE", help="a committed plant list (PLANTS = [{name, "
                    "file, old, new, tests}]): every row run and said, tests per row")
    ap.add_argument("--check", metavar="REF", type=base_ref, help="the pre-push gate: GATED functions changed "
                                                   "since REF have a recorded clean gate")
    ap.add_argument("--record", action="store_true", help=f"with --lines: write {GATE} for each "
                    "GATED function whose left mutants are all named equivalents")
    args = ap.parse_args()
    # retro 1b-3b-2-3: `--tests=-rf` passed a pytest flag as a test, and a plant ran the whole suite
    if flags := [t for t in args.tests or [] if t.startswith("-")]:
        ap.error(f"--tests {' '.join(flags)}: not a test (a test file or node id); "
                 "-k is this script's own")
    for name in whole_selection():   # before any pytest starts: preflight, plant, mutmut
        print(f"{name} ignored: a mutation run reads every selected test", file=sys.stderr)
    if args.status:
        return status()
    if args.check is not None:
        # an empty or unknown ref read the index (`git show :f`) and passed (PR #73's audit); a
        # range is two commits, none
        if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify",
                           f"{args.check}^{{commit}}"], capture_output=True).returncode:
            print(f"pre-push: --check {args.check!r} names no commit", file=sys.stderr)
            return 2
        for p in (problems := check(args.check)):
            print(f"pre-push: {p}", file=sys.stderr)
        if hint := rerun(problems, args.check):
            print(hint, file=sys.stderr)
        return 1 if problems else 0
    if args.plants:
        return plants(args.plants)
    if args.record and not args.lines:
        ap.error("--record needs --lines REF (it records a gate on changed lines)")
    if args.record:
        try:
            names = [*args.functions, *(changed_functions(args.changed_since)
                                        if args.changed_since else [])]
            args.tests = record_tests(names, args.tests, ref=args.lines)
        except ValueError as e:
            ap.error(str(e))
        if split := record_split(check(args.lines), names, args.lines):
            ap.error(split)
    if not args.tests:
        ap.error("--tests is required (a --record finds its own: the callers' tests)")
    if not (args.record or args.plant) and (slow := [t for t in args.tests if _holds_slow(t)]):
        ap.error(f"a narrow run refuses {' '.join(slow)} (whatever -k): the oracle is ~6 of the "
                 "8.5 min the narrow files take and a 4 h run with it never finished; --record "
                 "runs them when they call the code")
    if args.plant:
        _refuse_uncommitted([args.plant[0], *args.tests])
        return plant(*args.plant, args.tests, args.keyword)
    _refuse_uncommitted([*source_paths(), *args.tests])
    if dropped := [t for t in args.tests if t not in runnable(args.tests)]:
        print("left out (they read the sources mutmut rewrites): " + " ".join(dropped))
        args.tests = runnable(args.tests) or ap.error("no --tests left to run")
    if args.changed_since:
        args.functions = sorted({*args.functions, *changed_functions(args.changed_since)})
        print(f"changed since {args.changed_since}: {' '.join(args.functions) or '(none)'}")
        if skipped := sorted(set(changed_functions(args.changed_since, every=True)) - set(args.functions)):
            print(f"not mutated (decorated: mutmut skips them; their tests are their check): "
                  f"{' '.join(skipped)}")
        diff = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "--diff-filter=d",
                               f"{args.changed_since}...HEAD"], capture_output=True, text=True,
                              check=True).stdout.split()
        if outside := outside_source_paths(diff, source_paths()):
            print(f"NOT MUTATED, changed but outside [tool.mutmut] source_paths (add a file "
                  f"there to gate it): {' '.join(outside)}")
        if not args.functions:
            return 0
    if not args.functions:
        ap.error("name a function, or pass --changed-since")
    if missing := undefined(args.functions, source_paths()):
        ap.error(f"no [tool.mutmut] source_paths file defines {' '.join(missing)} (add its file "
                 f"there)")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    if short := short_of_disk(placing=not args.lines):   # --lines: asked again once placed
        print(short, file=sys.stderr)
        return 2
    with worktree() as wt:
        cfg = wt / "pyproject.toml"
        tests = [*args.tests, *(["-k", args.keyword] if args.keyword else [])]
        globs = [f"*.x_{f}__mutmut_*" if "." not in f else
                 f"*.xǁ{f.replace('.', 'ǁ')}__mutmut_*" for f in args.functions]
        placed = {}
        base, copy = cfg.read_text(), copied(wt)
        cfg.write_text(worktree_config(base, tests, debug=True, copy=copy))
        cached, stats = cached_stats(tests), wt / "mutants" / "mutmut-stats.json"
        if not cached.is_file():   # kept stats: these tests already ran green here, serially
            with mutmut_tree(wt) as tree:   # the stats phase's tree, never the worktree's
                red = preflight(tests, tree, wt)   # its temp beside wt, never inside the tree
            if red:   # minutes, not the stats phase's hour
                print(f"the selected tests are red on {head}: fix them first\n{red}",
                      file=sys.stderr)
                return 2
        else:   # mutmut loads it and measures only tests it doesn't name
            stats.parent.mkdir(exist_ok=True)
            shutil.copy(cached, stats)
            print(f"stats: reused {cached}", flush=True)
        # generate the mutants and mutmut's stats (which tests reach each function); the run
        # below loads the same stats. pytest's own output, so a failed stats run says why
        files = len({t.split("::", 1)[0] for t in args.tests})
        reused, progress = cached.is_file(), stats_progress()
        if not reused:
            print(f"stats phase: {files} test files, serially: "
                  f"{stats_estimate(stats_runs(STATS_TIMES), host_kind(), files)}; "
                  f"progress: tail {progress}", flush=True)
        progress.parent.mkdir(exist_ok=True)
        began = time.time()
        with progress.open("w") as out:
            gen = subprocess.run([str(ROOT / ".venv/bin/mutmut"), "run", "no_such_mutant"], cwd=wt,
                                 env=in_worktree(child_env(), wt), stdout=out,
                                 stderr=subprocess.STDOUT, text=True)
        gen.stdout, gen.stderr = progress.read_text(), ""
        note_stats_time(STATS_TIMES, reused, stats.is_file(), files, time.time() - began)
        cfg.write_text(worktree_config(base, tests, copy=copy))   # the mutants' runs: quiet
        measured = json.loads(stats.read_text()) if stats.is_file() else {}
        if stats.is_file():
            cached.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(stats, cached)   # before any refusal below: a retry skips the 3 h
            lost = unreached(measured, args.functions)
        elif "could not find any test case for any mutant" in gen.stdout:   # it saves none then
            lost = args.functions
        else:
            print(gen.stdout[-3000:] + gen.stderr[-3000:], file=sys.stderr)
            print("mutmut wrote no stats (its output is above)", file=sys.stderr)
            return 2
        if lost:
            for f in lost:
                print(f"no selected test reaches {f}; tests that name it: "
                      f"{' '.join(naming(f)) or '(none)'}", file=sys.stderr)
            return 2   # 1 means a survivor
        if args.lines:   # the gate judges changed lines: run only the mutants on them
            changed = changed_lines(args.lines)
            for f, lines in changed.items():
                if (mutated := wt / "mutants" / f).is_file():
                    module = f.removesuffix(".py").replace("/", ".")
                    placed |= {f"{module}.{k}": (f, *m) for k, m in
                               mutant_lines(mutated.read_text(), (wt / f).read_text()).items()
                               if m[0] in lines and _function(k) in args.functions}
            globs = sorted(placed) or ["no_such_mutant"]
            print(f"{len(placed)} mutants on lines changed since {args.lines}")
            if short := short_once_placed(placed):   # the stats are kept: a retry skips them
                print(short, file=sys.stderr)
                return 2
            (wt / TOTAL).write_text(str(len(placed)))   # --status: done N of this
        # into a log file, mutmut's spinner frames ('\r') are megabytes: keep its other lines
        log = not sys.stdout.isatty()
        run, bound_killed = run_mutants(wt, globs, measured, log)
        if log:
            print(without_spinner(run.stdout + run.stderr), flush=True)
        if bound_killed:   # a hang, or a slow equivalent: read each before trusting the record
            print(f"killed by the time or memory bound ({len(bound_killed)}; check each is a hang "
                  f"or a runaway, not a slow equivalent): {' '.join(bound_killed)}", flush=True)
        metas = [json.loads(p.read_text()) for p in (wt / "mutants").rglob("*.meta")]
        got = scores(metas)
        if args.lines and run.returncode:   # never '0 survivors' from a run that never ran
            print(f"MUTMUT FAILED (exit {run.returncode}): no survivor count; see its output above")
        elif args.lines:   # every mutant run is on a changed line: each survivor fails the gate
            codes = {k: c for m in metas for k, c in m.get("exit_code_by_key", {}).items()
                     if c in SURVIVED | NO_TESTS and k in placed}
            on = sorted(codes)
            left = {}
            for k in on:
                f, _, old, new = placed[k]
                kind = "survived" if codes[k] in SURVIVED else "no_tests"
                left.setdefault(f"{f}::{_function(k)}", []).append((kind, old, new))
            gate = json.loads(path.read_text()) if (path := ROOT / GATE).is_file() else {}
            bad = {key: unnamed(gate.get(key, {}), ms) for key, ms in left.items()}
            unexplained = sum(map(len, bad.values()))
            print(f"survivors on lines changed since {args.lines}: {len(on)}, "
                  f"{len(on) - unexplained} of them named equivalents in {GATE}")
            for k in on:   # the changed line itself: no `mutmut show` needed to judge it
                f, n, old, new = placed[k]
                kind = "survived" if codes[k] in SURVIVED else "no_tests"
                named = (kind, old, new) not in bad[f"{f}::{_function(k)}"]
                print(f"  {f}:{n}  {k}{'  (named equivalent)' if named else ''}"
                      f"\n    - {old}\n    + {new}")
            if args.record:
                record(changed, metas, placed, args.functions)
    got = {f: got.get(f, {"score": None}) for f in args.functions}
    print(f"mutation scores at {head} (tests: {' '.join(args.tests)})")
    for f, c in got.items():
        counts = " ".join(f"{k}={v}" for k, v in c.items() if k != "score")
        print(f"  {f:28} {c.get('score')}  {counts}")
    if args.json:
        Path(args.json).write_text(json.dumps({"head": head, "tests": args.tests, "scores": got},
                                              indent=1))
    if args.lines:
        return 1 if run.returncode or unexplained else 0
    return 1 if run.returncode or any(c.get("survived") or c.get("no_tests")
                                      for c in got.values()) else 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from scripts.live import live
    with live("mutation", minutes=budget_minutes(sys.argv)):   # survivors kept in .live/ (a cut output cost a rerun)
        sys.exit(main())   # inside: live's last line says this code (retro 1b-v-1)
