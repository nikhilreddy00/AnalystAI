"""Bigger uploads (5.8c, ADR-0010 amendment): the cap rises on today's one reader to what a measured
read holds (100 MB and 25 million cells: a peak under 1.5 GB and 10 s, measured as the process).
The must-read corpus comes first (5.8b hardening, D1-38: every gate built from attacks alone):
the normal files the reader must still read the same, then the bounds."""
from __future__ import annotations

import asyncio
import io
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import given, settings, strategies as st

from agents.errors import IngestionError
from connectors.csv_connector import MAX_UPLOAD_MB, _first_lines, _read_bytes

ROOT = Path(__file__).resolve().parents[1]


# ── the must-read corpus: normal files, each read as before ────────────────────────────────────

def _old_way(content: bytes, encoding: str, **kw) -> pd.DataFrame:
    """The parse before 5.8c: the decoded text through io.StringIO (a stand-in kept only to prove
    the bytes path reads the same)."""
    return pd.read_csv(io.StringIO(content.decode(encoding)), index_col=False, low_memory=False, **kw)


@pytest.mark.parametrize(("name", "content", "encoding"), [
    ("utf-8 with a BOM", "﻿name,city,amount\nAnn,Köln,1.5\nBo,Zürich,2\n".encode(), "utf-8-sig"),
    ("UTF-16 with a BOM", "name,city,amount\nAnn,Köln,1.5\nBo,Zürich,2\n".encode("utf-16"), "utf-16"),
    ("cp1252 (Windows export)", "name,city,amount\nAnn,Café,1.5\nBo,Señor,2\n".encode("cp1252"),
     "cp1252"),
    ("a long quoted cell", b'id,note\n1,"' + b"x, y\n" * 400_000 + b'"\n2,short\n', "utf-8"),
    ("\\r line ends (old Mac)", b"a,b\r1,2\r3,4\r", "utf-8"),
])
def test_a_normal_file_reads_as_the_text_path_read_it(name, content, encoding):
    df, info = _read_bytes(content, ".csv")
    old = _old_way(content, encoding)
    assert list(df.columns) == list(old.columns), name
    assert len(df) == len(old), name
    pd.testing.assert_frame_equal(df.reset_index(drop=True), _read_bytes_frame_of(old), check_dtype=False)


def _read_bytes_frame_of(old: pd.DataFrame) -> pd.DataFrame:
    from connectors.base import normalize_frame
    return normalize_frame(old).reset_index(drop=True)


def test_a_semicolon_file_with_decimal_commas_reads_its_numbers():
    df, info = _read_bytes("name;amount;qty\nAnn;1.249,00;3\nBo;12,50;4\nCy;7,25;1\n".encode(), ".csv")
    assert info["delimiter"] == ";" and info["decimal"] == ","
    assert df["amount"].tolist() == [1249.0, 12.5, 7.25] and df["qty"].tolist() == [3, 4, 1]


@pytest.mark.parametrize(("content", "suffix"), [
    (b'[{"id": 1, "region": "North", "amount": 2.76}, {"id": 2, "region": "South", "amount": 3.1}]',
     ".json"),
    (b'\xef\xbb\xbf[{"id": 1, "region": "North", "amount": 2.76}, '
     b'{"id": 2, "region": "South", "amount": 3.1}]', ".json"),
    (b'{"id": 1, "region": "North", "amount": 2.76}\n{"id": 2, "region": "South", "amount": 3.1}\n',
     ".jsonl"),
    (b'{"id": 1, "region": "North", "amount": 2.76}\r\n\r\n'
     b'{"id": 2, "region": "South", "amount": 3.1}', ".json"),
])
def test_json_records_read(content, suffix):
    """Normal files first (D1-38): an array of objects (a BOM too), JSON Lines (\\r\\n, a blank)."""
    df, _ = _read_bytes(content, suffix)
    assert df.to_dict("list") == {"id": [1, 2], "region": ["North", "South"], "amount": [2.76, 3.1]}


def test_one_json_object_is_one_record():
    df, _ = _read_bytes(b'{"id": 1, "holder": {"name": "Ann"}}', ".jsonl")
    assert df.to_dict("list") == {"id": [1], "holder_name": ["Ann"]}


