"""
Visualization Agent — the chart an analyst would draw for each finding, and why.

  1. `charts_for_findings(ctx)` — one chart per analysis finding, picked from what the finding is:
     trend → monthly line, comparison → bars of the metric with 95% CIs, relationship → scatter
     with the driver on x, unusual values → histogram with the fences marked.
  2. `generate_dashboard_charts` — data-profile charts when there are few or no findings (an
     overview); row-count charts go to the Data tab.
  3. `finalize_charts` — every chart (here, targeted answers, chart requests, drill-down) is
     linted (guardrails.chart_lint) and repaired or dropped; the user's own choices get a note.

Deterministic, no LLM: the analysis agent decided what is true; this decides how to show it.
Every chart carries a ChartRationale (rule, columns, aggregation, rows, evidence ids, code).
"""
from __future__ import annotations

import logging
import math
import re
import uuid
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from agents.analysis_agent import segment_id
from memory.session_data import read_frame
from connectors.base import parse_text_dates
from agents.utils import (
    ranked,
    LevelUnavailable,
    aggregate,
    column_hint,
    effective_agg,
    latest_rows,
    level_rows,
    time_axis,
    looks_like_sequential_id,
    pandas_freq,
    partial_last_month,
    weekly_cadence,
)
from domain_pack import (
    has_spell,
    pack_for,
    window_words,
    runout_months,
    computable,
    defaults_pack,
    describe_kpi,
    currency_note,
    main_currency,
    measure,
    money_kpi,
    Measured,
    MeasuredBy,
    money_columns,
    entity_rows,
    rows_for,
    count_rows,
    row_kinds,
    Unavailable,
    unavailable_words,
)
from guardrails import chart_lint, rankable
from llm.client import trace_verdict

from orchestrator.state import (
    AgentCard,
    AnalysisFindings,
    AnalysisSession,
    AnalysisTask,
    ChartConfig,
    ChartRationale,
    ChartType,
    DataContract,
    DataNarrative,
    Evidence,
    KPI,
    KPIRecipe,
    QuestionIntent,
    TargetedParams,
)

logger = logging.getLogger(__name__)

UNAVAILABLE = "—"   # an unavailable tile's value; its context says why (C5)


# ── Agent card (ADR-0001) ────────────────────────────────────────────────────
# Deterministic: no prompt, no `llm` parameter. Picking a chart has one right answer once the
# finding's kind and its variables' types are known; the analysis agent made the judgment call.

VIZ_CARD = AgentCard(
    name="visualization",
    version="rules-v2",
    scope="Shows each finding with the chart an analyst would draw for it (trend → line, "
          "comparison → bar of the metric, relationship → scatter, unusual values → histogram), "
          "and says why. Every chart is linted before it leaves the backend.",
    inputs=["The analysis findings and their evidence", "The question and its plan",
            "The cleaned data frame and its column roles"],
    outputs=["Up to 6 summary charts and the data-profile charts, each with a rationale "
             "(rule, columns, aggregation, rows, evidence ids, pandas code)"],
    limits=["Rule-based: only the finding kinds in the table above get a dedicated chart; a "
            "statistical test is charted only as its group means.",
            "Totals per month for additive measures, means for values within 0-1 (rates, flags), "
            "the same rule as the analysis agent's month-over-month.",
            "Scatter shows Pearson-style relationships on up to 500 sampled rows.",
            "At most 8 series per chart; no dual axes; bars always start at zero.",
            "The outcome of a relationship is the planned metric with an outcome-like name, then "
            "the detected target; otherwise the chart says no outcome was marked."],
    refusal_rules=["Never chart a column that is not in the data.",
                   "Never ship a chart that fails the lint; repair it or drop it.",
                   "Never claim a confidence of its own: show the finding's confidence only.",
                   "A chart the user chose is drawn as asked, with a note if the lint objects."],
)


# ── Palettes ─────────────────────────────────────────────────────────────────

# B1: Tableau 10 categorical palette — distinct from indigo/purple UI accents.
_PALETTE = [
    "#4E79A7", "#F28E2B", "#E15759", "#76B7B2", "#59A14F",
    "#EDC948", "#B07AA1", "#FF9DA7", "#9C755F", "#BAB0AC",
]
_NEUTRAL_TEAL = "#76B7B2"

# Semantic colors for binary target values. Used consistently across every
# chart that breaks out by the target so the eye can track positive/negative.
_POSITIVE = "#1D9E75"
_NEGATIVE = "#A32D2D"
# PROMPT-2: rate-vs-overall coloring on target-rate charts. Above-average green,
# below-average warm coral so categories instantly read as good/bad.
_BELOW_AVERAGE = "#D85A30"

# Sequential ordinal ramp (light → dark) — used for ordered low-cardinality categories.
_ORDINAL_RAMP = ["#D4E6F5", "#9CC5E5", "#5E97C9", "#2F6CA8", "#1B4577"]


# ── Name-based heuristics ────────────────────────────────────────────────────

_ID_NAME = re.compile(r"(?i)(^id$|_id$|_pk$|^index$|^key$|^row)")
_TARGET_NAME = re.compile(
    r"(?i)(target|label|outcome|class|result|survived|churn|default|fraud|"
    r"converted|conversion|click(ed)?|signup|win|loss|fail(ed)?)"
)
_ORDINAL_NAME = re.compile(r"(?i)(level|grade|tier|class|rating|priority|stage|rank|score)")
_POSITIVE_LABELS = {"yes", "true", "1", "t", "y", "positive", "survived", "churned", "win", "passed", "converted", "default"}


# ── Stage 1: column classifier ───────────────────────────────────────────────

def classify_columns(df: pd.DataFrame) -> dict:
    """Bucket every column into a role. Returns a dict with the following keys:

    id_cols       — sequential integers (nunique/len > 0.95) or name matching the id regex.
    target_col    — auto-detected binary outcome column (or None).
    binary_cols   — exactly 2 unique non-null values.
    low_card_cat  — categorical / low-cardinality numeric with 3–10 unique values.
    high_card_cat — categorical with 11–30 unique values.
    continuous    — numeric with >15 unique values and not an id.
    datetime_cols — datetime dtype or string parseable as dates (>80%).
    ordinal_cols  — subset of low_card_cat/binary detected as ordered.
    skip_cols     — constants, >30-cardinality categoricals, all-null.
    """
    n = max(len(df), 1)
    roles: dict[str, list[str] | str | None] = {
        "id_cols": [],
        "target_col": None,
        "binary_cols": [],
        "low_card_cat": [],
        "high_card_cat": [],
        "continuous": [],
        "datetime_cols": [],
        "ordinal_cols": [],
        "skip_cols": [],
    }

    for col in df.columns:
        s = df[col].dropna()
        if s.empty:
            roles["skip_cols"].append(col)  # type: ignore[union-attr]
            continue

        nunique = int(s.nunique())

        # Constants
        if nunique <= 1:
            roles["skip_cols"].append(col)  # type: ignore[union-attr]
            continue

        # IDs — name match OR a sequential integer column (1..N or 0..N-1).
        # Continuous floats are near-unique too; restricting the uniqueness
        # rule to whole-number sequences prevents Age/Fare/revenue from being
        # mis-flagged as ids.
        name_is_id = bool(_ID_NAME.search(col))
        if name_is_id or looks_like_sequential_id(s, n):
            roles["id_cols"].append(col)  # type: ignore[union-attr]
            continue

        # Datetime — native dtype or parseable strings
        if pd.api.types.is_datetime64_any_dtype(s):
            roles["datetime_cols"].append(col)  # type: ignore[union-attr]
            continue
        # the load's one date rule (Domain 7: pandas alone read machine 'M01' as a time)
        if pd.api.types.is_string_dtype(s) and nunique > 3 and \
                parse_text_dates(s.head(100), 0.8) is not None:
            roles["datetime_cols"].append(col)  # type: ignore[union-attr]
            continue

        # Binary
        if nunique == 2:
            roles["binary_cols"].append(col)  # type: ignore[union-attr]
            continue

        # Categorical (low / high cardinality)
        if not pd.api.types.is_numeric_dtype(s):
            if nunique <= 10:
                roles["low_card_cat"].append(col)  # type: ignore[union-attr]
            elif nunique <= 30:
                roles["high_card_cat"].append(col)  # type: ignore[union-attr]
            else:
                roles["skip_cols"].append(col)  # type: ignore[union-attr]
            continue

        # Numeric: low-unique → treat as categorical/ordinal; high-unique → continuous
        if nunique <= 10:
            roles["low_card_cat"].append(col)  # type: ignore[union-attr]
            continue
        if nunique <= 15:
            # Borderline — call it continuous so we get a histogram, not 15 bars
            roles["continuous"].append(col)  # type: ignore[union-attr]
            continue
        roles["continuous"].append(col)  # type: ignore[union-attr]

    # Ordinal detection (subset of low_card_cat + binary): name match OR small numeric set
    for col in list(roles["low_card_cat"]) + list(roles["binary_cols"]):  # type: ignore[arg-type]
        if _ORDINAL_NAME.search(col):
            roles["ordinal_cols"].append(col)  # type: ignore[union-attr]
            continue
        if pd.api.types.is_numeric_dtype(df[col]):
            nu = df[col].dropna().nunique()
            if 2 <= nu < 6:
                roles["ordinal_cols"].append(col)  # type: ignore[union-attr]

    # Target detection: binary cols with target-like name OR numeric {0,1}
    candidates: list[str] = []
    for col in roles["binary_cols"]:  # type: ignore[union-attr]
        s = df[col].dropna()
        name_match = bool(_TARGET_NAME.search(col))
        is_01 = False
        if pd.api.types.is_numeric_dtype(s):
            vals = set(pd.to_numeric(s, errors="coerce").dropna().unique())
            is_01 = vals in ({0, 1}, {0.0, 1.0})
        if name_match or is_01:
            candidates.append(col)

    if candidates:
        if len(candidates) == 1:
            roles["target_col"] = candidates[0]
        else:
            scored: list[tuple[str, float]] = []
            for c in candidates:
                t = _to_01(df[c])
                if t is None:
                    continue
                corrs = []
                for other in list(roles["continuous"])[:5]:  # type: ignore[arg-type]
                    try:
                        v = pd.to_numeric(df[other], errors="coerce")
                        r = t.corr(v)
                        if pd.notna(r):
                            corrs.append(abs(float(r)))
                    except Exception:
                        pass
                scored.append((c, sum(corrs) / len(corrs) if corrs else 0.0))
            scored.sort(key=lambda x: x[1], reverse=True)
            roles["target_col"] = scored[0][0] if scored else candidates[0]

    return roles


# ── Helpers ──────────────────────────────────────────────────────────────────

def _to_01(s: pd.Series) -> pd.Series | None:
    """Map a binary column to a 0/1 numeric Series. Picks the "positive" value
    via a label dictionary when string-typed; otherwise the larger numeric value
    is 1. Returns None if the column isn't binary."""
    vals = s.dropna().unique()
    if len(vals) != 2:
        return None
    if pd.api.types.is_numeric_dtype(s):
        nums = pd.to_numeric(s, errors="coerce")
        uvals = sorted(set(nums.dropna().unique()))
        if uvals == [0, 1] or uvals == [0.0, 1.0]:
            return nums.astype(float)
        return nums.map({uvals[0]: 0.0, uvals[1]: 1.0})
    # String binary — pick positive by label dictionary, fall back to sorted-order
    str_vals = [str(v) for v in vals]
    positive = next((v for v in str_vals if v.lower() in _POSITIVE_LABELS), None)
    if positive is None:
        positive = sorted(str_vals)[1]
    mapping = {v: (1.0 if str(v) == positive else 0.0) for v in vals}
    return s.map(mapping).astype(float)


def _target_color_map(df: pd.DataFrame, target: str) -> dict[str, str]:
    """Stable color assignment for each value of the target column.
    Positive value → green, negative → red. Used wherever the target is shown."""
    pos = _positive_value(df, target)
    if pos is None:
        return {}
    vals = df[target].dropna().unique()
    return {str(v): (_POSITIVE if str(v) == str(pos) else _NEGATIVE) for v in vals}


def _target_value_to_label(df: pd.DataFrame, target: str) -> dict[str, str]:
    """PROMPT-6 fix 2: raw target value → human-readable label
    ('0' → 'Did not survive', '1' → 'Survived'). Used by every chart that
    surfaces target values in legends / axis labels / data labels."""
    pos = _positive_value(df, target)
    vals = [str(v) for v in df[target].dropna().unique()]
    if pos is None or len(vals) != 2:
        return {v: v for v in vals}  # non-binary or undetectable → pass through
    neg_label, pos_label = _binary_label_pair(target)
    return {v: (pos_label if str(v) == str(pos) else neg_label) for v in vals}


def _sturges_bins(n: int) -> int:
    return max(5, int(math.ceil(math.log2(max(n, 2)) + 1)))


_INTEGER_COL_NAME_RE = re.compile(r"(?i)(age|year|count|qty|quantity|num|day|month|week)")


def _bin_label_formatter(col_name: str, series: pd.Series):
    """Return a function that formats a histogram bin edge as a string.
    Integers (by column name OR by values) → '24'; otherwise → '24.3'."""
    name_match = bool(_INTEGER_COL_NAME_RE.search(str(col_name)))
    int_share = 0.0
    try:
        s = pd.to_numeric(series, errors="coerce").dropna()
        if len(s) > 0:
            int_share = float(s.apply(float.is_integer).mean())
    except Exception:
        int_share = 0.0
    if name_match or int_share > 0.8:
        return lambda v: f"{int(round(v))}"
    return lambda v: f"{v:.1f}"


# PROMPT-2 fix 6: human-readable labels for binary target values, keyed by
# substring of the target column name. Fallback is ("No", "Yes").
_BINARY_LABELS: list[tuple[str, tuple[str, str]]] = [
    ("survived",  ("Did not survive", "Survived")),
    ("survive",   ("Did not survive", "Survived")),
    ("churn",     ("Retained",        "Churned")),
    ("fraud",     ("Legitimate",      "Fraudulent")),
    ("default",   ("No default",      "Defaulted")),
    ("conver",    ("Did not convert", "Converted")),
    ("click",     ("Did not click",   "Clicked")),
    ("signup",    ("Did not sign up", "Signed up")),
    ("win",       ("Did not win",     "Won")),
    ("loss",      ("Did not lose",    "Lost")),
    ("fail",      ("Passed",          "Failed")),
]


def _binary_label_pair(target_name: str) -> tuple[str, str]:
    """Return (negative_label, positive_label) for a binary target."""
    name_low = target_name.lower()
    for keyword, pair in _BINARY_LABELS:
        if keyword in name_low:
            return pair
    return ("No", "Yes")


def _positive_value(df: pd.DataFrame, target: str):
    """Return the raw value that represents the "positive" outcome for a binary
    target column. Numeric → larger value; string → label-dictionary match,
    falling back to sorted-order. Returns None if target isn't binary."""
    vals = df[target].dropna().unique()
    if len(vals) != 2:
        return None
    if pd.api.types.is_numeric_dtype(df[target]):
        nums = sorted(pd.to_numeric(df[target], errors="coerce").dropna().unique())
        return nums[1]
    str_vals = [str(v) for v in vals]
    positive = next((v for v in str_vals if v.lower() in _POSITIVE_LABELS), None)
    if positive is None:
        positive = sorted(str_vals)[1]
    return positive


# PROMPT-2 fix 1: "Survival Rate", "Churn Rate" etc. derived from the target name.
def _rate_label(target_name: str, narrative: "DataNarrative | None" = None) -> str:
    name = target_name.strip()
    name_low = name.lower()
    overrides = {
        "survived": "Survival Rate", "survive": "Survival Rate",
        "churn": "Churn Rate", "churned": "Churn Rate",
        "fraud": "Fraud Rate", "default": "Default Rate",
        "conver": "Conversion Rate", "click": "Click-through Rate",
        "signup": "Signup Rate", "fail": "Failure Rate",
    }
    for keyword, label in overrides.items():
        if keyword in name_low:
            return label
    # Prefer the LLM-generated display name + " Rate"; fall back to title-cased col.
    pretty = _display(target_name, narrative) if narrative else name.replace("_", " ").title()
    return f"{pretty} Rate"


# PROMPT-2 fix 2: sort categorical x-keys numerically when they parse as numbers.
def _sort_key_for(values) -> "callable | None":
    """If every value in the iterable parses as a number, return a numeric sort
    function. Else None (caller should fall back to natural ordering)."""
    try:
        for v in values:
            float(str(v))
        return lambda x: float(str(x))
    except (ValueError, TypeError):
        return None


# PROMPT-2 fix 3: skew-aware binning. For right-skewed continuous distributions
# (Sturges' rule with all data would dump 95% into one bar), clip the tail at
# the 95th percentile and append a "N values > X clipped" note to the title.
def _skew_aware_edges(
    s: pd.Series,
) -> tuple[np.ndarray, pd.Series, str]:
    """Return (bin_edges, possibly-clipped series, clip_note)."""
    s = pd.to_numeric(s, errors="coerce").dropna()
    if len(s) < 3:
        edges = np.histogram_bin_edges(s, bins=_sturges_bins(len(s)))
        return edges, s, ""
    skewness = float(s.skew())
    if abs(skewness) > 2:
        p95 = float(s.quantile(0.95))
        n_over = int((s > p95).sum())
        if n_over > 0:
            s_clipped = s[s <= p95]
            bins = _sturges_bins(len(s_clipped))
            edges = np.histogram_bin_edges(s_clipped, bins=bins)
            note = f" ({n_over} values > {p95:,.0f} clipped)"
            return edges, s_clipped, note
    bins = _sturges_bins(len(s))
    edges = np.histogram_bin_edges(s, bins=bins)
    return edges, s, ""


