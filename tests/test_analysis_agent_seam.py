"""The analysis agent at its public seam, with a fake LLM and a fake sandbox (no network)."""
from __future__ import annotations

import asyncio
import io
import json

import pandas as pd
import pytest

import agents.analysis_agent as analysis_agent
from connectors.csv_connector import CSVConnector
from evals import datagen
from llm.client import LLMError, LLMResult
from orchestrator.state import AnalysisSession, AnalysisTask, ConnectorConfig, ConnectorType
from sandbox.executor import ExecutionResult


def _session() -> AnalysisSession:
    df, _ = datagen.make_sales(1)
    s = AnalysisSession(session_id="seam")
    s.data_contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    s.task_plan = AnalysisTask(raw_query="q", target_metrics=["revenue"], analysis_types=["correlation"])
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    s.__dict__["_df_parquet"] = buf.getvalue()
    return s


async def test_analysis_agent_runs_recorded_code_and_parses_findings(recorded_llm, monkeypatch):
    recorded_llm.responses.append("```python\nresult['correlations']['revenue__units'] = 0.5\n```")
    seen = {}

    async def fake_run_code(code, df_parquet):
        seen["code"] = code
        return ExecutionResult(stdout="", stderr="", error=None,
                               output_json=json.dumps({"correlations": {"revenue__units": 0.5}}))

    monkeypatch.setattr(analysis_agent, "run_code", fake_run_code)
    findings = await analysis_agent.run_analysis_agent(_session(), recorded_llm)

    assert findings.correlations == {"revenue__units": 0.5}
    assert "result['correlations']['revenue__units'] = 0.5" in seen["code"]   # fences stripped
    assert recorded_llm.calls[0]["agent"] == "analysis"


def test_the_level_repair_reads_the_sessions_question(recorded_llm, monkeypatch):
    """5.7b-2b gate (C4): the repair after the model's code reads the session's task plan. Asked
    about churned MRR, the model's sum by month under the mrr column is that move, kept; asked
    about MRR, the same sum is the level summed over every snapshot, recomputed."""
    from tests.test_oracle import _built
    _, df, contract, truth = _built("saas_mrr_snapshots")
    churned = {f"{k}-01": v for k, v in truth["churned_mrr_by_month_window"].items()}
    out = {"segments": [{"segment_column": "month", "metric_column": "mrr", "aggregation": "sum",
                         "results": [{"name": k, "value": v} for k, v in churned.items()]}]}

    async def run(question: str):
        _fake_sandbox(monkeypatch, out)
        recorded_llm.responses.append("result['segments'] = []")
        s = AnalysisSession(session_id="seam")
        s.data_contract = contract
        s.task_plan = AnalysisTask(raw_query=question, target_metrics=["mrr"],
                                   analysis_types=["segmentation"])
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        s.__dict__["_df_parquet"] = buf.getvalue()
        seg = (await analysis_agent.run_analysis_agent(s, recorded_llm)).segments
        return {r["name"]: r["value"] for r in seg[0].results}

    assert asyncio.run(run("How much MRR did we lose to churned customers each month?")) == churned
    assert asyncio.run(run("What was MRR each month?")) != churned


async def test_analysis_agent_refusal_is_loud(recorded_llm):
    recorded_llm.responses.append(LLMResult(text="", stop_reason="refusal"))
    with pytest.raises(LLMError):
        await analysis_agent.run_analysis_agent(_session(), recorded_llm)


def _tool_call(name: str, args: dict, id_: str = "t1") -> LLMResult:
    return LLMResult(text="", stop_reason="tool_use",
                     tool_calls=[{"id": id_, "name": name, "input": args}],
                     content=[{"type": "tool_use", "id": id_, "name": name, "input": args}])


def _fake_sandbox(monkeypatch, output: dict):
    async def fake_run_code(code, df_parquet):
        return ExecutionResult(stdout="", stderr="", error=None, output_json=json.dumps(output))
    monkeypatch.setattr(analysis_agent, "run_code", fake_run_code)


