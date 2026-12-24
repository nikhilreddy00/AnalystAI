"""The pre-push hook's decisions, in one tested place (.githooks/pre-push calls these).

    uv run python scripts/push_checks.py e2e <base>       # prints yes / no: the push needs Playwright
    uv run python scripts/push_checks.py linux <base>     # prints yes / no: the Linux-only tests run
    uv run python scripts/push_checks.py linux-tests      # those test files
    uv run python scripts/push_checks.py importers <base> # the tests that import a changed module
    uv run python scripts/push_checks.py readers <base>   # the tests that name a changed doc
    uv run --no-project python scripts/push_checks.py pip-audit <req.txt>   # CI's audit, its ignores here
    uv run python scripts/push_checks.py gitleaks         # exit 1: the local gitleaks isn't CI's
    uv run python scripts/push_checks.py failed <dir>     # each report's failing cases, and how to read one

Retro 5.8c Part 6a: a push whose golden moved skipped Playwright (opt-in only) and CI found the
stale tiles; a red $0 eval said only "a suite failed" and its case took eight calls to find."""
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path

# a push of only these never changes what the browser shows: every other path runs Playwright
# (fail-safe: a new product folder runs it without anyone listing it)
# (a different question from scripts/ledger.py NOT_PRODUCT, "does this change what the product
# does": scripts/ moves the browser's fixtures here, and is no product change there)
NO_UI = ("docs/", "tests/", "evals/cases/", "evals/reports/", ".claude/", ".githooks/")


def base_ref(ref: str) -> str:
    """A branch's base as typed, or a refusal: local main is never updated here (CI and the AWS
    host made one, the Mac's went stale), and a base read from it measured an old main 14 times
    (D1-59). One rule for every script that takes a base. Exit 2, a usage error: 1 means "differs"
    or "the gate failed" in its callers (review). Any case: the Mac's refs are case-blind."""
    if ref.startswith("-"):
        why = "is one of git's options, never a base"
    elif re.fullmatch(r"(refs/)?(heads/)?main([~^@].*)?", ref, re.IGNORECASE):   # @{n}: its reflog
        why = "is local main, which nothing here updates: pass origin/main or a merge-base sha"
    else:
        return ref
    print(f"{ref!r} {why}", file=sys.stderr)
    raise SystemExit(2)


# pip-audit (blocking since 6c-fixes-1b-1, U20): each advisory with no usable fix, once, with its
# reason and the day it is looked at again; past that day the audit itself stops, in CI and in
# the hook, as a new advisory does (retro 1b-3d-2, P58-124: three copies and dates nothing read).
# Review: check PyPI and OSV for a fixed release; bump it and drop the ignore, or move the date
# with what was checked.
AUDIT_IGNORES = {
    **{v: ("orjson 3.11.9", "transitive (langgraph's Postgres store, unused; LangSmith tracing, "
           "off); OSV: last affected 3.13.0, the latest; checked 2026-12-23", "2027-01-06")
       for v in ("PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406")},
    "CVE-2026-137940": ("pillow 13.0.0", "GHSA-rr9w-vmjp-9cg9, ImageMath division; transitive "
                        "(matplotlib, python-pptx), nothing calls ImageMath; OSV: last affected "
                        "13.0.0, the latest; checked 2026-12-23", "2027-01-06"),
    "CVE-2026-141598": ("wcmatch 11.2", "GHSA-5fhc-4v76-7q52, a 3+ `**` glob backtracks; fixed in "
                        "13.0.0, but e2b 2.68.0 (the latest) requires wcmatch<13; only e2b's "
                        "template builder calls it, unused here; checked 2026-12-23", "2027-01-06"),
}


def audit_command(req: str) -> list[str]:
    return ["uvx", "pip-audit==2.10.1", "-r", req, "--disable-pip", "--no-deps",
            *(a for v in AUDIT_IGNORES for a in ("--ignore-vuln", v))]


def audit_expired(today) -> list[str]:
    """One line per ignore whose review day has passed (on the day itself: still due). A day is
    a date (`fromisoformat` raises on "2027-1-6", which as a string sorted a year late)."""
    from datetime import date
    return [f"pip-audit: {v} ({pkg}) passed its review {review}: check PyPI and OSV for a fix, then "
            f"bump it and drop the ignore, or move the date in AUDIT_IGNORES "
            f"(scripts/push_checks.py) with what you checked"
            for v, (pkg, _, review) in AUDIT_IGNORES.items() if today > date.fromisoformat(review)]


