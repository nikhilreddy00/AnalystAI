"""
All inter-agent data contracts. Every agent reads and writes these schemas.
LangGraph uses AnalysisSession as its shared state object.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator


# ── Enums ──────────────────────────────────────────────────────────────────────

class ConnectorType(str, Enum):
    CSV = "csv"
    SQL = "sql"
    SHEETS = "sheets"
    API = "api"


class AnalysisType(str, Enum):
    EDA = "eda"
    TREND = "trend"
    SEGMENTATION = "segmentation"
    ANOMALY = "anomaly"
    CORRELATION = "correlation"
    HYPOTHESIS = "hypothesis"
    FORECASTING = "forecasting"


class QuestionIntent(str, Enum):
    """Phase A: classifier output that drives pipeline routing.

    OVERVIEW runs the full 7-agent pipeline.
    DRILL_DOWN runs a compact follow-up via drill_down_node.
    All other intents route through targeted_analysis_node for a compact answer.
    """
    OVERVIEW = "overview"
    DRILL_DOWN = "drill_down"
    CORRELATION = "correlation"
    DISTRIBUTION = "distribution"
    TOP_N = "top_n"
    TIME_SERIES = "time_series"
    SEGMENT_COMPARE = "segment_compare"
    HYPOTHESIS_TEST = "hypothesis_test"
    AB_SIGNIFICANCE = "ab_significance"
    OUTLIER_SCAN = "outlier_scan"
    CHART_REQUEST = "chart_request"
    EXPORT_REQUEST = "export_request"
    META_QUESTION = "meta_question"


class ChartType(str, Enum):
    LINE = "LineChart"
    BAR = "BarChart"
    HORIZONTAL_BAR = "HorizontalBarChart"
    SCATTER = "ScatterChart"
    PIE = "PieChart"
    DONUT = "DonutChart"
    HISTOGRAM = "HistogramChart"
    HEATMAP = "HeatmapChart"
    COMPOSED = "ComposedChart"


class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# ── Building blocks ────────────────────────────────────────────────────────────

class Message(BaseModel):
    role: MessageRole
    content: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ColumnInfo(BaseModel):
    name: str
    dtype: str
    nullable: bool
    sample_values: list[Any]
    is_date: bool = False
    is_id: bool = False
    is_metric: bool = False
    null_pct: float = 0.0
    # Phase 5 Ingestion: why the role was chosen, and the personal-data kind when the column holds
    # PII (email | phone | ssn | card | ip | name | address | dob | passport). Defaults keep stored
    # sessions loadable.
    role_reason: str = ""
    pii: str | None = None
    # Phase 5.5, from a semantic-layer table matching the upload (semantic_layer.column_hints):
    # how the column aggregates over time and groups (sum | mean | last / first: each `aggregation_by`
    # entity's last value per period, then summed), and its unit (ISO currency or °C, days…).
    aggregation: str | None = None
    aggregation_by: list[str] = Field(default_factory=list)   # the level's entity (key columns)
    aggregation_time: str | None = None   # the level's time column (its snapshots' order)
    aggregation_every: str | None = None  # a level's snapshot cadence per entity ("monthly")
    unit: str | None = None


class ConnectorConfig(BaseModel):
    type: ConnectorType
    # CSV / Excel
    file_path: str | None = None
    # SQL
    connection_string: str | None = None
    table_name: str | None = None
    # Google Sheets
    spreadsheet_id: str | None = None
    sheet_name: str | None = None
    service_account_json: str | None = None
    # REST API
    url: str | None = None
    auth_type: str | None = None           # bearer | api_key | basic
    auth_value: str | None = None
    api_key_header: str | None = None      # api_key: the header it goes in (default X-API-Key)
    pagination_key: str | None = None


# ── Agent 1 output: AnalysisTask ───────────────────────────────────────────────

class TargetedParams(BaseModel):
    """Intent-specific parameters extracted by the intake agent for targeted queries.

    All fields optional — the classifier fills only what the intent needs. Downstream
    handlers in `targeted_analysis_node` read whichever subset matches their intent.
    """
    target_columns: list[str] = Field(default_factory=list)  # CORRELATION/OUTLIER_SCAN
    metric_column: str | None = None        # TOP_N, TIME_SERIES, SEGMENT_COMPARE, AB
    date_column: str | None = None          # TIME_SERIES
    segment_column: str | None = None       # SEGMENT_COMPARE
    segment_value: str | None = None        # SEGMENT_COMPARE / TIME_SERIES: the group the user named ("B")
    group_by: str | None = None             # TOP_N grouping dimension
    variant_column: str | None = None       # AB_SIGNIFICANCE (e.g., "variant" / "group")
    n: int | None = None                    # TOP_N
    order: str | None = None                # TOP_N: "asc" | "desc"
    frequency: str | None = None            # TIME_SERIES: "D" | "W" | "M" | "Q" | "Y"
    test_type: str | None = None            # HYPOTHESIS_TEST: "ttest" | "chi2" | "anova"
    aggregation: str | None = None          # TOP_N / SEGMENT_COMPARE: sum/mean/count/median
    chart_type: ChartType | None = None     # CHART_REQUEST: bar/line/scatter/etc.
    # Phase 5.7: a domain-pack KPI the question names ("basket size" → aov), the period it is
    # asked for (ISO dates, inclusive; relative periods anchored on the data's last date) and a
    # comparison ("yoy": the same period one year earlier).
    kpi: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    compare: Literal["yoy"] | None = None


class AnalysisTask(BaseModel):
    """Produced by the Stakeholder Intake Agent from natural language input."""
    raw_query: str
    target_metrics: list[str]
    timeframe: str | None = None           # e.g. "last 90 days", "2025-Q3"
    segments: list[str] = Field(default_factory=list)   # group-by columns
    analysis_types: list[AnalysisType]
    output_format: str = "both"            # executive | analyst | both
    resume_from: str | None = None         # for multi-turn: skip to this node
    clarification_needed: bool = False
    clarification_question: str | None = None
    # Phase A: depth-aware routing. Default OVERVIEW is safe for first-message uploads
    # and any code path that hasn't been updated to set this explicitly.
    question_intent: QuestionIntent = QuestionIntent.OVERVIEW
    targeted_params: TargetedParams = Field(default_factory=TargetedParams)

    @model_validator(mode="before")
    @classmethod
    def _coerce_deprecated_intents(cls, data):
        # Persisted sessions from before the DEEP_DIVE → DRILL_DOWN rename will
        # carry "deep_dive" in their JSON. Silently upgrade so model_validate_json
        # never blows up loading them.
        if isinstance(data, dict) and data.get("question_intent") == "deep_dive":
            data = {**data, "question_intent": "drill_down"}
        return data


# ── Agent 2 output: DataContract ──────────────────────────────────────────────

class DataContract(BaseModel):
    """Produced by the Data Ingestion Agent. All downstream agents consume this."""
    source_type: ConnectorType
    row_count: int
    column_count: int
    columns: list[ColumnInfo]
    sample_rows: list[dict[str, Any]]      # first 5 rows
    date_columns: list[str]
    id_columns: list[str]
    metric_columns: list[str]
    schema_summary: str                    # human-readable description for LLM prompts
    # Phase 4: the SQL query that produced this data (SQL connector without a table), so the
    # answer's evidence starts with where the rows came from.
    source_query: "Evidence | None" = None
    # Phase 5 Ingestion: where the rows came from (reader settings, renames, roles, PII), and a
    # content hash of the loaded table: the same file always gives the same contract.
    source_evidence: "Evidence | None" = None
    fingerprint: str = ""
    pii_columns: list[str] = Field(default_factory=list)
    # Phase 5.5: the data holds patient records (an MRN / patient id, or ICD-10 diagnosis codes):
    # the working frame is a de-identified copy, and these are the steps that made it.
    phi: bool = False
    deidentification: list["CleaningDecision"] = Field(default_factory=list)
    deidentified: bool = False   # this contract describes PHI mode's working copy, not the raw rows
    # Phase 5.7: the domain pack the data matched (domain_pack.detect: two independent signals)
    # and its roles → column names (column names only, never values).
    domain: str | None = None
    roles: dict[str, str] = Field(default_factory=dict)
    domain_confidence: str | None = None   # "strong": a shape only that domain has; "weak"


# ── Agent 3 output: CleaningAudit ─────────────────────────────────────────────

class CleaningDecision(BaseModel):
    column: str
    operation: str                         # skip | sentinel_null | type_coerce | normalize |
                                           # drop_duplicates | drop_rows | fill_unknown | keep |
                                           # fill_within_order (5.7: an order's own value) |
                                           # drop_column (agents/cleaning_agent.py)
    strategy: str
    reason: str                            # human-readable justification
    rows_affected: int
    before_null_pct: float
    after_null_pct: float
    rows_removed: int = 0                  # rows this decision deleted (audit reconciles on it)


class AnomalyFlag(BaseModel):
    """PROMPT-5: structured per-column outlier summary. The detector produces
    these and the insight agent renders them as scannable alerts.
    `heavy_tailed=True` means the column was *not* flagged because its
    distribution is naturally wide (>5% of values past the outlier bound)."""
    column: str
    extreme_count: int = 0                # |z|>3 in IQR space (Q±3·IQR)
    mild_count: int = 0                   # 1.5·IQR ≤ deviation ≤ 3·IQR (analyst tab only)
    extreme_pct: float = 0.0              # 0-100, of N
    lower_bound: float = 0.0              # extreme boundary in original scale (post-inverse-transform if log1p applied)
    upper_bound: float = 0.0
    mild_lower_bound: float = 0.0         # mild boundary in original scale
    mild_upper_bound: float = 0.0
    used_log_transform: bool = False      # True if |skew|>2 triggered log1p before IQR
    heavy_tailed: bool = False            # True → suppressed under the 5% guard
    message: str                          # one-line scannable description with threshold value


class AnomalyDetectionReport(BaseModel):
    """Bundles per-column flags with a global methodology note. The note is
    set when the 10% cap re-ran detection in extreme-only mode."""
    flags: list[AnomalyFlag] = Field(default_factory=list)
    methodology_note: str = ""            # populated when extreme-only fallback kicked in
    eligible_columns: list[str] = Field(default_factory=list)
    skipped_columns: dict[str, str] = Field(default_factory=dict)  # column → reason skipped


class CleaningAudit(BaseModel):
    """Produced by the Data Cleaning Agent. Shows every decision made."""
    decisions: list[CleaningDecision]
    rows_before: int
    rows_after: int
    columns_coerced: list[str]
    duplicates_removed: int
    outliers_flagged: list[str]
    high_null_columns: list[str]           # columns >40% null (triggers approval gate)
    summary: str                           # paragraph for the UI
    anomaly_report: AnomalyDetectionReport | None = None  # PROMPT-5: structured detector output
    skipped_columns: list[str] = Field(default_factory=list)
    # Phase 5 Insight: per parsed date column, [first "YYYY-MM-DD", last, months spanned]
    date_ranges: dict[str, list] = Field(default_factory=dict)
    # Phase 5.7: what one row is, decided after duplicates are removed (a domain pack's order id):
    # "line" (an order spans rows), "order" (one row each) or "aggregate" (no order id); None: no pack.
    grain: str | None = None
    # Phase 5.7: date columns whose last month is partial (a mid-month export): {col: [month, days]}.
    # Period comparisons leave that month out (utils.partial_last_month).
    partial_months: dict[str, list] = Field(default_factory=dict)
    main_currency: str | None = None   # 5.7: money totals' currency when rows carry several
    # 5.7 Domain 5: on spell data, the file's story as computed facts (domain_pack.spell_story:
    # year-earlier rates, peak to now, the largest month of ends, people vs rows, dated later)
    spell_story: list[str] = Field(default_factory=list)
    # 5.7b-2c (PR7-03): on spell data, the span pack prose names ({window}, {moves}, {cohort}:
    # 'the 12 months', less on short data), from the Window (domain_pack.window_span)
    window_span: dict[str, str] = Field(default_factory=dict)


# ── Agent 4 output: AnalysisFindings ──────────────────────────────────────────

class AgentCard(BaseModel):
    """Self-knowledge of one agent (ADR-0001): injected into its system prompt, and what the UI
    shows as the agent's role and limits. `version` is the prompt version the agent runs."""
    name: str
    version: str
    scope: str
    inputs: list[str]
    outputs: list[str]
    limits: list[str]
    refusal_rules: list[str]

    def render(self) -> str:
        def bullets(items: list[str]) -> str:
            return "\n".join(f"- {i}" for i in items)
        return (f"# Agent card: {self.name} ({self.version})\n{self.scope}\n\n"
                f"Inputs:\n{bullets(self.inputs)}\nOutputs:\n{bullets(self.outputs)}\n"
                f"Known limits:\n{bullets(self.limits)}\n"
                f"Refuse or say so when:\n{bullets(self.refusal_rules)}")