async def test_tool_results_are_masked_and_delimited(recorded_llm, monkeypatch):
    _fake_sandbox(monkeypatch, {"correlations": {"revenue__units": 0.5}})
    recorded_llm.responses += [
        "import os",                                   # rejected → the retry may use tools
        _tool_call("sample_rows", {"n": 3, "columns": ["customer_email", "customer_name", "revenue"]}),
        "result['correlations']['revenue__units'] = 0.5",
    ]
    await analysis_agent.run_analysis_agent(_session(), recorded_llm)

    assert recorded_llm.calls[0]["tools"] is None      # first attempt: schema + samples suffice
    assert recorded_llm.calls[1]["tools"] == analysis_agent.TOOLS
    second = recorded_llm.calls[2]["messages"]
    tool_result = second[-1]["content"][0]
    assert second[-2]["role"] == "assistant" and second[-2]["content"][0]["type"] == "tool_use"
    assert tool_result["tool_use_id"] == "t1" and not tool_result["is_error"]
    assert tool_result["content"].startswith("<untrusted_data>")
    assert "@example.com" not in tool_result["content"]
    assert tool_result["content"].count("[REDACTED]") == 6     # 3 rows × 2 PII columns


async def test_tool_loop_is_bounded(recorded_llm, monkeypatch):
    _fake_sandbox(monkeypatch, {"correlations": {"revenue__units": 0.5}})
    rounds = analysis_agent._MAX_TOOL_ROUNDS
    recorded_llm.responses.append("import os")
    recorded_llm.responses += [_tool_call("get_schema", {"column": "revenue"}, f"t{i}")
                               for i in range(rounds)]
    recorded_llm.responses.append("result['correlations']['revenue__units'] = 0.5")
    await analysis_agent.run_analysis_agent(_session(), recorded_llm)
    assert [c["tool_choice"] for c in recorded_llm.calls[1:]] == [None] * rounds + [{"type": "none"}]


def test_unknown_column_tool_call_is_an_error_not_a_crash():
    df, _ = datagen.make_sales(1)
    text, is_error = analysis_agent.run_tool("get_schema", {"column": "ghost"}, df)
    assert is_error and "ghost" in text
    text, is_error = analysis_agent.run_tool("get_schema", {"column": "customer_name"}, df)
    assert not is_error and "[REDACTED]" in text and "@" not in text


async def test_every_finding_carries_evidence(recorded_llm, monkeypatch):
    _fake_sandbox(monkeypatch, {
        "correlations": {"revenue__discount": 0.01},
        "statistical_tests": [{"test_name": "pearson revenue~discount", "statistic": 0.01,
                               "p_value": 0.62, "interpretation": "r=0.01, p=0.62: no link"}],
        "non_null": {"revenue": 3025, "discount": 3025}, "n_rows": 3025,
        "assumptions": ["Pearson r between revenue and discount assumes a linear relationship",
                        "units is capped at 8 per order"],
    })
    recorded_llm.responses.append("result['correlations']['revenue__discount'] = 0.01")
    findings = await analysis_agent.run_analysis_agent(_session(), recorded_llm)

    ev = {e.id: e for e in findings.evidence}
    assert set(ev) == {"corr:revenue__discount", "test:0"}
    corr = ev["corr:revenue__discount"]
    assert corr.row_count == 3025 and corr.confidence == "medium"          # weak |r|
    assert "revenue__discount" in corr.result_excerpt and "revenue__discount" in corr.code
    assert ev["test:0"].confidence == "low" and "not significant" in ev["test:0"].confidence_reason
    assert corr.assumptions == ["Pearson r between revenue and discount assumes a linear relationship"]


async def test_the_briefing_is_built_here_from_what_the_sandbox_saw_bounded_at_its_source(
        recorded_llm, monkeypatch):
    """P58-86 (b): the briefing (first rows, dtypes, counts, missing %) was code text run in the
    sandbox over every column and every cell, then held whole on stdout: 2.98 MiB at 10,000
    columns, 11 MiB with 200-character cells, 79 MiB with 1,024-character names. It is built in
    this process now: counts and dtypes from the frame the run passes (every column), the
    preview from the frame E2B received (personal values masked as there, then restored for
    the owner) cut to 50 columns of 200-character cells. A sandbox output without any of it
    still gives evidence its row count."""
    s = _session()
    df = pd.read_parquet(io.BytesIO(s.__dict__["_df_parquet"]))
    n = len(df)
    df = df.assign(note=["call ana@example.com today"] + ["left a voicemail"] * (n - 1),
                   essay=["x" * 500] * n,
                   date_of_birth=pd.Timestamp("1980-05-17"),
                   **{f"extra_{i}": float(i) for i in range(60)})
    df = df[["note", "essay", "date_of_birth", *[c for c in df.columns
                                                 if c not in ("note", "essay", "date_of_birth")]]]
    df.loc[0, "extra_0"] = None
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    s.__dict__["_df_parquet"] = buf.getvalue()
    s.data_contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    assert any(c.name == "date_of_birth" and c.pii == "dob" for c in s.data_contract.columns)
    seen = {}

    async def fake_run_code(code, df_parquet):
        seen["code"] = code
        return ExecutionResult(stdout="", stderr="", error=None, output_json=json.dumps(
            {"correlations": {"revenue__discount": 0.01}}))   # no briefing key at all
    monkeypatch.setattr(analysis_agent, "run_code", fake_run_code)
    recorded_llm.responses.append("result['correlations']['revenue__discount'] = 0.01")
    findings = await analysis_agent.run_analysis_agent(s, recorded_llm)

    assert "df.head(5)" not in seen["code"] and "df.dtypes" not in seen["code"]
    rows = findings.head_preview
    assert len(rows) == 5 and all(len(r) == 50 for r in rows)
    assert list(rows[0]) == list(df.columns[:50])
    assert all(len(v) <= 200 for r in rows for v in r.values() if isinstance(v, str))
    assert "ana@example.com" not in json.dumps(rows)              # masked as E2B saw it
    assert set(findings.dtypes_summary) == set(df.columns)        # every column, the UI's N
    assert findings.missing_pct["extra_0"] == round(100 / n, 2)
    corr = {e.id: e for e in findings.evidence}["corr:revenue__discount"]
    assert corr.row_count == n
    json.loads(findings.model_dump_json())                        # JSON-safe: NaN, ints, dates
    assert rows[0]["date_of_birth"] == 1980                       # a birth date: its year, as E2B's


