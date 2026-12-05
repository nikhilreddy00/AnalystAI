"""One bound per parser, on what that parser builds, counted before it builds it or as it builds it
and stopped at the bound (P58-39, 6c-fixes-1a). 5.8c's bounds counted proxies measured on one file
shape (bytes, a packing ratio, colons, a per-line cut); each review found a shape the proxy missed.
So this file checks the rule two ways:
- every parser call in the connectors is on an allow list naming its bound (a new one fails);
- each bound refuses the shape one past it, by its reason, and reads the shape at it."""
from __future__ import annotations

import ast
import io
import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from agents.errors import IngestionError
from connectors import csv_connector as cc
from connectors.csv_connector import UPLOAD_SUFFIXES, _read_bytes

ROOT = Path(__file__).resolve().parent.parent
NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml"


def _sheet(rows: str, tail: str = "") -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?><worksheet {NS}><sheetData>{rows}</sheetData>'
            f"{tail}</worksheet>")


def xlsx(sheets: list[tuple[str, str | bytes, str]], *, styles: str | None = None,
         strings: list[str] | None = None, names: str = "") -> bytes:
    """A workbook built part by part, as Excel lays one out, so a test can plant any part's shape.
    `sheets`: (name, the sheet part's XML, state)."""
    ct = ['<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
          'package/2006/content-types"><Default Extension="rels" ContentType="application/'
          'vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
          'ContentType="application/xml"/><Override PartName="/xl/workbook.xml" '
          f'ContentType="{_CT}.sheet.main+xml"/>']
    rels = ['<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships">']
    wb = [f'<?xml version="1.0" encoding="UTF-8"?><workbook {NS} xmlns:r="{_REL}"><sheets>']
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, (name, part, state) in enumerate(sheets, 1):
            ct.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                      f'ContentType="{_CT}.worksheet+xml"/>')
            rels.append(f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" '
                        f'Target="worksheets/sheet{i}.xml"/>')
            wb.append(f'<sheet name="{name}" sheetId="{i}" state="{state}" r:id="rId{i}"/>')
            z.writestr(f"xl/worksheets/sheet{i}.xml", part)
        if styles is not None:
            ct.append(f'<Override PartName="/xl/styles.xml" ContentType="{_CT}.styles+xml"/>')
            rels.append(f'<Relationship Id="rS" Type="{_REL}/styles" Target="styles.xml"/>')
            z.writestr("xl/styles.xml", styles)
        if strings is not None:
            ct.append(f'<Override PartName="/xl/sharedStrings.xml" '
                      f'ContentType="{_CT}.sharedStrings+xml"/>')
            rels.append(f'<Relationship Id="rT" Type="{_REL}/sharedStrings" '
                        'Target="sharedStrings.xml"/>')
            z.writestr("xl/sharedStrings.xml", f'<?xml version="1.0" encoding="UTF-8"?><sst {NS}>'
                       + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        wb.append(f"</sheets>{names}</workbook>")
        z.writestr("[Content_Types].xml", "".join(ct) + "</Types>")
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns='
                   '"http://schemas.openxmlformats.org/package/2006/relationships"><Relationship '
                   f'Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
                   "</Relationships>")
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels) + "</Relationships>")
    return buf.getvalue()


def _col(n: int) -> str:   # 1 → A, 27 → AA
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _table(rows: int, cols: int, first: int = 1) -> str:
    """A header row and `rows - 1` records of numbers, `cols` wide."""
    head = "".join(f'<c r="{_col(j)}{first}" t="inlineStr"><is><t>c{j}</t></is></c>'
                   for j in range(1, cols + 1))
    out = [f'<row r="{first}">{head}</row>']
    for i in range(first + 1, first + rows):
        out.append(f'<row r="{i}">' + "".join(f'<c r="{_col(j)}{i}"><v>{i * j}</v></c>'
                                               for j in range(1, cols + 1)) + "</row>")
    return "".join(out)


def _refused(content: bytes, suffix: str) -> IngestionError:
    with pytest.raises(IngestionError) as e:
        _read_bytes(content, suffix)
    return e.value


