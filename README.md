# AnalystAI

> **A multi-agent AI system that replaces a data analyst — from raw data to boardroom-ready insights.**

Upload a CSV, or connect a SQL database, Google Sheet, or REST API, then ask questions in plain English. A pipeline of specialized AI agents handles the full analyst workflow — intake, ingestion, cleaning, statistical analysis, visualization, and stakeholder-ready narrative — and streams the results into a chat UI with a pinnable dashboard.

**Self-hosted · Open source · No vendor lock-in.**

<p>
  <img alt="Python" src="https://img.shields.io/badge/python-3.11+-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white">
  <img alt="Next.js" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-orchestration-1C3C3C">
  <img alt="Claude" src="https://img.shields.io/badge/Claude-Sonnet%204.6-D97757?logo=anthropic&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
</p>

**Keywords:** `ai-agents` · `multi-agent` · `data-analysis` · `llm` · `langgraph` · `claude` · `anthropic` · `fastapi` · `nextjs` · `data-visualization` · `rag` · `qdrant` · `e2b` · `self-hosted` · `analytics`

---

## How it works

```
Your question
    │
    ▼
[1. Intake Agent]         Claude Sonnet 4.6  — translates plain English into a structured analysis plan
    │
    ▼
[2. Ingestion Agent]      Claude Haiku 4.5 — loads data, infers schema, builds a data contract
    │
    ▼
[3. Cleaning Agent]       Claude Sonnet 4.6  — imputes nulls, removes dupes, coerces types, flags outliers
    │
    ▼
[4. Analysis Agent]       Claude Sonnet 4.6  — generates Python, runs it in an E2B sandbox (EDA, trends, segmentation, anomalies)
    │
    ▼
[5. Visualization Agent]  Pure Python (no LLM) — deterministic chart-type selection → Recharts configs
    │
    ▼
[6. Insight Agent]        Claude Sonnet 4.6  — synthesizes an executive summary + technical findings
    │
    ▼
[Quality Check]           No LLM — validates the report; retries analysis once if it's thin
    │
    ▼
[7. Senior Expert Agent]  Claude Sonnet 4.6  — principal-analyst critique of the first-run analysis
    │
    ▼
Streaming chat UI  +  pinnable dashboard
```

**LangGraph** handles stateful routing, conditional gates (human approval on ambiguous questions or poor data quality), a self-correcting quality-check retry loop, and multi-turn conversation re-entry. Agents are plain async Python functions that call Claude through one shared client (`llm/client.py`). **E2B** isolates every line of LLM-generated Python from the host process.

### Multi-turn follow-ups

After the first analysis, keep asking questions in the same session. Each turn is re-classified by intent:

- **Drill-down** — *"why did revenue drop in March?"* — reuses prior findings for a fast, focused answer.
- **Targeted Q&A** — correlation, top-N, distribution, time-series, hypothesis tests, A/B significance, outlier scans — answered with deterministic pandas/scipy, no full pipeline re-run.
- **Meta** — *"how many rows?"*, *"what's the schema?"* — answered instantly from the data contract.
- **Chart / export requests** — a single chart, or a PowerPoint export of the report.

---

## Tech stack

| Layer            | Technology                                                        |
| ---------------- | ----------------------------------------------------------------- |
| Orchestration    | **LangGraph** (stateful routing) + plain async agents             |
| Primary LLM      | **Claude Sonnet 4.6** via the `anthropic` SDK                     |
| Speed-tier LLM   | **Claude Haiku 4.5** for the ingestion schema summary             |
| Code sandbox     | **E2B** — isolates LLM-generated Python                           |
| Backend          | **FastAPI** (Python 3.11+, `uv`-managed, fully async)             |
| Frontend         | **Next.js 16** + Tailwind v4 + shadcn/ui + Recharts + TanStack Query |
| Session store    | **PostgreSQL** (JSONB via async SQLAlchemy)                       |
| Vector store     | **Qdrant** — institutional memory of past insights               |
| Embeddings       | **nomic-embed-text** via **Ollama** (self-hosted)                |