@pytest.mark.parametrize("content", [
    b"[[0, 1, 2], [3, 4, 5]]",              # arrays of arrays
    b'[{"a": 1}, 2, "x"]',                  # a record and two scalars
    b"[]",
    '[{"a": "é"}]'.encode("latin-1"),       # not UTF-8: JSON's own encoding
    b"[" + b'{"a":' * 5000 + b"1" + b"}" * 5000 + b"]",   # past the parser's depth: was a 500
])
def test_json_that_isnt_records_is_refused_in_words(content):
    """An allow list (5.8c review 3): only the shape counted is read."""
    with pytest.raises(IngestionError) as exc:
        _read_bytes(content, ".json")
    assert "list of records" in exc.value.user_message


def test_parquet_with_every_logical_type_reads():
    import datetime as dt
    import decimal
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = pa.table({
        "i8": pa.array([1, -2], pa.int8()), "u32": pa.array([1, 4_000_000_000], pa.uint32()),
        "i64": pa.array([2**60, None], pa.int64()), "f32": pa.array([0.5, 1.25], pa.float32()),
        "b": pa.array([True, None]), "s": pa.array(["a", None]),
        "cat": pa.array(["x", "y"]).dictionary_encode(),
        "d": pa.array([dt.date(2024, 3, 1), dt.date(2024, 3, 2)], pa.date32()),
        "ts": pa.array([dt.datetime(2024, 3, 1, 9), None], pa.timestamp("ms")),
        "tsz": pa.array([dt.datetime(2024, 3, 1, 9, tzinfo=dt.timezone.utc)] * 2,
                        pa.timestamp("us", tz="UTC")),
        "dec": pa.array([decimal.Decimal("12.34"), decimal.Decimal("-0.01")], pa.decimal128(10, 2)),
    })
    buf = io.BytesIO()
    pq.write_table(table, buf)
    df, _ = _read_bytes(buf.getvalue(), ".parquet")
    assert len(df) == 2 and list(df.columns) == table.column_names
    assert df["i64"].iloc[0] == 2**60 and df["u32"].iloc[1] == 4_000_000_000
    assert [float(v) for v in df["dec"]] == [12.34, -0.01]
    assert df["d"].notna().all() and df["tsz"].notna().all()


def test_parquet_list_and_struct_columns_read_as_json_text():
    """As the JSON reader writes a list (5.8c: a parquet list column crashed normalize_frame)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    buf = io.BytesIO()
    pq.write_table(pa.table({"id": [1, 2], "tags": [["a", "b"], []],
                             "addr": [{"city": "Oslo", "zip": 150}, None]}), buf)
    df, _ = _read_bytes(buf.getvalue(), ".parquet")
    assert df["tags"].tolist() == ['["a", "b"]', "[]"]
    assert df["addr"].iloc[0] == '{"city": "Oslo", "zip": 150}' and pd.isna(df["addr"].iloc[1])


@settings(max_examples=300, deadline=None)
@given(st.lists(st.text(st.sampled_from("ab,\"é"), max_size=6), max_size=40),
       st.lists(st.sampled_from(["\n", "\r\n", "\r", "\x1c", " ", "\x0b"]), min_size=40,
                max_size=40), st.integers(0, 50))
def test_the_first_lines_are_splitlines_first_lines(cells, ends, n):
    text = "".join(c + e for c, e in zip(cells, ends))
    assert _first_lines(text, n) == text.splitlines()[:n]


@pytest.mark.parametrize("cut", [2**16 - 1, 2**16, 2**16 + 1, 2**18 - 1, 2**18])
def test_the_first_lines_hold_across_the_head_cut(cut):
    """The head grows in steps of 4: a \\r\\n split by the cut, or a line ending on it."""
    text = "x" * (cut - 1) + "\r\n" + "y\n" * 300
    assert _first_lines(text, 200) == text.splitlines()[:200]
    assert _first_lines("z" * cut + "\n", 5) == ["z" * cut]


# ── the bounds ─────────────────────────────────────────────────────────────────────────────────

def test_the_cap_is_the_measured_one_everywhere():
    """One constant: the backend, the frontend's label and link copy, the README source list."""
    assert MAX_UPLOAD_MB == 100
    form = ROOT / "frontend/src/components/ConnectorSetup.tsx"
    if not form.exists():   # mutmut's copy holds the Python sources only
        pytest.skip("no frontend in this copy")
    ui = form.read_text()
    labels = re.findall(r"max (\d+) MB", ui)
    assert labels and set(labels) == {str(MAX_UPLOAD_MB)}


