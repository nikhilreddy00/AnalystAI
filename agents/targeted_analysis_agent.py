"""
Phase A — Targeted analysis agent.

Deterministic pandas/scipy handlers, one per targeted question intent. No LLM,
no E2B — the questions are well-shaped enough that the right answer is a small
amount of clearly-correct code. Returns a compact TargetedResponse rendered as
a single chat card.

Routing: the graph's targeted_analysis_node calls run_targeted_analysis() instead
of analysis_agent + visualization_agent + insight_agent + quality_agent
when task.question_intent is anything other than OVERVIEW or DRILL_DOWN.
"""
from __future__ import annotations

import re
from typing import Callable
from uuid import uuid4

import numpy as np
import pandas as pd

from agents.utils import _bound
from memory.session_data import read_frame
from guardrails import SMALL_CELL
from agents.utils import cut_partial as _cut_partial
from agents.utils import (
    ranked,
    pct_change,
    LevelUnavailable,
    aggregate,
    column_hint,
    effective_agg,
    _local,
    current_window,
    filter_period,
    pandas_freq,
    period_window,
    pii_columns,
    partial_last_month,
    time_axis,
    weekly_cadence,
    year_earlier,
)
from connectors.base import as_times
from agents.visualization_agent import (
    VizContext,
    _format_value,
    _why,
    build_context,
    fence_histogram,
    finalize_charts,
    group_bars,
    oriented_scatter,
)
from scipy import stats

from guardrails import rankable
from domain_pack import (
    MOVES,
    TRANSFERS,
    WINDOW_MONTHS,
    kpi_roles,
    ledger_kpi,
    measure,
    Measured,
    MeasuredBy,
    spell_covered,
    spell_terms,
    has_spell,
    not_counted_yet,
    today_only,
    spell_as_of,
    spell_story,
    snapshot_role,
    window,
    window_words,
    runout_months,
    developing_note,
    mixes,
    roles_of,
    kpi_measures,
    average_entity,
    follow_up_complete,
    additive,
    entity_rows,
    layout_columns,
    rows_for,
    count_rows,
    computable,
    Unavailable,
    unavailable_words,
    zero_note,
    defaults_pack,
    describe_kpi,
    currency_note,
    main_currency,
    money_columns,
    money_kpi,
    named_kpis,
    pay_columns,
    pack_caveats,
    pack_for,
    row_kinds,
    window_span,
)
from orchestrator.state import (
    AnalysisSession,
    ChartConfig,
    ChartType,
    DataContract,
    QuestionIntent,
    TargetedParams,
    TargetedResponse,
)


# ── Public entry point ────────────────────────────────────────────────────────

def run_targeted_analysis(session: AnalysisSession) -> TargetedResponse:
    """Dispatch to the right handler based on session.task_plan.question_intent. A stale, cut or
    empty import table's words (P58-51) end every reply, an answer or a refusal (6b E1: a
    refusal out of the data's period never said the table was cut)."""
    response = _answer(session)
    if session.source_notes and response.answer_text:
        response.answer_text += " " + " ".join(session.source_notes)
    return response


def _answer(session: AnalysisSession) -> TargetedResponse:
    if session.task_plan is None or session.data_contract is None:
        return _unanswerable(
            QuestionIntent.OVERVIEW,
            "Missing task plan or data contract.",
            ["Re-upload your data and ask again."],
        )

    df_parquet = session.__dict__.get("_df_parquet")
    if df_parquet is None:
        return _unanswerable(
            session.task_plan.question_intent,
            "DataFrame not available in this session.",
            ["Re-upload your data and ask again."],
        )

    df = read_frame(df_parquet)
    intent = session.task_plan.question_intent
    params = session.task_plan.targeted_params
    contract = session.data_contract

    handler = _HANDLERS.get(intent)
    pack = pack_for(contract.domain)
    conventions = defaults_pack(contract)   # strong match: the domain's defaults apply
    if averaged := _never_summed(params, contract, df):
        params = params.model_copy(update={"aggregation": "mean"})
    params = _asked_agg(params, contract, session.task_plan.raw_query)
    ids = {c for r, c in contract.roles.items() if conventions and conventions.roles[r].kind == "id"}
    # a pack id (Shopify's order number in 'Name') names no one, whatever the header rule says
    named = {params.group_by, params.segment_column} & (pii_columns(contract) - ids) if params else set()
    if conventions and named:   # a sales report names no consumers ("top 10 customers by email")
        return _unanswerable(intent, f"{sorted(named)[0]} identifies people, so answers aren't "
                             "grouped by it", ["Ask by customer id, country or product instead"])
    # "top 5 lines": rows; a top_n naming a KPI with no group and no ranking word ("How much
    # have we incurred in total?") asks for the KPI (overall, or by its segment column)
    grouped = intent != QuestionIntent.TOP_N or bool(params and (params.group_by or (
        params.kpi and not _RANKING_RE.search(session.task_plan.raw_query or ""))))
    if params and conventions and intent in _KPI_INTENTS and not params.kpi and grouped and \
            (params.aggregation or "sum").lower() == "sum" and (kpi := _summed_kpi(pack, contract, params, df)):
        params = params.model_copy(update={"kpi": kpi})   # "sales by country": the pack's net sales
    if params and params.kpi and pack and not pack.kpi(params.kpi) and (
            params.kpi in pack.unsupported or params.kpi in pack.definitions):
        # a concept with no KPI (NIM, roll rate): its own words, never another column's figure
        name = pack.name_of(params.kpi)   # 'Net interest margin', never 'nim'
        roles = {r: c for r, c in contract.roles.items() if c in df.columns}
        story = [ln for ln in (spell_story(pack, df, roles) if has_spell(pack, roles) else [])
                 if ln.lower().startswith(tuple(w.lower() for w in pack.glossary.get(params.kpi, [])))]
        scoped = params.group_by or params.segment_column or params.segment_value \
            or params.period_start or params.period_end
        spans = window_span(pack, df, roles)   # PR7-03
        if story and params.kpi in pack.definitions and not scoped:   # the product computes it as one line (the
            # MRR bridge on monthly snapshots; audit 1: refused there)
            return TargetedResponse(intent=intent, answer_text=" ".join(story) + " "
                                    + pack.define(params.kpi, spans))
        why = (f"{name} needs {pack.unsupported[params.kpi]}." if params.kpi in pack.unsupported
               else f"This isn't one figure here. {pack.define(params.kpi, spans)}")
        return _unanswerable(intent, why, [pack.say("unsupported_alternatives", spans)])
    if params and params.kpi and pack and pack.kpi(params.kpi) and intent in _KPI_INTENTS and grouped:
        roles = {r: c for r, c in contract.roles.items() if c in df.columns}
        if not computable(pack, params.kpi, roles):   # named, but the data lacks what it needs
            return _unanswerable(intent, f"{pack.kpi(params.kpi).phrase} needs "
                                 f"{_missing(pack, params.kpi, roles)}, which this data does not have",
                                 ["Ask about a column the data has"])
        handler = handle_kpi   # "basket size by country": the pack's AOV, not a column's mean
    if handler is None:
        return _unanswerable(
            intent,
            f"Intent '{intent.value}' is not handled by the targeted pipeline.",
            ["Ask for an overview", "Rephrase as a top-N or comparison question"],
        )
    # Phase 5: every chart a user sees follows the visualization policy and its lint.
    ctx = build_context(df, session.task_plan, narrative=session.narrative,
                        contract=session.data_contract)
    extra = {"strata": session.task_plan.segments} if intent == QuestionIntent.AB_SIGNIFICANCE else {}
    full, period = df, ""
    # people employed in a period are not the rows dated in it: a spell KPI's period is its
    # window (handle_kpi passes it to compute_kpi), never a row cut
    spelled = handler is handle_kpi and bool(pack and pack.spell and spell_terms(pack, params.kpi))
    if params and (params.period_start or params.period_end) and not spelled:
        date = _date_of(contract, params, df)
        df, period, why = filter_period(df, date, params.period_start, params.period_end,
                                        _span_of(contract, df, date))
        if why:
            return _unanswerable(intent, why, ["Ask about a period the data covers",
                                               "Ask without a period (the whole data)"])
    if handler is handle_kpi:
        extra = {"full": full, "intent": intent}
    metric = params.metric_column or (params.target_columns[:1] or [None])[0] if params else None
    if intent == QuestionIntent.OUTLIER_SCAN and params and \
            _one_series_measure(conventions, contract, params, metric, df):
        # one series' process reading: its outliers are the days beyond its control limits
        handler, params = handle_time_series, params.model_copy(update={"metric_column": metric})
    response = handler(df, params, contract, ctx=ctx, **extra)
    if handler is handle_kpi and response.answer_text and not response.unanswerable_reason:
        response.answer_text += _also_named(full, params, contract, pack, session.task_plan.raw_query)
    if period and handler is not handle_kpi:
        response.answer_text += f" Period: {period}."
    if averaged and response.answer_text and not response.unanswerable_reason:
        response.answer_text += f" {params.metric_column} is a measured level: averaged, never summed."
    response.chart_configs = finalize_charts(response.chart_configs, ctx)
    return response


# ── Helpers ──────────────────────────────────────────────────────────────────

def _also_named(df: pd.DataFrame, params: TargetedParams, contract: DataContract, pack, question: str) -> str:
    """The other KPIs the question names ('What is our MRR and how many paying customers?'),
    each overall, in its own words: an answer gives every figure asked for (Domain 6 E2E gate:
    one of two was given). domain_pack.named_kpis decides which, as intake does. A named value
    ('OEE and MTBF for M08') is that value's rows, as the answer's own KPI is (mutation gate)."""
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    out, cut, whole = [], (), df   # beside the whole data a small protected group stays hidden
    if named := _named_group(df, params):
        df, cut = df[df[params.segment_column].astype(str) == named], (params.segment_column,)
    group = params.group_by or params.segment_column
    if group and additive(pack, params.kpi) and _TOTAL_WORDS.search(question or "") and \
            isinstance(v := measure(df, roles, pack, params.kpi, full=whole, cut=cut), Measured):   # 'total billings, by type'
        k = pack.kpi(params.kpi)
        currency = main_currency(df, roles).code
        kind = {"money": "currency", "percent": "percent", "count": "count"}.get(k.unit, "number")
        when = window_words(pack, df, roles, params.kpi)   # billings: its invoice dates (PR1-02)
        out.append(f"{k.label} in total{f' ({when})' if when else ''}: "
                   f"{k.written(_format_value(v.value, kind, currency if kind == 'currency' else None))}.")
    for name in named_kpis(pack, contract, question or ""):
        if name == params.kpi or not computable(pack, name, roles):
            continue
        k = pack.kpi(name)
        v = measure(df, roles, pack, name, full=whole, cut=cut)
        if isinstance(v, Unavailable):   # asked for: said why, never left out (C5)
            out.append(f"{k.label}: unavailable, {unavailable_words(v, pack, k)}.")
            continue
        v = v.value
        currency = main_currency(df, roles).code
        kind = {"money": "currency", "percent": "percent", "count": "count"}.get(k.unit, "number")
        when = window_words(pack, df, roles, name)
        out.append(f"{k.label}{f' ({when})' if when else ''}: "
                   f"{k.written(_format_value(v, kind, currency if kind == 'currency' else None))}.")
    return (" Also asked: " + " ".join(out)) if out else ""


