"""The file reader's bounds (5.8c), each at its edge and each refusal by what it says: the mutation
gate found them tested only as "it refuses" (a refusal said in the wrong words, or one bound off by
one, passed). Through `_read_bytes`, the one reader for uploads, links and imports."""
from __future__ import annotations

import io
import json
import threading

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from agents.errors import IngestionError
from connectors import csv_connector as cc
from connectors.csv_connector import _first_lines, _read_bytes


def _refused(content: bytes, suffix: str) -> IngestionError:
    with pytest.raises(IngestionError) as e:
        _read_bytes(content, suffix)
    return e.value


def _json(obj) -> bytes:
    return json.dumps(obj).encode()


# ── JSON: an allow list of record shapes, counted while read ──────────────────────────────────

def test_a_nested_object_counts_a_column_per_path(monkeypatch):
    """{"a": {"x", "y"}} counts a_x and a_y (never a bare "a"), beside the inner names x and y
    (the count is a bound above the columns): 4. Two records shaped differently count every path
    of both, never the first one's again: x a_x y z b_y b_z, 6."""
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 4)
    _read_bytes(_json([{"a": {"x": 1, "y": 2}}]), ".json")   # at the bound
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 3)
    e = _refused(_json([{"a": {"x": 1, "y": 2}}]), ".json")
    assert str(e) == "ingestion: too many columns (json paths)"
    assert e.user_message == cc._TOO_MANY_COLUMNS
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 5)
    _refused(_json([{"a": {"x": 1}}, {"b": {"y": 1, "z": 2}}]), ".json")
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 1)
    _refused(_json([{"a": 1, "b": 2}]), ".json")   # two top-level names


def test_a_long_column_name_reads_as_a_csv_header_of_its_length_does():
    """r2b (Q3): no ordinary JSON has a 1,024-character name, so _MAX_PATH was deleted; a nested
    one reads as one column, its path joined, as a CSV header of that length reads."""
    key = "k" * 3_000
    df = _read_bytes(_json([{"a": {key: 1}}]), ".json")[0]
    assert list(df.columns) == [f"a_{key}"]
    assert list(_read_bytes(f"{key},b\n1,2\n".encode(), ".csv")[0].columns) == [key, "b"]


def test_the_cells_are_counted_before_and_after_the_parse(monkeypatch):
    """While: each object's keys and itself (bounded_json); after: records × (paths + 1), a
    record's own dict a cell (U6). No separator count before (R13: it counted text inside
    strings; the reader's child bounds what no hook sees)."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 2)
    _read_bytes(_json([{"a": 1}]), ".json")             # 1 key + its dict = 2: at the bound
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 1)
    e = _refused(_json([{"a": 1}]), ".json")            # objects count as they are built
    assert (str(e), e.user_message) == ("ingestion: too many cells (json values)",
                                        cc._TOO_MANY_JSON_CELLS)
    e = _refused(b"[1, 2]", ".json")                    # values that aren't records: the shape
    assert str(e) == "ingestion: json shape"
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 12)      # 4 records × (2 paths + 1): at the bound
    _read_bytes(_json([{"a": 1}, {"b": 1}, {"a": 2}, {"b": 2}]), ".json")
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 17)      # 7 values and 12 built pass; the
    e = _refused(_json([{"a": n} for n in range(5)] + [{"b": 1}]), ".json")   # frame: 6 × 3 > 17
    assert (str(e), e.user_message) == ("ingestion: too many cells (json records)",
                                        cc._TOO_MANY_JSON_CELLS)


@pytest.mark.parametrize("content, detail", [
    (b'"text"', "json shape"),          # JSON, not records
    (b"[1, 2]", "json shape"),          # an array of values
    (b"[]", "json shape"),              # no records
    (b"{not json", "json"),             # not JSON at all
])
def test_anything_but_records_is_said_as_not_records(content, detail):
    e = _refused(content, ".json")
    assert (str(e), e.user_message) == (f"ingestion: {detail}", cc._NOT_RECORDS)


@pytest.mark.parametrize("content, suffix, bound", [
    # 6 built (3 objects, 3 keys); the frame: 1 record × (paths c, b_c, a_b_c + 1) = 4
    (b'[{"a": {"b": {"c": 1}}}]', ".json", 5),
    # 4 built a line, 8 in all; the frame: 2 × (b, a_b + 1) = 6. The whole-text try builds line 1
    # only (4 ≤ 7), so only the line reader's own bound refuses
    (b'{"a": {"b": 1}}\n{"a": {"b": 2}}\n', ".jsonl", 7),
])
def test_objects_built_past_the_bound_are_refused_though_the_frame_would_fit(monkeypatch, content,
                                                                            suffix, bound):
    """r2a mutation: the after-parse count hid the while-parse bound (each object's keys and
    itself, counted as built): each decoder must get the bound, in both layouts."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", bound)
    assert str(_refused(content, suffix)) == "ingestion: too many cells (json values)"


