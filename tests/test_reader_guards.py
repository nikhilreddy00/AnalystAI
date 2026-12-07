"""The reader's two source guards (P58-39): every parser call in the connectors names its bound,
and untrusted bytes are read only in the reader's child (6c-fixes-1a-r2a). They read the source
files, so mutmut's rewritten copy (untracked: `git ls-files` lists nothing there) can't run them:
listed in scripts/mutation.py's SOURCE_GUARDS (r2a review: a guard in tests/test_parser_bounds.py
failed the mutation stats run before any mutant)."""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ── every parser call names its bound ─────────────────────────────────────────────────────────

# the callee names that parse a file or a body into objects (by last name: aliases still match)
_PARSERS = {"read_csv", "read_excel", "read_json", "read_parquet", "read_table", "read_fwf",
            "read_xml", "read_html", "ExcelFile", "load_workbook", "JSONDecoder", "loads", "load",
            "reader", "DictReader", "read_arrow", "read_frame", "parquet_file", "ParquetFile",
            "_BoundedReader", "OpenpyxlReader", "iterparse", "fromstring", "json_normalize",
            "bounded_json", "safe_load", "model_validate_json", "parse", "parse_one"}
# a name too common to match alone (`bytes.decode`), matched as written
_DOTTED_PARSERS = {"jwt.decode"}
# Why a parse outside the reader's child is bounded, one meaning each (r2b: every product file)
OUR_FRAME = "the session's own parquet, written from a frame the reader's child already bounded"
MODEL_REPLY = "a model reply: bounded by the call's max_tokens"
MODEL_CODE = "code or SQL a model wrote: bounded by the call's max_tokens"
OUR_JSON = "JSON this app wrote and stored (Postgres, the run log, a checkpoint)"
NOT_A_PARSER = "a store's or connector's own load: what it parses is listed where it parses it"
OPERATOR_YAML = "a file the operator deploys (SEMANTIC_LAYER_PATH, the domain packs)"
# (file, innermost function or class or "<module>", the callee as written) → its bound.
# ponytail: a second call of the same callee inside a listed function isn't caught; a reviewer
# reads the function when its entry is touched.
_BOUNDS = {
    ("agents/analysis_agent.py", "_domain", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "e2b_frame", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "framed_bytes", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "run_analysis_agent", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "run_analysis_agent", "json.loads"):
        "the sandbox's last stdout line, ≤ executor._MAX_OUTPUT_JSON (r2b)",
    ("agents/cleaning_agent.py", "build_context", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "_chart_data", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "_chart_data", "json.loads"):
        "pandas' to_json of a chart's points (≤ the chart's rows)",
    ("agents/drill_down_agent.py", "run_drill_down_agent", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "run_drill_down_agent", "json.loads"): MODEL_REPLY,
    ("agents/ingestion_agent.py", "_seed_guard_from_last_turn", "read_frame"): OUR_FRAME,
    ("agents/ingestion_agent.py", "run_ingestion_agent", "connector.load"): NOT_A_PARSER,
    ("agents/insight_agent.py", "_ask", "json.loads"): MODEL_REPLY,
    ("agents/intake_agent.py", "_parse", "json.loads"): MODEL_REPLY,
    ("agents/intake_agent.py", "_spans", "read_frame"): OUR_FRAME,
    ("agents/intake_agent.py", "generate_data_narrative", "json.loads"): MODEL_REPLY,
    ("agents/intake_agent.py", "generate_proactive_questions", "json.loads"): MODEL_REPLY,
    ("agents/prose_judge.py", "flagged", "json.loads"): MODEL_REPLY,
    ("agents/quality_agent.py", "_ask", "json.loads"): MODEL_REPLY,
    ("agents/quality_agent.py", "_excerpt", "json.loads"):
        "a finding's result_excerpt, cut to ≤ 2,000 characters where it is written",
    ("agents/quality_agent.py", "_verify", "json.loads"): MODEL_REPLY,
    ("agents/sql_agent.py", "_parse", "json.JSONDecoder"): MODEL_REPLY,
    ("agents/targeted_analysis_agent.py", "_answer", "read_frame"): OUR_FRAME,
    ("agents/visualization_agent.py", "run_visualization_agent", "read_frame"): OUR_FRAME,
    ("api/auth.py", "_decode_token", "jwt.decode"):
        "a bearer token in a request header: bounded by the server's header-size limit",
    ("api/routes/chat.py", "_last_turn_pii", "read_frame"): OUR_FRAME,
    ("api/routes/chat.py", "chat", "session_store.load"): NOT_A_PARSER,
    ("api/routes/dashboard.py", "_latest_frame", "pq.ParquetFile"): OUR_FRAME + " (its footer)",
    ("api/routes/dashboard.py", "chart_feedback", "store.load"): NOT_A_PARSER,
    ("api/routes/runs.py", "report_pptx", "request.app.state.session_store.load"): NOT_A_PARSER,
    ("api/routes/sessions.py", "get_session_conversation", "store.load"): NOT_A_PARSER,
    ("api/routes/sessions.py", "get_session_data", "store.load"): NOT_A_PARSER,
    ("api/routes/sessions.py", "get_session_results", "store.load"): NOT_A_PARSER,
    ("connectors/api_connector.py", "_page", "bounded_json"): "the JSON rule: values built",
    ("connectors/api_connector.py", "_pages", "bounded_json"):
        "the JSON rule, one budget across the load's pages",
    ("connectors/api_connector.py", "_read", "pd.json_normalize"):
        "records already bounded by the JSON rule and MAX_RECORDS",
    ("connectors/base.py", "bounded_json", "json.JSONDecoder"): "the JSON rule itself",
    ("connectors/imports.py", "get_json", "bounded_json"): "the JSON rule: values built",
    ("connectors/sheets_connector.py", "_client", "json.loads"):
        "the service-account key the user pasted (bounded by the request body)",
    ("connectors/sql_connector.py", "_unlisted_tables", "sqlglot.parse_one"): MODEL_CODE,
    ("connectors/csv_connector.py", "_layout", "csv.reader"): "_SAMPLE_CHARS",
    ("connectors/csv_connector.py", "_read_text_table", "pd.read_csv"):
        "_MAX_COLUMNS and _MAX_CELLS from the header and the lines",
    ("connectors/csv_connector.py", "_json_records", "bounded_json"): "the JSON rule",
    ("connectors/csv_connector.py", "_read_bytes", "pd.read_json"):
        "records × (paths + 1) ≤ _MAX_JSON_CELLS, counted by _json_records first",
    ("connectors/csv_connector.py", "_read_bytes", "pd.json_normalize"): "the same records",
    ("connectors/csv_connector.py", "_read_xlsx", "_BoundedReader"):
        "cells as built (_MAX_XLSX_CELLS); the rest by the reader's child (read_untrusted)",
    ("connectors/csv_connector.py", "_read_xlsx", "reader.parse"):
        "the same reader's sheets, cells as built (_MAX_XLSX_CELLS)",
    ("connectors/csv_connector.py", "_readable_size", "parquet_file"):
        "the footer only (its rows, values, nested values, unpacked size)",
    ("connectors/csv_connector.py", "_read_parquet", "parquet_file"): "the schema only",
    ("connectors/csv_connector.py", "_read_parquet", "read_arrow"):
        "_MAX_PARQUET_UNPACKED, from the footer (_readable_size)",
    ("connectors/csv_connector.py", "_read_parquet", "read_frame"):
        "_MAX_PARQUET_UNPACKED measured on the dictionaries first",
    ("connectors/csv_connector.py", "_read_in_child", "pickle.load"):
        "the reader's own child's result, its file ≤ _MAX_RESULT before it is read",
    ("domain_pack/pack.py", "load_packs", "yaml.safe_load"): OPERATOR_YAML,
    ("guardrails.py", "_documented", "sqlglot.parse_one"): "the vendors' documented calls, ours",
    ("guardrails.py", "_is_sql_text", "sqlglot.parse_one"): MODEL_CODE,
    ("guardrails.py", "_refusal", "sqlglot.parse"): MODEL_CODE,
    ("guardrails.py", "check_code", "ast.parse"): MODEL_CODE,
    ("guardrails.py", "code_column_refs", "ast.parse"): MODEL_CODE,
    ("guardrails.py", "sql_fanout", "sqlglot.parse_one"): MODEL_CODE,
    ("guardrails.py", "sql_uses_metric", "sqlglot.parse_one"): MODEL_CODE,
    ("memory/run_store.py", "_plain", "json.loads"): OUR_JSON,
    ("memory/run_store.py", "_run", "json.loads"): OUR_JSON,
    ("memory/run_store.py", "_seal", "json.loads"): OUR_JSON,
    ("memory/run_store.py", "events_after", "json.loads"): OUR_JSON,
    ("memory/session_data.py", "parquet_file", "pq.ParquetFile"): "the caller's bound",
    ("memory/session_data.py", "read_arrow", "parquet_file"): "the caller's bound",
    ("memory/session_data.py", "read_frame", "read_arrow"): "the caller's bound",
    ("memory/session_store.py", "_dataset", "ConnectorConfig.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "_datasets", "ConnectorConfig.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "_dec_secrets", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "_import", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "_import_rec", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "_load", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "_load", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "_own_upload", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "_version", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "delete_import", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "get_dashboard", "ChartConfig.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "get_latest_analysis", "AnalysisSession.model_validate_json"):
        OUR_JSON,
    ("memory/session_store.py", "load", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("orchestrator/graph.py", "analysis_node", "read_frame"): OUR_FRAME,
    ("orchestrator/graph.py", "ingestion_node", "read_frame"): OUR_FRAME,
    ("orchestrator/graph.py", "targeted_analysis_node", "read_frame"): OUR_FRAME,
    ("orchestrator/runner.py", "_restore_frame", "read_frame"): OUR_FRAME,
    ("orchestrator/runner.py", "execute", "deps.session_store.load"): NOT_A_PARSER,
    ("orchestrator/runner.py", "loads_typed", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("sandbox/executor.py", "_parquet_to_csv_bytes", "read_frame"): OUR_FRAME,
    ("semantic_layer.py", "configured_layer", "load"): NOT_A_PARSER,
    ("semantic_layer.py", "file_layers", "load"): NOT_A_PARSER,
    ("semantic_layer.py", "load", "yaml.safe_load"): OPERATOR_YAML,
    ("semantic_layer.py", "parsed", "sqlglot.parse_one"): OPERATOR_YAML,
}


def _product_files() -> list[str]:
    """Every tracked Python file the product runs: all but the dev tools (tests/, evals/ — not
    in the image — and scripts/). A new directory is in by default (r2b)."""
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.split()
    assert files, "git lists no files here: this guard can't run in mutmut's copy (SOURCE_GUARDS)"
    return [f for f in files if not f.startswith(("tests/", "evals/", "scripts/"))]


def _parser_calls(planted: dict[str, str] | None = None) -> set[tuple[str, str, str]]:
    """(file, innermost function or class or "<module>", the callee as written) of every parser
    call in the product; `planted` adds code to a file (the guard's own test)."""
    planted = planted or {}
    found = set()
    for rel in _product_files():
        tree = ast.parse((ROOT / rel).read_text() + planted.get(rel, ""))
        alias = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                 for a in n.names if a.asname and a.name in _PARSERS}   # read_excel as rx

        def visit(node, where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                where = node.name
            if isinstance(node, ast.Call):
                c = node.func
                name = c.attr if isinstance(c, ast.Attribute) else getattr(c, "id", None)
                callee = ast.unparse(c)
                if (name and alias.get(name, name) in _PARSERS) or callee in _DOTTED_PARSERS:
                    found.add((rel, where, callee))
            for child in ast.iter_child_nodes(node):
                visit(child, where)
        visit(tree, "<module>")
    return found


def test_every_parser_call_names_its_bound():
    found = _parser_calls()
    assert found - _BOUNDS.keys() == set(), "a parser without a bound: add its bound and here"
    assert _BOUNDS.keys() - found == set(), "a listed parser call is gone: drop its entry"


def test_the_guard_finds_a_parser_added_without_a_bound():
    """The guard itself, on a planted call under an alias (CODING_STANDARDS: a guard proves
    itself): in the reader, in another product directory (r2b), at module level, in a class."""
    for rel, call, where, callee in [
            ("connectors/csv_connector.py", "import pandas as p\n    return p.read_excel(b)",
             "_planted", "p.read_excel"),
            ("connectors/csv_connector.py", "from pandas import read_excel as rx\n    return rx(b)",
             "_planted", "rx"),
            ("agents/intake_agent.py", "return json.loads(b)", "_planted", "json.loads"),
            ("api/auth.py", "return jwt.decode(b, 'k')", "_planted", "jwt.decode")]:
        planted = f"\n\ndef _planted(b):\n    {call}\n"
        assert (rel, where, callee) in _parser_calls({rel: planted})
    assert ("memory/run_store.py", "<module>", "yaml.safe_load") in \
        _parser_calls({"memory/run_store.py": "\nX = yaml.safe_load(open('x'))\n"})
    assert ("worker/__main__.py", "_Planted", "pd.read_csv") in \
        _parser_calls({"worker/__main__.py": "\nclass _Planted:\n    x = pd.read_csv('x')\n"})


def test_bytes_decode_is_not_a_parser_but_jwt_decode_is():
    found = _parser_calls({"api/auth.py": "\n\ndef _planted(b):\n    return b.decode()\n"})
    assert not any(where == "_planted" for _, where, _ in found)


# ── untrusted bytes are read only in the reader's child (r2a) ─────────────────────────────────
# Where the in-process reader may be named, each with why its bytes aren't untrusted. Any other
# reference (a call, `to_thread(_read_bytes, …)`, an alias, getattr by name) fails here.
_IN_PROCESS = {
    ("connectors/csv_connector.py", "_child"): "the child itself: its default target",
    ("evals/run.py", "working_frame"): "a dataset evals generate (datagen)",
    ("evals/run.py", "_intake_data"): "a dataset evals generate (datagen)",
    ("evals/run.py", "cleaning_pack_frame"): "a dataset evals generate (datagen)",
    ("evals/snapshot.py", "deterministic"): "a dataset evals generate (datagen)",
    ("scripts/record_import.py", "mismatched"):
        "the vendor's own export a developer downloaded to record a fixture",
}


def _reader_references(planted: str = "") -> set[tuple[str, str]]:
    """(file, innermost function) of every reference to `_read_bytes` outside tests/, by name,
    by alias or by a getattr naming it; `planted` is code added to evals/run.py."""
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.split()
    assert files, "git lists no files here: this guard can't run in mutmut's copy (SOURCE_GUARDS)"
    found = set()
    for rel in files:
        if rel.startswith("tests/"):
            continue
        src = (ROOT / rel).read_text() + (planted if rel == "evals/run.py" else "")
        if "_read_bytes" not in src:
            continue
        tree = ast.parse(src)
        names = {"_read_bytes"} | {a.asname for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                                   for a in n.names if a.name == "_read_bytes" and a.asname}

        def visit(node, where):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                where = node.name
            named = ((isinstance(node, ast.Name) and node.id in names)
                     or (isinstance(node, ast.Attribute) and node.attr == "_read_bytes")
                     or (isinstance(node, ast.Constant) and node.value == "_read_bytes"
                         and where is not None))
            if named and not (rel == "connectors/csv_connector.py" and where is None):
                found.add((rel, where))
            for child in ast.iter_child_nodes(node):
                visit(child, where)
        visit(tree, None)
    return found


def test_untrusted_bytes_are_read_only_in_the_child():
    assert _reader_references() == set(_IN_PROCESS), \
        "read untrusted bytes with read_untrusted; bytes we generate go on _IN_PROCESS with why"


@pytest.mark.parametrize("planted", [
    "def _planted(b):\n    return _read_bytes(b, '.csv')",
    "def _planted(b):\n    import asyncio\n    return asyncio.to_thread(_read_bytes, b, '.csv')",
    "def _planted(b):\n    from connectors.csv_connector import _read_bytes as rb\n    return rb(b, '.csv')",
    "def _planted(b):\n    from connectors import csv_connector as m\n    return m._read_bytes(b, '.csv')",
    "def _planted(b):\n    import connectors.csv_connector as m\n    return getattr(m, '_read_bytes')(b, '.csv')",
])
def test_the_guard_sees_every_way_to_name_the_reader(planted):
    assert ("evals/run.py", "_planted") in _reader_references("\n\n" + planted + "\n")