def _in_a_child(body: str) -> list[str]:
    from tests.conftest import PEAK_MB
    # faulthandler: a C++ abort prints the Python stacks (CI 5.8c: Linux aborted after "refused"
    # printed, 1 of 2 runs; not reproduced in 160 local Linux runs)
    out = subprocess.run([sys.executable, "-X", "faulthandler", "-c", PEAK_MB + body],
                         capture_output=True, text=True,
                         timeout=300, cwd=str(ROOT))
    # stdout too: a crash after the read printed is an exit fault, not the reader's. The whole
    # stderr is printed (pytest shows it for a failure): faulthandler's thread stacks come before
    # its module list, and a tail slice kept only the list (CI 46479874022)
    if out.returncode:
        print(out.stdout, out.stderr, sep="\n")
    assert out.returncode == 0, (out.returncode, out.stdout[-500:], out.stderr[-2000:])
    print(out.stdout)
    return out.stdout.split()


def test_a_long_narrow_file_at_the_cap_reads_in_bounds_measured_as_the_process():
    """P58-36: the peak is the child's own. 5.8c measured (macOS): 1.28 GB, 5.3 s at 100 MB."""
    took, peak, rows = _in_a_child("""
import datetime, random, time
from connectors.csv_connector import MAX_UPLOAD_MB, _read_bytes
random.seed(1)
d0, stores, lines = datetime.date(2023, 1, 1), [f"Store {i}" for i in range(40)], []
n, size = 0, 0
while size < MAX_UPLOAD_MB * 2**20 - 200:
    n += 1
    line = (f"{n},{d0 + datetime.timedelta(days=n % 900)},{random.choice(stores)},SKU-{n % 3000:05d},"
            f"{n % 9 + 1},{n % 99999 / 100},C{n % 200000:07d},{'completed' if n % 17 else 'cancelled'}\\n")
    lines.append(line)
    size += len(line)
content = ("order_id,order_date,store,sku,quantity,unit_price,customer_id,status\\n"
           + "".join(lines[:-1])).encode()
del lines
started = time.process_time()
df, _ = _read_bytes(content, ".csv")
print(round(time.process_time() - started, 1), round(peak_mb()), len(df))
""")
    # memory is the gate (1.28 GB measured); time is the child's CPU (u1: wall time read 6.5 s
    # against a 5 s bound under suite load): the bound catches an O(n²) parse, never a busy machine
    assert float(took) < 30 and float(peak) < 1500 and int(rows) > 1_500_000


_HIGH_CARDINALITY = {   # ordinary files of mostly distinct text, at the cap (plan debate, r2a)
    # pandas' C tokenizer segfaulted on it under a 1.5 GiB data limit (1,265 MB resident)
    "csv 16 short code columns": ('.csv', lambda: ",".join(f"c{j}" for j in range(16)).encode()
                                  + b"\n" + b"".join((",".join(f"x{(i * 16 + j) % 0xFFFFF:05x}" for j in
                                                     range(16)) + "\n").encode()
                                                    for i in range(889_000))),
    # MemoryError at 1.75 GiB, read at 1.85 (1,500 MB resident)
    "jsonl 8 distinct values": ('.jsonl', lambda: b"".join(
        ('{' + ",".join(f'"k{j}":"v{i * 8 + j:09d}"' for j in range(8)) + "}\n").encode()
        for i in range(660_000))),
    "tsv 8 distinct 10-character columns": ('.tsv', lambda: b"".join(
        ("\t".join(f"{i * 8 + j:010d}" for j in range(8)) + "\n").encode()
        for i in range(1_150_000))),
    # r2a review: passed the upload's shape-only check, then every run refused it ("needs more
    # memory": pickle.dumps grew a second copy of the 20.8 M-cell frame in the child)
    "csv 8 columns of 4-character codes": ('.csv', lambda: ",".join(f"c{j}" for j in range(8))
                                           .encode() + b"\n" + b"".join(
        (",".join(f"{(i * 8 + j) % 1_679_616:04x}"[-4:] for j in range(8)) + "\n").encode()
        for i in range(2_600_000))),
}