@pytest.mark.parametrize("content, detail, words", [
    # 4 lines past a bound of 3: refused before any decode, in the bound's own words
    (b"1\n1\n1\n1\n", "too many cells (json lines)", cc._TOO_MANY_JSON_CELLS),
    (b"1\n1\n1\n", "json shape", cc._NOT_RECORDS),   # 3 at the bound: decoded, said by their shape
])
def test_json_lines_past_the_bound_are_refused_by_their_count(monkeypatch, content, detail, words):
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 3)
    e = _refused(content, ".jsonl")
    assert (str(e), e.user_message) == (f"ingestion: {detail}", words)


def test_json_lines_after_a_blank_first_line_read():
    assert _read_bytes(b'\n{"a": 1}\n{"a": 2}\n', ".jsonl")[0]["a"].tolist() == [1, 2]


def test_a_json_line_that_isnt_a_record_is_said_as_not_records():
    e = _refused(b'{"a": 1}\n2\n', ".jsonl")
    assert (str(e), e.user_message) == ("ingestion: json shape", cc._NOT_RECORDS)


# ── parquet: its decoded size measured from the footer and the dictionaries ────────────────────

def _parquet(table: pa.Table) -> bytes:
    out = io.BytesIO()
    pq.write_table(table, out)
    return out.getvalue()


def _unpacked(monkeypatch, limit: int, table: pa.Table):
    monkeypatch.setattr(cc, "_MAX_PARQUET_UNPACKED", limit)
    return _read_bytes(_parquet(table), ".parquet")


def test_text_is_measured_by_its_values_and_every_other_column_by_its_bytes(monkeypatch):
    """1,000 values of 10 characters are 10,000 bytes of text (no offsets: read as a dictionary);
    an int64 column of 1,000 is 8,000. Each text type alike: string, binary and their large forms."""
    for t in (pa.string(), pa.binary(), pa.large_string(), pa.large_binary()):
        text = pa.table({"t": pa.array([b"x" * 10 if "binary" in str(t) else "x" * 10] * 1000, t)})
        _unpacked(monkeypatch, 10_000, text)               # at the bound
        e = pytest.raises(IngestionError, _unpacked, monkeypatch, 9_999, text).value
        assert (str(e), e.user_message) == ("ingestion: parquet too large (decoded)",
                                            cc._PARQUET_TOO_LARGE)
    # repeated ints: a small footer (dictionary pages), 8 bytes a row once read
    both = pa.table({"t": ["x" * 10] * 1000, "n": pa.array([7] * 1000, pa.int64())})
    n = pq.read_table(io.BytesIO(_parquet(both))).column("n").nbytes
    _unpacked(monkeypatch, 10_000 + n, both)
    with pytest.raises(IngestionError, match="parquet too large"):
        _unpacked(monkeypatch, 10_000 + n - 1, both)


def test_a_text_column_of_nulls_unpacks_to_nothing(monkeypatch):
    table = pa.table({"n": pa.array([7] * 1000, pa.int64()), "t": pa.array([None] * 1000, pa.string())})
    _unpacked(monkeypatch, pq.read_table(io.BytesIO(_parquet(table))).column("n").nbytes, table)


def test_a_list_of_dates_reads_as_json_text():
    import datetime as dt
    df = _read_bytes(_parquet(pa.table({"d": [[dt.date(2024, 1, 1)], None]})), ".parquet")[0]
    assert df["d"].iloc[0] == '["2024-01-01"]' and df["d"].isna().iloc[1]


def test_a_corrupt_parquet_file_is_said_as_no_table():
    e = _refused(b"PAR1 not a parquet file PAR1", ".parquet")   # its footer unreadable
    assert e.user_message == cc._NOT_A_TABLE and str(e).startswith("ingestion: parquet: ")
    assert "NoneType" not in str(e)   # the error's own type named, never None's
    good = _parquet(pa.table({"n": list(range(1000))}))           # its footer good, its data not
    bad = good[:4] + bytes(b ^ 0xFF for b in good[4:200]) + good[200:]
    e = _refused(bad, ".parquet")
    assert e.user_message == cc._NOT_A_TABLE and str(e).startswith("ingestion: parquet: ")
    assert "NoneType" not in str(e)