# ── xlsx: every part openpyxl parses is counted as it reads it ────────────────────────────────

def test_a_workbook_at_its_cell_bound_reads_and_one_row_past_is_refused(monkeypatch):
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 40)   # 10 rows × 4 columns
    df, _ = _read_bytes(xlsx([("Data", _sheet(_table(10, 4)), "visible")]), ".xlsx")
    assert df.shape == (9, 4)
    assert _refused(xlsx([("Data", _sheet(_table(11, 4)), "visible")]), ".xlsx").detail == \
        "too many cells"


def test_rows_openpyxl_fills_in_between_two_rows_are_counted(monkeypatch):
    """Two <row> elements, r=1 and r=5000: openpyxl yields the 4,998 rows between as empty and
    pandas pads every row to the widest (a 4.6 KB file built 5 M cells: plan debate)."""
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 100_000)
    rows = _table(2, 50) + '<row r="5000"><c r="A5000"><v>1</v></c></row>'
    assert _refused(xlsx([("Data", _sheet(rows), "visible")]), ".xlsx").detail == "too many cells"


def test_a_cell_in_the_last_column_makes_every_row_that_wide():
    """Cells only in A and XFD: pandas builds 16,384 columns a row (U3)."""
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>{i}</v></c><c r="XFD{i}"><v>{i}</v></c></row>'
                   for i in range(1, 201))
    assert _refused(xlsx([("Data", _sheet(rows), "visible")]), ".xlsx").detail == \
        "too many columns"


def test_a_sheet_written_in_utf16_is_counted_as_openpyxl_reads_it():
    """No `<row` bytes in UTF-16: a byte count sees nothing; the XML parser reads it (plan debate)."""
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>1</v></c><c r="XFD{i}"><v>1</v></c></row>'
                   for i in range(1, 50))
    part = _sheet(rows).replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16")
    assert _refused(xlsx([("Data", part, "visible")]), ".xlsx").detail == "too many columns"


@pytest.mark.parametrize("where", ["names", "tail", "inside", "styles"])
def test_elements_outside_the_cells_are_bounded_wherever_they_are(monkeypatch, where):
    """openpyxl builds every element of the workbook part, the styles, each sheet's head and tail,
    and an unknown element inside sheetData it never clears (plan debate: 500 k names +470 MB,
    1 M mergeCells +637 MB, 3 M unknown elements +1 GB). Counted together, one bound."""
    monkeypatch.setattr(cc, "_MAX_XLSX_ELEMENTS", 300)
    many = 400
    kw: dict = {}
    rows, tail = _table(3, 2), ""
    if where == "names":
        kw["names"] = "<definedNames>" + "".join(
            f'<definedName name="n{i}">Data!$A$1</definedName>' for i in range(many)) + \
            "</definedNames>"
    elif where == "tail":
        tail = f'<mergeCells count="{many}">' + "".join(
            f'<mergeCell ref="A{i}:B{i}"/>' for i in range(1, many + 1)) + "</mergeCells>"
    elif where == "inside":
        rows += "<zz/>" * many
    else:
        kw["styles"] = (f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {NS}><cellXfs '
                        f'count="{many}">' + '<xf numFmtId="0" fontId="0"/>' * many +
                        "</cellXfs></styleSheet>")
    content = xlsx([("Data", _sheet(rows, tail), "visible")], **kw)
    assert _refused(content, ".xlsx").detail == "workbook too large"
    monkeypatch.setattr(cc, "_MAX_XLSX_ELEMENTS", 3000)
    assert _read_bytes(content, ".xlsx")[0].shape == (2, 2)


