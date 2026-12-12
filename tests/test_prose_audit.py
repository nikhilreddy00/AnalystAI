"""docs/prose_audit.md stays the audit of every standing rule (Part 6c-fixes-1b-v-2; Tan's text-debt
audit: prose last, and eval'd): each bullet of the audited sections has its row and each row its
bullet, by its opening words (rewrapping a bullet changes nothing); a verdict from the closed list;
a `check` row names checks that exist; a `delete` row's rule is gone from its source. A new prose
rule fails here until it is audited. Reads docs and the sources: SOURCE_GUARDS."""
import re
from pathlib import Path

import pytest

from scripts.ledger import tables
from scripts.references import missing_checks

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "docs" / "prose_audit.md"
HEADER = ["id", "source", "opening words", "verdict", "check / note"]
VERDICTS = {"delete", "check", "make a check", "keep"}
WORDS = 8
# source → (file, the section's first line, where it ends: the next `## ` heading or a blank line)
SOURCES = {"handoff: Standing rules": ("docs/handoff/phase5_8c.md", "## Standing rules", "## "),
           "handoff: Mutation gate lessons": ("docs/handoff/phase5_8c.md", "## Mutation gate: lessons", "## "),
           "CLAUDE.md: Working rules": ("CLAUDE.md", "**Working rules**", "")}


def opening(text: str) -> str:
    """A bullet's first WORDS words, markup and line breaks out."""
    return " ".join(re.sub(r"\*\*|`", "", text).split()[:WORDS])


def bullets(text: str, start: str, end: str) -> list[str]:
    """The opening words of each `- ` bullet in the section from the line starting `start` to the
    next line starting `end` (`""`: the first blank line); a bullet's wrapped lines join it."""
    lines = text.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith(start)) + 1
    out: list[str] = []
    for ln in lines[i:]:
        if (end and ln.startswith(end)) or (not end and not ln.strip()):
            break
        if ln.startswith("- "):
            out.append(ln[2:])
        elif out and ln.startswith("  "):
            out[-1] += " " + ln.strip()
    return [opening(b) for b in out]


def audit_rows(text: str) -> list[dict]:
    found = [t for t in tables(text) if t[0] == HEADER]
    assert len(found) == 1, f"expected one table {HEADER}"
    return [dict(zip(HEADER, r)) for r in found[0][2:]]


def problems(audit: str, sources: dict[str, str]) -> list[str]:
    """What the audit (text) gets wrong against the sources (source name → its file's text)."""
    rows, out = audit_rows(audit), []
    for name, (_, start, end) in SOURCES.items():
        have = bullets(sources[name], start, end)
        mine = {r["opening words"]: r for r in rows if r["source"] == name}
        out += [f"{name}: not audited: {b!r}" for b in have if b not in mine]
        out += [f"{name}: {r['id']} is in the source but marked delete" for b, r in mine.items()
                if b in have and r["verdict"] == "delete"]
        out += [f"{name}: {r['id']} names no rule there now ({b!r})" for b, r in mine.items()
                if b not in have and r["verdict"] != "delete"]
        out += [f"{name}: two rules open with {b!r}" for b in set(have) if have.count(b) > 1]
    for r in rows:
        if r["source"] not in SOURCES:
            out.append(f"{r['id']}: unknown source {r['source']!r}")
        if r["verdict"] not in VERDICTS:
            out.append(f"{r['id']}: verdict {r['verdict']!r} (one of {sorted(VERDICTS)})")
        elif r["verdict"] == "check":
            checks = r["check / note"].split(" — ")[0]
            out += [f"{r['id']}: {p}" for p in missing_checks(checks)]
    return out


def _sources() -> dict[str, str]:
    return {name: (ROOT / f).read_text() for name, (f, _, _) in SOURCES.items()}


def test_every_standing_rule_is_audited_and_each_check_exists():
    assert problems(AUDIT.read_text(), _sources()) == []


def test_a_new_rule_fails_until_audited():
    src = _sources()
    name = "handoff: Standing rules"
    header = next(ln for ln in src[name].splitlines() if ln.startswith("## Standing rules"))
    src[name] = src[name].replace(header, header + "\n- Always water the plants\n  twice a day.", 1)
    assert problems(AUDIT.read_text(), src) == [f"{name}: not audited: 'Always water the plants twice a day.'"]


RULE = "- Never start the next phase without the user's explicit sign-off.\n"   # CLAUDE.md, one line


def test_a_rule_rewrapped_still_matches_and_one_deleted_must_say_delete():
    src, audit, name = _sources(), AUDIT.read_text(), "CLAUDE.md: Working rules"
    assert RULE in src[name]
    rewrapped = RULE.replace("next phase ", "next phase\n  ")
    assert problems(audit, {**src, name: src[name].replace(RULE, rewrapped)}) == []
    got = problems(audit, {**src, name: src[name].replace(RULE, "")})
    assert len(got) == 1 and "names no rule there now" in got[0], got


@pytest.mark.parametrize("cell, said", [
    ("`tests/test_channels.py::test_no_such_test`", "no test_no_such_test in tests/test_channels.py"),
    ("tests/test_channels.py", "not a `check`"),
])
def test_a_check_row_naming_no_test_fails(cell, said):
    audit = AUDIT.read_text()
    row = next(r for r in audit_rows(audit) if r["verdict"] == "check")
    bad = audit.replace(f"| check | {row['check / note']} |", f"| check | {cell} |", 1)
    got = problems(bad, _sources())
    assert len(got) == 1 and got[0].startswith(row["id"] + ":") and said in got[0], got


def test_a_verdict_off_the_list_fails():
    audit = AUDIT.read_text()
    row = audit_rows(audit)[0]
    bad = audit.replace(f"| {row['id']} | {row['source']} | {row['opening words']} | {row['verdict']} |",
                        f"| {row['id']} | {row['source']} | {row['opening words']} | maybe |", 1)
    assert problems(bad, _sources()) == [f"{row['id']}: verdict 'maybe' (one of {sorted(VERDICTS)})"]
