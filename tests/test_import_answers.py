"""Open (5.8c paid runs, 2026-11-23): two built-in answers wrong on a Stripe account, pinned at $0 on
Stripe's own export (the import reads the same: tests/test_imports.py's oracle), with the exact
plans the model gave in e2e-105 and e2e-107. Each is xfail-strict: the follow-up fix PR (user,
2026-11-23) turns it green, and an XPASS then fails the suite until its ledger row is closed."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

STRIPE = Path(__file__).parent / "fixtures" / "imports" / "stripe"


def _session(export: str, plan: dict):
    from agents.targeted_analysis_agent import run_targeted_analysis
    from connectors.csv_connector import CSVConnector, _read_bytes
    from orchestrator.state import AnalysisTask, ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    df, _ = _read_bytes((STRIPE / export).read_bytes(), ".csv")
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    s, _, _, _ = _prepared(df, contract, ConnectorType.CSV, {})
    s.task_plan = AnalysisTask(**plan)
    return run_targeted_analysis(s).answer_text


@pytest.mark.parametrize("case", ["stale", "cut", "empty"])
async def test_a_dataset_read_from_an_import_says_what_its_card_says(case, monkeypatch, tmp_path):
    """Audit 1 (senior audit M2, m3) and the plan's red-team line "a failed table's staleness
    said on every answer that reads it": the dataset carries its import's word for it."""
    from cryptography.fernet import Fernet

    from api.config import settings
    from api.rate_limit import limiter
    from connectors import csv_connector
    from connectors import imports as imp
    from orchestrator.runner import in_memory_deps
    from tests.fake_network import serve
    from tests.test_imports import Stripe, _connect, _inv, _settle, _sub
    from tests.test_workspace_api import _client
    import memory.session_store as ss
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(csv_connector, "_UPLOADS_DIR", tmp_path)
    limiter.reset()
    if case == "cut":
        monkeypatch.setattr(imp, "ROW_CAP", 1)
    deps = in_memory_deps()
    async with _client(deps) as client:
        serve(monkeypatch, Stripe([_sub(1), _sub(2)], [_inv(1), _inv(2)]))
        body = (await _connect(client)).json()
        if case != "cut":
            monkeypatch.setattr(ss, "REFRESH_GAP_S", 0)
            serve(monkeypatch, Stripe([], [], key="other") if case == "stale" else Stripe([], []))
            await client.post(f"/api/imports/{body['id']}/refresh")
            await _settle(client)
        did = body["tables"][0]["dataset_id"]
        ds = (await client.get(f"/api/datasets/{did}")).json()
        assert (ds.get("import") or {}).get(case), ds
        # the run reads the same words on every turn, from the thread's own dataset: a follow-up
        # names no data (test review M1: the notes froze at the first turn)
        from api.routes.chat import _import_notes
        from orchestrator.state import AnalysisSession
        thread = AnalysisSession(session_id="t", user_id="u1", dataset_id=did,
                                 dataset_version_id=ds["latest"]["id"])
        assert await _import_notes(deps.session_store, thread) == ds["import"]["notes"]
        if case == "stale":   # a good refresh mends it: the next turn says nothing more
            serve(monkeypatch, Stripe([_sub(1), _sub(2)], [_inv(1), _inv(2)]))   # the key works again
            await client.post(f"/api/imports/{body['id']}/refresh")
            await _settle(client)
            latest = (await client.get(f"/api/datasets/{did}")).json()["latest"]["id"]
            thread.dataset_version_id = latest
            assert await _import_notes(deps.session_store, thread) == []


async def test_a_store_failure_reading_an_imports_state_never_fails_the_turn(caplog):
    """6a code review #8 / silent-failure m7: the notes are a word beside the answer; a store
    hiccup or an import that won't decrypt returns none and is logged, never a 500."""
    from api.routes.chat import _import_notes
    from orchestrator.state import AnalysisSession

    class Broken:
        async def get_dataset(self, *a):
            raise RuntimeError("store down")
    thread = AnalysisSession(session_id="t", user_id="u1", dataset_id="d", dataset_version_id="v")
    assert await _import_notes(Broken(), thread) == []
    assert "import notes" in caplog.text


def test_stale_is_the_copy_older_than_the_last_refresh_not_an_error_flag():
    """6a review M1 + type review m2: staleness is the copy's own time against the last refresh's
    start. An interrupted refresh leaves the tables it filed fresh; a mended key (error cleared)
    leaves the old copy stale; a refresh still running says nothing yet."""
    import datetime as dt
    from connectors.imports import table_state
    from memory.session_store import ImportRecord
    t0 = dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc)
    before, after = (t0 - dt.timedelta(days=1)).isoformat(), (t0 + dt.timedelta(minutes=1)).isoformat()

    def rec(state, status):
        return ImportRecord(id="i", user_id="u", vendor="stripe", account="a", test_mode=True,
                            secrets={}, tables={"subscriptions": "d1", "invoices": "d2"},
                            window_from=None, state=state, owner=None, started_at=t0,
                            last_success_at=None, attempts=0, attempts_since=None, status=status,
                            progress=None, created_at=t0)
    later = t0 + dt.timedelta(hours=2)   # past the deadline: the "refreshing" row was interrupted
    r = rec("refreshing", {"subscriptions": {"as_of": after, "rows": 1, "error": None},
                           "invoices": {"as_of": before, "rows": 1, "error": None}})
    assert not table_state(r, "subscriptions", later)["stale"]
    assert table_state(r, "invoices", later)["stale"]
    mended = rec("idle", {"subscriptions": {"as_of": before, "rows": 1, "error": None}})
    assert table_state(mended, "subscriptions", later)["stale"]
    running = rec("refreshing", {"subscriptions": {"as_of": before, "rows": 1, "error": None}})
    assert not table_state(running, "subscriptions", t0 + dt.timedelta(minutes=2))["stale"]
    # code review #7: a refresh running over a table whose last one failed: still stale
    failed = rec("refreshing", {"subscriptions": {"as_of": before, "rows": 1,
                                                  "error": {"code": "vendor_down", "what": "HTTP 500"}}})
    assert table_state(failed, "subscriptions", t0 + dt.timedelta(minutes=2))["stale"]


