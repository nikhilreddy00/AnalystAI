"""Retro Domain 5: `python -m evals.snapshot --help` wrote a 443 KB file named '--help' (any
unknown argument was an output path). Subcommands only; an unknown one writes nothing."""
import pytest

from evals import snapshot


def test_an_unknown_argument_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for argv in (["--help"], ["bogus"]):
        with pytest.raises(SystemExit):
            snapshot.main(argv)
    assert not list(tmp_path.iterdir())


def test_a_pin_prints_the_words_of_every_case_it_changes(tmp_path, monkeypatch, capsys):
    """Retro 5.8c Part 6a: the golden stores hashes, so a re-pin was read on the values that moved
    and a tile's wrong currency note went through to CI. `pin` now prints each changed case's
    text (only those cases), and what else holds old outputs."""
    import json
    golden = tmp_path / "golden.json"
    golden.write_text(json.dumps({"deterministic": {"tms_shipments-1": "a", "loan_tape-1": "b"},
                                  "insight": {"ins-1": "c"}, "intake": {"i-1": "d"}}))
    new = {"deterministic": {"tms_shipments-1": "A", "loan_tape-1": "b"}, "insight": {"ins-1": "C"},
           "intake": {"i-1": "d"}}

    async def fake_snapshot(*_a, **_k):
        return new
    asked = []
    monkeypatch.setattr(snapshot, "GOLDEN", golden)
    monkeypatch.setattr(snapshot, "snapshot", fake_snapshot)
    monkeypatch.setattr(snapshot, "_print_text", lambda ref, suites, datasets: asked.append(
        (ref, suites, datasets)))
    snapshot.main(["pin"])
    assert json.loads(golden.read_text()) == new
    assert asked == [("HEAD", ["deterministic", "insight"], "tms_shipments-1")]
    assert "test_replay.py" in capsys.readouterr().out   # the pointer to what holds old outputs
    asked.clear()
    snapshot.main(["pin"])   # nothing moved: nothing to read
    assert asked == []