def _ranked_categoricals_by_target_separation(
    df: pd.DataFrame, target: str, cat_cols: list[str]
) -> list[str]:
    """Order categorical columns by how strongly they separate the target.
    Score = std-dev of target rate across groups (higher = more discriminative)."""
    t = _to_01(df[target])
    if t is None:
        return cat_cols
    ranked: list[tuple[str, float]] = []
    for c in cat_cols:
        try:
            grouped = pd.Series(t.values, index=df[c]).groupby(level=0).mean()
            if grouped.shape[0] < 2:
                continue
            ranked.append((c, float(grouped.std())))
        except Exception:
            continue
    ranked.sort(key=lambda x: x[1], reverse=True)
    return [c for c, _ in ranked]


def _best_correlated_pair(df: pd.DataFrame, cols: list[str], threshold: float = 0.3) -> tuple[str, str] | None:
    best: tuple[str, str] | None = None
    best_abs = threshold
    for i in range(len(cols)):
        a = pd.to_numeric(df[cols[i]], errors="coerce")
        for j in range(i + 1, len(cols)):
            b = pd.to_numeric(df[cols[j]], errors="coerce")
            try:
                r = a.corr(b)
                if pd.notna(r) and abs(r) > best_abs:
                    best_abs = abs(float(r))
                    best = (cols[i], cols[j])
            except Exception:
                continue
    return best


# ── Chart builders ───────────────────────────────────────────────────────────

def _build_target_rate_by_cat(
    df: pd.DataFrame, cat_col: str, target: str, *, ctx: "VizContext | None"
) -> ChartConfig | None:
    df, _ = count_rows(df, getattr(ctx, "contract", None), cat_col, getattr(ctx, "full", None))
    sub = df[[cat_col, target]].dropna()
    if sub.empty or sub[cat_col].nunique() < 2:
        return None
    t = _to_01(sub[target])
    if t is None:
        return None

    rate = pd.Series(t.values, index=sub[cat_col]).groupby(level=0).mean()
    counts = sub.groupby(cat_col).size()
    if rate.empty:
        return None

    # PROMPT-2 fix 2: sort numerically when keys are number-parseable
    # (e.g., Pclass = 1,2,3), otherwise by rate descending as before.
    numeric_sort = _sort_key_for(rate.index)
    if numeric_sort is not None:
        rate = rate.sort_index(key=lambda idx: idx.map(numeric_sort)).head(10)
    else:
        rate = ranked(rate).head(10)

    # PROMPT-2 fix 4: color each bar by whether it's above/below the overall
    # target rate across the full dataset (not just this slice).
    overall = float(_to_01(df[target]).mean())  # type: ignore[union-attr]

    # PROMPT-2 fix 1: pre-multiply by 100 so the frontend can render "%".
    rate_label = _rate_label(target)
    data = []
    colors = []
    for k, v in rate.items():
        pct = round(float(v) * 100, 1)
        data.append({cat_col: str(k), rate_label: pct, "n": int(counts.get(k, 0))})
        colors.append(_POSITIVE if float(v) >= overall else _BELOW_AVERAGE)

    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.BAR,
        title=f"{rate_label} by {cat_col}",
        data=data,
        x_key=cat_col,
        y_keys=[rate_label],
        colors=colors,
        x_label=cat_col,
        y_label=rate_label,
        show_legend=False,
        source_finding="target_rate_by_cat",
        value_format="percent",
    )


def _build_continuous_split_by_target(
    df: pd.DataFrame, num_col: str, target: str, target_colors: dict[str, str]
) -> ChartConfig | None:
    sub = df[[num_col, target]].copy()
    sub[num_col] = pd.to_numeric(sub[num_col], errors="coerce")
    sub = sub.dropna(subset=[num_col, target])
    if sub.empty:
        return None
    target_vals = [str(v) for v in sub[target].dropna().unique()]
    if not 2 <= len(target_vals) <= 5:
        return None

    # PROMPT-2 fix 3: skew-aware binning. Clip the tail at p95 for right-skewed
    # data so we don't get one giant bar + empty tail (e.g., Titanic Fare).
    edges, clipped, clip_note = _skew_aware_edges(sub[num_col])
    clipped_idx = clipped.index
    centers = [(edges[i] + edges[i + 1]) / 2 for i in range(len(edges) - 1)]

    # PROMPT-2 fix 6: humanize binary target legend labels.
    pos_val = _positive_value(df, target)
    is_binary = pos_val is not None and len(target_vals) == 2
    neg_label, pos_label = _binary_label_pair(target)

    def label_for(tv: str) -> str:
        if not is_binary:
            return f"{target}={tv}"
        return pos_label if str(tv) == str(pos_val) else neg_label

    # PROMPT-6 fix 3: integer-valued columns get integer bin labels.
    fmt = _bin_label_formatter(num_col, sub[num_col])

    rows: list[dict] = []
    sub_clipped = sub.loc[clipped_idx]
    for i in range(len(centers)):
        rec: dict = {"bin": fmt(edges[i]), "_lo": float(edges[i]), "_hi": float(edges[i + 1])}
        inclusive = "both" if i == len(centers) - 1 else "left"
        for tv in target_vals:
            mask = (sub_clipped[target].astype(str) == tv) & sub_clipped[num_col].between(
                edges[i], edges[i + 1], inclusive=inclusive
            )
            rec[label_for(tv)] = int(mask.sum())
        rows.append(rec)

    y_keys = [label_for(tv) for tv in target_vals]
    colors = [target_colors.get(tv, _PALETTE[i % len(_PALETTE)]) for i, tv in enumerate(target_vals)]

    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.BAR,
        title=f"{num_col} distribution by {target}{clip_note}",
        data=rows,
        x_key="bin",
        y_keys=y_keys,
        colors=colors,
        x_label=num_col,
        y_label="Count",
        show_legend=True,
        source_finding="continuous_split_by_target",
    )


def _build_time_series(
    df: pd.DataFrame, date_col: str, metric_col: str
) -> ChartConfig | None:
    sub = df[[date_col, metric_col]].copy()
    sub[date_col] = pd.to_datetime(sub[date_col], errors="coerce")
    sub[metric_col] = pd.to_numeric(sub[metric_col], errors="coerce")
    sub = sub.dropna(subset=[date_col, metric_col])
    if sub.empty:
        return None
    span = (sub[date_col].max() - sub[date_col].min()).days
    freq = "D" if span < 60 else ("W" if span < 730 else "Q")
    series = sub.set_index(date_col)[metric_col].resample(pandas_freq(freq)).mean().dropna()
    if series.empty:
        return None
    data = [{"period": idx.strftime("%Y-%m-%d"), metric_col: float(v)} for idx, v in series.items()]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.LINE,
        title=f"{metric_col} over time",
        data=data,
        x_key="period",
        y_keys=[metric_col],
        colors=[_NEUTRAL_TEAL],
        x_label="Period",
        y_label=metric_col,
        show_legend=False,
        source_finding="time_series",
    )


def _build_histogram(df: pd.DataFrame, col: str) -> ChartConfig | None:
    s = pd.to_numeric(df[col], errors="coerce").dropna()
    if s.empty:
        return None
    # PROMPT-2 fix 3: skew-aware binning so we don't waste the x-axis on outliers.
    edges, clipped, clip_note = _skew_aware_edges(s)
    counts, edges = np.histogram(clipped, bins=edges)
    # PROMPT-6 fix 3: integer-valued columns (age, year, qty…) → integer bin labels.
    fmt = _bin_label_formatter(col, s)
    data = [{"bin": fmt(edges[i]), "count": int(counts[i])} for i in range(len(counts))]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.HISTOGRAM,
        title=f"{col} distribution{clip_note}",
        data=data,
        x_key="bin",
        y_keys=["count"],
        colors=[_NEUTRAL_TEAL],
        x_label=col,
        y_label="Count",
        show_legend=False,
        source_finding="distribution",
    )


def _build_value_counts(df: pd.DataFrame, col: str, ordinal: bool = False, *,
                        ctx: "VizContext | None") -> ChartConfig | None:
    s = count_rows(df, getattr(ctx, "contract", None), col, getattr(ctx, "full", None))[0][col].dropna()
    if s.empty:
        return None
    if ordinal:
        # Preserve natural sort order for ordinal categories
        vc = s.value_counts().sort_index()
        ramp = _ORDINAL_RAMP
        colors = [ramp[min(i, len(ramp) - 1)] for i in range(len(vc))]
    else:
        vc = s.value_counts().head(10)
        colors = _PALETTE[: len(vc)]
    if vc.empty:
        return None
    data = [{col: str(k), "count": int(v)} for k, v in vc.items()]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.BAR,
        title=f"{col} breakdown",
        data=data,
        x_key=col,
        y_keys=["count"],
        colors=colors,
        x_label=col,
        y_label="Count",
        show_legend=False,
        source_finding="value_counts",
    )


def _build_scatter(df: pd.DataFrame, x_col: str, y_col: str) -> ChartConfig | None:
    sub = df[[x_col, y_col]].copy()
    sub[x_col] = pd.to_numeric(sub[x_col], errors="coerce")
    sub[y_col] = pd.to_numeric(sub[y_col], errors="coerce")
    sub = sub.dropna()
    if sub.empty:
        return None
    if len(sub) > 500:
        sub = sub.sample(500, random_state=42)
    data = [{x_col: float(r[x_col]), y_col: float(r[y_col])} for _, r in sub.iterrows()]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.SCATTER,
        title=f"{y_col} vs {x_col}",
        data=data,
        x_key=x_col,
        y_keys=[y_col],
        colors=[_NEUTRAL_TEAL],
        x_label=x_col,
        y_label=y_col,
        show_legend=False,
        source_finding="scatter",
    )


# ── Stage 2: smart chart selector ────────────────────────────────────────────

_TIME_KEYWORDS = ("trend", "over time", "weekly", "monthly", "yearly", "quarterly", "growth", "year over year", "month over month")


# ── PROMPT-2: smart KPI selector ─────────────────────────────────────────────

# Word-bounded, the same list as the Data tab's old-report rule (DescriptiveStatsTable): one
# decision for "is this money" (`spending_score`, `coffee_cups` are not).
_KPI_CURRENCY_RE = re.compile(r"(?i)(?:^|_|\s)(price|cost|fare|revenue|amount|salary|income|spend|"
                              r"budget|fee|total|usd|sales|profit)(?:$|_|\s)")
_KPI_NOT_MONEY_RE = re.compile(r"(?i)(?:^|_)(?:qty|quantity|count|calls|num|volume|visits|"
                               r"orders|leads|reps|headcount)(?:$|_)")


def _money_name(col: str) -> bool:
    """The KPI name rule for money: `TotalAmount`, `unit_price`, `sales`; not `sales_qty`."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(col))
    return bool(_KPI_CURRENCY_RE.search(snake)) and not _KPI_NOT_MONEY_RE.search(snake)


_KPI_PERCENT_RE = re.compile(r"(?i)(rate|pct|percent|ratio|share|proportion)")
_KPI_COUNT_RE = re.compile(r"(?i)(count|num|qty|quantity|total|volume)")
_KPI_PRIMARY_RE = re.compile(r"(?i)(revenue|sales|amount|score|value|total|profit)")

# Stem → plural label. Singular is matched as a substring of any column name.
_KPI_ENTITY_KEYWORDS: list[tuple[str, str]] = [
    ("transaction", "Transactions"),
    ("order",       "Orders"),
    ("customer",    "Customers"),
    ("patient",     "Patients"),
    ("student",     "Students"),
    ("employee",    "Employees"),
    ("product",     "Products"),
    ("response",    "Responses"),
    ("ticket",      "Tickets"),
    ("session",     "Sessions"),
    ("visit",       "Visits"),
    ("event",       "Events"),
    ("sale",        "Sales"),
    ("user",        "Users"),
]


def _title_case(name: str) -> str:
    """snake_case / camelCase / kebab-case → Title Case."""
    if not name:
        return ""
    # Insert space between lower→upper boundary (camelCase)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))
    s = s.replace("_", " ").replace("-", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s.title()


def _display(col: str, narrative: DataNarrative | None) -> str:
    """Human-readable label for a column. Prefers the narrative dict (LLM-generated
    at intake) and falls back to deterministic Title-Case of the raw column name."""
    if narrative and col in narrative.column_display_names:
        v = narrative.column_display_names[col].strip()
        if v:
            return v
    return _title_case(col)


def _detect_entity_singular(columns, query: str = "", df: pd.DataFrame | None = None) -> str:
    """Deterministic fallback when the narrative wasn't generated. A row-unique `<noun>_id`
    names what one row is (claim_id → claim; a sensor_id repeats, so it doesn't); else a noun
    from the entity-keyword table based on column names + the user's query."""
    if df is not None:
        found = []
        for c in map(str, columns):
            m = re.fullmatch(r"([a-z]{3,})_id", c.lower()) or re.fullmatch(r"([a-z]{3,})Id", c)
            if m and m[1].lower() not in ("row", "record", "uuid", "guid") \
                    and df[c].notna().all() and df[c].is_unique:
                found.append(m[1].lower())
        if len(found) == 1:   # two unique ids (customer and order once each): ambiguous
            return found[0]
    blob = " ".join(str(c).lower() for c in columns)
    if query:
        blob = f"{blob} {query.lower()}"
    for keyword, _ in _KPI_ENTITY_KEYWORDS:
        if keyword in blob:
            return keyword
    return "record"


def _pluralize(noun: str) -> str:
    """Tiny English pluralizer — adequate for the common entity nouns we emit."""
    if not noun:
        return "records"
    low = noun.lower()
    if low.endswith("s"):
        return noun
    if low.endswith("y") and len(low) > 1 and low[-2] not in "aeiou":
        return noun[:-1] + "ies"
    if low.endswith(("ch", "sh", "x", "z")):
        return noun + "es"
    return noun + "s"


def _entity_pair(
    columns, narrative: DataNarrative | None, query: str = "", df: pd.DataFrame | None = None
) -> tuple[str, str]:
    """Return (singular, plural) entity nouns. Prefers the narrative; falls back
    to the deterministic keyword detector."""
    if narrative and narrative.entity_singular and narrative.entity_singular != "record":
        sg = narrative.entity_singular.lower().strip()
        pl = (narrative.entity_plural or _pluralize(sg)).lower().strip()
        return sg, pl
    sg = _detect_entity_singular(columns, query, df)
    return sg, _pluralize(sg)


_ORDINAL_SUFFIX = {1: "st", 2: "nd", 3: "rd"}


def _ordinal_word(n: int) -> str:
    """1 → '1st', 2 → '2nd', 11 → '11th', etc."""
    if 10 <= (n % 100) <= 20:
        suffix = "th"
    else:
        suffix = _ORDINAL_SUFFIX.get(n % 10, "th")
    return f"{n}{suffix}"


def _humanize_value(
    val,
    col: str,
    df: pd.DataFrame,
    ordinal_cols: set[str],
    narrative: DataNarrative | None,
) -> str:
    """Render a categorical value for display. Ordinal integer columns get
    contextualized: 'Pclass' (display name contains 'class') → 'Class 3';
    other ordinal ints → '3rd'. Everything else passes through as a string."""
    if col in ordinal_cols:
        s = df[col].dropna()
        try:
            is_int_like = pd.api.types.is_integer_dtype(s) or bool((s % 1 == 0).all())
        except Exception:
            is_int_like = False
        if is_int_like:
            try:
                n = int(val)
            except (ValueError, TypeError):
                return str(val)
            disp = _display(col, narrative).lower()
            # If the column itself is a "class"/"tier"/"grade" axis, prefix the noun
            # so '1' reads as 'Class 1' rather than '1st' (which loses the noun).
            for noun in ("class", "tier", "grade", "level", "rank"):
                if noun in disp:
                    return f"{noun.title()} {n}"
            return _ordinal_word(n)
    return str(val)


def _ensure_verb(phrase: str) -> str:
    """Make a phrase work after '342 of 891 passengers '. Past-tense verbs
    ('survived', 'churned') pass through; adjectives ('fraudulent') get a
    'were' prefix so the sentence reads as English."""
    p = (phrase or "").strip().lower()
    if not p:
        return ""
    first = p.split()[0]
    auxiliaries = {"did", "were", "was", "had", "are", "is", "have"}
    irregular_past = {"won", "lost", "had", "made", "sent"}
    if first in auxiliaries or first.endswith("ed") or first in irregular_past:
        return p
    return f"were {p}"


def _binary_phrase_pair(
    target_col: str, narrative: DataNarrative | None
) -> tuple[str, str]:
    """Return (negative_phrase, positive_phrase) suitable for completing a sentence
    like '342 of 891 passengers {positive_phrase}'. Uses the keyword dictionary
    when it knows the target (survived, churned, etc); otherwise builds a generic
    phrase from the column's display name. The phrases are always grammatical
    after a plural-noun subject."""
    neg, pos = _binary_label_pair(target_col)
    if (neg, pos) != ("No", "Yes"):
        return _ensure_verb(neg), _ensure_verb(pos)
    disp = _display(target_col, narrative).lower()
    return f"were not {disp}", f"were {disp}"


# Each currency as the browser's Intl (en-US) writes it: (prefix, decimals). The frontend
# (formatUnit.ts) formats with Intl, so a tile reads the same after a dashboard filter recomputes
# it there; tests pin a few strings on both sides. Any other unit (°C, RPM) follows the number.
_CURRENCY_FORMAT = {
    "USD": ("$", 2),
    "EUR": ("\u20ac", 2),
    "GBP": ("\u00a3", 2),
    "JPY": ("\u00a5", 0),
    "INR": ("\u20b9", 2),
    "CNY": ("CN\u00a5", 2),
    "CAD": ("CA$", 2),
    "AUD": ("A$", 2),
    "CHF": ("CHF\u00a0", 2),
    "BRL": ("R$", 2),
    "MXN": ("MX$", 2),
    "SEK": ("SEK\u00a0", 2),
    "NOK": ("NOK\u00a0", 2),
    "DKK": ("DKK\u00a0", 2),
    "PLN": ("PLN\u00a0", 2),
    "CZK": ("CZK\u00a0", 2),
    "HUF": ("HUF\u00a0", 0),
    "ZAR": ("ZAR\u00a0", 2),
    "NZD": ("NZ$", 2),
    "SGD": ("SGD\u00a0", 2),
    "HKD": ("HK$", 2),
    "KRW": ("\u20a9", 0),
    "TRY": ("TRY\u00a0", 2),
    "ILS": ("\u20aa", 2),
    "AED": ("AED\u00a0", 2),
    "SAR": ("SAR\u00a0", 2),
    "THB": ("THB\u00a0", 2),
    "MYR": ("MYR\u00a0", 2),
    "IDR": ("IDR\u00a0", 0),
    "PHP": ("\u20b1", 2),
    "VND": ("\u20ab", 0),
    "RUB": ("RUB\u00a0", 2),
    "EGP": ("EGP\u00a0", 2),
    "NGN": ("NGN\u00a0", 2),
    "KES": ("KES\u00a0", 2),
    "COP": ("COP\u00a0", 0),
    "CLP": ("CLP\u00a0", 0),
    "PEN": ("PEN\u00a0", 2),
    "ARS": ("ARS\u00a0", 2),
    "TWD": ("NT$", 2),
}
ISO_CURRENCIES = frozenset(_CURRENCY_FORMAT)


def is_currency(unit: str | None) -> bool:
    return unit in ISO_CURRENCIES


def _format_currency(v: float, currency: str | None = None) -> str:
    sym, digits = _CURRENCY_FORMAT.get(currency or "USD", _CURRENCY_FORMAT["USD"])
    return f"{'-' if v < 0 else ''}{sym}{_half_up(abs(v), digits)}"


def _half_up(v: float, digits: int) -> str:
    """`v` with thousands commas, rounded half away from zero as Intl does (Python's format
    rounds half to even: 1234.5 → '1,234', the browser's '1,235')."""
    from decimal import ROUND_HALF_UP, Decimal
    v = float(v)   # numpy scalars repr as np.float64(…)
    if not math.isfinite(v):
        return "—"
    return f"{Decimal(str(v)).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP):,.{digits}f}"


def _format_percent(v: float) -> str:
    return f"{v:.1f}%"


def _format_count(v: float) -> str:
    return ("-" if v < 0 else "") + _half_up(abs(v), 0)


def _format_number(v: float) -> str:
    return ("-" if v < 0 else "") + _half_up(abs(v), 2)


def _kpi_format_kind(col: str, s: pd.Series, binary_cols: set[str],
                     unit: str | None = None) -> str:
    """Pick a formatter for a numeric column. Returns one of:
    'currency' | 'percent' | 'count' | 'number'. A known unit decides first (semantic layer or a
    symbol in the file): money is currency, °C or days a number; the name rule is the fallback."""
    if col in binary_cols:
        return "percent"
    if unit:
        return "currency" if is_currency(unit) else "number"
    if _money_name(col):
        return "currency"
    if _KPI_PERCENT_RE.search(col):
        return "percent"
    nums = pd.to_numeric(s, errors="coerce").dropna()
    if not nums.empty:
        try:
            if float(nums.min()) >= 0.0 and float(nums.max()) <= 1.0:
                return "percent"
        except Exception:
            pass
    if _KPI_COUNT_RE.search(col) and pd.api.types.is_integer_dtype(s):
        return "count"
    return "number"


def _format_value(v: float, kind: str, unit: str | None = None) -> str:
    """Format a raw number per the inferred kind. Percent assumes the value is
    already on a 0–1 scale and multiplies by 100. `unit`: the currency for a currency, else a
    suffix ('70.62 °C')."""
    if kind == "currency":
        return _format_currency(v, unit if is_currency(unit) else None)
    if kind == "percent":
        return _format_percent(v * 100)
    if kind == "count":
        return _format_count(v)
    return _format_number(v) + (f"\u00a0{unit}" if unit and not is_currency(unit) else "")


def _unit(col: str, contract) -> str | None:
    return next((c.unit for c in (contract.columns if contract else []) if c.name == col), None)


def _pick_primary_metric(
    df: pd.DataFrame, continuous: list[str], id_cols: set[str]
) -> str | None:
    """Pick the 'number that matters'. Name match wins; otherwise highest |mean·std|."""
    candidates = [c for c in continuous if c not in id_cols]
    if not candidates:
        return None
    for c in candidates:
        if _KPI_PRIMARY_RE.search(c):
            return c
    best: str | None = None
    best_score = -1.0
    for c in candidates:
        s = pd.to_numeric(df[c], errors="coerce").dropna()
        if len(s) < 2:
            continue
        try:
            score = abs(float(s.mean()) * float(s.std()))
        except Exception:
            continue
        if score > best_score:
            best, best_score = c, score
    return best


def _pick_top_category(
    df: pd.DataFrame, low_card_cat: list[str], target_col: str | None
) -> str | None:
    """Lowest-cardinality categorical (3-10 unique) that isn't the target."""
    candidates: list[tuple[str, int]] = []
    for c in low_card_cat:
        if c == target_col:
            continue
        try:
            nu = int(df[c].dropna().nunique())
        except Exception:
            continue
        if 3 <= nu <= 10:
            candidates.append((c, nu))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[1])
    return candidates[0][0]