_STALE = "Stale: this {v} table's last refresh didn't bring a new copy. {why}This is the last good copy, not today's data."


@pytest.mark.parametrize("status, state, vendor, want", [
    ({"as_of": "-1d", "error": {"code": "vendor_down", "what": "HTTP 500"}}, "idle", "stripe",
     (True, None, False, [_STALE.format(v="Stripe", why="Stripe didn't answer properly (HTTP 500). Try again later. ")])),
    ({"as_of": "-1d"}, "idle", "stripe",   # the key mended, the copy still old: no why
     (True, None, False, [_STALE.format(v="Stripe", why="")])),
    ({"as_of": "-1d"}, "refreshing", "stripe",   # past the deadline: interrupted, said
     (True, None, False, [_STALE.format(v="Stripe", why="The refresh was interrupted (the server restarted). ")])),
    ({"as_of": "0"}, "idle", "stripe", (False, None, False, [])),   # the copy from that very refresh
    ({"as_of": "+1m", "filed": "empty"}, "idle", "stripe",
     (False, None, True, ["Empty at the source: the last Stripe refresh found no rows for this table, so "
                          "this is an earlier copy of rows Stripe may no longer hold."])),
    ({"as_of": "+1m", "cut_from": "2026-01-01"}, "idle", "stripe",
     (False, "2026-01-01", False, ["Cut: only rows from 2026-01-01 on were imported (the import's row "
                                   "limit); earlier rows are not in this data."])),
    ({"as_of": "+1m", "cut_from": "2026-10-02", "cut_by": "vendor_window"}, "idle", "shopify",
     (False, "2026-10-02", False, ["Cut: Shopify shares only the last 60 days of orders, so orders "
                                   "before 2026-10-02 are not all in this data."])),
    ({"as_of": "+1m", "cut_from": "2026-10-02", "cut_by": "vendor_window"}, "idle", "acme",
     (False, "2026-10-02", False, ["Cut: only rows from 2026-10-02 on are in this data."])),   # R9
    ({"as_of": "+1m", "note": "3 items can't be valued."}, "idle", "stripe",
     (False, None, False, ["3 items can't be valued."])),
    ({"as_of": "-1d"}, "idle", "acme",   # a vendor no longer known: its own name
     (True, None, False, [_STALE.format(v="acme", why="")])),
])
def test_a_tables_state_says_each_case_in_its_own_words(status, state, vendor, want):
    """6a mutation gate: table_state's words, each case's exact sentence (a test comparing the
    route's notes with the run's read the same function twice, so no word was pinned)."""
    import datetime as dt
    from connectors.imports import table_state
    from memory.session_store import ImportRecord
    t0 = dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc)
    at = {"-1d": t0 - dt.timedelta(days=1), "0": t0, "+1m": t0 + dt.timedelta(minutes=1)}
    status = {**status, "as_of": at[status["as_of"]].isoformat()}
    r = ImportRecord(id="i", user_id="u", vendor=vendor, account="a", test_mode=True, secrets={},
                     tables={"t": "d"}, window_from=None, state=state, owner=None, started_at=t0,
                     last_success_at=None, attempts=0, attempts_since=None, status={"t": status},
                     progress=None, created_at=t0)
    got = table_state(r, "t", t0 + dt.timedelta(hours=2))
    assert (got["stale"], got["cut"], got["empty"], got["notes"]) == want
    # 6b R5: why a table is cut, beside when (an old status, no cut_by: the import's row limit)
    assert got["cut_by"] == ((status.get("cut_by") or "row_limit") if got["cut"] else None)


@pytest.mark.parametrize("window, advice", [({}, False), ({"window_days": None}, True)])
def test_a_stale_tables_deadline_words_read_the_imports_own_window(window, advice):
    """6b C3 (mutation gate): a Shopify table never refreshed with a window of its own reads
    Shopify's 60 days, so no "12 months" advice; one whose token read every order (window_days
    None, recorded) is advised it, as Stripe is."""
    import datetime as dt
    from connectors.imports import table_state
    from memory.session_store import ImportRecord
    t0 = dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc)
    status = {"as_of": (t0 - dt.timedelta(days=1)).isoformat(), "error": {"code": "deadline"},
              **window}
    r = ImportRecord(id="i", user_id="u", vendor="shopify", account="a", test_mode=True,
                     secrets={}, tables={"t": "d"}, window_from=None, state="idle", owner=None,
                     started_at=t0, last_success_at=None, attempts=0, attempts_since=None,
                     status={"t": status}, progress=None, created_at=t0)
    words = " ".join(table_state(r, "t", t0 + dt.timedelta(hours=2))["notes"])
    assert ("Try again later. Or import the last 12 months only. This is the last good copy"
            in words) == advice, words
    assert "Shopify was too slow" in words


async def test_a_datasets_state_is_its_own_tables_in_its_owners_imports_read_now():
    """6a mutation gate: dataset_state finds the one table that is this dataset, among the
    owner's imports only, and reads it at the real time (a refresh dead for a day is said)."""
    import datetime as dt
    from connectors.imports import dataset_state
    from memory.session_store import ImportRecord
    t0 = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)
    old, new = (t0 - dt.timedelta(days=1)).isoformat(), (t0 + dt.timedelta(minutes=1)).isoformat()

    def rec(tables, state, status):
        return ImportRecord(id="i", user_id="u1", vendor="stripe", account="a", test_mode=True,
                            secrets={}, tables=tables, window_from=None, state=state, owner=None,
                            started_at=t0, last_success_at=None, attempts=0, attempts_since=None,
                            status=status, progress=None, created_at=t0)

    class Store:
        async def list_imports(self, user_id):
            return {"u1": [rec({"x": "d0"}, "idle", {"x": {"as_of": old}}),
                           rec({"subscriptions": "d1", "invoices": "d2"}, "refreshing",
                               {"subscriptions": {"as_of": new}, "invoices": {"as_of": old}})]
                    }.get(user_id, [])
    got = await dataset_state(Store(), "d2", "u1")
    assert got["stale"] and "interrupted" in got["notes"][0]
    assert await dataset_state(Store(), "d1", "u1") == {"stale": False, "cut": None, "cut_by": None,
                                                         "empty": False, "notes": []}
    assert await dataset_state(Store(), "d9", "u1") is None   # no import holds it
    assert await dataset_state(Store(), "d2", "u2") is None   # another user's import


