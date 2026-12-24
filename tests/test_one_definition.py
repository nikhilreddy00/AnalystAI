"""Guards for rules that kept coming back in Phase 5.7 (each bug was a copy of a rule, or a rule
that depended on the machine). A failure here names the one shared definition to use instead."""
import re
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
PACKAGE = sorted((ROOT / "domain_pack").glob("*.py"))
SHARED = [*sorted((ROOT / "agents").glob("*.py")), ROOT / "guardrails.py", *PACKAGE]


def _name(p: Path) -> str:
    """agents/x.py → 'x.py'; domain_pack/x.py → 'domain_pack/x.py' (two __init__.py)."""
    return f"domain_pack/{p.name}" if p.parent.name == "domain_pack" else p.name


DOMAIN_PACK = {_name(p) for p in PACKAGE}   # the package's own files


def _hits(pattern: str, allowed: set[str] = frozenset()) -> list[str]:
    rx = re.compile(pattern)
    return [f"{_name(p)}:{i}" for p in SHARED if _name(p) not in allowed
            for i, line in enumerate(p.read_text().splitlines(), 1)
            if rx.search(line) and not line.lstrip().startswith("#")]


def test_every_shared_file_the_guards_read_exists():
    """A guard over a file that moved reads nothing and passes (the domain_pack split, 5.7b-1):
    every path is there, and the package is read whole."""
    assert all(p.is_file() for p in SHARED)
    assert {p.stem for p in PACKAGE} >= {"__init__", "pack", "detect", "columns", "spell", "ledger",
                                         "kpi", "rows", "story"}


def test_a_childs_memory_peak_is_read_only_through_peak_mb():
    """P58-36: ru_maxrss is kept across exec on Linux, so a child of a large xdist worker read the
    worker's peak (CI said 1.6 GB for a 0.3 GB read; a before/after delta could read 0). Only
    tests/conftest.py's PEAK_MB may read it: VmHWM first, ru_maxrss where there is no /proc."""
    readers = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests").glob("*.py")
                     if "ru_maxrss" in p.read_text() and p.name != Path(__file__).name)
    assert readers == ["tests/conftest.py"], readers


def test_ties_rank_the_same_on_every_machine():
    """CI (Linux) and macOS ranked tied groups differently: an unstable sort. utils.ranked sorts
    by label, then stably by value."""
    from agents.utils import ranked
    s = pd.Series([11.0, 5.0, 11.0, 11.0], index=["c", "a", "b", "d"])
    assert list(ranked(s)) == [11.0, 11.0, 11.0, 5.0]
    assert list(ranked(s).index) == ["b", "c", "d", "a"]
    assert list(ranked(s, ascending=True).index) == ["a", "b", "c", "d"]


def test_rankings_go_through_ranked():
    assert _hits(r"\.sort_values\(ascending=(?![^)]*kind=)") == [], "use agents.utils.ranked(series, ascending)"


def test_one_sentence_splitter():
    assert _hits(r"\(\?<=\[\.!\?\]\)", {"guardrails.py"}) == [], "use guardrails._SENTENCE_RE"


def test_shared_code_never_names_a_pack_role():
    """A pack declares its layout in YAML (order_key, negative_is_return, cost_roles …): shared
    code reading roles["order_id"] gives every other domain retail's behaviour, or none. Only the
    schema's reserved names (domain_pack.RESERVED_ROLES: status, currency) may be named."""
    import domain_pack
    from scripts.references import readers
    names = {r for p in domain_pack.load_packs() for r in p.roles} - set(domain_pack.RESERVED_ROLES)
    # Part 2-tools (D1-38): every product file by AST, never a regex over the SHARED list; the
    # eval generators build their own datasets, so they name those roles by design
    found = sorted((f, fn, n) for r in names for f, fn, n in readers(r, "roles")
                   if f not in {"evals/cleangen.py", "evals/run.py"})
    assert found == [], f"read the pack's field, not a role name: {found}"


def test_a_comparison_says_ties_and_names_the_real_lowest_group():
    """CI found it: 'MRN-006520' leads at 11.00, 'MRN-004874' trails at 11.00 — a tie named as
    a lead, and 'trails' was the 20th group shown, not the lowest."""
    from agents.targeted_analysis_agent import handle_segment_compare
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType, TargetedParams
    df = pd.DataFrame({"site": [f"S{i:02d}" for i in range(25)],
                       "stay": [11.0] * 3 + [5.0] * 21 + [1.0]})
    c = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    r = handle_segment_compare(df, TargetedParams(metric_column="stay", segment_column="site",
                                                  aggregation="mean"), c)
    assert "'S00', 'S01' and 'S02' tie at 11.00" in r.answer_text
    assert "'S24' is lowest at 1.00" in r.answer_text
    flat = pd.DataFrame({"site": ["a", "b"], "stay": [3.0, 3.0]})
    r = handle_segment_compare(flat, TargetedParams(metric_column="stay", segment_column="site",
                                                    aggregation="mean"), c)
    assert "all 2 groups are at 3.00" in r.answer_text


def test_one_rule_for_blanks_that_are_the_layout():
    """Domain 1 left the schema summary saying "Discount Amount 44% missing" on a Shopify export
    while cleaning knew better: every place that reports blanks reads domain_pack.layout_columns."""
    assert _hits(r"first_line_only\(", DOMAIN_PACK) == [], "use domain_pack.layout_columns"