# Every CI step, by its whole `run:` or `uses:` text: the text the pre-push hook runs it with,
# or why only CI runs it. Retro 5.8c Part 6b (P58-33, third time):
# gitleaks ran only in CI, so a made-up key in a test failed CI after the push. A CI step added
# without a line here fails tests/test_push_checks.py.
SETUP = "CI only: setup"
# Keys are the whole step, exactly (PR #40 review: prefixes let a new step that starts like a
# known one pass as known): a changed CI step fails the test until its line is written again.
_ZERO = "uv run python -m evals.run {} --k 1 --max-usd 0.01 --fail-under 1.0"
_HOOK_ZERO = 'uv run python -m evals.run "$suite" --k 1 --max-usd 0.01 --fail-under 1.0'
CI_STEPS = {
    "actions/checkout": SETUP, "astral-sh/setup-uv": SETUP, "actions/setup-node": SETUP,
    'odbcinst -q -d | grep -q "ODBC Driver 18" || (curl -sSL "https://packages.microsoft.com/'
    'config/ubuntu/$(lsb_release -rs)/packages-microsoft-prod.deb" -o /tmp/ms.deb && sudo dpkg -i'
    ' /tmp/ms.deb && sudo apt-get update -q && sudo ACCEPT_EULA=Y apt-get install -yq msodbcsql18'
    ' unixodbc)': SETUP,
    "uv sync --frozen --extra dev": SETUP, "uv sync --frozen": SETUP, "npm ci": SETUP,
    "npx playwright install --with-deps chromium": SETUP,
    "actions/upload-artifact": "CI only: the manual eval's report",
    "gitleaks/gitleaks-action": "gitleaks git",
    "uv export --frozen --no-hashes --no-emit-project --format requirements-txt -o req.txt":
        "uv export --frozen --no-hashes --no-emit-project --format requirements-txt -o .live/req.txt",
    # its ignores: AUDIT_IGNORES (no project env in the security job: push_checks is stdlib only)
    "uv run --no-project python scripts/push_checks.py pip-audit req.txt":
        "uv run --no-project python scripts/push_checks.py pip-audit .live/req.txt",
    "uv run ruff check .": "uv run ruff check .",
    "uv run lint-imports": "uv run lint-imports",
    # touched + gates; PREPUSH_FULL=1 all (CI's --durations only prints the calls: bounds.json's)
    "uv run pytest -q -n auto --durations=0 --durations-min=1.0": "uv run pytest -q -n 8",
    "uv run pytest -q -n auto tests/test_deletion.py tests/test_workspace_store.py "
    "tests/test_imports_store.py "
    "tests/test_run_store.py tests/test_durable_runs.py tests/test_workspace_perf.py":
        "CI only: the stores on asyncpg need CI's Postgres service",
    'uv run python scripts/push_checks.py evidence "$HEAD_SHA"':   # 1b-v-1
        "uv run python scripts/push_checks.py evidence HEAD",
    'uv run python scripts/mutation.py --check "$(git merge-base HEAD origin/main)"':
        'uv run python scripts/mutation.py --check "$base"',
    'uv run python scripts/diff_mutants.py "$(git merge-base HEAD origin/main)" --check':
        'uv run python scripts/diff_mutants.py "$base" --check',
    _ZERO.format("visualization"): _HOOK_ZERO,
    _ZERO.format("cleaning"): _HOOK_ZERO,
    _ZERO.format("ingestion"): _HOOK_ZERO,
    "uv run python -m evals.run quality --checks-only --k 1 --max-usd 0.01 --fail-under 0.85":
        "uv run python -m evals.run quality --checks-only --k 1 --max-usd 0.01 --fail-under 0.85",
    'uv run python -m evals.run "$SUITE" --k "$K"': "CI only: the manual paid eval",
    "npx tsc --noEmit": "npx tsc --noEmit",
    "npm run lint": "npm run lint",
    "node --experimental-strip-types --test src/lib/*.test.ts":
        "node --experimental-strip-types --test src/lib/*.test.ts",
    "npx playwright test": "npx playwright test",
    # P58-118: builds three images (~10 min) and needs a docker daemon the hook can't assume
    "bash scripts/compose_check.sh": "CI only: the compose stack needs docker (colima: run it by hand)",
}