class StatisticalResult(BaseModel):
    test_name: str
    statistic: float
    p_value: float | None = None
    interpretation: str


class AnomalyRecord(BaseModel):
    column: str
    row_index: int | None = None
    value: Any
    expected_range: str
    severity: Severity
    explanation: str


class TrendResult(BaseModel):
    column: str
    period: str = ""                       # MoM | YoY | 7d_rolling
    direction: str = "flat"                # up | down | flat
    pct_change: float = 0.0
    segment: str | None = None             # set for a per-segment trend (e.g. segment "B")
    # The months compared ("2026-07", "2026-06"), set when they aren't the data's last two (a
    # partial or still-arriving month was left out): the report names them, never guesses
    latest: str | None = None
    previous: str | None = None

    def months(self) -> str:
        """' (Jul 2026 vs Jun 2026)' when the months are named, else '': THE way they're written."""
        import pandas as pd
        return (f" ({pd.Period(self.latest, 'M').strftime('%b %Y')} vs "
                f"{pd.Period(self.previous, 'M').strftime('%b %Y')})") if self.latest and self.previous else ""

    @model_serializer(mode="wrap")
    def _no_unset_months(self, handler):   # unset: every dump as before the fields existed
        out = handler(self)
        return {k: v for k, v in out.items() if k not in ("latest", "previous") or v is not None}


