"""The retro ledger stays countable: one row per finding, a known class, checks that exist."""
import re
from collections import Counter
from pathlib import Path

import pytest

from scripts import ledger
from scripts.references import missing_checks

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs" / "retro-ledger.md"
COLUMNS = ["id", "class", "domain(s)", "finding", "fix", "enforced-by", "recurrences"]
SUMMARY = ["class", "rows", "unenforced", "recurrences"]
UNENFORCED = 75   # the ratchet: prose-only rows; it only goes down


def _tables() -> list[list[list[str]]]:
    return ledger.tables(LEDGER.read_text())   # the one parser: scripts/ledger.py queries it too


def test_the_query_filters_rows_by_class_recurrences_files_and_enforcement():
    rs = [{"id": "A-1", "class": "C8", "recurrences": "3", "enforced-by": "`tests/test_a.py`",
           "finding": "x in guardrails.py", "fix": "", "domain(s)": "D1"},
          {"id": "A-2", "class": "C8", "recurrences": "0", "enforced-by": "unenforced",
           "finding": "y", "fix": "agents/insight_agent.py", "domain(s)": "D2"},
          {"id": "A-3", "class": "C0", "recurrences": "5", "enforced-by": "unenforced",
           "finding": "z", "fix": "", "domain(s)": "D3"}]
    ids = lambda got: [r["id"] for r in got]   # noqa: E731
    assert ids(ledger.select(rs, cls="C8")) == ["A-1", "A-2"]
    assert ids(ledger.select(rs, min_rec=2)) == ["A-1", "A-3"]
    assert ids(ledger.select(rs, files=["guardrails.py"])) == ["A-1"]
    assert ids(ledger.select(rs, files=["src/agents/insight_agent.py"])) == ["A-2"]   # basename
    assert ids(ledger.select(rs, unenforced=True, cls="C0")) == ["A-3"]
    assert len(ledger.rows(LEDGER.read_text())) == len(_table(COLUMNS))


def _table(header: list[str]) -> list[list[str]]:
    found = [t for t in _tables() if t[0] == header]
    assert len(found) == 1, f"expected one table with columns {header}"
    return found[0][2:]


def test_every_row_is_well_formed():
    rows = _table(COLUMNS)
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids)), [i for i, n in Counter(ids).items() if n > 1]
    for r in rows:
        assert len(r) == len(COLUMNS), r
        assert re.fullmatch(r"C[0-9]|[A-G]", r[1]), f"{r[0]}: class {r[1]!r}"
        assert re.fullmatch(r"\d+", r[6]), f"{r[0]}: recurrences {r[6]!r}"


def test_every_domain_and_pr_has_a_row():
    seen = {d.strip() for r in _table(COLUMNS) for d in r[2].split(",")}
    want = {f"D{i}" for i in range(1, 7)} | {f"PR{i}" for i in range(1, 4)}
    assert want <= seen, want - seen


def _checks_exist(row_id: str, refs: str) -> None:
    assert missing_checks(refs) == [], row_id   # the one reader: scripts/references.py


def test_enforced_by_names_checks_that_exist():
    for r in _table(COLUMNS):
        if r[5] != "unenforced":
            _checks_exist(r[0], r[5])


def test_each_recurring_class_is_closed_by_a_check_and_names_its_known_limits():
    """5.7b-2 Done-when: C1–C7 and C9 each closed by a check in the ledger; 5.7b-3: C8. A
    class's rows still prose-only are named as its known limits, every one of them."""
    classes = {r[0]: r for r in _table(["class", "structural rule", "check", "closed in",
                                        "known limits (unenforced rows)"])}
    assert set(classes) == {f"C{n}" for n in range(1, 10)}
    for c, r in classes.items():
        _checks_exist(c, r[2])
        open_rows = sorted(x[0] for x in _table(COLUMNS) if x[1] == c and x[5] == "unenforced")
        assert sorted(x for x in r[4].split(", ") if x != "none") == open_rows, c


# 1b-3b-2-4 env R5: a recurrence appended its whole story to its row's fix cell, so rows grew
# without bound (D1-38 to ~12,000 characters, read whole for every edit). The story goes in the
# Part note's Retro line; the row takes the domain, the count and one clause. A row is at most
# ROW_CAP characters (p90 1,489 on 2026-12-16); the rows already past it may not grow: raising
# one's number is a diff a reviewer sees.
ROW_CAP = 2500
GRANDFATHERED = {"D1-38": 11935, "P58-05": 4300, "P58-06": 4217, "P58-55": 4089, "P58-75": 3722,
                 "P58-81": 3211, "P58-21": 3029, "P58-33": 3019, "P58-39": 2967, "P58-60": 2801,
                 "PR7-04": 2646, "P58-86": 2558, "D7-19": 2523, "P58-47": 2506}


