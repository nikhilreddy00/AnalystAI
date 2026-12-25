"""Every read of untrusted bytes is bounded by the reader's child; a counter only refuses an
ordinary-but-too-big file early, in words (P58-39, 6c-fixes-1a-r2a). 5.8c's bounds counted proxies
(bytes, ratios, colons) and 1a's counted models of each parser; each review found a shape the model
missed. So this file checks:
- every parser call in the connectors is on an allow list naming its bound (a new one fails);
- each counter refuses the shape one past it, by its reason, and reads the shape at it;
- each shape a model was built for is refused by the child's limits (Linux: macOS has none)."""
from __future__ import annotations

import asyncio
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
        "too many cells (xlsx)"


def test_rows_openpyxl_fills_in_between_two_rows_are_counted(monkeypatch):
    """Two <row> elements, r=1 and r=5000: openpyxl yields the 4,998 rows between as empty and
    pandas pads every row to the widest (a 4.6 KB file built 5 M cells: plan debate)."""
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 100_000)
    rows = _table(2, 50) + '<row r="5000"><c r="A5000"><v>1</v></c></row>'
    assert _refused(xlsx([("Data", _sheet(rows), "visible")]), ".xlsx").detail == \
        "too many cells (xlsx)"


def test_a_cell_in_the_last_column_makes_every_row_that_wide():
    """Cells only in A and XFD: pandas builds 16,384 columns a row (U3)."""
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>{i}</v></c><c r="XFD{i}"><v>{i}</v></c></row>'
                   for i in range(1, 201))
    assert _refused(xlsx([("Data", _sheet(rows), "visible")]), ".xlsx").detail == \
        "too many columns (xlsx)"


def _named_by(book: bytes, n: int) -> bytes:
    """`book` with its one <sheet> element repeated n times, each naming the same part (R7)."""
    zin, out = zipfile.ZipFile(io.BytesIO(book)), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                one = '<sheet name="Data" sheetId="1" state="visible" r:id="rId1"/>'
                assert one in data.decode()
                data = data.decode().replace(one, "".join(
                    one.replace('"Data"', f'"S{k}"').replace('"1" state', f'"{k}" state')
                    for k in range(1, n + 1))).encode()
            zout.writestr(item, data)
    return out.getvalue()


def test_one_sheet_part_named_by_many_sheets_is_counted_once_a_sheet(monkeypatch):
    """R7: ten sheets naming one part; pandas parses the part once a name (all ten frames held:
    10 × 960 k cells read in 29 s with a budget a sheet). One budget across the sheets says it."""
    monkeypatch.setattr(cc, "_MAX_XLSX_CELLS", 100)   # one sheet: 10 × 4 = 40 cells
    book = _named_by(xlsx([("Data", _sheet(_table(10, 4)), "visible")]), 2)
    df, info = _read_bytes(book, ".xlsx")             # two names: 80, at most 100
    assert df.shape == (9, 4) and info["sheets"] == 2
    book = _named_by(xlsx([("Data", _sheet(_table(10, 4)), "visible")]), 10)
    assert _refused(book, ".xlsx").detail == "too many cells (xlsx)"


def test_a_sheet_written_in_utf16_is_counted_as_openpyxl_reads_it():
    """No `<row` bytes in UTF-16: a byte count sees nothing; the XML parser reads it (plan debate)."""
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>1</v></c><c r="XFD{i}"><v>1</v></c></row>'
                   for i in range(1, 50))
    part = _sheet(rows).replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16")
    assert _refused(xlsx([("Data", part, "visible")]), ".xlsx").detail == "too many columns (xlsx)"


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
    ("rows in another namespace (R2)", "read memory"), ("gap rows with no cells (R6)", "read memory")])
def test_what_openpyxl_builds_besides_the_rows_is_bounded_by_the_child(monkeypatch, where, ran_out):
    # the product's CPU limit: a lowered one ran out first on CI's slower runner (P58-77 recurrence;
    # these end in under 3 s on a fast machine)
    monkeypatch.setattr(cc, "_READ_DATA", _ATTACK_LIMIT)
    with pytest.raises(IngestionError) as e:
        asyncio.run(cc.read_untrusted(_attack(where), ".xlsx"))
    assert e.value.detail.removeprefix("read ") in ran_out.removeprefix("read ").split(" or ")


@LINUX
@pytest.mark.xdist_group("at_cap")
@pytest.mark.parametrize(("last", "read"), [("b", True), ("\U0001F600", False)],
                         ids=["ascii", "astral"])
