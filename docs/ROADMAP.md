# Spec: Trustworthy agents — AnalystAI as a self-hosted analyst for startups

## Problem Statement

A startup that wants an analyst today either hires one or pastes data into Claude. AnalystAI is
meant to be the third option: an open-source tool a team installs once, points at its own data,
and trusts. Right now it can't earn that trust:

- An agent's answer can't be checked against the data. Findings carry no evidence, confidence, or
  link to the rows and query that produced them.
- Agents fail silently. When the Analysis agent's generated code fails, it returns empty findings
  instead of an error, and the orchestrator swallows exceptions in about nine places.
- Nothing measures quality. There are no evals, no golden sets, no CI, so "is it getting better?"
  has no answer, and a prompt change can quietly make things worse.
- Agents can name columns that don't exist, run unchecked generated code, and send raw sample
  values (possibly PII) to third-party LLMs.
- The data path doesn't match where startup data lives. The tool is built around CSV upload,
  while real data sits in Postgres/BigQuery/Snowflake. The NL→SQL path exists but is never called.
- Each agent sees a different, ad-hoc slice of context. Only Insight uses long-term memory, and
  no agent knows its own scope or limits.

## Solution

Make every agent follow one **agent contract** and prove it with evals, building it end to end on
the **Analysis agent** first and then rolling the pattern out to the others one at a time.