def test_a_parquet_files_cells_are_counted_from_its_footer(monkeypatch):
    """4 rows × 3 columns, nulls counted: 12 values, before any page is read."""
    raw = _parquet(pa.table({"a": [1, None, 3, 4], "b": ["x", "y", None, "z"], "c": [1.0] * 4}))
    monkeypatch.setattr(cc, "_MAX_CELLS", 12)
    _read_bytes(raw, ".parquet")
    monkeypatch.setattr(cc, "_MAX_CELLS", 11)
    e = _refused(raw, ".parquet")
    assert (str(e), e.user_message) == ("ingestion: too many cells (parquet)", cc._TOO_MANY_CELLS)


def test_values_inside_a_list_column_have_their_own_bound(monkeypatch):
    """3 values inside the list column, 2 beside it: only the 3 count against the nested bound."""
    raw = _parquet(pa.table({"l": [[1, 2], [3]], "n": [1, 2]}))
    monkeypatch.setattr(cc, "_MAX_NESTED_VALUES", 3)
    _read_bytes(raw, ".parquet")
    monkeypatch.setattr(cc, "_MAX_NESTED_VALUES", 2)
    e = _refused(raw, ".parquet")
    assert (str(e), e.user_message) == ("ingestion: too many cells (parquet nested)",
                                        cc._TOO_MANY_CELLS)


def test_the_footers_unpacked_size_is_read_before_any_page(monkeypatch):
    """The footer's total (pages, headers and levels) is above the 8,000 bytes 1,000 int64s read
    to, so at the footer's total the file reads, and one under it the footer refuses it."""
    raw = _parquet(pa.table({"n": list(range(1000))}))
    meta = pq.ParquetFile(io.BytesIO(raw)).metadata
    footer = sum(meta.row_group(i).column(j).total_uncompressed_size
                 for i in range(meta.num_row_groups) for j in range(meta.num_columns))
    assert footer > 8_000
    monkeypatch.setattr(cc, "_MAX_PARQUET_UNPACKED", footer)
    _read_bytes(raw, ".parquet")
    monkeypatch.setattr(cc, "_MAX_PARQUET_UNPACKED", footer - 1)
    e = _refused(raw, ".parquet")
    assert (str(e), e.user_message) == ("ingestion: parquet too large (footer)",
                                        cc._PARQUET_TOO_LARGE)


# ── JSON: values as written ───────────────────────────────────────────────────────────────────

def test_json_values_keep_the_type_they_were_written_with():
    assert _read_bytes(_json([{"zip": "02134", "n": 1}]), ".json")[0]["zip"].tolist() == ["02134"]


def test_a_number_past_what_pandas_holds_is_said_as_not_records():
    """JSON allows it, pandas' parser raises on it (past 64 bits): the user is told, never a 500."""
    e = _refused(b'[{"a": 123456789012345678901234567890}]', ".json")
    assert (str(e), e.user_message) == ("ingestion: json", cc._NOT_RECORDS)


# ── CSV / TSV: bounds counted before the parse, and the text re-read for codes ────────────────

@pytest.mark.parametrize("content, cells", [
    (b"a,b,c\n1,2,3\n\n\n\n", 15),    # lines × header width, 5 × 3 (the delimiters: 4 + 5)
    (b"a,b,c\r1,2,3\r\r\r\r", 15),    # an old Mac file: \r ends its lines
    (b'a,b\n"x,,,,,,",1\n', 10),      # delimiters + lines, 8 + 2 (quoted ones count): above 2 × 2
])
def test_a_text_files_cells_are_bounded_at_their_count(monkeypatch, content, cells):
    monkeypatch.setattr(cc, "_MAX_CELLS", cells)
    _read_bytes(content, ".csv")
    monkeypatch.setattr(cc, "_MAX_CELLS", cells - 1)
    e = _refused(content, ".csv")
    assert (str(e), e.user_message) == ("ingestion: too many cells (csv)", cc._TOO_MANY_CELLS)


def test_a_header_at_the_column_cap_reads_and_one_past_is_refused(monkeypatch):
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 3)
    assert list(_read_bytes(b"a,b,c\n1,2,3\n", ".csv")[0].columns) == ["a", "b", "c"]
    assert str(_refused(b"a,b,c,d\n1,2,3,4\n", ".csv")) == "ingestion: too many columns (csv header)"