_TOTAL_WORDS = re.compile(r"\b(?:total|sum|summed|combined|altogether|overall amount|payroll|"
                          r"bed[- ]?days|how much)\b", re.I)


_AVERAGE_WORDS = re.compile(r"\b(?:average|avg|mean|typical|per (?:order|line|row|customer|"
                            r"transaction|unit|item))\b", re.I)
_MEANING = re.compile(r"\b(?:do|does|did) (?:that|this|it|you|they|these) mean\b|\bmean(?:s)? that\b|"
                      r"\bi mean\b|\bwhat i mean\b", re.I)   # "what does that mean", "I mean": no average


def _never_summed(params: TargetedParams | None, contract: DataContract, df: pd.DataFrame) -> bool:
    """A sum asked of a pack's number role (a temperature, a rating, an interest rate: Role.kind
    'number', additive False) is its mean, even when the question says "total" (review
    2026-11-17, T18: 'Line B leads at 468,696.77'); a 0/1 flag's sum is a count and stays."""
    pack = defaults_pack(contract)
    col = params.metric_column if params else None
    role = next((r for r, c in contract.roles.items() if c == col), None)
    spec = pack.roles[role] if pack and role else None
    if not (spec and spec.kind == "number" and not spec.additive and col in df.columns
            and (params.aggregation or "").lower() == "sum"):
        return False
    return not pd.to_numeric(df[col], errors="coerce").dropna().isin([0, 1]).all()


def _asked_agg(params: TargetedParams | None, contract: DataContract, question: str):
    """Intake fills top-N's aggregation with "sum" by default, which would rank lines by their
    number of temperature readings: for a column the layer averages, a "sum" the question
    never asked for ("total payroll" does) is left to the layer. Phase 5.7: intake fills a
    comparison's with "mean", but sales by region is a total to a retail analyst; a domain
    pack's money or count role is summed unless the question asks for an average."""
    if params is None or not params.metric_column:
        return params
    pack = defaults_pack(contract)
    role = next((r for r, c in contract.roles.items() if c == params.metric_column), None)
    spec = pack.roles[role] if pack and role else None
    asked = (params.aggregation or "mean").lower()
    if spec and spec.kind in ("money", "count") and spec.additive and spec.level == "row" \
            and asked == "mean" and not _AVERAGE_WORDS.search(_MEANING.sub(" ", question or "")):
        return params.model_copy(update={"aggregation": "sum"})
    if spec and not spec.additive and asked == "sum" and not _TOTAL_WORDS.search(question or ""):
        return params.model_copy(update={"aggregation": "mean"})   # a unit price is never summed
    if (params.aggregation or "").lower() != "sum":
        return params
    hint = column_hint(contract, params.metric_column)
    if hint is None or hint.aggregation != "mean" or _TOTAL_WORDS.search(question or ""):
        return params
    return params.model_copy(update={"aggregation": None})


def _by_pay(intent: QuestionIntent, group, contract, df, instead: str) -> TargetedResponse | None:
    """THE refusal of a group by pay values (domain_pack.pay_columns): each value is one
    person's pay. KPI and column answers say the same reason. The detected domain's pack, at
    any confidence: a privacy rule (protected_groups' own reading), never a default."""
    pack = pack_for(contract.domain)
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    if pack and group in pay_columns(pack, roles):
        return _unanswerable(intent, f"{group} is pay: grouping by its values would show "
                             "individual people's pay", [instead])
    return None


def _unanswerable(intent: QuestionIntent, reason: str, suggestions: list[str]) -> TargetedResponse:
    return TargetedResponse(
        intent=intent,
        answer_text=f"I couldn't answer this — {reason}",
        unanswerable_reason=reason,
        suggestions=suggestions,
    )


def _chart(chart_type: ChartType, title: str, data: list[dict], x_key: str, y_keys: list[str],
           x_label: str | None = None, y_label: str | None = None, source: str = "targeted") -> ChartConfig:
    return ChartConfig(
        id=str(uuid4()),
        chart_type=chart_type,
        title=title,
        data=data,
        x_key=x_key,
        y_keys=y_keys,
        colors=[],  # let the frontend palette (B1) decide
        x_label=x_label,
        y_label=y_label,
        source_finding=source,
    )


def _numeric_cols(df: pd.DataFrame, contract: DataContract) -> list[str]:
    return [c for c in contract.metric_columns if c in df.columns and pd.api.types.is_numeric_dtype(df[c])]


def _metric(named: str | None, contract: DataContract) -> str | None:
    """The number a question is about: the one it names, or the only one there is. Several and
    none named: None, and the answer asks which (plan v2 R3: never the first column's guess,
    which read a loan's original amount for "the balance")."""
    return named or (contract.metric_columns[0] if len(contract.metric_columns) == 1 else None)


def _no_metric(contract: DataContract) -> str:
    cols = contract.metric_columns
    if not cols:
        return "No numeric column to use."
    pick = ", ".join(cols[:-1][:4]) + (f" or {cols[-1]}" if len(cols) > 1 else cols[-1])
    return f"Which number should I use: {pick}?"


def _suggest_metric_questions(contract: DataContract) -> list[str]:
    return [f"Show the distribution of {c}" for c in contract.metric_columns[:2]]


# ── Per-intent handlers ──────────────────────────────────────────────────────

def handle_correlation(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                       ctx: VizContext | None = None) -> TargetedResponse:
    requested = [c for c in params.target_columns if c in df.columns]
    cols = [c for c in (requested or _numeric_cols(df, contract))
            if pd.api.types.is_numeric_dtype(df[c])]
    if len(cols) < 2:
        return _unanswerable(
            QuestionIntent.CORRELATION,
            "Need at least 2 numeric columns to compute correlation.",
            _suggest_metric_questions(contract) or ["Upload data with more than one numeric column"],
        )

    corr = entity_rows(df, contract)[cols].corr(numeric_only=True).round(3)   # an account once
    table_columns = ["variable", *cols]
    table_data = [{"variable": c, **{k: float(v) for k, v in corr.loc[c].items()}} for c in cols]

    pairs: list[tuple[str, str, float]] = []
    for i, ci in enumerate(cols):
        for cj in cols[i + 1:]:
            val = corr.loc[ci, cj]
            if pd.notna(val):
                pairs.append((ci, cj, float(val)))
    pairs.sort(key=lambda p: abs(p[2]), reverse=True)

    if not pairs:
        return _unanswerable(
            QuestionIntent.CORRELATION,
            "All pairwise correlations were undefined (likely constant or all-NaN columns).",
            ["Try a different set of columns", "Show distribution of one column instead"],
        )

    strongest = pairs[0]
    sign = "positively" if strongest[2] > 0 else "negatively"
    answer = (
        f"Strongest correlation: {strongest[0]} and {strongest[1]} are {sign} "
        f"correlated (r={strongest[2]:.2f}). Showing top {min(10, len(pairs))} pairs."
    )

    # The pair asked about (else the strongest) as a scatter: a bar of r values hides the data.
    ctx = ctx or build_context(df, contract=contract)
    a, b = (requested[0], requested[1]) if len(requested) == 2 else strongest[:2]
    chart = oriented_scatter(df, a, b, ctx)
    if chart and chart.rationale:
        r = chart.rationale
        _why(chart, ctx, "targeted:correlation→scatter", f"A relationship between two measures is "
             f"a scatter; {r.reason}. All pairwise r values are in the table.", r.x, r.y, "none",
             r.n_rows, code=r.code)
    return TargetedResponse(
        intent=QuestionIntent.CORRELATION,
        answer_text=answer,
        chart_configs=[chart] if chart else [],
        table_data=table_data,
        table_columns=table_columns,
    )


def handle_distribution(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                        ctx: VizContext | None = None) -> TargetedResponse:
    col = _metric((params.target_columns[0] if params.target_columns else None) or params.metric_column,
                  contract)
    if not col or col not in df.columns:
        return _unanswerable(
            QuestionIntent.DISTRIBUTION,
            f"Column '{col}' not found." if col else _no_metric(contract),
            _suggest_metric_questions(contract) or ["Specify a column to plot"],
        )

    # the rows its tiles count (class 1); a category's value counts: the counted records (D7-19)
    rows, left = rows_for(df, contract, col) if pd.api.types.is_numeric_dtype(df[col]) \
        else count_rows(df, contract, col, None)
    series = rows[col].dropna()
    if series.empty:
        return _unanswerable(
            QuestionIntent.DISTRIBUTION,
            f"Column '{col}' has no non-null values.",
            ["Try a different column", "Run a missing-data scan"],
        )

    if pd.api.types.is_numeric_dtype(series):
        counts, edges = np.histogram(series, bins=20)
        chart_data = [
            {"bin": f"{edges[i]:.2f}", "count": int(counts[i])} for i in range(len(counts))
        ]
        chart = _chart(
            ChartType.HISTOGRAM, f"Distribution of {col}", chart_data,
            x_key="bin", y_keys=["count"], x_label=col, y_label="Count", source="distribution",
        )
        _why(chart, ctx, "targeted:distribution→histogram", f"How {col} is distributed, in 20 "
             "equal-width bins.", col, "count", "count", len(series),
             code=f"np.histogram(df[{col!r}].dropna(), bins=20)")
        answer = (
            f"{col}: mean={series.mean():.2f}, median={series.median():.2f}, "
            f"std={series.std():.2f}, range=[{series.min():.2f}, {series.max():.2f}]."
        )
    else:
        vc = series.astype(str).value_counts().head(20)
        chart_data = [{"value": str(k), "count": int(v)} for k, v in vc.items()]
        chart = _chart(
            ChartType.BAR, f"Value counts: {col}", chart_data,
            x_key="value", y_keys=["count"], x_label=col, y_label="Count", source="distribution",
        )
        _why(chart, ctx, "targeted:distribution→bars", f"{col} is categorical, so its "
             "distribution is the number of rows per value (top 20).", col, "count", "count",
             len(series), code=f"df[{col!r}].value_counts().head(20)")
        answer = (
            f"{col}: {series.nunique()} unique values; top = '{vc.index[0]}' "
            f"({int(vc.iloc[0])} rows, {vc.iloc[0] / len(series) * 100:.1f}%)." + (f" {left}" if left else "")
        )

    pack = defaults_pack(contract)
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    if pack and has_spell(pack, roles):   # a distribution reads every row (C0 Q11): said, so a
        # roster's salary spread is never read as current staff's (the KPI tiles are)
        answer += " Read over every row: current and former, ended spells included."
    return TargetedResponse(intent=QuestionIntent.DISTRIBUTION, answer_text=answer, chart_configs=[chart])