def test_a_row_stays_short_and_a_long_one_never_grows():
    lengths = {m[1]: len(ln) for ln in LEDGER.read_text().splitlines()
               if (m := re.match(r"\| ([A-Z0-9]+-\d+) \|", ln))}
    assert len(lengths) > 400, "no vacuous pass: the ledger's rows are read"
    over = {i: n for i, n in lengths.items() if n > GRANDFATHERED.get(i, ROW_CAP)}
    assert over == {}, ("the story goes in the Part note's Retro line; the row takes the domain, "
                        f"the count and one clause naming the check: {over}")
    assert set(GRANDFATHERED) <= set(lengths), "a grandfathered row was renamed or deleted"


def test_summary_counts_match_the_rows():
    rows = _table(COLUMNS)
    want = {}
    for r in rows:
        n, u, rec = want.get(r[1], (0, 0, 0))
        want[r[1]] = (n + 1, u + (r[5] == "unenforced"), rec + int(r[6]))
    got = {r[0]: tuple(int(x) for x in r[1:]) for r in _table(SUMMARY)}
    # the rows to paste over the wrong ones (retro 1b-3b-1: counted by hand, red twice)
    fix = "\n".join(f"| {c} | {' | '.join(map(str, want.get(c, (0, 0, 0))))} |"
                    for c in [*got, *(c for c in want if c not in got)] if got.get(c) != want.get(c))
    assert got == want, f"paste these rows into the summary table:\n{fix}"


def test_the_prose_only_fixes_never_grow():
    """PR3-07: findings fixed in prose came back, findings fixed in code did not (PR7-06 did,
    in 5.7b-2b). A new finding closes with a check, or an older prose-only row gets one first,
    so the count never grows. When a row gets a check, lower UNENFORCED to the new count."""
    n = sum(r[5] == "unenforced" for r in _table(COLUMNS))
    assert n <= UNENFORCED, f"{n} prose-only rows, the cap is {UNENFORCED}: give the finding a check"
    assert n == UNENFORCED, f"{n} prose-only rows: lower UNENFORCED to {n}"


LEDGER_BORN = "1d04153"   # the commit that made the retro ledger
# Retro commits since then that changed no ledger row, and where their rows are now (the list
# only shrinks; retro D7-19: Domain 8's six fixes had no rows, two of them failed a day later).
UNLEDGERED = {"d0b4d28": "Domain 8's six fixes: rows PR26-01..06, added by the retro D7-19 classes PR",
              "7a7e6ed": "5.8b's note: its retro lines name rows written one commit before (5e28a84)",
              "d9130d5": "5.8c 6a's note: its retro lines name rows its fix commits wrote (230500f..4983ce3)"}


def test_every_retro_commit_changes_the_ledger():
    """A retro's fix is a ledger row with its check, or it is prose that comes back (the ledger's
    own rule, skipped by the Domain 8 retro)."""
    import os
    import subprocess

    import pytest
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)  # noqa: E731
    if git("cat-file", "-e", f"{LEDGER_BORN}^{{commit}}").returncode:
        if os.environ.get("CI"):
            pytest.fail("CI checked out without history: set fetch-depth 0 (.github/workflows/ci.yml)")
        pytest.skip("a shallow clone: no retro history to read")
    # full hashes, matched by prefix: git's short hash grows with the repo (7 → 8 at 1b-3b-2-4 retro)
    log = git("log", "--no-merges", "--format=%H %s", f"{LEDGER_BORN}..HEAD").stdout.splitlines()
    missing = [h[:8] for h, subject in (ln.split(" ", 1) for ln in log)
               if not any(h.startswith(k) for k in UNLEDGERED)
               and ledger.unledgered_retro(subject, git("show", "--name-only", "--format=", h).stdout.split())]
    assert missing == [], f"retro commits with no ledger row: {missing}"