def _comparison_kpi_chi2(
    df: pd.DataFrame,
    target_col: str,
    cat_cols: list[str],
    ordinal_cols: set[str],
    narrative: DataNarrative | None,
) -> KPI | None:
    """Find the categorical column with the highest chi² against the target and
    surface the high-vs-low target rate across its groups."""
    from scipy import stats as scipy_stats

    best_col: str | None = None
    best_chi2 = -1.0
    for c in cat_cols:
        if c == target_col:
            continue
        try:
            ct = pd.crosstab(df[c], df[target_col])
            if ct.shape[0] < 2 or ct.shape[1] < 2:
                continue
            chi2, _, _, _ = scipy_stats.chi2_contingency(ct)
            if float(chi2) > best_chi2:
                best_chi2 = float(chi2)
                best_col = c
        except Exception:
            continue
    if best_col is None:
        return None
    t = _to_01(df[target_col])
    if t is None:
        return None
    grouped = pd.Series(t.values, index=df[best_col]).groupby(level=0).mean().dropna()
    if grouped.shape[0] < 2:
        return None
    g_sorted = ranked(grouped)
    high_name, high_rate = g_sorted.index[0], float(g_sorted.iloc[0])
    low_name, low_rate = g_sorted.index[-1], float(g_sorted.iloc[-1])
    high_label = _humanize_value(high_name, best_col, df, ordinal_cols, narrative)
    low_label = _humanize_value(low_name, best_col, df, ordinal_cols, narrative)
    target_label = _rate_label(target_col, narrative)
    return KPI(
        label=f"{target_label} by {_display(best_col, narrative)}",
        value=f"{high_rate * 100:.1f}% vs {low_rate * 100:.1f}%",
        context=f"{high_label}: {high_rate * 100:.1f}% vs {low_label}: {low_rate * 100:.1f}%",
        recipe=KPIRecipe(kind="comparison_split", target_column=target_col, segment_column=best_col),
    )


def _highest_cv_kpi(
    df: pd.DataFrame,
    continuous: list[str],
    id_cols: set[str],
    binary_cols: set[str],
    narrative: DataNarrative | None,
    contract: DataContract | None = None,
) -> KPI | None:
    """Continuous column with the highest coefficient of variation (std / |mean|).
    Used as the 5th KPI when there's no target to compare against."""
    best: str | None = None
    best_cv = -1.0
    for c in continuous:
        if c in id_cols:
            continue
        s = pd.to_numeric(df[c], errors="coerce").dropna()
        if len(s) < 3:
            continue
        try:
            mean = float(s.mean())
            std = float(s.std())
        except Exception:
            continue
        if mean == 0 or not math.isfinite(mean) or not math.isfinite(std):
            continue
        cv = std / abs(mean)
        if cv > best_cv:
            best, best_cv = c, cv
    if best is None:
        return None
    s = pd.to_numeric(df[best], errors="coerce").dropna()
    unit = _unit(best, contract)
    kind = _kpi_format_kind(best, s, binary_cols, unit)
    mean = float(s.mean())
    std = float(s.std())
    return KPI(
        label=f"{_display(best, narrative)} Variability",
        value=f"CV {best_cv:.2f}",
        context=f"Mean {_format_value(mean, kind, unit)} ± {_format_value(std, kind, unit)}",
        recipe=KPIRecipe(kind="highest_cv", column=best, format_kind=kind, **_unit_fields(kind, unit)),
    )


def _unit_fields(kind: str, unit: str | None) -> dict:
    if not unit:
        return {}
    return {"currency": unit} if kind == "currency" else {"unit": unit}


def pack_kpis(df: pd.DataFrame, contract: DataContract | None,
              full: pd.DataFrame | None = None, window: tuple | None = None,
              cut: tuple = ()) -> list[KPI]:
    """The data's domain-pack tiles (domain_pack: `tile: true`), in the pack's order. The tiles
    are the KPIs the whole data supports (never a 0 for one it can't); under a filter (`full`)
    the strip keeps them, a tile the part can't support shown as '—' with its reason (C5: never
    a silent swap to the generic tiles). One that fails to compute is dropped and traced, and the
    run goes on. Money is in the main currency; other currencies are left out, said in a money
    tile's context (a count keeps every currency: P58-60)."""
    pack = defaults_pack(contract)   # a weak match keeps the generic tiles (and says how it read)
    if pack is None or df is None or df.empty:
        return []
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    keep, currency, other = main_currency(df, roles)
    present = set(row_kinds(df, roles, pack).unique())
    money = currency or next((c.unit for c in contract.columns if is_currency(c.unit) and c.name in
                              money_columns(pack, roles)), None)
    tiles = []
    for k in pack.kpis:
        if not k.tile:
            continue
        try:
            v = measure(df, roles, pack, k.name, full=full, window=window, cut=cut)
            tile = isinstance(v, Measured) if full is None else isinstance(
                measure(full, roles, pack, k.name, window=window), Measured)
        except Exception:   # a pack/data mismatch is a missing tile, never a failed run
            logger.warning("KPI %s failed", k.name, exc_info=True)
            trace_verdict("visualization", VIZ_CARD.version, "kpi_failed")
            continue
        if not tile:
            continue
        kind = {"money": "currency", "percent": "percent", "count": "count"}.get(k.unit, "number")
        unit = money if kind == "currency" else None
        if isinstance(v, Unavailable):   # the part can't support it: said, never a 0 or a gap
            tiles.append(KPI(label=k.label, value=UNAVAILABLE, context=unavailable_words(v, pack, k),
                             recipe=KPIRecipe(kind="pack", kpi=k.name, format_kind=kind,
                                              **_unit_fields(kind, unit)),
                             how=describe_kpi(pack, k.name, roles, present)))
            continue
        v = v.value
        context = currency_note(currency, other, keep.attrs["unnamed"]) \
            if money_kpi(pack, k.name) else ""   # a count keeps every currency (P58-60)
        # a headcount is as of a date, an attrition rate over 12 months to it: the tile says which
        context = "; ".join(x for x in (window_words(pack, df if full is None else full, roles, k.name,
                                                     window),
                                        context) if x)
        if k.state and kind == "percent":   # a book's ratio hides its mix: say the spread
            context = "; ".join(x for x in (_spread(df, roles, pack, k.name), context) if x)
        tiles.append(KPI(label=k.label, value=k.written(_format_value(v, kind, unit)), context=context,
                         recipe=KPIRecipe(kind="pack", kpi=k.name, format_kind=kind,
                                          **_unit_fields(kind, unit)),
                         how=describe_kpi(pack, k.name, roles, present)))
    return tiles[:5] if len(tiles) >= 2 else []   # one tile is no strip: the generic tiles


def _spread(df: pd.DataFrame, roles: dict, pack, name: str) -> str:
    """'highest Credit Card 10.4%, lowest Mortgage 0.0%' over the pack's first overview group the
    data has: a portfolio ratio of 0.5% can hide a product at 10%."""
    group = next((roles[g] for g in pack.overview_groups if g in roles), None)
    v = measure(df, roles, pack, name, by=group) if group else None
    by = v.values[[rankable(k) for k in v.values.index]] if isinstance(v, MeasuredBy) else None
    # (never the pooled bucket; an unavailable spread is no spread: the tile says the value)
    if by is None or len(by) < 2:
        return ""
    order = ranked(by)
    return (f"by {group}: highest {order.index[0]} {order.iloc[0]:.1%}, "
            f"lowest {order.index[-1]} {order.iloc[-1]:.1%}")


def generate_smart_kpis(
    df: pd.DataFrame,
    column_roles: dict,
    query: str = "",
    narrative: DataNarrative | None = None,
    contract: DataContract | None = None,
    full: pd.DataFrame | None = None,
    window: tuple | None = None,
    cut: tuple = (),
) -> list[KPI]:
    """Build up to 5 hero KPIs from a DataFrame and the visualization agent's
    column roles. Works on any dataset: row count + (optional) target rate +
    primary metric + top category + comparison split.

    `narrative` carries LLM-generated column display names + entity nouns
    (built once at ingestion). When absent, helpers fall back to deterministic
    title-casing / keyword detection."""
    if df is None or len(df) == 0:
        return []

    id_cols: set[str] = set(column_roles.get("id_cols") or [])
    binary_cols: set[str] = set(column_roles.get("binary_cols") or [])
    target_col: str | None = column_roles.get("target_col")  # type: ignore[assignment]
    continuous: list[str] = list(column_roles.get("continuous") or [])
    # A measure the layer aggregates (delivery days, a balance) is never a category to split by.
    hinted = {c.name for c in contract.columns if c.aggregation} if contract is not None else set()
    low_card_cat: list[str] = [c for c in column_roles.get("low_card_cat") or [] if c not in hinted]
    high_card_cat: list[str] = [c for c in column_roles.get("high_card_cat") or [] if c not in hinted]
    ordinal_cols: set[str] = set(column_roles.get("ordinal_cols") or [])

    entity_sg, entity_pl = _entity_pair(df.columns, narrative, query, df)

    # Phase 5.7: a domain's own KPIs (net sales, orders, AOV …) replace the generic tiles, which
    # would count order lines as orders, average line amounts and call a share of rows a share
    # of sales.
    if kpis := pack_kpis(df, contract, full, window, cut):
        return kpis

    # KPI 1 — row count, labeled by the detected entity (column count belongs
    # in the briefing tables, not on the KPI strip)
    kpis.append(KPI(
        label=f"Total {entity_pl.title()}",
        value=_format_count(len(df)),
        context=f"{len(df):,} {entity_sg} records",
        recipe=KPIRecipe(kind="row_count"),
    ))

    # KPI 2 — target positive-class rate (never reference raw '0'/'1' values)
    if target_col and target_col in df.columns:
        t = _to_01(df[target_col])
        if t is not None:
            rate = float(t.mean())
            pos_count = int(round(t.sum()))
            total = int(t.shape[0])
            _, pos_phrase = _binary_phrase_pair(target_col, narrative)
            kpis.append(KPI(
                label=_rate_label(target_col, narrative),
                value=f"{rate * 100:.1f}%",
                context=f"{pos_count:,} of {total:,} {entity_pl} {pos_phrase}",
                recipe=KPIRecipe(kind="target_rate", column=target_col),
            ))

    # KPI 3 — primary continuous metric
    # A level (a balance) averaged over every snapshot row is no one's balance: not a tile.
    levels = {c.name for c in (contract.columns if contract else []) if c.aggregation in ("last", "first")}
    continuous = [c for c in continuous if c not in levels]
    primary = _pick_primary_metric(df, continuous, id_cols)
    if primary:
        s = pd.to_numeric(df[primary], errors="coerce").dropna()
        if len(s) >= 2:
            unit = _unit(primary, contract)
            kind = _kpi_format_kind(primary, df[primary], binary_cols, unit)
            mean = float(s.mean())
            mn = float(s.min())
            mx = float(s.max())
            kpis.append(KPI(
                label=f"Avg {_display(primary, narrative)}",
                value=_format_value(mean, kind, unit),
                context=f"Range {_format_value(mn, kind, unit)} – {_format_value(mx, kind, unit)}",
                recipe=KPIRecipe(kind="metric_avg", column=primary, format_kind=kind,
                                 **_unit_fields(kind, unit)),
            ))

    # KPI 4 — top category (humanize ordinal numerics: 3 → "Class 3" or "3rd")
    top_cat = _pick_top_category(df, low_card_cat, target_col)
    if top_cat:
        s = df[top_cat].dropna()
        if not s.empty:
            vc = s.value_counts()
            top_val = vc.index[0]
            share = float(vc.iloc[0]) / float(vc.sum()) * 100
            kpis.append(KPI(
                label=f"Top {_display(top_cat, narrative)}",
                value=_humanize_value(top_val, top_cat, df, ordinal_cols, narrative),
                context=f"{share:.1f}% of {entity_pl}",
                recipe=KPIRecipe(kind="top_cat", column=top_cat),
            ))

    # KPI 5 — comparison split (target ⊥ cat) OR highest-CV continuous
    if target_col:
        comp_pool = [c for c in low_card_cat + high_card_cat if c != target_col]
        comp = _comparison_kpi_chi2(df, target_col, comp_pool, ordinal_cols, narrative)
        if comp:
            kpis.append(comp)
    else:
        cv = _highest_cv_kpi(df, continuous, id_cols, binary_cols, narrative, contract)
        if cv:
            kpis.append(cv)

    # De-dupe by label in case heuristics collide; trim to 5.
    seen: set[str] = set()
    unique: list[KPI] = []
    for k in kpis:
        if k.label in seen:
            continue
        seen.add(k.label)
        unique.append(k)
    for k in unique:
        k.how = _kpi_how(k.recipe, len(df))
    return unique[:5]