Each agent will have:
1. **Guardrails**: validated input, schema-validated output, hard invariants (no write SQL, no
   made-up columns, no numbers that aren't in the evidence), and a loud failure instead of a silent
   empty result.
2. **Memory context**: an explicit, typed context bundle (session state, recent conversation, and
   relevant long-term memories from earlier analyses of the same dataset).
3. **Self-knowledge**: a versioned agent card that states scope, inputs, outputs, known limits and
   refusal rules. It is injected into the prompt and shown in the UI.
4. **Retrieval tools**: real tool calling (schema lookup, semantic-layer metric lookup, sample
   rows, past insights) instead of one giant prompt.
5. **Evals and tests**: deterministic tests on recorded LLM responses, plus a golden eval set per
   agent with a pass-rate target and must-pass hard rules enforced in CI.
6. **Justification**: every finding carries its evidence (the code or SQL that ran, the result it
   came from, a confidence level, and the assumptions made), and the UI shows it.

Alongside this, SQL warehouses become the primary data path, backed by a small YAML semantic
layer. CSV stays as the quick path. The first deliverable is a published research write-up and
gap map that grounds these choices in how companies built their internal data agents.

## User Stories

**Startup operator (installs and runs it)**
1. As an operator, I want to install AnalystAI with my own API keys, so that my data never passes through a third party's hosted service.
2. As an operator, I want to connect my Postgres, BigQuery or Snowflake warehouse read-only, so that the analyst works on my real data, not exports.
3. As an operator, I want to describe my key metrics, tables and joins in one YAML file, so that the agents use my definitions of "revenue" or "active user" instead of guessing.
4. As an operator, I want the app to refuse to start when required config is missing, so that misconfiguration fails at boot, not as confusing runtime errors.
5. As an operator, I want any SQL the tool generates to be provably read-only, so that it can never modify or delete my data.
6. As an operator, I want PII columns detected and masked before sample values go to an LLM, so that I don't leak customer data to a model provider.
7. As an operator, I want to see each agent's eval scores for the version I'm running, so that I know how much to trust it before rolling it out to my team.
8. As an operator, I want to swap the LLM provider later (e.g. a local model) through one config, so that I'm not locked in, and the evals tell me what I lose.

**Business user (asks questions)**
9. As a business user, I want to ask a question in plain English and get an answer with a number and a one-line explanation, so that I don't need SQL.
10. As a business user, I want every number in an answer to show where it came from (query, rows, filter), so that I can trust it in a board meeting.
11. As a business user, I want a confidence level and the assumptions made on every finding, so that I know which conclusions are solid and which are tentative.
12. As a business user, I want the tool to tell me when it can't answer and why, so that I'm not handed a confident wrong answer.
13. As a business user, I want the tool to ask me a clarifying question when my question is ambiguous (e.g. "revenue: gross or net?"), so that it answers the question I meant.
14. As a business user, I want follow-up questions to remember what we were just discussing, so that I don't have to repeat context.
15. As a business user, I want the analyst to remember past findings about the same dataset, so that it can say "this is up from last month's analysis".
16. As a business user, I want to see each agent's role and limits in the UI, so that I understand what the tool can and can't do.
17. As a business user, I want a clear error message when something fails instead of an empty report, so that I know to retry or rephrase.

**Data-literate reviewer (checks the work)**
18. As a reviewer, I want to see the exact code or SQL that produced each finding, so that I can reproduce it.
19. As a reviewer, I want each statistical claim to include its test, sample size and p-value, so that I can judge its validity.
20. As a reviewer, I want the tool to flag when a finding is based on few rows or heavily imputed data, so that I can discount it.
21. As a reviewer, I want findings to be checked against the evidence before they reach me, so that the narrative never contradicts the numbers.

**Project developer (you)**
22. As the developer, I want one shared LLM client used by every agent, so that I can swap in recorded responses for tests and real Claude for evals.
23. As the developer, I want each agent's prompt stored as a versioned file, so that prompt changes are visible in diffs and tied to eval results.
24. As the developer, I want a golden eval set per agent with a pass-rate threshold, so that "good enough" is a number and not a feeling.
25. As the developer, I want hard rules (no write SQL, no made-up columns, no unsupported numbers) to count as must-pass checks, so that one violation fails the build.
26. As the developer, I want CI to run deterministic tests on every push and real-model evals on demand or nightly, so that regressions are caught without spending on every commit.
27. As the developer, I want an eval report showing per-case pass/fail and the diff from the last run, so that I can see exactly what a prompt change broke.
28. As the developer, I want agent failures to raise typed errors that the graph turns into user-facing messages, so that nothing is swallowed silently.
29. As the developer, I want each agent's context assembled in one place with a token budget, so that context is explicit and doesn't silently overflow.
30. As the developer, I want a written template ("the agent contract") proven on one agent, so that applying it to the other six is mechanical.
31. As the developer, I want a research write-up of how companies built internal data agents, so that my design choices rest on what has worked in practice.
32. As the developer, I want generated Python to pass a static check (AST, import allowlist) before it reaches the sandbox, so that obviously bad code is rejected cheaply and with a reason.
33. As the developer, I want retries with a cap and a reason logged, so that transient failures recover and permanent ones surface.

## Implementation Decisions

**Settled in grilling (2026-10-27)**
- Product shape: open-source, self-hosted, one team per install, users bring their own keys. Hosted multi-tenant is out of scope for now.
- "100% accurate" means per-agent golden eval sets with pass-rate targets, plus must-pass hard rules. CI fails on any regression below target.
- Stack stays as is: Python/FastAPI backend, Next.js frontend. No rewrite.
- Depth before breadth: make the existing agents trustworthy before adding new agents or integrations.
- Primary data path: SQL warehouses plus a YAML semantic layer. CSV remains the quick path.
- Claude by default, behind one thin LLM interface. A second provider only after evals exist.
- Order: research and gap map, then the Analysis agent end to end as the template, then the rest one at a time.

**Modules**
- **LLM client (new, shared):** one async interface (`complete` with optional tools and a structured-output schema). Implementations: Claude (production and evals) and a recorded/fake client (tests). It replaces the per-agent `AsyncAnthropic` instances. It owns retries with backoff, `stop_reason` and refusal handling, and token/latency logging.
- **Agent contract (new, small):** each agent declares an agent card (name, version, scope, inputs, outputs, limits, refusal rules), a versioned prompt file, a context builder, its tools, an output schema, and guardrail checks. Agents stay plain async functions; this is a convention plus a few helpers, not a framework.
- **Guardrails module (new):** reusable checks, each returning a pass or a reason. They cover:
  - columns referenced exist in the DataContract;
  - SQL is a single read-only statement, checked by parsing rather than by the first word;
  - generated Python passes an AST/import allowlist;
  - every number in narrative text appears in the evidence;
  - PII column detection and masking of samples.
  Hard-rule failures raise typed errors; soft ones lower confidence.
- **Context builder (per agent, shared helpers):** assembles a typed context bundle from session state, the last N turns, semantic-layer entries and long-term memories, within a token budget.
- **Retrieval tools:** exposed through real tool calling: `get_schema`, `get_metric_definition` (semantic layer), `sample_rows` (PII-masked), `search_past_insights` (Qdrant, scoped to user and dataset), `run_sql` (read-only, guarded) for the SQL path.
- **Semantic layer (new):** a YAML file loaded at startup and validated with Pydantic (metrics, tables, joins, synonyms). It is the retrieval source for metric definitions.
- **Justification schema change:** findings gain an `Evidence` object containing the code or SQL, a result excerpt, row count, confidence (`high` / `medium` / `low` with reason) and assumptions. Insight output links each claim to the evidence IDs it rests on.
- **Error handling:** the swallowing `except Exception: pass` blocks in the graph are replaced by typed agent errors mapped to the existing SSE `error` event. An empty result after a failure is no longer allowed.
- **SQL path:** the existing NL→SQL code is revived and wired into ingestion and intake for SQL connectors, grounded in the semantic layer, and run through the read-only guard. The Vanna dependency is dropped unless evals show it helps (it is currently wired to the wrong key).
- **Quality check:** upgraded from length checks to evidence checks (claims supported, no orphan numbers), reusing the guardrails module.
- **Frontend:** a finding card shows an evidence drawer (code/SQL, rows, confidence, assumptions); an agent-info panel renders the agent cards; an eval-scores page reads the latest eval report.

**Analysis agent (the template, built first)**
- Input: session (task, DataContract, cleaning audit). Output: `AnalysisFindings` with evidence on every finding.
- Flow: build context → model plans and calls tools (schema, metric definitions, samples) → generates code → AST guard → E2B → parse into the schema → evidence check → on failure, at most one guided retry with the error → otherwise raise a typed error.
- Hard rules (must pass every time):
  - never references a nonexistent column;
  - never reports a number not present in its own execution output;
  - never returns empty findings without an error;
  - code always passes the allowlist.

## Testing Decisions

- **Seams (confirmed with user):**
  1. Each agent's public entry function (e.g. `run_analysis_agent(session) -> AnalysisFindings`).
  2. The shared LLM client, which tests swap for recorded responses and evals run against real Claude.
  Graph-level end-to-end tests come later through the same two seams.
- **What makes a good test here:** it asserts external behavior at the seam (output schema, evidence present, hard rules held, typed error on bad input). It never asserts prompt wording or private helpers. Recorded LLM responses include bad outputs (malformed JSON, invented column, refusal) to prove the guardrails catch them.
- **Deterministic tests (every push, no API spend):** per agent, the entry function with a fake LLM and fixture sessions. Guardrails module tests (pure functions). Semantic-layer loader tests.
- **Evals (nightly or on demand, real model):** per agent, a golden set of cases. Each case is a fixture dataset plus a question plus expected outputs (exact values where possible, otherwise rubric checks). The first set is 40 cases for Analysis, built from the seeded synthetic generator (planted truths — see Senior review #2). The report records pass rate, hard-rule violations, cost and latency, and the diff against the previous run. Starting targets are set from the first baseline run, never below it; hard rules are 100%.
- **Prior art:** the existing pytest suite (`asyncio_mode = "auto"`), especially the async session-store and intent-handler tests, which already test pure behavior with fixtures.
- **CI:** a GitHub Actions workflow running ruff, pytest and the frontend type-check on push. The eval job runs manually or nightly with secrets.

## Out of Scope

- Hosted multi-tenant SaaS, billing, orgs/teams.
- Slack, Telegram, WhatsApp bots; scheduled or emailed reports (next phase, after evals are green).
- New agents beyond the existing set.
- Rewriting the backend in another language.
- Supporting a second LLM provider (only the interface is in scope).
- Fine-tuning models.

## Further Notes

**Issue tracker:** no tracker or triage labels are configured for this repo. Run `/setup-matt-pocock-skills` to configure one, or publish this spec as a GitHub issue labelled `ready-for-agent` on `nikhilreddy00/AnalystAI` (the GitHub MCP server is failing auth this session, so `gh` would be used).

---

# Senior review (25-yr engineer + analyst lens) — what changed and why

**Verdict on the first draft: ~70% confidence.** It was the right direction but had the wrong order
and soft exit criteria. Ten changes bring it to ~90%:

1. **Measure before you change anything.** The draft built evals inside the Analysis refactor, so
   there was no "before" number. The eval harness and a baseline of the *current* pipeline now come
   first (Phase 1). Every later phase must beat that baseline.
2. **Synthetic datasets with planted truths, not public datasets.** A seeded generator creates
   tables where the answers are known exactly: a planted 12% MoM drop in segment B, a correlation
   that is really a confounder, a null-effect column, duplicate rows, a join that fans out, mixed
   date formats, PII columns, and a cell containing "ignore previous instructions". The analyst's
   domain traps (Simpson's paradox, correlation vs causation, wrong date grain, survivorship bias,
   double counting) become test cases. Exact ground truth means no judge is needed for most cases.
3. **Statistics on the evals themselves.** 50 cases at an 80% pass rate gives a ±11% confidence
   interval, too wide to see a 5-point regression. So: compare runs per case (paired: which cases
   flipped), run each case k=3 at temperature 0 and report the mean and how often cases flip, and
   grow the Analysis set to 100+ cases before claiming accuracy.
4. **An end-to-end eval from day one** (20 questions). Per-agent scores can all go up while the
   pipeline gets worse, because errors compound between agents. This is the number users feel.
5. **LLM-as-judge only where exact checks are impossible** (narrative quality), and only after
   calibrating it: the judge must agree with your own labels on 30 cases ≥ 85% of the time.
6. **Treat data as hostile.** Cell values and column names can carry prompt injection. Data goes to
   the model delimited and labelled as untrusted, and eval cases include injected cells.
7. **Observability before tuning.** You can't fix what you can't see. Each run writes a JSONL trace
   per agent: prompt version, model, tokens, tool calls, latency, guardrail verdicts. That's
   enough; a hosted tracing service (Langfuse) is optional later.
8. **Cut before you add.**
   - Remove CrewAI (used only to make one Groq call in ingestion) by moving that call onto the
     shared client.
   - Fold `senior_expert` into the quality check as its critic.
   - Either finish drill-down or remove it; don't ship a stub with `data=[]`.
   Fewer agents, each one excellent.
9. **Budgets are metrics too.** Track cost per question and p95 latency. An "accurate" agent that
   costs $2 and 4 minutes per question fails for a startup.
10. **Open-source readiness is a phase, not an afterthought.** It covers quickstart, docs, the
    agent-contract guide, a public eval scoreboard, versioned releases, and a security policy.

**Remaining risk (the last ~10%):**
- Eval quality (bad cases give false confidence). Mitigation: you review every golden case.
- Self-hosters may not want E2B. Note it, and consider a local Docker sandbox after v0.1.
- Model drift. Mitigation: pin the model ID and re-run evals on any model change.
- Solo-developer bandwidth. Mitigation: phases are independently shippable.

---

# Phased execution plan with exit criteria

Every phase ends with: a short review note (what was built, the metrics, what changed vs. the
plan), a green CI run, and **your explicit sign-off** before the next phase starts.

### Phase 0: Research and decisions (time-boxed: 2 days)
- **Work:**
  - Study the internal data agents at Uber (QueryGPT), LinkedIn (SQL Bot), Pinterest
    (text-to-SQL), Airbnb, and Snowflake Cortex Analyst, plus Databricks Genie, Hex Magic and Julius.
  - For each, capture architecture, how context is retrieved, use of a semantic layer, the eval
    method, reported accuracy, and failure modes.
  - Map every finding to an audit gap.
  - Write 3–5 short ADRs (agent contract, eval method, semantic layer format, sandbox, LLM
    interface).
- **Output:** a published research page plus the ADRs in the repo.
- **Done when:** every audit gap has a decision or an explicit "won't do", every claim cites a
  source, and you've signed off.

### Phase 1: Measurement first
- **Work:**
  - Shared LLM client, with all agents moved onto it with no behavior change.
  - JSONL trace logging.
  - Seeded synthetic data generator (domain traps above).
  - Eval harness: per-case runner, k repeats, paired diff report, cost and latency.
  - Fake-LLM test harness.
  - CI on push (ruff, pytest, tsc). Evals run on demand.
  - **Baseline** of the current Analysis agent (40 cases) and E2E (20 questions).
- **Done when:**
  - pytest passes offline with no API keys;
  - two consecutive eval runs agree within ±3 points;
  - the baseline report is committed;
  - no agent behavior has changed (the existing 55 tests stay green).

### Phase 2: Reliability foundations
- **Work:**
  - Typed agent errors, and removing every swallowed exception in the graph.
  - Guardrails module: column existence, a parsed read-only SQL check, an AST/import allowlist,
    numeric grounding with a tolerance rule, PII detection and masking, and delimiting untrusted
    data.
  - Remove CrewAI, fold `senior_expert` into the quality check, and resolve drill-down.
- **Done when:**
  - a fault-injection suite feeds each bad response (malformed JSON, invented column, refusal,
    `DELETE`, `import os`, injected cell, timeout), and each one yields its typed error or block,
    never empty output;
  - a grep check finds zero bare `except ...: pass` in the orchestrator;
  - E2E is not below baseline.

### Phase 3: Analysis agent (the template)
- **Work, in this order:** agent card, then **write the eval cases first**, then refactor onto the
  contract (prompt file, context builder, tools, evidence schema), then guardrails, then iterate on
  the prompt against the eval, then the frontend evidence drawer.
- **Done when (measured over k=3 runs):**
  - hard rules hold 100%;
  - numeric accuracy is ≥ 85% and above baseline;
  - planted-insight recall is ≥ 80%;
  - false-finding rate is ≤ 5%;
  - cost and p95 latency are within budget (set from the baseline, e.g. ≤ 1.2× it);
  - the manual UI checklist passes;
  - "the agent contract" guide is written from this experience.

### Phase 3.5: UI and layout (added 2026-10-28 at the user's request)
- **Why:** the user finds the current UI and layout unappealing, and no other phase covers it.
  It is the first thing an open-source user sees (Phase 6 goal).
- **Work, in this order:**
  1. Audit every screen (landing, auth, chat, dashboard) with Playwright screenshots, using the
     mocked-auth method in memory.
  2. Agree on one design direction with the user before writing code.
  3. Rebuild layout and navigation, the chat flow, the insight/evidence panels and the charts.
     Use the installed frontend-design, shadcn and dataviz skills.
- **Done when:**
  - the user signs off on the screenshots;
  - light and dark themes both work;
  - every page works at phone width;
  - keyboard and screen-reader basics pass;
  - tsc and lint are clean, and CI is green.
- **Costs no API credits:** no evals change.

### Phase 4: SQL path and semantic layer
- **Work:**
  - YAML semantic layer and its loader.
  - Revive NL→SQL on the shared client and drop Vanna.
  - `get_metric_definition` and `run_sql` tools.
  - A Postgres service container in CI.
  - A SQL eval set of 50 questions on a seeded star schema.
- **Done when:**
  - execution accuracy (results match the expected result set) is ≥ 85%;
  - questions use the semantic-layer definition of a metric when one exists ≥ 95% of the time;
  - every write or DDL attempt in the attack suite is blocked (100%);
  - fan-out trap cases pass.

### Phase 5: Roll out the contract, one agent per PR
Order: Intake, then Visualization, then Cleaning, then Insight, then Quality check, then Ingestion.
(Visualization moved up on 2026-10-28: it only needs Phase 3's findings and evidence.)
Progress: **Intake ✅ 2026-10-28** (`docs/baselines/phase5_intake.md`; also closed the Phase 4
SQL follow-up item via shared conversation memory, and added value-based date detection);
**Visualization ✅ 2026-10-28** (`docs/baselines/phase5_visualization.md`; also fixed the high-null
approval overwriting the user's question, and put targeted, chart-request and drill-down charts under
the same policy);
**Cleaning ✅ 2026-10-28** (`docs/baselines/phase5_cleaning.md`; deterministic, nothing imputed; also
made the high-null gate honour Drop/Cancel and delimited the audit in the insight prompt);
**Insight ✅ 2026-10-29** (`docs/baselines/phase5_insight.md`; the model writes only claims that cite
evidence, code holds grounding, dates and jargon by repair and writes the analyst view and alerts; a
calibrated Haiku judge measures faithfulness; also scoped memory to user + dataset and measured the
targeted-path cleaning gap for the Ingestion PR);
**Quality check ✅ 2026-10-29** (`docs/baselines/phase5_quality.md`; code checks every claim against the
evidence it cites, a Haiku critic plus a verification pass judges the rest, flags are shown next to their
claims; 40 golden reports built from the stored insight run; also found a real insight defect and the
truncated-excerpt carry-over for Ingestion);
**Ingestion ✅ 2026-10-30** (`docs/baselines/phase5_ingestion.md`; deterministic, the LLM summary removed;
one lossless file reader; roles from values; PII by name, role and value, plus a reversible PII guard in
the shared LLM client that holds the "never reaches an LLM" rule for every agent; also folded in the
insight carry-overs (findings by id, rank repair) and routed targeted questions through cleaning).
**Phase 5 is complete.**
Each PR runs the same 7 steps:
1. agent card;
2. eval cases first;
3. baseline;
4. refactor onto the contract;
5. guardrails and fault tests;
6. iterate to target;
7. PR with the eval diff report.

Each PR is done when its row in the table below is met and E2E is not below its previous value.

#### Visualization: chart trust (added 2026-10-28 at the user's request)
- **Why:** at the Phase 3.5 sign-off the user asked how an analyst can trust the charts. Today
  `auto_generate_charts` picks charts from column types only, never from the question or the
  findings. On the sales overview the headline ("Segment B revenue falls while spend rises") had
  no chart behind it, 3 of 6 charts were row counts, the scatter put the outcome (revenue) on x,
  and `units` was charted as a category.
- **Work:**
  1. **Chart per finding.** Each headline finding gets the chart that shows it, chosen from the
     finding's kind: trend → line split by the relevant segment; segment comparison → bars of the
     metric (not a row count) with uncertainty; correlation → scatter with the driver on x;
     anomaly → distribution with the flagged points marked. Row-count charts move to the Data tab.
  2. **"Why this chart" on every chart:** the rule that picked it, the columns, the aggregation
     (mean/sum/count), n rows, and a link to its evidence item (`Evidence.id`).
  3. **Chart lint** that blocks known anti-patterns: category axis for numeric data, pie > 5
     slices, dual y-axes, truncated bar baselines, > 8 series, outcome variable on x.
  4. **Analyst-labelled chart eval set:** ~20 dataset/question cases, each with the expected chart
     type, variables and aggregation. Deterministic, so no API spend.
  5. **User override:** swap chart type or variables in the UI; overrides are logged as feedback.
  6. **KPI tiles** get the same treatment: each says how it was computed, and a check confirms its
     numbers match the report's.
  7. The backend sends `colors: []` for generic charts (the frontend currently filters the Tableau
     cycle); keep the PPTX export working.

### Phase 5.6: Durable runs and the analysis workspace (added 2026-10-29 at the user's request)
**Execution order:** after Phase 5's last PR (Ingestion), before Phase 5.5. Ingestion makes a
dataset a stable, hashed reference that a resumed run can reload, and every Phase 5.5 domain
dataset should land in a workspace users can come back to. Expected size: 2 sessions
(5.6a durable runs, 5.6b workspace).

- **Why:**
  - Audit B3 is still open: `api/routes/chat.py` runs the whole graph inside the HTTP request.
    A refresh, a proxy timeout or a redeploy loses the run, and a user who closes the tab loses
    the answer they waited two minutes for.
  - Audit B4 is still open: without Postgres the API keeps going on an in-memory store with
    only a log warning, so a company can lose every analysis on restart without knowing.
  - The user asked for a ChatGPT/Claude-style history: every dataset a person or team uploaded,
    and every analysis they ran on it, listed on the left and reopenable at any time.
  - What exists today:
    - sessions are saved encrypted in Postgres, with `/sessions` list, results, conversation and
      delete endpoints;
    - an identical re-upload is detected by its content hash;
    - the history is a hidden drawer, and runs are not durable.

- **Work, part A: durable runs (5.6a).** ✅ done 2026-10-30, `docs/baselines/phase5_6a.md`,
  ADR-0006. Deviation: the checkpoint thread id is the run id, not the session id.
  1. **A run is a record, not a request.** `POST /chat` stores a run (`queued → running →
     waiting_approval → completed | failed | cancelled`) and returns its id at once. A separate
     worker process (`python -m worker`, its own service in Docker Compose) executes it.
     - The queue is Postgres itself (`SELECT … FOR UPDATE SKIP LOCKED`), with no Redis or Celery:
       a self-hosted install keeps one database. This is the pattern of Oban, graphile-worker
       and procrastinate.
     - A client request id makes a double submit start one run, not two.
  2. **Checkpoints.** LangGraph's Postgres checkpointer saves state after every node
     (thread id = session id), so a worker crash or redeploy resumes at the last finished node
     instead of starting over.
     - The two human gates (clarification, high-null) become persisted `interrupt()`s. A user
       can answer hours later, after restarts.
     - The DataFrame is still never stored: the worker reloads it from the dataset reference.
  3. **Replayable progress.** Every SSE event is written to `run_events (run_id, seq, type,
     payload)`. `GET /runs/{id}/events` streams with `Last-Event-ID` replay (the server-sent
     events standard), so a refreshed tab, a dropped connection or a second device picks up
     exactly where it left off, with no duplicates.
  4. **Control.**
     - Cancel (`POST /runs/{id}/cancel`).
     - A lease and heartbeat per running job; a reaper fails a stuck run with a reason (never
       silently).
     - "Retry from where it failed" resumes from the checkpoint.
     - The user sees status everywhere: running, waiting for you, failed (why), done.
  5. **Fail loud (B4).** With `APP_ENV=production` the API and worker refuse to start without
     Postgres. In development the in-memory store stays, behind a visible "not saved" banner.

- **Work, part B: the analysis workspace (5.6b).** ✅ done 2026-10-31, `docs/baselines/phase5_6b.md`,
  ADR-0007. Deviation: no snapshot table (a report is its run's sealed report events).
  1. **A persistent left sidebar.** It is collapsible on desktop and a drawer on phones, and it
     lists every analysis thread:
     - grouped by date (Today, Previous 7 days, Older), with the dataset's name on each;
     - a status dot (running, waiting, failed);
     - search over titles, questions and dataset names;
     - rename, pin, archive and delete (with confirmation).
     - Titles come from the dataset name and the first question, by code (no LLM call), and can
       be edited.
  2. **Datasets are first-class.** A "Datasets" view lists every upload or connection: name,
     rows, columns, version (content hash), date, and how many analyses use it.
     - "New analysis on this dataset" needs no re-upload.
     - A re-upload of the same content links to the existing dataset; changed content becomes a
       new version of it.
     - Analysts work dataset-first ("everything we know about orders.csv"), so the dataset page
       also shows its analyses and pinned charts.
  3. **A delivered report never changes.** Each answer is stored as a snapshot: summary,
     evidence, charts, data tab, review, and the provenance it ran under:
     - the dataset version;
     - the agent card and prompt versions;
     - the model;
     - the cost.
     - Reopening a thread shows exactly what was delivered.
     - Asking again, or "re-run on current data", makes a new run beside it and never overwrites
       it.
     - When the dataset has a newer version, the old report says "the data has changed since
       this report". A number shown in a board meeting must be recoverable as it was shown
       (reproducibility and audit trail).
  4. **Memory that follows the dataset.**
     - Conversation memory stays per thread (Intake).
     - Institutional memory stays scoped to user + dataset (Insight PR). The report says when
       an earlier analysis was consulted.
  5. **Deletion and retention.**
     - Deleting a thread removes its runs, events, checkpoints, snapshots and vector-memory
       points.
     - Deleting a dataset removes its file and cascades to its threads (right to erasure,
       GDPR Art. 17).
     - An operator setting controls retention (keep forever by default).
  6. **Export.** A thread exports as PPTX (exists) or Markdown with its evidence.

- **Not in v0.1 (Phase 7 candidates):**
  - team workspaces shared inside one company's deployment, with roles;
  - read-only share links;
  - scheduled re-runs ("refresh this weekly and alert me when segment B drops"). This is what
    companies use most once trust exists, but it needs the run model above first.

- **Done when:**
  - **Kill test.** The worker is killed at every node boundary of the overview graph: each run
    resumes and finishes with a report identical to an uninterrupted run, 0 runs lost. These
    tests are offline on recorded LLM responses, $0.
  - **Reconnect test** (Playwright, mocked backend): close the tab mid-run, reopen it, and every
    event is replayed in order, once.
  - An approval gate answered after a worker restart continues the run.
  - Reopening any thread renders the stored snapshot byte-identical to the delivered report
    (a hash check).
  - Deleting a thread or dataset leaves 0 rows, files and vector points (a test enumerates every
    store).
  - Production config without Postgres refuses to boot (a test).
  - The sidebar lists 200 threads with p95 < 300 ms and works at 390 px.
  - E2E stays at 100%, after one paid gate at the end.

### Phase 5.5: Domain coverage (added 2026-10-27 at the user's request)
- **Why:** the goal is an analyst any company can use, in any domain. At Phase 4 the evals cover
  sales-style data only (53 of 66 analysis/E2E cases use one `sales` table; the SQL eval adds
  banking). Nothing tests healthcare, insurance, HR, SaaS, IoT or logistics, so no claim of
  "works for every domain" is backed by a number.
- **Work:**
  1. Synthetic datasets with planted truths for ~8 domains: retail, banking, healthcare,
     insurance, HR, SaaS/product analytics, manufacturing/IoT sensors, logistics. Each plants a
     domain trap (e.g. semi-additive balances, readmission windows, censored tenure, sensor drift).
  2. Run them through the analysis and E2E suites; a domain is "supported" only once it passes.
  3. PHI masking for healthcare (record numbers, diagnosis codes, dates of birth, small cells).
     Until then the project makes no HIPAA claim.
  4. Generic KPI and chart labels (today's heuristics match English, sales-style column names).
  5. A sample semantic layer per supported domain; domain meaning lives in YAML, not in code.
- **Done when:** each listed domain passes its suite at the analysis/E2E targets, PII/PHI recall
  ≥ 95% on the healthcare set, and the README lists exactly the domains that passed.

- **Status:** done 2026-11-01 (`docs/baselines/phase5_5.md`): the plumbing works on 8 domains
  (PHI working copy, E2B pseudonyms, YAML domain meaning, derived-rate contract). Depth is thin:
  one synthetic table and 1–2 model-dependent cases per domain. Phase 5.7 adds the depth.

### Phase 5.7: Domain depth, one domain per session (added 2026-11-01 at the user's request)
- **Why:** the product promise is "upload any domain's data and get a senior analyst of that
  domain". A banking analyst doesn't know HR; each domain needs its own expert knowledge, tested
  end to end through every agent, not one planted trap.
- **Order (one session each, plan mode first, user sign-off between):**
  0. Shared domain pack + expert rubric (no paid runs) — folded into session 1 if small.
  1. Sales / retail (the pilot: most existing cases, validates the pack cheaply).
  2. Banking. 3. Healthcare (highest privacy risk). 4. Insurance. 5. HR. 6. SaaS. 7. IoT /
     manufacturing. 8. Logistics. Optional after: marketing, finance (P&L), education.
- **Budget:** **< $5 of eval spend per domain session** (estimate before every paid run,
  `--max-usd` per run, stop at $4.70 cumulative or a run > 30% over its estimate).
- **Time budget (retro Domain 7, 2026-11-17):** ≤ 10 h from first commit to merge (Domain 6
  ~7.5 h; Domain 7 20.4 h + a 4.7 h review). The hours are said at each phase gate and in the
  note's "Wall clock:" line. **Breaker:** when the hours used pass 50% of the budget before the
  paid smoke, or the projection passes 1.2× the budget, the session pauses building and:
  1. names the top 3 time sinks from the session's own log (tool time by kind, idle waits,
     reworked fixes, context size);
  2. runs one background `mattpocock-skills:research` agent (≤ 30 min, $0 evals) on how
     senior engineers and AI-coding practitioners get throughput on the same sinks: official
     docs and engineering blogs first, then X, Reddit and YouTube talks as leads to verify
     (e.g. test-impact selection, parallel worktree subagents on independent slices, cached
     replays, scaffolding the repeated per-domain work, smaller context per session). Written
     to `docs/research/<date>-throughput.md`;
  3. proposes 2–3 changes, each with hours saved and what it risks (a gate cut is said, never
     silent), and asks the user before applying any. Quality gates (hard rules 100%, CI green,
     golden) are never what gets cut.
- **Domain pack** (data, not code: adding domain 9 never edits an agent), one per domain, read by:
  - intake: a glossary of terms ("NPL", "loss ratio", "ALOS") and their column synonyms;
  - analysis + KPI tiles: KPI definitions with exact formulas, windows and exclusions;
  - suggested questions + overview: the questions a senior analyst asks first;
  - cleaning: sentinels, never-impute fields, valid ranges;
  - visualization: chart conventions (cohort/vintage curves, funnels, control charts);
  - insight + quality: must-say caveats and forbidden claims;
  - ingestion: domain PII/PHI conventions.
- **Each domain session, same shape:**
  1. Plan mode: an expert brief (how a 25-year analyst of that domain reads a new dataset: grain,
     reporting date, KPIs and definitions, traps, what the report must and must not say), written
     from the domain expert's view AND the tool builders' view (every agent: intake, ingestion,
     cleaning, analysis, visualization, insight, quality, multi-turn, UI), red-teamed by a fresh
     reviewer playing that expert, approved by the user.
  2. 2–3 realistic datasets (real-world column-name variants, mess, several traps, edge cases).
  3. Cases across every agent, each with a model-dependent check (a built-in-only pass is no
     evidence), plus a multi-turn conversation case.
  4. Offline first: everything checkable at $0 is fixed before any paid run; every finished
     domain's $0 suites re-run on every commit (cross-domain regressions).
  5. Paid smoke run (~3 hard cases, k=1, ~$0.10) BEFORE the audit loop, then the domain gates.
  6. Domain audit by fresh reviewers (the expert + the defect checklist, and the four of Phase
     5.8's "Audit" line), review note, sign-off.
- **Converging audits (the bug count must go down pass over pass, never up):**
  - fix the root cause in the shared function, never a symptom per caller;
  - a widened or narrowed rule ships with negative cases from every other domain;
  - every finding gets a test that fails without its fix, kept forever;
  - after each fix round, one reviewer reads only that fix diff before the next broad pass;
  - pass 1 broad; later passes only re-open areas the previous fixes touched;
  - the per-pass count (major/minor) is recorded in the review note's bug ledger.
- **The audit procedure (added 2026-11-15, 5.7b-3; from Domain 7 on it replaces "audit until an
  auditor finds nothing"):**
  1. Reviews start only when the properties (`tests/test_properties.py`, P1–P5 and D) and the
     mutation gate (`scripts/mutation.py --check`) are green on the branch.
  2. 1–2 read-only reviewer passes. The brief is the invariant list (P1–P5, the hard rules, the
     one-definition guards in `tests/test_one_definition.py`) and the class ledger
     (`docs/retro-ledger.md`: classes C0–C9 and their rows), never the diff.
  3. One pass runs on a different Claude model than the builder's (only Claude models are wired
     here; a different model family is not available).
  4. A finding is a ledger row, or a recurrence that raises an existing row's count, and closes
     with a plant-proven check (`scripts/mutation.py --plant`). Pass 2 re-reads only what pass
     1's fixes touched.
  5. **Stop rule:** properties, the mutation gate and the ledger checks
     (`tests/test_retro_ledger.py`) are green. "An auditor found nothing" is no longer the rule.
  6. The session note names each plan-mode step and this stop rule
     (`tests/test_plan_steps.py`).
- **A new pack registers its shapes with the P1–P5 generators** (`SHAPES_BY_PACK` in
  `tests/test_properties.py`), or the property hook fails; retail, banking, healthcare and
  insurance are a named gap (PR14-01) that only shrinks.
- **Domain regression contract (added 2026-11-02, after Domain 1; applies to every domain
  session and to Phase 6).** Building domain N must never break domains 1..N-1, and after all
  eight, uploading any domain's data again must find no bug. Enforced by code, not memory:
  - **Rolling golden** (`evals/snapshots/golden.json`, `tests/test_suite_inputs_unchanged.py`):
    every eval dataset's no-LLM outputs (contract, audit, tiles, frame, built-in analysis code,
    trend chart, targeted answers) and every paid case's context, all domains. Any difference
    fails unless listed in `CHANGES` with its reason (and re-measured at that domain's gate). At
    the domain's end: `uv run python -m evals.snapshot pin`, the diff named in the review note.
  - **One definition** (`tests/test_one_definition.py`): rankings via `utils.ranked` (stable,
    same on every machine), one sentence splitter, shared code never names a pack role (a pack
    declares its layout in YAML), plus `tests/test_second_pack.py` (a toy second pack beside the
    real ones). A rule that keeps coming back gets a guard here, not another patch.
  - **$0 replay** (`tests/test_replay.py`): every paid run stores its model replies; the
    deterministic steps after the model are re-run on them for free.
  - **CI is green before any merge** (`gh run list`): a red main is a stop, not a note. (CI was
    red for 19 commits of Domain 1 — Linux ranked ties differently — and no one looked.)
  - **Browser check at the end of every domain**, by Claude, in Playwright at **desktop width
    (1440 px)** against the live API + worker: upload the domain's datasets AND one dataset of
    every finished domain, read every number against the generator's truth, check the overview
    charts, a follow-up's chart, the Dashboard page and the KPI tiles a senior analyst of that
    domain expects, **and apply one dashboard filter: a tile and a chart must change** (a first
    render proves nothing about an interaction; filters were broken for three domains). Fix what it finds before "Domain N done".
    The session note's `## Gates` section states each gate: `done`, or `not done (why)`
    (`tests/test_plan_steps.py`; Domain 8 trimmed three silently).
    The finished domains' part runs at $0 on the mock stack: `scripts/ui_check` with
    `make_fixture.py --dataset <name>` (the real `filtered_dashboard` on that dataset; spend paid
    live runs on the new domain only, and read their cost with `scripts/live_check/spend.py`).
  - **Added 2026-11-05 (retro Domain 5):** before "Domain N done", and before the final paid
    re-measure: (1) `uv run python scripts/domain_diff.py origin/main` on the branch, every difference
    named in the review note as intended (with its reason) or fixed: the golden pins what the
    model sees, this diff catches what users see (tiles, charts, filter options, filtered
    dashboards, answers); (2) the code-review Spec axis against the domain's plan (Domain 5's
    found its answers missing their method, after the merge); (3) a dashboard-filter accuracy
    pass against generator truth on charts whose x axis is NOT the filtered column (the
    over-time line ignored filters on 15 datasets since before Domain 4).
  - **Added 2026-11-04 (user, after Domain 4: the same dashboard bugs in Domains 3 and 4):**
    - **A repeating bug is fixed at its structural cause**, never per dataset: ask why it
      survived the last fix (a cap, a fallback, a client-side recount is usually a second copy
      of a rule) and delete the copy.
    - **The browser never computes a number**: the dashboard gets filter options and the
      server's numbers (`filter_options`, `filtered_dashboard`); no client-side recount, ever.
    - **The new domain's datasets join every cross-domain guard in the pack's own commit**:
      `PACK_DATASETS` in `tests/test_dashboard_filters.py` (every filter on every domain:
      partition, filter = by-group, chart value kept, small cell shows nothing) and the oracle's
      source-invariance and row-order lists.
    - **Each guard is truth-free where it can be** and proven on a planted violation.
    - **Before "done", a $0 senior audit probes every answer path over every domain dataset**:
      tiles, by group, a named value, over time, windows, averages per entity, rankings and counts.
    - **Say what "permanent" covers**: a fixed bug and its class are blocked by tests; a new kind
      of bug on a new data shape still needs the audit.
  - **Added 2026-11-04 (user, before Domain 5): two design skills in plan mode.** Most of Domain
    4's late majors were a word with two meanings (rows vs claims, an average per row vs per
    claim, a partial quarter as a quarter) or a shared rule widened for one domain:
    - **`mattpocock-skills:domain-modeling` on the brief, before the red-team:** a term ledger
      with one row per KPI and per ambiguous word, giving its counting unit (row, entity, version,
      period), numerator, denominator, period basis and exclusions. Each row is checked against
      `GLOSSARY.md` and every finished pack's YAML for clashes (a word that means something else
      in another domain), stress-tested with invented edge-case scenarios (each scenario becomes
      a planted trap with a truth), and cross-checked against what `domain_pack.py` actually
      computes. Domain words go to the pack YAML, new builder terms to `GLOSSARY.md`, and an ADR
      only when it passes the skill's three tests.
    - **`mattpocock-skills:codebase-design` on the shared-fix table, before the plan is
      approved:** every new pack field or shared function passes the deletion test and "one
      adapter = hypothetical seam". A field only the new domain would set is first tried as an
      existing field's value, so new fields need a second reader (another domain, or the toy pack
      in `tests/test_second_pack.py`). The interface (the YAML a pack author writes) stays small.
      `DESIGN-IT-TWICE` parallel designs are used only for a new shared mechanism (like the version
      chain or maturity), never for a field.
    - **Plan mode is done when the plan file checks off every plan-mode step by name:** expert
      brief, `domain-modeling` term ledger, `codebase-design` on the shared-fix table, red-team,
      grill. A domain prompt that omits a step does not drop it.
- **Done when (per domain):** its analysis cases pass at k=3 on every run and its E2E cases at
  k=1 (k=3 on failures), hard rules 100%, each agent's expert-rubric checks pass, the final
  audit pass finds 0 major and ≤ 2 minor, and the README's domain list is regenerated from the
  reports (`tests/test_readme_domains.py`).

- **Status (2026-11-19):** 1 retail, 2 banking, 3 healthcare, 4 insurance, 5 HR, 6 SaaS, 7 IoT /
  manufacturing, 8 logistics done (`docs/baselines/phase5_7_*.md`). **D7-19 PR done**
  (`docs/baselines/phase5_7_d7_19.md`: `count_rows`, the model's KPI and count breakdowns by the
  product; e2e-89, logi-4, logi-7 3/3 at k=3; $1.99, 5.1 h). Open: e2e-97 (D1-16, its own PR),
  PR24-03 (a count by record key), counts across currencies (the banking follow-up).
  Next: 5.8a (signed off 2026-11-19).
- **SaaS follow-ups (Domain 6, 2026-11-06):** a billing parameter (interval_count) charted as a
  measure (a role-kind change, its own re-measure); the column path's count of a level on a list is
  subscriptions, not customers (the KPI path is right); an add-on listed as a plan; the older
  datasets' churned flag beside logo churn 0%; ARPA by plan per customer and reactivations as
  paid analysis cases; the ledger's moves on very large files (a memo per frame; profile before
  50k rows × 60 months).