class SegmentResult(BaseModel):
    segment_column: str
    metric_column: str
    aggregation: str                       # sum | mean | count | pct | ratio (a derived rate)
    results: list[dict[str, Any]]         # [{segment: "West", value: 42000}, ...]
    label: str | None = None              # a ratio's name ("loss_ratio"); metric_column is its source


class KPIRecipe(BaseModel):
    """Structured recipe describing how a KPI is computed.
    Lets the frontend recompute the filtered value deterministically from raw rows."""
    kind: Literal[
        "row_count",
        "target_rate",
        "metric_avg",
        "top_cat",
        "comparison_split",
        "highest_cv",
        "pack",   # Phase 5.7: a domain-pack KPI (net sales, AOV …): the server's value
    ]
    column: str | None = None
    kpi: str | None = None   # the pack KPI's name (kind "pack")
    target_column: str | None = None
    segment_column: str | None = None
    format_kind: str | None = None  # "currency" | "percent" | "count" | "number"
    # Phase 5.5: an ISO currency (format_kind "currency") or a unit shown after a number ("°C").
    # Absent: a currency tile is USD, as before.
    currency: str | None = None
    unit: str | None = None


class KPI(BaseModel):
    """A single hero metric card. Backend computes formatted display strings so the
    frontend never has to guess whether a value is currency, percent, or count."""
    label: str                            # Title-cased card label (e.g. "Survival Rate")
    value: str                            # pre-formatted display string ("62.5%", "$12,450.00")
    context: str = ""                     # one-line sublabel (range, share, comparison)
    recipe: KPIRecipe | None = None
    how: str = ""                         # Phase 5: how it was computed, in words


