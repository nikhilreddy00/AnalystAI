"""Every read of untrusted bytes is bounded by the reader's child; a counter only refuses an
ordinary-but-too-big file early, in words (P58-39, 6c-fixes-1a-r2a). 5.8c's bounds counted proxies
(bytes, ratios, colons) and 1a's counted models of each parser; each review found a shape the model
missed. So this file checks:
- every parser call in the connectors is on an allow list naming its bound (a new one fails);
- each counter refuses the shape one past it, by its reason, and reads the shape at it;
- each shape a model was built for is refused by the child's limits (Linux: macOS has none)."""
from __future__ import annotations

import ast
import io
import json
import sys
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
         strings: list[str] | None = None, names: str = "",
         compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    """A workbook built part by part, as Excel lays one out, so a test can plant any part's shape.
    `sheets`: (name, the sheet part's XML, state). ZIP_STORED keeps a repetitive part under the
    packing-ratio bound, so what is tested is what openpyxl builds from it."""
    ct = ['<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
          'package/2006/content-types"><Default Extension="rels" ContentType="application/'
          'vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
          'ContentType="application/xml"/><Override PartName="/xl/workbook.xml" '
          f'ContentType="{_CT}.sheet.main+xml"/>']
    rels = ['<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships">']
    wb = [f'<?xml version="1.0" encoding="UTF-8"?><workbook {NS} xmlns:r="{_REL}"><sheets>']
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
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


# ── xlsx: what openpyxl builds besides the rows is bounded by the reader's child ─────────────
# 1a counted it with expat (a model of openpyxl) and each review found what the model left out;
# each shape that counter was built for is refused here by the child's limits instead, the API
# alive. The limit is lowered so the attack stays small: the OS bounds 768 MiB as it bounds 2.5.

LINUX = pytest.mark.skipif(sys.platform != "linux",
                           reason="macOS enforces no RLIMIT_DATA or RLIMIT_CPU (Darwin 25, measured)")