def handle_top_n(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                 ctx: VizContext | None = None) -> TargetedResponse:
    metric = _metric(params.metric_column, contract)
    group = params.group_by
    if not metric or metric not in df.columns:
        return _unanswerable(
            QuestionIntent.TOP_N,
            f"Metric column '{metric}' not found." if metric else _no_metric(contract),
            [f"Top 10 by {c}" for c in contract.metric_columns[:2]] or ["Specify a numeric column to rank"],
        )
    if not group or group not in df.columns:
        candidates = [c.name for c in contract.columns if not c.is_metric and not c.is_date][:2]
        return _unanswerable(
            QuestionIntent.TOP_N,
            f"Group-by column '{group}' not found." if group else "No grouping column specified.",
            [f"Top 10 {c} by {metric}" for c in candidates] or ["Specify a grouping column"],
        )

    n = params.n or 10
    asked = (params.aggregation or "").lower() or None
    valid_aggs = {"sum", "mean", "median", "count", "min", "max"}
    asked = asked if asked in valid_aggs else None
    agg = effective_agg(contract, metric, asked) or "sum"   # a balance is its current total
    asc = (params.order or "desc").lower() == "asc"
    if refused := _by_pay(QuestionIntent.TOP_N, group, contract, df, f"{metric} by a group"):
        return refused
    # a count reads the counted records (count_rows: a subscription once, P58-46); money its rows
    df, kept = count_rows(df, contract, group, None) if agg == "count" else rows_for(df, contract, metric)

    try:
        agged = aggregate(df, [group], metric, agg, contract)
        grouped = ranked(agged, ascending=asc).head(n)
    except Exception as exc:
        return _unanswerable(
            QuestionIntent.TOP_N,
            f"Aggregation failed ({_why_failed(exc)})",
            ["Try a different aggregation (sum/mean/count)", "Pick a different grouping column"],
        )
    if grouped.empty:   # every row left out: said as what they are (paid e2e-105)
        return _unanswerable(QuestionIntent.TOP_N, f"no rows to count. {kept}" if kept and df.empty
                             else f"no rows have both {group} and {metric}",
                             [f"Distribution of {metric}", "Pick a different grouping column"])

    chart_data = [{group: str(k), metric: float(v)} for k, v in grouped.items()]
    direction = "Bottom" if asc else "Top"
    lead = f"{grouped.index[0]} = {_num(grouped.iloc[0])}"
    if agg == "count":   # a count reads as one: whole, with what it counts (paid e2e-105, user)
        lead = f"{grouped.index[0]} with {_num(grouped.iloc[0], agg)} {_counted_noun(contract, df, kept)}"
    answer = (
        f"{direction} {len(grouped)} {group} by {_of(agg, metric, False)}. Leader: {lead}."
    ) + (f" {kept}" if kept else "") + hidden_note(agged.attrs.get("hidden", []),
                                                   _is_protected_column(contract, group))
    chart = _chart(
        ChartType.HORIZONTAL_BAR, f"{direction} {len(grouped)} {group} by {_of(agg, metric, False)}",
        chart_data, x_key=group, y_keys=[metric], x_label=group, y_label=_with_unit(_of(agg, metric, False), metric, contract),
        source="top_n",
    )
    _why(chart, ctx, "targeted:top_n→ranked bars", f"Ranks {group} by {_agg_name(agg)} {metric}, "
         f"{'lowest' if asc else 'highest'} first.", group, metric, agg,
         int(df[[group, metric]].dropna().shape[0]),
         code=_code(f"df.groupby({group!r})[{metric!r}]", agg, metric, contract)
         + f".sort_index(kind='stable').sort_values(ascending={asc}, kind='stable').head({n})")
    return TargetedResponse(intent=QuestionIntent.TOP_N, answer_text=answer, chart_configs=[chart])


def _counted_noun(contract, df: pd.DataFrame, kept: str) -> str:
    """What a count counted: its records when count_rows counted each once ('subscriptions',
    'orders', 'claims'), else rows."""
    pack = defaults_pack(contract)
    record = pack.record_key({r: c for r, c in contract.roles.items() if c in df.columns}) \
        if pack and "Counted once per" in kept else None
    return f"{record.removesuffix('_id')}s" if record else "rows"


def hidden_note(hidden: list, protected: bool) -> str:
    """THE sentence for the groups the small-cell rule hid (KPI and column answers alike): a
    protected group's name only as a count; an ordinary one named, with its complement."""
    if not hidden:
        return ""
    if protected:
        return f" {len(hidden)} group{'s' * (len(hidden) != 1)} not shown (fewer than {SMALL_CELL} people)."
    if len(hidden) > 1:
        return (f" Not shown: {', '.join(map(str, hidden[:5]))} (a group of fewer than {SMALL_CELL} "
                "people, and with one hidden, the next smallest, so it can't be worked back from the total).")
    return f" Not shown: {hidden[0]} (fewer than {SMALL_CELL} people: a figure for so few can identify them)."


def _is_protected_column(contract, column: str) -> bool:
    pack = pack_for(contract.domain) if contract is not None else None
    return bool(pack) and any(contract.roles.get(r) == column for r in pack.protected_roles)


def _why_failed(exc: Exception) -> str:
    """What failed, for the answer: our own message for a level that can't be totalled, else the
    exception's type only (pandas quotes cell values)."""
    return str(exc) if isinstance(exc, LevelUnavailable) else type(exc).__name__


def _num(v: float, agg: str | None = None) -> str:
    """THE answer's number: a count whole (paid e2e-105, user: a count reads as a count, in every
    answer: re-plan 4); else 2 decimals, 4 under 1 (a rate of 0.0743 isn't 0.07)."""
    if agg == "count":
        return f"{round(v):,}"
    return f"{v:,.4f}" if abs(v) < 1 else f"{v:,.2f}"


def _with_unit(label: str, metric: str, contract) -> str:
    unit = next((c.unit for c in (contract.columns if contract else []) if c.name == metric and c.unit),
                None)
    return f"{label} ({unit})" if unit else label


def _code(base: str, agg: str, metric: str, contract, over: str | None = None) -> str:
    """The pandas that reproduces the number. A level: over time, each entity's snapshot per
    period then summed; by group, each entity's latest snapshot in the newest period, summed."""
    hint = column_hint(contract, metric)
    if agg in ("last", "first") and hint:
        by = hint.aggregation_by
        if over:   # base = the period grouper
            return (f"df.sort_values({hint.aggregation_time!r}).groupby([{over}, *{by!r}])"
                    f"[{metric!r}].{agg}().groupby(level=0).sum()")
        return (f"# each {', '.join(by)}'s latest snapshot (newest period), then summed\n"
                f"latest_rows(df, {metric!r}){base[2:]}.sum()")
    return f"{base}.{agg}()"


def _agg_name(agg: str, over_time: bool = False) -> str:
    """How an aggregation reads in an answer. A level's 'last' over time is each period's end
    total; by group it is the latest total (each entity's latest snapshot)."""
    if agg == "last":
        return "period-end total" if over_time else "latest total"
    return "period-start total" if agg == "first" else agg


def _of(agg: str, metric: str, over_time: bool = False) -> str:
    """'sum(revenue)', or for a level 'latest total of balance' (the old form kept for the rest)."""
    if agg in ("last", "first"):
        return f"{_agg_name(agg, over_time)} of {metric}"
    return f"{agg}({metric})"


def _named_group(df: pd.DataFrame, params: TargetedParams) -> str | None:
    """The group the user named ("segment B"), if it is a real value of the segment column."""
    col, val = params.segment_column, params.segment_value
    if not col or val is None or col not in df.columns:
        return None
    values = {str(v) for v in df[col].dropna().unique()}
    if str(val) in values:
        return str(val)
    lower = {v.lower(): v for v in values}
    return lower.get(str(val).lower())


