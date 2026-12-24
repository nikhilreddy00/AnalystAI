"""D2-31, PR3-01 (process steps skipped): from 5.7b-3 on, every Phase 5.7 session note names each
plan-mode step of the ROADMAP 5.7 contract and the audit's stop rule. Limit: it reads the note's
words, not the work they describe."""
import re
from pathlib import Path

BASELINES = Path(__file__).resolve().parents[1] / "docs" / "baselines"
STEPS = ("brainstorming", "domain-modeling", "codebase-design", "research", "grilling", "red-team",
         "sizing", "stop rule")
SINCE = "2026-11-15"   # the session that wrote the audit procedure into the 5.7 contract


def _dated(text: str) -> str | None:
    """The note's date: the first ISO date in its first five lines."""
    m = re.search(r"\d{4}-\d{2}-\d{2}", "\n".join(text.splitlines()[:5]))
    return m.group() if m else None


def missing_steps(text: str) -> list[str]:
    low = text.lower()
    return [s for s in STEPS if s not in low]


def test_every_session_note_names_its_plan_steps_and_the_stop_rule():
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_[78]*.md"))}
    due = {n: t for n, t in notes.items() if (_dated(t) or "") >= SINCE}
    assert "phase5_7b_3.md" in due   # no vacuous pass: the first note it binds
    assert {n: m for n, t in due.items() if (m := missing_steps(t))} == {}
    assert missing_steps("brainstorming, domain-modeling, codebase-design, red-team") == [
        "research", "grilling", "sizing", "stop rule"]


# Retro 6c-fixes-1a: "→ merge pending" passed and three Parts never said their end; a part's time
# ends at its last commit (known before the push; the merge waits on the user), and a date is due
WALL = re.compile(r"^Wall clock: \d+(\.\d+)? h \((?:first commit|session start) .+ → (?:last commit|merge) "
                  r"\d{4}-\d{2}-\d{2}", re.M)   # session start: from 1b-v-2 (tests/test_wall_clock.py)


def test_every_session_note_says_its_wall_clock():
    """Retro Domain 7 (D1-59): spend was tracked per session, time was not, so "are we slower?"
    took a dig through git (Domain 6 ~7.5 h, Domain 7 ~20.5 h). From Domain 7 on, each note says
    its hours, first commit to merge."""
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_[78]*.md"))}
    due = {n for n, t in notes.items() if (_dated(t) or "") >= "2026-11-16"}
    assert "phase5_7_iot.md" in due
    assert sorted(n for n in due if not WALL.search(notes[n])) == []
    assert not WALL.search("Wall clock: about a day")
    assert not WALL.search("Wall clock: 6.8 h (first commit 2026-12-04 22:34 → merge pending)")
    assert WALL.search("Wall clock: 0.7 h (first commit 2026-12-04 20:33 → last commit 2026-12-04 21:16)")


def test_every_part_of_a_note_says_its_own_wall_clock():
    """Retro 5.8c Part 6b (D1-59): the check above reads one line per note file, so 5.8c's Parts
    6a and 6b (each about a day, first commit to merge, 6b over seven context resets) never said
    their hours, and the time budget had nothing to trip on. Each `## Part` section from
    2026-12-01 says its own."""
    parts = {}
    for p in sorted(BASELINES.glob("phase5_[78]*.md")):
        for sec in re.split(r"(?m)^(?=## Part )", p.read_text())[1:]:
            if (m := re.search(r"\d{4}-\d{2}-\d{2}", sec.splitlines()[0])) and m.group() >= "2026-12-01":
                parts[sec.splitlines()[0]] = sec
    assert any("Part 6b" in h for h in parts)   # no vacuous pass
    assert sorted(h for h, s in parts.items() if not WALL.search(s)) == []


# ROADMAP 5.7 "Domain regression contract": the gates a domain's end check runs.
GATES = ("live browser at 1440 px", "finished domains' filter reads", "all-domain answer probe",
         "playwright specs")
GATE_LINE = re.compile(r"^- (.+?): (done|not done \(.+\))", re.M)


def gate_status(text: str) -> dict[str, str]:
    """{gate: 'done' | 'not done (why)'} from the note's '## Gates' section."""
    section = text.split("\n## Gates", 1)[1].split("\n## ", 1)[0] if "\n## Gates" in text else ""
    return {g: s for g, s in GATE_LINE.findall(section) if g in GATES}


def test_every_session_note_states_each_regression_gate():
    """Retro Domain 8: three contract gates were trimmed (the live 1440 px check on three
    sources, the finished domains' filter reads, the all-domain probe) and only a post-merge
    review found it. From Domain 8 on, the note says each gate: done, or not done and why."""
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_[78]*.md"))}
    due = {n: t for n, t in notes.items() if (_dated(t) or "") >= "2026-11-18"}
    assert {"phase5_7_logistics.md", "phase5_8a.md"} <= set(due)   # 5.8 notes are bound too
    assert {n: sorted(set(GATES) - set(gate_status(t))) for n, t in due.items()
            if set(gate_status(t)) != set(GATES)} == {}
    assert gate_status("# Note\n\n## Gates\n- playwright specs: done\n- live browser at 1440 px: skipped\n") == {
        "playwright specs": "done"}   # "skipped" says no reason: not a status