async def test_a_run_on_an_import_table_carries_its_state_into_the_answer(tmp_path, monkeypatch):
    """P58-51: the run reads the dataset's import state (chat._source → session.source_notes →
    ingestion's notes → the source evidence, alerted) and a built-in answer says it."""
    from agents.ingestion_agent import run_ingestion_agent
    from connectors import csv_connector
    monkeypatch.setattr(csv_connector, "_UPLOADS_DIR", tmp_path)
    from agents.targeted_analysis_agent import run_targeted_analysis
    from orchestrator.state import AnalysisSession, AnalysisTask, ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    note = "Stale: the last Stripe refresh of this table failed."
    path = tmp_path / "subs.csv"
    path.write_bytes((STRIPE / "export_subscriptions.csv").read_bytes())
    s = AnalysisSession(session_id="t", source_notes=[note],
                        connector_config=ConnectorConfig(type=ConnectorType.CSV, file_path=str(path)))
    contract = await run_ingestion_agent(s, None, None, seed_last=False)
    assert note in contract.source_evidence.assumptions
    df, raw = _contract("export_subscriptions.csv")
    t, _, _, _ = _prepared(df, raw, ConnectorType.CSV, {})
    t.source_notes = [note]
    t.task_plan = AnalysisTask(raw_query="How many subscriptions are active?",
                               question_intent="top_n", analysis_types=["eda"],
                               target_metrics=["Status"], targeted_params={
                                   "metric_column": "Status", "group_by": "Status",
                                   "aggregation": "count"})
    assert note in run_targeted_analysis(t).answer_text


def _contract(export: str):
    from connectors.csv_connector import CSVConnector, _read_bytes
    from orchestrator.state import ConnectorConfig, ConnectorType
    df, _ = _read_bytes((STRIPE / export).read_bytes(), ".csv")
    return df, CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)


def test_a_count_keeps_every_currency_and_money_the_main_one():
    """5.8c Part 6a (user decision): a currency is money's unit; an invoice has none. Stripe's
    invoice export is in 5 currencies: a count by Status reads all 10, a money column USD only."""
    from domain_pack import count_rows, rows_for
    df, contract = _contract("export_invoices.csv")
    rows, note = count_rows(df, contract, "Status", None)
    assert len(rows) == len(df) == 10 and "currenc" not in note, note
    money, said = rows_for(df, contract, contract.roles["amount"])
    assert set(money["Currency"].str.upper()) == {"USD"} and "USD" in said, said
    # a number no role names: its own sentence, never a pack's note of other filters (review #5)
    assert rows_for(df, contract, "Total")[1] == "USD only: 4 rows in other currencies left out."


def test_a_records_repeat_is_dropped_by_position_never_by_its_label():
    """Code review #10: the dedupe dropped by index label; a frame whose labels repeat across
    two subscriptions (a concat) lost the first subscription's kept row with the repeat."""
    from domain_pack import count_rows
    df, contract = _contract("export_subscriptions.csv")
    labels = list(range(len(df)))
    labels[6] = labels[0]   # the two-price subscription's second row shares row 0's label
    rows, _ = count_rows(df.set_axis(labels), contract, "Status", None)
    assert rows["Status"].value_counts()["active"] == 7 and len(rows) == 9


def test_money_rows_takes_a_role_or_an_expression():
    """Code review #9: a KPI term sums a role or an expression ([unit_amount, '*', quantity]);
    money_rows took only a role and raised on a list. An expression: rows as they are."""
    import domain_pack as dp
    df, contract = _contract("export_subscriptions.csv")
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    pack = dp.pack_for("saas")
    assert dp.money_rows(df, roles, pack, ["unit_amount", "*", "quantity"]) is df
    assert len(dp.money_rows(df, roles, pack, "unit_amount")) == 6   # USD rows


def test_a_count_by_a_records_own_field_counts_records_by_an_items_field_lines():
    """P58-46's seam (count_rows, D7-19): Status is one value per subscription, so a count by it
    reads one row per subscription; Product differs within one, so a count by it reads lines."""
    from domain_pack import count_rows
    df, contract = _contract("export_subscriptions.csv")
    by_status, note = count_rows(df, contract, "Status", None)
    assert by_status["Status"].value_counts()["active"] == 7 and "subscription" in note, note
    by_product, _ = count_rows(df, contract, "Product", None)
    assert len(by_product) == len(df) == 10


def test_a_count_with_every_row_left_out_says_why(tmp_path):
    """Paid e2e-105 (5.8c Part 6a): a test-mode account whose customers are all test accounts
    (@example.com) counted nothing and said 'no rows have both Status and Status'. Every row
    left out is said as what it is, as the tiles count."""
    from agents.targeted_analysis_agent import run_targeted_analysis
    from orchestrator.state import AnalysisTask, ConnectorType
    from tests.test_oracle import _prepared
    df, _ = _contract("export_subscriptions.csv")
    df = df.assign(**{"Customer Email": [f"seed{i}@example.com" for i in range(len(df))]})
    contract = _contract("export_subscriptions.csv")[1]
    s, _, _, _ = _prepared(df, contract, ConnectorType.CSV, {})
    s.task_plan = AnalysisTask(raw_query="How many subscriptions have the status active?",
                               question_intent="top_n", analysis_types=["eda"],
                               target_metrics=["Status"], targeted_params={
                                   "metric_column": "Status", "group_by": "Status",
                                   "aggregation": "count"})
    got = run_targeted_analysis(s)
    said = got.unanswerable_reason or got.answer_text
    assert "test" in said.lower() and "both Status and Status" not in said, said