def handle_time_series(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                       ctx: VizContext | None = None) -> TargetedResponse:
    metric = _metric(params.metric_column, contract)
    date = params.date_column or time_axis(contract, metric, df)
    if not metric or metric not in df.columns:
        return _unanswerable(
            QuestionIntent.TIME_SERIES,
            f"Metric column '{metric}' not found." if metric else _no_metric(contract),
            _suggest_metric_questions(contract),
        )
    if not date or date not in df.columns:
        return _unanswerable(
            QuestionIntent.TIME_SERIES,
            "No date column available to plot against.",
            [f"Show distribution of {metric}", f"Top 10 by {metric}"],
        )

    asked = (params.aggregation or "").lower() or None
    asked = asked if asked in {"sum", "mean", "median", "count", "min", "max"} else None
    agg = effective_agg(contract, metric, asked) or "sum"   # "balance at month end": each account's last
    conventions = defaults_pack(contract)   # a domain's conventions only on a strong match
    spc = _one_series_measure(conventions, contract, params, metric, df)
    agg = "mean" if spc else agg   # an individuals chart reads each day's mean reading
    freq = (params.frequency or ("D" if spc else _default_freq(df[date], agg) if conventions
                                 else "M")).upper()
    if freq not in {"D", "W", "M", "Q", "Y"}:
        freq = "M"
    if agg in ("last", "first") and freq == "D":
        freq = "W"   # staggered snapshots: a day holds only some accounts, a week each once

    group = _named_group(df, params)
    if group is not None:
        df = df[df[params.segment_column].astype(str) == group]
    try:
        hint = column_hint(contract, metric)
        extra = [c for c in ([*hint.aggregation_by, hint.aggregation_time] if hint else [])
                 if c and c in df.columns and c not in (date, metric)]
        avg_week = ""
        rows, kept = count_rows(df, contract, date, None) if agg == "count" \
            else rows_for(df, contract, metric)   # a count: its records (P58-46); money: its rows
        s = rows[[date, metric, *extra]].copy()
        s[date] = _local(as_times(s[date]))
        s = s.dropna(subset=[date, metric])
        if s.empty:
            raise ValueError("no valid (date, metric) rows after coercion")
        rule = _week_anchor(s[date], contract) if freq == "W" and conventions else pandas_freq(freq)
        if agg in ("last", "first"):
            series = aggregate(s, [pd.Grouper(key=date, freq=rule)], metric, agg,
                               contract, over_time=True).dropna()
        else:
            series = s.set_index(date)[metric].resample(rule).agg(agg).dropna()
            if conventions and freq == "M" and agg == "sum" and weekly_cadence(s[date]):
                # weekly flows asked by month: each month is its average week (4 or 5 weeks)
                weeks = s[date].groupby(s[date].dt.to_period("M")).nunique()
                series = series / weeks.reindex(series.index.to_period("M")).to_numpy()
                avg_week = " (average week)"
    except Exception as exc:
        return _unanswerable(
            QuestionIntent.TIME_SERIES,
            f"Could not build time series ({_why_failed(exc)})",
            [f"Top 10 by {metric}", f"Distribution of {metric}"],
        )

    if series.empty:
        return _unanswerable(
            QuestionIntent.TIME_SERIES,
            "Resampled series was empty.",
            ["Try a coarser frequency (Q or Y)", "Pick a different metric"],
        )

    partial = ""
    if conventions and freq in ("W", "M", "Q", "Y"):   # a domain's rule: either end, any bucket
        series, partial = _cut_partial(series, s[date], freq, rule if freq == "W" else None,
                                       runout_months(contract))
        partial += developing_note(contract, s, roles_of(contract, metric))
        if series.empty:
            return _unanswerable(QuestionIntent.TIME_SERIES, partial.strip(),
                                 ["Ask for a finer period (week or day)", "Ask for the total"])
    elif freq == "M" and len(series) >= 3 and partial_last_month(s[date]):
        partial = (f" {series.index[-1]:%b %Y} is left out: the data ends {s[date].max():%d %b %Y}, "
                   "so that month is incomplete.")
        series = series.iloc[:-1]
    chart_data = [{"period": idx.strftime("%Y-%m-%d"), metric: float(v)} for idx, v in series.items()]
    first, last = series.iloc[0], series.iloc[-1]
    pct = pct_change(last, first)
    direction = "up" if last > first else ("down" if last < first else "flat")
    scope = f" for {params.segment_column} {group}" if group is not None else ""
    # a process reading (°C) has no true zero: its change is in its own units, never a percent
    size = f" by {_num(abs(last - first))} ({_num(first)} → {_num(last)})" if spc else \
        f" {abs(pct):.1f}%" if pct is not None else f" ({_num(first, agg)} → {_num(last, agg)})"
    answer = (
        f"{metric}{avg_week}{scope} trended {direction}{size} from {series.index[0].date()} to "
        f"{series.index[-1].date()} (freq={freq}, agg={_agg_name(agg, True)})."
    ) if len(series) > 1 else (   # partial ends cut: one complete period is no trend
        f"{metric}{avg_week}{scope} in {_period_name(series.index[-1], freq)} (freq={freq}, agg={_agg_name(agg, True)}): "
        f"{_num(series.iloc[-1], agg)}; there is no earlier complete period to compare with.")
    if avg_week:
        answer += " Weekly data: each month is its average week (months have 4 or 5 week-endings)."
    answer += f" {kept}" if kept else ""
    if len(series) >= 2 and series.iloc[-2]:
        # "How did X change last month?" asks about the latest step, not the whole range.
        step = pct_change(series.iloc[-1], series.iloc[-2])
        answer += (f" Latest period ({series.index[-1].date()}) vs the one before: "
                   + (f"{series.iloc[-1] - series.iloc[-2]:+,.2f} " if spc else
                      f"{step:+.1f}% " if step is not None else "")
                   + f"({_num(series.iloc[-2], agg)} → {_num(series.iloc[-1], agg)}).")
    answer += partial
    chart = _chart(
        ChartType.LINE, f"{_of(agg, metric, True)}{avg_week} over time", chart_data,
        x_key="period", y_keys=[metric], x_label="Period",
        y_label=_with_unit(_of(agg, metric, True), metric, contract) + avg_week,
        source="time_series",
    )
    if spc and freq == "D":   # one series' continuous measure: its control chart (Domain 7, F8)
        limits = control_limits(series)
        if isinstance(limits, str):
            answer += f" No control limits: {limits}."
        else:
            cl, ucl, lcl = limits
            chart.reference_lines = [{"value": round(v, 4), "label": k, "axis": "y"}
                                     for k, v in (("UCL", ucl), ("CL", cl), ("LCL", lcl))]
            after = series[(series.index >= _baseline_end(series)) & ~_stuck_days(series)]
            above, below = after[after > ucl], after[after < lcl]
            answer += (f" Control limits (an individuals chart of daily means; centre and limits "
                       f"from the first {BASELINE_DAYS} days, x̄ ± 3·MR̄/1.128): CL {_num(cl)}, "
                       f"UCL {_num(ucl)}, LCL {_num(lcl)}; after them {len(above)} days above the "
                       f"upper limit" + (f" (first {above.index[0].date()})" if len(above) else "")
                       + f" and {len(below)} below the lower one. These are control limits from the "
                       "process itself, not specification limits; readings close in time are alike, "
                       "so points outside come more often than 3 sigma suggests.")
        # what the chart can't show: a stuck instrument reads as a steady process, a silent
        # day is no point (the moving range spans it)
        same = series[_stuck_days(series)]
        if len(same):
            answer += (f" {len(same)} days are part of a run of one identical daily mean (first "
                       f"{same.index[0].date()}): a stuck instrument? Never counted beyond the limits.")
        missing = len(pd.date_range(series.index.min(), series.index.max(), freq="D")) - len(series)
        if missing:
            answer += f" {missing} day{'s' if missing != 1 else ''} without readings."
    code = _code(f"df.set_index(pd.to_datetime(df[{date!r}]))[{metric!r}].resample({freq!r})",
                 agg, metric, contract, over=f"pd.Grouper(key={date!r}, freq={freq!r})")
    if kept:
        code = f"# rows: {kept}\n" + code
    if avg_week:
        code += (f"\n# each month ÷ its week-endings: "
                 f"/ df.groupby(pd.to_datetime(df[{date!r}]).dt.to_period('M'))[{date!r}].nunique()")
    _why(chart, ctx, "targeted:time_series→line", f"{metric} over time, {agg} per period "
         f"({freq}){scope}{'; each month is its average week' if avg_week else ''}. {kept}".strip(), date, metric,
         agg, len(s), code=code)
    return TargetedResponse(intent=QuestionIntent.TIME_SERIES, answer_text=answer, chart_configs=[chart])


BASELINE_DAYS = 30   # phase I: the days the centre and limits are estimated on


def _baseline_end(series: pd.Series) -> pd.Timestamp:
    return series.index[0] + pd.Timedelta(days=BASELINE_DAYS)


def _one_series_measure(pack, contract: DataContract, params: TargetedParams, metric: str,
                        df: pd.DataFrame) -> bool:
    """A continuous measure (the pack's stuck_hours roles) of ONE named series (its series_key):
    a process reading over time, read on a control chart."""
    if pack is None or not pack.series_key or _named_group(df, params) is None:
        return False
    return params.segment_column == contract.roles.get(pack.series_key) and metric in {
        contract.roles.get(r) for r in pack.stuck_hours}


def _stuck_days(series: pd.Series) -> pd.Series:
    """The days in a run of one identical daily mean, its first day included (review
    2026-11-17: S03's stuck run, 68.40 from 20 Sep, was 3 of its 4 days below the lower limit)."""
    return series.diff().eq(0) | series.diff(-1).eq(0)


def control_limits(series: pd.Series) -> tuple[float, float, float] | str:
    """(CL, UCL, LCL) of an individuals chart on its first BASELINE_DAYS calendar days: x̄ ±
    3·MR̄/d2, d2 = 1.128 for moving ranges of 2 (NIST/SEMATECH 6.3.2); else why there are none.
    A day repeating the day before's mean (a stuck instrument) is no process point: left out."""
    raw = series[series.index < _baseline_end(series)]
    if len(raw) < 20:
        return f"only {len(raw)} days to estimate them from (20 at least)"
    if float(raw.diff().abs().mean()) == 0:
        return "no variation from day to day in the first days (a stuck instrument?)"
    base = raw[~raw.diff().eq(0)]
    if len(base) < 20:
        return (f"only {len(base)} of the first days differ from the day before (20 at least; "
                "a stuck instrument?)")
    mr = float(base.diff().abs().mean())
    cl = float(base.mean())
    return cl, cl + 3 * mr / 1.128, cl - 3 * mr / 1.128


def _lead_and_last(order: pd.Series, agg: str | None = None) -> str:
    """The highest and the lowest group of a ranking, saying so when groups tie; of 5 groups or
    fewer, the ones between too ("each line?", e2e-86). The pooled small-groups bucket is never
    named (guardrails.rankable). Each number as _num says one of `agg`."""
    order = order[[rankable(k) for k in order.index]] if any(rankable(k) for k in order.index) else order

    def names(at) -> str:
        tied = [f"'{g}'" for g in order.index[order == at]]
        return tied[0] if len(tied) == 1 else (
            f"{', '.join(tied[:-1])} and {tied[-1]}" if len(tied) <= 3
            else f"{', '.join(tied[:2])} and {len(tied) - 2} more")
    top, low = order.iloc[0], order.iloc[-1]
    if top == low:
        return f"all {len(order)} groups are at {_num(top, agg)}"
    lead = names(top)
    lead += f" tie at {_num(top, agg)}" if (order == top).sum() > 1 else f" leads at {_num(top, agg)}"
    if len(order) <= 5:
        lead += "".join(f"; '{g}' at {_num(v, agg)}" for g, v in order.items() if top != v != low)
    return f"{lead}; {names(low)} is lowest at {_num(low, agg)}" if (order == low).sum() == 1 else \
        f"{lead}; {names(low)} are lowest at {_num(low, agg)}"


def handle_segment_compare(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                           ctx: VizContext | None = None) -> TargetedResponse:
    metric = _metric(params.metric_column, contract)
    segment = params.segment_column
    if not metric or metric not in df.columns:
        return _unanswerable(
            QuestionIntent.SEGMENT_COMPARE,
            f"Metric column '{metric}' not found." if metric else _no_metric(contract),
            _suggest_metric_questions(contract),
        )
    if not segment or segment not in df.columns:
        candidates = [c.name for c in contract.columns if not c.is_metric and not c.is_date][:2]
        return _unanswerable(
            QuestionIntent.SEGMENT_COMPARE,
            f"Segment column '{segment}' not found." if segment else "No segment column specified.",
            [f"Compare {metric} across {c}" for c in candidates],
        )

    asked = (params.aggregation or "").lower() or None
    asked = asked if asked in {"sum", "mean", "median", "count", "min", "max"} else None
    agg = effective_agg(contract, metric, asked) or "mean"
    if refused := _by_pay(QuestionIntent.SEGMENT_COMPARE, segment, contract, df, f"{metric} by a group"):
        return refused
    # a count reads the counted records (count_rows: a subscription once, P58-46); money its rows
    df, kept = count_rows(df, contract, segment, None) if agg == "count" else rows_for(df, contract, metric)

    try:
        full = aggregate(df, [segment], metric, agg, contract)
        grouped = ranked(full).head(20)
    except Exception as exc:
        return _unanswerable(
            QuestionIntent.SEGMENT_COMPARE,
            f"Aggregation failed ({_why_failed(exc)})",
            ["Try a different aggregation", "Pick a different segment"],
        )
    if grouped.empty:   # every row left out: said as what they are (paid e2e-105)
        return _unanswerable(QuestionIntent.SEGMENT_COMPARE, f"no rows to count. {kept}"
                             if kept and df.empty else f"no rows have both {segment} and {metric}",
                             [f"Distribution of {metric}", "Pick a different segment"])

    order = ranked(full)
    per = average_entity(contract, metric) if agg == "mean" else None   # an average per claim
    what = f"Average {metric} per {per}" if per else _of(agg, metric, False)
    answer = f"{what} by {segment}: {_lead_and_last(order, agg)}." + (f" {kept}" if kept else "") + (
        f" Per {per}: each group's total ÷ its distinct {per} with a value." if per else "") + \
        hidden_note(full.attrs.get("hidden", []), _is_protected_column(contract, segment))
    group = _named_group(df, params)
    if group is not None:
        # from the same totals as the comparison (a group that stopped reporting is 0, not stale)
        value = float(full[full.index.astype(str) == group].sum())
        answer = f"{what} for {segment} '{group}': {_num(value, agg)}. " + answer
    ctx = ctx or build_context(df, contract=contract)
    chart = group_bars(df, segment, metric, agg, ctx, top=20)
    if chart and chart.rationale:
        r = chart.rationale
        _why(chart, ctx, "targeted:segment_compare→bars", f"Compares {_agg_name(agg)} {metric} across "
             f"{segment}" + ("; whiskers are 95% confidence intervals." if chart.error_key else "."),
             r.x, r.y, r.aggregation, r.n_rows, code=r.code)
    return TargetedResponse(intent=QuestionIntent.SEGMENT_COMPARE, answer_text=answer,
                            chart_configs=[chart] if chart else [])