def gitleaks_pin(ci_yml: str) -> str:
    """The gitleaks version CI pins (one source: ci.yml's GITLEAKS_VERSION)."""
    m = re.search(r"GITLEAKS_VERSION:\s*([0-9.]+)", ci_yml)
    if not m:
        raise SystemExit("ci.yml pins no GITLEAKS_VERSION")
    return m[1]


def gitleaks_refusal(found: str, pin: str) -> str | None:
    """None when the local gitleaks is CI's; else why the push stops (PR #40 review: another
    version reads other rules, so a scan can pass here and fail in CI, P58-33's class)."""
    if found.strip().lstrip("v") == pin:
        return None
    return (f"pre-push: CI pins gitleaks {pin}, this machine has {found.strip() or 'none'}. "
            f"Install {pin}, or move GITLEAKS_VERSION in .github/workflows/ci.yml after a "
            "full-history scan with the new one (gitleaks git --redact .)")


def ci_step(text: str) -> str | None:
    """The CI_STEPS key that is this CI step's `run:`/`uses:` text, exactly, or None."""
    return text if text in CI_STEPS else None


def needs_e2e(paths: list[str]) -> bool:
    """True when a changed file can move what the browser shows (product code, a pack, the
    golden, a fixture, the frontend): anything but docs, tests, eval cases/reports and markdown."""
    return any(not (p.startswith(NO_UI) or p.endswith(".md")) for p in paths if p)


# Retro 6c-fixes-1a (P58-84): Linux-only behaviour (RLIMITs, VmHWM across exec, Arrow's exit abort)
# was first seen in CI. The tests that read it, by what they do: a Linux skipif or a PEAK_MB child.
LINUX_ONLY = r'sys\.platform [!=]= "linux"|PEAK_MB \+'
# what those tests read besides themselves: the readers, the peak helper, the dependencies (Arrow),
# and the runner itself
LINUX_READS = ("connectors/", "memory/session_data.py", "tests/conftest.py", "pyproject.toml", "uv.lock",
               "scripts/linux_tests.sh")


def linux_tests() -> list[str]:
    """The test files of Linux-only behaviour (a new one joins by doing it)."""
    return subprocess.run(["git", "grep", "-lE", LINUX_ONLY, "--", "tests/test_*.py"],
                          capture_output=True, text=True, check=True).stdout.split()


def needs_linux(paths: list[str], tests: list[str]) -> bool:
    """True when a changed file is one of those tests or something they read."""
    return any(p in tests or p.startswith(LINUX_READS) for p in paths if p)


TEST_FILE = re.compile(r"tests/test_\w+\.py")
DOTTED = re.compile(r"[A-Za-z_]\w*(\.\w+)+")


PY_PATH = re.compile(r"(?:[\w-]+/)+\w+\.py")
# an import line inside a string: code a test runs in a child (`_in_a_child(f"""from a.b import c
# …""")`, `python -c`); a regex, since an f-string's pieces don't parse on their own
CODE_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+([\w, ]+)|import\s+([\w., ]+))", re.M)


def _imported(text: str, package: str | None = None) -> set[str]:
    """Every module a file imports: `from a.b import c` counts as both a.b and a.b.c, and a dotted
    string (`monkeypatch.setattr("a.b.X", …)`, `import_module("a.b")`) as the path it names; a
    path string (`scripts/x.py`, run by a subprocess) as its module; an import line inside a
    string as an import. `package`: the file's own package, to resolve relative imports (unread
    without it)."""
    names = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if DOTTED.fullmatch(value):
                names.add(value)
            elif PY_PATH.fullmatch(value):
                names.add(value[:-3].removesuffix("/__init__").replace("/", "."))
            if "import" in value:
                for m in CODE_IMPORT.finditer(value):
                    if m[1]:
                        names.add(m[1])
                        names.update(f"{m[1]}.{a.strip()}" for a in m[2].split(",") if a.strip())
                    else:
                        names.update(a.strip().split(" ")[0] for a in m[3].split(","))
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and (node.module or node.level):
            if node.level and package is None:
                continue
            base = (importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                    if node.level else node.module)
            names.add(base)
            names.update(f"{base}.{a.name}" for a in node.names)
    return names