def test_a_kpi_label_in_a_sentence_is_kpi_phrase():
    """Banking's caveat said "npl ratio (90+ dpd)": labels were lower-cased at each site."""
    import domain_pack
    assert _hits(r"\.label\.lower\(\)") == [], "use KPI.phrase"
    bank, retail = domain_pack.pack_for("banking"), domain_pack.pack_for("retail")
    assert (bank.kpi("npl_ratio").phrase, retail.kpi("net_sales").phrase) == (
        "NPL ratio", "net sales")


def test_one_rename_to_display_names():
    """Domain 1 fixed 'Order Order Total' in the insight; the expert review kept its own rename
    and wrote 'Loan Loan Product' (Domain 2 smoke run)."""
    from agents.utils import with_display_names
    names = {"Product": "Loan Product", "order_date": "Order Date", "Total": "Order Total"}
    assert with_display_names("Days Past Due by Loan Product and Product", names) == \
        "Days Past Due by Loan Product and Loan Product"
    assert with_display_names("order_date and order date; the total Total", names) == \
        "Order Date and order date; the total Order Total"   # a display name as written stays
    # chart titles (visualization_agent) are built from raw names, never model prose, and also fix
    # casing ('revenue' → 'Revenue'): their own rule
    assert _hits(r"column_display_names\.items\(\)|names_re", {"visualization_agent.py"}) == [], \
        "use utils.with_display_names"


def test_a_correlation_on_snapshot_data_counts_each_entity_once():
    """Passes 1–3 each found correlations over every snapshot (each loan 14 times): every r a
    user sees reads domain_pack.entity_rows (the sandbox mirrors it as _cdf). Per function: one
    that computes r takes entity_rows, is handed its rows by one that does, or is a column-role
    heuristic (which outcome column; no r is shown)."""
    import inspect

    from agents import targeted_analysis_agent as t
    from agents import visualization_agent as v
    handed = {"_best_correlated_pair", "_build_correlation_heatmap", "_build_scatter"}
    roles_only = {"classify_columns", "_rank_continuous_by_target_assoc"}
    for mod in (t, v):
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn.__module__ != mod.__name__ or name in handed | roles_only:
                continue
            src = inspect.getsource(fn)
            assert ".corr(" not in src or "entity_rows" in src, f"{name}: r on domain_pack.entity_rows"
    from agents import analysis_agent   # the built-ins compute r in-process, on entity_rows
    assert "entity_rows(" in inspect.getsource(analysis_agent.standard_stats)


def test_one_percent_change_rule_in_answers():
    """Four hand-written % changes in the targeted answers, one of them off a negative base: every
    stated % change is utils.pct_change (None off a zero or negative base)."""
    import re
    src = (ROOT / "agents" / "targeted_analysis_agent.py").read_text()
    hand = [ln for ln in src.splitlines()
            if re.search(r"/\s*\w+(\.iloc\[[-\d]+\])?\s*-\s*1\)\s*\*\s*100", ln)]
    assert hand == [], f"use agents.utils.pct_change: {hand}"


_REDUCES = re.compile(r"\.(?:quantile|mean|median|sum|corr|std|nunique)\(|value_counts\(|aggregate\(|np\.histogram\(")
_ROW_RULES = ("rows_for(", "entity_rows(", "compute_kpi(", "handle_kpi(", "pack_kpis(",
              "superseded(",   # a version chain's earlier rows (domain_pack): counted rows only
              "count_rows(")   # a count of rows by a column: the counted records (D7-19)
# Whole-table profile functions: they describe the table's shape (which column is a category,
# how many rows per value), never a measure's value a tile also states. A new entry needs a
# reason here; anything that states a measure's number takes rows_for (Domain 3: the outlier
# histogram summed voided claims because the guard only looked for `aggregate(`).
PROFILE = {"classify_columns", "_build_color_map", "_pick_primary_metric", "_pick_top_category",
           "_rank_continuous_by_target_assoc", "_ranked_categoricals_by_target_separation",
           "_highest_cv_kpi", "_comparison_kpi_chi2", "_best_correlated_pair",
           "_build_correlation_heatmap",
           # D7-19: the count builders (value counts, donut, top-N bar, stacked, target rate)
           # left this list: they count count_rows, never every row
           "_build_continuous_split_by_target", "_build_time_series", "compute_briefing_extras",
           "generate_dashboard_charts", "build_single_chart", "handle_ab_significance",
           # OPEN (2026-11-03): the profile histogram of a measure still reads every row; moving
           # the profile charts onto counted rows changes retail/banking overviews (a paid
           # re-measure) — planned with Phase 5.8, never extended silently
           "_build_histogram"}


def _forgets_rows_for(name: str, src: str) -> bool:
    """A function that reduces the uploaded frame without taking its rows from a row rule."""
    first = src.lstrip().splitlines()[0] if src.strip() else ""
    takes_df = re.search(r"def \w+\(\s*df\b", first) is not None
    return (takes_df and _REDUCES.search(src) is not None and not any(r in src for r in _ROW_RULES)
            and name not in PROFILE and not first.startswith("def aggregate"))