def handle_hypothesis_test(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                           ctx: VizContext | None = None) -> TargetedResponse:
    cols = [c for c in params.target_columns if c in df.columns]
    test = (params.test_type or "ttest").lower()
    if len(cols) < 2:
        return _unanswerable(
            QuestionIntent.HYPOTHESIS_TEST,
            "Need at least 2 columns to run a hypothesis test.",
            ["Pick two numeric columns to compare", "Try a correlation question instead"],
        )

    try:
        if test == "ttest":
            a = pd.to_numeric(df[cols[0]], errors="coerce").dropna()
            b = pd.to_numeric(df[cols[1]], errors="coerce").dropna()
            stat, p = stats.ttest_ind(a, b, equal_var=False)
            test_name = "Welch's t-test"
        elif test == "chi2":
            ct = pd.crosstab(df[cols[0]], df[cols[1]])
            chi2, p, _, _ = stats.chi2_contingency(ct)
            stat = chi2
            test_name = "Chi-square independence"
        elif test == "anova":
            groups = [pd.to_numeric(g, errors="coerce").dropna()
                      for _, g in df.groupby(cols[1])[cols[0]]]
            groups = [g for g in groups if len(g) > 1]
            if len(groups) < 2:
                raise ValueError("need at least 2 groups with >1 observation each")
            stat, p = stats.f_oneway(*groups)
            test_name = "One-way ANOVA"
        else:
            raise ValueError(f"unsupported test_type '{test}'")
    except Exception as exc:
        return _unanswerable(
            QuestionIntent.HYPOTHESIS_TEST,
            f"Could not run {test} ({_why_failed(exc)})",
            ["Try a t-test on two numeric columns", "Try a correlation between the same columns"],
        )

    verdict = "statistically significant" if p < 0.05 else "not statistically significant"
    answer = (
        f"{test_name} on {cols[0]} vs {cols[1]}: statistic={stat:.3f}, p={p:.4f} "
        f"({verdict} at α=0.05)."
    )
    table_data = [{"metric": "statistic", "value": round(float(stat), 4)},
                  {"metric": "p_value", "value": round(float(p), 4)},
                  {"metric": "significant_at_0.05", "value": "yes" if p < 0.05 else "no"}]
    return TargetedResponse(
        intent=QuestionIntent.HYPOTHESIS_TEST,
        answer_text=answer,
        table_data=table_data,
        table_columns=["metric", "value"],
    )


def handle_ab_significance(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                           ctx: VizContext | None = None,
                           strata: list[str] | tuple = ()) -> TargetedResponse:
    variant = params.variant_column
    metric = _metric(params.metric_column, contract)
    if not variant or variant not in df.columns:
        return _unanswerable(
            QuestionIntent.AB_SIGNIFICANCE,
            f"Variant column '{variant}' not found." if variant else "No variant column specified.",
            ["Specify which column identifies the A/B groups", "Try a segment comparison instead"],
        )
    if not metric or metric not in df.columns:
        return _unanswerable(
            QuestionIntent.AB_SIGNIFICANCE,
            f"Metric column '{metric}' not found." if metric else _no_metric(contract),
            _suggest_metric_questions(contract),
        )

    levels = df[variant].dropna().unique()
    if len(levels) != 2:
        return _unanswerable(
            QuestionIntent.AB_SIGNIFICANCE,
            f"A/B test needs exactly 2 variant levels — found {len(levels)}.",
            [f"Compare {metric} across {variant}", "Filter to 2 variants first"],
        )

    a = pd.to_numeric(df[df[variant] == levels[0]][metric], errors="coerce").dropna()
    b = pd.to_numeric(df[df[variant] == levels[1]][metric], errors="coerce").dropna()
    try:
        stat, p = stats.ttest_ind(a, b, equal_var=False)
    except Exception as exc:
        return _unanswerable(
            QuestionIntent.AB_SIGNIFICANCE,
            f"t-test failed ({_why_failed(exc)})",
            [f"Compare {metric} by {variant}", "Check the metric is numeric"],
        )

    mean_a, mean_b = a.mean(), b.mean()
    lift = (mean_b - mean_a) / mean_a * 100 if mean_a not in (0,) else float("nan")
    verdict = "significant" if p < 0.05 else "not significant"
    answer = (
        f"{levels[0]} mean={mean_a:.3f} (n={len(a)}), {levels[1]} mean={mean_b:.3f} (n={len(b)}). "
        f"Lift = {lift:+.2f}%; p={p:.4f} ({verdict})."
    )
    # Group means with 95% CIs; within each stratum when the plan names one, because a pooled
    # comparison can reverse inside every stratum (Simpson's paradox).
    ctx = ctx or build_context(df, contract=contract)
    stratum = next((c for c in strata if c in df.columns and c != variant), None)
    chart = group_bars(df, stratum or variant, metric, "mean", ctx, split=variant if stratum else None)
    if chart and chart.rationale:
        r = chart.rationale
        _why(chart, ctx, "targeted:ab→group means", f"Mean {metric} per {variant} with 95% "
             "confidence intervals" + (f", inside each {stratum} so a confounded pooled "
             "comparison can't mislead" if stratum else "") + ". The test result is in the table.",
             r.x, r.y, r.aggregation, r.n_rows, code=r.code, split=r.split)
    table_data = [
        {"metric": f"mean({levels[0]})", "value": round(float(mean_a), 4)},
        {"metric": f"mean({levels[1]})", "value": round(float(mean_b), 4)},
        {"metric": "lift_pct", "value": round(float(lift), 4)},
        {"metric": "p_value", "value": round(float(p), 4)},
        {"metric": "significant_at_0.05", "value": "yes" if p < 0.05 else "no"},
    ]
    return TargetedResponse(
        intent=QuestionIntent.AB_SIGNIFICANCE,
        answer_text=answer,
        chart_configs=[chart] if chart else [],
        table_data=table_data,
        table_columns=["metric", "value"],
    )


def handle_outlier_scan(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
                        ctx: VizContext | None = None) -> TargetedResponse:
    requested = [c for c in params.target_columns if c in df.columns]
    cols = [c for c in (requested or _numeric_cols(df, contract))
            if pd.api.types.is_numeric_dtype(df[c])]
    if not cols:
        return _unanswerable(
            QuestionIntent.OUTLIER_SCAN,
            "No numeric columns available to scan for outliers.",
            ["Upload data with numeric columns", "Try a distribution question"],
        )

    rows = []
    for c in cols:
        s = rows_for(df, contract, c)[0][c].dropna()   # the rows its tiles count (class 1)
        if s.empty:
            continue
        q1, q3 = s.quantile(0.25), s.quantile(0.75)
        iqr = q3 - q1
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        n_out = int(((s < lo) | (s > hi)).sum())
        rows.append({
            "column": c,
            "outliers": n_out,
            "pct": round(n_out / len(s) * 100, 2) if len(s) else 0.0,
            "lower_bound": round(float(lo), 4),
            "upper_bound": round(float(hi), 4),
        })

    rows.sort(key=lambda r: r["outliers"], reverse=True)
    worst = rows[0] if rows else None
    answer = (
        f"Scanned {len(cols)} numeric column(s). "
        + (f"'{worst['column']}' has the most outliers: {worst['outliers']} ({worst['pct']}%)."
           if worst else "No outliers detected.")
    )
    # The worst column's distribution with the same 1.5×IQR fences as the table.
    ctx = ctx or build_context(df, contract=contract)
    chart = fence_histogram(df, worst["column"], ctx, k=1.5) if worst else None
    if chart and chart.rationale:
        r = chart.rationale
        _why(chart, ctx, "targeted:outliers→histogram", f"Outliers sit in the tails of {r.x}'s "
             "distribution; the lines mark the Tukey fences (Q ± 1.5×IQR). Every scanned column "
             "is in the table.", r.x, r.y, r.aggregation, r.n_rows, code=r.code)
    return TargetedResponse(
        intent=QuestionIntent.OUTLIER_SCAN,
        answer_text=answer,
        chart_configs=[chart] if chart else [],
        table_data=rows,
        table_columns=["column", "outliers", "pct", "lower_bound", "upper_bound"],
    )


# ── Dispatch table (kept at the bottom so handler functions are already defined) ──

def _default_freq(dates: pd.Series, agg: str = "sum") -> str:
    """Weekly flows (one date a week: POS week endings) stay weekly: summed into calendar months
    they show a ~25% sawtooth in months with five week-endings. A level (a balance: each month's
    last snapshot) or a mean has no sawtooth: monthly, like anything else."""
    return "W" if agg in ("sum", "count") and weekly_cadence(dates) else "M"


def _week_anchor(dates: pd.Series, contract: DataContract | None = None) -> str:
    """Weekly data's own week end (a POS week ending Saturday: W-SAT), so a week's label is its
    week-ending date; daily data: the domain's calendar week (retail: Sun–Sat), else ISO weeks.
    Never the export's last weekday (a bucket that moved with every refresh)."""
    if weekly_cadence(dates):
        last = as_times(pd.Series(dates)).max()
        return f"W-{['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'][last.weekday()]}"
    pack = pack_for(contract.domain) if contract is not None else None
    return f"W-{pack.week_ends if pack else 'SUN'}"


def _missing(pack, kpi: str, roles: dict) -> str:
    """What a KPI needs that the data lacks, in plain words: for each side that can't be computed,
    every alternative's missing columns ('profit, or cost')."""
    k = pack.kpi(kpi)

    def lacks(alt) -> list[str]:
        need = {r for t in alt if not t.optional and not t.kpi for r in t.roles()} - set(roles)
        need |= {t.kpi for t in alt if t.kpi and not computable(pack, t.kpi, roles)}
        snap = snapshot_role(pack)
        # a spell's snapshot date: a history of each entity's value (audit 1: 'needs month')
        def said(n: str) -> str:
            if n == snap:
                return f"dated snapshots of each value (a {n.replace('_', ' ')} column)"
            if f := pack.columns.get(n):   # a column the product builds: what it builds it from
                inputs = [x for x in [*f.times, *f.over] if x not in f.optional]
                return f"{n.replace('_', ' ')} (or " + " and ".join(x.replace("_", " ") for x in inputs) + ")"
            if n not in pack.roles and (sub := pack.kpi(n)):   # a KPI it builds on: its label
                return sub.phrase
            return n.replace("_", " ")
        return sorted(said(n) for n in need)

    gaps = [options for alts in (k.num, k.den or []) if (options := [lacks(a) for a in alts])
            and all(options)]   # no alternative works: say each one's gap
    words = [w for o in gaps for w in o[0]] if gaps and all(len(o) == 1 for o in gaps) else []
    if len(set(words)) < len(words):   # one way each side, a word on both: said once (MTTR)
        return " and ".join(dict.fromkeys(words))
    return " and ".join(", or ".join(dict.fromkeys(" and ".join(o) for o in options))
                        for options in gaps) or "other columns"