# ROADMAP 5.8 "Lessons in" / "Lessons out" (retro 5.8a): a phase starts from the ledger rows it
# could repeat and ends by matching each retro item to a row, new or a recurrence.
RETRO_LINE = re.compile(r"^- .+ → ([A-Z0-9]+-\d+) \((new|recurrence: .+)\)$", re.M)
RISK_LINE = re.compile(r"^- ([A-Z0-9]+-\d+): .+$", re.M)


def _section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0] if f"\n## {heading}\n" in text else ""


def _ledger_ids() -> set[str]:
    from scripts import ledger
    rows = ledger.tables((BASELINES.parent / "retro-ledger.md").read_text())
    return {r[0] for t in rows for r in t[1:]}


def retro_problems(text: str, ids: set[str]) -> list[str]:
    """Each '## Retro' line names a ledger row that exists, and says new or what it recurs."""
    section = _section(text, "Retro")
    lines = [ln for ln in section.splitlines() if ln.startswith("- ")]
    found = RETRO_LINE.findall(section)
    return ([] if lines and len(found) == len(lines) else ["every line: '- item → ROW-ID (new|recurrence: why)'"]) + \
        [f"no ledger row {r}" for r, _ in found if r not in ids]


def test_every_58_note_matches_its_retro_to_the_ledger():
    ids = _ledger_ids()
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_8*.md"))}
    assert "phase5_8a.md" in notes   # no vacuous pass
    assert {n: p for n, t in notes.items() if (p := retro_problems(t, ids))} == {}
    assert retro_problems("\n## Retro\n- a thing → XX-1 (new)\n", ids) == ["no ledger row XX-1"]
    assert retro_problems("\n## Retro\n- a thing, no row\n", ids) != []


REVIEWERS = ("code-review", "silent-failure-hunter", "pr-test-analyzer", "security-review")


def test_every_58_note_after_5_8a_names_the_four_reviewers():
    """ROADMAP 5.8 "Audit": Standards + Spec alone passed 5.8a; these four then found 12 bugs."""
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_8*.md"))}
    assert all(r in notes["phase5_8a.md"] for r in REVIEWERS)   # the pass that set the bar
    assert {n: [r for r in REVIEWERS if r not in _section(t, "Audit")] for n, t in notes.items()
            if n != "phase5_8a.md" and any(r not in _section(t, "Audit") for r in REVIEWERS)} == {}


def test_every_58_note_after_5_8a_names_its_repeat_risks():
    """The plan starts from `ledger.py --files <files it touches>`: the note keeps that list."""
    ids = _ledger_ids()
    notes = {p.name: p.read_text() for p in sorted(BASELINES.glob("phase5_8*.md"))
             if p.name != "phase5_8a.md"}   # 5.8a wrote the rule
    for name, text in notes.items():
        risks = RISK_LINE.findall(_section(text, "Repeat risks"))
        assert risks and set(risks) <= ids, name
    assert RISK_LINE.findall("- P58-10: _unlisted_tables test") == ["P58-10"]


# Retro 1b-v-2 (the first-match class): the checks above read the FIRST `## Gates / Audit / Retro /
# Repeat risks` of a note file, Parts 1–4 of phase5_8c.md, so its 13 later `## Part`s were never
# read (6b's retro lines named no row, 1b-v-1 no code-review: all green). From 1b-v-2 each Part
# names its branch in its heading and is checked on its own; which Parts must exist comes from
# git (every branch merged since the cut-off), not from the notes.
CUTOFF = "a1012a9"   # PR #50's merge: the parts before it stay as written (no reviewer invented)
NOT_SESSIONS: dict[str, str] = {}   # a merged branch that is no session's work → why
LABEL = re.compile(r"^(\*\*)?[A-Z][^:\n]{0,60}:(\*\*)?(\s|$)")
HEAD_BRANCH = re.compile(r"`([\w./-]+)`")


def block(part: str, label: str) -> str:
    """The `label:` line and what follows it, to the next `Label:` line or heading; a bullet's
    wrapped lines joined to it. "" when the part has no such label."""
    lines = part.splitlines()
    at = next((n for n, ln in enumerate(lines) if ln.startswith(label)), None)
    if at is None:
        return ""
    out = [lines[at][len(label):]]
    for ln in lines[at + 1:]:
        if ln.startswith("#") or LABEL.match(ln):
            break
        out.append(ln)
    return re.sub(r"\n {2,}", " ", "\n".join(out))


