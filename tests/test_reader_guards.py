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
            "bounded_json"}
# (file, function, callee) → its bound. ponytail: a second call inside a listed function isn't
# caught; a reviewer reads the function when its entry is touched.
_BOUNDS = {
    ("connectors/api_connector.py", "_page", "bounded_json"): "the JSON rule: values built",
    ("connectors/api_connector.py", "_pages", "bounded_json"):
        "the JSON rule, one budget across the load's pages",
    ("connectors/api_connector.py", "_read", "json_normalize"):
        "records already bounded by the JSON rule and MAX_RECORDS",
    ("connectors/base.py", "bounded_json", "JSONDecoder"): "the JSON rule itself",
    ("connectors/imports.py", "get_json", "bounded_json"): "the JSON rule: values built",
    ("connectors/sheets_connector.py", "_client", "loads"):
        "the service-account key the user pasted (bounded by the request body)",
    ("connectors/csv_connector.py", "_layout", "reader"): "_SAMPLE_CHARS",
    ("connectors/csv_connector.py", "_read_text_table", "read_csv"):
        "_MAX_COLUMNS and _MAX_CELLS from the header and the lines",
    ("connectors/csv_connector.py", "_json_records", "bounded_json"): "the JSON rule",
    ("connectors/csv_connector.py", "_read_bytes", "read_json"):
        "records × (paths + 1) ≤ _MAX_JSON_CELLS, counted by _json_records first",
    ("connectors/csv_connector.py", "_read_bytes", "json_normalize"): "the same records",
    ("connectors/csv_connector.py", "_read_xlsx", "_BoundedReader"):
        "cells as built (_MAX_XLSX_CELLS); the rest by the reader's child (read_untrusted)",
    ("connectors/csv_connector.py", "_readable_size", "parquet_file"):
        "the footer only (its rows, values, nested values, unpacked size)",
    ("connectors/csv_connector.py", "_read_parquet", "parquet_file"): "the schema only",
    ("connectors/csv_connector.py", "_read_parquet", "read_arrow"):
        "_MAX_PARQUET_UNPACKED, from the footer (_readable_size)",
    ("connectors/csv_connector.py", "_read_parquet", "read_frame"):
        "_MAX_PARQUET_UNPACKED measured on the dictionaries first",
    ("connectors/csv_connector.py", "_read_in_child", "load"):
        "the reader's own child's result, its file ≤ _MAX_RESULT before it is read",
    ("memory/session_data.py", "parquet_file", "ParquetFile"): "the caller's bound",
    ("memory/session_data.py", "read_arrow", "parquet_file"): "the caller's bound",
    ("memory/session_data.py", "read_frame", "read_arrow"): "the caller's bound",
}


def _parser_calls(planted: str = "") -> set[tuple[str, str, str]]:
    """(file, function, callee) of every parser call; `planted` is code added to the reader."""
    files = sorted((ROOT / "connectors").glob("*.py")) + [ROOT / "memory/session_data.py"]
    found = set()
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        src = f.read_text() + (planted if rel == "connectors/csv_connector.py" else "")
        tree = ast.parse(src)
        alias = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                 for a in n.names if a.asname and a.name in _PARSERS}   # read_excel as rx
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    c = node.func
                    name = c.attr if isinstance(c, ast.Attribute) else getattr(c, "id", None)
                    name = alias.get(name, name)
                    if name in _PARSERS:
                        found.add((rel, fn.name, name))
    return found


def test_every_parser_call_names_its_bound():
    found = _parser_calls()
    assert found - _BOUNDS.keys() == set(), "a parser without a bound: add its bound and here"
    assert _BOUNDS.keys() - found == set(), "a listed parser call is gone: drop its entry"


def test_the_guard_finds_a_parser_added_without_a_bound():
    """The guard itself, on a planted call under an alias (CODING_STANDARDS: a guard proves
    itself)."""
    for call in ("import pandas as p\n    return p.read_excel(b)",
                 "from pandas import read_excel as rx\n    return rx(b)"):
        planted = f"\n\ndef _planted(b):\n    {call}\n"
        assert ("connectors/csv_connector.py", "_planted", "read_excel") in _parser_calls(planted)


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