def test_every_number_a_user_reads_takes_its_rows_from_rows_for():
    """Plan v2 R1: 'which rows does this number read' recurred ~22 times in new call sites. A
    function that aggregates the uploaded frame for an answer, a chart or a drill-down reads its
    rows through domain_pack.rows_for (kinds, currency, a level's latest row first)."""
    import inspect

    from agents import drill_down_agent, targeted_analysis_agent, visualization_agent
    bad = [f"{m.__name__}.{n}" for m in (targeted_analysis_agent, visualization_agent, drill_down_agent)
           for n, fn in inspect.getmembers(m, inspect.isfunction)
           if fn.__module__ == m.__name__ and _forgets_rows_for(n, inspect.getsource(fn))]
    assert bad == [], f"take the rows from domain_pack.rows_for: {bad}"
    # the guard itself catches a new site that forgets the rule (a planted violation)
    assert _forgets_rows_for("by_branch", "def by_branch(df, c):\n    return aggregate(df, ['b'], 'x', 'mean', c)\n")
    assert _forgets_rows_for("fences", "def fences(df, col):\n    return df[col].quantile(0.25)\n")
    assert not _forgets_rows_for("ok", "def ok(df, c):\n    df, _ = rows_for(df, c, 'x')\n    return aggregate(df)\n")


def test_the_currency_note_is_written_in_one_place():
    """5.8c Part 6a (P58-60 rec 2): the note was written at three sites; the fix reached the
    answer's and the tile kept saying it left out rows it counted. One function owns the words;
    each site asks it (and decides, by its own rule, whether the note applies)."""
    import subprocess
    # (6b: "… in other currencies or none left out": the prefix both forms share)
    files = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", " only: {other:,} rows", "--",
                            "*.py", ":!tests/"], capture_output=True, text=True).stdout.split()
    assert files == ["domain_pack/detect.py"], files


def test_a_question_without_its_number_asks_never_guesses_the_first_column():
    """Plan v2 R3: 'the balance' on a loan tape read Original Amount (metric_columns[0]). One
    resolver (targeted_analysis_agent._metric); the guess appears nowhere else."""
    import inspect
    import re
    from pathlib import Path

    import pandas as pd

    from agents import targeted_analysis_agent as t
    from orchestrator.state import TargetedParams
    for f in Path("agents").glob("*.py"):
        src = f.read_text()
        if f.name == "targeted_analysis_agent.py":
            src = src.replace(inspect.getsource(t._metric), "")
        assert not re.search(r"metric_columns\[0\]", src), f.name
    from connectors.csv_connector import CSVConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    df = pd.DataFrame({"d": pd.to_datetime(["2026-01-31", "2026-02-28", "2026-03-31"] * 4),
                       "a": [1.5, 2.25, 3.75, 4.5] * 3, "b": [3.5, 4.25, 5.75, 6.5] * 3})
    build = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract
    two = build(df)
    assert set(two.metric_columns) == {"a", "b"}
    r = t.handle_time_series(df, TargetedParams(frequency="M"), two)
    assert r.unanswerable_reason and "a or b" in r.unanswerable_reason
    one = build(df.drop(columns="b"))
    assert not t.handle_time_series(df, TargetedParams(frequency="M"), one).unanswerable_reason


def test_one_version_chain_rule():
    """Domain 3: a claim's replaced and voided versions are resolved once, in
    domain_pack._versions (inside row_kinds); every answer, tile and chart reads row kinds."""
    assert _hits(r"version_(?:key|order|void)", DOMAIN_PACK) == [], \
        "read domain_pack.row_kinds / rows_for; never re-derive version chains"


def test_every_highest_lowest_sentence_leaves_the_pooled_group_out():
    """Domain 3 live run: 'Other (fewer than 11 each) lowest (0.00)'. Per function (a file-level
    grep passed with one compliant site beside two that weren't, retro 2026-11-03): every function
    that writes a highest / lowest / leads sentence filters its groups through guardrails.rankable."""
    import inspect

    from agents import drill_down_agent, insight_agent, targeted_analysis_agent, visualization_agent
    sentence = re.compile(r"(?:highest|lowest|leads)(?: at)? \(?\{|\{[^}]*\} (?:highest|leads) |is lowest at")
    bad = [f"{m.__name__}.{n}" for m in (targeted_analysis_agent, visualization_agent, insight_agent,
                                         drill_down_agent)
           for n, fn in inspect.getmembers(m, inspect.isfunction)
           if fn.__module__ == m.__name__ and sentence.search(inspect.getsource(fn))
           and "rankable(" not in inspect.getsource(fn)
           and n not in {"_kpi_how"}]   # describes a method ("the highest and lowest <column>"), names no group
    assert bad == [], f"filter the groups through guardrails.rankable: {bad}"


def test_a_pooled_department_is_never_named_in_an_answer():
    """Behaviour, on the real stays data (PHI mode pools the 7-stay department)."""
    from tests.test_oracle import _built, answer
    from guardrails import POOLED_LABEL
    _built("inpatient")
    for kpi in ("readmission_rate", "mortality_rate", "alos"):
        for order in ("desc", "asc"):
            text, _ = answer("inpatient", "top_n", f"{kpi} by department", kpi=kpi, order=order,
                             segment_column="Department", group_by="Department")
            assert POOLED_LABEL not in text, (kpi, order, text)


def test_version_roles_are_named_once():
    """Pass 3: shared code asks domain_pack.version_roles, never re-lists a pack's version fields."""
    assert _hits(r"\(\*?pack\.version_key|pack\.version_order\)", DOMAIN_PACK) == []


