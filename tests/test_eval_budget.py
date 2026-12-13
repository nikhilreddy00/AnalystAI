"""Prose audit S6 (1b-3a): `--max-usd` is real money, so it is a ceiling, not a gate on starting.
On main a run checked the spend before it started and added its cost after it ended, so every run
in flight (`--concurrency`, default 6) could cross the cap together. A run now reserves its case's
price before it starts and starts only if spent + reserved + price fits under the cap. Known limit:
a run that costs more than its price passes the cap by that excess."""
from __future__ import annotations

import asyncio
import json

import pytest

import evals.run as harness

RUN_USD = 0.03


@pytest.fixture
def budget(monkeypatch):
    def set_cap(cap: float) -> dict:
        monkeypatch.setitem(harness.__dict__, "_budget", {"max": cap, "spent": 0.0, "reserved": 0.0})
        return harness._budget
    return set_cap


def _metered_runner(gate: asyncio.Event, ran: list):
    async def runner(case):   # one model call at RUN_USD, held until every run is in flight
        harness.trace_meter.get().append({"model": "m", "cost_usd": RUN_USD, "stop_reason": "end_turn"})
        ran.append(case["id"])
        await gate.wait()
        raise RuntimeError("no output: the budget is what's under test")
    return runner


async def _five_runs(monkeypatch, price: float) -> tuple[list, list]:
    gate, ran = asyncio.Event(), []
    monkeypatch.setitem(harness.__dict__, "run_analysis_case", _metered_runner(gate, ran))
    sem = asyncio.Semaphore(6)
    tasks = [asyncio.create_task(harness.run_once("analysis", {"id": f"c{i}"}, sem, price=price))
             for i in range(5)]
    for _ in range(20):   # let every task that will start reach the runner
        await asyncio.sleep(0)
    gate.set()
    return await asyncio.gather(*tasks), ran


async def test_runs_in_flight_never_spend_past_the_cap(monkeypatch, budget):
    b = budget(0.10)
    results, ran = await _five_runs(monkeypatch, RUN_USD)
    assert len(ran) == 3 and sum(r is None for r in results) == 2
    assert b["spent"] == pytest.approx(3 * RUN_USD) and b["spent"] <= b["max"]
    assert b["reserved"] == pytest.approx(0.0)


async def test_a_free_run_starts_under_the_cap_and_none_starts_at_it(monkeypatch, budget):
    b = budget(0.10)
    gate, ran = asyncio.Event(), []
    gate.set()
    monkeypatch.setitem(harness.__dict__, "run_analysis_case", _metered_runner(gate, ran))
    assert await harness.run_once("analysis", {"id": "free"}, asyncio.Semaphore(1)) is not None
    b["spent"] = b["max"]
    assert await harness.run_once("analysis", {"id": "late"}, asyncio.Semaphore(1)) is None
    assert ran == ["free"]


async def test_a_run_that_raises_past_its_scoring_still_settles_the_budget(monkeypatch, budget):
    b = budget(0.10)
    gate, ran = asyncio.Event(), []
    gate.set()
    monkeypatch.setitem(harness.__dict__, "run_analysis_case", _metered_runner(gate, ran))

    def broken(*a):
        raise KeyError("scoring")
    monkeypatch.setitem(harness.__dict__, "run_passed", broken)
    with pytest.raises(KeyError):
        await harness.run_once("analysis", {"id": "c0"}, asyncio.Semaphore(1), price=RUN_USD)
    assert b["reserved"] == pytest.approx(0.0) and b["spent"] == pytest.approx(RUN_USD)


@pytest.mark.parametrize("prices,cap", [([0.1] * 3, 0.3), ([0.6667] * 3, 2.0)])
async def test_prices_the_estimate_fits_all_start(monkeypatch, budget, prices, cap):
    """1b-3a review: main's estimate is rounded to cents and passed the cap, then float sums
    (0.1 + 0.1 + 0.1 > 0.3) or the rounding refused the last run. The cap reads cents too."""
    budget(cap)
    gate, ran = asyncio.Event(), []
    monkeypatch.setitem(harness.__dict__, "run_analysis_case", _metered_runner(gate, ran))
    sem = asyncio.Semaphore(6)
    tasks = [asyncio.create_task(harness.run_once("analysis", {"id": f"c{i}"}, sem, price=p))
             for i, p in enumerate(prices)]
    for _ in range(20):
        await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*tasks)
    assert len(ran) == len(prices)


def test_the_judges_price_covers_every_judged_call_on_record():
    """1b-3a review: the judge was priced $0.009 a report; e2e calls on record cost up to $0.0136,
    so an estimate that fit the cap could spend ~50% past it."""
    costs = [r["judge"]["cost_usd"] for p in (harness.EVALS_DIR / "reports").glob("*judged*.json")
             for rs in json.loads(p.read_text())["runs"].values() for r in rs
             if (r.get("judge") or {}).get("cost_usd")]
    assert len(costs) > 50   # the record is there to read
    assert max(costs) <= harness.JUDGE_USD