@pytest.mark.parametrize("wide", [
    b"1,2,3,4\n",              # no quote in the file: a record is a line
    b"1,2,3,4\n\"q\",2,3\n",   # quotes elsewhere: the wide line is a quote-free run's long line
    b"\"q\",2,3,4\n",          # the wide record holds a quote: counted field by field
])
def test_a_record_wider_than_its_header_is_refused_by_the_record_counter(monkeypatch, wide):
    """r2b (Q3): the record counter is an attack check (without it a 24 M-field first row under a
    two-column header held a CPU past 10 minutes; with it, refused in 0.3 s), so it has its own
    test, on each of its three paths: a record at the cap reads, one field past is refused in
    its own detail, which no other counter says."""
    monkeypatch.setattr(cc, "_MAX_COLUMNS", 3)
    assert len(_read_bytes(b"a,b,c\n" + wide.replace(b",4", b""), ".csv")[0]) == wide.count(b"\n")
    e = _refused(b"a,b,c\n" + wide, ".csv")
    assert (str(e), e.user_message) == ("ingestion: too many columns (csv record)",
                                        cc._TOO_MANY_COLUMNS)


@pytest.mark.parametrize("content", [
    b"zip,n\n02134,1\n02139,2\n",                                     # a code at a line's start
    "zip,city\n02134,Montréal\n02139,Québec\n".encode("latin-1"),     # re-read in the file's codec
    b"Branch report\n\nzip,n\n02134,1\n02139,2\n",                    # re-read past the title
    b"zip,n\n02134,1,\n02139,2,\n",                                   # a trailing delimiter
    b"zip;n\n02134;1,5\n02139;2,5\n",                                 # re-read on its own delimiter
    b"\xef\xbb\xbfzip,n\n02134,1\n02139,2\n",                         # a byte-order mark
], ids=["first-column", "latin-1", "title", "trailing-delimiter", "semicolon", "bom"])
def test_codes_keep_their_leading_zeros_in_every_layout(content):
    df = _read_bytes(content, ".csv")[0]
    assert df.columns[0] == "zip" and df["zip"].tolist() == ["02134", "02139"]


def test_a_decimal_comma_reads_as_a_number():
    """Whole numbers beside comma-decimals: only the parse's decimal mark reads the column (the
    pass after it takes a column whose every value is written with a comma)."""
    assert _read_bytes(b"a;b\n1;x\n2,5;y\n3;z\n", ".csv")[0]["a"].tolist() == [1.0, 2.5, 3.0]


def test_a_column_typed_differently_down_the_file_reads_as_one_type():
    """pandas' low-memory read types each 262,144-row chunk alone: ints above, text below."""
    df = _read_bytes(b"x,y\n" + b"1,abcdefgh\n" * 300_000 + b"a,b\n", ".csv")[0]
    assert set(df["x"].map(type)) == {str}


# ── the first lines: bounded work, and an end ─────────────────────────────────────────────────

def test_the_first_lines_end_on_every_size_of_text():
    """Short text, text past the first head, text with fewer lines than asked: each returns (a
    loop that never grows, or never stops at the text's end, would hang the upload)."""
    texts = [("", 5), ("a\nb", 5), ("a\n" * 10, 3), ("x" * (1 << 17) + "\nb", 5), ("a\n" * 70_000, 2),
             ("x" * 70_000 + "\nb", 1)]   # the first head holds 1 line, cut: never returned cut
    got = {}

    def run():
        for text, n in texts:
            got[len(got)] = _first_lines(text, n)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "_first_lines never returned"
    assert [got[i] for i in range(len(texts))] == [t.splitlines()[:n] for t, n in texts]


# ── a damaged file is said as no table; anything else is never disguised as one (U19) ─────────