@pytest.mark.skipif(sys.platform != "linux",
                    reason="macOS enforces no RLIMIT_DATA or RLIMIT_CPU (Darwin 25, measured)")
@pytest.mark.xdist_group("at_cap")
@pytest.mark.parametrize("shape", list(_HIGH_CARDINALITY))
def test_an_ordinary_file_of_distinct_values_at_the_cap_reads_inside_the_readers_limits(shape):
    """The limit is set by ordinary files, not attacks: these needed up to ~1.8 GiB of data, so
    the reader's child has 2.5 GiB (r2a's plan debate measured 1.5 and 2.0 too thin)."""
    from connectors.csv_connector import MAX_UPLOAD_MB, read_untrusted
    suffix, build = _HIGH_CARDINALITY[shape]
    content = build()
    assert 80 * 2**20 < len(content) < MAX_UPLOAD_MB * 2**20
    df, _ = asyncio.run(read_untrusted(content, suffix))   # the frame, as every run reads it
    assert len(df) > 500_000


@pytest.mark.skipif(sys.platform != "linux",
                    reason="macOS enforces no RLIMIT_DATA or RLIMIT_CPU (Darwin 25, measured)")
@pytest.mark.xdist_group("at_cap")
def test_the_measured_limit_was_in_force_an_ordinary_file_is_refused_under_it(monkeypatch):
    """P58-78: a table said every ordinary file read under 1.25 GiB, measured with no limit applied
    (zsh left the limit argument empty). The plan debate measured this JSONL refused at 1.75 GiB;
    the test reads it at 1.5, so a limit that isn't applied reads it and the test fails."""
    from connectors import csv_connector as cc
    monkeypatch.setattr(cc, "_READ_DATA", int(1.5 * 2**30))
    with pytest.raises(IngestionError) as e:
        asyncio.run(cc.read_untrusted(_HIGH_CARDINALITY["jsonl 8 distinct values"][1](), ".jsonl"))
    assert e.value.detail == "read memory"