async def test_a_domain_runs_briefing_shows_the_datas_columns_never_the_model_frames(
        recorded_llm, monkeypatch):
    """Re-review 1b-1: on a domain run the upload is the model's frame (row kind, derived spans,
    spell events); the preview took them in while the counts didn't, so the UI showed columns
    with no type. Both name the data's columns only."""
    s = _session()

    def model_frame(df, contract):   # a derived column first, as with_row_kind puts it
        return df.assign(row_kind="sale")[["row_kind", *df.columns]], ["row_kind"]
    monkeypatch.setattr(analysis_agent, "model_frame", model_frame)
    monkeypatch.setattr(analysis_agent, "defaults_pack", lambda contract: True)

    async def fake_run_code(code, df_parquet):
        assert "row_kind" in pd.read_parquet(io.BytesIO(df_parquet)).columns   # the model's frame
        return ExecutionResult(stdout="", stderr="", error=None, output_json=json.dumps(
            {"correlations": {"revenue__discount": 0.01}}))
    monkeypatch.setattr(analysis_agent, "run_code", fake_run_code)
    recorded_llm.responses.append("result['correlations']['revenue__discount'] = 0.01")
    findings = await analysis_agent.run_analysis_agent(s, recorded_llm)
    data = [c.name for c in s.data_contract.columns]
    assert list(findings.head_preview[0]) == data[:50]
    assert list(findings.dtypes_summary) == data


def test_briefing_counts_and_preview_exactly():
    """Each value the briefing holds, on a small frame (mutation gate 1b-1: shapes alone let
    renamed keys, flipped counts and an uncut cell through)."""
    df = pd.DataFrame({"n": [1, None, 3, 4, 5, 6], "t": ["a" * 201, "ID-0123456789abcdef", None,
                                                          "d", "e", "f"],
                       "d": pd.to_datetime(["2024-01-01"] * 6),
                       **{f"x{i}": [i] * 6 for i in range(60)}})
    from types import SimpleNamespace
    data = SimpleNamespace(columns=[SimpleNamespace(name=c) for c in ("n", "t", "d", "gone")])
    # the contract's columns only: x0.. stand for a model frame's derived ones, "gone" for one
    # the frame no longer has
    assert analysis_agent.briefing_counts(df, data) == {
        "n_rows": 6, "non_null": {"n": 5, "t": 5, "d": 6},
        "dtypes_summary": {"n": "float64", "t": str(df["t"].dtype), "d": str(df["d"].dtype)},
        "missing_pct": {"n": 16.67, "t": 16.67, "d": 0.0}}
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    rows = analysis_agent.head_preview(buf.getvalue(), {"ID-0123456789abcdef": "Ana Ito"},
                                       list(df.columns))
    assert len(rows) == 5 and list(rows[0]) == list(df.columns[:50])
    assert [r["n"] for r in rows] == [1.0, None, 3.0, 4.0, 5.0]
    assert [r["t"] for r in rows] == ["a" * 200, "Ana Ito", None, "d", "e"]
    assert rows[0]["d"] == "2024-01-01" and rows[0]["x46"] == 46   # a date as written (review)
    assert isinstance(rows[0]["x0"], int)
    # the data's columns only, in the frame's order (review: derived ones in the preview)
    assert list(analysis_agent.head_preview(buf.getvalue(), {}, ["t", "n", "gone"])[0]) == \
        ["n", "t"]
    # names bounded together at 50 × 200 characters (review: 50 names of 40k characters)
    wide = pd.DataFrame({f"{i}".ljust(6_000, "q"): [i] for i in range(3)})
    buf = io.BytesIO()
    wide.to_parquet(buf, index=False)
    assert list(analysis_agent.head_preview(buf.getvalue(), {}, list(wide.columns))[0]) == \
        [wide.columns[0]]
    stamps = pd.DataFrame({"at": pd.to_datetime(["2024-01-01 10:30", None])})
    buf = io.BytesIO()
    stamps.to_parquet(buf, index=False)
    assert analysis_agent.head_preview(buf.getvalue(), {}, ["at"]) == [
        {"at": "2024-01-01 10:30:00"}, {"at": None}]