def _kpi_how(r: KPIRecipe | None, n: int) -> str:
    """The tile's computation in words (Phase 5: every number says how it was made)."""
    if r is None:
        return ""
    return {
        "row_count": f"Count of all {n:,} rows after cleaning.",
        "target_rate": f"Share of rows where {r.column} is the positive value.",
        "metric_avg": f"Mean of {r.column} over its non-missing rows.",
        "top_cat": f"Most frequent value of {r.column}, and its share of rows.",
        "comparison_split": f"{r.target_column} rate in the highest and lowest {r.segment_column} "
                            "group (the column that separates it most, by chi-square).",
        "highest_cv": f"Coefficient of variation (std / |mean|) of {r.column}, the most variable "
                      "measure.",
    }.get(r.kind, "")


def kpi_mismatches(kpis: list[KPI], df: pd.DataFrame, eda: dict | None = None,
                   contract: DataContract | None = None) -> list[str]:
    """Labels of tiles whose number doesn't match the data: each is recomputed from its recipe on
    this frame, and an average must also match the report's own statistics (eda_summary)."""
    bad = []
    pack = ({t.recipe.kpi: t.value for t in pack_kpis(df, contract)}
            if any(k.recipe and k.recipe.kind == "pack" for k in kpis) else {})
    for k in kpis:
        r = k.recipe
        if r is None:
            continue
        col = r.column
        try:
            if r.kind == "pack":
                ok = pack.get(r.kpi) == k.value
            elif r.kind == "row_count":
                ok = k.value == _format_count(len(df))
            elif r.kind == "target_rate":
                ok = k.value == f"{float(_to_01(df[col]).mean()) * 100:.1f}%"
            elif r.kind == "metric_avg":
                mean = float(pd.to_numeric(df[col], errors="coerce").dropna().mean())
                ok = k.value == _format_value(mean, r.format_kind or "number", r.currency or r.unit)
                stated = ((eda or {}).get(col) or {}).get("mean")
                if ok and isinstance(stated, (int, float)) and mean:
                    ok = abs(float(stated) - mean) <= 0.005 * abs(mean)
            elif r.kind == "top_cat":
                vc = df[col].dropna().value_counts()
                top = vc.index[0]
                ok = k.context.startswith(f"{float(vc.iloc[0]) / float(vc.sum()) * 100:.1f}%") and (
                    str(top) in k.value or k.value == _humanize_value(top, col, df, set(), None))
            elif r.kind == "comparison_split":
                g = ranked(pd.Series(_to_01(df[r.target_column]).values, index=df[r.segment_column])
                           .groupby(level=0).mean().dropna())
                ok = k.value == f"{g.iloc[0] * 100:.1f}% vs {g.iloc[-1] * 100:.1f}%"
            else:   # highest_cv
                s = pd.to_numeric(df[col], errors="coerce").dropna()
                ok = k.value == f"CV {float(s.std()) / abs(float(s.mean())):.2f}"
        except Exception:
            ok = False
        if not ok:
            bad.append(k.label)
    return bad


# ── PROMPT-6: dashboard generator with layout hints + color consistency ─────

def _build_color_map(df: pd.DataFrame, column_roles: dict) -> dict[str, str]:
    """Stable value→hex map shared by every chart in the dashboard so that
    'Region A' is always blue, target 'Yes' is always green, etc. Two scopes:
    target values get semantic colors (green/red); top categorical values get
    palette assignment by frequency."""
    cmap: dict[str, str] = {}

    target = column_roles.get("target_col")
    if target and target in df.columns:
        pos = _positive_value(df, target)
        for v in df[target].dropna().unique():
            cmap[str(v)] = _POSITIVE if str(v) == str(pos) else _NEGATIVE

    cat_pool = list(column_roles.get("low_card_cat") or [])
    if cat_pool:
        top_cat = cat_pool[0]
        if top_cat in df.columns:
            vc = df[top_cat].dropna().value_counts()
            for i, v in enumerate(vc.index):
                sv = str(v)
                if sv not in cmap:
                    cmap[sv] = _PALETTE[i % len(_PALETTE)]
    return cmap


def _colors_for_values(values, color_map: dict[str, str]) -> list[str]:
    """Resolve a sequence of category values to consistent hex colors. Values
    not in the map fall through to the Tableau-10 palette in order."""
    out: list[str] = []
    palette_idx = 0
    for v in values:
        sv = str(v)
        if sv in color_map:
            out.append(color_map[sv])
        else:
            out.append(_PALETTE[palette_idx % len(_PALETTE)])
            palette_idx += 1
    return out


def _build_donut(
    df: pd.DataFrame, col: str, color_map: dict[str, str],
    narrative: DataNarrative | None = None, *, ctx: "VizContext | None",
) -> ChartConfig | None:
    """Donut composition: each slice = a category value, sized by share."""
    s = count_rows(df, getattr(ctx, "contract", None), col, getattr(ctx, "full", None))[0][col].dropna()
    if s.empty:
        return None
    vc = s.value_counts().head(7)
    if vc.empty:
        return None
    total = float(vc.sum())
    values = [str(k) for k in vc.index]
    data = [
        {"name": v, "value": int(c), "pct": round(int(c) / total * 100, 1)}
        for v, c in zip(values, vc.values)
    ]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.DONUT,
        title=f"{_display(col, narrative)} Breakdown",
        data=data,
        x_key="name",
        y_keys=["value"],
        colors=_colors_for_values(values, color_map),
        x_label=None,
        y_label=None,
        show_legend=True,
        source_finding="composition_donut",
        layout_hint="half_width",
    )


def _build_horizontal_bar_top_n(
    df: pd.DataFrame, col: str, color_map: dict[str, str],
    narrative: DataNarrative | None = None, *, ctx: "VizContext | None",
) -> ChartConfig | None:
    """Horizontal bar of the top categories by count — works when cardinality
    is too high for a donut but still useful (8-15 unique values)."""
    s = count_rows(df, getattr(ctx, "contract", None), col, getattr(ctx, "full", None))[0][col].dropna()
    if s.empty:
        return None
    vc = s.value_counts().head(15)
    if vc.empty:
        return None
    values = [str(k) for k in vc.index]
    data = [{col: v, "count": int(c)} for v, c in zip(values, vc.values)]
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.HORIZONTAL_BAR,
        title=f"{_display(col, narrative)} Breakdown",
        data=data,
        x_key=col,
        y_keys=["count"],
        colors=_colors_for_values(values, color_map),
        x_label=_display(col, narrative),
        y_label="Count",
        show_legend=False,
        source_finding="composition_horizontal_bar",
        layout_hint="half_width",
    )


def _build_stacked_bar_normalized(
    df: pd.DataFrame, cat_col: str, target: str,
    narrative: DataNarrative | None = None, *, ctx: "VizContext | None",
) -> ChartConfig | None:
    """Composition stack: each bar = one category value, segments = target
    values, normalized to 100%. Lets the reader compare composition across
    categories at a glance."""
    sub = count_rows(df, getattr(ctx, "contract", None), cat_col, getattr(ctx, "full", None))[0][[cat_col, target]].dropna()
    if sub.empty or sub[cat_col].nunique() < 2 or sub[target].nunique() < 2:
        return None

    ct = pd.crosstab(sub[cat_col], sub[target], normalize="index") * 100
    if ct.empty:
        return None

    # Sort categories numerically when possible, otherwise alphabetically.
    numeric_sort = _sort_key_for(ct.index)
    if numeric_sort is not None:
        ct = ct.sort_index(key=lambda idx: idx.map(numeric_sort))
    else:
        ct = ct.sort_index()
    ct = ct.head(10)

    # PROMPT-6 fix 2: humanize target value labels (0 → 'Did not survive', etc).
    target_labels = _target_value_to_label(df, target)
    target_values = [str(v) for v in ct.columns]
    y_keys = [target_labels.get(v, v) for v in target_values]

    rows: list[dict] = []
    for cat_value, series in ct.iterrows():
        rec: dict = {cat_col: str(cat_value)}
        for tv, pct in zip(target_values, series.values):
            rec[target_labels.get(tv, tv)] = round(float(pct), 1)
        rows.append(rec)

    # Colors aligned to the humanized y_keys via target_colors (raw value → hex).
    target_colors = _target_color_map(df, target)
    colors = [target_colors.get(tv, _PALETTE[i % len(_PALETTE)]) for i, tv in enumerate(target_values)]

    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.BAR,
        title=f"{_display(target, narrative)} Composition by {_display(cat_col, narrative)}",
        data=rows,
        x_key=cat_col,
        y_keys=y_keys,
        colors=colors,
        x_label=_display(cat_col, narrative),
        y_label="Share (%)",
        show_legend=True,
        source_finding="composition_stacked",
        value_format="percent",
        layout_hint="half_width",
    )


def _build_correlation_heatmap(
    df: pd.DataFrame, numeric_cols: list[str],
    narrative: DataNarrative | None = None,
) -> ChartConfig | None:
    """Pairwise Pearson correlations as a true heatmap matrix. Triggered only
    when more than four numeric columns exist so the grid is informative. The
    frontend's HeatmapView reads `data` as a flat list of {row, col, value} and
    pivots it into an HTML table colored by value."""
    cols = [c for c in numeric_cols if c in df.columns]
    if len(cols) < 5:
        return None
    corr = df[cols].apply(pd.to_numeric, errors="coerce").corr().fillna(0)
    if corr.empty:
        return None
    # PROMPT-6 fix 1: flat row/col/value records — frontend pivots into a grid.
    data = []
    for ci in corr.index:
        for cj in corr.columns:
            r = float(corr.loc[ci, cj])
            data.append({
                "row": _display(str(ci), narrative),
                "col": _display(str(cj), narrative),
                "value": round(r, 3),
            })
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.HEATMAP,
        title="Correlation Heatmap",
        data=data,
        x_key="col",
        y_keys=["row"],
        colors=[],
        x_label=None,
        y_label=None,
        show_legend=False,
        source_finding="correlation_heatmap",
        layout_hint="full_width",
    )


def _rank_continuous_by_target_assoc(
    df: pd.DataFrame, target: str, continuous: list[str]
) -> list[str]:
    """Order continuous columns by absolute point-biserial correlation with the
    binary target. Higher = stronger separation between target classes."""
    t = _to_01(df[target])
    if t is None:
        return continuous
    scored: list[tuple[str, float]] = []
    for col in continuous:
        try:
            v = pd.to_numeric(df[col], errors="coerce")
            r = t.corr(v)
            if pd.notna(r):
                scored.append((col, abs(float(r))))
        except Exception:
            continue
    scored.sort(key=lambda x: x[1], reverse=True)
    return [c for c, _ in scored]


def _humanize_title(title: str, narrative: DataNarrative | None) -> str:
    """Replace raw column-name tokens in a chart title with their narrative
    display names. Chart titles are deterministic Python strings (not
    LLM-generated prose), so a pure casing fix like 'revenue' → 'Revenue' is
    safe and desired — we only skip the swap when raw and display are byte-
    for-byte identical."""
    if not title or not narrative or not narrative.column_display_names:
        return title
    out = title
    for raw, display in sorted(
        narrative.column_display_names.items(),
        key=lambda kv: len(kv[0]), reverse=True,
    ):
        if not raw or raw == display:
            continue
        out = re.sub(rf"\b{re.escape(raw)}\b", display, out, flags=re.IGNORECASE)
    return out


def _insight_title_for_target_rate(
    chart: ChartConfig, base_title: str
) -> str:
    """Augment a target-rate-by-category chart title with the top group's rate:
    'Survival Rate by Class — 1st Highest at 63%'."""
    if not chart.data or len(chart.y_keys) != 1:
        return base_title
    y = chart.y_keys[0]
    try:
        rows = [r for r in chart.data if isinstance(r.get(y), (int, float))]
        if not rows:
            return base_title
        top = max(rows, key=lambda r: r[y])
        return f"{base_title} — {top[chart.x_key]} Highest at {top[y]:.1f}%"
    except Exception:
        return base_title


def _insight_title_for_breakdown(
    chart: ChartConfig, base_title: str
) -> str:
    """Augment a donut / value-count title with the top share:
    'Region Breakdown — South Leads at 28%'."""
    if not chart.data:
        return base_title
    try:
        if chart.chart_type == ChartType.DONUT and chart.data[0].get("pct") is not None:
            top = max(chart.data, key=lambda r: r["pct"])
            return f"{base_title} — {top['name']} Leads at {top['pct']:.0f}%"
        # Count-based bar: derive share from total.
        count_key = chart.y_keys[0] if chart.y_keys else "count"
        total = sum(float(r.get(count_key, 0) or 0) for r in chart.data)
        if total <= 0:
            return base_title
        top = max(chart.data, key=lambda r: float(r.get(count_key, 0) or 0))
        pct = float(top.get(count_key, 0) or 0) / total * 100
        return f"{base_title} — {top[chart.x_key]} Leads at {pct:.0f}%"
    except Exception:
        return base_title


def generate_dashboard_charts(
    df: pd.DataFrame,
    column_roles: dict,
    query: str = "",
    narrative: DataNarrative | None = None,
    ctx: "VizContext | None" = None,
) -> list[ChartConfig]:
    """Build a varied, insight-driven dashboard for any dataset shape.

    Priority order:
      1. Target-driven (rate by cat, distribution by target)
      2. Time series (auto-granularity, optional grouping)
      3. Composition (donut / horizontal-bar / stacked-bar)
      4. Relationship (scatter, correlation heatmap)
      5. Single-variable fallback (only when <4 charts so far)

    Every chart carries a layout_hint ('half_width' / 'full_width') and shares
    a global color_map so categorical values render consistently across charts.
    """
    ctx = ctx or build_context(df, narrative=narrative)
    pack = defaults_pack(ctx.contract) if ctx.contract is not None else None
    if pack and has_spell(pack, {r: c for r, c in ctx.contract.roles.items() if c in df.columns}):
        # spell data (people over time): a generic count, donut or histogram counts rows (spells,
        # person-months) and puts one person's pay on a birth-month axis; the pack's charts count
        # people (Domain 5 audit)
        return []
    target: str | None = column_roles.get("target_col")  # type: ignore[assignment]
    # Phase 5: a measure (`units` 1-8) is never a category axis.
    cat_pool: list[str] = [
        c for c in (list(column_roles.get("low_card_cat") or []) + list(column_roles.get("binary_cols") or []))
        if c != target and c not in ctx.measures
    ]
    continuous: list[str] = list(column_roles.get("continuous") or [])
    # The headline measure: the planned metric, else an outcome-like name, else the first.
    planned = [c for c in (ctx.task.target_metrics if ctx.task else []) if c in continuous]
    primary = next(iter(planned), None) or next(
        (c for c in continuous if _KPI_PRIMARY_RE.search(c)), continuous[0] if continuous else None)
    datetime_cols: list[str] = list(column_roles.get("datetime_cols") or [])
    ordinal_cols: set[str] = set(column_roles.get("ordinal_cols") or [])
    numeric_cols = [
        c for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c]) and c not in (column_roles.get("id_cols") or [])
    ]

    color_map = _build_color_map(df, column_roles)
    target_colors = _target_color_map(df, target) if target else {}
    charts: list[ChartConfig] = []

    # A measure the question names comes first, as its distribution (`units` 1-8 included).
    for c in [m for m in (ctx.task.target_metrics if ctx.task else []) if m in ctx.measures][:2]:
        ch = _build_histogram(df, c)
        if ch:
            ch.x_label = c
            charts.append(ch)

    # When the user's query asks about time/trends, surface the time-series
    # chart ahead of the target-by-cat block instead of after.
    wants_time = (
        bool(datetime_cols) and bool(continuous)
        and any(k in query.lower() for k in _TIME_KEYWORDS)
    )
    if wants_time:
        ch = month_line(df, datetime_cols[0], primary, ctx)
        if ch:
            ch.layout_hint = "full_width"
            charts.append(ch)

    # ── Priority 1: target-driven ─────────────────────────────────────────
    if target:
        ranked_cats = _ranked_categoricals_by_target_separation(df, target, cat_pool)
        for c in ranked_cats[:3]:
            ch = _build_target_rate_by_cat(df, c, target, ctx=ctx)
            if ch:
                base = ch.title
                ch.title = _insight_title_for_target_rate(ch, base)
                ch.layout_hint = "half_width"
                charts.append(ch)
                if len(charts) >= 8:
                    return charts

        ranked_cont = _rank_continuous_by_target_assoc(df, target, continuous)
        for c in ranked_cont[:2]:
            ch = _build_continuous_split_by_target(df, c, target, target_colors)
            if ch:
                ch.layout_hint = "half_width"
                charts.append(ch)
                if len(charts) >= 8:
                    return charts

    # ── Priority 2: time series (skip if already pushed up by `wants_time`) ─
    if datetime_cols and continuous and not wants_time:
        ch = month_line(df, datetime_cols[0], primary, ctx)
        if ch:
            ch.layout_hint = "full_width"
            charts.append(ch)
            if len(charts) >= 8:
                return charts

    # ── Priority 3: composition ──────────────────────────────────────────
    used_cats = {ch.x_key for ch in charts}
    composition_cat = next(
        (c for c in (column_roles.get("low_card_cat") or []) if c != target and c not in used_cats),
        None,
    )
    if composition_cat is None and cat_pool:
        composition_cat = cat_pool[0]
    composition_cat = composition_cat if composition_cat not in ctx.measures else None
    if composition_cat:
        nu = int(df[composition_cat].dropna().nunique())
        ch: ChartConfig | None = None
        if 3 <= nu <= 7:
            ch = _build_donut(df, composition_cat, color_map, narrative, ctx=ctx)
        elif 8 <= nu <= 15:
            ch = _build_horizontal_bar_top_n(df, composition_cat, color_map, narrative, ctx=ctx)
        if ch:
            ch.title = _insight_title_for_breakdown(ch, ch.title)
            charts.append(ch)

    # 3b: stacked composition by target
    if target and cat_pool and len(charts) < 8:
        # Pick a cat we haven't used as the x-axis yet, prefer low cardinality.
        used = {ch.x_key for ch in charts}
        stack_cat = next((c for c in cat_pool if c not in used), None)
        if stack_cat:
            ch = _build_stacked_bar_normalized(df, stack_cat, target, narrative, ctx=ctx)
            if ch:
                charts.append(ch)

    # ── Priority 4: relationships ────────────────────────────────────────
    if len(charts) < 8 and len(continuous) >= 2:
        pair = _best_correlated_pair(entity_rows(df, ctx.contract if ctx else None), continuous)
        if pair:
            ch = oriented_scatter(df, pair[0], pair[1], ctx)
            if ch:
                ch.layout_hint = "half_width"
                charts.append(ch)

    if len(charts) < 8 and len(numeric_cols) > 4:
        ch = _build_correlation_heatmap(entity_rows(df, ctx.contract if ctx else None), numeric_cols,
                                        narrative)
        if ch:
            charts.append(ch)

    # ── Priority 5: single-variable fallback ─────────────────────────────
    if len(charts) < 4:
        used_x = {ch.x_key for ch in charts}
        if continuous:
            primary = next((c for c in continuous if c not in used_x), None)
            if primary:
                ch = _build_histogram(df, primary)
                if ch:
                    ch.layout_hint = "half_width"
                    charts.append(ch)
        if cat_pool:
            top_cat = next((c for c in cat_pool if c not in used_x), None)
            if top_cat:
                ch = _build_value_counts(df, top_cat, ordinal=top_cat in ordinal_cols, ctx=ctx)
                if ch:
                    ch.layout_hint = "half_width"
                    charts.append(ch)

    # Hard cap. Keep at most ONE standalone histogram (split-by-target counts separately).
    standalone_hist = [c for c in charts if c.chart_type == ChartType.HISTOGRAM and c.source_finding == "distribution"]
    if len(standalone_hist) > 1:
        keep = standalone_hist[0].id
        charts = [
            c for c in charts
            if not (c.chart_type == ChartType.HISTOGRAM and c.source_finding == "distribution" and c.id != keep)
        ]

    # PROMPT-6: humanize titles using narrative display names ('product_category'
    # → 'Product Category'). Done as a post-pass so the existing chart builders
    # don't need to know about the narrative.
    for ch in charts:
        ch.title = _humanize_title(ch.title, narrative)
        _profile_rationale(ch, ctx)

    return charts[:8]