class DataNarrative(BaseModel):
    """LLM-generated rendering hints for a dataset. Built once per dataset
    connection and reused by every downstream rendering agent (KPI, chart titles,
    alert text). Generating it at ingestion keeps render paths deterministic — no
    LLM calls in chart/KPI code."""
    column_display_names: dict[str, str] = Field(default_factory=dict)  # raw col → "Passenger Class"
    entity_singular: str = "record"        # what one row represents — "passenger", "order"
    entity_plural: str = "records"         # plural form — "passengers", "orders"


class Evidence(BaseModel):
    """Why one finding can be trusted (ADR-0001): built deterministically from the code that ran
    and its output, never written by the model."""
    id: str                                # stable: "corr:revenue__units", "seg:segment/revenue"
    kind: Literal["correlation", "trend", "segment", "anomaly", "test", "query", "cleaning", "eda",
                  "source"]
    claim: str                             # one line, from the computed values
    code: str                              # the analysis body that produced it
    result_excerpt: str                    # the finding's JSON, truncated
    row_count: int                         # rows behind it (min non-null of its columns)
    confidence: Literal["high", "medium", "low"]
    confidence_reason: str
    assumptions: list[str] = Field(default_factory=list)


class AnalysisFindings(BaseModel):
    """Produced by the Analysis Agent from E2B sandbox execution."""
    eda_summary: dict[str, Any]           # describe() output per metric column
    correlations: dict[str, float]        # column_pair → correlation coefficient
    # Was `list[TrendResult | dict]`: pydantic coerced every dict to TrendResult anyway, so
    # dict-only consumers saw nothing and extra keys were dropped.
    trends: list[TrendResult]
    segments: list[SegmentResult]
    anomalies: list[AnomalyRecord]
    statistical_tests: list[StatisticalResult]
    forecast_points: list[dict[str, Any]] = Field(default_factory=list)
    distributions: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)  # chart-ready histogram/value_counts data
    code_executed: str                    # the Python code that ran in E2B
    figures_base64: list[str] = Field(default_factory=list)  # matplotlib outputs
    # Phase 2 — briefing payload rendered as tables in the UI
    head_preview: list[dict[str, Any]] = Field(default_factory=list)       # df.head(5).to_dict("records")
    dtypes_summary: dict[str, str] = Field(default_factory=dict)           # column → dtype string
    missing_pct: dict[str, float] = Field(default_factory=dict)            # column → null % (post-cleaning)
    kpis: list[KPI] = Field(default_factory=list)                          # PROMPT-2: hero KPI cards
    # PROMPT-10: briefing-table extras computed from df + roles + contract.
    pre_cleaning_missing_pct: dict[str, float] = Field(default_factory=dict)   # null % BEFORE cleaning (from contract)
    unique_counts: dict[str, int] = Field(default_factory=dict)                # nunique per column
    sample_values_per_col: dict[str, list[Any]] = Field(default_factory=dict)  # 3 representative values per column
    skewness: dict[str, float] = Field(default_factory=dict)                   # Fisher-Pearson skew per numeric column
    target_correlations: dict[str, float] = Field(default_factory=dict)        # Pearson r vs target_col (when one exists)
    target_col: str | None = None                                              # auto-detected target column name
    column_roles_summary: dict[str, str] = Field(default_factory=dict)         # column → role (id/binary/continuous/...)
    column_units: dict[str, str] = Field(default_factory=dict)                 # 5.5: column → ISO currency or unit
    evidence: list[Evidence] = Field(default_factory=list)                     # Phase 3: one per finding