async def test_a_report_the_judge_skips_is_counted(monkeypatch, tmp_path):
    """1b-3a review: a report refused by the budget got no `judge` and no word: a partly judged
    report read as whole. 7 reports, each metered at twice its price: the first 6 start, the 7th
    is refused and counted."""
    written = {}

    async def dear(out, client):
        harness.trace_meter.get().append({"model": "m", "cost_usd": 2 * harness.JUDGE_USD})
        await asyncio.sleep(0)
        return {"prompt_version": "x"}
    monkeypatch.setattr("evals.judge.judge_report", dear)
    monkeypatch.setitem(harness.__dict__, "summarize", lambda runs: {})
    monkeypatch.setitem(harness.__dict__, "write_report", lambda d, n, r: written.setdefault("r", r))
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"meta": {"suite": "analysis", "report": "r"}, "runs": {
        f"c{i}": [{"output": {"report": {"summary": "s"}}}] for i in range(7)}}))
    await harness.judge(path, 7.5 * harness.JUDGE_USD)
    assert written["r"]["meta"]["judged"]["skipped_over_budget"] == 1


@pytest.mark.parametrize("flags,want", [
    ([], {("c1", 0.05), ("c2", 0.2)}),
    (["--checks-only"], {("c1", 0.0), ("c2", 0.0)}),
    (["--replay", "old.json", "--k", "1"], "prose"),
])
async def test_main_hands_each_run_its_cases_price(monkeypatch, tmp_path, flags, want):
    """1b-3a review: no test read main's wiring; `price=0.0` there would switch the ceiling off
    with every test green. Each branch of main's pricing reaches run_once."""
    from evals.judge import _PROSE_USD_PER_CALL
    suite = "insight" if "--replay" in flags else "intake"
    cases = [{"id": "c1"}, {"id": "c2"}]
    monkeypatch.setitem(harness.__dict__, "load_cases", lambda s, only=None, exclude=None: cases)
    (tmp_path / f"{suite}-20260101T000000Z.json").write_text(json.dumps({
        "meta": {}, "summary": {"cost_per_question_usd": 0.1},
        "runs": {"c1": [{"cost_usd": 0.05}], "c2": [{"cost_usd": 0.2}]}}))
    (tmp_path / "old.json").write_text(json.dumps({"runs": {"c1": [], "c2": []}}))
    for name in ("set_client", "record_e2b_uploads"):
        monkeypatch.setitem(harness.__dict__, name, lambda *a: None)
    monkeypatch.setitem(harness.__dict__, "RecordingClient", lambda c: c)
    monkeypatch.setitem(harness.__dict__, "ReplayClient", lambda c, r: c)
    seen = set()

    async def run_once(suite, case, sem, price=0.0):
        seen.add((case["id"], round(price, 4)))
    monkeypatch.setitem(harness.__dict__, "run_once", run_once)
    monkeypatch.setattr("sys.argv", ["run.py", suite, "--out", str(tmp_path), *flags])
    with pytest.raises(SystemExit, match="no runs completed"):
        await harness.main()
    assert seen == ({("c1", round(_PROSE_USD_PER_CALL, 4)), ("c2", round(_PROSE_USD_PER_CALL, 4))}
                    if want == "prose" else want)


async def test_a_gate_with_runs_left_unstarted_fails(monkeypatch, tmp_path):
    """1b-3a code review: a run the budget refused was left out of the report and the pass rate
    read only the rest, so `--fail-under` passed with cases that never ran."""
    monkeypatch.setitem(harness.__dict__, "load_cases",
                        lambda s, only=None, exclude=None: [{"id": "c1"}, {"id": "c2"}])
    for name in ("set_client", "record_e2b_uploads", "write_report"):
        monkeypatch.setitem(harness.__dict__, name, lambda *a: None)
    monkeypatch.setitem(harness.__dict__, "RecordingClient", lambda c: c)
    monkeypatch.setitem(harness.__dict__, "summarize",
                        lambda runs: {"pass_rate": 1.0, "hard_rule_violations": 0})

    async def run_once(suite, case, sem, price=0.0):
        return {"passed": True} if case["id"] == "c1" else None
    monkeypatch.setitem(harness.__dict__, "run_once", run_once)
    monkeypatch.setattr("sys.argv", ["run.py", "intake", "--out", str(tmp_path), "--checks-only",
                                     "--k", "1", "--fail-under", "0.9"])
    with pytest.raises(SystemExit, match="not started"):
        await harness.main()


@pytest.mark.parametrize("reports,fits", [(5, True), (6, False)])
async def test_the_judge_never_spends_past_its_cap(monkeypatch, tmp_path, reports, fits):
    judged = []

    async def fake_judge(out, client):   # every report in flight at once, then each metered
        harness.trace_meter.get().append({"model": "m", "cost_usd": harness.JUDGE_USD})
        judged.append(out)
        await asyncio.sleep(0)
        return {"prompt_version": "x"}
    monkeypatch.setattr("evals.judge.judge_report", fake_judge)
    monkeypatch.setitem(harness.__dict__, "summarize", lambda runs: {})
    monkeypatch.setitem(harness.__dict__, "write_report", lambda d, n, r: d / n)
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"meta": {"suite": "analysis", "report": "r"}, "runs": {
        f"c{i}": [{"output": {"report": {"summary": "s"}}}] for i in range(reports)}}))
    cap = 5.5 * harness.JUDGE_USD
    if fits:
        await harness.judge(path, cap)
        assert len(judged) == 5
    else:   # main's rule: an estimate over the cap is refused before any call
        with pytest.raises(SystemExit, match="over --max-usd"):
            await harness.judge(path, cap)
        assert judged == []