def test_attributes_count_as_elements_and_their_values_as_text(monkeypatch):
    """An element's attributes are built with it (security review: 1.5 M on one element,
    +388 MB before lxml refused it)."""
    monkeypatch.setattr(cc, "_MAX_XLSX_ELEMENTS", 300)
    attrs = " ".join(f'a{i}="{i}"' for i in range(400))
    styles = (f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {NS}><cellXfs><xf {attrs}/>'
              "</cellXfs></styleSheet>")
    assert _refused(xlsx([("Data", _sheet(_table(3, 2)), "visible")], styles=styles), ".xlsx") \
        .detail == "workbook too large"
    monkeypatch.setattr(cc, "_MAX_XLSX_ELEMENTS", 3000)
    monkeypatch.setattr(cc, "_MAX_XLSX_TEXT", 1000)
    styles = styles.replace(attrs, f'a="{"x" * 1001}"')
    assert _refused(xlsx([("Data", _sheet(_table(3, 2)), "visible")], styles=styles), ".xlsx") \
        .detail == "workbook too large"


def test_a_row_in_another_namespace_counts_as_the_element_openpyxl_keeps():
    """openpyxl clears only its own namespace's rows; a `<x:row>` of another stays built (security
    review: 3 M read at +398 MB, counted as rows)."""
    rows = _table(3, 2) + "".join(f'<x:row xmlns:x="urn:e" r="{i}"/>' for i in range(300))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(cc, "_MAX_XLSX_ELEMENTS", 200)
        assert _refused(xlsx([("Data", _sheet(rows), "visible")]), ".xlsx").detail == \
            "workbook too large"


def test_one_tag_of_megabytes_is_refused_before_expat_builds_it():
    """expat builds a tag's attributes before any handler sees them: a tag open across two MiB of
    the part is refused there."""
    attrs = " ".join(f'a{i}="{i}"' for i in range(400_000))   # ~4.5 MB, one tag
    styles = f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {NS}><xf {attrs}/></styleSheet>'
    assert _refused(xlsx([("Data", _sheet(_table(3, 2)), "visible")], styles=styles), ".xlsx") \
        .detail == "workbook too large"


def test_two_entries_of_one_name_are_each_counted_as_read(monkeypatch):
    """Two zip entries may share a name; the one openpyxl reads is the one counted."""
    monkeypatch.setattr(cc, "_MAX_XLSX_ELEMENTS", 300)
    content = xlsx([("Data", _sheet(_table(3, 2)), "visible")])
    buf = io.BytesIO(content)
    with zipfile.ZipFile(buf, "a") as z, pytest.warns(UserWarning):   # "Duplicate name"
        z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8"?><workbook {NS} '
                   f'xmlns:r="{_REL}"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/>'
                   "</sheets><definedNames>" + "<definedName name='n'>D!$A$1</definedName>" * 400
                   + "</definedNames></workbook>")
    assert _refused(buf.getvalue(), ".xlsx").detail == "workbook too large"


def test_shared_strings_are_bounded_by_count_and_by_text(monkeypatch):
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 50)
    rows = _table(3, 2)
    assert _read_bytes(xlsx([("Data", _sheet(rows), "visible")], strings=["s"] * 50), ".xlsx")
    assert _refused(xlsx([("Data", _sheet(rows), "visible")], strings=["s"] * 51), ".xlsx") \
        .detail == "too many cells"
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 10_000)
    monkeypatch.setattr(cc, "_MAX_XLSX_TEXT", 1000)
    assert _refused(xlsx([("Data", _sheet(rows), "visible")], strings=["x" * 1001]), ".xlsx") \
        .detail == "workbook too large"


def test_one_row_holding_more_elements_than_its_cells_could_is_refused():
    """A row's elements are built before openpyxl clears it: a row is at most _MAX_COLUMNS cells
    of a few elements each, so one past that bound is no table."""
    runs = "<r><t>a</t></r>" * (8 * cc._MAX_COLUMNS)
    row = f'<row r="1"><c r="A1" t="inlineStr"><is>{runs}</is></c></row>'
    assert _refused(xlsx([("Data", _sheet(row), "visible")]), ".xlsx").detail == \
        "workbook too large"


def test_a_hidden_sheet_is_never_read_and_the_visible_one_is():
    """U15: a hidden 50-row lookup sheet was loaded over the visible data sheet (largest wins)."""
    content = xlsx([("Data", _sheet(_table(5, 3)), "visible"),
                    ("Lookup", _sheet(_table(50, 3)), "hidden")])
    df, info = _read_bytes(content, ".xlsx")
    assert df.shape == (4, 3)
    assert info["sheets"] == 1