def test_active_subscriptions_are_counted_as_subscriptions_never_item_rows():
    """P58-46 (paid e2e-105): a subscription with two prices is two rows of Stripe's export."""
    answer = _session("export_subscriptions.csv", {
        "raw_query": "How many subscriptions have the status active?", "question_intent": "top_n",
        "analysis_types": ["eda", "segmentation"], "target_metrics": ["Status"],
        "segments": ["Status"],
        "targeted_params": {"target_columns": ["Status"], "metric_column": "Status",
                            "segment_column": "Status", "segment_value": "active",
                            "group_by": "Status", "order": "desc", "aggregation": "count"}})
    assert re.search(r"active\D{0,12}7(\.0+)?\b", answer), answer
    # a count reads as a count of what it counts (paid e2e-105, user decision 2026-12-01)
    assert "7 subscriptions" in answer and "7.00" not in answer, answer


def test_a_column_no_role_names_is_read_in_one_currency_beside_a_currency_column():
    """P58-47's class: Stripe's invoice export has nine amount columns and one role (amount =
    Subtotal); the rest summed every currency. Fail-closed: beside a currency column of more than
    one code, a numeric column is in the row's currency unless a role says it isn't money."""
    from domain_pack import rows_for
    df, contract = _contract("export_invoices.csv")
    rows, said = rows_for(df, contract, "Total")
    assert set(rows["Currency"].str.upper()) == {"USD"} and "USD" in said, said
    one = df[df["Currency"] == "usd"]
    assert rows_for(one, contract, "Total")[0].equals(one)   # one currency: as it is


def _ask(df, contract, metric, group, agg, notes=(), intent="top_n", **extra):
    """A built-in answer (or why there is none) to one plan, through run_targeted_analysis."""
    got = _respond(df, contract, metric, group, agg, notes, intent, **extra)
    return got.unanswerable_reason or got.answer_text


def _respond(df, contract, metric, group, agg, notes=(), intent="top_n", **extra):
    """run_targeted_analysis's response to one plan. `group` is the plan's group_by (top N),
    segment_column (a comparison) or date_column (a series)."""
    from agents.targeted_analysis_agent import run_targeted_analysis
    from orchestrator.state import AnalysisTask, ConnectorType
    from tests.test_oracle import _prepared
    s, _, _, _ = _prepared(df, contract, ConnectorType.CSV, {})
    s.source_notes = list(notes)
    by = {"top_n": "group_by", "segment_compare": "segment_column", "time_series": "date_column"}
    s.task_plan = AnalysisTask(raw_query="q", question_intent=intent, analysis_types=["eda"],
                               target_metrics=[metric], targeted_params={
                                   "metric_column": metric, by[intent]: group, "aggregation": agg,
                                   **extra})
    return run_targeted_analysis(s)


@pytest.mark.parametrize("intent, group, extra", [
    ("top_n", "Country", {}),
    ("segment_compare", "Country", {}),
    ("time_series", "InvoiceDate", {"frequency": "M"}),
])
def test_every_built_in_count_reads_as_a_whole_number(intent, group, extra):
    """Re-plan 4 F1 (D1-38): the e2e-105 decision (a count reads as a count) was made at top N's
    own call site; the comparison read 'leads at 842.00', the series '(78.00 → 83.00)'. The class:
    every built-in answer that counts, no count with decimals."""
    df, contract = _b2b()
    answer = _ask(df, contract, "InvoiceNo", group, "count", intent=intent, **extra)
    assert not re.search(r"\d\.\d\d\b", answer), answer


def test_a_comparison_of_a_column_by_itself_answers_never_raises():
    """P58-63 (re-plan 4 F2, on main too): a count of Status by Status, a plan the model gives
    ("how many are active?"), raised in group_bars (the column selected twice is a frame), so the
    turn ended 'Targeted analysis failed'. Top N answered the same plan."""
    df, contract = _contract("export_subscriptions.csv")
    answer = _ask(df, contract, "Status", "Status", "count", intent="segment_compare")
    assert answer.startswith("count(Status) by Status: 'active' leads at 7; "), answer


def test_a_count_by_segment_and_over_time_says_its_whole_numbers():
    """Re-plan 4 F1 and the mutation gate: the comparison's and the series' count answers whole,
    each read from count_rows (an order once: 842 orders, not its 2,000+ lines)."""
    df, contract = _b2b()
    kept = ("Left out, as the tiles count: 266 non-product lines, 119 returns. Counted once per "
            "order_id (InvoiceNo): 1,496 more rows of the same order_id.")
    seg = _ask(df, contract, "InvoiceNo", "Country", "count", intent="segment_compare")
    assert seg == ("count(InvoiceNo) by Country: 'United Kingdom' leads at 842; 'France' at 65; "
                   f"'EIRE' at 34; 'Germany' at 33; 'Netherlands' is lowest at 32. {kept}"), seg
    series = _ask(df, contract, "InvoiceNo", "InvoiceDate", "count", intent="time_series",
                  frequency="M")
    assert series == ("InvoiceNo trended down 7.8% from 2025-01-31 to 2026-01-31 (freq=M, "
                      f"agg=count). {kept} Latest period (2026-01-31) vs the one before: +6.4% "
                      "(78 → 83)."), series
    # money keeps its cents (a sum)
    inv, c = _contract("export_invoices.csv")
    assert "415.20" in _ask(inv, c, "Total", "Status", "sum", intent="segment_compare")


@pytest.mark.parametrize("order, said", [
    ([3, 3], "all 2 groups are at 3"),
    ([5, 5, 2], "'a' and 'b' tie at 5; 'c' is lowest at 2"),
    ([5, 2, 2], "'a' leads at 5; 'b' and 'c' are lowest at 2"),
])
def test_a_rankings_ties_and_equal_groups_say_a_count_whole(order, said):
    """Mutation gate (re-plan 4 F1): every branch of the ranking's words takes the count rule."""
    import pandas as pd
    from agents.targeted_analysis_agent import _lead_and_last
    assert _lead_and_last(pd.Series(order, index=list("abc")[:len(order)], dtype=float), "count") == said


