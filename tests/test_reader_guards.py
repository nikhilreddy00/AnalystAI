"""The reader's two source guards (P58-39): every parser call in the connectors names its bound,
and untrusted bytes are read only in the reader's child (6c-fixes-1a-r2a). They read the source
files, so mutmut's rewritten copy (untracked: `git ls-files` lists nothing there) can't run them:
listed in scripts/mutation.py's SOURCE_GUARDS (r2a review: a guard in tests/test_parser_bounds.py
failed the mutation stats run before any mutant)."""
from __future__ import annotations

import ast
import importlib
import importlib.util
import subprocess
from pathlib import Path

import pytest

from scripts.references import references

ROOT = Path(__file__).resolve().parent.parent


# ── every parser use names its bound ──────────────────────────────────────────────────────────
# An allow list by module of origin (r2b review, D1-38: a list of parser names missed a parser
# passed by reference and every name it never listed). Every attribute of a parsing module, called
# or named (an argument, a keyword, an assignment), is a parser with a bound in _BOUNDS or a listed
# non-parser. ponytail: a parse inside another library (gspread, e2b, httpx) is out of its sight,
# and an object a parser returns is judged where it was built (`reader.parse` is the reader's).

# modules whose attributes parse a file or a body into objects, or build what does
_PARSING_MODULES = {"pandas", "pyarrow", "json", "openpyxl", "zipfile", "xml", "yaml", "msgpack",
                    "pickle", "csv", "jwt", "sqlglot", "ast", "tomllib", "lxml", "orjson"}
# every other module the product imports, read and judged not to parse a file or a body (a new
# import fails test_every_imported_module_is_judged until it is put here or above, r2b review 2).
# ponytail: judged by module; numpy's file readers are named one by one in _PARSING_ORIGINS, and
# a client that parses its own replies (gspread, e2b, httpx, qdrant) is out of sight (see above)
_NON_PARSING_MODULES = {
    "__future__", "abc", "asyncio", "atexit", "base64", "collections", "concurrent", "contextlib",
    "contextvars", "dataclasses", "datetime", "decimal", "difflib", "enum", "errno", "fcntl",
    "functools",
    "hashlib", "hmac", "inspect", "io", "ipaddress", "itertools", "logging", "math",
    "multiprocessing",
    "numbers", "os", "pathlib", "re", "resource", "shutil", "signal", "socket", "ssl", "sys",
    "tempfile", "threading", "time", "traceback", "typing", "unicodedata", "urllib", "uuid",
    "warnings", "weakref", "zlib", "zoneinfo",                                       # stdlib
    "anthropic", "anyio", "certifi", "chardet", "cryptography", "e2b_code_interpreter", "fastapi",
    "google", "gspread", "httpcore", "httpx", "langgraph", "matplotlib", "numpy", "pptx",
    "psycopg", "psycopg_pool", "pydantic", "pydantic_settings", "qdrant_client", "scipy",
    "seaborn", "slowapi", "sqlalchemy", "starlette"}                                 # installed
# parsers inside a module judged non-parsing, by origin
_PARSING_ORIGINS = {"numpy.load", "numpy.loadtxt", "numpy.genfromtxt", "numpy.fromfile",
                    "numpy.fromregex", "numpy.memmap"}
# our own wrappers, by the names that parse (the rest of these modules is not a parser)
_OWN_PARSERS = {"memory.session_data": {"read_frame", "read_arrow", "parquet_file"},
                "connectors.base": {"bounded_json"},
                "connectors.csv_connector": {"_BoundedReader"}}
# methods on objects of ours or a client's that parse their body, matched by name on any receiver
_PARSING_METHODS = {"json", "model_validate_json", "validate_json"}
# attributes of a parsing module that build or test values in memory, or write: by origin, a
# family by its prefix. Exception classes and `ast` node classes are derived (_non_parser).
_NON_PARSERS = {
    "pandas.DataFrame", "pandas.Series", "pandas.Index", "pandas.MultiIndex", "pandas.array",
    "pandas.Grouper", "pandas.NA", "pandas.NaT", "pandas.Period", "pandas.PeriodDtype",
    "pandas.PeriodIndex", "pandas.Timedelta", "pandas.Timestamp", "pandas.Timestamp.today",
    "pandas.DateOffset", "pandas.MultiIndex.from_arrays",
    "pandas.concat", "pandas.crosstab", "pandas.merge_asof", "pandas.unique", "pandas.isna",
    "pandas.notna", "pandas.date_range", "pandas.period_range", "pandas.to_datetime",
    "pandas.to_numeric", "pandas.util.hash_pandas_object", "pandas.api.types.",
    "pandas.offsets.", "json.dumps", "json.detect_encoding", "csv.writer", "pickle.dump",
    "pyarrow.Table", "pyarrow.BufferReader", "pyarrow.set_memory_pool",
    "pyarrow.system_memory_pool", "pyarrow.types.", "pyarrow.compute.", "ast.walk", "sqlglot",
    "sqlglot.exp", "sqlglot.exp.column", "sqlglot.exp.to_identifier", "sqlglot.TokenType.",
    "sqlglot.optimizer.scope.traverse_scope"}   # exp's node classes are derived; maybe_parse isn't