---

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) and Docker Compose (2.20 or later)
- Memory: plan **14 GiB of RAM** (16 GiB with institutional memory) for the host, the sum of the services' limits (below)
- [Anthropic API key](https://console.anthropic.com) — for Claude Sonnet 4.6
- [E2B API key](https://e2b.dev/dashboard) — for the code sandbox (free tier available)

---

## Quick start

```bash
# 1. Clone
git clone https://github.com/nikhilreddy00/AnalystAI.git
cd AnalystAI

# 2. Set your API keys
cp .env.example .env
# Edit .env and fill in ANTHROPIC_API_KEY, E2B_API_KEY

# 3. Start everything (the first run builds the API and the web app; after a pull or a change
#    to .env, `docker compose up --build`: the web app's settings are built into it)
docker compose up

# Optional: institutional memory (earlier reports inform new ones; +2 GiB of RAM)
docker compose --profile memory up -d ollama
docker compose exec ollama ollama pull nomic-embed-text
docker compose --profile memory up -d --force-recreate api worker   # they read it at start

# 4. Open the app
open http://localhost:3000
```

The API runs at `http://localhost:8000` — interactive docs at `http://localhost:8000/docs`.

---

## Data sources and limits

<!-- sources:start -->
| Source | How to connect | Limits |
|--------|----------------|--------|
| **File upload** | .csv, .json, .jsonl, .parquet, .tsv, .xlsx in the UI | 100 MB and 25 million cells (rows × columns) per file; old .xls: save as .xlsx first |
| **Share link** | a public Google Sheets, Google Drive or Dropbox link, or any https CSV/xlsx URL, pasted under the upload; OneDrive/SharePoint 'Anyone' links too (tested on mocked links only; a 1drv.ms short link is untested) | copied once as a dataset version (paste again to refresh); 100 MB, 5 redirects, public hosts only |
| **PostgreSQL, ask questions** | `postgresql://user:password@host:port/database` (hosted: `?sslmode=require`, or `verify-full` to check its certificate), no table name: the SQL agent writes one read-only query per question and aggregates in the database | 10,000 result rows, 15 s per query |
| **PostgreSQL, one table** | the same + a table name | first 50,000 rows, 15 s, read-only |
| **MySQL, ask questions** | `mysql://user:password@host:port/database` (hosted, e.g. PlanetScale, RDS: `?ssl_mode=VERIFY_IDENTITY`), no table name: the SQL agent writes one read-only query per question and aggregates in the database | 10,000 result rows, 15 s per query |
| **MySQL, one table** | the same + a table name | first 50,000 rows, 15 s, read-only |
| **MariaDB, ask questions** | `mariadb://user:password@host:port/database` (hosted: `?ssl_mode=VERIFY_IDENTITY`), no table name: the SQL agent writes one read-only query per question and aggregates in the database | 10,000 result rows, 15 s per query |
| **MariaDB, one table** | the same + a table name | first 50,000 rows, 15 s, read-only |
| **SQL Server, ask questions** | `mssql://user:password@host:port/database`; a read-only login (db_datareader only): a login that can write is refused. Self-hosted and RDS; Azure SQL is untested, no table name: the SQL agent writes one read-only query per question and aggregates in the database | 10,000 result rows, 15 s per query |
| **SQL Server, one table** | the same + a table name | first 50,000 rows, 15 s, read-only |
| **SQLite** | `sqlite:///path.db` | development only; refused when `APP_ENV=production` |
| **Google Sheets** | Spreadsheet ID + sheet name + service-account JSON | read as the sheet's CSV export |
| **REST API** | URL + auth (Bearer, API key with a configurable header, Basic) + optional pagination key | 20 pages or 100,000 records; public hosts only |
| **Stripe import** | the Stripe / Shopify tab: read-only credentials (setup steps in the app); tables Subscriptions, Invoices, laid out as Stripe's own export | copied as dataset versions, refreshed by Get latest data (at most every 30 min, 15 min per refresh); newest 100,000 rows per table, the cut said |
| **Shopify import** | the Stripe / Shopify tab: read-only credentials (setup steps in the app); tables Orders, laid out as Shopify's own export | orders of the last 60 days (Shopify's own limit for an app without `read_all_orders`); copied as dataset versions, refreshed by Get latest data (at most every 30 min, 15 min per refresh); newest 100,000 rows per table, the cut said |
<!-- sources:end -->

(Generated from the connectors: `tests/test_sources_readme.py` fails when this table and the code differ.)

- **Supabase and Neon** are PostgreSQL: paste the connection string from their dashboard
  (`?sslmode=require` is kept). **Connect with a read-only database user**: the app also runs every
  query read-only, timed and parsed, but the user's grants are the one boundary it can't bypass.
- **The same table reads the same from every source**: every finished domain's datasets give the
  same contract, cleaned rows, tiles and built-in answers from a file, PostgreSQL, MySQL, the API or
  a Sheet (`tests/test_oracle.py`, ADR-0010).
- **A connection string is checked, not trusted**: only the drivers and options listed in
  `connectors/sql_connector.py` are accepted, a password never appears in a message, and in
  production the host can't be this server or a cloud metadata address.
- **Truncation is disclosed.** A load that stops at a cap says so in the source evidence and as
  a report alert ("Only the first 50,000 of 61,234 rows were loaded …").
- The dashboard charts at most 25,000 rows. There is no streaming: every source is loaded whole
  (up to its cap) for each run.
- **Large or live data:** connect the database without a table, so each question is aggregated
  in the database instead of loading rows.
- **Planned (Phase 5.8c–d):** Stripe, Shopify and HubSpot imports; Snowflake and BigQuery
  (`docs/ROADMAP.md` Phase 5.8).
- **Reading a file needs memory.** Each upload is read in a child process the OS bounds: at most
  2.5 GB of memory and 60 s of CPU, refused in plain words past either (an ordinary 100 MB file of
  distinct values needs up to ~1.9 GB). Each container reads one file at a time, with users taking
  turns: compose gives the API and the worker each its own lock (`READER_LOCK_PATH` in its `/tmp`),
  and each one's memory limit holds exactly one reader, so an upload never waits behind the worker
  container's read (with `APP_ENV=production`; compose's default, development, also runs a worker
  inside the API, whose reads share the API's lock). Two may then run at once on the host, each in its own container's limit. Without compose
  (the API and the worker as plain processes, every `--workers`), they share one lock in
  `session_data/` and the host reads one file at a time. Measured: 8 users uploading a 95 MB file at once while the worker read 4 more peaked at
  **3.3 GB** for the API, the worker and the reader together; the API alone holds 2.7 GiB for the
  same 8 uploads. Every service is capped (below): plan **14 GiB of RAM** (16 GiB with institutional memory).
  Past 16 files waiting, 1 GB of them, 5
  of one user's, or 2 minutes' wait, an upload is refused with "try again in a minute". The limits
  hold on Linux, so in Docker (Docker Desktop on a Mac runs Linux); a bare `uvicorn` on macOS has
  none (it says so at start). One process run outside Docker beside the stack doesn't share its
  lock (a dev script shares a dev server's). A proxy in front of the API should allow requests of
  4 minutes: a read waits up to 2 minutes for its turn, then reads. Rate limits count per API
  process: the image runs one. Uploads, links and chat also have a per-address ceiling: behind a
  proxy, set `FORWARDED_ALLOW_IPS` (compose passes it to the API) to the proxy's own address on
  compose's network (uvicorn then reads the client's from `X-Forwarded-For`), or every user shares
  the proxy's. Run the proxy as a compose service with a fixed `ipv4_address` (an address compose
  assigns changes when the container is recreated, and then every user shares one ceiling again);
  a proxy on the host arrives as the network's gateway, so publish the API on loopback only
  (`127.0.0.1:8000:8000`) before trusting the gateway. Never trust the gateway, a network range or
  `*` while the API's port is open to others: a client could then name any address and take a
  fresh ceiling.