def test_the_series_and_comparisons_rare_branches_keep_their_rows_and_whole_counts():
    """Mutation gate: a series' first complete month empty (no percent off 0), one complete month,
    a money series (its rows: the main currency), a named group, a comparison with nothing left
    out, and one with everything left out."""
    import pandas as pd
    df, contract = _b2b()
    d = pd.to_datetime(df["InvoiceDate"])
    m = d.dt.to_period("M")
    first, second, fourth = sorted(m.unique())[0], sorted(m.unique())[1], sorted(m.unique())[3]
    gap = df[((m == first) & (d.dt.day >= 15)) | (m > second)]
    assert _ask(gap, contract, "InvoiceNo", "InvoiceDate", "count", intent="time_series",
                frequency="M").startswith("InvoiceNo trended up (0 → 83) from 2025-02-28 to 2026-01-31")
    assert _ask(df[m == fourth], contract, "InvoiceNo", "InvoiceDate", "count", intent="time_series",
                frequency="M").startswith("InvoiceNo in 2025-04 (freq=M, agg=count): 69; there is no "
                                          "earlier complete period to compare with.")
    assert _ask(df, contract, "InvoiceNo", "Country", "count", intent="segment_compare",
                segment_value="France").startswith("count(InvoiceNo) for Country 'France': 65. ")
    inv, c = _contract("export_invoices.csv")
    assert _ask(inv, c, "Total", "Date (UTC)", "sum", intent="time_series", frequency="D") == (
        "Total in 2026-11-23 (freq=D, agg=sum): 493.20; there is no earlier complete period to "
        "compare with. USD only: 4 rows in other currencies left out.")
    assert _ask(inv, c, "Status", "Status", "count", intent="segment_compare") == (
        "count(Status) by Status: 'paid' leads at 9; 'open' is lowest at 1.")
    subs, s = _contract("export_subscriptions.csv")
    tests = subs.assign(**{"Customer Email": [f"seed{i}@example.com" for i in range(len(subs))]})
    assert _ask(tests, s, "Status", "Status", "count", intent="segment_compare") == (
        "no rows to count. Left out, as the tiles count: 10 test.")


def test_a_top_n_of_a_level_names_its_latest_total():
    """Mutation gate: a balance by group is each account's latest snapshot, said as such."""
    from connectors.csv_connector import CSVConnector
    from evals import datagen
    from orchestrator.state import ConnectorConfig, ConnectorType
    from tests.test_retail_pack import _load
    df = _load(datagen.make_bank_balances(1)[0].to_csv(index=False))
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    assert _ask(df, contract, "balance", "segment", None) == (
        "Top 2 segment by latest total of balance. Leader: business = 2,563,209.81.")


def test_a_comparison_with_rows_kept_but_none_in_a_segment_says_which_and_what_next():
    """Mutation gate: rows are left (USD), none has a Description: never 'no rows to count'."""
    inv, c = _contract("export_invoices.csv")
    got = _respond(inv, c, "Total", "Description", "sum", intent="segment_compare")
    assert (got.unanswerable_reason, got.suggestions) == (
        "no rows have both Description and Total", ["Distribution of Total", "Pick a different segment"])


def _b2b():
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    from tests.test_retail_pack import _gen
    df = _gen("b2b_invoices")
    return df, CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)


@pytest.mark.parametrize("data, metric, group, agg, notes, want", [
    ("export_subscriptions.csv", "Status", "Status", "count", (),   # one per subscription
     "Top 3 Status by count(Status). Leader: active with 7 subscriptions. Counted once per "
     "subscription (id): 1 more rows of the same subscription."),
    ("export_subscriptions.csv", "Product", "Product", "count", (),   # differs within one: lines
     "Top 7 Product by count(Product). Leader: Pro with 4 rows."),
    ("b2b", "Country", "Country", "count", (),   # a record key's _id is no part of its noun
     "Top 5 Country by count(Country). Leader: United Kingdom with 842 orders. Left out, as the "
     "tiles count: 266 non-product lines, 119 returns. Counted once per order_id (InvoiceNo): "
     "1,496 more rows of the same order_id."),
    ("export_invoices.csv", "Total", "Status", "sum", (),   # money: its rows, the main currency
     "Top 2 Status by sum(Total). Leader: paid = 415.20. USD only: 4 rows in other currencies "
     "left out."),
    ("export_invoices.csv", "Total", "Description", "sum", (),   # rows left, none with a group
     "no rows have both Description and Total"),
    ("export_subscriptions.csv", "Product", "Product", "count", ("Stale: one.", "Cut: two."),
     "Top 7 Product by count(Product). Leader: Pro with 4 rows. Stale: one. Cut: two."),
])
def test_a_top_n_answer_says_what_it_counted_or_summed_in_its_own_words(data, metric, group, agg,
                                                                        notes, want):
    """6a mutation gate: handle_top_n, _counted_noun and the source notes, each answer's exact
    sentence (the tests read '7 subscriptions' and '415.2' inside it, never the rest)."""
    df, contract = _b2b() if data == "b2b" else _contract(data)
    assert _ask(df, contract, metric, group, agg, notes) == want


def test_money_is_never_summed_across_currencies():
    answer = _session("export_invoices.csv", {
        "raw_query": "What is the sum of the Total column over the paid invoices in USD?",
        "question_intent": "segment_compare", "analysis_types": ["eda", "segmentation"],
        "target_metrics": ["Total"], "segments": ["Paid", "Currency"],
        "targeted_params": {"target_columns": ["Total", "Paid", "Currency"],
                            "metric_column": "Total", "segment_column": "Paid",
                            "segment_value": "true", "group_by": "Currency",
                            "aggregation": "sum"}})
    assert "3,915" not in answer and re.search(r"415\.2", answer), answer


# ── Shopify (Part 6b): the recorded development store through the production fetcher ─────────

def _shopify_frame(monkeypatch):
    """The recorded store's orders as the import files them (16 lines, 12 orders: #1005 cancelled
    but paid, #1006 a test order), read back as every upload is."""
    import asyncio

    from connectors import imports as imp
    from connectors.csv_connector import _read_bytes
    from tests.fake_network import serve
    from tests.test_imports import SHOP, recorded
    serve(monkeypatch, recorded("shopify"))

    async def fetch():
        async with imp.VENDORS["shopify"].client(SHOP) as client:
            headers = await imp._shopify_auth(client, SHOP)
            return (await imp.SHOPIFY_ORDERS.rows(client, headers, None))[0]
    import io
    buf = io.BytesIO()
    imp.SHOPIFY_ORDERS.frame(asyncio.run(fetch())).to_parquet(buf, index=False)
    return _read_bytes(buf.getvalue(), ".parquet")[0]