def test_one_astral_character_widens_a_string_the_child_bounds_it(monkeypatch, last, read):
    """R9 (r2b, rebuilt from its row): CPython stores a string at the width of its widest
    character, so one astral character makes 40 M `a`s 160 MB, not 40. The same 38 MB stored
    workbook read +263 MB as ASCII and +645 MB with the one astral character (macOS, a fresh
    process): under the attack limit the first reads, the second is the child's to refuse.
    The U2 class (what openpyxl builds of shared strings), at four times the cost."""
    monkeypatch.setattr(cc, "_READ_DATA", _ATTACK_LIMIT)
    sheet = _sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>h</t></is></c></row>'
                   '<row r="2"><c r="A2" t="s"><v>0</v></c></row>')
    book = xlsx([("Data", sheet, "visible")], strings=["a" * 40_000_000 + last],
                compression=zipfile.ZIP_STORED)
    if read:
        df, _ = asyncio.run(cc.read_untrusted(book, ".xlsx"))
        assert len(df.iloc[0, 0]) == 40_000_001
    else:
        with pytest.raises(IngestionError) as e:
            asyncio.run(cc.read_untrusted(book, ".xlsx"))
        assert e.value.detail == "read memory"


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_nested_shared_strings_are_bounded_by_the_childs_cpu_limit(monkeypatch):
    """R12: 786 KB built 3.9 M strings (23 s); the CPU limit is lowered so the test is short."""
    monkeypatch.setattr(cc, "_READ_DATA", _ATTACK_LIMIT)
    monkeypatch.setattr(cc, "_READ_CPU", 5)
    with pytest.raises(IngestionError) as e:
        asyncio.run(cc.read_untrusted(_attack("nested strings (R12)"), ".xlsx"))
    assert e.value.detail == "read time"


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
    """`{}` a record has no `:` or `,`: 5.8c's count saw nothing (29 MB peaked at 1.84 GB, U6).
    As lines, the line count says it before any decode; in one array, each dict as it's built."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 100)
    assert _refused(b"{}\n" * 120, ".jsonl").detail == "too many cells (json lines)"
    assert _refused(b"[" + b"{}," * 119 + b"{}]", ".json").detail == "too many cells (json values)"


def test_records_count_with_their_own_dict(monkeypatch):
    """Records × (columns + 1): one key a record costs two cells' memory (341 B vs 172 B)."""
    monkeypatch.setattr(cc, "_MAX_JSON_CELLS", 40)
    assert _read_bytes(b"\n".join([b'{"a":1}'] * 20), ".jsonl")[0].shape == (20, 1)
    assert _refused(b"\n".join([b'{"a":1}'] * 21), ".jsonl").detail == \
        "too many cells (json values)"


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