- **Imports need memory too.** One Stripe refresh at the 100,000-row cap a table measured
  **+0.3 GB** in the API (Linux, the production image); the API runs 2 at once and the rest wait
  their turn, and a table whose rows would hold more than 288 MiB fails "too large" in words, its
  last good copy kept. The API is capped at **4.5 GiB** (`mem_limit`, sized for `APP_ENV=production`:
  development also runs the worker inside it). Run one API process per Postgres (`--workers 1`, as
  the image runs; never a second replica on the same store): an API that starts ends
  the refreshes its store says are running, as a restarted server's (the card says the refresh was
  interrupted; a table filed in the last moment before a crash may read stale until the next
  refresh). Postgres is capped at 1.5 GB ("terminated by signal 9" in
  its log means it reached it) and is the last container the host's out-of-memory killer picks
  (`oom_score_adj: -900`; rootless Docker or Podman may refuse a negative score), so a host that
  runs out loses the API's work in progress, never the store. The file reader's child is the
  first it picks (`oom_score_adj` 1000, set by the child itself): one read fails in words, and the
  API keeps every other request.
- **Every service has a memory limit**, 3× what it was measured to hold at its worst (Linux,
  arm64, the pinned images; `docs/proof/1b-3b-2-4/`): the worker 7,232 MiB (2 runs at once,
  `WORKER_CONCURRENCY`; each run re-reads its file, up to the 100 MB cap), the web app 320 MiB
  (built once into its image), Qdrant 768 MiB (about 10,000 stored reports; past ~30,000 its
  searches slow down before it is stopped), Ollama 1,216 MiB. A service past its limit is stopped
  and restarted alone; a run the worker loses goes back to the queue. Raising
  `WORKER_CONCURRENCY` needs about 1 GiB more for the worker per extra run (each measured 344 MiB).
  The host's size assumes `APP_ENV=production` (set it in `.env`): in development the API also
  runs the worker, inside its own limit.