def _damaged_workbooks() -> dict[str, bytes]:
    import zipfile

    from tests.test_parser_bounds import _sheet, _table, xlsx
    good = xlsx([("Data", _sheet(_table(3, 2)), "visible")])

    def rezip(drop: str = "", replace: tuple[str, bytes] | None = None) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(good)) as src, zipfile.ZipFile(out, "w") as dst:
            for name in src.namelist():
                if name != drop:
                    dst.writestr(name, replace[1] if replace and replace[0] == name
                                 else src.read(name))
        return out.getvalue()
    deflated = bytearray(good)   # one byte of the first part's compressed data flipped
    deflated[60] ^= 0xFF
    return {"no workbook part": rezip(drop="xl/workbook.xml"),
            "broken sheet XML": rezip(replace=("xl/worksheets/sheet1.xml", b"<worksheet><x")),
            "truncated": good[: len(good) // 2],
            "a bad deflate": bytes(deflated)}


@pytest.mark.parametrize("damage", list(_damaged_workbooks()))
def test_a_damaged_workbook_is_said_as_no_table(damage):
    assert _refused(_damaged_workbooks()[damage], ".xlsx").user_message == cc._NOT_A_TABLE


def test_a_bug_or_running_out_of_memory_is_never_said_as_no_table(monkeypatch):
    """`except Exception` turned both into "can't be read as a table" (U19)."""
    from tests.test_parser_bounds import _sheet, _table, xlsx

    def bug(*_a, **_k):
        raise RuntimeError("ours")
    monkeypatch.setattr(cc._BoundedReader, "get_sheet_data", bug)
    with pytest.raises(RuntimeError):
        _read_bytes(xlsx([("Data", _sheet(_table(3, 2)), "visible")]), ".xlsx")

    def oom(*_a, **_k):
        raise pa.ArrowMemoryError("out of memory")
    buf = io.BytesIO()
    pq.write_table(pa.table({"a": [1, 2]}), buf)
    monkeypatch.setattr("memory.session_data.read_frame", oom)
    with pytest.raises(MemoryError):
        _read_bytes(buf.getvalue(), ".parquet")


@pytest.mark.parametrize("old, new", [(b'"numpy_type"', b'"numpy_typX"'),
                                      (b'"pandas_type": "unicode"', b'"pandas_type": "unicodX"')])
def test_damaged_pandas_metadata_in_a_parquet_footer_is_said_as_no_table(old, new):
    """pyarrow's to_pandas raises KeyError/TypeError on it: a 500 once the list was narrowed
    (silent-failure review)."""
    buf = io.BytesIO()
    import pandas as pd
    pd.DataFrame({"a": [1, 2], "s": ["x", "y"]}).to_parquet(buf)
    damaged = buf.getvalue().replace(old, new)
    assert damaged != buf.getvalue()
    assert _refused(damaged, ".parquet").user_message == cc._NOT_A_TABLE


@pytest.mark.parametrize("where", ["_MAX_COLUMNS", "_MAX_XLSX_CELLS"])   # a row's width; the cells
def test_our_own_bug_of_a_parsers_type_is_never_said_as_no_table(monkeypatch, where):
    """The allow list names types openpyxl raises; the same type raised by this module's code
    is a bug (silent-failure review: get_sheet_data's TypeError read as "not a table"). Planted
    in the module's own frames: a bound of the wrong type makes its comparison raise TypeError."""
    from tests.test_parser_bounds import _sheet, _table, xlsx
    monkeypatch.setattr(cc, where, "not a number")
    with pytest.raises(RuntimeError, match="excel reader"):
        _read_bytes(xlsx([("Data", _sheet(_table(3, 2)), "visible")]), ".xlsx")


def test_json_nested_past_the_parsers_depth_is_said_as_not_json():
    import asyncio

    from connectors import api_connector, imports
    from tests.test_parser_bounds import _served
    deep = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(IngestionError) as said:   # the REST page, parsed in the child (1b-3d-3)
        api_connector._page_target(deep, ".json", key=None, followed=frozenset(), limit=10**6)
    assert said.value.user_message == "The API's answer isn't JSON."
    with pytest.raises(imports.ImportFailure) as e:
        asyncio.run(imports.get_json(_served(deep), "https://api.stripe.com/v1/x", what="x"))
    assert e.value.code == "vendor_down"


async def test_the_route_logs_each_refusals_reason(caplog):
    """A refusal left no trace at the route (U19): its reason is logged, never its data."""
    from fastapi import HTTPException

    from api.routes.connectors import _register

    from types import SimpleNamespace

    from memory.session_store import InMemorySessionStore

    class User:
        uid = "u1"
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        session_store=InMemorySessionStore())))   # new bytes: asked by hash first (U21)
    with caplog.at_level("INFO", logger="api.routes.connectors"), pytest.raises(HTTPException):
        await _register(request, User(), b"\x00secret\x00" * 100, "x.csv", ".csv", None)
    assert "upload refused: binary content (.csv, 800 bytes)" in caplog.text
    assert "secret" not in caplog.text