def _styles(inner: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {NS}>{inner}</styleSheet>'


_ATTACK_LIMIT = 640 * 2**20   # the child's data limit in these tests (its start holds ~272 MB)


def _attack(where: str) -> bytes:
    """A workbook whose parts openpyxl builds past _ATTACK_LIMIT (each measured past it in a fresh
    process with no limit), stored so the packing-ratio bound never sees it first."""
    rows, tail, kw = _table(3, 2), "", {}
    if where == "names":   # plan debate: 500 k names +470 MB
        kw["names"] = "<definedNames>" + "".join(
            f'<definedName name="n{i}">D!$A$1</definedName>' for i in range(600_000)) + \
            "</definedNames>"
    elif where == "tail":   # 1 M mergeCells +637 MB
        tail = "<mergeCells>" + "".join(f'<mergeCell ref="A{i}:B{i}"/>'
                                        for i in range(1, 1_000_001)) + "</mergeCells>"
    elif where == "unknown inside sheetData":   # 3 M +1 GB, never cleared
        rows += "<zz/>" * 6_000_000
    elif where == "styles":   # U1: 91 MB of styles, 3.2 GB
        kw["styles"] = _styles("<cellXfs>" + "<xf/>" * 2_000_000 + "</cellXfs>")
    elif where == "shared strings (U2)":   # 8 M strings: 1.95 GB, 27 s (distinct: packed)
        return xlsx([("Data", _sheet(rows), "visible")], strings=[str(i) for i in range(4_000_000)])
    # R1 (1.5 M attributes on one element, +388 MB) isn't here: lxml refuses that element itself
    # (XMLSyntaxError at 298 MB, 2 M measured, no limit), so no test of ours could fail on it
    elif where == "rows in another namespace (R2)":   # 3 M, +398 MB, never cleared
        part = (f'<?xml version="1.0" encoding="UTF-8"?><worksheet {NS} xmlns:x="urn:e"><sheetData>'
                f'{rows}{"<x:row/>" * 4_000_000}</sheetData></worksheet>')
        return xlsx([("Data", part, "visible")], compression=zipfile.ZIP_STORED)
    elif where == "nested strings (R12)":   # 786 KB built 3.9 M strings, 23 s
        # one <si> holding 4 M more: `<si><t>x</t><si><t>x</t></si>…<t>y</t></si>`
        kw["strings"] = ["x</t>" + "<si><t>x</t></si>" * 4_000_000 + "<t>y"]
    elif where == "gap rows with no cells (R6)":   # a 1 KB file built 1.59 GB
        rows = '<row r="1"/><row r="25000000"/>'
    return xlsx([("Data", _sheet(rows, tail), "visible")], compression=zipfile.ZIP_STORED, **kw)


@LINUX
@pytest.mark.xdist_group("at_cap")
@pytest.mark.parametrize(("where", "ran_out"), [
    ("names", "read memory"), ("tail", "read memory"), ("unknown inside sheetData", "read memory"),
    ("styles", "read memory"), ("shared strings (U2)", "read memory or time"),   # races (CPU-heavy)
    ("rows in another namespace (R2)", "read memory"),
    ("nested strings (R12)", "read time"), ("gap rows with no cells (R6)", "read memory")])
def test_what_openpyxl_builds_besides_the_rows_is_bounded_by_the_child(monkeypatch, where, ran_out):
    monkeypatch.setattr(cc, "_READ_DATA", _ATTACK_LIMIT)
    monkeypatch.setattr(cc, "_READ_CPU", 5)   # the memory cases end in under 3 s (measured)
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(_attack(where), ".xlsx", frame=False)
    assert e.value.detail.removeprefix("read ") in ran_out.removeprefix("read ").split(" or ")


def test_an_ordinary_workbook_with_a_link_a_row_and_a_fill_a_cell_reads():
    """R11: 1a's count of elements outside the cells (≤ 200 k) refused a 100 k-row workbook with a
    hyperlink a row, or a fill a cell."""
    n = 100_000
    rows = "".join(f'<row r="{i}"><c r="A{i}" s="1"><v>{i}</v></c><c r="B{i}" s="1"><v>{i}</v>'
                   "</c></row>" for i in range(1, n + 1))
    links = "<hyperlinks>" + "".join(f'<hyperlink ref="A{i}" location="Data!B{i}"/>'
                                     for i in range(1, n + 1)) + "</hyperlinks>"
    styles = _styles('<fills count="2"><fill><patternFill patternType="none"/></fill><fill>'
                     '<patternFill patternType="solid"><fgColor rgb="FFFFFF00"/></patternFill>'
                     '</fill></fills><cellXfs count="2"><xf/><xf fillId="1" applyFill="1"/>'
                     "</cellXfs>")
    df, _ = _read_bytes(xlsx([("Data", _sheet(rows, links), "visible")], styles=styles), ".xlsx")
    assert df.shape == (n - 1, 2)


def test_a_workbook_with_a_chartsheet_and_its_picture_reads_its_data_sheet(monkeypatch):
    """A chartsheet whose drawing carries a logo picture, as Excel saves one: its PNG was fed to
    1a's XML counter, "not a table" (6c-fixes-1a minor)."""
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.chartsheet.chartsheet import Chartsheet
    from openpyxl.drawing.image import Image
    from PIL import Image as Picture
    to_tree = Chartsheet.to_tree

    def with_picture(self):
        tree = to_tree(self)
        png = io.BytesIO()
        Picture.new("RGB", (8, 8), "red").save(png, "PNG")
        img = Image(png)
        img.anchor = "A1"
        self._drawing.images = [img]
        return tree
    monkeypatch.setattr(Chartsheet, "to_tree", with_picture)
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    for row in [["k", "v"], ["a", 1], ["b", 2]]:
        ws.append(row)
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    wb.create_chartsheet("Chart").add_chart(chart)
    buf = io.BytesIO()
    wb.save(buf)
    assert any(n.endswith(".png") for n in zipfile.ZipFile(io.BytesIO(buf.getvalue())).namelist())
    df, _ = _read_bytes(buf.getvalue(), ".xlsx")
    assert df.to_dict("list") == {"k": ["a", "b"], "v": [1, 2]}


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
    with pytest.raises(ValueError, match="more than 100 values"):   # R8: lists, no separator
        page(b"[" + b",".join([b"[[[]]]"] * 30) + b"]")


def test_an_event_log_full_of_colons_in_its_text_reads(monkeypatch):
    """R13: the separator count read `:` and `,` inside strings (timestamps, URLs): a 58 MB event
    log was refused. The upload reader counts only what the decoder builds; its child bounds
    the memory."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 600)
    log = b"\n".join(b'{"at":"2025-01-01T10:%02d:00Z","url":"https://a.example/p?q=1,2,3:4"}' % (i % 60)
                     for i in range(150))   # 450 cells; ~900 separators in the text
    assert _read_bytes(log, ".jsonl")[0].shape == (150, 2)


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_json_lists_no_hook_sees_are_bounded_by_the_child(monkeypatch):
    """R8: nested empty lists have no `,` or `:` and no object: 20 MB read at 1.19 GB."""
    monkeypatch.setattr(cc, "_READ_DATA", _ATTACK_LIMIT)
    content = b"[" + b",".join([b'{"a":' + b"[" * 20 + b"]" * 20 + b"}"] * 500_000) + b"]"
    with pytest.raises(IngestionError) as e:   # no limit: read, 1,241 MB (measured)
        cc.read_untrusted(content, ".json", frame=False)
    assert e.value.detail == "read memory"


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_one_long_json_string_reads_or_is_refused_under_the_childs_limits():
    """R10: one 95 MB string, decoded twice (ours, then pandas'): 1.56 GB in process."""
    content = b'[{"a":"' + b"\\u00e9" * 15_000_000 + b'"}]'
    try:
        (columns, rows), _ = cc.read_untrusted(content, ".json", frame=False)
        assert (columns, rows) == (["a"], 1)
    except IngestionError as e:
        assert e.detail == "read memory"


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
        "cells as built (_MAX_XLSX_CELLS); the rest by the reader's child (read_untrusted)",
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


# ── the guard: untrusted bytes are read only in the reader's child (r2a) ──────────────────────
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
    import subprocess
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.split()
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