---

## Example queries

- *"Give me a complete overview of this dataset"* — full end-to-end briefing
- *"What factors most influenced survival rate?"* — segmentation + correlation
- *"Show me monthly revenue trends and flag any anomalies"* — trend + anomaly detection
- *"Compare conversion rate by marketing channel"* — segmentation breakdown
- *"Is the difference in churn between plan tiers statistically significant?"* — hypothesis testing
- *"Summarize the findings for non-technical stakeholders"* — plain-English drill-down

---

## Architecture

```
AnalystAI/
├── agents/              # Analyst agents — intake, ingestion, cleaning, analysis,
│                        #   visualization, insight, senior-expert, drill-down, targeted
├── connectors/          # CSV, SQL, Sheets, API connectors (unified .load() → DataFrame)
├── orchestrator/        # LangGraph StateGraph + routing + Pydantic state schemas
├── memory/              # PostgreSQL session store + Qdrant vector store
├── sandbox/             # E2B code-execution wrapper
├── api/                 # FastAPI app, routes, config, auth, rate limiting
└── frontend/            # Next.js 16, Recharts, TanStack Query
```

**LLM routing**
- **Claude Sonnet 4.6** — intake, cleaning strategy, code generation, insight narrative, expert critique
- **Claude Haiku 4.5** — ingestion schema summary (fast + cheap)
- **nomic-embed-text** (Ollama, self-hosted) — institutional-memory embeddings
- **Visualization is pure Python** — deterministic chart selection, no LLM call

**Persistence**
- PostgreSQL — the full `AnalysisSession` as JSONB, plus pinned dashboard charts
- Qdrant — semantic embeddings of past `InsightReport`s for cross-session memory

---

## Configuration

All configuration is via environment variables (see `.env.example`):

| Variable | Description | Default |
|----------|-------------|---------|
| `ANTHROPIC_API_KEY` | Claude API key | required |
| `E2B_API_KEY` | E2B sandbox key | required |
| `DATABASE_URL` | PostgreSQL connection string | in-memory fallback |
| `QDRANT_HOST` / `QDRANT_PORT` | Vector store location | optional |
| `OLLAMA_HOST` | Embedding server | optional |
| `FRONTEND_URL` | Allowed CORS origin | `http://localhost:3000` |
| `APP_ENV` | `development` / `production` | `development` |