def test_the_rest_api_source_counts_what_it_builds():
    """U22 (1b-3d-3: parsed in the reader's child, whose limits bound what no hook sees, R8):
    the objects each page builds, then one budget across the load's pages. The child's two
    parsers are called in this process (P58-137: mutmut measures them here)."""
    from connectors import api_connector as ac

    def page(body: bytes):
        return ac._page_target(body, ".json", key=None, followed=frozenset(), limit=100)[1]

    def too_many(call, *a, **k) -> bool:
        with pytest.raises(IngestionError) as e:
            call(*a, **k)
        return "more than 100 values" in e.value.user_message
    def empties(n: int) -> bytes:
        return b"[" + b",".join([b"{}"] * n) + b"]"
    assert page(empties(100))["records"] == 100   # at the bound (post-green audit: the old
    assert too_many(page, empties(101))           # 49-at-98 pinned it; 60 didn't)
    objects = empties(60)   # 60 objects built: under the bound
    assert page(objects)["records"] == 60
    assert too_many(page, b"[" + b",".join([b"{}"] * 200) + b"]")
    assert too_many(page, b'{"a":' * 60 + b"{}" + b"}" * 60)   # no separator: the objects
    assert page(b"[" + b",".join([b"[[[]]]"] * 30) + b"]")["records"] == 30   # R8: the child's
    assert too_many(ac._load_target, ac._framed(objects) + ac._framed(objects), ".json",
                    limit=100, cap=10**6)   # one budget across the pages
    frame, _ = ac._load_target(ac._framed(objects) + ac._framed(objects), ".json", limit=200,
                               cap=60)
    assert frame.shape == (60, 0)   # cut at the record cap before the frame is built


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
        asyncio.run(cc.read_untrusted(content, ".json"))
    assert e.value.detail == "read memory"


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_one_long_json_string_reads_or_is_refused_under_the_childs_limits():
    """R10: one 95 MB string, decoded twice (ours, then pandas'): 1.56 GB in process."""
    content = b'[{"a":"' + b"\\u00e9" * 15_000_000 + b'"}]'
    try:
        df, _ = asyncio.run(cc.read_untrusted(content, ".json"))
        assert df.shape == (1, 1)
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
    # R8: lists no object hook sees (one object built): only the separator count refuses them
    # (test review: turning it off at get_json went unseen)
    with pytest.raises(imports.ImportFailure) as e:
        asyncio.run(imports.get_json(_served(b'{"data":[' + b",".join([b"[[[]]]"] * 30) + b"]}"),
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


def test_a_line_the_sample_cuts_is_never_sampled_even_as_its_last_whole_count(monkeypatch):
    """r2a review: the cut line was dropped only when fewer than the sample's lines fit; a head
    holding exactly 200 lines kept its cut 200th (fewer fields: a lower delimiter score)."""
    width = cc._SAMPLE_CHARS // cc._SAMPLE_LINES + 7   # the 200th line runs past the head
    row = ",".join(["x" * 10] * (width // 11))
    sampled = []
    real = cc.csv.reader

    def spy(f, **kw):
        sampled.append(f.getvalue())
        return real(f, **kw)
    monkeypatch.setattr(cc.csv, "reader", spy)
    cc._layout("\n".join([row] * 400))
    lines = sampled[0].split("\n")
    assert all(line == row for line in lines) and len(lines) < cc._SAMPLE_LINES


def test_one_line_longer_than_the_sample_is_still_sampled():
    """A header past the sample's length is cut, never dropped: an empty sample would fall back
    to a comma silently (debate)."""
    line = ";".join(f"column_{i:05d}" for i in range(80_000))
    assert cc._layout(line + "\n" + line)[0] == ";"


# the two source guards (every parser call names its bound; untrusted bytes only in the child)
# are in tests/test_reader_guards.py: they read the sources, so mutmut's copy can't run them

# every format a file may be read as, with a shape one past its bound and the reason it is
# refused by (a format without one fails here: KeyError)
_PAST = {
    ".csv": (lambda: b"a,b\n" + b"1,2\n" * 30, {"_MAX_CELLS": 50}, "too many cells (csv)"),
    ".tsv": (lambda: b"a\tb\n" + b"1\t2\n" * 30, {"_MAX_CELLS": 50}, "too many cells (csv)"),
    ".json": (lambda: json.dumps([{"a": i} for i in range(30)]).encode(),
              {"_MAX_JSON_CELLS": 50}, "too many cells (json values)"),
    ".jsonl": (lambda: b"\n".join([b'{"a":1}'] * 30), {"_MAX_JSON_CELLS": 50},
               "too many cells (json values)"),
    ".xlsx": (lambda: xlsx([("Data", _sheet(_table(30, 2)), "visible")]),
              {"_MAX_XLSX_CELLS": 50}, "too many cells (xlsx)"),
    ".parquet": (lambda: _parquet(30), {"_MAX_CELLS": 50}, "too many cells (parquet)"),
}


def _parquet(rows: int) -> bytes:
    buf = io.BytesIO()
    pd.DataFrame({"a": range(rows), "b": range(rows)}).to_parquet(buf)
    return buf.getvalue()


def test_an_ordinary_workbook_unpacking_past_the_total_is_refused_from_the_zip(monkeypatch):
    """r2b (Q3): _MAX_UNPACKED refuses an ordinary compressible workbook from the sizes the zip
    declares, in 0 s, where the cell count would take its 8-16 s to say it (full size: a 65 MB
    workbook of 30 M zeros, tests/test_perf.py). Here the total is lowered to 1 MiB."""
    book = xlsx([("Data", _sheet(_table(2_000, 10)), "visible")])
    unpacked = sum(p.file_size for p in zipfile.ZipFile(io.BytesIO(book)).infolist())
    monkeypatch.setattr(cc, "_MAX_UNPACKED", unpacked)
    assert _read_bytes(book, ".xlsx")[0].shape == (1_999, 10)   # at the total
    monkeypatch.setattr(cc, "_MAX_UNPACKED", unpacked - 1)
    assert _refused(book, ".xlsx").detail == "workbook too large (unpacked)"


def test_a_zip_packed_past_a_workbooks_ratio_is_refused_from_its_sizes():
    """The 200× packing check (a zip check, not a counter: user, r2b): real sheet XML packs
    7-24 times, a bomb ~1000. 64 MB of one byte packs to ~64 KB: refused before any part is
    read, under the total."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"0" * (64 * 2**20))
    assert len(buf.getvalue()) < 2**20
    assert _refused(buf.getvalue(), ".xlsx").detail == "workbook too large (packing)"


@pytest.mark.parametrize("suffix", sorted(UPLOAD_SUFFIXES))
def test_every_format_is_refused_one_past_its_bound(monkeypatch, suffix):
    build, bounds, reason = _PAST[suffix]
    for name, value in bounds.items():
        monkeypatch.setattr(cc, name, value)
    assert _refused(build(), suffix).detail == reason


# ── Column names: one bound on their total, in the shared load path (P58-86 (c), 1b-1) ──────────
# Measured before the bound (1b-1, _read_bytes on main): every format admitted any name length (a
# single 5 MB name in CSV, JSON and parquet; 10,000 × 400 = 4 M characters). The widest ORDINARY
# headers, the must-pass below: 10,000 columns × 100 characters (1.00 M, the layout sample's own
# assumption, csv_connector._SAMPLE_CHARS), the same in CJK (1.03 M), a 300-question survey export
# whose headers are the questions (2,000 characters each: 0.60 M).

def _csv(names: list[str], rows: int = 3) -> bytes:
    return (",".join(names) + "\n" + "\n".join(",".join("1" for _ in names)
                                               for _ in range(rows)) + "\n").encode()


def _wide(width: int, fill: str = "x", n: int = 10_000) -> list[str]:
    return [f"c{i:05d}".ljust(width, fill) for i in range(n)]


_ORDINARY_HEADERS = {
    "10,000 × 100": _wide(100),
    "10,000 × 100 CJK": _wide(100, "列"),
    "survey 300 × 2,000": [f"Q{i:03d} " + "How much do you agree with this statement? " * 46
                           for i in range(300)],
}


@pytest.mark.parametrize("label", sorted(_ORDINARY_HEADERS))
def test_the_widest_ordinary_headers_read_in_every_format(label):
    """Must-pass, committed before the bound: each ordinary wide header reads as CSV, JSON lines
    and parquet, through the child as an upload is read."""
    names = _ORDINARY_HEADERS[label]
    pq = io.BytesIO()
    pd.DataFrame([[1] * len(names)] * 3, columns=names).to_parquet(pq)
    for content, suffix in ((_csv(names), ".csv"), (pq.getvalue(), ".parquet"),
                            ((json.dumps(dict.fromkeys(names, 1)) + "\n").encode() * 3, ".jsonl")):
        df, _ = asyncio.run(cc.read_untrusted(content, suffix))
        assert list(df.columns) == names, suffix


_NAMES_WORDS = ("The column names add up to more than 2 million characters, past what can be read. "
                "Shorten the headers, or upload fewer columns.")


def test_column_names_past_their_total_are_refused_in_words_at_it_they_read():
    """The bound (2 Mi characters, 2x the widest ordinary header above), in normalize_frame, the
    one load rule every source ends in. Ordinary but too big: 10,000 columns of 256-character
    names (2.56 M) is refused by an upload (the child) in its words; at exactly the total it
    reads. A single 5 MB name is refused the same way."""
    at = _wide(209)
    at[0] = at[0].ljust(209 + 2 * 2**20 - 209 * 10_000, "x")
    assert sum(map(len, at)) == 2 * 2**20
    assert asyncio.run(cc.read_untrusted(_csv(at), ".csv"))[0].shape[1] == 10_000
    for names in (_wide(256), ["a" * 5_000_000, "b"]):
        with pytest.raises(IngestionError) as e:
            asyncio.run(cc.read_untrusted(_csv(names), ".csv"))
        assert (e.value.detail, e.value.user_message) == ("column names too long", _NAMES_WORDS)


def test_json_keys_are_column_names_as_written_never_parsed_as_dates():
    """Found by the name bound's plants (1b-1): pandas' read_json ran dateutil over every key
    (convert_axes): a wide monthly export's keys became Timestamps ("2024-01-01 00:00:00", the
    CSV of the same table keeps "2024-01-01"), and one long key spent minutes of CPU there
    before any bound saw it (refused as "read time", never in the names' words)."""
    months = json.dumps([{"2024-01-01": 5, "2024-02-01": 7}] * 2).encode()
    assert list(_read_bytes(months, ".json")[0].columns) == ["2024-01-01", "2024-02-01"]
    with pytest.raises(IngestionError) as e:
        asyncio.run(cc.read_untrusted(json.dumps([{"a" * 2_200_000: 1, "b": 2}]).encode(),
                                      ".json"))
    assert e.value.user_message == _NAMES_WORDS


def test_a_source_read_in_the_api_process_is_held_to_the_same_name_total(monkeypatch):
    """The same rule where a source isn't read in the child (Sheets, the REST API, SQL: their
    load() runs normalize_frame in the parent): a Sheet of 10,000 × 256-character headers."""
    from connectors.sheets_connector import SheetsConnector
    from orchestrator.state import ConnectorConfig, ConnectorType
    sheet = SheetsConnector(ConnectorConfig(type=ConnectorType.SHEETS, spreadsheet_id="s"))

    async def read():
        return pd.DataFrame([[1] * 10_000], columns=_wide(256))
    monkeypatch.setattr(sheet, "_read", read)
    with pytest.raises(IngestionError) as e:
        asyncio.run(sheet.load())
    assert e.value.user_message == _NAMES_WORDS


