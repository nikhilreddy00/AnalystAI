"""Part 2-tools, item 5 (P58-107, P58-55): every bound docs/measurements/bounds.json names is the
literal in its file, and sits at 2× its measurement or more. A bound sized in one environment
(the 300 s per-test bound, then 900 s at the nightly's 500 examples) failed in the next."""
import json
import re

import pytest

from scripts.nightly import BOUNDS, durations, over_bound

ROOT = BOUNDS.parents[2]
DATA = json.loads(BOUNDS.read_text())


@pytest.mark.parametrize("b", DATA["bounds"], ids=lambda b: b["name"])
def test_each_bound_is_its_literal_and_twice_its_measurement(b):
    found = re.findall(b["pattern"], (ROOT / b["file"]).read_text(), re.M)
    assert len(found) == b["count"], f"{b['file']}: {len(found)} matches, the entry says {b['count']}"
    assert {float(v) for v in found} == {b["value"]}, f"{b['file']} says {found}, the entry {b['value']}"
    assert b["source"].strip()
    if "pending" in b:   # a product bound waiting on the user: said, never silently passed
        assert b["pending"].strip()
        return
    assert b["value"] >= 2 * b["measured"], f"{b['name']}: {b['value']} under 2× {b['measured']}"


def test_every_named_measurement_file_exists():
    for ref in DATA["by_reference"]:
        assert (ROOT / ref["checked_by"]).is_file()
        path = ref["measured_in"].split(" ")[0]
        assert (ROOT / path).is_file(), path


def test_a_bound_under_twice_cis_recorded_call_is_named():
    """The Step 0 check (scripts/nightly.py) reads CI's `--durations` lines, gh's log prefix on."""
    log = ("backend (1)\tRun tests\t2026-12-19T10:00:00.1Z 12.50s call     tests/test_a.py::test_x\n"
           "backend (2)\tRun tests\t2026-12-19T10:00:00.2Z 4.00s call     tests/test_a.py::test_x\n"
           "backend (2)\tRun tests\t2026-12-19T10:00:00.3Z 3.00s setup    tests/test_b.py::test_y\n")
    calls = durations(log)
    assert calls == {"tests/test_a.py::test_x": 12.5}   # the longest call; setup isn't the call
    bounds = [{"name": "a", "value": 20, "unit": "s", "by": ["tests/test_a.py::test_x"]},
              {"name": "b", "value": 30, "unit": "s", "by": ["tests/test_a.py"]},
              {"name": "c", "value": 1.5, "unit": "s", "by": ["tests/test_b.py"]},   # absent: < 1 s
              {"name": "d", "value": 900, "unit": "s", "by": ["*"]},
              {"name": "e", "value": 30, "unit": "s"}]                              # no `by`
    assert over_bound(bounds, calls) == ["a: 20 s is under 2× CI's 12.5 s",
                                         "c: 1.5 s is under 2× CI's 1 s"]