def test_a_workbook_reads_as_pandas_reads_it():
    """The bounded reader changes what is counted, never what is read (corpus-like shapes:
    dates, blanks, text codes, a leading blank column, two visible sheets)."""
    buf = io.BytesIO()
    frames = {"Orders": pd.DataFrame({"id": [1, 2, 3], "when": pd.to_datetime(
                  ["2025-01-02", "2025-02-03", None]), "code": ["007", "010", None],
                  "amount": [1.5, None, 3.25]}),
              "Small": pd.DataFrame({"a": [1]})}
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, f in frames.items():
            f.to_excel(w, sheet_name=name, index=False, startcol=1 if name == "Orders" else 0)
    want = pd.read_excel(io.BytesIO(buf.getvalue()), sheet_name="Orders", engine="openpyxl")
    got, _ = _read_bytes(buf.getvalue(), ".xlsx")
    pd.testing.assert_frame_equal(got, cc.normalize_frame(want))


def test_openpyxl_parses_with_lxml():
    """The element bound was measured with lxml (python-pptx brings it): without it openpyxl's
    tree and its exceptions change, and the bound needs measuring again."""
    import openpyxl.xml
    assert openpyxl.xml.LXML


# ── JSON: every object counted as the decoder builds it ───────────────────────────────────────

def test_empty_records_count_as_they_are_built(monkeypatch):
    """`{}` a line has no `:` or `,`: 5.8c's count saw nothing (29 MB peaked at 1.84 GB, U6)."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 100)
    assert _refused(b"{}\n" * 120, ".jsonl").detail == "too many cells"


def test_records_count_with_their_own_dict(monkeypatch):
    """Records × (columns + 1): one key a record costs two cells' memory (341 B vs 172 B)."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 40)
    assert _read_bytes(b"\n".join([b'{"a":1}'] * 20), ".jsonl")[0].shape == (20, 1)
    assert _refused(b"\n".join([b'{"a":1}'] * 21), ".jsonl").detail == "too many cells"