def _summed_kpi(pack, contract: DataContract, params: TargetedParams, df: pd.DataFrame) -> str | None:
    """The tile KPI that is a plain sum of the asked column's role (revenue → net sales, quantity
    → units), when its rules change the number: the data has refunds, test orders, non-product
    lines or other currencies, which the tiles leave out. Otherwise the column's own sum is the
    same number and its chart stays as it was."""
    role = next((r for r, c in contract.roles.items() if c == params.metric_column), None)
    kpi = next((k.name for k in pack.kpis if k.tile and k.num and k.num[0]
                and k.num[0][0].sum == role), None) if role else None
    if kpi is None:
        return None
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    kinds = set(row_kinds(df, roles, pack).unique())
    return kpi if kinds - {"sale"} or main_currency(df, roles).other else None


def stores_note(contract: DataContract, df: pd.DataFrame, date: str | None,
                compared: tuple[pd.DataFrame, pd.DataFrame] | None = None) -> str:
    """Growth with stores opening or closing between the compared periods is total growth, not
    like-for-like: said when a store's first or last sale falls more than four weeks inside the
    span compared (`compared`: the earlier and the later rows; default the whole data). Opening
    dates are inferred from first sales."""
    pack = pack_for(contract.domain)
    store = contract.roles.get(pack.location_role) if pack and pack.location_role else None
    if not (store and date and store in df.columns and date in df.columns):
        return ""
    t = _local(as_times(df[date]))
    span = t.groupby(df[store]).agg(["min", "max"])
    lo, hi = t.min(), t.max()
    if compared:   # from the earlier window's start to the later one's end
        lo = _local(as_times(compared[0][date])).min()
        hi = _local(as_times(compared[1][date])).max()
    month = pd.Timedelta(days=28)
    active = span[(span["max"] >= lo) & (span["min"] <= hi)]   # stores trading in the span
    changed = int(((active["min"] > lo + month) | (active["max"] < hi - month)).sum())
    if not changed:
        return ""
    return (f" {changed} of {len(active)} stores opened or closed between the periods compared "
            "(opening dates inferred from first sales): this is total growth; like-for-like "
            "growth leaves them out.")


def _span_of(contract: DataContract, df: pd.DataFrame, date: str | None) -> str | None:
    """The column the data's coverage is read from when `date` is an event's own date (a
    charge-off date, filled only on charged-off rows): the time axis. Otherwise None (itself)."""
    pack = pack_for(contract.domain) if contract is not None else None
    if pack is None or not date:
        return None
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    return roles.get(pack.date_role) if layout_columns(df, pack, roles).get(date) == "conditional" \
        else None


def _percent_axis(chart: ChartConfig, kind: str, key: str) -> None:
    """A percent KPI's chart in percent (10.4, axis '10.4%'), never a fraction (0.104)."""
    if kind == "percent":
        for row in chart.data:
            if isinstance(row.get(key), (int, float)):
                row[key] = round(float(row[key]) * 100, 4)
        chart.value_format = "percent"


def _as_of(rows: pd.DataFrame, date: str) -> str:
    """'as of 31 Oct 2026': a state's date, the newest snapshot in these rows."""
    t = _local(as_times(rows[date])).max()
    return f"as of {t:%-d %b %Y}" if pd.notna(t) else ""


def _basis(prior_period: str) -> str:
    """'same days', or 'same months' when a leap February makes the day counts differ."""
    return "same months" if "days against" in prior_period else "same days"


def _window_days(df: pd.DataFrame, date: str, start: str | None, end: str | None) -> int:
    """Days of the asked window the data covers (0 when none)."""
    lo, hi, first, last, why = period_window(df, date, start, end)
    if why:
        return 0
    return max(0, (min(hi, last).normalize() - max(lo, first.normalize())).days + 1)


def _period_name(stamp: pd.Timestamp, freq: str) -> str:
    """2025-12-31 at Y → '2025', at Q → '2025Q4', at M → '2025-12'; a week by its ending date;
    a day by itself."""
    if freq in ("M", "Q", "Y"):
        return str(stamp.to_period(freq))
    return f"week ending {stamp.date()}" if freq == "W" else str(stamp.date())




def _date_of(contract: DataContract, params: TargetedParams, df: pd.DataFrame) -> str | None:
    pack = pack_for(contract.domain)
    return (params.date_column or (contract.roles.get(pack.date_role) if pack else None)
            or time_axis(contract, params.metric_column, df))


_KPI_INTENTS = {QuestionIntent.TOP_N, QuestionIntent.SEGMENT_COMPARE, QuestionIntent.TIME_SERIES}
# A question that ranks rows or groups ("top 5 lines", "the largest claims")
_RANKING_RE = re.compile(r"\b(?:top|bottom|largest|smallest|biggest|highest|lowest|most(?! recent)|"
                         r"least|best(?! estimate)|worst|rank\w*)\b", re.I)