def import_closure(texts: Mapping[str, str]) -> dict[str, set[str]]:
    """Per .py file (repo path → its text), every repo file it imports, directly or through the
    files those import: what a test can load. Importing a.b.c loads a and a.b too."""
    module = {p: p[:-3].removesuffix("/__init__").replace("/", ".") for p in texts}
    path_of = {m: p for p, m in module.items()}
    direct = {}
    for p, text in texts.items():
        package = module[p] if p.endswith("__init__.py") else module[p].rpartition(".")[0]
        try:
            with warnings.catch_warnings():   # another file's invalid escapes: not ours to say
                warnings.simplefilter("ignore", SyntaxWarning)
                warnings.simplefilter("ignore", DeprecationWarning)
                names = _imported(text, package or None)
        except (SyntaxError, ImportError, ValueError):   # unparseable, or a relative import past the top
            direct[p] = set(texts)   # unread: it may reach anything, so it is kept (review, 2-tools)
            continue
        direct[p] = {path_of[q] for n in names for q in _prefixes(n) if q in path_of}
    out: dict[str, set[str]] = {}
    for p in texts:
        seen, todo = set(), [p]
        while todo:
            for q in direct[todo.pop()] - seen:
                seen.add(q)
                todo.append(q)
        out[p] = seen
    return out