# ── Agent 5 output: ChartConfig ───────────────────────────────────────────────

class ChartRationale(BaseModel):
    """Why this chart (Phase 5 Visualization): the rule that picked it and what it shows, built
    deterministically by the chart code, never by a model. `code` recomputes the plotted numbers."""
    rule: str                              # "trend→line", "segment→bar", "profile:time_series" …
    reason: str                            # one plain sentence
    x: str                                 # the column on x (the date column for a time axis)
    y: str                                 # the measured column; "count" for row counts
    split: str | None = None               # series column, if any
    aggregation: str                       # sum | mean | count | none
    n_rows: int
    evidence_ids: list[str] = Field(default_factory=list)  # Evidence.id(s) it shows; [] = data profile
    code: str = ""                         # pandas expression, e.g. df.groupby('segment')['revenue'].mean()
    confidence: Literal["high", "medium", "low"] | None = None  # the finding's, never the chart's


class ChartConfig(BaseModel):
    """Recharts-compatible config. Frontend renders this directly."""
    id: str                               # unique identifier for dashboard pinning
    chart_type: ChartType
    title: str
    data: list[dict[str, Any]]           # [{name: "Jan", value: 4200}, ...]
    x_key: str
    y_keys: list[str]
    colors: list[str] = Field(default_factory=list)  # empty = let the frontend palette (Tableau 10) decide
    x_label: str | None = None
    y_label: str | None = None
    show_legend: bool = True
    show_grid: bool = True
    source_finding: str                   # which finding generated this chart
    # PROMPT-2: how the y-axis values should be rendered. "percent" tells the
    # frontend to suffix ticks/tooltips with "%" (values are pre-multiplied 0..100).
    value_format: str = "number"          # "number" | "percent"
    # PROMPT-6: dashboard layout hint. "half_width" → 2 per row; "full_width" → spans.
    layout_hint: str = "half_width"       # "half_width" | "full_width"
    # Phase 5 Visualization: chart trust.
    rationale: ChartRationale | None = None
    placement: Literal["summary", "data"] = "summary"  # "data" = row-count/profile chart (Data tab)
    lint_warnings: list[str] = Field(default_factory=list)  # only on charts the user chose
    error_key: str | None = None          # suffix: data[f"{y}{error_key}"] = 95% CI half-width
    split_key: str | None = None          # series column when y_keys are the values of a split
    reference_lines: list[dict[str, Any]] = Field(default_factory=list)  # [{value, label, axis}]