@pytest.mark.parametrize("strategy", ["order_level", "paired", "conditional", "marker"])
def test_a_layout_blank_is_never_reported_missing(strategy):
    """Domain 4 live run: three copies of 'which blanks are the file's layout' (cleaning's list,
    analysis evidence notes, insight alerts) disagreed: a loss run's Case Reserve (blank on
    closed claims by design) was '71% missing' in evidence and a CRITICAL alert. Every reader
    of the audit takes cleaning_agent.LAYOUT_STRATEGIES; tested on the behaviour, per kind."""
    from agents.analysis_agent import build_evidence
    from agents.cleaning_agent import LAYOUT_STRATEGIES
    from agents.insight_agent import _alerts
    from orchestrator.state import (AnalysisFindings, AnalysisSession, CleaningAudit,
                                    CleaningDecision, SegmentResult)
    assert strategy in LAYOUT_STRATEGIES
    d = CleaningDecision(column="Col", operation="keep", strategy=strategy, reason="layout",
                         rows_affected=0, before_null_pct=90.0, after_null_pct=90.0)
    audit = CleaningAudit(decisions=[d], rows_before=10, rows_after=10, columns_coerced=[],
                          duplicates_removed=0, outliers_flagged=[], high_null_columns=[], summary="")
    f = AnalysisFindings(eda_summary={}, correlations={}, trends=[], anomalies=[], statistical_tests=[],
                         forecast_points=[], distributions={}, code_executed="", segments=[
        SegmentResult(segment_column="G", metric_column="Col", aggregation="sum",
                      results=[{"name": "a", "value": 1.0}])])
    notes = " ".join(a for e in build_evidence(f, {}, "", "", audit) for a in e.assumptions)
    alerts, _ = _alerts(AnalysisSession(session_id="t", cleaning_audit=audit, analysis_findings=f))
    assert "missing" not in notes and not [a for a in alerts if "missing" in a.title.lower()]


def test_missing_labels_are_never_ranked_highest_or_lowest():
    """Post-Domain-4 audit: 'Unknown' (cleaning's label for blanks) was named the lowest DRG by
    billed charges. Like the pooled small groups, it is no group a ranking sentence names: one
    label, guardrails.UNKNOWN_LABEL, read by cleaning and by rankable."""
    from agents import cleaning_agent
    from guardrails import POOLED_LABEL, UNKNOWN_LABEL, rankable
    assert cleaning_agent.UNKNOWN is UNKNOWN_LABEL
    assert not rankable(UNKNOWN_LABEL) and not rankable(POOLED_LABEL) and rankable("Cardiology")


def test_a_spells_ended_statuses_are_read_once():
    """Post-Domain-5 audit: 'ended with no date' was written three ways (_ended, the frame's
    left_date_unknown marker, the file's story). One reader, domain_pack._ended_undated; its
    three users agree on the planted rows (5 Terminated, no date, on hr_roster)."""
    import domain_pack as dp
    from tests.test_oracle import _built
    from scripts.references import readers as reads
    # Part 2-tools (D1-38): every product file by AST; the oracle is built apart from the product
    readers = sorted(r for r in reads("ended") if r[:2] != ("domain_pack/spell.py", "_ended_undated")
                     and r[0] != "evals/reference_kpis.py")
    assert not readers, f"read the ended statuses through domain_pack._ended_undated: {readers}"
    _, df, contract, _ = _built("hr_roster")
    pack, roles = dp.pack_for("hr"), {r: c for r, c in contract.roles.items() if c in df.columns}
    marked = dp.with_spell_events(df, pack, roles)["left_date_unknown"].eq("yes")
    as_of = dp.spell_as_of(pack, df, roles)
    assert marked.sum() == 5 and not marked[dp._in_force(df, roles, pack, as_of).index].any()
    assert any(f"{int(marked.sum())} rows have an ended status" in s for s in dp.spell_story(pack, df, roles))


def test_shared_code_never_says_a_spells_hr_words():
    """Domain 6 (S0): the spell markers and sentences were HR's own words in shared code
    (hire_event_date, 'exit records', 'rows are N people'), so a subscription book read 'exits'.
    The pack names them (Spell.words); shared code reads spell_event_columns and the words. The
    sentences' guard is tests/test_pseudo_pack.py (a word list built from every pack, 5.7b-2c)."""
    import yaml

    import domain_pack as dp
    from tests.test_spell import SUBS, ROLES, _roster
    pack = dp.Pack.model_validate({**yaml.safe_load(SUBS), "spell": {
        **yaml.safe_load(SUBS)["spell"], "words": {"start": "start", "end": "cancellation",
                                                   "plural": "subscribers"}}})
    framed = dp.with_spell_events(_roster(), pack, ROLES)
    assert {"start_event_date", "cancellation_event_date", "cancellation_in_window"} <= set(framed)
    assert not any(w in c for c in framed.columns for w in ("hire", "exit"))
    assert any("subscribers" in s for s in dp.spell_story(pack, _roster(), ROLES))


def test_no_pack_caveat_names_a_column():
    """Domain 6 insight gate (ins-49, a hard-rule violation): a role caveat said 'canceled_at',
    the executive summary quoted it, and executive_no_jargon failed. Caveats reach the report:
    plain words only, every pack."""
    import domain_pack as dp
    bad = [(p.domain, k) for p in dp.load_packs() for k, t in [*p.role_caveats.items(), *p.caveats.items()]
           if re.search(r"(?<![{\w])[a-z]+_[a-z_]+\b(?![}])", t)]
    assert not bad, f"write caveats in plain words, never a column name: {bad}"


def test_no_spell_kpi_label_names_a_period():
    """Review: 'Logo churn (12 months)' sat beside its context '6-month cohort' on short data. A
    spell KPI's period has one owner, window_words (the tile context, the answer's brackets)."""
    import re

    from domain_pack import load_packs, spell_terms
    period = re.compile(r"\d+\s*(?:-\s*)?(?:month|year)s?|\bearlier\b|\bannual\b", re.I)
    bad = [(p.domain, k.label) for p in load_packs() if p.spell for k in p.kpis
           if spell_terms(p, k.name) and period.search(k.label)]
    assert not bad, bad