def test_a_json_lines_file_counts_each_record_once(monkeypatch):
    """The whole-text decode counts the first record before it fails on the second line; the
    line-by-line read starts its count again (debate: a reset missing double-counts)."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 40)
    assert _read_bytes(b"\n".join([b'{"a":1}'] * 20), ".jsonl")[0].shape == (20, 1)


def test_a_json_lines_file_is_refused_at_its_first_line_that_isnt_a_record():
    """A number a line was built in full before the shape check (+226 MB at 33 MB: debate)."""
    seen = []
    content = b'{"a":1}\n7\n' + b'{"a":2}\n' * 5
    real = json.JSONDecoder.decode

    def spy(self, s, *a, **kw):
        seen.append(s)
        return real(self, s, *a, **kw)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(json.JSONDecoder, "decode", spy)
        assert _refused(content, ".jsonl").detail == "json shape"
    assert len(seen) <= 3   # the whole text, then line 1 and line 2: never the rest


# ── JSON elsewhere: one rule for every JSON the connectors parse (U22) ────────────────────────

def _served(body: bytes):
    import httpx
    return httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, stream=httpx.ByteStream(body))))


def test_the_rest_api_source_counts_what_it_builds(monkeypatch):
    import asyncio

    from connectors import api_connector, base
    monkeypatch.setattr(base, "_MAX_JSON_VALUES", 100)
    def page(body: bytes):
        return asyncio.run(api_connector._page(_served(body), "https://api.example.com/x", {},
                                               api_connector.MAX_LOAD_BYTES))
    assert len(page(b"[" + b",".join([b"{}"] * 49) + b"]")[0]) == 49   # 98 values: at the bound
    with pytest.raises(ValueError, match="more than 100 values"):
        page(b"[" + b",".join([b"{}"] * 200) + b"]")
    with pytest.raises(ValueError, match="more than 100 values"):   # no separator: the objects
        page(b'{"a":' * 60 + b"{}" + b"}" * 60)


def test_a_vendor_page_counts_what_it_builds(monkeypatch):
    import asyncio

    from connectors import base, imports
    monkeypatch.setattr(base, "_MAX_JSON_VALUES", 100)
    with pytest.raises(imports.ImportFailure) as e:
        asyncio.run(imports.get_json(_served(b'{"data":[' + b",".join([b"{}"] * 200) + b"]}"),
                                     "https://api.stripe.com/v1/x", what="charges"))
    assert e.value.code == "too_large"


# ── CSV: the layout sample bounded as a whole, before any field is built ──────────────────────

def test_the_layout_sample_is_bounded_in_characters_not_per_line(monkeypatch):
    """100 lines of 1 M characters were sampled whole (200 lines × 1 M) and csv.reader built
    every field, once per delimiter: 3.6 GB before "too many columns" (U4)."""
    sizes = []
    real = cc.csv.reader

    def spy(f, **kw):
        sizes.append(len(f.getvalue()))
        return real(f, **kw)
    monkeypatch.setattr(cc.csv, "reader", spy)
    cc._layout("\n".join(["a,b"] + ["1," + "x" * 400_000] * 10))
    assert sizes and max(sizes) <= cc._SAMPLE_CHARS


def test_one_line_longer_than_the_sample_is_still_sampled():
    """A header past the sample's length is cut, never dropped: an empty sample would fall back
    to a comma silently (debate)."""
    line = ";".join(f"column_{i:05d}" for i in range(80_000))
    assert cc._layout(line + "\n" + line)[0] == ";"


# ── the guard: every parser call names its bound ──────────────────────────────────────────────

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
        "every part openpyxl reads counted as read (_XlsxBudget)",
    ("connectors/csv_connector.py", "_readable_size", "parquet_file"):
        "the footer only (its rows, values, nested values, unpacked size)",
    ("connectors/csv_connector.py", "_read_parquet", "parquet_file"): "the schema only",
    ("connectors/csv_connector.py", "_read_parquet", "read_arrow"):
        "_MAX_PARQUET_UNPACKED, from the footer (_readable_size)",
    ("connectors/csv_connector.py", "_read_parquet", "read_frame"):
        "_MAX_PARQUET_UNPACKED measured on the dictionaries first",
    ("connectors/csv_connector.py", "read_untrusted", "loads"):
        "the reader's own child's result, ≤ _MAX_RESULT before it is read (recv_bytes maxlength)",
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


# every format a file may be read as, with a shape one past its bound and the reason it is
# refused by (a format without one fails here: KeyError)
_PAST = {
    ".csv": (lambda: b"a,b\n" + b"1,2\n" * 30, {"_MAX_CELLS": 50}, "too many cells"),
    ".tsv": (lambda: b"a\tb\n" + b"1\t2\n" * 30, {"_MAX_CELLS": 50}, "too many cells"),
    ".json": (lambda: json.dumps([{"a": i} for i in range(30)]).encode(),
              {"_MAX_JSON_CELLS": 50}, "too many cells"),
    ".jsonl": (lambda: b"\n".join([b'{"a":1}'] * 30), {"_MAX_JSON_CELLS": 50}, "too many cells"),
    ".xlsx": (lambda: xlsx([("Data", _sheet(_table(30, 2)), "visible")]),
              {"_MAX_XLSX_CELLS": 50}, "too many cells"),
    ".parquet": (lambda: _parquet(30), {"_MAX_CELLS": 50}, "too many cells"),
}


def _parquet(rows: int) -> bytes:
    buf = io.BytesIO()
    pd.DataFrame({"a": range(rows), "b": range(rows)}).to_parquet(buf)
    return buf.getvalue()


@pytest.mark.parametrize("suffix", sorted(UPLOAD_SUFFIXES))
def test_every_format_is_refused_one_past_its_bound(monkeypatch, suffix):
    build, bounds, reason = _PAST[suffix]
    for name, value in bounds.items():
        monkeypatch.setattr(cc, name, value)
    assert _refused(build(), suffix).detail == reason