# ── Agent 6 output: InsightReport ─────────────────────────────────────────────

class RecommendedAction(BaseModel):
    priority: int                         # 1 = highest
    action: str
    reasoning: str
    metric_impact: str | None = None


class AnomalyAlert(BaseModel):
    title: str
    severity: Severity
    description: str
    affected_metric: str
    suggested_investigation: str


class TypedClaim(BaseModel):
    """5.7b-3 (ADR-0009, GLOSSARY Typed claim): a cause, a benchmark verdict or a comparison the
    insight model gives as data; agents/claims.py checks it and writes its sentence."""
    kind: Literal["causal", "benchmark", "comparison"]
    evidence_id: str = ""
    cause: str = ""        # causal
    effect: str = ""
    metric: str = ""       # benchmark, comparison
    verdict: str = ""      # benchmark: never said (the data holds no outside norm)
    source: str = ""
    a: str = ""            # comparison: two groups of the cited breakdown
    b: str = ""


class Claim(BaseModel):
    """Phase 5 Insight: one executive sentence and the Evidence ids it rests on; a typed claim's
    sentence is written by code from `typed`."""
    text: str
    evidence_ids: list[str] = Field(default_factory=list)
    typed: TypedClaim | None = None


class ActionItem(BaseModel):
    """PROMPT-3: executive-tab action item. Verb-led sentence with expected
    business impact. Separate from the legacy RecommendedAction (analyst view).
    """
    action: str                          # "Review all March transactions over $10,000"
    expected_impact: str = ""            # "12 flagged entries may indicate processing errors"
    evidence_ids: list[str] = Field(default_factory=list)


