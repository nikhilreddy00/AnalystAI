"""What each paid suite's agent is handed, built by the suites' own harness helpers: column roles
plus a hash of the rendered context. Phase 5 Ingestion changes `build_data_contract`, which every
suite calls; a suite whose snapshot is unchanged needs no paid re-run (eval cost playbook).

    uv run python -m evals.snapshot <out.json>      # write
    uv run python -m evals.snapshot diff <a> <b>    # which cases changed, per suite
    uv run python -m evals.snapshot pin              # re-pin evals/snapshots/golden.json (a domain's end)
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import json
from pathlib import Path

from evals import run as harness
from orchestrator.state import AnalysisSession, AnalysisTask, ConnectorConfig, ConnectorType


def _roles(contract) -> dict:
    return {c.name: {"dtype": c.dtype, "date": c.is_date, "id": c.is_id, "metric": c.is_metric}
            for c in contract.columns}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


SUITES = ("analysis", "intake", "insight", "e2e", "deterministic")


async def snapshot(suites: tuple[str, ...] = SUITES,
                   datasets: set[tuple[str, int]] | None = None) -> dict:
    """`datasets`: the deterministic suite for only these (name, seed) (one golden test each)."""
    from agents import analysis_agent, insight_agent, intake_agent
    from api.config import settings
    from connectors.csv_connector import CSVConnector

    # PHI pseudonyms follow the key: one key, so pytest, CI and a shell snapshot agree
    key, settings.encryption_key = settings.encryption_key, harness.EVAL_ENCRYPTION_KEY
    try:
        return await _snapshot(suites, analysis_agent, insight_agent, intake_agent, CSVConnector,
                               datasets)
    finally:
        settings.encryption_key = key


async def _snapshot(suites, analysis_agent, insight_agent, intake_agent, CSVConnector,  # noqa: N803
                    datasets=None) -> dict:

    out: dict[str, dict] = {s: {} for s in suites}
    for case in harness.load_cases("analysis", None) if "analysis" in suites else []:
        session = harness.analysis_session(case)   # the session a paid run sends (frame, audit)
        out["analysis"][case["id"]] = {"roles": _roles(session.data_contract),
                                       "context": _sha(analysis_agent.build_context(session).render())}
    for case in harness.load_cases("intake", None) if "intake" in suites else []:
        session = harness.intake_session(case)
        out["intake"][case["id"]] = {
            "roles": _roles(session.data_contract),
            "context": _sha(intake_agent.build_context(session, case["question"]).render())}
    for case in harness.load_cases("insight", None) if "insight" in suites else []:
        session, _, _ = await harness.insight_bundle(case)
        out["insight"][case["id"]] = {"roles": _roles(session.data_contract),
                                      "context": _sha(insight_agent.build_context(session).render())}
    # E2E loads through the connector (file → load → contract), not read_csv.
    harness.UPLOADS.mkdir(parents=True, exist_ok=True)
    for case in harness.load_cases("e2e", None) if "e2e" in suites else []:
        if case.get("source") in harness.IMPORT_ENV:   # a live vendor's table: nothing offline
            continue                                   # to pin (its import oracle pins the read)
        _, _, csv = harness.dataset(case)
        path = harness.UPLOADS / f"{case['dataset']['name']}-{case['dataset']['seed']}.csv"
        if not path.exists() or path.read_text() != csv:
            path.write_text(csv)
        conn = CSVConnector(ConnectorConfig(type=ConnectorType.CSV, file_path=str(path)))
        out["e2e"][case["id"]] = {"roles": _roles(conn.build_data_contract(await conn.load()))}
    if "deterministic" in suites:   # every analysis + E2E dataset
        names = datasets or {(c["dataset"]["name"], c["dataset"]["seed"])
                             for s in ("analysis", "e2e") for c in harness.load_cases(s, None)
                             if c.get("source") not in harness.IMPORT_ENV}
        out["deterministic"] = await deterministic(names)
    return out


def _rounded(v):
    """Floats to 9 significant digits: the last digits of a threshold differ between macOS and
    CI's Linux (numpy builds); a real change moves far more than that."""
    if isinstance(v, float):
        return float(f"{v:.9g}")
    if isinstance(v, dict):
        return {k: _rounded(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_rounded(x) for x in v]
    return v


def _behaviour(df, contract) -> dict:
    """Phase 5.7 (audit pass 1: a domain's conventions changed banking's charts and answers
    unseen): the built-in analysis code, the trend chart and three targeted answers, so a change
    to another domain's charts or answers fails the pin too."""
    import io

    from agents.analysis_agent import builtin_result
    from agents.targeted_analysis_agent import run_targeted_analysis
    from agents.visualization_agent import build_context, month_line
    from orchestrator.state import QuestionIntent, TargetedParams

    metric = next(iter(contract.metric_columns), None)
    date = next(iter(contract.date_columns), None)
    group = next((c.name for c in contract.columns if not (c.is_metric or c.is_date or c.is_id)
                  and not c.pii), None)
    task = AnalysisTask(raw_query="Give me an overview of this dataset.",
                        analysis_types=["eda", "trend", "segmentation"],
                        target_metrics=contract.metric_columns[:3], segments=[group] if group else [])
    # the built-ins as a run computes them (in-process since plan v2 R2)
    out = {"standard_code": json.loads(json.dumps(builtin_result(df, contract, task), default=str))}
    if metric and date:
        line = month_line(df, date, metric, build_context(df, contract=contract), monthly=True)
        out["chart"] = line.model_dump(mode="json", include={"data", "y_label", "title"}) if line else None
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    answers = []
    for intent, params in ((QuestionIntent.TIME_SERIES, {"metric_column": metric, "frequency": "M"}),
                           (QuestionIntent.TIME_SERIES, {"metric_column": metric, "frequency": "W"}),
                           (QuestionIntent.SEGMENT_COMPARE, {"metric_column": metric, "segment_column": group})):
        if not metric or (intent == QuestionIntent.SEGMENT_COMPARE and not group):
            continue
        s = AnalysisSession(session_id="snap", data_contract=contract, task_plan=AnalysisTask(
            raw_query="q", analysis_types=["eda"], target_metrics=[], question_intent=intent,
            targeted_params=TargetedParams(**params)))
        s.__dict__["_df_parquet"] = buf.getvalue()
        r = run_targeted_analysis(s)
        answers.append([r.answer_text, [c.data for c in r.chart_configs]])
    out["answers"] = answers
    # Domain 2 audit: a mean by group (a level's: per entity, latest) and a pack money column by
    # group (its row filter) were unseen by the probes above
    import domain_pack
    pack = domain_pack.pack_for(contract.domain)
    money = next((c for r, c in contract.roles.items() if pack and pack.roles[r].kind == "money"),
                 None)
    more = []
    for params in ({"metric_column": metric, "segment_column": group, "aggregation": "mean"},
                   {"metric_column": money, "segment_column": group, "aggregation": "sum"}):
        if not params["metric_column"] or not group:
            continue
        s = AnalysisSession(session_id="snap", data_contract=contract, task_plan=AnalysisTask(
            raw_query="q", analysis_types=["eda"], target_metrics=[],
            question_intent=QuestionIntent.SEGMENT_COMPARE, targeted_params=TargetedParams(**params)))
        s.__dict__["_df_parquet"] = buf.getvalue()
        r = run_targeted_analysis(s)
        more.append([r.answer_text, [c.data for c in r.chart_configs]])
    out["answers_by_group"] = more
    out.update(_counts_by_group(df, contract, group, buf.getvalue()))
    return out


def _counts_by_group(df, contract, group, parquet: bytes) -> dict:
    """D7-19: a count or rate by group, unseen by the probes above: the generic dashboard's
    charts, a categorical distribution answer, and the model's plain count and KPI-labelled
    segments as `standard_stats` leaves them."""
    from agents.analysis_agent import standard_stats
    from agents.targeted_analysis_agent import run_targeted_analysis
    from agents.visualization_agent import build_context, classify_columns, generate_dashboard_charts
    from orchestrator.state import QuestionIntent, TargetedParams
    import domain_pack
    charts = generate_dashboard_charts(df, classify_columns(df), ctx=build_context(df, contract=contract))
    out = {"dashboard": [[c.title, c.data, c.rationale.reason if c.rationale else None] for c in charts]}
    if not group:
        return out
    s = AnalysisSession(session_id="snap", data_contract=contract, task_plan=AnalysisTask(
        raw_query="q", analysis_types=["eda"], target_metrics=[], question_intent=QuestionIntent.DISTRIBUTION,
        targeted_params=TargetedParams(target_columns=[group])))
    s.__dict__["_df_parquet"] = parquet
    r = run_targeted_analysis(s)
    out["count_answer"] = [r.answer_text, [c.data for c in r.chart_configs]]
    first = df.columns[0]
    every = df.groupby(group)[first].count()
    names = [str(k) for k in every.index]
    segs = [{"segment_column": group, "metric_column": first, "aggregation": "count",
             "results": [{"name": str(k), "value": float(v)} for k, v in every.items()]}]
    pack = domain_pack.pack_for(contract.domain)
    for k in (pack.overview_kpis if pack else []):
        segs.append({"segment_column": group, "metric_column": first, "aggregation": "ratio", "label": k,
                     "results": [{"name": n, "value": 0.0} for n in names]})
    raw = {"segments": segs}
    standard_stats(raw, df, contract, AnalysisTask(raw_query="q", analysis_types=["eda"],
                                                   target_metrics=[], segments=[group]))
    out["model_segments"] = [raw["segments"], raw.get("assumptions")]
    return out


def _set_only(d: dict, new_fields: tuple[str, ...]) -> dict:
    return {k: v for k, v in d.items() if not (k in new_fields and not v)}


def _contract_dump(contract) -> dict:
    """The contract, fields added since the pin left out while unset (a column's cadence)."""
    d = _set_only(contract.model_dump(mode="json"), ("domain", "roles", "domain_confidence"))
    d["columns"] = [_set_only(c, ("aggregation_every",)) for c in d["columns"]]
    return d


async def deterministic(datasets: set[tuple[str, int]]) -> dict:
    """Phase 5.7: what the no-LLM stages make of each eval dataset, loaded as production loads it
    (connector → contract → cleaning → KPI tiles + briefing extras) under an overview plan. A
    dataset whose hash is unchanged gets the same deterministic outputs, so a pack that must not
    touch it is proven not to, for $0."""
    import io

    import pandas as pd

    from agents.cleaning_agent import run_cleaning_agent
    from agents.visualization_agent import classify_columns, compute_briefing_extras, generate_smart_kpis
    from connectors.csv_connector import CSVConnector, _read_bytes
    from evals import datagen

    out = {}
    for name, seed in sorted(datasets):
        df = _read_bytes(datagen.make(name, seed)[0].to_csv(index=False).encode(), ".csv")[0]
        contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
        session = AnalysisSession(session_id="snap", data_contract=contract, task_plan=AnalysisTask(
            raw_query="Give me an overview of this dataset.", analysis_types=["eda"],
            target_metrics=contract.metric_columns,
            segments=[c.name for c in contract.columns
                      if not (c.is_metric or c.is_date or c.is_id)][:3]))
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        session.__dict__["_df_parquet"] = buf.getvalue()
        clean_df, audit = await run_cleaning_agent(session)
        roles = classify_columns(clean_df)
        kpis = generate_smart_kpis(clean_df, roles, session.task_plan.raw_query, contract=contract)
        extras = compute_briefing_extras(clean_df, roles, contract)
        behaviour = _behaviour(clean_df, contract)
        out[f"{name}-{seed}"] = {k: _sha(json.dumps(_rounded(v), sort_keys=True, default=str)) for k, v in {
            # fields added since pre_5_7 count only when set (a new empty field is no change)
            "contract": _contract_dump(contract),
            "audit": _set_only(audit.model_dump(mode="json"), ("grain", "partial_months", "main_currency",
                                                              "spell_story", "window_span")),
            "kpis": [{**k.model_dump(mode="json"), "recipe": _set_only(k.recipe.model_dump(
                mode="json"), ("kpi",)) if k.recipe else None} for k in kpis],
            "extras": extras,
            "frame": pd.util.hash_pandas_object(clean_df, index=True).tolist(),
            **behaviour}.items()}
    return out


def diff(a: dict, b: dict) -> dict:
    return {suite: sorted(cid for cid in a[suite] if a[suite][cid] != b.get(suite, {}).get(cid))
            for suite in a}


GOLDEN = Path(__file__).parent / "snapshots" / "golden.json"


def text_changes(a, b, path: str = "") -> list[tuple[tuple[str, str], str]]:
    """Each distinct text change between two unhashed snapshots, once, with ~30 characters of
    context: 'is this diff only the label I renamed?' read in one screen."""
    import difflib
    if isinstance(a, dict) and isinstance(b, dict):
        return [x for k in sorted(set(a) | set(b)) for x in text_changes(a.get(k), b.get(k), f"{path}/{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        # item by item (D7-19: a whole chart list as one string made difflib run for over an hour)
        return [x for i, (u, v) in enumerate(zip(a, b)) for x in text_changes(u, v, f"{path}[{i}]")]
    sa, sb = (x if isinstance(x, str) else json.dumps(x, sort_keys=True, default=str) for x in (a, b))
    if sa == sb:
        return []
    import re
    ta, tb = re.split(r"(\W)", sa), re.split(r"(\W)", sb)   # by word: one rename, one change
    ops = difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes()
    show = lambda t, i, j: "".join(t[max(i - 8, 0):i]) + "[" + "".join(t[i:j]) + "]" + "".join(t[j:j + 8])  # noqa: E731
    return [(("".join(ta[i:j]), "".join(tb[k:m])), f"{path} | {show(ta, i, j)!r} -> {show(tb, k, m)!r}")
            for op, i, j, k, m in ops if op != "equal"]


def _raw_in(tree: Path, out: Path, suites: list[str] | None = None, datasets: str | None = None) -> None:
    import subprocess
    import sys
    # the hash patched out from outside: works on a ref older than SNAPSHOT_RAW; the narrowing is
    # passed only when asked (an old ref's snapshot() may not take `datasets`)
    call = "s.snapshot()" if not (suites or datasets) else (
        f"s.snapshot({tuple(suites or SUITES)!r}"
        + (f", {{(n.rsplit('-', 1)[0], int(n.rsplit('-', 1)[1])) for n in {datasets.split(',')!r}}})"
           if datasets else ")"))
    code = ("import asyncio, json, sys; from evals import snapshot as s; s._sha = lambda t: t; "
            f"open(sys.argv[1], 'w').write(json.dumps(asyncio.run({call}), default=str))")
    subprocess.run([sys.executable, "-c", code, str(out)], cwd=tree, check=True,
                   env={**os.environ, "PYTHONPATH": str(tree)}, stdout=subprocess.DEVNULL)

def _print_text(ref: str, suites: list[str] | None, datasets: str | None) -> None:
    """Each distinct text change of the working tree against `ref`, unhashed (a rename: only it)."""
    import subprocess
    import sys
    import tempfile
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from scripts.live import live
    suites = suites or (["deterministic"] if datasets else None)
    with live("snapshot-text", minutes=20), tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "base"
        subprocess.run(["git", "-C", str(root), "worktree", "add", "--detach", str(wt), ref],
                       check=True, capture_output=True)
        try:
            _raw_in(wt, Path(tmp) / "a.json", suites, datasets)
            _raw_in(root, Path(tmp) / "b.json", suites, datasets)
            a, b = (json.loads((Path(tmp) / f).read_text()) for f in ("a.json", "b.json"))
        finally:
            subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(wt)])
        seen: set[tuple[str, str]] = set()
        for core, line in text_changes(a, b):   # one change, once (its context windows differ)
            if core not in seen:
                seen.add(core)
                print(line)
        print(f"{len(seen)} distinct change(s) against {ref}")


# what else holds outputs a re-pin just moved (5.8c Part 6a: found one gate at a time)
OLD_OUTPUTS = ("Outputs moved: also read the stored runs that hold the old ones: tests/test_replay.py "
               "(CHANGED names a deliberate change), evals/cases/quality (a q-* case's source report: "
               "`evals.run quality --checks-only`), frontend/e2e specs (the pre-push runs Playwright).")


def main(argv: list[str] | None = None) -> None:
    """pin (only at a domain's end, its changes listed in its review note) | diff A B | write
    PATH. Subcommands, never a bare path: `--help` once wrote a 443 KB file named '--help'."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m evals.snapshot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pin", help="re-pin evals/snapshots/golden.json")
    d = sub.add_parser("diff", help="the cases that differ between two snapshots")
    d.add_argument("a")
    d.add_argument("b")
    sub.add_parser("write", help="write a snapshot to a path").add_argument("path")
    t = sub.add_parser("text", help="each text change against a ref, unhashed (a rename: only it)")
    from scripts.push_checks import base_ref   # local main refused (retro 1b-3d-2-mutants)
    t.add_argument("ref", nargs="?", default="HEAD", type=base_ref)
    t.add_argument("--suite", action="append", choices=SUITES, help="only these suites (repeatable)")
    t.add_argument("--datasets", help="deterministic datasets only, e.g. work_orders-1,tms_shipments-1")
    args = ap.parse_args(argv)
    if args.cmd == "text":
        _print_text(args.ref, args.suite, args.datasets)
        return
    if args.cmd == "diff":
        load = lambda p: json.loads(Path(p).read_text())   # noqa: E731
        print(json.dumps(diff(load(args.a), load(args.b)), indent=1))
        return
    out = GOLDEN if args.cmd == "pin" else Path(args.path)
    old = json.loads(out.read_text()) if args.cmd == "pin" and out.exists() else None
    new = asyncio.run(snapshot())
    out.write_text(json.dumps(new, indent=1, sort_keys=True))
    print(f"→ {out}")
    if old is not None and (moved := {s: c for s, c in diff(new, old).items() if c}):
        # a re-pin is read in its words, never its hashes (5.8c Part 6a: a tile's wrong note went
        # through on the values beside it); only the cases that moved, so it stays minutes
        print(f"moved: {json.dumps(moved)}")
        _print_text("HEAD", sorted(moved), ",".join(moved.get("deterministic", [])) or None)
        print(OLD_OUTPUTS)


if __name__ == "__main__":
    main()