def handle_kpi(df: pd.DataFrame, params: TargetedParams, contract: DataContract,
               ctx: VizContext | None = None, full: pd.DataFrame | None = None,
               intent: QuestionIntent = QuestionIntent.TOP_N) -> TargetedResponse:
    """A domain-pack KPI (net sales, AOV, return rate …), overall, by a group or by period, in
    the period asked (already filtered), against the same period a year earlier when asked.
    Computed by domain_pack.compute_kpi: the same rule as the tiles."""
    pack = pack_for(contract.domain)
    kpi = pack.kpi(params.kpi)
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    full = df if full is None else full
    all_rows = full   # row kinds are judged on all of it (a claim's latest valuation, whatever its status)
    # the columns this part was asked by (a named value, a dashboard filter): a protected one
    # makes every number here a protected group's (domain_pack.protected_cut)
    cut = tuple(getattr(ctx, "cut", ()) or ()) if ctx is not None else ()
    part = None   # a named value's column: moving out of it is a transfer too (GLOSSARY Part)
    if named := _named_group(df, params):   # "frequency for Auto": that value's rows are counted
        part = params.segment_column
        cut = (*cut, part)
        df = df[df[params.segment_column].astype(str) == named]
        full = full[full[params.segment_column].astype(str) == named]   # periods read these rows
        params = params.model_copy(update={"segment_column": None, "segment_value": None,
                                           "group_by": None if params.group_by == params.segment_column
                                           else params.group_by})
    # "OTIF by order": a KPI grouped by the key it counts has one of it per group (each order
    # 100% or not measurable): its overall value is the answer, said (E2E gate, Domain 8)
    own = None
    if params.group_by and params.group_by in {roles.get(t.nunique) for alt in [*kpi.num, *(kpi.den or [])]
                                               for t in alt if t.nunique}:
        own = params.group_by
        params = params.model_copy(update={"group_by": None})
    # people (subscribers) at a date and the exits in a period are not the rows dated in it: an
    # asked period is a spell KPI's window (domain_pack.window); the caller never cut it
    spelled = bool(pack.spell and spell_terms(pack, kpi.name))
    win = None
    if spelled:
        win = (_bound(params.period_start, False) if params.period_start else None,
               _bound(params.period_end, True) if params.period_end else None)
        win = win if any(w is not None for w in win) else None
    _, currency, other, unnamed = main_currency(df, roles)
    money = currency or next((c.unit for c in contract.columns if c.unit and c.name in
                              money_columns(pack, roles)), None)
    kind = {"money": "currency", "percent": "percent", "count": "count"}.get(kpi.unit, "number")

    def year_before(group_by):
        """(the same window a year earlier, its value, its words) for a spell KPI; (None, '') when
        the data covers fewer of that window's months (a 4-month prior is no year-earlier 12)."""
        prior = (w := window(pack, all_rows, roles, win)) and w.year_earlier()
        if not prior:
            return None, ""
        back = prior.asked   # unasked: the default window a year earlier
        v = measure(df, roles, pack, kpi.name, by=group_by, full=all_rows, window=back, cut=cut)
        return (None if isinstance(v, Unavailable) else v.values if group_by else v.value,
                window_words(pack, all_rows, roles, kpi.name, back))

    def fmt(v: float) -> str:
        return kpi.written(_format_value(v, kind, money if kind == "currency" else None))

    def change(now: float, then: float) -> str:   # a rate moves in points, an amount in percent
        if kind == "percent":
            return f"{(now - then) * 100:+.1f} pts"
        pct = pct_change(now, then)
        return f"{pct:+.1f}%" if pct is not None else "no % change from a zero or negative base"

    date = _date_of(contract, params, df)
    weekly = bool(date) and weekly_cadence(full[date])   # YoY: 52 weeks back, same week-endings
    period = "" if spelled else filter_period(full, date, params.period_start, params.period_end,
                                              _span_of(contract, full, date))[1]
    state = kpi.state and (date is not None or spelled)   # a balance is as of a date, not over days
    if spelled:   # '12 months to 31 Oct 2026' / 'as of 31 Oct 2026'
        period = window_words(pack, all_rows, roles, kpi.name, win)
    elif state:   # asked for a period or not: a balance is as of a date
        period = _as_of(df, date)
    where = f" ({period})" if period else ""
    if named:   # 'Attrition rate, Support (12 months …)': the filter is in the answer's label
        where = f", {named}{where}"
    present = set(row_kinds(df, roles, pack).unique())
    # every KPI answer on a weak match says how the file was read
    lines = pack_caveats(pack, None, roles, "weak", always=True) \
        if contract.domain_confidence == "weak" else []
    read = " " + lines[0] if lines else ""   # (a pack without that line says nothing)
    how = describe_kpi(pack, kpi.name, roles, present, parts=True) + read + (
        f" {currency_note(currency, other, unnamed)}."
        if other and money_kpi(pack, kpi.name) else "")   # a count keeps every currency
    if spelled and (w := window(pack, all_rows, roles)) and (later := not_counted_yet(
            pack, all_rows, roles, w.as_of)):
        how += " " + later
    if spelled and (held := today_only(pack, all_rows, roles)):
        how += " " + held
    group = params.group_by or params.segment_column
    # a measure still developing (losses at a valuation): its young periods are never compared
    # with older ones, never cut as partial; the answer says why (domain_pack.developing_note)
    develops = developing_note(contract, all_rows, kpi_measures(pack, kpi.name))
    if mixes(df, roles, kpi, group if group in df.columns else None):   # never one total across lines
        per = roles[kpi.per]
        if group or intent == QuestionIntent.TIME_SERIES or params.frequency:   # asked otherwise
            return _unanswerable(intent, f"{kpi.phrase} is given by {per} only: one figure across "
                                 f"them would mix their units", [f"{kpi.label} by {per}",
                                                                f"{kpi.label} for {df[per].dropna().iloc[0]}"])
        group, how = per, how + f" Given by {per} only: one figure across them would mix their units."
    if refused := _by_pay(intent, group, contract, df, f"{kpi.label} by a group the data has"):
        return refused
    if group and group not in df.columns:   # never the overall figure in its place
        return _unanswerable(intent, f"this data has no column {group!r}",
                             [f"{kpi.label} overall", f"{kpi.label} by a column the data has"])
    if group and group in df.columns:
        got = measure(df, roles, pack, kpi.name, by=group, full=all_rows, window=win, cut=cut)
        if isinstance(got, Unavailable):   # its own reason, never a guess from the pack (C5)
            return _unanswerable(intent, f"{kpi.phrase} can't be shown by {group}: "
                                 + (f"every group has fewer than {SMALL_CELL} people"
                                    if got.reason == "small_cell" else unavailable_words(got, pack, kpi)),
                                 ["Ask without the group", "Ask about a longer period"])
        by, hidden = got.values, list(got.hidden)   # the groups measure suppressed: one list
        asc = (params.order or "desc").lower() == "asc"
        by = ranked(by, ascending=asc).head(params.n or 20)
        named = by[[rankable(k) for k in by.index]]   # the pooled bucket is never a lead or a tail
        named = named if len(named) else by
        lead, tail = named.index[0], named.index[-1]
        protected_by = {r for r, c in roles.items() if c == group} & set(pack.protected_roles)
        if protected_by:   # a protected group is described side by side, never a ranking, with
            # its caution and the measure's (pay as recorded vs full-time equivalent)
            measured = kpi_roles(pack, kpi.name) & set(pack.protected_roles) - protected_by
            answer = (f"{kpi.label} by {group}{where}: "
                      + ", ".join(f"{k} {fmt(v)}" for k, v in by.items()) + ".")
            answer += "".join(f" {pack.role_caveats[r]}" for r in sorted(protected_by | measured)
                              if r in pack.role_caveats and r in roles)
        else:
            answer = (f"{kpi.label} by {group}{where}: {lead} {'lowest' if asc else 'leads'} at "
                      f"{fmt(named.iloc[0])}" + (f", {tail} at {fmt(named.iloc[-1])}." if len(named) > 1 else "."))
        # groups not drawn (hidden, a zero base) are said by the chart too, never vanished (F9)
        notes = hidden_note(hidden, bool(protected_by)) + zero_note(kpi, got.zero, fmt)
        answer += notes
        said = pack.spell.words.moved if spelled else ""
        if said and kpi.unit == "money" and any(t.move in MOVES for t in spell_terms(pack, kpi.name)):
            # a customer who changed group moved between the groups' bridges (GLOSSARY Move)
            moved = [measure(df, roles, pack, m.name, by=group, full=all_rows, window=win, cut=cut)
                     for k in TRANSFERS if (m := ledger_kpi(pack, roles, "moves", k))]
            if len(moved) == 2 and all(isinstance(v, MeasuredBy) for v in moved):
                t_in, t_out = (float(v.values.get(lead, 0.0)) for v in moved)
                if t_in or t_out:
                    answer += " " + said.format(part=lead, group=f"{part} or {group}" if part else group,
                                                moved_in=fmt(t_in),
                                                moved_out=fmt(t_out))
        if params.compare == "yoy" and spelled:
            prior, prior_period = year_before(group)
            if prior is not None and lead in prior.index:   # a $0 a year earlier is said (C5)
                answer += (f" A year earlier ({prior_period}) {lead} was {fmt(prior[lead])} "
                           f"({change(named.iloc[0], prior[lead])}).")
            else:
                answer += " No year-earlier comparison: the data doesn't cover that window."
        elif params.compare == "yoy" and date and develops:
            answer += develops
        elif params.compare == "yoy" and date:
            prior_df, prior_period, why = year_earlier(full, date, params.period_start, params.period_end,
                                                       weekly)
            prior = None if why else measure(prior_df, roles, pack, kpi.name, by=group, full=all_rows, cut=cut)
            rows, days, same_days = current_window(full, date, params.period_start, params.period_end, weekly)
            now = measure(rows, roles, pack, kpi.name, by=group, full=all_rows, cut=cut)
            gone = next((v for v in (prior, now) if isinstance(v, Unavailable)), None)
            if why or gone:
                answer += f" No year-earlier comparison: {why or unavailable_words(gone, pack, kpi)}."
            elif lead in (prior := prior.values).index and lead in (now := now.values).index:
                # a 0 a year earlier is said: change() names the zero base (C5)
                same = f" On the same days ({days}) {lead} was {fmt(now[lead])};" if same_days else ""
                answer += (f"{same} A year earlier ({prior_period}) {lead} was {fmt(prior[lead])} "
                           f"({change(now[lead], prior[lead])}, {_basis(prior_period)})."
                           + stores_note(contract, full, date, (prior_df, rows)))
        chart = _chart(ChartType.HORIZONTAL_BAR, f"{kpi.label} by {group}{where}",
                       [{group: str(k), kpi.label: float(v)} for k, v in by.items()],
                       x_key=group, y_keys=[kpi.label], x_label=group, y_label=kpi.label,
                       source="kpi")
        _percent_axis(chart, kind, kpi.label)
        _why(chart, ctx, "targeted:kpi→ranked bars", f"{kpi.label} per {group}, ranked.{notes} {how}",
             group, kpi.label, "sum" if kpi.den is None and not spelled else "none", len(df))
        return TargetedResponse(intent=intent, answer_text=answer + f" How: {how}",
                                chart_configs=[chart],   # every group's value, not only the ends
                                table_data=[{group: str(k), kpi.label: fmt(v)} for k, v in by.items()])
    # a note from the trend path when it hands one period to the value path below
    carry = (f" By {own} each group is one {own}: {kpi.label} counts them, so this is its value "
             f"over them all." if own else "")
    asked = bool(params.period_start or params.period_end)
    # a period with yoy, or with no frequency ("how were net sales in Q4 2025?"): its total,
    # against the same period a year earlier, below; a frequency asked: the trend in that window
    one_period = asked and (params.compare == "yoy" or not params.frequency)
    if intent == QuestionIntent.TIME_SERIES and (date or spelled) and not one_period:
        # a flow (sales, fees) sums over a period; a state (a balance) is as of its end
        flow = kpi.den is None and kind != "percent" and not kpi.state
        default = "M" if not date else _default_freq(df[date], "sum" if flow else "ratio") \
            if defaults_pack(contract) else "M"
        freq = (params.frequency or default).upper()
        # a KPI is reported by week at the finest (a day's AOV or return rate is noise); a daily
        # ask is shown by month and says so ("net sales in January" asked as days is January)
        by_month = "" if freq in {"W", "M", "Q", "Y"} else " (shown by month)"
        freq = freq if freq in {"W", "M", "Q", "Y"} else "M"
        # the whole data's buckets, so the period before and a year earlier exist for the window
        # a spell series has its own axis (month-ends from its first date): rows are not dated in it
        t = spell_covered(pack, all_rows, roles) if spelled else \
            _local(as_times(full[date]))
        rule = _week_anchor(t, contract) if freq == "W" else freq
        # a spell series reads the filtered part (Support's headcount, never the company's)
        frame = df.assign(_period=pd.Series(pd.NaT, index=df.index).astype(f"period[{rule}]")) \
            if spelled else full.assign(_period=t.dt.to_period(rule))
        if not spelled and ctx is not None and ctx.cut:   # a dashboard filter: the part's rows
            # only (Canada's months, never the company's); row kinds still judged on all rows
            frame = frame[frame.index.isin(df.index)]
        got = measure(frame, roles, pack, kpi.name, by="_period", full=all_rows, window=win, cut=cut)
        if isinstance(got, Unavailable):
            return _unanswerable(intent, f"{kpi.phrase} can't be computed over time here: "
                                 f"{unavailable_words(got, pack, kpi)}", [f"{kpi.label} overall"])
        series = got.values.sort_index()
        unit = ""
        if freq == "M" and flow and weekly and additive(pack, kpi.name):   # weekly sums by month:
            # each month's average week (a distinct count, orders or customers, is the month's)
            weeks = t.groupby(t.dt.to_period("M")).nunique()
            series, unit = series / weeks.reindex(series.index).to_numpy(), " (average week)"
        # the data's edges are the whole file's (a named value's first row is not its start)
        # the data's edges are the whole file's; a spell's are its month-ends to the as-of
        covered = t if all_rows is full or spelled else \
            _local(as_times(all_rows[date]))
        uncut = series
        whole, note = _cut_partial(series, covered, freq, rule if freq == "W" else None,
                                   runout_months(contract))
        if spelled and flow and len(whole) and (as_of := spell_as_of(pack, all_rows, roles)) is not None \
                and whole.index[-1].end_time.normalize() > as_of:   # a spell's flow to a mid-month
            # as-of (data to 29 Oct): October's flows are partial (audit 1: '+98,899% year over year')
            note += (f" The last period ({whole.index[-1]}) is left out: it is covered only to "
                     f"{as_of:%d %b %Y}.")
            whole = whole.iloc[:-1]
        cohort = any(t.spell in ("opening", "retained") for t in spell_terms(pack, kpi.name))
        if spelled and freq != "Y" and kind == "percent" and cohort:   # NRR at each month-end
            unit = f"{unit} (each point the cohort of up to {WINDOW_MONTHS} months ending that period)"
        elif spelled and freq != "Y" and kind == "percent":   # a month's rate is a month's
            unit = f"{unit} ({ {'W': 'weekly', 'M': 'monthly', 'Q': 'quarterly'}[freq]} rates, not annualised)"
        if develops:   # every period shown, the young ones named: never a partial cut or a trend
            if len(whole) < len(series) and series.index[-1] not in whole.index:   # say its coverage
                develops = (f" The latest period ({series.index[-1]}) is covered only to "
                            f"{covered.max():%d %b %Y}.") + develops
            whole, note = series, develops
        if followed := follow_up_complete(pack, kpi.name, all_rows, roles):   # a 30-day window:
            # a period ending after its last complete follow-up is censored rows, never a rate
            done, days = followed
            late = [p for p in whole.index if p.end_time.normalize() > done]
            if late:
                whole = whole.drop(late)
                note += (f" {late[0]} on is left out: the {days}-day follow-up after it runs past "
                         f"the data's end ({done:%d %b %Y} is the last day it covers).")
        series = whole
        if asked:   # the buckets inside the asked window; comparisons still read `whole`
            if spelled:   # the window's first and last day
                lo, hi = (w := window(pack, all_rows, roles, win)).first_day, w.as_of
            else:
                lo, hi = period_window(full, date, params.period_start, params.period_end)[:2]
            series = whole[[p.start_time >= lo.normalize() and p.end_time.normalize() <= hi.normalize()
                            for p in whole.index]]
            # a bucket cut outside the window is not this answer's business
            buckets = {str(p): p.end_time >= lo and p.start_time <= hi for p in frame["_period"].dropna().unique()}
            note = "".join(f" {x}" for x in re.findall(r"[^.]+\.", note)
                           if buckets.get(m.group(1) if (m := re.search(r"\(([^)]*)\)", x)) else "", True))
        if series.empty or (len(series) == 1 and asked):
            # one period: answered (and compared) below; an asked window's total leaves nothing out
            carry = note if series.empty and not asked else ""
        else:
            latest = series.index[-1]

            def name(p) -> str:   # a week is named by its week-ending date
                return f"week ending {p.end_time:%Y-%m-%d}" if freq == "W" else str(p)

            # a spell series has its own periods: never '(12 months to …)' above a series of years
            answer = f"{kpi.label}{unit} by {'week' if freq == 'W' else 'period'}{'' if spelled else where}{by_month}: latest " \
                     f"{name(latest)} {fmt(series.iloc[-1])}"
            if not params.frequency and not (state or spelled):
                # "What is our MTTR?": a flow or ratio asked with no grain and no period is its
                # value over the data first, then its latest period (Domain 7 smoke run)
                over = measure(df, roles, pack, kpi.name, full=all_rows, window=win, cut=cut)
                if isinstance(over, Measured):
                    t = as_times(frame[date]).dropna() if date else None
                    span = f" ({t.min():%d %b %Y} to {t.max():%d %b %Y})" if t is not None and len(t) else ""
                    answer = f"{kpi.label}{where}{span}: {fmt(over.value)}. " + answer
            def base(v) -> bool:   # a value to compare against (0% is one; $0 or less: no % change)
                return v is not None and not pd.isna(v) and (kind == "percent" or pct_change(1.0, v) is not None)

            back = {"W": 52, "M": 12, "Q": 4, "Y": 1}[freq]
            # a developing measure: no period before, no year earlier (development, not a trend)
            before = None if develops else whole.get(latest - 1)   # by label: a missing period is none
            if base(before):
                answer += f", vs {fmt(before)} the period before ({change(series.iloc[-1], before)})"
            elif before is not None and not pd.isna(before):   # a $0 month is a month
                answer += f", vs {fmt(before)} the period before (no % change from a zero or negative base)"
            prior = whole.get(latest - back) if freq != "Y" and not develops else None
            if base(prior):   # (by year, "a year earlier" is the period before: said once)
                answer += (f"; a year earlier {fmt(prior)} ({change(series.iloc[-1], prior)} year over year)")
            elif prior is not None and not pd.isna(prior):   # a $0 month a year earlier is said
                answer += f"; a year earlier {fmt(prior)} (no % change from a zero or negative base)"
            compared = latest - back if base(prior) else latest - 1 if (
                before is not None and not pd.isna(before)) else None
            if compared is None and not develops:
                answer += "; there is no earlier complete period to compare with"
            last = uncut.index[-1]
            if spelled and not asked and last not in whole.index and pd.notna(uncut[last]):
                # the partial last period is named with its months and shown, never compared
                # or annualised (the layoff year must not vanish: Domain 5 audit)
                part = window(pack, all_rows, roles).period(last)
                pts, as_of = part.month_ends, part.as_of
                answer += (f"; {name(last)} so far ({len(pts)} month{'s' * (len(pts) != 1)} to "
                           f"{as_of:%-d %b %Y}, not annualised and not compared) {fmt(uncut[last])}")
                # a rate or a level over 10 months is comparable on a line; a count is not
                # (10 months of hires plotted beside 12 is a cliff): text only
                note = ""
                if kind == "percent" or kpi.state:
                    series = pd.concat([series, uncut[[last]]])
            answer += "." + note + (stores_note(contract, full, date, (
                frame[frame["_period"] == compared], frame[frame["_period"] == latest]))
                if compared is not None else "")
            chart = _chart(ChartType.LINE, f"{kpi.label} over time{'' if state or spelled else where}",
                           [{"period": f"{k.end_time:%Y-%m-%d}" if freq == "W" else str(k),
                             kpi.label: float(v)} for k, v in series.items()],
                           x_key="period", y_keys=[kpi.label], x_label="Period", y_label=kpi.label,
                           source="kpi")
            _percent_axis(chart, kind, kpi.label)
            _why(chart, ctx, "targeted:kpi→line", f"{kpi.label} per {freq} period. {how}", date or "period",
                 kpi.label, "sum" if kpi.den is None and not spelled else "none", len(df))
            return TargetedResponse(intent=intent, answer_text=answer + f" How: {how}",
                                    chart_configs=[chart])
    got = measure(df, roles, pack, kpi.name, full=all_rows, window=win, cut=cut)
    if isinstance(got, Unavailable) and got.zero and kpi.zero_words:   # no failure in N hours: an
        return TargetedResponse(intent=intent, answer_text=(   # answer, a lower bound (C5, review)
            f"{kpi.label}{where}: {unavailable_words(got, pack, kpi)}."
            + _says(pack, kpi, df, roles, full=all_rows, window=win, cut=cut) + f" How: {how}"))
    if isinstance(got, Unavailable):   # its own reason, never re-guessed (C5)
        hidden = got.reason == "small_cell"
        return _unanswerable(intent, (f"{kpi.phrase}{where} isn't shown: " if hidden else
                                      f"{kpi.phrase} can't be computed from these rows: ")
                             + unavailable_words(got, pack, kpi),
                             ["Ask about a larger group" if hidden else "Ask about a longer period"])
    value = got.value
    answer = f"{kpi.label}{where}: {fmt(value)}." + _says(pack, kpi, df, roles, full=all_rows, window=win,
                                                         cut=cut) + carry + _arriving(contract, all_rows, date, params)
    if spelled:   # the same window a year earlier, when asked (never against rows of other dates)
        if params.compare == "yoy":
            prior, prior_period = year_before(None)
            answer += (f" A year earlier ({prior_period}): {fmt(prior)} ({change(value, prior)})."
                       if prior is not None   # a $0 a year earlier is said (C5)
                       else " No year-earlier comparison: the data doesn't cover that window.")
        return TargetedResponse(intent=intent, answer_text=answer + f" How: {how}", chart_configs=[])
    # one period asked on strong pack data (a month or longer): against the same period a year
    # earlier when the data has it (seasonal sales: last January, never December); unasked, so
    # silent when it can't, and never a single day (a Monday against a Sunday)
    auto = params.compare is None and bool(params.period_start or params.period_end) \
        and defaults_pack(contract) is not None and date is not None \
        and _window_days(full, date, params.period_start, params.period_end) >= 28
    if (params.compare == "yoy" or auto) and date and develops:
        answer += develops
    elif (params.compare == "yoy" or auto) and date:
        prior_df, prior_period, why = year_earlier(full, date, params.period_start, params.period_end,
                                                   weekly)
        prior = None if why else measure(prior_df, roles, pack, kpi.name, full=all_rows, cut=cut)
        rows, days, same_days = current_window(full, date, params.period_start, params.period_end, weekly)
        now = measure(rows, roles, pack, kpi.name, full=all_rows, cut=cut)   # the same days as the year-earlier window
        gone = next((v for v in (prior, now) if isinstance(v, Unavailable)), None)
        why = why or (unavailable_words(gone, pack, kpi) if gone else "")
        # both measured: compared, a $0 year earlier included (change() names the zero base, C5)
        both = not why and prior is not None
        prior, now = (prior.value, now.value) if both else (None, None)
        if state:   # two dates, not two windows of days
            prior_period, days, same_days = _as_of(prior_df, date), _as_of(rows, date), False
        same = f" On the same days ({days}): {fmt(now)}." if same_days and both else ""
        answer += same + (f" A year earlier ({prior_period}): {fmt(prior)} "
                   f"({change(now, prior)} year over year"
                   f"{'' if state else ', ' + _basis(prior_period)})."
                   + stores_note(contract, full, date, (prior_df, rows)) if both
                   else "" if auto else f" No year-earlier comparison: {why or 'nothing to compare'}.")
        if both:   # the two periods side by side: the answer's own numbers
            chart = _chart(ChartType.BAR, f"{kpi.label}{where}: against a year earlier",
                           [{"period": prior_period.split(",")[0], kpi.label: float(prior)},
                            {"period": days, kpi.label: float(now)}],
                           x_key="period", y_keys=[kpi.label], x_label="Period", y_label=kpi.label,
                           source="kpi")
            _percent_axis(chart, kind, kpi.label)
            _why(chart, ctx, "targeted:kpi→bars", f"{kpi.label} in the period asked and the same "
                 f"period a year earlier. {how}", date, kpi.label, "none", len(rows))
            return TargetedResponse(intent=intent, answer_text=answer + f" How: {how}",
                                    chart_configs=[chart])
    return TargetedResponse(intent=intent, answer_text=answer + f" How: {how}")