def _profile_rationale(ch: ChartConfig, ctx: VizContext) -> None:
    """Rationale for a data-profile chart (overview with no findings to show). Row-count charts
    go to the Data tab: they describe the table, not an answer."""
    target = ctx.roles.get("target_col")
    src, x0 = ch.source_finding, ch.x_label or ch.x_key
    title = ch.title.lower()
    col = next((c for c in ctx.df.columns if c == ch.x_key or c == x0 or
                _display(c, ctx.narrative) == x0), None) or next(   # a donut is keyed "name"
        (c for c in ctx.df.columns if title.startswith((str(c).lower(),
                                                         _display(c, ctx.narrative).lower()))),
        ch.x_key)
    if src == "time_series" and ch.rationale:
        _why(ch, ctx, "profile:trend", "The main measure over time, totalled per month for an "
             f"additive measure and averaged for a rate. {ch.rationale.reason}".strip(), ch.rationale.x, ch.rationale.y,
             ch.rationale.aggregation, ch.rationale.n_rows, code=ch.rationale.code)
    elif src == "target_rate_by_cat" and target:
        for row in ch.data:   # Wilson CI from each bar's rate and n
            rate, n = row[ch.y_keys[0]] / 100, row.get("n", 0)
            ci = _ci(pd.Series([1] * round(rate * n) + [0] * (n - round(rate * n))), "mean", True) if n else None
            if ci:
                row[f"{ch.y_keys[0]}__ci"] = ci
        ch.error_key = "__ci"
        _why(ch, ctx, "profile:outcome_rate", f"The outcome ({target}) is a 0/1 flag, so each bar "
             f"is its rate (%) in that {col}; whiskers are 95% Wilson intervals. Bars above the "
             "overall rate are green.", col, target, "mean", int(ctx.df[[col, target]].dropna().shape[0]),
             code=f"df.groupby({col!r})[{target!r}].mean() * 100")
    elif src == "continuous_split_by_target" and target:
        col = next((c for c in ctx.df.columns if ch.title.lower().startswith(str(c).lower())), col)
        _why(ch, ctx, "profile:distribution_by_outcome", f"How {col} is distributed for each "
             f"{target} value.", col, "count", "count", int(ctx.df[col].notna().sum()), split=target,
             code=f"df.groupby({target!r})[{col!r}].value_counts(bins=...)")
    elif src == "scatter" and ch.rationale:
        _why(ch, ctx, "profile:relationship", f"The most correlated pair of measures; "
             f"{ch.rationale.reason}.", ch.rationale.x, ch.rationale.y, "none", ch.rationale.n_rows,
             code=ch.rationale.code)
    elif src == "correlation_heatmap":
        rows = entity_rows(ctx.df, ctx.contract)   # the rows the matrix was computed on
        _why(ch, ctx, "profile:correlation_matrix", "Pearson r for every pair of numeric columns.",
             "numeric columns", "pearson r", "none", len(rows),
             code="df.corr(numeric_only=True)" if rows is ctx.df else
             "entity_rows(df, contract).corr(numeric_only=True)  # one row per account: its latest snapshot")
    elif src == "distribution":
        col = ch.x_label if ch.x_label in ctx.df.columns else col
        if ch.title.startswith(str(col)):
            ch.title = _display(col, ctx.narrative) + ch.title[len(str(col)):]
        _why(ch, ctx, "profile:distribution", f"How {col} is distributed.", col, "count", "count",
             int(ctx.df[col].notna().sum()) if col in ctx.df.columns else len(ctx.df),
             code=f"np.histogram(df[{col!r}].dropna())")
    else:   # value counts, donut, top-N composition, stacked composition: describe the table
        ch.placement = "data"
        stacked = src == "composition_stacked" and target
        rows, left = count_rows(ctx.df, ctx.contract, col, ctx.full) if col in ctx.df.columns \
            else (ctx.df, "")   # the rows the builder counted, and what it left out (D7-19)
        _why(ch, ctx, "profile:row_count", f"How many rows fall in each {col}" +
             (f", split by {target}." if stacked else ".") + (f" {left}" if left else ""),
             col, "count", "count", len(rows),
             split=target if stacked else None, code=f"df[{col!r}].value_counts()")


# ── Last-resort fallback (DataContract only, no df available) ────────────────

def _contract_fallback_charts(contract: DataContract, frame_present: bool = False,
                              df: pd.DataFrame | None = None) -> list[ChartConfig]:
    """When the DataFrame isn't available (e.g. resume failure), draw at least
    one chart from contract metadata so the UI isn't empty."""
    charts: list[ChartConfig] = []
    # a column blank by the file's layout (an end date of someone still employed, a Debit on a
    # credit row) is not missing: THE layout rule (domain_pack.layout_blanks), with the frame
    from domain_pack import layout_blanks, marker_columns
    if df is not None:   # the frame's own missing share, less its layout blanks
        layout = set(layout_blanks(df, contract))
        null_data = [{"label": str(c), "count": round(float(df[c].isna().mean() * 100), 1)}
                     for c in df.columns if df[c].isna().any() and c not in layout]
    else:   # no frame: the contract's, less the blanks a contract alone can tell (markers)
        layout = set(marker_columns(pack_for(contract.domain) if contract.domain else None,
                                    contract.roles or {}))
        null_data = [{"label": c.name, "count": round(c.null_pct, 1)}
                     for c in contract.columns if c.null_pct > 0 and c.name not in layout]
    if null_data:
        charts.append(ChartConfig(
            id=str(uuid.uuid4()),
            chart_type=ChartType.HORIZONTAL_BAR,
            title="Missing values by column (%)",
            data=sorted(null_data, key=lambda x: x["count"], reverse=True)[:12],
            x_key="label",
            y_keys=["count"],
            colors=[_NEUTRAL_TEAL],
            x_label="Column",
            y_label="Missing %",
            show_legend=False,
            source_finding="contract_fallback",
            placement="data",
            rationale=ChartRationale(
                rule="profile:missing_values", reason=("No other chart passed the chart checks, so "
                if frame_present else "The data frame was not available, so ") + "this shows the "
                "share of missing values per column from the data contract.",
                x="column", y="missing %", aggregation="none", n_rows=contract.row_count,
                code="df.isna().mean() * 100"),
        ))
    return charts


# ── PROMPT-10: briefing-table extras ─────────────────────────────────────────

def compute_briefing_extras(
    df: pd.DataFrame, column_roles: dict, contract: "DataContract | None" = None
) -> dict:
    """Compute the per-column quality + descriptive-stats inputs that the
    chat briefing tables render. Returns plain Python types (str/int/float/list)
    so the caller can drop the dict directly onto AnalysisFindings."""
    if df is None or len(df) == 0:
        return {}

    out: dict = {}

    # nunique per column
    unique_counts: dict[str, int] = {}
    sample_values: dict[str, list] = {}
    for col in df.columns:
        try:
            s = df[col].dropna()
            unique_counts[str(col)] = int(s.nunique())
            sample_values[str(col)] = [_safe_sample(v) for v in s.head(3).tolist()]
        except Exception:
            continue
    out["unique_counts"] = unique_counts
    out["sample_values_per_col"] = sample_values
    # Phase 5.5: units from the semantic layer or the file ($ → USD), so the UI never guesses money.
    out["column_units"] = {c.name: c.unit for c in (contract.columns if contract else []) if c.unit}
    for c in (contract.columns if contract else []):   # the KPI name rule, sent: one decision
        if c.is_metric and c.name not in out["column_units"] and _money_name(c.name):
            out["column_units"][c.name] = "USD"

    # Skewness per numeric column
    skew: dict[str, float] = {}
    for col in df.columns:
        if not pd.api.types.is_numeric_dtype(df[col]):
            continue
        try:
            sk = float(df[col].dropna().skew())
            if math.isfinite(sk):
                skew[str(col)] = round(sk, 3)
        except Exception:
            pass
    out["skewness"] = skew

    # Pre-cleaning missing % from the contract (null_pct was captured at
    # ingestion before the cleaner ran).
    if contract is not None:
        out["pre_cleaning_missing_pct"] = {
            c.name: round(float(c.null_pct), 2) for c in contract.columns
        }

    # Target column + per-column Pearson r with target. _to_01 handles both
    # numeric {0,1} and string binary targets.
    target_col = column_roles.get("target_col")
    out["target_col"] = target_col
    corrs: dict[str, float] = {}
    if target_col and target_col in df.columns:
        df = entity_rows(df, contract)   # snapshot data: one row per account (shown on the dashboard)
        t = _to_01(df[target_col])
        if t is not None:
            for col in df.columns:
                if col == target_col or not pd.api.types.is_numeric_dtype(df[col]):
                    continue
                try:
                    r = pd.to_numeric(df[col], errors="coerce").corr(t)
                    if pd.notna(r):
                        corrs[str(col)] = round(float(r), 3)
                except Exception:
                    pass
    out["target_correlations"] = corrs

    # Roles summary: column → role label. Frontend uses this to filter the
    # descriptive-stats table to continuous columns only.
    roles_summary: dict[str, str] = {}
    for role in (
        "id_cols", "binary_cols", "low_card_cat", "high_card_cat",
        "continuous", "datetime_cols", "ordinal_cols", "skip_cols",
    ):
        for col in column_roles.get(role) or []:
            # First match wins so we get a single primary role per column.
            roles_summary.setdefault(str(col), role)
    out["column_roles_summary"] = roles_summary

    return out


def _safe_sample(v):
    """Coerce a sample value to a JSON-serializable primitive."""
    if v is None:
        return None
    if isinstance(v, (str, int, float, bool)):
        # Strip very long strings for the preview (sample values are tooltips).
        if isinstance(v, str) and len(v) > 80:
            return v[:80] + "…"
        return v
    # Datetime, numpy scalars, etc — stringify defensively.
    try:
        return str(v)
    except Exception:
        return None


# ── Chart policy (Phase 5 Visualization): one chart per finding, why, and the lint ──────────
# An analyst's chart choice is a lookup from what the finding is to what shows it:
# trend → line over calendar months; comparison → bars of the metric with 95% CIs (means/rates);
# relationship → scatter, driver on x; unusual values → histogram with the fences marked.
# Every chart leaves through finalize_charts: lint, then repair or drop (agent's charts) or
# warn (the user's charts). Rationale is built here from what was computed, never by a model.

_OUTCOME_NAME = re.compile(
    r"(?i)(revenue|sales|profit|margin|income|convert|churn|retain|retention|surviv|default|"
    r"fraud|target|outcome|label)")
_GENERIC_COLORS = {c.lower() for c in _PALETTE} | {_NEUTRAL_TEAL.lower(), "#6366f1"}
_MAX_SUMMARY = 6
_MAX_SERIES = 8
_AGG_WORD = {"sum": "Total", "mean": "Average", "count": "Number of", "median": "Median",
             "min": "Minimum", "max": "Maximum", "last": "Period-end total",
             "first": "Period-start total"}
_LINT_NOTE = {
    "pie_non_additive": "A pie shows parts of a whole, and an average is not one; bars compare "
                        "these values more accurately.",
    "pie_too_many_slices": "More than 5 slices are hard to compare; a bar chart reads more "
                           "accurately.",
    "measure_on_category_axis": "This axis is a measured quantity; a histogram shows its "
                                "distribution better than one bar per value.",
    "outcome_on_x": "The outcome usually goes on the vertical axis, with its driver on x.",
    "too_many_series": "More than 8 series are hard to tell apart.",
    "line_over_unordered": "A line implies an order; these categories have none, so bars fit "
                           "better.",
    "missing_axis_label": "An axis has no label.",
    "empty_chart": "There is no data to plot for this choice.",
    "dual_axis": "Two value axes on one chart invite false comparisons.",
}


@dataclass
class VizContext:
    """Everything chart selection reads (ADR-0001 context builder). No prompt: nothing to render."""
    df: pd.DataFrame
    roles: dict
    measures: set[str]
    date: str | None
    task: AnalysisTask | None = None
    findings: AnalysisFindings | None = None
    evidence: dict[str, Evidence] = field(default_factory=dict)
    narrative: DataNarrative | None = None
    contract: DataContract | None = None   # semantic-layer hints: how a column aggregates (5.5)
    # The whole data when `df` is a filtered part of it (a dashboard filter): a ratio with none of
    # its rows in the part is 0, not unknown (compute_kpi's `full`)
    full: pd.DataFrame | None = None
    # A dashboard date range on spell data: the window spell KPIs are measured over (never a row
    # cut: rows hired in H1 are not the people employed in H1); (lo, hi) ISO dates
    window: tuple | None = None
    # the columns a dashboard part was filtered by: a protected one makes it a protected group
    cut: tuple = ()


def measure_columns(df: pd.DataFrame, roles: dict) -> set[str]:
    """Numeric quantities: continuous columns plus small integer measures (`units` 1-8), but not
    ordinal codes (`Pclass`), flags or ids. A measure is never a category axis."""
    ordinal = set(roles.get("ordinal_cols") or [])
    small = {c for c in roles.get("low_card_cat") or []
             if pd.api.types.is_numeric_dtype(df[c]) and c not in ordinal}
    return set(roles.get("continuous") or []) | small


def build_context(df: pd.DataFrame, task: AnalysisTask | None = None,
                  findings: AnalysisFindings | None = None,
                  narrative: DataNarrative | None = None,
                  contract: DataContract | None = None) -> VizContext:
    roles = classify_columns(df)
    dates = list(roles.get("datetime_cols") or [])
    # With a contract, its time axis (never a birth date; one rule with answers and the trend);
    # without one, the first datetime column.
    date = time_axis(contract, None, df) if contract is not None else (dates[0] if dates else None)
    # an id is never a measure nor a breakdown (D4-21: 'Line No 10 leads at 33%'): the
    # contract's id decision (values first), one rule with ingestion
    ids = set(contract.id_columns) if contract is not None else set()
    roles = {k: [c for c in v if c not in ids] if isinstance(v, list) and k != "id_cols" else v
             for k, v in roles.items()}
    return VizContext(df=df, roles=roles, measures=measure_columns(df, roles),
                      date=date, task=task, findings=findings,
                      evidence={e.id: e for e in (findings.evidence if findings else [])},
                      narrative=narrative, contract=contract)


def month_agg(s: pd.Series, contract: DataContract | None = None) -> str:
    """The analysis agent's MoM rule: the semantic layer's aggregation when it names the column
    (a balance's last, a reading's mean), else values within 0-1 (rates, flags) by mean, else by
    total."""
    if hint := column_hint(contract, str(s.name)):
        return hint.aggregation
    v = pd.to_numeric(s, errors="coerce").dropna()
    return "mean" if len(v) and v.between(0, 1).all() else "sum"


def _is_flag(s: pd.Series) -> bool:
    v = pd.to_numeric(s, errors="coerce").dropna()
    return len(v) > 0 and set(v.unique()) <= {0, 1}