def test_one_repeat_test_for_dated_rows():
    """Review: _snapshot_dates copied _panel's 'dates per entity' median. domain_pack._dates_each
    is the one; a second `.size().median()` in shared code is a second definition."""
    assert len(_hits(r"\.size\(\)\.median\(\)")) == 1, _hits(r"\.size\(\)\.median\(\)")


def test_no_shared_sentence_writes_the_window_span():
    """Retro 2026-11-06: 'Logo churn (12 months)' was fixed in the labels, then the audit found
    '12-month cohort' in a targeted template and '(12 months to …)' in the ledger facts, wrong on
    shorter data. The span has one owner (domain_pack.WINDOW_MONTHS, window_words): no string a
    shared module writes names it. Comments and docstrings may."""
    import ast
    span = re.compile(r"\b(?:12|twelve)[- ]months?\b", re.I)
    bad = []
    for p in SHARED:
        tree = ast.parse(p.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)}
        bad += [f"{p.name}:{n.lineno}" for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and id(n) not in docs and span.search(n.value)]
    assert not bad, bad


# Defaulted flags that select a different question (a view), not a skipped rule; each named. The
# list only shrinks: a new one fails below (CODING_STANDARDS "A parameter that changes a shared
# rule's answer is required", retro Domain 8; prose only until retro D7-19, where `rows_for`'s
# `count=False` reached the reviewer).
VIEW_FLAGS = {
    "derived_roles.signed": "the range check's signed span, a separate question from the span",
    "kpi_measures.num_only": "the numerator's roles only, asked by name",
    "describe_kpi.parts": "the description with its parts listed, a longer view",
    "pack_caveats.always": "the caveats shown whatever the confidence, asked by the overview",
}