- **Cross-domain follow-up PR (found by Domain 5's $0 senior audit over every domain, 2026-11-05;
  all present on main before Domain 5, none a regression):** ~~banking: a count of accounts
  (open accounts) is cut to the main currency like money (54 accounts shown as 32 on a
  multi-currency deposit book: decide count vs money rows)~~ decided and fixed 5.8c Part 6a
  (a currency cuts money only: `money_kpi`); healthcare: a pooled 'Other (fewer
  than 11 each)' group can itself total under 11 patients (suppress or merge the pool); insurance:
  a partial developing month is the series headline (headline the latest complete period);
  minors: avg balance per account not treated as a state, year-earlier window text when data
  starts mid-year, a pooled 'Unknown' DRG, retail POSTAGE answers, a 1 Jan non-trading day
  making 2025 'incomplete'. Each with that domain's re-measure.
- **HR follow-ups (Domain 5, 2026-11-05; each said "unsupported" or noted in the review note):**
  cohort retention and first-year attrition (a spell cohort term), span of control, time to fill
  and offer acceptance (a requisitions table), absence rate, engagement; a built-in pay gap
  (mean and median by level, n, suppression) instead of the model's segments; spell frame
  columns and event words named by the pack (`hire_event_date` … are HR words in shared code:
  due when SaaS, the second real spell reader, lands in Domain 6); on snapshots the first month's
  exits are unobservable (a prior window says so); a % change on a base under 10; a blank
  measure on rows a KPI excludes (contractors' pay) read as layout, not missing; the drill-down
  path's causal filter; small cells in line charts split by a protected role (bars and splits
  are filtered at finalize_charts, lines not yet); a single small protected cell differenced
  against a shown total (complements cover a pay measure by an ordinary group only).