def _says(pack, kpi, df: pd.DataFrame, roles: dict[str, str], **kw) -> str:
    """' <the KPI's says>' with each {<kpi>} measured over the same rows (MTBF's failure count,
    MTTR's open orders); '' when it has none or a part can't be measured (review 2026-11-17)."""
    if not kpi.says:
        return ""
    parts = {}
    for name in re.findall(r"\{(\w+)\}", kpi.says):
        got = measure(df, roles, pack, name, **kw)
        if not isinstance(got, Measured):
            return ""
        other = pack.kpi(name)
        parts[name] = other.written(_format_value(
            got.value, {"percent": "percent", "count": "count"}.get(other.unit, "number"), None))
    return " " + kpi.says.format(**parts)


def _arriving(contract: DataContract, full: pd.DataFrame, date: str | None, params: TargetedParams) -> str:
    """' <months> on are still arriving …' when an asked window reaches into the months whose
    records still arrive (domain_pack.runout_months), else '': the figure will rise."""
    months = runout_months(contract)
    if not months or not date or not (params.period_start or params.period_end):
        return ""
    last = _local(as_times(full[date])).max()
    since = last.to_period("M") - months + 1
    hi = period_window(full, date, params.period_start, params.period_end)[1]
    if pd.isna(last) or hi < since.start_time:
        return ""
    return (f" {since.strftime('%b %Y')} on is still arriving (about {months} months after the "
            "period): this figure will rise.")


_HANDLERS: dict[QuestionIntent, Callable[..., TargetedResponse]] = {
    QuestionIntent.CORRELATION: handle_correlation,
    QuestionIntent.DISTRIBUTION: handle_distribution,
    QuestionIntent.TOP_N: handle_top_n,
    QuestionIntent.TIME_SERIES: handle_time_series,
    QuestionIntent.SEGMENT_COMPARE: handle_segment_compare,
    QuestionIntent.HYPOTHESIS_TEST: handle_hypothesis_test,
    QuestionIntent.AB_SIGNIFICANCE: handle_ab_significance,
    QuestionIntent.OUTLIER_SCAN: handle_outlier_scan,
}