def _shopify(monkeypatch):
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    df = _shopify_frame(monkeypatch)
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    s, clean, contract, _ = _prepared(df, contract, ConnectorType.CSV, {})
    return s, clean, contract


def test_a_shopify_test_order_and_a_cancelled_order_are_left_out_of_every_figure(monkeypatch):
    """6b S1/S2 (Shopify's own reports: test orders "aren't included in Sales reports"; sales
    reversals "include … order cancellations"): #1006 (test, 20.00), #1005 (cancelled, paid,
    110.00) and #1011 (cancelled, 25.00) are no sales; #1010's returned bottle (10.00, no money
    back) is taken off (S16). Net sales 378.50 (by hand from Shopify's export: 314.50 + 30.00 +
    20.00 − 10.00 + 24.00), 9 orders, in every place a figure is read: the kinds, the tiles, a
    built-in answer, the model's row-kind column, the caveats."""
    import domain_pack
    from agents.visualization_agent import pack_kpis
    from domain_pack.rows import with_row_kind
    from domain_pack.story import pack_caveats
    s, clean, contract = _shopify(monkeypatch)
    assert contract.domain == "retail"
    pack = domain_pack.pack_for("retail")
    roles = {r: c for r, c in contract.roles.items() if c in clean.columns}
    kinds = domain_pack.row_kinds(clean, roles, pack)
    by_order = dict(zip(clean["Name"], kinds))
    assert (by_order["#1006"], by_order["#1005"], by_order["#1011"]) == ("test", "cancel", "cancel")
    out = ["#1005", "#1006", "#1011"]
    assert (kinds[clean["Name"].isin(out)].isin(["test", "cancel"])).all()
    assert domain_pack.measure(clean, roles, pack, "net_sales").value == pytest.approx(378.5)
    assert domain_pack.measure(clean, roles, pack, "orders").value == 9
    tiles = {k.recipe.kpi: k.value for k in pack_kpis(clean, contract)}
    assert tiles["net_sales"].replace(",", "").endswith("378.50") and tiles["orders"] == "9", tiles
    units = _ask(clean, contract, "Lineitem quantity", "Lineitem sku", "sum")
    # e2e-106's truth leads; the answer says what it left out; HOO-001 sold #1002's 1, never
    # #1005's cancelled 2
    assert "STK-001 leads at 15" in units and "cancelled orders, test orders left out" in units
    sold = clean[kinds.eq("sale")]
    assert sold.loc[sold["Lineitem sku"] == "HOO-001", "Lineitem quantity"].sum() == 1
    framed, col = with_row_kind(clean, contract)
    assert set(framed.loc[framed["Name"].isin(out), col]) == {"test", "cancel"}
    said = " ".join(pack_caveats(pack, s.cleaning_audit, roles))
    assert "test-order" in said and "cancelled" in said, said


def test_a_line_with_no_currency_beside_two_currencies_is_no_money_of_the_main_one():
    """6b S14 (P58-47 on another layout): an export writing the currency on an order's first line
    only, with an order key the pack can't read, leaves its other lines blank. Beside two
    currencies a blank one is unknown: left out of money and said, kept by counts (P58-60).
    One currency: blanks are that currency, as before."""
    import pandas as pd

    import domain_pack
    from domain_pack import rows_for
    from domain_pack.detect import main_currency
    df = pd.DataFrame({"Ref": ["X1", "X1", "X2", "X2", "X3", "X3"],
                       "Currency": ["USD", None, "USD", None, "CAD", None],
                       "Quantity": [1] * 6, "Unit Price": [10.0, 20.0] * 3})
    roles = {"currency": "Currency", "quantity": "Quantity", "unit_price": "Unit Price"}
    got = main_currency(df, roles)   # (6b R4: a named result, never a count riding on attrs)
    assert got.keep.tolist() == [True, False, True, False, False, False]
    assert (got.code, got.other, got.unnamed) == ("USD", 4, 3)
    assert domain_pack.currency_note(got.code, got.other, got.unnamed) == \
        "USD only: 4 rows in other currencies or none left out"
    assert domain_pack.currency_note("USD", 1) == "USD only: 1 rows in other currencies left out"
    one = df.assign(Currency=["USD", None] * 3)
    assert main_currency(one, roles).keep.all() and main_currency(one, roles).other == 0
    # R8: a cell of no code ('', spaces) is no currency, as a blank: never "another currency"
    odd = df.assign(Currency=["USD", "", "USD", "  ", "CAD", None])
    assert (main_currency(odd, roles).other, main_currency(odd, roles).unnamed) == (4, 3)
    assert main_currency(df.assign(Currency=["USD", "", "USD", " ", "USD", None]), roles).other == 0
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    money, said = rows_for(df, contract, "Unit Price")   # no pack: the header says money
    assert len(money) == 2 and said == "USD only: 4 rows in other currencies or none left out.", said


def test_the_reports_currency_caveat_says_rows_of_no_currency_too():
    """6b R4 (silent-failure #5): the cleaning flag counted blank-currency rows as left out, and
    the report's caveat called them all "currencies other than USD"."""
    import domain_pack
    from orchestrator.state import CleaningAudit, CleaningDecision
    flag = lambda why, n: CleaningDecision(   # noqa: E731
        column="Currency", operation="flag", strategy=why, reason="", rows_affected=n,
        before_null_pct=0, after_null_pct=0)
    audit = lambda unnamed: CleaningAudit(   # noqa: E731
        decisions=[flag("other_currency", 4), *([flag("no_currency", unnamed)] if unnamed else [])],
        rows_before=6, rows_after=6, columns_coerced=[], duplicates_removed=0,
        outliers_flagged=[], high_null_columns=[], summary="", main_currency="USD")
    retail = domain_pack.pack_for("retail")
    roles = {"currency": "Currency"}
    said = domain_pack.pack_caveats(retail, audit(3), roles)
    assert "4 rows in currencies other than USD or with no currency are left out" in " ".join(said)
    said = domain_pack.pack_caveats(retail, audit(0), roles)
    assert "4 rows in currencies other than USD are left out" in " ".join(said)