def pick_outcome(cols: list[str], ctx: VizContext) -> tuple[str | None, str]:
    """Which of a relationship's columns is the outcome (y), and why."""
    planned = [c for c in (ctx.task.target_metrics if ctx.task else []) if c in cols]
    for c in planned:
        if _OUTCOME_NAME.search(c):
            return c, f"{c} is the planned metric and names a business outcome"
    target = ctx.roles.get("target_col")
    if target in cols:
        return target, f"{target} is the dataset's outcome column"
    named = [c for c in cols if _OUTCOME_NAME.search(c)]
    if len(named) == 1:
        return named[0], f"{named[0]} names a business outcome"
    return None, "neither column is marked as the outcome, so the order is the analysis order"


def _label(metric: str, agg: str, ctx: VizContext) -> str:
    if agg == "count":
        return "Rows"
    disp = _display(metric, ctx.narrative)
    if agg == "mean" and _is_flag(ctx.df[metric]):
        return f"{_rate_label(metric, ctx.narrative)} (%)"
    unit = next((c.unit for c in (ctx.contract.columns if ctx.contract else []) if c.name == metric
                 and c.unit), None)
    word = _AGG_WORD.get(agg, agg.title())
    # "Total Charges" summed is "Total charges", never "Total total charges"
    label = disp if disp.lower().startswith(word.lower() + " ") else \
        f"{word} {disp.lower() if agg == 'count' else disp}"
    return f"{label} ({unit})" if unit else label


def _why(chart: ChartConfig, ctx: VizContext | None, rule: str, reason: str, x: str, y: str,
         agg: str, n: int, ids: list[str] | None = None, code: str = "",
         split: str | None = None) -> ChartConfig:
    ids = [i for i in (ids or []) if ctx is None or i in ctx.evidence]
    levels = [ctx.evidence[i].confidence for i in ids] if ctx else []
    conf = min(levels, key=["low", "medium", "high"].index) if levels else None
    chart.rationale = ChartRationale(rule=rule, reason=reason, x=x, y=y, split=split,
                                     aggregation=agg, n_rows=int(n), evidence_ids=ids, code=code,
                                     confidence=conf)
    return chart


def _ci(s: pd.Series, agg: str, rate: bool) -> list[float] | None:
    """95% CI as [minus, plus] around the plotted value: Wilson for a 0/1 rate, t for a mean,
    none for totals and counts (no sampling error to show). `rate` is the column's (_is_flag on
    all its values), never one bar's: a team whose FTE are all 1.0 is no 100% rate (live check)."""
    v = pd.to_numeric(s, errors="coerce").dropna()
    n = len(v)
    if agg != "mean" or n < 2:
        return None
    if rate:
        p, z = float(v.mean()), 1.96
        centre = (p + z * z / (2 * n)) / (1 + z * z / n)
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        return [round(max(p - (centre - half), 0) * 100, 3), round(max(centre + half - p, 0) * 100, 3)]
    half = float(scipy_stats.t.ppf(0.975, n - 1) * v.std(ddof=1) / math.sqrt(n))
    return [round(half, 4), round(half, 4)] if math.isfinite(half) else None


def group_bars(df: pd.DataFrame, x: str, metric: str, agg: str, ctx: VizContext,
               split: str | None = None, top: int = 15) -> ChartConfig | None:
    """Bars of agg(metric) per x (one bar per split value inside each x), zero baseline, 95% CI
    for means and rates, n per bar. Sorted by value unless x has a natural order."""
    if agg == "pct":
        agg = "mean"
    # a domain's money: the rows its tiles count; a count per x: the counted records (D7-19)
    df, _ = count_rows(df, ctx.contract, x, ctx.full) if agg == "count" \
        else rows_for(df, ctx.contract, metric, ctx.full)
    level = None
    if agg not in ("last", "first") and not split:   # a level's mean: the answer's rows (utils)
        try:
            df = level_rows(df, metric, ctx.contract)
        except LevelUnavailable:
            return None
    if agg in ("last", "first"):   # a balance by group: each account's latest snapshot, added up
        hint = level = column_hint(ctx.contract, metric)
        if hint and x == hint.aggregation_time:
            return None   # a level over its own time is a line's job (month_line), not bars
        try:
            df, agg = latest_rows(df, metric, ctx.contract), "sum"
        except LevelUnavailable:   # its account column is gone: no chart beats a wrong total
            return None
    cols = [x, metric] + ([split] if split else [])
    if any(c not in df.columns for c in cols):
        return None
    from domain_pack import average_entity
    if agg == "mean" and (per := average_entity(ctx.contract, metric)) and per in df.columns:
        # an average per claim (Pack.average_per): each claim's total in each bar, then their
        # mean, n and CI over claims (agents.utils.aggregate gives the same value)
        df = df.assign(**{metric: pd.to_numeric(df[metric], errors="coerce")}).groupby(
            [*cols[:1], *cols[2:], per], dropna=True)[metric].sum(min_count=1).reset_index()
    # a column by itself (a count of Status by Status) is selected once: twice is a frame (P58-63)
    sub = df[list(dict.fromkeys(cols))].copy()
    sub[metric] = pd.to_numeric(sub[metric], errors="coerce")
    sub = sub.dropna()
    if sub.empty or sub[x].nunique() < 2 and not split:
        return None
    rate = agg == "mean" and _is_flag(sub[metric])
    scale = 100.0 if rate else 1.0
    order = ranked(sub.groupby(x)[metric].agg(agg))
    natural = _sort_key_for(order.index)   # numeric labels (1, 2, 3) keep their order
    keys = sorted(order.index[:top], key=natural) if natural else list(order.index[:top])
    series = [None] if not split else list(sub[split].value_counts().index[:_MAX_SERIES])
    data, any_ci = [], False
    for k in keys:
        row: dict = {x: str(k)}
        for sv in series:
            part = sub[(sub[x] == k) & ((sub[split] == sv) if split else True)][metric]
            name = metric if sv is None else str(sv)
            if part.empty:
                continue
            row[name] = round(float(part.agg(agg)) * scale, 4)
            row[f"{name}__n"] = int(len(part))
            if (ci := _ci(part, agg, rate)) is not None:
                row[f"{name}__ci"], any_ci = ci, True
        data.append(row)
    y_keys = [metric] if not split else [str(s) for s in series]
    disp_x = _display(x, ctx.narrative)
    title = f"{_label(metric, agg, ctx).replace(' (%)', '')} by {disp_x}" + (
        f" and {_display(split, ctx.narrative)}" if split else "")
    groupby = f"[{x!r}, {split!r}]" if split else repr(x)
    return ChartConfig(
        id=str(uuid.uuid4()),
        chart_type=ChartType.BAR if len(keys) <= 8 else ChartType.HORIZONTAL_BAR,
        title=title, data=data, x_key=x, y_keys=y_keys, colors=[],
        x_label=disp_x, y_label=_label(metric, agg, ctx), show_legend=bool(split),
        source_finding="group_bars", value_format="percent" if rate else "number",
        error_key="__ci" if any_ci else None, split_key=split,
        rationale=ChartRationale(rule="", reason="", x=x, y=metric, split=split, aggregation=agg,
                                 n_rows=len(sub), code=(f"df.groupby({groupby})[{metric!r}].{agg}()" if not level else
                                       f"# each {', '.join(level.aggregation_by)}'s latest snapshot (newest "
                                       f"period), then summed\nlatest_rows(df, {metric!r}).groupby({groupby})"
                                       f"[{metric!r}].sum()")),
    )


def month_line(df: pd.DataFrame, date: str, metric: str, ctx: VizContext,
               split: str | None = None, monthly: bool | None = None) -> ChartConfig | None:
    """agg(metric) per calendar month (per day under ~3 months), one line per split value (top 8
    by rows). Months match the analysis agent's MoM, so the chart shows the reported change."""
    date = time_axis(ctx.contract, metric, df) or date   # a level over its own snapshot time
    cols = [date, metric] + ([split] if split else [])
    if any(c not in df.columns for c in cols):
        return None
    agg = month_agg(df[metric], ctx.contract)
    hint = column_hint(ctx.contract, metric) if agg in ("last", "first") else None
    if hint:
        monthly = True   # staggered snapshots: a day holds only some accounts, a month all
    extra = [c for c in ([*hint.aggregation_by, hint.aggregation_time] if hint else [])
             if c and c in df.columns and c not in cols]
    df, kept = rows_for(df, ctx.contract, metric, ctx.full)   # a domain's money: the rows its tiles count
    sub = df[cols + extra].copy()
    sub[date] = pd.to_datetime(sub[date], format="mixed", errors="coerce")
    sub[metric] = pd.to_numeric(sub[metric], errors="coerce")
    sub = sub.dropna(subset=cols)
    if sub.empty:
        return None
    if monthly is None:   # a month-over-month finding always gets months
        monthly = (sub[date].max() - sub[date].min()).days >= 90
    note = ""
    if monthly and partial_last_month(sub[date]):   # never compare a partial month with a full one
        cut = sub[date].dt.to_period("M").max()
        note = (f"{cut.strftime('%b %Y')} is left out: the data ends "
                f"{sub[date].max():%d %b %Y}, so that month is incomplete.")
        sub = sub[sub[date].dt.to_period("M") < cut]
    if monthly and (runout := runout_months(ctx.contract)) and not sub.empty:   # still arriving
        since = sub[date].dt.to_period("M").max() - runout + 1
        note += (f" {since.strftime('%b %Y')} on is left out: records for those months are still "
                 f"arriving (about {runout} months after the period).")
        sub = sub[sub[date].dt.to_period("M") < since]
    period = sub[date].dt.to_period("M" if monthly else "D").astype(str)
    rate = agg == "mean" and _is_flag(sub[metric])
    scale = 100.0 if rate else 1.0
    keys = [None] if not split else list(sub[split].value_counts().index[:_MAX_SERIES])
    try:
        table = aggregate(sub, [period] + ([sub[split]] if split else []), metric, agg,
                          ctx.contract, over_time=True) * scale
    except LevelUnavailable:
        return None
    # a domain's convention (retail, strong match): other data keeps calendar-month sums
    weekly = monthly and agg == "sum" and defaults_pack(ctx.contract) is not None \
        and weekly_cadence(sub[date])
    if weekly:   # weekly flows: a month is its average week, as the reported MoM (4 vs 5 weeks)
        weeks = sub[date].groupby(period).nunique()
        table = table.div(weeks, level=0) if split else table / weeks.reindex(table.index)
    if split:
        table = table.unstack()[keys]
    if len(table) < 2:
        return None
    data = []
    for p, v in table.iterrows() if split else table.items():
        row = {"period": str(p)}
        if split:
            row.update({str(k): round(float(v[k]), 4) for k in keys if pd.notna(v[k])})
        else:
            row[metric] = round(float(v), 4)
        data.append(row)
    step = "month" if monthly else "day"
    by = f", per {_display(split, ctx.narrative)}" if split else ""
    freq = "M" if monthly else "D"
    groupby = f"[_period, {split!r}]" if split else "_period"
    label = _label(metric, agg, ctx) + (" (average week)" if weekly else "")
    if weekly:
        note = (note + " " if note else "") + "Weekly data: each month is its average week " \
            "(months have 4 or 5 week-endings)."
    return ChartConfig(
        id=str(uuid.uuid4()), chart_type=ChartType.LINE,
        title=f"{label.replace(' (%)', '')} by {step}{by}",
        data=data, x_key="period", y_keys=[metric] if not split else [str(k) for k in keys],
        colors=[], x_label=step.title(), y_label=label,
        show_legend=bool(split), source_finding="time_series", split_key=split,
        value_format="percent" if rate else "number", layout_hint="full_width",
        rationale=ChartRationale(
            rule="", reason=" ".join(x for x in (note, kept) if x), x=date, y=metric, split=split,
            aggregation=agg, n_rows=len(sub),
            code=("# rows: " + kept + "\n" if kept else "")
                 + f"_period = pd.to_datetime(df[{date!r}], format='mixed').dt.to_period({freq!r}); "
                 + (f"df.groupby({groupby})[{metric!r}].{agg}()" + (
                     f" / df.groupby(_period)[{date!r}].nunique()" if weekly else "") if not hint else
                    f"df.sort_values({date!r}).groupby([{groupby}, *{hint.aggregation_by!r}])"
                    f"[{metric!r}].{agg}().groupby(level=0).sum()   # each entity's {agg}, summed")),
    )


def fence_histogram(df: pd.DataFrame, col: str, ctx: VizContext, k: float = 3.0) -> ChartConfig | None:
    """Full-range histogram (no tail clipping: the tail is the point) with the Tukey fences
    Q1 - k·IQR and Q3 + k·IQR marked, and the count beyond them in the title."""
    if col not in df.columns:
        return None
    df, _ = rows_for(df, ctx.contract, col, ctx.full)   # the rows its tiles count (a voided claim's -$442 out)
    s = pd.to_numeric(df[col], errors="coerce").dropna()
    if len(s) < 4:
        return None
    q1, q3 = float(s.quantile(0.25)), float(s.quantile(0.75))
    lo, hi = q1 - k * (q3 - q1), q3 + k * (q3 - q1)
    counts, edges = np.histogram(s, bins=max(_sturges_bins(len(s)), 20))
    fmt = _bin_label_formatter(col, s)
    data = [{"bin": fmt(edges[i]), "count": int(counts[i])} for i in range(len(counts))]

    def bin_of(v: float) -> str:
        return data[int(min(max(np.searchsorted(edges, v, side="right") - 1, 0), len(data) - 1))]["bin"]

    refs = [{"axis": "x", "value": bin_of(hi), "label": f"Q3 + {k:g}×IQR = {hi:,.2f}"}]
    if lo > float(s.min()):
        refs.insert(0, {"axis": "x", "value": bin_of(lo), "label": f"Q1 − {k:g}×IQR = {lo:,.2f}"})
    n_out = int(((s < lo) | (s > hi)).sum())
    disp = _display(col, ctx.narrative)
    return ChartConfig(
        id=str(uuid.uuid4()), chart_type=ChartType.HISTOGRAM,
        title=f"{n_out} unusual {disp.lower()} value{'s' if n_out != 1 else ''} " + (
            f"outside {lo:,.2f} – {hi:,.2f}" if lo > float(s.min()) else f"above {hi:,.2f}"),
        data=data, x_key="bin", y_keys=["count"], colors=[], x_label=disp, y_label="Rows",
        show_legend=False, source_finding="anomaly", reference_lines=refs,
        rationale=ChartRationale(
            rule="", reason="", x=col, y="count", aggregation="count", n_rows=len(s),
            code=f"q1, q3 = df[{col!r}].quantile([.25, .75]); "
                 f"df[{col!r}].between(q1 - {k:g}*(q3-q1), q3 + {k:g}*(q3-q1))"),
    )


def oriented_scatter(df: pd.DataFrame, a: str, b: str, ctx: VizContext) -> ChartConfig | None:
    """Scatter of a relationship with the driver on x and the outcome on y."""
    if a == b or any(c not in df.columns or not pd.api.types.is_numeric_dtype(df[c]) for c in (a, b)):
        return None   # a relationship needs two different numeric columns
    outcome, why = pick_outcome([a, b], ctx)
    x, y = (b, a) if outcome == a else (a, b)
    df = entity_rows(df, ctx.contract)   # snapshot data: one point per account (its r = the finding's)
    chart = _build_scatter(df, x, y)
    if chart is None:
        return None
    chart.colors = []
    chart.x_label, chart.y_label = _display(x, ctx.narrative), _display(y, ctx.narrative)
    n = int(df[[x, y]].dropna().shape[0])
    r = df[x].corr(df[y]) if pd.api.types.is_numeric_dtype(df[x]) and pd.api.types.is_numeric_dtype(df[y]) else None
    chart.title = f"{chart.y_label} vs {chart.x_label}" + (f" (r = {r:.2f})" if r is not None and pd.notna(r) else "")
    return _why(chart, None, "", why, x, y, "none", n,
                code=f"df[[{x!r}, {y!r}]].dropna().sample(min(n, 500), random_state=42)")


def _finding_chart(kind: str, ctx: VizContext, ids: list[str], *args) -> ChartConfig | None:
    df = ctx.df
    if kind == "trend":
        metric, split, claim = args
        chart = month_line(df, ctx.date, metric, ctx, split, monthly=True) if ctx.date else None
        rule, reason = ("trend→line", f"A trend is change over time; one line per {split} shows "
                        f"which moved. {claim}") if split else (
            "trend→line", f"A trend is change over time. {claim}")
    elif kind == "segment":
        x, metric, agg, split = args
        chart = group_bars(df, x, metric, agg, ctx, split)
        if chart and agg == "count":   # rows per group describe the table, not an answer
            chart.placement = "data"
        rule = "segment→bars"
        reason = (f"Compares {agg} {metric} across {x}" + (f", one bar per {split} inside each "
                  f"{x}, so the comparison holds within every {x}" if split else "")
                  + ("; whiskers are 95% confidence intervals" if agg in ("mean", "pct") else
                     "; totals have no sampling error, so no interval") + ".")
    elif kind == "test":
        x, metric = args
        chart = group_bars(df, x, metric, "mean", ctx)
        rule, reason = "test→group means", (f"The test compares mean {metric} between {x} groups;"
                                            " bars show each mean with its 95% CI.")
    elif kind == "correlation":
        a, b = args
        chart = oriented_scatter(df, a, b, ctx)
        rule = "correlation→scatter"
        # The outcome's why (chart.rationale.reason) is appended below.
        reason = "A relationship between two measures is a scatter, with the driver on x;"
    else:   # anomaly
        (col,) = args
        chart = fence_histogram(df, col, ctx)
        rule, reason = "anomaly→histogram", ("Unusual values sit in the tail of the distribution; "
                                             "the lines mark the Tukey fences (Q ± 3×IQR).")
    if chart is None or chart.rationale is None:
        return None
    r = chart.rationale
    chart.title = _finding_title(kind, chart, ctx, args) or chart.title
    reason = f"{reason} {r.reason}".strip()   # e.g. a partial last month left out
    return _why(chart, ctx, rule, reason, r.x, r.y, r.aggregation, r.n_rows, ids, r.code, r.split)