@pytest.mark.parametrize("subject,files,refused", [
    ("fix: the retro's class fix", ["agents/x.py"], True),
    ("Retro D7-19: rows", ["docs/retro-ledger.md", "agents/x.py"], False),
    ("chore(5.8c-retro): guardrails", ["scripts/x.py"], True),     # 5.8c 6a: the subject that killed a mutation run
    ("fix: retroactive dates", ["agents/x.py"], False),            # a word, not a retro
])
def test_a_retro_commit_without_a_ledger_row_is_refused_at_commit(subject, files, refused):
    """5.8c Part 6a: the history test above runs in the suite, so a 'retro' subject was found an
    hour into a mutation run, twice. The commit-msg hook asks the same rule at commit time."""
    assert ledger.unledgered_retro(subject, files) is refused
    hook = (ROOT / ".githooks" / "commit-msg").read_text()
    assert "scripts/ledger.py --commit-msg" in hook


SITES = "Readers: kpi, rows\nProducers: none\nRemovers: cleaning's drop gate\nDefault: closed\n"


@pytest.mark.parametrize("subject,files,body,missing", [
    ("fix(x): money in one currency", ["domain_pack/rows.py"], "", ["Readers", "Producers",
                                                                     "Removers", "Default"]),
    ("fix(x): money in one currency", ["domain_pack/rows.py"], SITES, []),
    ("fix(x): one decrypt", ["memory/session_store.py"], "Readers: all\nDefault: closed\n",
     ["Producers", "Removers"]),
    ("fix(x): a typo in the note", ["docs/baselines/x.md"], "", []),     # no product code
    ("test(x): a guard", ["tests/test_x.py", "domain_pack/rows.py"], "", []),   # not a fix
    ("feat(x): a new source", ["connectors/x.py"], "", []),
    # PR #40 review: the rule's own scope missed product at the root, a capital F, an empty line
    ("Fix the decrypt fallback", ["memory/session_store.py"], "", list(ledger.SITES)),
    ("fix(worker): a lease", ["worker/__main__.py"], "", list(ledger.SITES)),
    ("fix(x): a prompt", ["prompts/insight.md"], "", list(ledger.SITES)),
    ("hotfix: a tile", ["frontend/src/app/page.tsx"], "", list(ledger.SITES)),
    ("fix(x): a new folder", ["newpkg/a.py"], "", list(ledger.SITES)),   # fail-safe: product
    ("fix(x): a script", ["scripts/x.py", "docs/a.md", "uv.lock"], "", []),
    ("fix(x): money", ["domain_pack/rows.py"],
     "Readers:\nProducers: a\nRemovers: b\nDefault: c\n", ["Readers"]),   # an empty line
])
def test_a_product_fix_names_its_readers_producers_removers_and_default(subject, files, body, missing):
    """Retro 5.8c Part 6b (D1-38 rec 13): the standard named readers only; 6b's repeats were the
    other three: a route's own raise and three more decrypt sites (producers), cleaning's drop
    gate (a remover), a money cut flipped to fail open (the default). The commit says all four."""
    assert ledger.missing_sites(subject, files, body) == missing


SITES_SINCE = "4e02d5e"   # PR #40's merge: the rule holds for every commit after it


def test_every_product_fix_since_the_rule_names_its_sites():
    """The commit-msg hook is opt-in and --no-verify skips it (PR #40 review): the history
    holds the rule too, as it does for retro commits."""
    import os
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)  # noqa: E731
    if git("cat-file", "-e", f"{SITES_SINCE}^{{commit}}").returncode:
        if os.environ.get("CI"):
            pytest.fail("CI checked out without history: set fetch-depth 0 (.github/workflows/ci.yml)")
        pytest.skip("a shallow clone: no history to read")
    # one git call: each commit's hash, subject and body, then its files (review round 2: one
    # `git show` per commit grew with the history)
    log = git("log", "--no-merges", "--name-only", "--format=%x1e%H%x1f%s%x1f%b%x1d",
              f"{SITES_SINCE}..HEAD").stdout
    bad = []
    for entry in filter(str.strip, log.split("\x1e")):
        head, _, files = entry.partition("\x1d")
        h, subject, body = (head.split("\x1f") + ["", ""])[:3]
        if ledger.missing_sites(subject, files.split(), body):
            bad.append(f"{h[:7]} {subject}")
    assert bad == []
    # the parse read real commits (review round 3: a broken format string made every commit
    # "no fix, no files", and the test passed reading nothing): a known fix, its subject and files
    known = next((e for e in log.split("\x1e") if e.startswith("d8760af")), None)
    assert known, ("d8760af (a known product fix) is not in the log: the parse read nothing, or "
                   "the history was rewritten (squash or rebase): pin a commit still in it")
    head, _, files = known.partition("\x1d")
    assert head.split("\x1f")[1].startswith("fix(") and "connectors/api_connector.py" in files.split()