def _defaulted_flags(src: str) -> set[str]:
    """`function.parameter` for each public function's `bool` parameter that has a default."""
    import ast
    found = set()
    for f in (n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")):
        args = [*f.args.args, *f.args.kwonlyargs]
        defaults = [*[None] * (len(f.args.args) - len(f.args.defaults)), *f.args.defaults, *f.args.kw_defaults]
        found |= {f"{f.name}.{a.arg}" for a, d in zip(args, defaults)
                  if isinstance(d, ast.Constant) and isinstance(d.value, bool)}
    return found


def test_a_shared_rule_takes_no_defaulted_flag():
    """The mechanical half of the rule: a public domain_pack function has no `bool` parameter with
    a default, so no caller skips a choice by forgetting it."""
    found = set().union(*(_defaulted_flags(p.read_text()) for p in PACKAGE))
    assert found - set(VIEW_FLAGS) == set(), sorted(found - set(VIEW_FLAGS))
    # the guard catches the D7-19 draft (a planted violation), and a required flag passes
    assert _defaulted_flags("def rows_for(df, c, col, full=None, *, count: bool = False): pass") == {"rows_for.count"}
    assert _defaulted_flags("def count_rows(df, c, by, full, *, strict: bool): pass") == set()
    assert set(VIEW_FLAGS) - found == set(), f"fixed, drop from VIEW_FLAGS: {sorted(set(VIEW_FLAGS) - found)}"


def test_the_window_in_force_and_moves_are_defined_once():
    """5.7b-1 (the domain_pack split): the window, the as-of and who is in force are defined in
    domain_pack/spell.py only; the ledger and its moves in domain_pack/ledger.py only. A second
    `def` of one of them anywhere in shared code is a second copy of the rule."""
    import ast
    owner = {**dict.fromkeys(["window", "_cut", "spell_as_of", "spell_from", "_in_force_at",
                              "_ended", "first_known", "_month_ends", "term_rows"], "spell"),
             **dict.fromkeys(["_ledger", "_ledger_term"], "ledger")}
    owner["MOVES"] = owner["TRANSFERS"] = "ledger"   # the move kinds: one tuple each
    owner["stock_rows"] = "kpi"   # the stock tile's rows: term_rows of its term
    owner |= {"measure": "kpi", "unavailable_words": "kpi"}   # a KPI's value and why it has none
    defs = [(n.name, _name(p)) for p in SHARED for n in ast.walk(ast.parse(p.read_text()))
            if isinstance(n, ast.FunctionDef) and n.name in owner]
    defs += [(t.id, _name(p)) for p in SHARED for n in ast.parse(p.read_text()).body
             if isinstance(n, ast.Assign) for t in n.targets
             if isinstance(t, ast.Name) and t.id in owner]
    assert sorted(defs) == sorted((f, f"domain_pack/{m}.py") for f, m in owner.items()), defs


@pytest.mark.parametrize("name", ["hr_roster", "hr_roster_onerow", "hr_snapshots", "employees",
                                  "saas_subscriptions", "saas_mrr_snapshots", "subscriptions",
                                  "saas_accounts"])
def test_the_in_force_marker_counts_the_stock_tiles_own_rows(name):
    """5.7b-2b (C1, PR1-01): which rows a term counts had three copies (the KPI's, the ledger's
    and the model frame's in_force_now marker). On every spell dataset the marker's rows are
    the stock tiles' rows: the count tile is their people, the money tile their sum."""
    import domain_pack as dp
    from tests.test_oracle import _built
    _, df, contract, _ = _built(name)
    pack = dp.pack_for(contract.domain)
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    if not dp.has_spell(pack, roles):
        pytest.skip("no spell in this data")
    rows = df.loc[dp.in_force_counted(df, roles, pack, dp.spell_as_of(pack, df, roles))]
    from domain_pack.pack import _column
    for k in (k for u in ("count", "money") if (k := dp.stock_kpi(pack, roles, u)) and k.den is None):
        term = dp.used_terms(pack, k, roles)[0]
        # the count tile: the marker's people in any currency; the money tile: their sum in the
        # main currency (a currency is money's unit, 5.8c Part 6a)
        want = rows[roles[pack.spell.entity]].nunique() if term.sum is None \
            else _column(dp.money_rows(rows, roles, pack, term.sum), roles, term.sum).sum()
        assert dp.compute_kpi(df, roles, pack, k.name) == pytest.approx(want), k.name


def test_pack_prose_names_the_window_through_its_placeholder():
    """5.7b-2c (C2, PR7-03): prose said with the data that names the window it was read over
    ('over the 12 months to that date') was wrong on short data; it says {window} / {moves} /
    {cohort}, filled from the Window (spell.window_span). A rule's own span (YoY's same 12-month
    window, the 12-month cohort's definition, an annual invoice) is no window: it never says
    'months to' a date."""
    import domain_pack as dp
    # a rule's own span, never this data's window (each checked by hand, 5.7b-2c review)
    rules = {("saas", "monthly_churn_annualised"): "the definition of annual churn",
             ("saas", "yoy"): "YoY compares the same window a year earlier, whatever its span",
             ("hr", "yoy"): "the same",
             ("saas", "cohort_curve"): "an unsupported concept's definition",
             ("hr", "first_year_attrition"): "a hire cohort followed 12 months, by definition",
             ("saas", "months_lt_13"): "says a 12-month cohort is not available on this data",
             ("hr", "months_lt_13"): "the same, of a 12-month rate",
             ("saas", "invoice"): "an annual invoice bills 12 months: a price's term"}
    said = {(p.domain, k): t for p in dp.load_packs()
            for k, t in [*p.caveats.items(), *p.text.items(), *p.definitions.items(),
                         *p.unsupported.items(), *p.role_caveats.items()]}
    span = re.compile(r"\b(?:12|twelve)[- ]months?\b", re.I)
    assert sorted(k for k, t in said.items() if span.search(t) and k not in rules) == []
    assert all(span.search(said[k]) for k in rules), "a rule left the allowlist: drop it"
    used = {m for t in said.values() for m in re.findall(r"\{(window|moves|cohort|window_adj)\}", t)}
    assert used == {"window", "moves", "cohort", "window_adj"}


def test_a_snapshot_spell_pack_declares_its_cadence_and_the_rest_keep_the_guess():
    """5.7b-2a (C7): a spell read from snapshots declares how often they are taken, so absence
    from the newest one is never guessed from an entity's gaps. A pack declaring none (a bank's
    balances) keeps the guess: a regular weekly account missing from the newest week is out, an
    account in an irregular ledger (no cadence) is kept."""
    import domain_pack as dp
    from agents.utils import snapshot_rows
    assert not [p.domain for p in dp.load_packs()
                if p.spell and dp.snapshot_role(p) and not p.spell.snapshot_every]
    weeks = pd.date_range("2026-09-06", periods=6, freq="W")
    df = pd.DataFrame({"a": ["x"] * 6 + ["y"] * 3, "t": [*weeks, *weeks[:3]]})
    assert set(snapshot_rows(df, ["a"], "t")["a"]) == {"x"}   # y missed its last two weeks
    odd = pd.DataFrame({"a": ["x", "x", "x", "y", "y"],
                        "t": pd.to_datetime(["2026-01-03", "2026-01-04", "2026-06-30",
                                             "2026-02-01", "2026-05-17"])})
    assert set(snapshot_rows(odd, ["a"], "t")["a"]) == {"x", "y"}   # no cadence: nothing cut


def test_a_transfer_move_is_said_in_the_packs_words_and_never_routed_by_a_word():
    """5.7b-2b (C3): "transfer" is a bank transaction type and a hospital discharge, so no pack's
    glossary routes a question to a transfer move, and a pack with moves says them in its own
    words ("moved in from another segment")."""
    import domain_pack as dp
    for p in dp.load_packs():
        transfers = {k.name for k in p.kpis if any(t.move in dp.TRANSFERS for alt in k.num for t in alt)}
        assert not transfers & set(p.glossary), (p.domain, transfers & set(p.glossary))
        if transfers:
            assert "{moved_in}" in p.spell.words.moved and "transfer" not in p.spell.words.moved.lower()


def test_every_unavailable_reason_has_words_in_every_pack():
    """A reason without words would show a '—' tile with nothing beside it."""
    from typing import get_args

    import domain_pack as dp
    for p in dp.load_packs():
        for r in get_args(dp.pack.Reason):
            assert dp.unavailable_words(dp.Unavailable(r, ("status",)), p).strip(), (p.domain, r)


def test_product_code_reads_a_kpi_through_measure():
    """5.7b-2 (C5): compute_kpi's None hid why a figure is unavailable, so callers re-guessed it
    (a small cell or 'can't be computed') and read a real 0 as no value. Product code reads
    measure(): Measured, MeasuredBy or Unavailable with its reason. compute_kpi is the tests'
    float-or-None view of it."""
    assert _hits(r"\bcompute_kpi\(", {"domain_pack/kpi.py"}) == []


def test_a_kpi_value_refuses_what_it_can_not_mean():
    import domain_pack as dp
    for bad in (lambda: dp.Measured(float("nan")), lambda: dp.Measured(float("inf")),
                lambda: dp.MeasuredBy(pd.Series(dtype=float)),
                lambda: dp.MeasuredBy(pd.Series([1.0, float("nan")], index=["a", "b"])),
                lambda: dp.MeasuredBy(pd.Series([1.0, 2.0], index=["a", "a"])),
                lambda: dp.Unavailable("not_a_reason")):
        with pytest.raises(ValueError, match="needs a finite number|needs unique groups|unknown reason"):
            bad()
    s = pd.Series([1.0], index=["a"])
    m = dp.MeasuredBy(s, ("b",))
    s["a"] = 9.0   # the caller's Series is copied in, never shared
    assert m.values["a"] == 1.0 and dp.Measured(0.0).value == 0


def test_the_pack_reads_times_through_the_loads_one_rule():
    """F2 (Domain 7): the pack parsed dates three ways of its own (`_day`, detection's span, the
    story's dates), each raising on mixed UTC offsets that the load reads. Every pack reader goes
    through `connectors.base.as_times`, the load's rule (a daylight-saving pair → local wall time,
    several places → UTC)."""
    rx = re.compile(r"\bto_datetime\(")
    own = [f"{p.relative_to(ROOT)}:{i}" for p in PACKAGE
           for i, line in enumerate(p.read_text().splitlines(), 1)
           if rx.search(line) and not line.lstrip().startswith("#")]
    assert own == [], own
    from connectors.base import as_times
    dst = pd.Series(["2026-10-25 01:30+02:00", "2026-10-25 02:30+01:00", None])
    assert [str(t) for t in as_times(dst)] == ["2026-10-25 01:30:00", "2026-10-25 02:30:00", "NaT"]
    parsed = pd.Series(pd.to_datetime(["2026-10-25"]))
    assert as_times(parsed) is parsed


def test_one_epoch_rule_and_text_with_no_year_is_no_date():
    """Domain 7 review: ingestion typed epoch milliseconds as dates while as_times and cleaning
    read seconds only (every answer said 'Could not build time series'), and as_times read a
    machine id beside dates as 1 Jan of year 1 (D7-06's bug, back through the one rule)."""
    from agents.data_cleaning import detect_dates_aggressive
    from agents.ingestion_agent import infer_role
    from connectors.base import as_times
    secs = pd.Series([1_790_000_000, 1_790_003_600, 1_790_007_200] * 5)
    want = [str(t) for t in pd.to_datetime(secs, unit="s")]
    for s in (secs, secs * 1000):
        assert [str(t) for t in as_times(s)] == want
        assert [str(t) for t in detect_dates_aggressive(s)] == want
        assert infer_role(s, "timestamp")[0] == "date"
    text = pd.Series(["2026-01-05", "2026-01-06", "M01"])
    assert [str(t) for t in as_times(text)] == ["2026-01-05 00:00:00", "2026-01-06 00:00:00", "NaT"]
    assert [str(t) for t in as_times(pd.Series(["21-Jun-2026", "Jan"]))] == ["2026-06-21 00:00:00", "NaT"]
    rx = re.compile(r"\bto_datetime\(")
    for f in ("agents/cleaning_agent.py",):   # the per-series checks read the load's rule
        assert not [i for i, line in enumerate((ROOT / f).read_text().splitlines(), 1)
                    if rx.search(line) and not line.lstrip().startswith("#")], f


def test_no_reader_rebuilds_the_window_from_its_span():
    """5.7b-2 (C2, PR1-02): the window's start was rebuilt outside spell.py: the ledger's cohort
    starts by period and its moves' start, the story's year-earlier window, the targeted
    year-before and its asked re-cut. Each reader now names a Window field (first_day,
    moves_from, cohort_start, year_earlier, period); spell.py alone builds it. The eval code
    reads it too; the reference oracle and the generator are independent by design."""
    rx = re.compile(r"DateOffset\((?:months=(?:WINDOW_MONTHS|1[12])|years=1)|MonthEnd\(1[12]\)"
                    r"|relativedelta\(|Timedelta\(days=36[56]\)|replace\(year="
                    r"|lo \+ pd\.(?:Timedelta\(days=1\)|offsets\.Day\(1\))|max\(lo, known\)")
    evals = [p for p in sorted((ROOT / "evals").glob("*.py"))
             if p.name not in ("reference_kpis.py", "datagen.py")]
    rebuilt = _hits(rx.pattern, {"domain_pack/spell.py", "utils.py"}) + [   # utils: _year_back
        f"evals/{p.name}:{i}" for p in evals for i, line in enumerate(p.read_text().splitlines(), 1)
        if rx.search(line) and not line.lstrip().startswith("#")]
    assert rebuilt == [], rebuilt


def test_every_paging_loop_refuses_a_cursor_that_never_moves_on():
    """Retro 5.8c Part 6b (P58-75, D1-38): Part 2 made Shopify refuse a missing or repeated
    cursor; Stripe's list and the REST connector never did (copies to the row cap, read as data).
    A loop in connectors/ that can ask for another page checks its cursor through
    `base.cursor_problem`, in its own body.

    PR #40 review: the first guard read `while` loops only and counted a check in a nested loop
    for the outer one. A loop that can ask for more pages has no natural end (`while`, `async
    for`) or counts its asks (`for … in range(…)` / a literal tuple); a `for` over data already
    in hand isn't paging. The bounded loops that aren't paging are named, each with its reason."""
    unchecked = [f"{p.name}:{at}" for p in sorted((ROOT / "connectors").glob("*.py"))
                 for at in _unchecked_paging(p.read_text(), p.name)]
    assert unchecked == []


# ponytail: keyed by function, so a paging loop added later inside one of these is exempt too;
# key on the loop (its iterator's source) if a second loop ever lands in one
_NOT_PAGING = {   # (file, function): why its loop asks again without a cursor
    ("base.py", "capped_body"): "one response's body, chunk by chunk, capped by size",
    ("csv_connector.py", "_read_gated"): "waits for its own read through repeated cancels",
    ("csv_connector.py", "_watch"): "the request's own channel until its client leaves (1b-3c); "
                                    "cancelled when the read ends",
    ("csv_connector.py", "_host_lock"): "polls the host's read lock; another holder's read ends by "
                                        "its 120 s wall clock, a process's death drops it",
    ("imports.py", "fetch"): "one retry of a 5xx (for attempt in (1, 2))",
    ("imports.py", "_gql"): "throttle retries, THROTTLE_TRIES",
    ("link.py", "download"): "redirect hops, MAX_HOPS",
}


# the rule and its wrappers (1b-3d-3: REST's `_page_target` asks it in the reader's child)
_CURSOR_CHECKS = {"cursor_problem", "_cursor", "_arrive", "_page_target"}


def _unchecked_paging(src: str, name: str) -> list[str]:
    """`function:line` of each loop in `src` that can ask for another page and never asks
    `base.cursor_problem` (or a named wrapper in the same file that asks it) in its own body.
    Structure only: it sees the call, not what the loop does with the answer (round 4); that
    each loop refuses a repeated page is held by its behaviour test (test_import_stripe,
    test_import_shopify Resend over every loop, test_connectors_sources for REST)."""
    import ast
    loops = (ast.While, ast.For, ast.AsyncFor)

    def own(loop):   # the loop's own nodes: a nested loop is judged on its own
        out, stack = [], list(ast.iter_child_nodes(loop))
        while stack:
            n = stack.pop()
            out.append(n)
            if not isinstance(n, loops):
                stack.extend(ast.iter_child_nodes(n))
        return out

    def asks_again(loop):
        if isinstance(loop, ast.For):
            it = loop.iter
            if not ((isinstance(it, ast.Call) and getattr(it.func, "id", None) == "range")
                    or isinstance(it, (ast.Tuple, ast.List))):
                return False   # a for over data in hand
        return isinstance(loop, ast.AsyncFor) or any(isinstance(n, ast.Await) for n in own(loop))

    def calls(nodes, names):   # `partial(f, …)` calls f where the partial runs (a child read)
        return any(isinstance(n, ast.Call) and (getattr(n.func, "id", None) in names or (
            getattr(n.func, "id", None) == "partial" and n.args
            and getattr(n.args[0], "id", None) in names)) for n in nodes)

    tree = ast.parse(src)
    defs = {f.name: f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef,
                                                                 ast.AsyncFunctionDef))}
    # the rule and its named wrappers, an allow list (review round 3: counting every function
    # that reaches the rule let a loop that called any fetcher pass); a wrapper counts only where
    # it is defined and reaches the rule through the others
    checks = {"cursor_problem"}
    while grown := {n for n in _CURSOR_CHECKS & defs.keys() - checks
                    if calls(ast.walk(defs[n]), checks)}:
        checks |= grown
    return [f"{fname}:{loop.lineno}" for fname, f in defs.items()
            for loop in ast.walk(f) if isinstance(loop, loops) and asks_again(loop)
            and (name, fname) not in _NOT_PAGING and not calls(own(loop), checks)]