class ExecutiveSummary(BaseModel):
    """PROMPT-3: plain-English deliverable for non-technical stakeholders.
    No statistical notation, no raw column names, no method jargon — those go in
    AnalystDetail. Phase 5: every finding and action cites Evidence ids; every number and date
    is checked against the evidence (agents/insight_agent.py)."""
    headline: str = ""                                   # 1-line top-of-page TL;DR
    headline_evidence_ids: list[str] = Field(default_factory=list)
    paragraphs: list[Claim] = Field(default_factory=list)  # max 2 sentences
    findings: list[Claim] = Field(default_factory=list)    # plain-language bullets
    action_items: list[ActionItem] = Field(default_factory=list)

    @field_validator("paragraphs", "findings", mode="before")
    @classmethod
    def _old_strings(cls, v: Any) -> Any:   # sessions stored before Phase 5 hold plain strings
        return [{"text": x} if isinstance(x, str) else x for x in v] if isinstance(v, list) else v


class AnalystDetail(BaseModel):
    """PROMPT-3: reproducibility-grade detail for analysts. Keeps statistical
    notation, exact thresholds, column names, methodology, and caveats."""
    methodology: str = ""                                # full method description
    statistical_notes: list[str] = Field(default_factory=list)  # bullets with stats notation
    caveats: list[str] = Field(default_factory=list)            # assumptions, limitations
    code_references: list[str] = Field(default_factory=list)    # how key metrics were derived


class MemoryRef(BaseModel):
    """An earlier analysis (another thread on the same dataset) that this report consulted."""
    session_id: str
    generated_at: str


class InsightReport(BaseModel):
    """Final output. Powers both Executive View and Analyst View in the UI.

    PROMPT-3: `executive_view` and `analyst_view` carry the new structured tab
    content. The legacy flat fields (`executive_summary`, `technical_findings`,
    `methodology_notes`, `recommended_actions`) stay populated — derived from
    the new blocks — so chat history, embeddings, and PPTX export keep working.
    """
    executive_summary: str               # legacy: derived from executive_view headline + paragraphs
    technical_findings: list[str]        # legacy: derived from analyst_view.statistical_notes
    recommended_actions: list[RecommendedAction]  # legacy: derived from executive_view.action_items
    anomaly_alerts: list[AnomalyAlert]
    proactive_questions: list[str]       # 3 follow-up questions the system suggests
    methodology_notes: str               # legacy: derived from analyst_view.methodology
    executive_view: ExecutiveSummary | None = None  # PROMPT-3: new structured executive tab
    analyst_view: AnalystDetail | None = None       # PROMPT-3: new structured analyst tab
    additional_issues_note: str = ""                # PROMPT-4: "N additional minor issues detected..."
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Phase 5.6b: set by code after the agent (never by the model), shown under the summary.
    memory_used: list[MemoryRef] = Field(default_factory=list)


# ── Phase A output: TargetedResponse ──────────────────────────────────────────

class TargetedResponse(BaseModel):
    """
    Compact response for a targeted question (correlation, top-N, etc).
    Replaces the full InsightReport for non-overview/non-drill_down intents.
    Rendered as a single chat card in the UI; chart is not auto-pinned.
    """
    intent: QuestionIntent
    answer_text: str                            # 1-2 sentence direct answer
    chart_configs: list[ChartConfig] = Field(default_factory=list)
    table_data: list[dict[str, Any]] = Field(default_factory=list)
    table_columns: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)  # Q11 fallback alternatives
    unanswerable_reason: str | None = None
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ── Agent 7 output: ExpertReview (Phase 6) ────────────────────────────────────