> Without PostgreSQL/Qdrant configured, AnalystAI falls back to an in-memory session store and skips institutional memory — handy for a quick local trial.

---

## Development setup

```bash
# Python backend
uv sync
source .venv/bin/activate
uvicorn api.main:app --reload

# Frontend
cd frontend
npm install
npm run dev
```

Run infrastructure only (without rebuilding the API container):

```bash
docker compose up postgres -d   # + `--profile memory up qdrant ollama -d` for institutional memory
```

---

## Domains and patient data

Domains with a passing eval (Phase 5.5; per-domain numbers are in `docs/baselines/phase5_5.md`):
<!-- domains:start -->
Passed every run (analysis k=3, E2E k=1, 0 hard-rule violations): **retail, banking, healthcare,
insurance, HR, logistics**.

Passed by majority: **IoT, SaaS**. Each had one case pass 2 of 3 runs, because the model labelled a
standard deviation or a median as an average. The parser now corrects that, which was checked on
the stored outputs, not on a new run.

Each new domain has 3–4 analysis cases and 2 E2E cases, and only 1–2 of its analysis cases depend
on the model (the rest pass on built-in code alone), so read these as first evidence, not as
broad coverage.

Domain depth (Phase 5.7: a domain pack, an expert brief and every agent tested end to end):
**retail** (sales KPIs, returns, periods and year-over-year, three realistic exports; 7 analysis
cases k=3, 25 E2E cases, 13 intake cases k=3; `docs/baselines/phase5_7_sales.md`);
**banking** (balances as levels: period-end, never added across dates; NPL and delinquency by
balance, charge-offs, reversals, pending and fees on ledgers; a loan tape, a transaction ledger
and deposit snapshots; 7 analysis cases k=3, 10 E2E cases, 12 intake cases k=3;
`docs/baselines/phase5_7_banking.md`);
**healthcare** (hospital stays: ALOS by discharge, crude 30-day readmission with the CMS index
exclusions and censoring, mortality; payer claims: each claim line's last version, paid vs
allowed vs billed, the denial rate on claims, claims lag; patient data protected, small groups
flagged; 8 analysis cases k=3, 9 E2E cases (incl. SQLite and JSON sources), 14 intake cases;
`docs/baselines/phase5_7_healthcare.md`);
**insurance** (P&C: a policy table's loss ratio on earned premium, frequency and pure premium per
line only, retention and lapse over terms up for renewal; a loss run's latest valuation per
claimant, never summed across valuations; accident years still developing named with their age,
never called final; no IBNR, combined ratio or rating on protected attributes; 9 analysis cases
k=3, 9 E2E cases (incl. Postgres and JSON sources), 12 intake cases;
`docs/baselines/phase5_7_insurance.md`);
**HR** (people analytics: headcount and FTE at a date from a roster's hire and termination dates
or from monthly snapshots; attrition = separations ÷ the average of 12 month-end headcounts over
the 12 months to the latest date, contractors out, retirements separate, a partial year never
annualised; groups of fewer than 11 people by gender, ethnicity or pay never shown; no
individual flight-risk scores, adjusted pay gap or compliance verdicts; 10 analysis cases k=3,
7 E2E cases (incl. Excel, JSON and Postgres sources), 12 intake cases;
`docs/baselines/phase5_7_hr.md`);
**SaaS** (subscription analytics: MRR as a run-rate at month-ends, never revenue and never summed
over months, built from a subscription list's price, seats, discount and billing interval when
the export has none; ARR, paying customers, ARPA; the MRR bridge and net and gross revenue
retention on the customers paying 12 months earlier, from monthly MRR snapshots; logo churn on
the 12-month cohort, never a monthly rate × 12; trials, paused and test accounts out; billings on
invoice lines, never MRR; no LTV, CAC payback or benchmark verdicts; 11 analysis cases k=3, 7 E2E
cases (CSV, Excel, JSON, Postgres in a non-default schema), 14 intake cases;
`docs/baselines/phase5_7_saas.md`).