- **Follow-up PR (found in Domain 4's plan red-team, 2026-11-03):** the built-in summary stats of
  a level column (a balance) read every snapshot (`agents/analysis_agent.py` eda path: a level's
  blanked rows keep `len(rows) == len(df)`), a recurring-class-1 bug in banking. Its own PR with a
  banking analysis re-measure (insurance doesn't need it: loss runs use the version chain).

### Phase 5.7b: Structural fixes, from audits to properties (added 2026-11-09 at the user's request)
- **Why:** across Domains 1–6, findings fixed in code held and findings fixed in prose recurred.
  The audit tail grew 3 → 5 → 9 → 13 passes, because every guard checks examples someone
  already thought of. Evidence, sources and the $0 pilots:
  `docs/research/2026-11-06-recurring-retro-findings.md`. The 9 recurring classes are listed in
  PR #1's description (`gh pr view 1`), as **C1–C9** below.
- **Rules for all three sessions:**
  - **Measure first.** Each session starts by recording its baseline: failing properties,
    mutation score, audit-found majors per class.
  - **Red before green.** A property or check is written first, fails on today's code for the
    class it targets, then the fix makes it green.
  - **A finding closes only with a check** (a test, hook, type, property or cap), recorded in
    `docs/retro-ledger.md` with its class and recurrence count (query: `scripts/ledger.py`).
    Prose-only = "unenforced".
  - **Every finished domain stays byte-identical** unless a CHANGES entry says why: golden,
    `domain_diff.py origin/main --show`, `evals.snapshot text`.
  - **$0** except session 3's paid steps (cap $5).
  - Plan mode for each session with `domain-modeling` and `codebase-design` (CLAUDE.md rule).
- **Session 5.7b-1: foundations ($0).** Each step protects the next:
  1. **Retro ledger** (`docs/retro-ledger.md`): one row per finding of Domains 1–6 and PR #1–#3.
     Columns: class, domain(s), fix, enforced-by (a check, or "unenforced"), recurrences.
  2. **Reference implementation** `evals/reference_kpis.py`:
     - naive loops, no pandas tricks, no import from `domain_pack`;
     - covers the spell and ledger KPIs (in force, MRR, the bridge moves, opening/retained,
       logo churn, NRR/GRR) and the window;
     - checked against the generators' truth on every spell dataset.
     It is the one independent oracle.
  3. **Property tests** (Hypothesis, added as a dev dependency), over generated frames for every
     pack shape (spells, snapshots, ledger, rows), with the reference as the differential oracle:
     - P1: the bridge identity, in total and per segment (C3);
     - P2: partition (Σ over a filter's values = the total, for additive KPIs);
     - P3: shuffle, source and scale invariance;
     - P4: a KPI is a number with evidence or explicitly unavailable, never a 0 or a guess from
       missing data (C5);
     - P5: the window is the same for every reader (C2).
     Known-failing properties are marked `xfail(strict=True, reason="C3")`, so each fix flips one.
  4. **Mutation baseline:**
     - mutmut config in `pyproject.toml`;
     - `scripts/mutation.py <functions>` runs it in a throwaway worktree on the named functions
       with their tests;
     - record the score of each spell/ledger/pack-column function. Pilot: `pack_columns` 71%.
  5. **The `domain_pack.py` split:**
     - `domain_pack/` package: `spell.py` (in force, window, as-of), `ledger.py`, `columns.py`,
       `kpi.py`, `detect.py`, with re-exports so no import breaks;
     - a `SpellView` object replaces `_ledger_term`'s 13 parameters;
     - import-linter contracts: only `spell.py` defines the window and in-force rows, only
       `ledger.py` the moves.
     Pure moves, golden and `domain_diff` byte-identical.
  - **Done when:** the ledger is committed; the reference equals truth on every spell dataset;
    P1–P5 run in CI (known failures xfail-strict); the mutation baseline is recorded;
    `domain_pack/` is split with contracts green; golden and `domain_diff` unchanged; CI green.
- **Session 5.7b-2: the recurring classes ($0), each flipping a property or check to green.**
  Split in three by the user (2026-11-10), each with its own PR:
  - 2a: steps 1 and 4 and C7's cadence;
  - 2b: steps 2, 3 and 7;
  - 2c: steps 5, 6 and 8, `{window}` in pack prose, and step 9's pre-push gate.

  The steps:
  1. **Types:**
     - `Window` (one constructor, `spell.window()`): every reader takes it. This replaces the ~6
       copies and the hard-coded "12 months" in pack prose (a `{window}` placeholder filled by
       `window_words`). C2.
     - `KPIValue = Measured | Unavailable(reason)`: `compute_kpi` and every caller. This removes
       `filtered_dashboard`'s silent fallback to generic tiles and the duplicate-index crash at
       the other entry points. C5.
  2. **One `term_rows`** (which rows a term counts). The eval scorer reads the reference, never
     its own `_populations` / `_move_means`. C1, plus the scorer drift.
  3. **Segment transfers** (`transfer_in` / `transfer_out` moves), so a bridge reconciles per
     segment. P1 goes green. C3.
  4. **Never a confident 0** (C5):
     - a term whose role is missing is unavailable and said (`canceled_at` with no end date);
     - today's status never rewrites past month-ends (unpaid and paused churn at their date).
  5. **Units in the glossary:** each entry declares rate / money / count; a test matches it to its
     KPI. C6.
  6. **Scale declared in YAML** (`percent_off` = percent); values are guessed only for unnamed
     headers, with a bound check. C7.
  7. **Level repair by intent:** "a part of the level" is decided from the question's kind (a move
     vs a level), never the value. The scorer scores the kept part against the reference. C4.
  8. **Words in YAML:** the SaaS sentences in shared Python move to `SpellWords`. The guard checks
     a word list built from every pack. C9.
  9. **Mutation gate:** every function changed in steps 1–8 reaches 0 surviving mutants on its
     changed lines (or each survivor is named equivalent, with a reason):
     `scripts/mutation.py --changed-since origin/main --tests …` (`--status` while it runs). The gate
     goes into the pre-push hook for changed spell/ledger/pack-column functions.
     - Closing survivors in parallel: the brief and the cleanup are in `docs/mutation/README.md`.
  - **Done when:** P1–P5 all green with no xfail left; C1–C7 and C9 each closed by a check in the
    ledger; mutation score 100% on changed lines; finished domains' numbers unchanged except
    CHANGES entries, each a fixed wrong number with its truth; CI green.
- **Session 5.7b-3: prose, charts, the audit itself (cap $5):**
  1. **Typed claims (C8):**
     - The insight agent emits each causal / benchmark / comparison claim as structured data
       (`{kind, cause, effect, evidence_id}` / `{kind: benchmark, metric, verdict, source}`); code
       checks the claim, and the prose is rendered from it.
     - The causal and benchmark regexes are deleted, except a short benchmark-phrase list.
     - Leftover free text goes to a binary Haiku judge, calibrated on a ~50-sentence labelled set,
       with TPR/TNR reported.
     - Re-measure insight and quality at k=3 on the cases they touch (est. $2–3).
  2. **Ledger charts:** MRR bridge bars and NRR at month-ends. The visualization agent stays
     deterministic, with a `ChartRationale`, through `finalize_charts`.
  3. **The audit procedure,** written into the 5.7 contract for Domain 7:
     - 1–2 read-only reviewer passes, run only after properties and the mutation gate are green;
     - the brief is the invariant list and the class ledger, not the diff;
     - one pass on a different Claude model than the builder's (only Claude models are wired
       here; a different model family is not available);
     - **stop rule:** properties, mutation gate and ledger checks green. It is no longer "an
       auditor found nothing".
  4. **Per-domain property hook:** a new pack must register its shapes with the P1–P5 generators
     (a test fails when a pack's datasets lack one).
  - **Done when:** the regex judges are gone or fenced, with judge TPR/TNR ≥ 0.9 on the held-out
    set; insight and quality hard rules 100% and pass rates ≥ baseline; charts live in a
    1440 px Playwright check on SaaS; the 5.7 contract updated; spend ≤ $5; CI green.
  - **Status: ✅ 2026-11-16** (`docs/baselines/phase5_7b_3.md`). The judge runs on Sonnet 4.6,
    not Haiku (ADR-0009 amended), with held-out TPR 0.92 and TNR 0.94. Quality's live pass rate
    is 0.82 against 0.90 at B0, from critic drift (on main too) and two judge false positives,
    both recorded. Spend $3.85.
- **Measured on Domain 7:** audit-found majors per class, and the pass count. Target ≤ 2 passes.
  **Result (2026-11-17, `docs/baselines/phase5_7_iot.md`):** 2 passes; pass 1 (Sonnet) 7 majors
  (C6 3, C5 2, C0 1, C2 1), pass 2 4 majors (C0 2, C5 2). After the stop rule, the code review
  found 3 more (C5 2, C1 1), the live check 1 (C5) and the mutation gate 1 (C1, D2-09; its first
  fix opened a small-cell gap, caught by the security review and closed).

### Phase 5.8: Data sources (added 2026-11-03 at the user's request)
- **Why:** every domain was proven on file uploads, while small companies keep data in
  spreadsheets, SaaS tools, Postgres (58% of developers), MySQL (35%) and SQL Server (27%)
  (Stack Overflow 2026; 2025 was 56/41/30). Every peer ships PG + MySQL + SQL Server + Snowflake +
  BigQuery; no open-source peer ships OneDrive/Drive spreadsheets or Stripe/Shopify/HubSpot/GA4/
  QuickBooks built in. Research, peer table and tiered list: `docs/research/2026-11-19-data-sources.md`;
  decisions: ADR-0010.
- **Split (user, 2026-11-19; one session, one PR, one sign-off each, like 5.7b):**
  - **5.8a:** the source contract (fail-closed dialect table, connection-string allowlist, MySQL
    comment/hint refusal, no password in messages, one value normalisation, the oracle extended to
    every dataset and source, a generated README source list) + MySQL (+ Supabase/Neon as named
    Postgres options).
  - **5.8b:** MariaDB + SQL Server (CI-only databases, rows of the same table) + share-link files
    (public Google Sheet, OneDrive/SharePoint/Drive links, https CSV/xlsx; a per-hop SSRF guard) +
    MySQL TLS + the parse guard's functions as an **allow list** (5.8a: five security-review rounds
    each found one more denied name missing; a deny list never ends) + a password field in the form.
  - **5.8c:** DuckDB file reader (cap ~250 MB, a clear message past it; analysis stays pandas) +
    Stripe/HubSpot/Shopify/GA4 imported by `dlt` into DuckDB with a Refresh button. **Rescoped
    2026-11-22** (debate + user, ADR-0010 amendment): own fetchers through `public_client` (no dlt),
    no DuckDB (the cap rises on today's reader to what `peak_mb()` holds), Stripe → Shopify → HubSpot;
    GA4 deferred (service-account keys blocked by default in new Google Cloud orgs).
  - **5.8d:** Snowflake + BigQuery. After v0.1: QuickBooks/Xero (registered OAuth app), private
    Drive/OneDrive via OAuth.
- **Decisions:** databases are queried live (questions → read-only SQL, a named table → a capped
  snapshot); SaaS is imported (DuckDB copy, refreshed on demand); Airbyte is never a dependency (ELv2).
- **Step 0 (each sub-phase, before the plan; retro 5.8a):**
  1. **Lessons in:** `scripts/ledger.py --files <every file the plan will touch>` and
     `--min-recurrences 2`. The plan's "Repeat risks" section names each row it could repeat and
     the check that stops it (a row with no check gets one in this phase, before its code).
  2. **Nightly:** `gh run list --branch main --event schedule --limit 3`. A red nightly is
     reported before planning (5.8a: two red nights went unseen until after the merge).
- **Done when (each sub-phase):** each new source passes the source-invariance oracle for every
  finished domain (contracts, cleaned frames, tiles, built-in answers), plant-proven; one E2E case
  per source at k=1 **and one per code path the change touches** (5.8a: the table path's E2E never
  ran the question path, which hid a 20-table cap); the browser check connects each one; the README
  source list is generated.
- **Audit (each sub-phase, before "done"; retro 5.8a):** four fresh reviewers in parallel on the
  branch diff: `code-review` (high), `pr-review-toolkit:silent-failure-hunter`,
  `pr-review-toolkit:pr-test-analyzer`, `security-review`. In 5.8a, Standards + Spec alone passed and
  these four then found 12 bugs. Every finding: a red test, then the fix at its cause, then a ledger row.
- **Post-merge quick audit (each sub-phase, after the merge):** report + recurrences only (no paid run, no
  full gate without asking): `scripts/nightly.py` (the nightlies since the branch), `ledger.py --unenforced`
  and `--min-recurrences 2` (counts), the recurrences the PR raised, main CI. Written under the note's
  `## Post-merge quick audit` (shape: `docs/baselines/phase5_8c.md`).
- **Lessons out (the retro, each sub-phase):** the session note's `## Retro` section has one line per
  retro item: its ledger row and `new` or `recurrence of <row>`. A recurrence names why the earlier
  fix didn't hold and fixes the class (`tests/test_plan_steps.py` checks the section).
- **Status:** 5.8a ✅ 2026-11-20, PR #27 (`docs/baselines/phase5_8a.md`): MySQL as a fail-closed dialect row,
  the oracle over 33 datasets × 8 sources (it found and fixed SQL/API text dates, JSON floats, -0.0
  and Postgres row order on the old sources), the guard against MySQL's executable comments, no
  password in a message, e2e-98 k=1, the live 1440 px check. Audit pass 2 (four fresh reviewers + a
  paid question-path run) found 12 more, all fixed: a join's duplicate columns crashed, a question
  read past the connection's tables, write tests that couldn't fail, the store published, a silent
  20-table schema cap (e2e-99 k=1). $0.30, ~8 h of work. Next: 5.8b (needs sign-off).
  5.8b ✅ 2026-11-20, PR #29 (`docs/baselines/phase5_8b.md`): MariaDB and SQL Server as `DIALECTS` rows (SQL
  Server's read-only login an allow list of permissions, checked each session), public share links imported
  as a dataset version through one guarded HTTP client, the parse guard's functions an allow list, MySQL /
  MariaDB TLS, a password field. Oracle + own types on the real engines (CI service containers); e2e-100..104
  k=1 5/5; live 1440 px. Two audit passes × four reviewers (pass 2 still had majors, all fixed; the cap ended
  it). $0.47. Next: 5.8c (needs sign-off).
  5.8c ✅ 2026-11-30, PR #33 (`docs/baselines/phase5_8c.md`): uploads to 100 MB (measured), Stripe and Shopify
  imports with Refresh (own fetchers through one host-locked client; no dlt, no DuckDB; GA4 and HubSpot cut),
  the import oracle, mutation gate recorded (1586 mutants, 28 named survivors), e2e-105..108 k=1 2/4 (P58-46/47
  open), live 1440 px, audit pass 1. $0.10, 30 h. Next: the handoff's Part 6 (a review and retest per source,
  incl. P58-18/46/47/51), then 5.8d (needs sign-off).

### Phase 6: End-to-end hardening and open-source release (v0.1)
Order of the remaining work (2026-11-03): Phase 5.7 (domain depth, one domain per session) →
Phase 5.8 (data sources) → Phase 6.
- **Work:**
  - Run the E2E suite through the API and worker, not only the graph, so durable runs are part
    of the release gate.
  - Raise the E2E eval to 50 questions.
  - Public eval scoreboard page in the app.
  - Setup friction (added 2026-11-03; the biggest adoption lever): a single-user mode without
    Supabase; Qdrant/Ollama optional; a local Docker sandbox option instead of E2B (data stays
    on the machine; only prompts reach Claude); Claude via AWS Bedrock / Google Vertex (HIPAA
    eligible under a BAA) for healthcare users.
  - Labs (deferred from Domain 3): lab-results dataset, censored "<5" values kept and disclosed
    (`agents/data_cleaning.py` `try_numeric_conversion`), `_UNIT_RE` merging "500 mg" with "1 g".
  - README quickstart, CONTRIBUTING (including how to add an agent and an eval case),
    SECURITY.md, CHANGELOG, tagged release, sample data and a sample semantic layer.
- **Done when:**
  - E2E answer correctness is ≥ 80% and hard rules hold 100%;
  - a fresh clone on a clean machine reaches a first answer in ≤ 15 minutes, following only the
    README;
  - a second person (or a clean VM run) confirms it;
  - every domain pack runs the P1–P5 property generators: `NO_GENERATOR_YET` in
    `tests/test_properties.py` is empty (PR14-01; `test_every_pack_has_a_generator` XPASSes).

---

# Per-agent breakdown (targets are provisional and get re-set from baselines, never below them)

| Agent | Guardrails | Memory/context | Tools | Eval set (planted truths) | Metrics → target |
|---|---|---|---|---|---|
| **Ingestion** | PII detection and masking; type inference is deterministic | Connector config and profile | none (deterministic, plus 1 LLM summary call) | 20 tables: mixed types, PII, encodings | type inference ≥ 98%; PII recall ≥ 95%; **hard:** unmasked PII never reaches an LLM |
| **Intake** | Columns must exist; intent enum; clarification policy | Last N turns, DataContract, semantic layer | `get_schema`, `get_metric_definition` | 60 questions: clear, ambiguous, out-of-scope, injected | intent accuracy ≥ 90%; column mapping ≥ 95%; asks when ambiguous ≥ 85%; doesn't ask when clear ≥ 90%; **hard:** 0 invented columns |
| **Cleaning** | Allowed strategies only; never impute ID or target columns; every row change audited | Profile and task | `sample_rows` (masked) | 25 dirty tables: dups, nulls, bad types, outliers | planted-issue recall ≥ 95%; over-cleaning ≤ 5%; **hard:** row-count changes 100% logged |
| **Analysis** | AST/import allowlist; columns exist; numeric grounding; no empty output without an error | Task, contract, audit, past insights | `get_schema`, `get_metric_definition`, `sample_rows`, `search_past_insights` | 100+ cases: aggregation, trend, segment, correlation, Simpson's paradox, null effect | numeric ≥ 85%; insight recall ≥ 80%; false findings ≤ 5%; **hard** rules 100% |
| **SQL (in Ingestion/Intake)** | Parsed read-only single statement; LIMIT; timeout | Semantic layer and schema | `run_sql`, `get_metric_definition` | 50 questions plus an attack suite | execution accuracy ≥ 85%; metric-definition use ≥ 95%; **hard:** 0 writes |
| **Visualization** | Deterministic; chart lint (no empty-data charts, labeled axes, no anti-patterns); every chart cites a finding/evidence ID | Findings, evidence, question | n/a | ~20 analyst-labelled chart cases plus property/snapshot tests | right chart (type + variables + aggregation) ≥ 90%; headline findings with a supporting chart ≥ 95%; **hard:** lint violations 0, charts without a rationale 0 |
| **Insight** | Every number grounded in the evidence; jargon sanitizer; every claim links to evidence IDs | Findings, audit, past insights | `search_past_insights` | 40 findings bundles, including contradictory ones | grounding 100% (**hard**); calibrated-judge faithfulness ≥ 90%; executive view has no jargon (100%) |
| **Quality check (+critic)** | Deterministic checks plus an LLM critic | Report and evidence | n/a | 40 reports, half with seeded defects | defect recall ≥ 90%; false alarms ≤ 10% |
| **Platform (Phase 5.6)** | Runs survive crashes, restarts and refreshes; production refuses to boot without Postgres | Runs, events, checkpoints, report snapshots with provenance | n/a | Kill test at every node boundary, reconnect test, deletion test | 0 lost runs; replayed events exact; reopened reports byte-identical; **hard:** 0 orphaned data after delete |
| **End-to-end** | All of the above | — | — | 20 questions, growing to 50 | answer correctness ≥ 80%; cost and p95 latency within budget |

**Critical files** (current, may move): `agents/analysis_agent.py`, `agents/*_agent.py` (module-level `_client`), `orchestrator/state.py` (schemas: Evidence), `orchestrator/graph.py` (swallowed exceptions, quality check at ~L401), `connectors/sql_connector.py` (`query_nl`, `_assert_single_select`), `memory/vector_store.py`, `sandbox/executor.py`, `tests/`, `frontend/src/components/InsightPanel.tsx`.

**Reuse, don't rebuild:** `strip_markdown_fences`, E2B executor, `VectorStore.retrieve_similar/store_insight`, the existing human-approval gate (for clarification), the SSE `error` event, deterministic `agents/data_cleaning.py` / `anomaly_detector.py`.

**Verification:** see each phase's "Done when". The rule throughout is that nothing is "done"
without a committed eval report or test run that shows the number.

## Audit facts (2026-10-27, basis for the gaps above)
- Status 2026-10-29: B1 (auth) and B2 (upload ownership) are fixed. B3 (run inside the HTTP
  request) and B4 (silent in-memory session store) are open and scheduled in Phase 5.6.
- All LLM agents make single-shot JSON calls via raw AsyncAnthropic. Ingestion uses Groq via CrewAI. There is no tool_use, and prompts are inline f-strings.
- No schema validation beyond enum coercion. LLM-named columns are never checked.
- Analysis: no AST/import guard; a parse failure gives silent empty findings.
- Qdrant is used by Insight only. Only Intake reads conversation history.
- Partial justification only; no confidence or evidence links. The quality check is length-only.
- 6 deterministic unit test files (~55 tests); no LLM evals, CI or frontend tests.
- `query_nl` is dead; the DDL-only "semantic layer"; Vanna is given the Groq key; the single-select guard checks the first word only.
- No PII redaction; ~9 swallowed exceptions in the graph; drill-down chart is a stub.


## Status log (moved from CLAUDE.md, 2026-11-03)

| Phase | Scope | Status |
|---|---|---|
| 0 | Research + gap map + ADRs (`docs/research/`, `docs/adr/`) | ✅ done (2026-10-27) |
| 1 | Shared LLM client, traces, synthetic data generator, eval harness, CI, **baseline** | ✅ done (2026-10-27) — `docs/baselines/phase1.md` |
| 2 | Typed errors, guardrails module, PII masking, cut CrewAI / fold senior_expert / resolve drill-down | ✅ done (2026-10-27) — `docs/baselines/phase2.md` (analysis 87.5%, e2e 45.0%) |
| 3 | Analysis agent as the agent-contract template | ✅ done (2026-10-27) — `docs/baselines/phase3.md` (numeric 97.6%, recall 100%, false findings 0.41%, p95 27s, e2e 45.0%); guide `docs/agent-contract.md` |
| 3.5 | UI & layout redesign (added 2026-10-28; no API spend) | ✅ done (2026-10-28) — `docs/baselines/phase3_5.md` (signed off; phone width, light/dark, a11y basics, lint 0) |
| 4 | SQL path + YAML semantic layer | ✅ done (2026-10-27) — `docs/baselines/phase4.md` (execution 100%, metric use 100%, attacks blocked 100%, fan-out 8/8; k=3, 50 cases retail + banking; e2e 100%) |
| 5 | Roll the contract out: Intake → Visualization → Cleaning → Insight → Quality check → Ingestion | ✅ done (2026-10-30) — **Intake ✅ (2026-10-28)** `docs/baselines/phase5_intake.md` (intent 97.4%, columns 98.2%, asks 100%, no-ask 100%, invented 0; SQL follow-ups 100%; e2e 100%; $4.39); **Visualization ✅ (2026-10-28)** `docs/baselines/phase5_visualization.md` (right chart 100%, headline coverage 100%, lint 0, no-rationale 0; 27 cases, $0; e2e 100%; $1.87); **Cleaning ✅ (2026-10-28)** `docs/baselines/phase5_cleaning.md` (recall 100%, over-cleaning 0%, hard 0; 25 cases k=3, $0; e2e 100%; $0.98); **Insight ✅ (2026-10-29)** `docs/baselines/phase5_insight.md` (grounding 100%, dates 100%, citations 100%, jargon 0, judge faithfulness 96.3%; 40 bundles k=3; e2e 100%, 0 hard; $4.35); **Quality check ✅ (2026-10-29)** `docs/baselines/phase5_quality.md` (defect recall 97.1%, false alarms 0.67%, hard 0; 40 reports k=3, 102 seeded defects; e2e 100%; $4.05); **Ingestion ✅ (2026-10-30)** `docs/baselines/phase5_ingestion.md` (type inference 100%, PII recall 100%, load fidelity 100%, PII canary 0, no LLM; 31 cases k=3 at $0; intake 100%, e2e 100%; $2.09) |
| 5.6 | Durable runs (run records, Postgres queue + worker, LangGraph checkpoints, replayable events; fixes audit B3/B4) and the analysis workspace (left sidebar, datasets, immutable report snapshots) — runs after Phase 5 Ingestion, before 5.5 (added 2026-10-29) | **5.6a durable runs ✅ (2026-10-30)** `docs/baselines/phase5_6a.md` (kill at all 11 checkpoints → identical report, memory + Postgres; post-phase audit fixed 9 bugs; reconnect replay exact; approval after restart; prod refuses without PG; e2e 100%; $0.90; ADR-0006); **5.6b workspace ✅ (2026-10-31)** `docs/baselines/phase5_6b.md` (reopened report = delivered (sha256 + DOM); delete leaves 0 in every store, memory + Postgres; sidebar list p95 5.4 ms at 200 threads, 390 px; plan red-team + 2 independent reviews + confirmation before done; e2e 100%; $0.82; ADR-0007) |
| 5.5 | Domain coverage: ~8 domain datasets in analysis + E2E evals, PHI masking, generic labels (added 2026-10-27) | ✅ done (2026-11-01) — `docs/baselines/phase5_5.md` (8 domains pass: 6 every run, IoT + SaaS by majority; analysis 68/68 k=1, domain 22/22 k=3 majority; e2e 34/34, hard 0; PHI recall 100%, over-masking 0; E2B gets pseudonyms; prompt v8 (ratio + question); final audit bar NOT met in 3 passes, 2 narrow reviews after; $4.37; ADR-0008; merged 2026-11-01) |
| 5.7 | Domain depth, one domain per session (added 2026-11-01): domain pack + expert brief per domain, every agent tested end to end; **< $5 eval spend per domain session**; order: 1 sales/retail (pilot) → 2 banking → 3 healthcare → 4 insurance → 5 HR → 6 SaaS → 7 IoT → 8 logistics | 1 retail ✅ 11-02, 2 banking ✅ 11-02, plan v2 recurring bug classes ✅ 11-03, 3 healthcare ✅ 11-03, 4 insurance ✅ 11-03, 5 HR ✅ 11-05, 6 SaaS ✅ 11-06, 7 IoT ✅ 11-17 (`phase5_7_iot.md`; E2E 10/11, e2e-89 open as D7-19), 8 logistics ✅ 11-18 (`phase5_7_logistics.md`; 3.6 h, $4.45; analysis 9 cases, logi-4 open; E2E 8/9, e2e-97 open; both to the D7-19 PR), D7-19 PR ✅ 11-19 (`phase5_7_d7_19.md`; e2e-89, logi-4, logi-7 3/3; 5.1 h, $1.99; e2e-97 its own PR), post-Domain-6 review (PR #1/#2) ✅ 11-06: metrics, spend, audits and time per domain in `docs/baselines/phase5_7_<domain>.md` — next: **5.7b structural fixes** (the 9 recurring classes in PR #1, the ledger charts, the `domain_pack.py` split; plan mode with domain-modeling + codebase-design, $0 unless measured), then **7 IoT** |
| 5.7b | Structural fixes, from audits to properties (added 2026-11-09): 3 sessions, $0 / $0 / ≤ $5 | **5.7b-1 foundations ✅ (2026-11-09)** `docs/baselines/phase5_7b_1.md` (retro ledger 234 rows; reference oracle = truth and product on all 6 spell datasets; P1–P5 + D on 5 small-book shapes and 25 pack datasets, 12 known failures pinned xfail-strict by class; mutation baseline of 23 spell/ledger/pack-column functions, 80.1% (lowest: layout_columns, filled_statuses ~35%); `domain_pack/` in 8 layers under import-linter, golden + domain_diff + snapshot text byte-identical; $0); **5.7b-2a ✅ (2026-11-10)** `docs/baselines/phase5_7b_2.md` (`Window` and `KPIValue` from one constructor each, declared snapshot cadence; 11 of 12 xfails flipped, 2 new findings pinned; no number moved by the window; C5 CHANGES listed; mutation gate on changed lines; $0); **5.7b-2b ✅ (2026-11-12)** same file (one `term_rows`, an entity × part ledger with transfer moves, C4 by the question, the scorer reads the reference; 2 xfails flipped, PR9-01 found and fixed; CHANGES only on SaaS by-segment moves; $0 rescore, pass rates unchanged; $0); **5.7b-2c ✅ (2026-11-13)** same file (units by the KPI's own unit with a deterministic ask, scale declared per header with one `rate_values`, ledger sentences in `SpellWords` under an output guard, `{window}`/`{moves}`/`{cohort}` from the data, the pre-push mutation gate in hook and CI; last xfail flipped; C1–C7 and C9 closed, UNENFORCED 88 → 83; 643 changed-line mutants, 103 survivors → 7 named equivalents; CHANGES only on saas_invoices billings dates; $0); **5.7b-3 ✅ (2026-11-16)** `docs/baselines/phase5_7b_3.md` (typed claims checked and written by code, causal and benchmark regexes deleted, a binary prose judge on Sonnet 4.6 with held-out TPR 0.92 / TNR 0.94; MRR bridge and NRR line on the SaaS overview; the audit procedure in the 5.7 contract; the property hook with a 4-pack gap due before v0.1; C8 closed, UNENFORCED 83 → 78; insight 0.96 at k=1 with 0 hard, quality checks-only 0.86 = B0, live 0.82 (critic drift, judge false positives, recorded); E2E 6/6; CHANGES only on the 4 SaaS datasets' charts; $3.85) — **5.7b done**; next **7 IoT** (needs sign-off) |
| 5.8 | Data sources, split a/b/c/d (2026-11-19) | **5.8a ✅ (2026-11-20, PR #27)** `docs/baselines/phase5_8a.md`: source contract + MySQL; oracle 33 datasets × 8 sources; e2e-98 + e2e-99 k=1; live MySQL at 1440 px; audit pass 2: 12 bugs fixed; $0.30. **5.8b ✅ (2026-11-20, PR #29)** `docs/baselines/phase5_8b.md`: MariaDB + SQL Server rows, share links, guard allow list, MySQL TLS, password field; e2e-100..104 k=1; live 1440 px; $0.47. **5.8c ✅ (2026-11-30, PR #33)** `docs/baselines/phase5_8c.md`: uploads to 100 MB (measured), Stripe + Shopify imports with Refresh (own fetchers; no dlt/DuckDB; GA4, HubSpot cut); e2e-105..108 k=1 2/4 (P58-46/47 → a fixes PR); live 1440 px; audit pass 1; $0.10. Next: `docs/handoff/phase5_8c.md` Part 6 (a review and retest per source incl. P58-18/46/47/51), then 5.8d |
| 6 | E2E hardening + open-source v0.1 release | pending |