def test_money_is_never_summed_across_currencies_without_a_pack():
    """6b S15 (P58-47 behind the strong-pack gate): data no pack reads (or reads weakly) with a
    Currency column of two codes. 'B = 2,020.00' added 20 USD to 2,000 CAD; the sum is in the
    main currency and says so. A count keeps every row (P58-60)."""
    import pandas as pd

    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    df = pd.DataFrame({"Ref": ["X1", "X2", "X3", "X4", "X5", "X6"],
                       "Currency": ["USD", "USD", "USD", "CAD", "CAD", "USD"],
                       "Product": list("ABCABC"), "Amount": [10.0, 20, 30, 1000, 2000, 40]})
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    assert contract.domain is None
    said = _ask(df, contract, "Amount", "Product", "sum")
    assert "2,020" not in said and "Leader: C = 70.00" in said, said   # USD: A 10, B 20, C 70
    assert "USD only: 2 rows in other currencies left out" in said, said
    assert "currenc" not in _ask(df, contract, "Product", "Product", "count")


def test_a_number_that_isnt_money_keeps_every_currency_with_or_without_a_pack():
    """6b R2 (P58-60, my S15 cut too wide): beside two currencies, only money is read in one. A
    column no role names is money when its header is one a pack names as money (the packs' own
    vocabulary); a quantity or a count of attempts keeps every row and says nothing."""
    import pandas as pd

    from connectors.csv_connector import CSVConnector
    from domain_pack import rows_for
    from orchestrator.state import ConnectorConfig, ConnectorType
    plain = pd.DataFrame({"Ref": ["X1", "X2", "X3", "X4"], "Currency": ["USD", "USD", "CAD", "CAD"],
                          "Quantity": [1, 2, 3, 4], "Amount": [10.0, 20.0, 30.0, 40.0]})
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(plain)
    assert contract.domain is None
    kept, said = rows_for(plain, contract, "Quantity")
    assert len(kept) == 4 and said == "", said
    money, said = rows_for(plain, contract, "Amount")
    assert len(money) == 2 and said.startswith("USD only:"), said
    df, strong = _contract("export_invoices.csv")
    df = df.assign(**{"Attempt Count": range(len(df))})
    assert strong.domain_confidence == "strong"
    kept, said = rows_for(df, strong, "Attempt Count")
    assert len(kept) == len(df) and said == "", said
    # 6b C1 (P58-47 fail-closed): money no pack names is still money: Stripe's Amount Due
    for money_col in ("Amount Due", "Amount Remaining", "Ending Balance"):
        if money_col in df.columns and money_col not in strong.roles.values():
            cut, said = rows_for(df, strong, money_col)
            assert len(cut) < len(df) and said.startswith("USD only:"), (money_col, said)


def test_without_a_strong_pack_a_weak_packs_role_decides_money_and_nothing_else_is_cut():
    """6b mutation gate (rows._one_currency): a text column, a column the data lacks, or one
    currency: every row, no words; no contract: the currency still found by its header; a weak
    match: the currency is the contract's role (any header), and the pack's role says money,
    never the header ('Fee Rate' priced as money is cut; 'Total' counted is kept)."""
    import pandas as pd

    from connectors.csv_connector import CSVConnector
    from domain_pack import rows_for
    from orchestrator.state import ConnectorConfig, ConnectorType
    plain = pd.DataFrame({"Ref": ["X1", "X2", "X3", "X4"], "Currency": ["USD", "USD", "CAD", "CAD"],
                          "Amount": [10.0, 20.0, 30.0, 40.0]})
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(plain)
    for col in ("Ref", "Missing"):
        kept, said = rows_for(plain, contract, col)
        assert len(kept) == 4 and said == "", (col, said)
    assert rows_for(plain.assign(Currency="USD"), contract, "Amount")[1] == ""
    cut, said = rows_for(plain, None, "Amount")
    assert len(cut) == 2 and said.startswith("USD only:"), said
    df = pd.DataFrame({"Cur": ["USD", "USD", "CAD", "CAD"], "Total": [1, 2, 3, 4],
                       "Fee Rate": [1.0, 2.0, 3.0, 4.0]})
    weak = contract.model_copy(update={"domain": "retail", "domain_confidence": "weak", "roles": {
        "currency": "Cur", "quantity": "Total", "unit_price": "Fee Rate"}})
    kept, said = rows_for(df, weak, "Total")
    assert len(kept) == 4 and said == "", said
    cut, said = rows_for(df, weak, "Fee Rate")
    assert cut["Fee Rate"].tolist() == [1.0, 2.0] and said.startswith("USD only:"), said


def test_a_flags_column_is_never_offered_for_dropping_as_mostly_empty(monkeypatch):
    """6b R3 (D1-04's class): `Cancelled at` is blank on every order not cancelled, so the
    high-null gate offered to drop it, and "Drop those columns" took the cancel rule with it:
    cancelled orders back in sales. A flag's blank means "no" (a marker field), never missing."""
    s, _, _ = _shopify(monkeypatch)
    assert not {"Cancelled at", "Test"} & set(s.cleaning_audit.high_null_columns), \
        s.cleaning_audit.high_null_columns
    import domain_pack
    retail = domain_pack.pack_for("retail")
    assert set(retail.kind_flags.values()) <= set(retail.marker_fields)
    bad = retail.model_dump()
    bad["marker_fields"] = [r for r in bad["marker_fields"] if r != "cancelled_at"]
    with pytest.raises(ValueError, match="kind_flags"):
        domain_pack.Pack.model_validate(bad)