IoT / manufacturing, not yet passing every run: one E2E case (e2e-89, a work-order overview) failed
2 of 2 runs because the model's own code counted cancelled orders' failure codes (ledger D7-19,
open). What passes: an MES shift report's OEE pooled over planned time, never a mean of shift
OEEs, with availability, performance (over 100% flagged as a wrong ideal cycle, never capped)
and first-pass quality; MTBF on run hours with its failure count, "no failure in N hours" for a
machine that never failed; a CMMS log's MTTR from actual start to finish, open and cancelled
work orders out and said; historian readings as levels, never summed: Bad readings and sentinels
blanked, °F rows converted, stuck sensors, dropouts, duplicates and a clock change's repeated
hour flagged; a control chart for one sensor; operators protected, machines never people; no
benchmark verdicts, Cpk or failure prediction; 8 analysis cases k=3, 11 E2E cases (CSV, Excel,
JSON), 5 intake cases; `docs/baselines/phase5_7_iot.md`.

Logistics, not yet passing every run: the analysis model's own on-time-by-carrier code leaves out
shipments still open past their promise (logi-4, 0 of 3 at the final re-measure; ledger D1-20),
and a narrowing follow-up after an overview ("and only for LTL?") isn't carried by intake (e2e-97,
failed all 4 runs; D1-16). The product's own tiles, answers and dashboard are right on both. What passes: a
TMS export's on-time delivery against the promised date (early is on time; returned to sender
and shipments still open past their promise, as of the data's last ship date, are late; never a
mean of carriers' rates), transit in calendar days, cost per shipment and per pound with kg
converted by the row's unit and other currencies left out; fulfilment lines' OTIF by order and
by line (a line open past its requested date fails its order), unit and line fill; dock visits'
dwell in exact hours, on-time arrival with no-shows counted apart, visits over the usual 2 h free
time (never called billed detention); consignees, signers, drivers, plates and tracking numbers
masked, carriers and warehouses never people; no carrier blame or benchmark verdicts; 9 analysis
cases k=3, 9 E2E cases (CSV, Excel, JSON), 6 intake cases; `docs/baselines/phase5_7_logistics.md`.
<!-- domains:end -->

Each domain ships a sample semantic layer in `semantic_layers/`. A file whose columns match one
gets its meaning, for example that a balance is a level (its latest snapshot, never summed over
weeks). A file with other column names doesn't, and you can write your own layer
(`SEMANTIC_LAYER_PATH`).

**Patient data** (an MRN or patient id, ICD-10 codes, a health plan's member ids next to procedure
or provider codes, or health columns next to personal data) is analysed as a PHI-protected copy:
- names, contacts, DOB, notes and patient-level attributes are withheld;
- identifiers are pseudonymised;
- ZIP is cut to ZIP3 and ages over 90 are shown as 90;
- groups under 11 rows are pooled.

Diagnosis codes and exact admission, discharge and service dates are kept, because length of
stay, readmission and claims lag need them. **So the copy is not de-identified** under HIPAA Safe
Harbor: at best it is a limited data set, and every report on it says so. AnalystAI makes no HIPAA
claim. Exact dates reach Anthropic (the model) and E2B (the sandbox): a covered entity needs a
business associate agreement (BAA) with both, and a data use agreement for a limited data set.
Small counts (1–10 patients or encounters) in a report are flagged by the review. The limits are
listed in `docs/adr/0008-phi-and-domain-meaning.md`.

The code sandbox (E2B) receives the values of columns detected as personal (by name or by value)
only as one-way pseudonyms, and emails, phones, SSNs, cards and IPs inside other text are masked.
Detection has limits (listed in the ADR); on patient data the stricter rules above apply.

## Security

- **E2B sandbox** — LLM-generated Python runs in an isolated VM, never in the FastAPI process
- **SQL connector** — only `SELECT` statements are permitted; anything else is rejected before execution
- **File uploads** — 100 MB and 25 million cells; a larger body is refused before it is stored;
  the formats in "Data sources and limits"
- **Rate limiting** — 30 requests/minute per IP on the chat endpoint (via slowapi)
- **No secrets in code** — all credentials are loaded from environment variables; `.env` is gitignored

---

## License

MIT — see [LICENSE](LICENSE).