class ReviewFlag(BaseModel):
    """Phase 5 Quality: one report claim the review disputes. `index` is the claim's position in
    report order (headline, summary paragraphs, findings, actions); `source` says whether code
    (`check`) or the LLM critic found it. Shown next to the claim, never applied silently."""
    index: int
    section: Literal["headline", "paragraph", "finding", "action"]
    claim: str
    label: Literal["unsupported", "contradicted", "overstated", "privacy"]
    kind: str            # number | date | direction | period | group | citation | causal | certainty | small_cell | critic
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    source: Literal["check", "critic"]


class ExpertReview(BaseModel):
    """
    The quality check's review of one report (agents/quality_agent.py): located flags from the
    claim checks and the critic, plus the critic's grounded bullets. `review_summary` is
    written by code from the flags. The critic runs on the first full run only.
    """
    review_summary: str                  # code-written verdict line
    strengths: list[str]                 # no longer written (Phase 5); kept for stored sessions
    gaps: list[str]                      # what the question needed that no evidence covers
    next_investigations: list[str]       # runnable next analyses, on columns that exist
    methodology_concerns: list[str]      # about methods the evidence shows
    flags: list[ReviewFlag] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ── Top-level session state (LangGraph shared state) ──────────────────────────

class SessionSummary(BaseModel):
    """One thread in the sidebar (Phase 5.6b). Columns only: listing never parses a session's
    JSON. `status` is the session's; the latest run's status is added by the route."""
    session_id: str
    title: str | None = None
    dataset_id: str | None = None
    dataset_name: str | None = None
    questions: str = ""            # every question asked, newline-separated (search)
    pinned: bool = False
    archived: bool = False
    status: Literal["in_progress", "completed", "failed"] = "in_progress"
    created_at: datetime
    updated_at: datetime


class AnalysisSession(BaseModel):
    """
    Single source of truth for a complete analysis session.
    Persisted to PostgreSQL as JSONB after every agent turn.
    LangGraph reads/writes this as its state object.
    """
    session_id: str
    user_id: str = "default"
    conversation_history: list[Message] = Field(default_factory=list)
    connector_config: ConnectorConfig | None = None
    task_plan: AnalysisTask | None = None
    data_contract: DataContract | None = None
    cleaning_audit: CleaningAudit | None = None
    analysis_findings: AnalysisFindings | None = None
    chart_configs: list[ChartConfig] = Field(default_factory=list)
    insight_report: InsightReport | None = None
    targeted_response: TargetedResponse | None = None  # Phase A: compact answer for targeted intents
    expert_review: ExpertReview | None = None     # Phase 6: senior-expert critique (first-run only)
    narrative: DataNarrative | None = None  # PROMPT-2 follow-up: LLM-generated display names + entity, built once per dataset
    iteration: int = 0
    quality_check_attempts: int = 0        # FEAT-02: entries into quality_check_node per graph run
    high_null_answer: str | None = None    # the high-null gate's answer ("continue" | "drop"): asked once
    # PII values of data this session switched away from: its conversation still quotes them, so
    # every later run's LLM guard is seeded with them (stored with the history, which holds them).
    prior_pii: list[str] = Field(default_factory=list)
    error_retryable: bool = True   # error_message's failure can pass on a retry (5.5)
    error_reask: bool = True       # asking the question again can help (5.5)
    overview_done: bool = False            # Phase 3: True after first comprehensive analysis ships; resets when connector_config changes
    dataset_name: str | None = None
    file_hash: str | None = None
    dataset_id: str | None = None          # Phase 5.6b: the dataset this thread analyses
    dataset_version_id: str | None = None  # uploads: the version its current data came from
    # what the source says of its own data, said on every answer (5.8c P58-51: an import table
    # stale after a failed refresh, cut at its row limit, empty at the source)
    source_notes: list[str] = Field(default_factory=list)
    status: Literal["in_progress", "completed", "failed"] = "in_progress"
    cleaned_data_path: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def add_message(self, role: MessageRole, content: str) -> None:
        self.conversation_history.append(Message(role=role, content=content))
        self.updated_at = datetime.now(timezone.utc)