# Why a parse outside the reader's child is bounded, one meaning each (r2b: every product file)
OUR_FRAME = "the session's own parquet, written from a frame the reader's child already bounded"
MODEL_REPLY = "a model reply: bounded by the call's max_tokens"
MODEL_CODE = "code or SQL a model wrote: bounded by the call's max_tokens"
OUR_JSON = "JSON this app wrote and stored (Postgres, the run log, a checkpoint)"
OPERATOR_SERVICE = "a reply from a service the operator configures (Supabase's JWKS, Ollama)"
TOKEN = "a bearer token in a request header: bounded by the server's header-size limit"
OPERATOR_YAML = "a file the operator deploys (SEMANTIC_LAYER_PATH, the domain packs)"
# P58-86 (1b-1): bounded at the stream, every channel e2b sends, measured against the widest
# result a frame the reader admits gives (names bounded in normalize_frame; the briefing built
# outside the sandbox): tests/test_sandbox_output.py
SANDBOX_STDOUT = "the sandbox's output: sandbox.executor.OUTPUT_BUDGET over every e2b channel"
# (file, innermost function or class or "<module>", the callee as written) → its bound.
# ponytail: a second call of the same callee inside a listed function isn't caught; a reviewer
# reads the function when its entry is touched.
_BOUNDS = {
    ("agents/analysis_agent.py", "_domain", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "e2b_frame", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "framed_bytes", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "head_preview", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "head_preview", "parquet_file"): OUR_FRAME,
    ("agents/analysis_agent.py", "head_preview", "json.loads"):
        "json.dumps of the preview just built from our frame (≤ 5 rows × 50 columns)",
    ("agents/analysis_agent.py", "run_analysis_agent", "read_frame"): OUR_FRAME,
    ("agents/analysis_agent.py", "run_analysis_agent", "json.loads"): SANDBOX_STDOUT,
    ("agents/cleaning_agent.py", "build_context", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "_chart_data", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "_chart_data", "json.loads"):
        "pandas' to_json of a chart's points (≤ the chart's rows)",
    ("agents/drill_down_agent.py", "run_drill_down_agent", "read_frame"): OUR_FRAME,
    ("agents/drill_down_agent.py", "run_drill_down_agent", "json.loads"): MODEL_REPLY,
    ("agents/ingestion_agent.py", "_seed_guard_from_last_turn", "read_frame"): OUR_FRAME,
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
    ("api/auth.py", "_decode_token", "jwt.decode"): TOKEN,
    ("api/auth.py", "_decode_token", "jwt.get_unverified_header"): TOKEN,
    ("api/auth.py", "_signing_key", "jwt.get_unverified_header"): TOKEN,
    ("api/auth.py", "_jwk_client", "jwt.PyJWKClient"): OPERATOR_SERVICE,
    ("api/routes/chat.py", "_last_turn_pii", "read_frame"): OUR_FRAME,
    ("api/routes/dashboard.py", "_latest_frame", "pq.ParquetFile"): OUR_FRAME + " (its footer)",
    ("api/routes/dashboard.py", "_latest_frame", "pd.read_parquet"): OUR_FRAME,
    ("connectors/api_connector.py", "_page_target", "bounded_json"):
        "the JSON rule, in the reader's child (its RLIMITs bound the memory)",
    ("connectors/api_connector.py", "_load_target", "bounded_json"):
        "the JSON rule, one budget across the load's pages, in the reader's child",
    ("connectors/api_connector.py", "_load_target", "pd.json_normalize"):
        "records bounded by the JSON rule and MAX_RECORDS, in the reader's child",
    ("connectors/base.py", "bounded_json", "json.JSONDecoder"): "the JSON rule itself",
    ("connectors/imports.py", "get_json", "bounded_json"): "the JSON rule: values built",
    ("connectors/sheets_connector.py", "_client", "json.loads"):
        "the service-account key the user pasted (bounded by the request body)",
    ("connectors/sql_connector.py", "_unlisted_tables", "sqlglot.parse_one"): MODEL_CODE,
    ("connectors/sql_connector.py", "_canonical", "sqlglot.tokenize"): MODEL_CODE,
    ("connectors/csv_connector.py", "_layout", "csv.reader"): "_SAMPLE_CHARS",
    ("connectors/csv_connector.py", "_read_text_table", "pd.read_csv"):
        "_MAX_COLUMNS and _MAX_CELLS from the header and the lines",
    ("connectors/csv_connector.py", "_json_records", "bounded_json"): "the JSON rule",
    ("connectors/csv_connector.py", "_read_bytes", "pd.read_json"):
        "records × (paths + 1) ≤ _MAX_JSON_CELLS, counted by _json_records first",
    ("connectors/csv_connector.py", "_read_bytes", "pd.json_normalize"): "the same records",
    ("connectors/csv_connector.py", "_read_xlsx", "_BoundedReader"):
        "cells as built (_MAX_XLSX_CELLS); the rest by the reader's child (read_untrusted)",
    ("connectors/csv_connector.py", "_BoundedReader", "OpenpyxlReader"):
        "the base _BoundedReader bounds: cells as built (_MAX_XLSX_CELLS)",
    ("connectors/csv_connector.py", "_readable_size", "zipfile.ZipFile"):
        "in the reader's child only (_read_bytes): the OS bounds it",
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
    ("guardrails.py", "_is_sql_text", "sqlglot.tokenize"): MODEL_CODE,
    ("guardrails.py", "_invisible_outside_quotes", "sqlglot.tokenize"): MODEL_CODE,
    ("guardrails.py", "_tsql_batch_word", "sqlglot.tokenize"): MODEL_CODE,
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
    ("memory/session_store.py", "end_interrupted_refreshes", "json.loads"): OUR_JSON,
    ("memory/session_store.py", "get_dashboard", "ChartConfig.model_validate_json"): OUR_JSON,
    ("memory/session_store.py", "get_latest_analysis", "AnalysisSession.model_validate_json"):
        OUR_JSON,
    ("memory/session_store.py", "load", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("memory/vector_store.py", "_embed", "response.json"): OPERATOR_SERVICE,
    ("orchestrator/graph.py", "analysis_node", "read_frame"): OUR_FRAME,
    ("orchestrator/graph.py", "ingestion_node", "read_frame"): OUR_FRAME,
    ("orchestrator/graph.py", "targeted_analysis_node", "read_frame"): OUR_FRAME,
    ("orchestrator/runner.py", "_restore_frame", "read_frame"): OUR_FRAME,
    ("orchestrator/runner.py", "loads_typed", "AnalysisSession.model_validate_json"): OUR_JSON,
    ("sandbox/executor.py", "_parquet_to_csv_bytes", "read_frame"): OUR_FRAME,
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


def _origin_parses(origin: str) -> bool:
    if origin.split(".")[0] in _PARSING_MODULES or any(
            origin == p or origin.startswith(p + ".") for p in _PARSING_ORIGINS):
        return True
    return any(origin.startswith(mod + ".") and origin[len(mod) + 1:].split(".")[0] in names
               for mod, names in _OWN_PARSERS.items())


def _non_parser(origin: str) -> bool:
    """Listed (exactly, or under a family's prefix), or derived: an exception class, an `ast`
    node class or a `sqlglot` expression class, so a new one needs no entry."""
    from sqlglot.expressions.core import Expr   # every node's base (Func and Query skip Expression)
    if origin in _NON_PARSERS or any(p.endswith(".") and origin.startswith(p)
                                     for p in _NON_PARSERS):
        return True
    parts = origin.split(".")
    for cut in range(len(parts), 0, -1):   # the longest importable module, then its attributes
        try:
            obj = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        try:
            for attr in parts[cut:]:
                obj = getattr(obj, attr)
        except AttributeError:
            return False
        return isinstance(obj, type) and issubclass(obj, (BaseException, ast.AST, Expr))
    return False


def _from_module(rel: str, node: ast.ImportFrom) -> str:
    """The module a `from ... import` names: a relative one resolved against its file's package
    (the file's directory, for a module and an `__init__` alike: 1b-3c, the guard skipped them).
    One that can't resolve fails the guard by its file, never a crash."""
    if not node.level:
        return node.module
    try:
        return importlib.util.resolve_name("." * node.level + (node.module or ""),
                                           rel.rpartition("/")[0].replace("/", "."))
    except (ImportError, ValueError) as exc:
        raise AssertionError(f"{rel}: {ast.unparse(node)}: {exc}") from None


def _parser_calls(planted: dict[str, str] | None = None) -> set[tuple[str, str, str]]:
    """(file, innermost function or class or "<module>", the name as written) of every use of a
    parser in the product, called or not; `planted` adds code to a file (the guard's own test)."""
    planted = planted or {}
    found = set()
    for rel in _product_files():
        tree = ast.parse((ROOT / rel).read_text() + planted.get(rel, ""))
        names: dict[str, str] = {}   # a local name → its dotted origin, from every import
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    names[a.asname or a.name.split(".")[0]] = a.name if a.asname else \
                        a.name.split(".")[0]
            elif isinstance(n, ast.ImportFrom):
                module = _from_module(rel, n)
                for a in n.names:
                    if a.name == "*":   # binds names the guard can't follow: a finding no bound lists
                        found.add((rel, "<module>", f"from {module} import *"))
                    names[a.asname or a.name] = f"{module}.{a.name}"
        here = rel[:-3].replace("/", ".")
        for own in _OWN_PARSERS.get(here, ()):   # an own parser used in the file that defines it
            names.setdefault(own, f"{here}.{own}")

        def visit(node, where, inner=False):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                where = node.name
            if isinstance(node, (ast.Attribute, ast.Name)) and not inner:   # outermost only
                chain, root = [], node
                while isinstance(root, ast.Attribute):
                    chain.append(root.attr)
                    root = root.value
                if isinstance(root, ast.Name) and root.id in names:
                    origin = ".".join([names[root.id], *reversed(chain)])
                    if _origin_parses(origin) and not _non_parser(origin):
                        found.add((rel, where, ast.unparse(node)))
            if isinstance(node, ast.Attribute) and node.attr in _PARSING_METHODS:
                found.add((rel, where, ast.unparse(node)))
            for child in ast.iter_child_nodes(node):
                visit(child, where, isinstance(node, ast.Attribute) and child is node.value)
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
        _parser_calls({"memory/run_store.py": "\nimport yaml\nX = yaml.safe_load(open('x'))\n"})
    assert ("worker/__main__.py", "_Planted", "pd.read_csv") in _parser_calls(
        {"worker/__main__.py": "\nimport pandas as pd\nclass _Planted:\n    x = pd.read_csv('x')\n"})


@pytest.mark.parametrize("call, callee", [
    ("import pandas as pd\n    return pd.read_orc(b)", "pd.read_orc"),   # never listed anywhere
    ("import asyncio, pandas as pd\n    return asyncio.to_thread(pd.read_parquet, b)",
     "pd.read_parquet"),                                                  # passed by reference
    ("import pandas as pd\n    return run(target=pd.read_feather)", "pd.read_feather"),   # keyword
    ("from pandas import read_pickle as rp\n    f = rp\n    return f(b)", "rp"),   # alias, assigned
    ("import zipfile\n    return zipfile.ZipFile(b)", "zipfile.ZipFile"),
    ("import ast\n    return ast.literal_eval(b)", "ast.literal_eval"),
    ("return client.get(b).json()", "client.get(b).json"),                # a method by its name
    ("from memory.session_data import read_frame as rf\n    return rf(b)", "rf"),   # our own
])
def test_every_module_attribute_is_a_bound_parser_or_a_listed_non_parser(call, callee):
    """The allow list by module of origin (r2b review): each shape the name list missed."""
    planted = f"\n\ndef _planted(b):\n    {call}\n"
    assert ("worker/__main__.py", "_planted", callee) in \
        _parser_calls({"worker/__main__.py": planted})


@pytest.mark.parametrize("rel, call", [
    ("memory/run_store.py", "from .session_data import read_frame as rf\n    return rf(b)"),
    ("memory/__init__.py", "from .session_data import read_frame as rf\n    return rf(b)"),
    ("memory/run_store.py", "from . import session_data as sd\n    return sd.read_frame(b)"),
])
def test_a_relative_import_is_read_as_its_module(rel, call):
    """1b-3c (r2b): the guard skipped every `from .x import y` (domain_pack/__init__.py alone has
    8): a parser imported that way was never seen."""
    planted = f"\n\ndef _planted(b):\n    {call}\n"
    callee = call.split("return ")[1].split("(")[0]
    assert (rel, "_planted", callee) in _parser_calls({rel: planted})


def test_a_relative_import_resolves_from_the_files_package_and_a_bad_one_fails_by_name():
    parse = lambda src: ast.parse(src).body[0]   # noqa: E731
    assert _from_module("api/routes/chat.py", parse("from ..lib import report")) == "api.lib"
    assert _from_module("api/routes/chat.py", parse("from . import x")) == "api.routes"
    assert _from_module("api/__init__.py", parse("from .lib.report import x")) == "api.lib.report"
    assert _from_module("api/x.py", parse("from os import path")) == "os"
    for rel, src in [("api/routes/chat.py", "from ...x import y"), ("main.py", "from .x import y")]:
        with pytest.raises(AssertionError, match=rel):
            _from_module(rel, parse(src))


def test_a_star_import_is_a_finding_no_bound_lists():
    found = _parser_calls({"worker/__main__.py": "\nfrom pandas import *\n"})
    assert ("worker/__main__.py", "<module>", "from pandas import *") in found
    assert ("memory/run_store.py", "<module>", "from memory.session_data import *") in \
        _parser_calls({"memory/run_store.py": "\nfrom .session_data import *\n"})


def _unjudged_modules(planted: dict[str, str] | None = None) -> set[str]:
    """Top-level modules the product imports that are neither ours, parsing nor judged not."""
    planted, files = planted or {}, _product_files()
    own = {f.split("/")[0].removesuffix(".py") for f in files}
    mods = set()
    for rel in files:
        for n in ast.walk(ast.parse((ROOT / rel).read_text() + planted.get(rel, ""))):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                mods.add(_from_module(rel, n).split(".")[0])
    return mods - own - _PARSING_MODULES - _NON_PARSING_MODULES


def test_every_imported_module_is_judged():
    """The parsing modules are an allow list only if every other import was judged (r2b review
    2: `tarfile`, `np.loadtxt`, `duckdb` would have passed unseen)."""
    assert _unjudged_modules() == set(), "judge it: _PARSING_MODULES or _NON_PARSING_MODULES"
    assert _unjudged_modules({"worker/__main__.py": "\nimport tarfile\n"}) == {"tarfile"}
    assert _unjudged_modules({"worker/__main__.py": "\nfrom duckdb import sql\n"}) == {"duckdb"}
    for call, callee in [("import numpy as np\n    return np.loadtxt(b)", "np.loadtxt"),
                         ("from sqlglot import exp\n    return exp.maybe_parse(b)",
                          "exp.maybe_parse")]:
        planted = f"\n\ndef _planted(b):\n    {call}\n"
        assert ("worker/__main__.py", "_planted", callee) in \
            _parser_calls({"worker/__main__.py": planted})


def test_values_errors_and_syntax_nodes_are_not_parsers():
    """The must-pass side: building values, an exception class, an `ast` node, a `sqlglot`
    expression, `bytes.decode`. Exceptions and nodes are derived, so a new one needs no entry."""
    planted = ("\n\ndef _planted(b):\n    import pandas as pd, json, ast, sqlglot, zipfile\n"
               "    x = pd.DataFrame(pd.to_numeric(b)), json.dumps(b), ast.Name, ast.walk(b)\n"
               "    y = sqlglot.exp.Column, sqlglot.errors.ParseError, zipfile.BadZipFile\n"
               "    z = pd.errors.ParserError, json.JSONDecodeError, b.decode()\n"
               "    return x, y, z\n")
    found = _parser_calls({"worker/__main__.py": planted})
    assert not any(where == "_planted" for _, where, _ in found), found


def test_every_listed_non_parser_names_a_real_attribute():
    """A typo or a removed attribute in _NON_PARSERS would allow a name nothing has."""
    missing = object()
    for entry in _NON_PARSERS:
        obj, path = None, ""
        for part in entry.rstrip(".").split("."):   # a submodule is imported, an attribute read
            path = f"{path}.{part}" if path else part
            got = missing if obj is None else getattr(obj, part, missing)
            if got is missing:
                try:
                    got = importlib.import_module(path)
                except ImportError:
                    pytest.fail(f"{entry}: no {path}")
            obj = got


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
    return references("_read_bytes", planted=planted)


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

# Every path into the reader's child (`read_untrusted`): docs/channels.md, checked by
# tests/test_channels.py (moved there in 6c-fixes-1b-v-2).