def test_a_workbook_at_its_cell_bound_reads_inside_the_readers_limits(tmp_path, monkeypatch):
    """6c-fixes-1a: 2 M cells measured 8.0 s / 277 MB (numbers) on Linux, 16.6 s / 505 MB with
    2 M distinct strings. R14: this test's own 20 s bound failed under suite load (20.2 s CPU; 8 s
    alone): a test's time bound needs headroom over the product's. The product's bound is the
    reader's child (`_READ_CPU`, 2.5 GiB on Linux), so the read must finish inside it; the 20 s
    figure is measured, load-free, in the baseline table.
    Part 2-tools: the 12-19 nightly refused this read ("read time"), which left no number. The
    child's limits are raised here only so a slow read still finishes and says its CPU (the
    child measures it, `cpu_s`); the assertion is the product's own bound. The warning is the
    measurement, read from CI's log (docs/proof/2-tools/read_cpu.txt)."""
    import warnings

    from connectors import csv_connector
    from connectors.csv_connector import read_untrusted
    bound = csv_connector._READ_CPU
    monkeypatch.setattr(csv_connector, "_READ_CPU", bound * 10)
    monkeypatch.setattr(csv_connector, "_READ_WALL", csv_connector._READ_WALL * 10)
    seen = []

    def spy(exitcode, payload, *rest, **kw):
        seen.append(payload)
        return real(exitcode, payload, *rest, **kw)
    real = csv_connector._outcome
    monkeypatch.setattr(csv_connector, "_outcome", spy)
    path = tmp_path / "bound.xlsx"
    _in_a_child(f"""
from openpyxl import Workbook
from connectors.csv_connector import _MAX_XLSX_CELLS
wb = Workbook(write_only=True)
ws = wb.create_sheet("Data")
ws.append([f"c{{j}}" for j in range(16)])
for i in range(_MAX_XLSX_CELLS // 16 - 1):
    ws.append([i * 16 + j + 0.5 for j in range(16)])
wb.save({str(path)!r})
""")
    df, _ = asyncio.run(read_untrusted(path.read_bytes(), ".xlsx"))
    assert df.shape == (2_000_000 // 16 - 1, 16)
    cpu = seen[-1][4]
    warnings.warn(f"reader child CPU {cpu:.1f} s for the cell-bound workbook (bound {bound} s)",
                  stacklevel=1)
    assert cpu <= bound, f"the read took {cpu:.1f} s of CPU, past the reader's {bound} s"


_DENSE = {   # each under the byte cap, each past what a read may build: (suffix, build, detail)
    # Each counter's ordinary-but-too-big file is here, refused in its own detail before the
    # reader's limits (r2b, Q3: a counter that can't be is deleted; the details are distinct, so
    # a row can't pass on another counter's refusal)
    # a 100 MB CSV of single digits is 52M cells and peaked at 2.49 GB (5.8c measured)
    "csv": ('.csv', 'b"a,b,c,d,e,f,g,h,i,j\\n" + b"0,1,2,3,4,5,6,7,8,9\\n" * 2_600_001',
            "too many cells (csv)"),
    # r2b: a survey export, a column a question
    "csv survey of 10,001 questions": ('.csv', '(",".join(f"q{j}" for j in range(10_001)) + "\\n" '
                                       '+ "".join(",".join(str((i + j) % 5 + 1) for j in '
                                       'range(10_001)) + "\\n" for i in range(50))).encode()',
                                       "too many columns (csv header)"),
    # r2b: a report's title lines over a wide table: the layout takes the title's one column
    "csv report title over 10,001 columns": ('.csv', 'b"Sales report\\nGenerated 2026-11-20\\n" + '
                                             'b"a," * 10_001 + b"\\n" + b"1," * 10_001 + b"\\n"',
                                             "too many columns (one-column head)"),
    # rows wider than their header: pandas builds every field, then drops the extras (security
    # review of WP1: lines × header width missed it)
    "csv wider rows": ('.csv', 'b"a,b\\n" + b"1,2\\n" * 300 + (b"0," * 9_000 + b"0\\n") * 3_000',
                       "too many cells (csv)"),
    # JSON builds a dict a record: a 28 MB file of 4M cells peaked at 678 MB (5.8c measured)
    "json": ('.json', 'b"[" + b\'{"a":0,"b":1},\' * 4_100_000 + b\'{"a":0}]\'',
             "too many cells (json values)"),
    "parquet": ('.parquet', '_pq({"a": pa.array([0] * 26_000_001, pa.int8())})',
                "too many cells (parquet)"),
    # a list column: few rows and one column, millions of values (security review of WP1)
    "parquet nested": ('.parquet', '_pq({"a": pa.array([list(range(1_000_000))] * 26)})',
                       "too many cells (parquet)"),
    # r2b: embeddings, 10 k rows × 384 floats (3.84 M values under a list)
    "parquet embeddings": ('.parquet', '_pq({"e": pa.array([[float(j) for j in range(384)]] * '
                           '10_000, pa.list_(pa.float32()))})', "too many cells (parquet nested)"),
    # long strings: few cells, gigabytes once unpacked (repeated text compresses to nothing)
    "parquet long strings": ('.parquet', '_pq({"a": pa.array(["x" * 10_000_000] * 60)})',
                             "parquet too large (decoded)"),
    # the same stored plainly and compressed: decoded before any measure of it (security
    # review 2 of WP1): the footer's declared unpacked size is read first
    "parquet plain long strings": ('.parquet', '_pq({"a": pa.array(["x" * 10_000_000] * 60)}, '
                                   'use_dictionary=False, compression="zstd")',
                                   "parquet too large (footer)"),
    # values under a list: each a Python object once read (security review 2)
    "parquet nested values": ('.parquet', '_pq({"a": pa.array([list(range(500_000))] * 6)})',
                              "too many cells (parquet nested)"),
    # sparse JSON: each record its own key, a frame of records × keys (security review 2)
    "json sparse keys": ('.json', '("[" + ",".join(f\'{{"k{i}":0}}\' for i in range(20_000)) '
                         '+ "]").encode()', "too many columns (json paths)"),
    # nested children sharing names: bare keys count 200, the flattened columns are 10,000+
    # (security review 4: p_i_k_j paths, not k_j names)
    "json nested shared keys":('.json', '("[" + ",".join("{" + ",".join(f\'"p{i}":{{\' + '
                                '",".join(f\'"k{j}":0\' for j in range(100)) + "}" '
                                'for i in range(101)) + "}" for _ in range(300)) + "]").encode()',
                               "too many columns (json paths)"),
    # (r2b: security review 5's long keys nested deep read now: 12 MB built one column named
    # 12 M characters, 551 MB, 1.3 s, as a CSV header of that length reads; _MAX_PATH deleted,
    # the reader's child bounds the paths' memory)
    # 6c-fixes-1a (P58-39 recurrence): what each parser builds, not a proxy of it
    # a record's own dict: `{}` lines have no `:` or `,` (29 MB peaked at 1.84 GB, U6)
    "json empty records": ('.jsonl', 'b"{}\\n" * 10_000_000', "too many cells (json lines)"),
    "json one-key records": ('.jsonl', 'b\'{"a":1}\\n\' * 7_900_000',   # 2.6 GB (U6)
                             "too many cells (json lines)"),
    "jsonl scalars": ('.jsonl', 'b\'{"a":1}\\n\' + b"100000\\n" * 4_700_000',   # debate
                      "json shape"),
    # 100 lines of 1 M fields: the layout sample built them all, 4 times (3.6 GB, U4)
    "csv long lines": ('.csv', '(b"x," * 475_000 + b"x\\n") * 100', "too many columns (csv header)"),
    # xlsx (U3): rows filled between two, a cell in the last column. U1/U2's names, merged ranges,
    # unknown elements, formats and shared strings are bounded by the reader's child, not counted
    # (r2a): tests/test_parser_bounds.py::test_what_openpyxl_builds_besides_the_rows_is_bounded_*
    "xlsx row gap": ('.xlsx', 'X([("D", S(\'<row r="1">\' + "".join(f\'<c r="{C(j)}1"><v>1</v></c>\' '
                     'for j in range(1, 1001)) + \'</row><row r="1048576"><c r="A1048576"><v>1</v>'
                     '</c></row>\'), "visible")])', "too many cells (xlsx)"),
    "xlsx last column": ('.xlsx', 'X([("D", S("".join(f\'<row r="{i}"><c r="A{i}"><v>1</v></c><c '
                         'r="XFD{i}"><v>1</v></c></row>\' for i in range(1, 2001))), "visible")])',
                         "too many columns (xlsx)"),
    # r2b: an ordinary sheet a column a question, as the CSV survey above
    "xlsx survey of 10,001 questions": ('.xlsx', 'X([("D", S(T(20, 10_001)), "visible")])',
                                        "too many columns (xlsx)"),
}


@pytest.mark.parametrize("shape", list(_DENSE))
def test_a_file_past_the_cell_bound_is_refused_before_it_is_parsed(shape, tmp_path):
    """The bytes cap alone doesn't bound a read; the declared or counted cells (and a parquet
    file's unpacked size) do, before the parse. Built in one child, read in a fresh one: the
    reader's peak is its own, never the build's."""
    suffix, build, detail = _DENSE[shape]
    path = tmp_path / f"dense{suffix}"
    _in_a_child(f"""
import io
import pyarrow as pa, pyarrow.parquet as pq
from tests.test_parser_bounds import _col as C, _sheet as S, _table as T, xlsx as X
def _pq(cols, **kw):
    buf = io.BytesIO()
    pq.write_table(pa.table(cols), buf, **kw)
    return buf.getvalue()
open({str(path)!r}, "wb").write({build})
""")
    took, peak, *said = _in_a_child(f"""
import time
from agents.errors import IngestionError
from connectors.csv_connector import _read_bytes
content = open({str(path)!r}, "rb").read()
started = time.process_time()
try:
    _read_bytes(content, {suffix!r})
    said = "read"
except IngestionError as e:
    said = e.detail   # its counter's own detail
print(round(time.process_time() - started, 1), round(peak_mb()), said)
""")
    # a parse of any of these: 1 GB+; the file and the imports alone ~250 MB.
    # time: the child's CPU (u1), so load can't flake it; the bound catches a parse
    assert " ".join(said) == detail and float(took) < 5 and float(peak) < 500


def test_a_file_just_under_the_cell_bound_reads():
    df, _ = _read_bytes(b"a,b\n" + b"1,2\n" * 1000, ".csv")
    assert len(df) == 1000


# ── parquet reads stay on the caller's thread ──────────────────────────────────────────────────

def test_a_parquet_read_starts_no_arrow_thread():
    """CI 5.8c aborted the long-strings child after it printed "refused": an Arrow pool thread
    left holding the read's Python bytes takes the GIL as the interpreter exits, and Python 3.11
    ends it with pthread_exit, which aborts through C++ (CPython gh-87135). Racy at exit, so the
    check is its cause: no Arrow thread exists after the reads (the old read left 3 on Linux,
    4 on macOS)."""
    before, after, rows = _in_a_child("""
import io, os, subprocess
import pyarrow as pa, pyarrow.parquet as pq
from connectors.csv_connector import _read_bytes
from memory.session_data import read_frame
def threads():   # Linux: /proc; macOS: ps -M lists one line a thread
    if os.path.isdir("/proc/self/task"):
        return len(os.listdir("/proc/self/task"))
    ps = subprocess.run(["ps", "-M", "-p", str(os.getpid())], capture_output=True, text=True)
    return len(ps.stdout.splitlines()) - 1
buf = io.BytesIO()   # text (its dictionary measured), numbers, a list column (read per column)
pq.write_table(pa.table({"t": ["x", "y"] * 500, "n": list(range(1000)),
                         "l": [[1, 2]] * 1000}), buf)
content = buf.getvalue()
before = threads()
df, _ = _read_bytes(content, ".parquet")
frame = read_frame(content)
print(before, threads(), len(df) + len(frame))
""")
    assert after == before and rows == "2000"


_PARQUET_READS = re.compile(r"\b(read_parquet|ParquetFile|read_table)\(")


def test_parquet_bytes_are_read_through_one_place():
    """One rule by meaning: memory/session_data.py's reads are the only ones (an allow list);
    the dashboard reads a file path, memory Arrow owns."""
    allowed = {"memory/session_data.py", "api/routes/dashboard.py"}
    dirs = ["agents", "api", "connectors", "orchestrator", "memory", "llm", "worker", "sandbox",
            "evals", "deterministic"]
    files = [p for d in dirs for p in (ROOT / d).rglob("*.py")] + list(ROOT.glob("*.py"))
    found = {str(p.relative_to(ROOT)) for p in files if _PARQUET_READS.search(p.read_text())}
    assert found <= allowed, found - allowed


# ── the route: a body past the cap is refused before it is stored ─────────────────────────────

@pytest.fixture
async def client():
    from api.rate_limit import limiter
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _client
    limiter.reset()
    async with _client(in_memory_deps()) as c:
        yield c


async def test_a_body_declared_past_the_cap_is_refused_unread(client):
    r = await client.post("/connectors/upload", content=b"x" * 10,
                          headers={"content-length": str((MAX_UPLOAD_MB + 2) * 2**20),
                                   "content-type": "multipart/form-data; boundary=b"})
    assert r.status_code == 413 and f"max {MAX_UPLOAD_MB} MB" in r.json()["detail"]


async def test_a_streamed_body_past_the_cap_is_refused(client, monkeypatch):
    """No Content-Length (chunked): counted as it arrives, never spooled whole."""
    monkeypatch.setattr("api.middleware.MAX_BODY", 4096)
    async def chunks():   # a well-formed part whose file runs past the limit
        yield (b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n'
               b"Content-Type: text/csv\r\n\r\n")
        for _ in range(10):
            yield b"x" * 1000
    r = await client.post("/connectors/upload", content=chunks(),
                          headers={"content-type": "multipart/form-data; boundary=b"})
    assert r.status_code == 413


async def test_a_file_at_the_cap_is_accepted_and_one_past_it_refused(client, monkeypatch):
    monkeypatch.setattr("api.routes.connectors.MAX_UPLOAD_MB", 1)
    head = b"order_id,amount\n"
    row = b"1,2.5\n"
    at_cap = head + row * ((2**20 - len(head)) // len(row))
    ok = await client.post("/connectors/upload", files={"file": ("a.csv", at_cap, "text/csv")})
    over = await client.post("/connectors/upload",
                             files={"file": ("b.csv", at_cap + row * 2, "text/csv")})
    assert ok.status_code == 200, ok.text
    assert over.status_code == 413 and "max 1 MB" in over.json()["detail"]


def test_refusals_say_the_cap_in_words():
    with pytest.raises(IngestionError) as exc:
        _read_bytes(b"a,b,c,d,e,f,g,h,i,j\n" + b"0,1,2,3,4,5,6,7,8,9\n" * 2_600_001, ".csv")
    assert "25 million cells" in exc.value.user_message