def _month_name(period: str) -> str:
    try:
        return pd.Period(period).strftime("%b %Y")
    except Exception:
        return period


def _finding_title(kind: str, chart: ChartConfig, ctx: VizContext, args: tuple) -> str | None:
    """A title that states the finding, from the plotted numbers (never from model prose)."""
    d, r = chart.data, chart.rationale
    disp = _display(r.y, ctx.narrative) if r.y in ctx.df.columns else r.y
    if kind == "trend" and len(d) >= 2:
        keys = chart.y_keys
        moves = {k: (d[-1].get(k), d[-2].get(k)) for k in keys}
        moves = {k: (a / b - 1) * 100 for k, (a, b) in moves.items()
                 if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b}
        if not moves:
            return None
        k = max(moves, key=lambda m: abs(moves[m]))
        who = f"{disp} for {r.split} {k}" if r.split else disp
        verb = "rose" if moves[k] > 0 else "fell" if moves[k] < 0 else "held"
        return (f"{who} {verb} {abs(moves[k]):.1f}% in {_month_name(d[-1]['period'])} "
                f"vs {_month_name(d[-2]['period'])}")
    if kind in ("segment", "test") and not r.split and len(d) >= 2:
        y = chart.y_keys[0]
        ranked = sorted((row for row in d if isinstance(row.get(y), (int, float))
                         and rankable(row.get(r.x))), key=lambda row: -row[y])
        if len(ranked) < 2:
            return None
        fmt = (lambda v: f"{v:.1f}%") if chart.value_format == "percent" else (lambda v: f"{v:,.2f}")
        top, low = ranked[0], ranked[-1]
        return (f"{_label(r.y, r.aggregation, ctx).replace(' (%)', '')} by "
                f"{_display(r.x, ctx.narrative)}: {top[r.x]} highest ({fmt(top[y])}), "
                f"{low[r.x]} lowest ({fmt(low[y])})")
    return None


def charts_for_findings(ctx: VizContext) -> list[ChartConfig]:
    """One chart per finding, in the order the plan asked for its kind (then analysis order)."""
    f, task = ctx.findings, ctx.task
    if f is None:
        return []
    cols = set(ctx.df.columns)
    jobs: dict[str, list[tuple]] = {k: [] for k in ("trend", "segment", "correlation", "anomaly", "test")}

    by_col: dict[str, list] = {}
    for t in f.trends:
        if t.column in cols:
            by_col.setdefault(t.column, []).append(t)
    split = next((s for s in (task.segments if task else []) if s in cols), None)
    def tid(t) -> str:   # build_evidence's trend id
        return f"trend:{t.column}" + (f" ({t.segment})" if t.segment else "") + f":{t.period}"

    for col, ts in by_col.items():
        per_seg = [t for t in ts if t.segment]
        overall = [t for t in ts if not t.segment]
        if per_seg and split:
            top = max(per_seg, key=lambda t: abs(t.pct_change))
            claim = f"{top.segment} changed {top.pct_change:+.1f}% {top.period or 'last period'}."
            jobs["trend"].append(((col, split, claim), [tid(t) for t in per_seg]))
        for t in overall:
            claim = f"{col} changed {t.pct_change:+.1f}% {t.period or 'last period'}."
            jobs["trend"].append(((col, None, claim), [tid(t)]))

    seen: set[tuple] = set()
    for s in sorted(f.segments, key=lambda s: "|" not in s.segment_column):   # stratified first
        parts = [c for c in s.segment_column.split("|") if c]
        if not parts or any(c not in cols for c in parts) or s.metric_column not in cols \
                or s.aggregation == "ratio":   # ponytail: a derived rate can't be re-aggregated
            continue                           # from the frame; chart its results when needed
        x, sp = (parts[1], parts[0]) if len(parts) >= 2 else (parts[0], None)
        seen.add((parts[0], s.metric_column))
        agg = effective_agg(ctx.contract, s.metric_column, s.aggregation) or "mean"   # a level: current
        jobs["segment"].append(((x, s.metric_column, agg, sp),
                                [segment_id(s.segment_column, s.metric_column, s.aggregation, s.label)]))
    for i, t in enumerate(f.statistical_tests):
        if not task or not task.target_metrics or not task.segments:
            continue
        x, metric = task.segments[0], task.target_metrics[0]
        if x not in cols or metric not in cols:
            continue
        if (x, metric) in seen:   # already charted as a comparison: cite the test there
            for args, ids in jobs["segment"]:
                if args[0] == x and args[1] == metric or args[3] == x and args[1] == metric:
                    ids.append(f"test:{i}")
                    break
            continue
        seen.add((x, metric))
        jobs["test"].append(((x, metric), [f"test:{i}"]))
    for key in f.correlations:
        a, _, b = key.partition("__")
        if a in cols and b in cols:
            jobs["correlation"].append(((a, b), [f"corr:{key}"]))
    for col in dict.fromkeys(a.column for a in f.anomalies):
        if col in cols:
            jobs["anomaly"].append(((col,), [f"anom:{col}"]))

    order = {"trend": "trend", "segmentation": "segment", "correlation": "correlation",
             "anomaly": "anomaly", "hypothesis": "test"}
    asked = [order[t.value if hasattr(t, "value") else t] for t in (task.analysis_types if task else [])
             if (t.value if hasattr(t, "value") else t) in order]
    kinds = list(dict.fromkeys(asked + list(jobs)))
    # Within a kind, findings about the plan's first metric come first; across kinds, take turns,
    # so a full overview shows its trend, comparison, relationship and outliers, not six bars.
    rank = {m: i for i, m in enumerate(task.target_metrics if task else [])}
    for kind in kinds:
        jobs[kind].sort(key=lambda job: min((rank[a] for a in job[0] if a in rank), default=len(rank)))
    queues = [list(jobs[k]) for k in kinds]
    charts: list[ChartConfig] = []
    while any(queues) and len(charts) < _MAX_SUMMARY:
        for kind, queue in zip(kinds, queues):
            if queue and len(charts) < _MAX_SUMMARY:
                args, ids = queue.pop(0)
                try:
                    chart = _finding_chart(kind, ctx, ids, *args)
                except Exception:   # one malformed finding costs its chart, never the report
                    logger.warning("chart for %s finding skipped", kind, exc_info=True)
                    trace_verdict("visualization", VIZ_CARD.version, f"chart_error:{kind}")
                    chart = None
                if chart:
                    charts.append(chart)
    return charts


def _repair(chart: ChartConfig, label: str, ctx: VizContext) -> ChartConfig | None:
    """The deterministic fix for one lint rule, or None to drop the chart."""
    r = chart.rationale
    if label == "missing_axis_label":
        chart.x_label = chart.x_label or (_display(r.x, ctx.narrative) if r else chart.x_key)
        chart.y_label = chart.y_label or (_label(r.y, r.aggregation, ctx) if r and r.y in ctx.df.columns
                                          else "Rows")
        return chart
    if label in ("pie_too_many_slices", "pie_non_additive"):
        chart.chart_type = ChartType.HORIZONTAL_BAR
        if r:
            r.reason += " Shown as bars: a pie only works for up to 5 parts of a whole."
        return _repair(chart, "missing_axis_label", ctx)
    if label == "line_over_unordered":
        chart.chart_type = ChartType.BAR
        return chart
    if label == "too_many_series":
        totals = {k: sum(float(d.get(k) or 0) for d in chart.data) for k in chart.y_keys}
        keep = sorted(chart.y_keys, key=lambda k: -abs(totals[k]))[:_MAX_SERIES]
        chart.y_keys = [k for k in chart.y_keys if k in keep]
        if r:
            r.reason += f" Showing the {_MAX_SERIES} largest series."
        return chart
    if label == "outcome_on_x" and len(chart.y_keys) == 1:
        x, y = chart.x_key, chart.y_keys[0]
        chart.x_key, chart.y_keys = y, [x]
        chart.x_label, chart.y_label = chart.y_label, chart.x_label
        if r:
            r.x, r.y = y, x
        return chart
    if label == "measure_on_category_axis" and r and r.x in ctx.df.columns:
        hist = _build_histogram(ctx.df, r.x)
        if hist is None:
            return None
        hist.colors, hist.placement = [], chart.placement
        return _why(hist, ctx, "distribution→histogram",
                    f"{r.x} is a measured quantity, so its distribution is a histogram.",
                    r.x, "count", "count", int(ctx.df[r.x].notna().sum()), r.evidence_ids,
                    f"np.histogram(df[{r.x!r}].dropna())")
    return None   # empty_chart, dual_axis: nothing honest to repair


_SWAP_FREE = {ChartType.SCATTER, ChartType.HISTOGRAM, ChartType.HEATMAP, ChartType.COMPOSED}


def swap_options(chart: ChartConfig) -> list[ChartType]:
    """Chart types a user can switch to on the spot without misleading: bars ↔ horizontal bars,
    a line only over an ordered x, a pie/donut only for ≤ 5 additive parts. Mirrors
    frontend ChartRenderer swapOptions()."""
    if chart.chart_type in _SWAP_FREE:
        return []
    xs = [d.get(chart.x_key) for d in chart.data]
    ordered = chart.x_key == "period" or bool(xs) and all(_sort_key_for([x]) for x in xs)
    agg = chart.rationale.aggregation if chart.rationale else None
    parts = len(chart.y_keys) == 1 and len(chart.data) <= 5 and agg in ("sum", "count")
    opts = [ChartType.BAR, ChartType.HORIZONTAL_BAR] + ([ChartType.LINE] if ordered else []) \
        + ([ChartType.DONUT, ChartType.PIE] if parts else [])
    return opts if chart.chart_type in opts else [chart.chart_type, *opts]


def _personal_axis(chart: ChartConfig, ctx: VizContext) -> bool:
    """A chart grouped or split by a personal-data column (an employee's name): it shows people,
    whatever its values (Domain 5 audit: 'Tenure by Employee Name')."""
    pii = set(ctx.contract.pii_columns) if ctx.contract is not None else set()
    split = chart.rationale.split if chart.rationale else None
    return bool(pii) and chart.chart_type != ChartType.SCATTER and (chart.x_key in pii or split in pii)


def _without_small_cells(chart: ChartConfig, ctx: VizContext) -> ChartConfig | None:
    """The chart less its bars for protected groups under 11 people (domain_pack.protected_groups,
    the rule every by-group number reads): one place every chart builder's bars pass. None when
    nothing is left."""
    from domain_pack import protected_groups
    r = chart.rationale
    if ctx.contract is None or r is None or not r.x or r.x not in ctx.df.columns or r.x != chart.x_key \
            or chart.chart_type in (ChartType.SCATTER, ChartType.LINE):
        return chart
    split = r.split if r.split and r.split in ctx.df.columns else None
    hide = protected_groups(ctx.df, ctx.contract, [r.x, split] if split else r.x, r.y or "",
                            chart.title or "", ctx.cut)
    if not hide:
        return chart
    if split:   # a split chart loses its small cells (a series value with its __n and __ci),
        cells = {(str(h[0]), str(h[1])) for h in hide if isinstance(h, tuple)}   # never the bar
        def series(k) -> str:   # 'Female__n' → 'Female' (a value may itself hold '__')
            return str(k).removesuffix("__n").removesuffix("__ci")
        rows = [{k: v for k, v in row.items() if (str(row.get(chart.x_key)), series(k)) not in cells}
                for row in chart.data]
        rows = [row for row in rows if set(row) - {chart.x_key}]   # a bar left with no values
        kept = {series(k) for row in rows for k in row}
        ys = [i for i, y in enumerate(chart.y_keys) if y in kept]   # colours follow their series
        colors = [chart.colors[i] for i in ys] if len(chart.colors or []) == len(chart.y_keys) else chart.colors
        return chart.model_copy(update={"data": rows, "y_keys": [chart.y_keys[i] for i in ys],
                                        "colors": colors}) if rows else None
    else:
        gone = {str(h) for h in hide}
        rows = [row for row in chart.data if str(row.get(chart.x_key)) not in gone]
    return chart.model_copy(update={"data": rows}) if rows else None


def finalize_charts(charts: list[ChartConfig], ctx: VizContext,
                    user_chosen: bool = False) -> list[ChartConfig]:
    """Every chart passes here before it leaves the backend. Agent-chosen charts are repaired or
    dropped until they lint clean (a trace line per drop); a chart the user chose is drawn as
    asked, with a note per lint objection. Generic palette colours become [] (theme decides)."""
    out = []
    for chart in charts:
        if chart.colors and all(c.lower() in _GENERIC_COLORS for c in chart.colors):
            chart.colors = []
        if _personal_axis(chart, ctx):   # people's names on an axis: never a chart
            trace_verdict("visualization", VIZ_CARD.version, "dropped:personal_axis")
            continue
        chart = _without_small_cells(chart, ctx)
        if chart is None:
            trace_verdict("visualization", VIZ_CARD.version, "dropped:small_cells")
            continue
        if chart.rationale is None:
            if not user_chosen:
                trace_verdict("visualization", VIZ_CARD.version, "no_rationale")
                continue
            _why(chart, ctx, "user:choice", "Drawn as you asked.", chart.x_key,
                 (chart.y_keys or [""])[0], "?", len(chart.data))
        scatter = chart.chart_type == ChartType.SCATTER
        outcome = pick_outcome([chart.x_key, *chart.y_keys], ctx)[0] if scatter else None
        labels = chart_lint(chart.model_dump(mode="json"), ctx.measures, outcome)
        if user_chosen:
            chart.lint_warnings = [_LINT_NOTE.get(lb, lb) for lb in labels]
            out.append(chart)
            continue
        for _ in range(3):
            if not labels or chart is None:
                break
            chart = _repair(chart, labels[0], ctx)
            if chart is not None:
                labels = chart_lint(chart.model_dump(mode="json"), ctx.measures,
                                    outcome if chart.chart_type == ChartType.SCATTER else None)
        if chart is None or labels:
            trace_verdict("visualization", VIZ_CARD.version, f"dropped:{(labels or ['repair'])[0]}")
            continue
        out.append(chart)
    return out


# ── Public entry point ───────────────────────────────────────────────────────

def _overview_asks(pack, roles: dict[str, str], columns) -> list[tuple[QuestionIntent, TargetedParams]]:
    """The overview's KPI charts: the headline by month and by the first `overview_groups` role
    present, then each other headline KPI by that group. Headlines: the pack's `overview_kpis`
    the data can compute; unset, its first money tile and a state ratio (NPL) by group."""
    can = [k for k in (pack.kpi(n) for n in pack.overview_kpis) if k and computable(pack, k.name, roles)]
    if not pack.overview_kpis:
        money = next((k for k in pack.kpis if k.tile and k.unit == "money"
                      and computable(pack, k.name, roles)), None)
        # a state ratio (NPL, 30+ delinquency) by that group: a book's ratio hides its mix
        ratio = next((k for k in pack.kpis if k.tile and k.state and k.unit == "percent"
                      and computable(pack, k.name, roles)), None)
        can = [money, ratio] if money and ratio else [money] if money else []
    if not can:
        return []
    role = next((r for r in pack.overview_groups if roles.get(r) in columns), None)
    group = roles.get(role) if role else None
    series = [k for k in can if k.name in pack.overview_series] or can[:1]
    asks = [(QuestionIntent.TIME_SERIES, TargetedParams(kpi=k.name, frequency="M")) for k in series]
    if group:   # never a distinct count of the group's own column by it: every bar is 1
        asks += [(QuestionIntent.TOP_N, TargetedParams(kpi=k.name, segment_column=group,
                                                       group_by=group)) for k in can
                 if not (k.den is None and all(t.nunique == role for alt in k.num for t in alt))]
    return asks


def pack_overview_charts(df: pd.DataFrame, ctx: VizContext) -> list[ChartConfig]:
    """A strong-matched domain's overview opens with its headline KPI (the pack's first money
    tile) by month and by its first `overview_groups` role present: the charts its analyst reads
    first. Built by the KPI answers' code (handle_kpi), so a chart and an answer are one number.
    No pack, or a KPI the data can't compute: none for it. A ledger's bridge follows the lines,
    whatever comes after (bridge_chart: None without one)."""
    from agents.targeted_analysis_agent import handle_kpi   # it imports this module

    pack = defaults_pack(ctx.contract)
    asks = _overview_asks(pack, ctx.contract.roles if ctx.contract else {}, df.columns) if pack else []
    out, bridged = [], False
    for intent, params in asks + [(None, None)]:   # the bridge: after the lines, before the groups
        if intent != QuestionIntent.TIME_SERIES and not bridged:
            out += [c for c in [bridge_chart(df, ctx)] if c]
            bridged = True
        if intent is None:
            break
        if ctx.window:   # a dashboard date range on spell data: the KPIs' window
            params = params.model_copy(update={"period_start": ctx.window[0], "period_end": ctx.window[1]})
        try:
            out += handle_kpi(df, params, ctx.contract, ctx, full=ctx.full,
                              intent=intent).chart_configs[:1]
        except Exception:   # a chart the KPI code can't make is left out, never a failed run
            trace_verdict("visualization", "pack", "pack_chart_failed")
    return out


# a bar per bridge step: rises green, falls red, the unsplit rest neutral (fixed per step, so a
# filter that changes the values never moves a colour onto another step)
_BRIDGE_COLORS = {1: _POSITIVE, -1: _NEGATIVE, 0: _NEUTRAL_TEAL}