def test_the_paging_guard_sees_a_for_loop_and_a_nested_loops_check_is_its_own():
    """The guard's own holes (PR #40 review), planted: an outer loop whose only check is in an
    inner loop, a `for … in range(…)` that pages, and a `_cursor` that isn't the rule's wrapper,
    are all unchecked; Stripe's loop without its check is found in the real file."""
    src = (
        "async def nested(c):\n"
        "    while True:\n"
        "        page = await c.get()\n"
        "        while page.more:\n"
        "            if cursor_problem(seen, page.c):\n"
        "                raise X\n"
        "            page = await c.get()\n"
        "async def counted(c):\n"
        "    for _ in range(9):\n"
        "        page = await c.get(page.next)\n"
        "def _cursor(p, s):\n"
        "    return p['next']\n"
        "async def fake(c):\n"
        "    while True:\n"
        "        after = _cursor(await c.get(), set())\n"
        "async def data(c, rows):\n"
        "    for r in rows:\n"
        "        await c.put(r)\n"
        "async def _refunded(c):\n"   # a fetcher that pages properly inside...
        "    while True:\n"
        "        if cursor_problem(set(), (await c.get()).c):\n"
        "            raise X\n"
        "async def outer(c):\n"       # ...never checks the loop that calls it (review round 3)
        "    while True:\n"
        "        page = await c.get()\n"
        "        await _refunded(c)\n")
    assert _unchecked_paging(src, "x.py") == ["nested:2", "counted:9", "fake:14", "outer:24"]
    stripe = (ROOT / "connectors/imports.py").read_text()
    planted = stripe.replace("problem = cursor_problem(seen, need(data[-1], \"id\"))",
                             "problem = None")
    assert planted != stripe and [a for a in _unchecked_paging(planted, "imports.py")
                                  if a.startswith("_stripe_list:")]