@pytest.mark.parametrize("width, fill, cell, under_mib", [
    (12, "x", 1.5, 2),            # the widest ordinary frame: 10,000 columns (1.62 MiB measured)
    (209, "x", "y" * 1000, 16),   # names at their 2 Mi-character bound, long text (15.2 MiB)
])
def test_the_briefing_event_at_the_widest_frame_the_reader_admits(width, fill, cell, under_mib):
    """P58-86 (b), measured (1b-1): the whole briefing event (graph.py's `briefing`, the
    dashboard's) at 10,000 columns. The preview is bounded at its source (50 × 200); the rest is
    one entry a column in ~7 maps, so it grows with the names, bounded in total by
    normalize_frame. Emoji names at the bound measured 57 MiB as UTF-8 (170 MiB with JSON's
    ASCII escapes): one map of column records would cut that ~7× (carried to 1b-2)."""
    from agents.visualization_agent import classify_columns, compute_briefing_extras
    names = [f"{i:05d}".ljust(width, fill) for i in range(10_000)]
    df = pd.DataFrame([[cell] * 10_000] * 5, columns=names)
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    event = {"head_preview": analysis_agent.head_preview(buf.getvalue(), {}, names),
             "dtypes_summary": {c: str(t) for c, t in df.dtypes.items()},
             "missing_pct": {c: 0.0 for c in names},
             **compute_briefing_extras(df, classify_columns(df))}
    assert len(json.dumps(event, default=str)) < under_mib * 2**20


@pytest.mark.parametrize("n, p, r, imputed, level", [
    (20, None, 0.9, 0, "low"), (500, 0.2, None, 0, "low"), (500, None, 0.9, 30, "low"),
    (500, None, 0.1, 0, "medium"), (500, 0.001, None, 10, "medium"), (500, 0.001, 0.8, 0, "high"),
])
def test_confidence_rules(n, p, r, imputed, level):
    assert analysis_agent.confidence(n, p, r, imputed)[0] == level


def test_fences_are_found_inside_prose():
    from agents.utils import strip_markdown_fences
    text = "Now I have what I need — here it is:\n```python\nx = 1\n```\nDone."
    assert strip_markdown_fences(text) == "x = 1"
    assert strip_markdown_fences("```json\n{\"a\": 1}\n```") == '{"a": 1}'
    assert strip_markdown_fences("plain") == "plain"


def _run_builtin(df, task: AnalysisTask) -> dict:
    """Execute header + standard + guaranteed code locally (as E2B would) on `df`."""
    import contextlib
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    code = (analysis_agent._CODE_HEADER.replace("df = pd.read_csv('/data/df.csv')", "")
            + analysis_agent._build_guaranteed_code(contract) + analysis_agent._CODE_FOOTER)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(code, {"df": df})   # the sandbox's guaranteed code; the built-ins run in-process
    return json.loads(json.dumps(analysis_agent.builtin_result(df, contract, task, json.loads(out.getvalue())),
                                 default=str))