def bridge_chart(df: pd.DataFrame, ctx: VizContext) -> ChartConfig | None:
    """The stock's bridge over the window (GLOSSARY Bridge): a bar per move the pack measures,
    rises positive, falls negative, then the rest the moves don't split; the opening and closing
    in the title. Every bar is its KPI's tile on the same rows, window and cut (domain_pack.bridge),
    so the bars add up to closing − opening. None without a ledger, or with a step unavailable."""
    from domain_pack import BRIDGE, SIGN, bridge, window, window_words
    pack = defaults_pack(ctx.contract)
    roles = {r: c for r, c in (ctx.contract.roles if ctx.contract else {}).items() if c in df.columns}
    if not pack or not pack.spell:
        return None
    full = df if ctx.full is None else ctx.full
    at = {"full": ctx.full, "window": ctx.window, "cut": tuple(ctx.cut or ())}
    b = bridge(pack, df, roles, BRIDGE, **at)
    w = window(pack, full, roles, ctx.window)
    span = b and window_words(pack, full, roles, b.moves["new"][0].name, ctx.window)
    if not b or not w or not span or w.moves_from >= w.as_of:
        return None   # no month of moves: no bridge (as the story)
    steps = [(k.label, SIGN[m] * v, SIGN[m]) for m, (k, v) in b.moves.items()]
    each = "each bar is its own tile"
    if "expansion" not in b.moves:   # rises and falls of one entity, not split (as the story)
        steps.append((pack.spell.words.unsplit[:1].upper() + pack.spell.words.unsplit[1:], b.rest, 0))
        each = f"each bar but the last ({pack.spell.words.unsplit}: the rest) is its own tile"
    money = main_currency(df, roles)[1]
    title = (f"{pack.spell.words.bridge.format(stock=b.stock.label)}, {span}: "
             f"{_format_currency(b.start, money)} → {_format_currency(b.now, money)}")
    chart = ChartConfig(
        id=str(uuid.uuid4()), chart_type=ChartType.BAR, title=title,
        data=[{"step": s, "value": round(float(v), 2) + 0.0} for s, v, _ in steps],   # never −0
        x_key="step", y_keys=["value"], colors=[_BRIDGE_COLORS[d] for *_, d in steps],
        x_label="Move", y_label=b.stock.label, show_legend=False, source_finding="pack",
        layout_hint="full_width")
    names = [b.opening.name, *(k.name for k, _ in b.moves.values()), b.stock.name]
    return _why(chart, ctx, "pack:bridge→bars",
                f"{b.stock.label} from {w.moves_from:%-d %b %Y} to {w.as_of:%-d %b %Y}: {each}, "
                "and the bars add up to the change between the two dates",
                "step", b.stock.label, "sum", len(df), code=" + ".join(names))


async def run_visualization_agent(session: AnalysisSession) -> list[ChartConfig]:
    """One chart per finding (charts_for_findings), topped up with data-profile charts when there
    are fewer than 4, then linted (finalize_charts). Falls back to contract metadata when the
    frame isn't available (resume failure, etc)."""
    contract = session.data_contract
    if contract is None:
        raise ValueError("DataContract must be present before visualization.")

    df_parquet: bytes | None = session.__dict__.get("_df_parquet")
    try:
        df = read_frame(df_parquet) if df_parquet else pd.DataFrame()
    except Exception:
        df = pd.DataFrame()
    if df.empty:
        return _contract_fallback_charts(contract)

    ctx = build_context(df, session.task_plan, session.analysis_findings, session.narrative,
                        session.data_contract)
    overview = session.task_plan and session.task_plan.question_intent == QuestionIntent.OVERVIEW
    charts = (pack_overview_charts(df, ctx) if overview else []) + charts_for_findings(ctx)
    if len(charts) < 4:
        query = session.task_plan.raw_query if session.task_plan else ""
        shown = {(c.rationale.x, c.rationale.y) for c in charts if c.rationale}
        for ch in generate_dashboard_charts(df, ctx.roles, query=query,
                                            narrative=session.narrative, ctx=ctx):
            if ch.rationale and (ch.rationale.x, ch.rationale.y) in shown:
                continue
            if ch.placement == "summary" and sum(c.placement == "summary" for c in charts) >= _MAX_SUMMARY:
                continue
            charts.append(ch)
    charts = finalize_charts(charts, ctx)
    # the profile fallback keeps a report from an empty chart list (a quality retry costs a
    # paid run); its rationale says why it is shown
    return charts or _contract_fallback_charts(contract, frame_present=True, df=ctx.df)


def build_single_chart(
    df: "pd.DataFrame",
    params: "TargetedParams",
    contract: "DataContract | None" = None,
) -> "ChartConfig":
    """One chart the user asked for (CHART_REQUEST). Deterministic; drawn as asked, with a lint
    note when the choice misleads. Bars and pies aggregate the analysis way: totals for additive
    measures, means for rates; a time x becomes a monthly line's axis."""
    chart_type = params.chart_type or ChartType.BAR
    available = list(df.columns)
    x_key = params.group_by if params.group_by in available else None
    y_keys: list[str] = [params.metric_column] if params.metric_column in available else []
    for col in params.target_columns:
        if col not in available:
            continue
        if x_key is None:
            x_key = col
        elif col not in y_keys:
            y_keys.append(col)

    ctx = build_context(df, contract=contract)
    if x_key is None or not y_keys:
        # Last resort: first non-id column on x, first measure on y.
        id_cols = set(ctx.roles.get("id_cols") or [])
        x_key = x_key or next((c for c in available if c not in id_cols), available[0] if available else "")
        y_keys = y_keys or [next((c for c in available if c in ctx.measures and c != x_key),
                                 available[1] if len(available) > 1 else x_key)]
    y = y_keys[0]
    numeric_y = y in df.columns and pd.api.types.is_numeric_dtype(df[y])
    agg = month_agg(df[y], contract) if numeric_y else "count"

    chart: ChartConfig | None = None
    used: tuple[int, str] | None = None   # (rows, code) when the chart reads other rows than df
    if chart_type == ChartType.SCATTER and numeric_y:
        points = entity_rows(df, contract)   # snapshot data: one point per account
        chart = _build_scatter(points, x_key, y)
        used = (int(points[[x_key, y]].dropna().shape[0]),
                f"df[[{x_key!r}, {y!r}]].dropna()" if points is df else
                f"entity_rows(df, contract)[[{x_key!r}, {y!r}]].dropna()  # latest snapshot per account")
        if chart:
            chart.colors, agg = [], "none"
    elif chart_type == ChartType.HISTOGRAM:
        chart = _build_histogram(df, y if numeric_y else x_key)
        agg = "count"
    elif x_key == ctx.date and numeric_y:
        chart = month_line(df, x_key, y, ctx)
    elif numeric_y:
        chart = group_bars(df, x_key, y, agg, ctx, top=20)
    if chart is None:   # non-numeric y or nothing to aggregate: rows per x, the counted records
        counted = count_rows(df, contract, x_key, ctx.full)[0]   # (D7-19)
        vc = counted[x_key].astype(str).value_counts().head(20)
        used = used or (len(counted), f"df[{x_key!r}].value_counts()")
        chart = ChartConfig(id=str(uuid.uuid4()), chart_type=chart_type, title=f"Rows by {x_key}",
                            data=[{x_key: k, "count": int(v)} for k, v in vc.items()], x_key=x_key,
                            y_keys=["count"], x_label=_display(x_key, None), y_label="Rows",
                            source_finding="user_chart_request")
        agg, y = "count", "count"
    chart.chart_type = chart_type
    chart.source_finding = "user_chart_request"
    chart.error_key = chart.error_key if chart_type in (ChartType.BAR, ChartType.HORIZONTAL_BAR) else None
    r = chart.rationale
    left = count_rows(df, contract, x_key, ctx.full)[1] if agg == "count" else ""   # said (D7-19)
    _why(chart, ctx, "user:chart_request", f"Drawn as you asked: {chart_type.value} of "
         f"{agg if agg not in ('none', 'count') else ''} {y} by {x_key}.".replace("  ", " ")
         + (f" {left}" if left else ""),
         r.x if r else x_key, r.y if r else y, agg,
         r.n_rows if r else used[0] if used else len(df),
         code=r.code if r else used[1] if used else "")
    return finalize_charts([chart], ctx, user_chosen=True)[0]


# ── Dashboard filters (user report 2026-11-03: filtering changed nothing) ──────────────────────

def apply_filters(df: pd.DataFrame, filters: dict) -> pd.DataFrame:
    """The rows a dashboard filter keeps: {column: {kind: equality|in|range|date_range, …}},
    the browser's FilterValue. Values compare as written (domain_pack.as_text: 313.0 is '313');
    a blank cell or an unknown column matches nothing."""
    from domain_pack import as_text
    keep = pd.Series(True, index=df.index)
    for col, f in (filters or {}).items():
        if col not in df.columns:
            return df.iloc[0:0]
        s, kind = df[col], f.get("kind")
        if kind == "equality":
            hit = as_text(s).eq(str(f.get("value")))
        elif kind == "in":
            hit = as_text(s).isin([str(v) for v in f.get("values") or []])
        elif kind == "range":
            n = pd.to_numeric(s, errors="coerce")
            hit = n.between(float(f["min"]), float(f["max"]))
        elif kind == "date_range":   # whole days, wall-clock time (an aware column too)
            t = pd.to_datetime(s, format="mixed", errors="coerce")
            if getattr(t.dt, "tz", None) is not None:
                t = t.dt.tz_localize(None)
            hit = (t >= pd.Timestamp(f["from"])) & (t < pd.Timestamp(f["to"]) + pd.Timedelta(days=1))
        else:
            raise ValueError(f"unknown filter kind {kind!r}")
        keep &= hit & s.notna()
    return df[keep]


def not_a_filter(contract: DataContract | None) -> set[str]:
    """THE columns that are never a dashboard filter (filter_options offers none, filtered_dashboard
    refuses a crafted one): personal data (a date-of-birth range is one person) and ids (one
    record), except an id role a pack declares as a grouping dimension (its overview_groups: a
    store number stays a cross-filter click on its bar). Personal data never: fail closed."""
    if contract is None:
        return set()
    pack = defaults_pack(contract)
    groups = {contract.roles.get(r) for r in (pack.overview_groups if pack else [])} - {None}
    return set(getattr(contract, "pii_columns", None) or []) | (
        set(getattr(contract, "id_columns", None) or []) - groups)


def filter_options(df: pd.DataFrame, contract: DataContract | None) -> dict:
    """The dashboard's filters, from the rows that count (a chain's earlier versions are never
    shown: domain_pack.superseded): {row_count, column_roles, options: [{column, control:
    binary | pills | range | dates, values | min, max | from, to}]}. Values are written as
    apply_filters compares them (as_text). The browser draws these and never reads a row: every
    number under a filter comes from filtered_dashboard."""
    from domain_pack import as_text, superseded
    shown = df[~superseded(df, contract)]
    roles = classify_columns(shown)
    ids = not_a_filter(contract)
    roles = {k: [c for c in v if c not in ids] if isinstance(v, list) else v for k, v in roles.items()}
    options: list[dict] = []

    def values(col: str) -> list[str]:
        return sorted(as_text(shown[col].dropna()).unique().tolist())
    for col in roles.get("binary_cols", []):
        options.append({"column": col, "control": "binary", "values": values(col)})
    for col in roles.get("low_card_cat", [])[:8]:
        options.append({"column": col, "control": "pills", "values": values(col)})
    id_cols = set(getattr(contract, "id_columns", None) or [])
    # an id is never a range (store 101–112 means nothing): a grouping id stays a click on its bar
    for col in [c for c in roles.get("continuous", []) if c not in id_cols][:3]:
        n = pd.to_numeric(shown[col], errors="coerce")
        n = n[np.isfinite(n)]   # an infinite value is no slider end (and no valid JSON)
        if len(n):
            options.append({"column": col, "control": "range", "min": float(n.min()), "max": float(n.max())})
    as_of = _spell_as_of(shown, contract)
    for col in roles.get("datetime_cols", []):
        t = pd.to_datetime(shown[col], format="mixed", errors="coerce").dropna()
        # on spell data a date range is a window ending at the as-of: one wholly after it (a
        # scheduled cancellation's dates) can show nothing, so it is not offered (Domain 6)
        if len(t) and not (as_of is not None and t.min() > as_of):
            options.append({"column": col, "control": "dates", "from": f"{t.min():%Y-%m-%d}",
                            "to": f"{t.max():%Y-%m-%d}"})
    return {"row_count": int(len(shown)), "column_roles": roles, "options": options}


def _spell_as_of(df: pd.DataFrame, contract: DataContract | None):
    """The spell as-of of data a pack reads as spells, else None."""
    from domain_pack import has_spell, pack_for, spell_as_of
    pack = pack_for(contract.domain) if contract is not None else None
    roles = {r: c for r, c in (contract.roles.items() if contract else []) if c in df.columns}
    return spell_as_of(pack, df, roles) if pack and has_spell(pack, roles) else None


def _chart_key(c: ChartConfig):
    """Which rebuilt chart a stored chart is: its rule, axes and the key its rows carry (a donut's
    rows are {name, value}, a bar's {column, count}: post-Domain-5 audit, donuts went blank).
    Never the chart type: the user can switch it (chart_feedback), and a filter can turn
    horizontal bars into bars."""
    r = c.rationale
    return (r.rule, r.x, r.y, r.aggregation, r.split, c.x_key) if r else None


def _spell_window_filters(df: pd.DataFrame, contract: DataContract | None,
                          filters: dict) -> tuple[dict, tuple | None]:
    """(row filters, window): on spell data a date range on one of the pack's date roles is the
    spell KPIs' window (people employed in H1 are not the rows hired in H1), never a row cut."""
    pack = defaults_pack(contract) if contract is not None else None
    roles = {r: c for r, c in (contract.roles if contract else {}).items() if c in df.columns}
    if not pack or not has_spell(pack, roles):
        return filters, None
    dates = {roles[r] for r, x in pack.roles.items() if x.kind == "date" and r in roles}
    span = {c: f for c, f in (filters or {}).items() if c in dates and f.get("kind") == "date_range"}
    if not span:
        return filters, None
    # several ranges (hired in H1, left in Q3): their intersection, never one of them silently
    lo = max(pd.Timestamp(f["from"]) for f in span.values())
    hi = min(pd.Timestamp(f["to"]) for f in span.values())
    if hi < lo:   # ranges that don't overlap: nothing, never a one-day window
        return {"__none__": {"kind": "equality", "value": "\x00"}}, None
    return {c: f for c, f in filters.items() if c not in span}, (lo.strftime("%Y-%m-%d"),
                                                                 hi.strftime("%Y-%m-%d"))


def _protected_part(df: pd.DataFrame, part: pd.DataFrame, contract: DataContract | None,
                    window: tuple | None = None, cut: tuple = ()) -> bool:
    """A filtered part that is itself a protected group (women, one ethnicity) of fewer than 11
    people (domain_pack.people_in): a small cell, shown as nothing. Pay of a small part that is
    not a protected group is hidden tile by tile (compute_kpi), its headcount kept."""
    from domain_pack import people_in, protected_cut
    from guardrails import SMALL_CELL
    pack = pack_for(contract.domain) if contract else None
    if not pack or not pack.protected_roles or part.empty:
        return False
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    return protected_cut(cut, roles, pack) and \
        people_in(part, roles, pack, True, df, window) < SMALL_CELL


def filtered_dashboard(df: pd.DataFrame, contract: DataContract | None, charts: list[ChartConfig],
                       filters: dict, query: str = "",
                       narrative: DataNarrative | None = None) -> dict:
    """A dashboard under filters, by the functions that built it (one definition: a domain pack's
    tiles and KPI charts need its rules, which only the server has). {charts: {chart id: data}
    for every chart rebuilt from the filtered rows (a chart from the model's findings can't be:
    it keeps its pill), tiles: {label: value}, rows: n, suppressed}. On patient data a part of
    fewer than 11 records reports no number (a small cell, ADR-0008)."""
    from domain_pack import superseded
    from guardrails import SMALL_CELL
    # personal data and ids are never filters (filter_options offers none; a crafted one is
    # refused: a name filter is one person)
    banned = not_a_filter(contract)
    if set(filters or {}) & banned:   # fail closed: one person's (or record's) part, no numbers
        return {"charts": {}, "tiles": {}, "rows": None, "suppressed": True}
    filters, window = _spell_window_filters(df, contract, filters)
    cut = tuple(filters)
    part = apply_filters(df, filters)
    # the records shown and counted: a chain's earlier versions are neither (judged on all rows)
    n = int((~superseded(df, contract)).reindex(part.index).sum())
    protected = _protected_part(df, part, contract, window, cut)
    if part.empty or (contract is not None and contract.phi and n < SMALL_CELL) or protected:
        small = bool(n) and bool(contract and (contract.phi or protected))
        return {"charts": {}, "tiles": {}, "rows": None if small else n, "suppressed": small}
    ctx = build_context(part, contract=contract, narrative=narrative)
    ctx.full, ctx.window, ctx.cut = df, window, cut
    rebuilt = pack_overview_charts(part, ctx) + generate_dashboard_charts(
        part, ctx.roles, query=query, narrative=narrative, ctx=ctx)
    fresh = {k: c for c in rebuilt if (k := _chart_key(c))}
    out = {c.id: fresh[k].data for c in charts if (k := _chart_key(c)) in fresh}
    # the labels the numbers were made for (a date range: "as of 30 Jun 2026", never the
    # report's "31 Oct"): the server's words, as the numbers are
    titles = {c.id: fresh[k].title for c in charts if (k := _chart_key(c)) in fresh}
    # and the rows each rebuilt chart read (its footer: never the whole data's count beside the
    # part's numbers; retro 5.7b-3, K6)
    counts = {c.id: fresh[k].rationale.n_rows for c in charts
              if (k := _chart_key(c)) in fresh and fresh[k].rationale}
    made = generate_smart_kpis(part, ctx.roles, query, narrative, contract, full=df, window=window, cut=cut)
    return {"charts": out, "tiles": {k.label: k.value for k in made}, "rows": n, "suppressed": False,
            "contexts": {k.label: k.context or "" for k in made}, "titles": titles, "counts": counts}