def test_an_orders_flag_is_on_its_every_line_even_in_a_part_of_the_data():
    """6b R11/R8/C2: Shopify writes Test and Cancelled at on an order's first line only. Cleaning
    carries them down the order, so any part of the data (a top N filtered to one SKU, a
    drill-down) still sees them: a cancelled order's second line is no sale. Test wins over
    cancel. A cancel date of spaces is no date."""
    import pandas as pd

    import domain_pack
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    df = pd.DataFrame({
        "Name": ["#1001", "#1001", "#1002", "#1002", "#1003", "#1003", "#1004", "#1005"],
        "Created at": pd.to_datetime(["2026-01-02"] * 8),
        "Lineitem sku": ["TEE-001", "MUG-001", "TEE-001", "MUG-001", "TEE-001", "MUG-001",
                         "MUG-001", "TEE-001"],
        "Lineitem quantity": [1] * 8, "Lineitem price": [10.0] * 8,
        "Financial Status": ["paid", None, "paid", None, "paid", None, "paid", "paid"],
        "Test": [True, None, False, None, True, None, False, False],
        "Cancelled at": pd.to_datetime([None, None, "2026-01-02", None, "2026-01-03", None, None,
                                        None])})   # (a datetime column, as the import files it)
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    _, clean, contract, _ = _prepared(df, contract, ConnectorType.CSV, {})
    roles = {r: c for r, c in contract.roles.items() if c in clean.columns}
    assert {"test_flag", "cancelled_at", "order_id"} <= set(roles), roles
    retail = domain_pack.pack_for("retail")
    assert domain_pack.row_kinds(clean, roles, retail).tolist() == \
        ["test", "test", "cancel", "cancel", "test", "test", "sale", "sale"]
    part = clean[clean["Lineitem sku"] == "MUG-001"]   # second lines only, but #1004's
    assert domain_pack.row_kinds(part, roles, retail).tolist() == ["test", "cancel", "test", "sale"]


def test_an_e2e_import_case_carries_its_tables_words_as_the_chat_route_does():
    """6b: the paid harness dropped the fetch's cut and note, so no paid case could test that an
    answer says them (P58-51). The case's run reads `table_state`'s notes, from the fetch's own
    status or the case's `import_state` (an older shop's cut, which the young dev store can't be)."""
    from evals.run import import_notes
    case = {"source": "shopify", "dataset": {"table": "orders"}}
    status = {"note": "1 order was paid in another currency (EUR); Shopify converted it."}
    assert import_notes(case, status) == [status["note"]]
    cut = {**case, "import_state": {"cut_from": "2026-11-01", "cut_by": "vendor_window"}}
    assert import_notes(cut, {}) == ["Cut: Shopify shares only the last 60 days of orders, so "
                                     "orders before 2026-11-01 are not all in this data."]
    assert import_notes(case, {}) == []


def test_a_test_column_of_words_is_no_flag():
    """6b S1, allow list: only a yes/no `Test` marks test orders. A column of words under that
    header (a lab test's name, a variant) is never a flag, and no row is a test order."""
    import pandas as pd

    import domain_pack
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    df = pd.DataFrame({"Order ID": ["1", "2", "3", "4"], "Order Date": pd.to_datetime(
        ["2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"]), "SKU": list("ABCD"),
        "Quantity": [1, 2, 3, 4], "Unit Price": [5.0, 6.0, 7.0, 8.0],
        "Test": ["true blue", "A/B variant", "control", "true blue"]})
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    assert contract.domain == "retail" and "test_flag" not in contract.roles, contract.roles
    pack = domain_pack.pack_for("retail")
    assert not domain_pack.row_kinds(df, contract.roles, pack).eq("test").any()


def _kpi_answer(monkeypatch, question, notes=(), **params):
    """run_targeted_analysis on the recorded store for one KPI plan, as intake writes it."""
    from agents.targeted_analysis_agent import run_targeted_analysis
    from orchestrator.state import AnalysisTask
    s, _, _ = _shopify(monkeypatch)
    s.source_notes = list(notes)
    s.task_plan = AnalysisTask(raw_query=question, question_intent=params.pop("intent", "overview"),
                               analysis_types=["eda"], target_metrics=[],
                               targeted_params={"kpi": "net_sales", **params})
    return run_targeted_analysis(s)


def test_a_question_naming_net_sales_and_the_order_count_is_answered_for_both(monkeypatch):
    """6b E2 (e2e-109's paid run): 'how many orders' was dropped silently, the glossary named
    no words for the orders KPI. Both figures, the recorded store's truth by hand: 378.50, 9."""
    got = _kpi_answer(monkeypatch, "What were our total net sales, and how many orders was that?",
                      intent="segment_compare")   # the plan the paid run stored
    assert "378.50" in got.answer_text and re.search(r"\b9\b", got.answer_text), got.answer_text


def test_a_figure_also_asked_and_a_story_amount_are_in_the_datas_own_currency(monkeypatch):
    """6b mutation gate (_also_named, story._amount): the recorded store billed in EUR: net
    sales asked beside the order count reads €378.50, never $; a story's money the same."""
    import pandas as pd

    import domain_pack
    from agents.targeted_analysis_agent import run_targeted_analysis
    from connectors.csv_connector import CSVConnector
    from domain_pack.story import _amount
    from orchestrator.state import AnalysisTask, ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    df = _shopify_frame(monkeypatch)
    df["Currency"] = df["Currency"].replace("USD", "EUR")
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    s, _, _, _ = _prepared(df, contract, ConnectorType.CSV, {})
    s.task_plan = AnalysisTask(raw_query="How many orders did we have, and what were net sales?",
                               question_intent="segment_compare", analysis_types=["eda"],
                               target_metrics=[], targeted_params={"kpi": "orders"})
    got = run_targeted_analysis(s).answer_text
    assert "€378.50" in got and "$" not in got, got
    net = domain_pack.pack_for("retail").kpi("net_sales")
    assert _amount(pd.DataFrame({"Cur": ["EUR", "EUR"]}), {"currency": "Cur"}, net, 1000.0) == \
        "€1,000.00"


def test_a_refusal_on_a_cut_table_says_the_cut(monkeypatch):
    """6b E1 (e2e-110's paid run, P58-51 rec 3): an out-of-period refusal said 'the data covers
    23 Nov…' and never that Shopify shares only 60 days: every exit carries the table's words."""
    cut = ("Cut: Shopify shares only the last 60 days of orders, so orders before 2026-11-01 are "
           "not all in this data.")
    got = _kpi_answer(monkeypatch, "What were our net sales in October 2026?", [cut],
                      intent="time_series", date_column="Created at", frequency="M",
                      aggregation="sum", period_start="2026-10-01", period_end="2026-10-31")
    assert got.unanswerable_reason and got.answer_text.endswith(cut), got.answer_text
    assert got.answer_text.count(cut) == 1