def test_standard_block_computes_planted_truths():
    df, truth = datagen.make_sales(2)
    raw = _run_builtin(df, AnalysisTask(raw_query="q", target_metrics=["revenue", "discount"],
                                        segments=["segment"],
                                        analysis_types=["trend", "correlation"]))
    mom = {t["segment"]: t["pct_change"] for t in raw["trends"] if t["column"] == "revenue"}
    assert mom[None] == pytest.approx(truth["total_mom_pct"], abs=0.01)
    assert mom["B"] == pytest.approx(truth["segB_mom_pct"], abs=0.01)
    assert raw["correlations"]["revenue__discount"] == pytest.approx(truth["corr_revenue_discount"], abs=1e-3)
    assert "trend:revenue (B):MoM" in raw["builtin"] and "corr:revenue__discount" in raw["builtin"]
    seg_b = next(t for t in raw["trends"] if t["column"] == "revenue" and t["segment"] == "B")
    month = pd.to_datetime(df["order_date"]).dt.to_period("M")
    assert seg_b["n"] == int(((df["segment"] == "B") & month.isin(month.unique()[-2:])).sum())
    disc = next(t for t in raw["trends"] if t["column"] == "discount" and t["segment"] is None)
    by_month = df.groupby(month)["discount"].mean().sort_index()   # a rate: mean, not sum
    assert disc["pct_change"] == pytest.approx((by_month.iloc[-1] / by_month.iloc[-2] - 1) * 100, abs=0.01)

    simpson, t = datagen.make_simpson(1)
    raw = _run_builtin(simpson, AnalysisTask(raw_query="q", target_metrics=["converted"],
                                             segments=["group", "department"],
                                             analysis_types=["segmentation"]))
    joint = next(s for s in raw["segments"] if s["segment_column"] == "group|department")
    got = {r["name"]: r["value"] for r in joint["results"]}
    assert got["treatment|Hard"] == pytest.approx(t["dept_conversion"]["Hard:treatment"])
    assert not raw["trends"]                                   # trend wasn't requested


def test_standard_block_never_overrides_the_model():
    df, _ = datagen.make_sales(1)
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    task = AnalysisTask(raw_query="q", target_metrics=["revenue", "units"], analysis_types=["correlation"])
    g = {"result": {"correlations": {"units__revenue": 0.5}, "trends": [], "segments": []}}
    analysis_agent.builtin_result(df, contract, task, g["result"])
    assert g["result"]["correlations"] == {"units__revenue": 0.5} and not g["result"]["builtin"]


async def test_analysis_node_streams_evidence(recorded_llm, monkeypatch, run_env):
    import orchestrator.graph as graph
    _fake_sandbox(monkeypatch, {"correlations": {"revenue__units": 0.5},
                                "non_null": {"revenue": 3025, "units": 3025}, "n_rows": 3025})
    recorded_llm.responses.append("result['correlations']['revenue__units'] = 0.5")
    monkeypatch.setattr(graph, "get_client", lambda: recorded_llm)
    queue = run_env.events
    session = _session()
    run_env.frame = session.__dict__["_df_parquet"]
    await graph.analysis_node({"session": session})
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    ev = next(e for e in events if e["type"] == "evidence")
    assert ev["data"][0]["kind"] == "source"   # every answer starts with where the rows came from
    assert ev["data"][1]["id"] == "corr:revenue__units" and ev["data"][1]["row_count"] == 3025


def test_builtin_mom_replaces_the_models():
    df, truth = datagen.make_sales(2)
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    task = AnalysisTask(raw_query="q", target_metrics=["revenue"], analysis_types=["trend"])
    wrong = {"column": "revenue", "period": "MoM", "direction": "up", "pct_change": 2.49}
    g = {"result": {"correlations": {}, "trends": [wrong], "segments": []}}
    analysis_agent.builtin_result(df, contract, task, g["result"])
    (mom,) = [t for t in g["result"]["trends"] if t["segment"] is None]
    assert mom["pct_change"] == pytest.approx(truth["total_mom_pct"], abs=0.01)


def test_eda_only_findings_are_not_empty_when_eda_was_asked():
    f = analysis_agent._parse_findings({"eda_summary": {"revenue": {"mean": 1.0}}}, "", [])
    assert analysis_agent.review_findings(f, {}, ["revenue"], {"eda"}) is None
    assert "empty" in analysis_agent.review_findings(f, {}, ["revenue"], {"correlation"})


async def test_findings_naming_non_columns_twice_are_dropped_not_the_run(recorded_llm, monkeypatch):
    """Domain 3 E2E (e2e-52): the model filed KPI values ('ALOS', 'Mortality Rate') under
    eda_summary on both attempts and the whole overview failed. On the last attempt those
    entries are left out (with a note); the rest of the analysis stands."""
    code = "```python\nresult['correlations']['revenue__units'] = 0.5\n```"
    recorded_llm.responses += [code, code]
    _fake_sandbox(monkeypatch, {"correlations": {"revenue__units": 0.5},
                                "eda_summary": {"ALOS": {"mean": 3.7}}})
    findings = await analysis_agent.run_analysis_agent(_session(), recorded_llm)
    assert "ALOS" not in findings.eda_summary and findings.correlations == {"revenue__units": 0.5}