def _prefixes(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _bound(node: ast.stmt) -> list[str] | None:
    """The names a top-level statement binds; None when a test can't reach its change by a name
    (a call at import, an `if`/`try` block, a tuple or subscript target)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [(a.asname or a.name).split(".")[0] for a in node.names]
    targets = (node.targets if isinstance(node, ast.Assign)
               else [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else [])
    if targets and all(isinstance(t, ast.Name) for t in targets):
        return [t.id for t in targets if isinstance(t, ast.Name)]
    return None


def changed_defs(old: str | None, new: str | None) -> set[str] | None:
    """The names bound by each top-level statement that changed, was added or removed (compared
    one statement at a time, by ast.dump: moved lines and comments don't count). None, meaning
    every importer, for a new or deleted file, one that doesn't parse, or a changed statement
    no name covers (the guards' review: those gave an empty set, so no importer ran)."""
    if old is None or new is None:
        return None
    try:
        a, b = ({ast.dump(n): n for n in ast.parse(t).body} for t in (old, new))
    except SyntaxError:
        return None
    names = set()
    for key in a.keys() ^ b.keys():
        node = a.get(key) or b[key]
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue   # a docstring
        if (bound := _bound(node)) is None:
            return None
        names.update(bound)
    return names


def importers(paths: list[str], tests: dict[str, str],
              names: Mapping[str, set[str] | None] | None = None) -> list[str]:
    """The test files that import a changed module and name one of its changed definitions
    (retro 1b-3b-1, PR2-04: a changed signature's caller in an untouched test failed first in CI).
    A module with no `names` entry counts every importer. ponytail: a caller reached through
    another module, or by a name the test never spells, is CI's to find."""
    mods = {p: p[:-3].removesuffix("/__init__").replace("/", ".") for p in paths if p.endswith(".py")}
    names = names or {}

    def uses(text: str) -> bool:
        imported = _imported(text)
        for path, m in mods.items():
            if any(n == m or n.startswith(m + ".") for n in imported):
                want = names.get(path)
                if want is None or any(re.search(rf"\b{re.escape(w)}\b", text) for w in want):
                    return True
        return False
    return sorted(t for t, text in tests.items() if uses(text))


def doc_readers(paths: list[str], tests: dict[str, str]) -> list[str]:
    """The test files that name a changed file that isn't Python: by its path, its file name, or
    its folder as a quoted path part (`ROOT / "docs" / "baselines"`). Retro 1b-3d-2 (P58-127):
    a doc imports nothing, so the importer pick never ran its guard; a hand list of guards
    missed the next one. ponytail: "docs" alone names every doc, so a doc at the top of docs/
    is found by its name only; a test reaching its doc by a glob or an f-string isn't picked
    (the note guards run anyway, first, in the hook's fixed list)."""
    words = set()
    for p in paths:
        if p.endswith(".py"):
            continue
        name, folder = p.rsplit("/", 1)[-1], (p.rsplit("/", 2)[-2] if p.count("/") > 1 else "")
        words |= {p, name} | ({f'"{folder}"'} if folder else set())
    return sorted(t for t, text in tests.items() if any(w in text for w in words))


def failed(directory: Path) -> list[str]:
    """One line per failing case of each report in `directory`, with the command that shows it."""
    out = []
    for path in sorted(directory.glob("*.json")):
        runs = json.loads(path.read_text()).get("runs", {})
        for cid, rs in runs.items():
            if not all(r.get("passed") for r in rs):
                out.append(f"  {cid}: uv run python -m evals.report {path} {cid}")
    return out


# a test that runs git or reads the branch through scripts/ledger.py (retro 1b-3b-2-3)
GIT_READ = re.compile(r"""[\[(]\s*["']git["']|_git\(|part_commits|merged_branches|transcript_points"""
                       r"|abbrev-ref")


def git_readers(root: Path) -> list[str]:
    """The test files that read git: before a push they run again in a `--detach` worktree of HEAD
    (suite.py's tree) and in mutmut's copy of it (a record's preflight's), P58-81's trees."""
    return sorted(f"tests/{p.name}" for p in (root / "tests").glob("test_*.py")
                  if GIT_READ.search(p.read_text()))


def detached() -> int:
    """The git readers, as HEAD has them, run in a `--detach` worktree of HEAD, then (the source
    guards out) as a mutation record's preflight runs them, in mutmut's copy (PR #73: red only
    there, a git pathspec read from the copy's folder). Pytest's exit, or 1."""
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))   # run as a script
    from scripts.mutation import (basetemp, copied, in_worktree, mutmut_tree, preflight, runnable,
                                  worktree, worktree_config)
    with worktree() as wt:
        if not (files := git_readers(wt)):   # no paths would make pytest run the whole suite
            print("pre-push: no test reads git (push_checks.GIT_READ matched none): fix the pattern")
            return 2
        # this checkout's .venv: a worktree has none
        code = subprocess.run([str(root / ".venv/bin/python"), "-m", "pytest", "-q", "-n", "8",
                               "-p", "no:cacheprovider", basetemp(wt), *files], cwd=wt,
                              env=in_worktree(dict(os.environ), wt)).returncode
        if not (tests := runnable(files)):
            return code
        cfg = wt / "pyproject.toml"   # the record's setup: also_copy, every tracked top entry
        cfg.write_text(worktree_config(cfg.read_text(), tests, copy=copied(wt)))
        with mutmut_tree(wt) as tree:
            red = preflight(tests, tree, wt)
        if red:
            print(f"pre-push: git readers red in mutmut's tree (P58-81):\n{red}")
        return code or (1 if red else 0)


HANDOFF_DIR = Path(__file__).resolve().parents[1] / "docs" / "handoff"


def unticked(branch: str, handoffs: dict[str, str]) -> list[str]:
    """Retro 1b-3b-2-3b: a branch `<phase>-<id>` whose entry `- [ ] **<id>` (the bold may go on in
    words) is still open in its own phase's handoff (`phase5_8c.md` is 5.8c's). The tick rides on
    the Part's own branch: a branch holding only the tick can't pass tests/test_plan_steps.py
    (every merged branch needs its Part). Whole ids only."""
    if "-" not in branch:   # main, a detached HEAD, a push with no branch named
        return []
    phase, id_ = branch.split("-", 1)
    own = re.compile(rf"^\s*- \[ \] \*\*{re.escape(id_)}(?:\*\*|[:\s])", re.M)
    return [f"handoff not ticked: {branch} is {path}'s **{id_}**: tick it in this branch"
            for path, text in sorted(handoffs.items())
            if Path(path).stem == "phase" + phase.replace(".", "_") and own.search(text)]


def main(argv: list[str]) -> int:
    cmd, arg = (*argv, "")[:2]
    if cmd in ("e2e", "linux", "importers", "readers"):   # each takes a base
        arg = base_ref(arg)
    if cmd == "detached":   # push_checks.py detached: the git readers in a detached worktree
        return detached()
    if cmd == "evidence":   # push_checks.py evidence <head>: weakened tests, proof, follows row
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # run as a script
        from scripts.evidence import Unreadable, check
        try:
            problems = check(arg or "HEAD", os.environ.get("GITHUB_EVENT_NAME") == "pull_request")
            # the PR's branch in CI (it checks out a merge commit), the merge gate: it stops there.
            # The hook says it and lets the push through: a push of unfinished work is ordinary,
            # and a block there pushes a false tick or --no-verify (review)
            ci_branch = os.environ.get("GITHUB_HEAD_REF")
            branch = ci_branch or subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=HANDOFF_DIR, capture_output=True,
                text=True, check=True).stdout.strip()
            ticks = unticked(branch, {f"docs/handoff/{p.name}": p.read_text()
                                      for p in HANDOFF_DIR.glob("*.md")})
            if ci_branch:
                problems += ticks
            for line in ([] if ci_branch else ticks):
                print(f"warning: {line} (CI, the merge gate, stops on it)")
        except subprocess.CalledProcessError as e:   # no origin/main, a head that isn't a commit
            print(f"evidence: {' '.join(e.cmd)} failed: {e.stderr.strip()}")
            return 2
        except Unreadable as e:   # a test file that doesn't parse: never a pass
            print(f"evidence: {e}")
            return 2
        if problems:
            print("evidence: explain each in a docs/proof/<part>/README.md `## Tests changed` "
                  "section (paste, then replace <why>), or fix it:")
            print("\n".join(problems))
            return 1
        return 0
    if cmd == "gitleaks":   # push_checks.py gitleaks: exit 1 when the local version isn't CI's
        root = Path(__file__).resolve().parents[1]
        found = subprocess.run(["gitleaks", "version"], capture_output=True, text=True).stdout
        if why := gitleaks_refusal(found, gitleaks_pin(
                (root / ".github/workflows/ci.yml").read_text())):
            print(why)
            return 1
        return 0
    if cmd in ("e2e", "linux"):
        changed = subprocess.run(["git", "diff", "--name-only", arg, "HEAD"], capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        need = needs_e2e(changed) if cmd == "e2e" else needs_linux(changed, linux_tests())
        print("yes" if need else "no")   # an answer; any failure is a non-zero exit
        return 0
    if cmd == "importers":   # push_checks.py importers <base>: the tests importing a changed module
        root = Path(__file__).resolve().parents[1]

        def git(*a: str) -> list[str]:   # -z: a path is never quoted or split
            return [p for p in subprocess.run(["git", *a, "-z"], cwd=root, capture_output=True,
                                              text=True, check=True).stdout.split("\0") if p]
        # deleted and renamed modules too, by their old path (the guards' review)
        changed = git("diff", "--name-only", "--no-renames", arg, "HEAD")
        # tracked test files with plain names only: each word goes to pytest's command line
        paths = [p for p in git("ls-files", "tests/test_*.py") if TEST_FILE.fullmatch(p)]
        if "tests/conftest.py" in changed:   # its fixtures reach every test
            print(" ".join(paths))
            return 0
        tests = {p: (root / p).read_text() for p in paths if (root / p).exists()}

        def at(ref: str, path: str) -> str | None:
            r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True,
                               text=True)
            return r.stdout if r.returncode == 0 else None
        names = {p: changed_defs(at(arg, p), at("HEAD", p)) for p in changed if p.endswith(".py")}
        print(" ".join(importers(changed, tests, names)))
        return 0
    if cmd == "pip-audit":   # push_checks.py pip-audit <req.txt>: CI's audit, AUDIT_IGNORES's
        from datetime import date
        if late := audit_expired(date.today()):
            print("\n".join(late))
            return 1
        return subprocess.run(audit_command(arg)).returncode
    if cmd == "readers":   # push_checks.py readers <base>: the tests naming a changed doc
        root = Path(__file__).resolve().parents[1]
        out = subprocess.run(["git", "diff", "--name-only", "-z", arg, "HEAD"], cwd=root,
                             capture_output=True, text=True, check=True).stdout
        tests = {str(p.relative_to(root)): p.read_text() for p in sorted(root.glob("tests/test_*.py"))}
        print(" ".join(doc_readers([p for p in out.split("\0") if p], tests)))
        return 0
    if cmd == "linux-tests":
        print(" ".join(linux_tests()))
        return 0
    print("\n".join(failed(Path(arg))) or "  (no report named a failing case)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