def part_problems(part: str, ids: set[str], touched_product: bool) -> list[str]:
    """What a branch-named Part lacks: each its own, never another Part's."""
    out = []
    gates = dict(GATE_LINE.findall(block(part, "Gates:")))
    if not gates and not block(part, "Gates:").strip():
        out.append("no Gates:")
    elif touched_product and set(GATES) - set(gates):
        out.append(f"gates unsaid: {sorted(set(GATES) - set(gates))}")
    audit = block(part, "Audit:")
    out += [f"no {r} in Audit:" for r in REVIEWERS if r not in audit]
    risks = RISK_LINE.findall(block(part, "Repeat risks"))
    if not risks:
        out.append("no '- ROW-ID: …' under Repeat risks")
    out += [f"no ledger row {r}" for r in risks if r not in ids]
    out += retro_problems("\n## Retro\n" + block(part, "Retro:"), ids)
    return out


GOOD = """## Part x (2026-12-13, `5.8c-x`): a part
Gates:
- playwright specs: done
Audit: code-review 0, silent-failure-hunter 0, pr-test-analyzer 0, security-review none.
Repeat risks:
- P58-37: the pyright noise
Retro:
- a thing that went
  wrong → P58-37 (recurrence: the server never sees new files)
"""


def test_a_part_is_checked_on_its_own_never_by_another_parts_sections():
    ids = _ledger_ids()
    assert part_problems(GOOD, ids, False) == []
    assert part_problems(GOOD.replace("code-review 0, ", ""), ids, False) == ["no code-review in Audit:"]
    assert part_problems(GOOD.replace("→ P58-37 (recurrence", "(recurrence"), ids, False) != []
    assert part_problems(GOOD.replace("- P58-37: the", "P58-37 the"), ids, False) == [
        "no '- ROW-ID: …' under Repeat risks"]
    unsaid = ["all-domain answer probe", "finished domains' filter reads", "live browser at 1440 px"]
    assert part_problems(GOOD, ids, True) == [f"gates unsaid: {unsaid}"]   # product code: all four
    # the first-match plant: a good part first, a bad one after it in the same note
    from scripts.ledger import note_parts
    note = "# Note\n\n" + GOOD + "\n" + GOOD.replace("`5.8c-x`", "`5.8c-y`").replace("security-review none", "")
    assert [part_problems(p, ids, False) for p in note_parts(note)] == [[], ["no security-review in Audit:"]]
    # every bullet of a block is read, never only the first; each label's absence is its own finding
    two = GOOD.replace("- P58-37: the pyright noise", "- P58-37: the pyright noise\n- P58-9999: a typo")
    assert part_problems(two, ids, False) == ["no ledger row P58-9999"]
    two = GOOD + "- a second thing with no row\n"
    assert part_problems(two, ids, False) != []
    assert part_problems(re.sub(r"Gates:\n.*\n", "", GOOD), ids, False) == ["no Gates:"]


def due_branches(merged: list[str], pr: str) -> list[str]:
    """The branches whose Part must hold: every merged one that is a session, and in CI the PR's
    own (whatever its name: main checks every merge after it, so the PR must before it)."""
    return [b for b in merged if b not in NOT_SESSIONS] + (
        [pr] if pr and pr not in NOT_SESSIONS and pr not in merged else [])


def test_the_prs_own_part_is_due_before_it_merges_whatever_its_name():
    assert due_branches(["5.8c-a"], "") == ["5.8c-a"]
    assert due_branches(["5.8c-a"], "6-release") == ["5.8c-a", "6-release"]
    assert due_branches(["5.8c-a"], "5.8c-a") == ["5.8c-a"]


def test_every_branch_merged_since_the_cutoff_has_its_part_and_each_part_holds():
    import os
    import subprocess
    from scripts.ledger import BASE, merged_branches, note_parts, part_commits, product
    if subprocess.run(["git", "-C", str(BASELINES), "rev-parse", CUTOFF], capture_output=True).returncode:
        import pytest
        pytest.skip("not a git checkout with the cut-off in its history (mutmut's copy)")
    parts = {}
    for p in sorted(BASELINES.glob("phase5_8*.md")):
        for part in note_parts(p.read_text()):
            if m := HEAD_BRANCH.search(part.splitlines()[0]):
                assert m.group(1) not in parts, f"two parts for {m.group(1)}"
                parts[m.group(1)] = part
    merged = merged_branches(CUTOFF)
    assert merged, "no vacuous pass: PR #51 merged after the cut-off"
    # the PR's branch: CI names it; before the push it is the one checked out, so its Part is read
    # by the pre-push hook, not first in CI (1b-3a: CI's first red was this Part's form)
    here = subprocess.run(["git", "-C", str(BASELINES), "rev-parse", "--abbrev-ref", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    due = due_branches(merged, os.environ.get("GITHUB_HEAD_REF") or (here if here not in ("HEAD", "main") else ""))
    assert sorted(b for b in due if b not in parts) == []
    ids = _ledger_ids()
    for branch in due:
        got = part_commits(branch, BASE)
        assert got, f"no commits of {branch}"
        assert part_problems(parts[branch], ids, any(map(product, got["files"]))) == [], branch
