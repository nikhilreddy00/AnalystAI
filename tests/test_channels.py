"""docs/channels.md is checked, not read (Part 6c-fixes-1b-v-2; D1-38 recurred 18 times while the
CHANNELS table was prose): each guarded function's callers in the code are exactly its rows, and
each ✓ row names tests that exist. Reads git and the sources: SOURCE_GUARDS in scripts/mutation.py."""
import re
from pathlib import Path

import pytest

from scripts.ledger import tables
from scripts.references import missing_checks, references

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ROOT / "docs" / "channels.md"
HEADER = ["Caller", "Guard", "Status", "Test"]
GUARDED = re.compile(r"^Guarded: `(?P<file>[^`:]+)::(?P<func>[^`]+)`$", re.M)


def sections(text: str) -> list[tuple[str, str, list[list[str]]]]:
    """(file, function, rows) per `Guarded:` line: the one table after it, before the next."""
    marks = list(GUARDED.finditer(text))
    said = sum(ln.lstrip("*").startswith("Guarded") for ln in text.splitlines())
    assert said == len(marks), "a Guarded line not in the form Guarded: `path::function` is never checked"
    out = []
    for m, nxt in zip(marks, marks[1:] + [None]):
        found = [t for t in tables(text[m.end():nxt.start() if nxt else None]) if t[0] == HEADER]
        assert len(found) == 1, f"{m['func']}: expected one table {HEADER}"
        out.append((m["file"], m["func"], found[0][2:]))
    return out


def problems(text: str, planted: str = "") -> list[str]:
    """What docs/channels.md (as `text`) gets wrong against the code (+ `planted` in evals/run.py)."""
    out, secs = [], sections(text)
    if not secs:
        return ["no Guarded: section"]
    for file, func, rows in secs:
        if not (ROOT / file).is_file() or not re.search(
                rf"^\s*(async )?def {re.escape(func)}\b", (ROOT / file).read_text(), re.M):
            out.append(f"{func}: no def {func} in {file}")
        if not rows:
            out.append(f"{func}: no rows")
        listed = set()
        for caller, _guard, status, test in rows:
            if not re.fullmatch(r"`[^`:]+::[^`]+`", caller):
                out.append(f"{func}: caller {caller!r} is not `path::function`")
                continue
            if (key := tuple(caller.strip("`").split("::", 1))) in listed:
                out.append(f"{func}: {caller} has two rows")
            listed.add(key)
            if status == "✓":
                out += [f"{func} ← {caller}: {p}" for p in missing_checks(test)]
            elif status != "open":
                out.append(f"{func} ← {caller}: status {status!r} (✓ or open)")
        found = references(func, planted=planted)
        out += [f"{func}: called from {f}::{w}, no row (add it with its guard and test)"
                for f, w in sorted(found - listed)]
        out += [f"{func}: row {f}::{w}, but no code there calls it" for f, w in sorted(listed - found)]
    return out


def test_every_guarded_functions_callers_are_its_rows_and_each_check_exists():
    assert problems(CHANNELS.read_text()) == []


def _row(text: str, caller: str, new: str | None) -> str:
    """The table with `caller`'s row replaced by `new` (None: removed)."""
    line = next(x for x in text.splitlines() if x.startswith(f"| `{caller}` |"))
    return text.replace(line + "\n", "" if new is None else new + "\n")


TEXT = CHANNELS.read_text()


@pytest.mark.parametrize("planted", [
    "async def _planted(b):\n    from connectors.csv_connector import read_untrusted\n"
    "    return await read_untrusted(b, '.csv')",
    "async def _planted(b):\n    from connectors import csv_connector as m\n"
    "    return await m.read_untrusted(b, '.csv')",
    "async def _planted(b):\n    from connectors import csv_connector as m\n"
    "    return await getattr(m, 'read_untrusted')(b, '.csv')",
    "from connectors.csv_connector import read_untrusted as _ru\n_HANDLE = _ru",
])
def test_a_caller_with_no_row_fails(planted):
    got = problems(TEXT, "\n\n" + planted + "\n")
    where = "<module>" if planted.startswith("from") else "_planted"
    assert got == [f"read_untrusted: called from evals/run.py::{where}, no row (add it with its "
                   "guard and test)"], got


@pytest.mark.parametrize("bad, said", [
    ("Guarded: `connectors/csv_connector.py::read_untrusted` (the child)", "never checked"),
    ("**Guarded:** `connectors/csv_connector.py::read_untrusted`", "never checked"),
])
def test_a_guarded_line_off_its_form_fails_loudly(bad, said):
    with pytest.raises(AssertionError, match=said):
        problems(TEXT.replace("Guarded: `connectors/csv_connector.py::read_untrusted`", bad))


def test_a_guarded_function_that_isnt_defined_there_fails():
    got = problems(TEXT.replace("csv_connector.py::read_untrusted`", "csv_connector.py::read_untrustd`"))
    assert "read_untrustd: no def read_untrustd in connectors/csv_connector.py" in got, got


def test_a_caller_with_two_rows_or_not_path_function_fails():
    caller = "connectors/sheets_connector.py::_read"
    line = next(x for x in TEXT.splitlines() if x.startswith(f"| `{caller}` |"))
    assert problems(TEXT.replace(line, line + "\n" + line)) == [
        f"read_untrusted: `{caller}` has two rows"]
    got = problems(TEXT.replace(f"| `{caller}` |", "| sheets _read |"))
    assert "read_untrusted: caller 'sheets _read' is not `path::function`" in got, got


def test_a_row_no_code_backs_fails():
    text = TEXT.replace("| `connectors/sheets_connector.py::_read` |",
                        "| `connectors/sheets_connector.py::_gone` |")
    got = problems(text)
    assert any("_gone, but no code there calls it" in p for p in got), got
    assert any("sheets_connector.py::_read, no row" in p for p in got), got


@pytest.mark.parametrize("test, said", [
    ("`tests/test_read_minors.py::test_no_such_test`", "no test_no_such_test in tests/test_read_minors.py"),
    ("`tests/test_no_such_file.py::test_x`", "no tests/test_no_such_file.py"),
    ("", "not a `check`"),
    ("—", "not a `check`"),
])
def test_a_tick_naming_no_test_fails(test, said):
    caller = "connectors/sheets_connector.py::_read"
    text = _row(TEXT, caller, f"| `{caller}` | g | ✓ | {test} |")
    got = problems(text)
    assert len(got) == 1 and said in got[0], got


def test_an_open_row_needs_no_test_and_any_other_status_fails():
    caller = "connectors/sheets_connector.py::_read"
    assert problems(_row(TEXT, caller, f"| `{caller}` | g | open | — |")) == []
    got = problems(_row(TEXT, caller, f"| `{caller}` | g | done | — |"))
    assert got == [f"read_untrusted ← `{caller}`: status 'done' (✓ or open)"]


def test_the_scanner_skips_its_own_file_by_its_real_path():
    """Its strings name what it looks for: a renamed module would scan itself (a default name
    or a docstring naming a guarded function would then read as a caller)."""
    import scripts.references as mod
    assert ROOT / mod.SELF == Path(mod.__file__).resolve()
