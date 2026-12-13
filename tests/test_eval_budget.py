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
