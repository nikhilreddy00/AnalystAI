"""
File connector: CSV, TSV, Excel (.xlsx), JSON and Parquet uploads.
One reader for every format (`_read_bytes`): encoding, delimiter, report-title rows, decimal comma
and total footers are detected, and how the file was read is kept on `read_info` for the source
evidence. A file that can't be read as a table raises IngestionError, never loads silently wrong.

The bound rule (P58-39, 6c-fixes-1a-r2a): every read of untrusted bytes runs in a child process
whose memory and CPU the OS bounds (`read_untrusted`); anything the child can't finish (a limit, an
abort, a bug) is a refusal, said by what ran out. A counter only exists to refuse an ordinary but
too-big file early, in words that say what to do. Linux only: macOS enforces neither limit. A
resource boundary, not a privilege sandbox. A caller reading untrusted bytes any other way fails
`tests/test_parser_bounds.py`.
"""

from __future__ import annotations

import csv
import asyncio
import collections
import contextlib
import contextvars
import errno
import fcntl
import io
import json
import logging
import multiprocessing
import multiprocessing.forkserver
import os
import pickle  # nosec B403: only the reader's own child's results (read_untrusted)
import re
import signal
import sys
import tempfile
import threading
import time
import weakref
import zipfile
import zlib
from collections import Counter
from pathlib import Path

import chardet
import pandas as pd
import pyarrow as pa
from pandas.io.excel._openpyxl import OpenpyxlReader

from agents.errors import IngestionError
from connectors.base import (_MAX_JSON_VALUES, DataConnector, JsonTooLarge, bounded_json,
                             exact_whole_numbers, normalize_frame)

logger = logging.getLogger(__name__)

# Path traversal guard: only files inside <repo>/uploads/ may be loaded.
# Resolved once at import time so symlink games can't bypass the check at request time.
_UPLOADS_DIR = (Path(__file__).resolve().parent.parent / "uploads").resolve()


def user_upload_dir(uid: str) -> Path:
    """Each user's uploads live in uploads/<uid>/ (audit B2: the folder used to be shared)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(uid)) or "_"
    return _UPLOADS_DIR / safe


def check_upload_owner(raw_path: str | None, uid: str) -> str | None:
    """None if `raw_path` is inside the caller's upload folder, else the reason it isn't."""
    if not raw_path:
        return "no file_path"
    try:
        Path(raw_path).resolve().relative_to(user_upload_dir(uid).resolve())
    except ValueError:
        return "file is not one of your uploads"
    except RuntimeError:   # 3.11's resolve() on a symlink loop (1b-3d-2: was a 500)
        return "the upload can't be opened (a link)"
    return None


def _link_refused() -> IngestionError:
    return IngestionError("upload unreadable (a link)", "The file behind this dataset can't be "
                          "opened. Upload it again to continue.")


def _validate_upload_path(raw_path: str) -> Path:
    """Resolve `raw_path` and confirm it lives inside the uploads directory. The refusal names no
    server path (1b-3d-2 doubt review: it reached a log the user's words came from)."""
    try:
        candidate = Path(raw_path).resolve()
    except RuntimeError:   # 3.11: a symlink loop (1b-3d-2: was our 500)
        raise _link_refused() from None
    try:
        candidate.relative_to(_UPLOADS_DIR)
    except ValueError as exc:
        raise ValueError("file_path must be inside the uploads directory.") from exc
    return candidate


_DELIMITERS = (",", ";", "\t", "|")
# Unambiguous comma-decimals only: "1,234" is a US thousand, so 3 digits after a lone comma
# don't count.
_EU_NUMBER_RE = re.compile(r"^-?\d{1,3}(?:\.\d{3})+,\d+$|^-?\d+,\d{1,2}$")
_US_DECIMAL_RE = re.compile(r"^-?\d+\.\d+$")
_FOOTER_RE = re.compile(r"^\s*(?:grand\s+)?totals?\b", re.I)
# A padded quantity ("050" units) is a number, never a code: the leading-zero rule skips it.
_MEASURE_HEADER_RE = re.compile(r"(?:^|[^a-z])(?:qty|quantity|units?|amount|count|total|price|cost|"
                                r"score|weight|hours|days|minutes|sales|revenue)(?:$|[^a-z])", re.I)
_CODE_HEADER_RE = re.compile(r"(?:^|[^a-z])(?:code|id|no|nr|ref|key)$", re.I)   # unit_code "007"
_SAMPLE_LINES = 200
_SAMPLE_CHARS = 1_000_000   # the whole sample: 10,000 columns of 100 characters


def _decode(content: bytes) -> tuple[str, str]:
    """(text, encoding). UTF-8 first (a BOM is dropped), UTF-16 by its BOM, then chardet's
    guess, then cp1252, which reads every Western export."""
    if not content.strip():
        raise IngestionError("empty file", "The file is empty.")
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16"), "utf-16"
    if b"\x00" in content[:4096]:
        raise IngestionError("binary content", _NOT_A_TABLE)
    try:
        return content.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        pass
    guess = chardet.detect(content[:50_000])["encoding"]
    for enc in (guess, "cp1252", "latin-1"):
        try:
            text = content.decode(enc) if enc else None
        except (UnicodeDecodeError, LookupError):
            continue
        if text is not None:
            return text, enc.lower()
    raise IngestionError("undecodable", _NOT_A_TABLE)


UPLOAD_SUFFIXES = {".csv", ".xlsx", ".tsv", ".json", ".jsonl", ".parquet"}   # .xls: XLS_REFUSAL
# 5.8c, measured as the process: a 100 MB long-narrow CSV peaks at 1.3 GB and reads in ~5 s;
# 150 MB needs 1.8 GB. Each read is bounded by its child (read_untrusted: 2.5 GiB of data).
MAX_UPLOAD_MB = 100
XLS_REFUSAL = ("Old .xls workbooks aren't supported. Save the file as .xlsx (Excel → Save As) "
               "and upload it again.")
_NOT_A_TABLE = ("This file can't be read as a table. Upload a CSV, TSV, Excel (.xlsx), JSON or "
                "Parquet file.")


_HEADS = [1 << k for k in range(16, 64, 2)]   # 64 KiB, then ×4 a time: the last is past any text


def _first_lines(text: str, n: int) -> list[str]:
    """`text.splitlines()[:n]` without splitting the whole text (5.8c: 520 MB of line strings
    at 250 MB, to sample 200 lines). A head holding more than n lines has its first n whole,
    whatever its cut splits (a \\r\\n, a character)."""
    for size in _HEADS:   # a fixed list, never a loop that could run on
        lines = text[:size].splitlines()
        if len(lines) > n or size >= len(text):
            return lines[:n]
    return []   # never: the last head is past any text


def _layout(text: str) -> tuple[str, int, str]:
    """(delimiter, header line index, decimal mark) from the first lines, parsed as CSV (quoted
    fields may span lines). The delimiter splits most rows into the same number of fields. The
    header is the first row unless it is narrower than 3/4 of the table: then report titles sit
    above it ("Acme, Inc." splits into 2 fields of 8). A decimal comma is assumed when the delimiter isn't a
    comma and unambiguous comma-decimals ("129,90", "1.249,00") outnumber dot-decimals."""
    # the sample bounded as a whole, before any line is split: csv.reader builds every field of
    # it, once per delimiter (a 50 MB line was 25M strings: hardening review; 200 lines each cut
    # at 1 M characters still peaked at 3.6 GB: U4). A last line the cut split is left out unless
    # it is the only one (an empty sample would fall back to a comma unsaid: debate)
    head = text[:_SAMPLE_CHARS]
    # one line more than sampled: if the head holds it, the first _SAMPLE_LINES are whole; if not,
    # the head's last line is the one the cut split (r2a review: kept when it was the 200th)
    lines = _first_lines(head, _SAMPLE_LINES + 1)
    if len(lines) <= _SAMPLE_LINES and len(head) < len(text) and len(lines) > 1:
        lines = lines[:-1]
    lines = lines[:_SAMPLE_LINES]
    sample = "\n".join(lines)
    best: tuple = (False, 0.0, 0)
    sep, rows = ",", []
    for d in _DELIMITERS:
        reader = csv.reader(io.StringIO(sample), delimiter=d)
        parsed = []
        try:
            for r in reader:
                parsed.append((reader.line_num, r))   # physical lines read so far
        except csv.Error:
            continue
        counts = [len(r) for _, r in parsed if r]
        if not counts:
            continue
        width = Counter(counts).most_common(1)[0][0]
        score = (width > 1, round(sum(c == width for c in counts) / len(counts), 2), width)
        if score > best:
            best, sep, rows = score, d, parsed
    width = best[2]
    filled = [(end, sum(bool(c.strip()) for c in r), r) for end, r in rows]
    first = next((i for i, (_, n, _) in enumerate(filled) if n), 0)
    header = first
    if filled and filled[first][1] < 0.75 * width:   # narrower than the table: a report title
        header = next((i for i, (_, n, _) in enumerate(filled) if n >= 0.75 * width), first)
    # Lines to skip: those read before the header row (a quoted row may span several).
    line = filled[header - 1][0] if header else 0
    cells = [c.strip() for _, _, r in filled[header + 1:] for c in r]
    eu = sum(bool(_EU_NUMBER_RE.match(c)) for c in cells)
    us = sum(bool(_US_DECIMAL_RE.match(c)) for c in cells)
    return sep, line, "," if sep != "," and eu > us else "."


_LINE_END = re.compile(r"\r\n|\n|\r")


# unrolled and possessive (*+, Python 3.11): no backtracking state kept per character or per
# repetition (hardening audit: the alternation form held 1.3 GB on a 10 MB unclosed quote; the
# automated review: a long run of "" escapes grew the plain unrolled form's state)
_QUOTED_FIELD = re.compile(r'"[^"]*+(?:""[^"]*+)*+"')


def _record_fields(text: str, sep: str, pos: int) -> tuple[int, int]:
    """(how many fields the record at `pos` has, where the next record starts), field by field
    as pandas reads them, stopping one past the cap: no field is built, so a 50 MB row costs a
    scan, never its millions of strings. A quote opens a quoted field only at the field's start
    (mid-field it is a character: `a"b,c` is two fields), and a quoted field, which may hold the
    delimiter or a newline, ends at its closing quote; an unclosed one is one field to the end,
    as pandas reads it (automated reviews of the hardening: a free-floating quote token let
    `a"b,…` count as one field while pandas built millions)."""
    rest = re.compile(rf"[^{re.escape(sep)}\r\n]*")
    fields = 1
    while fields <= _MAX_COLUMNS:
        if text.startswith('"', pos):
            if not (m := _QUOTED_FIELD.match(text, pos)):
                return fields, len(text)
            pos = m.end()
        pos = rest.match(text, pos).end()
        if not text.startswith(sep, pos):
            end = _LINE_END.match(text, pos)
            return fields, end.end() if end else len(text)
        fields, pos = fields + 1, pos + len(sep)
    return fields, len(text)


def _header_fields(text: str, sep: str, skip: int) -> int:
    """How many fields the header row has, past `skip` lines (see `_record_fields`)."""
    pos = 0
    for _ in range(skip):
        if not (end := _LINE_END.search(text, pos)):
            return 0
        pos = end.end()
    return _record_fields(text, sep, pos)[0]


def _widest_record(text: str, sep: str) -> int:
    """Past the cap if any record is (else 0): pandas tokenizes every field of a row wider than
    its header and then drops the extra ones (2.5 s a MB: one 50 MB line of commas under a
    two-column header held a worker for minutes). C-speed where it can be, exact where it must:
    - fewer delimiters in the whole text than the cap: no record can be wide;
    - no quote anywhere: a record is a line (as pandas ends one: never str.splitlines, which ends
      lines at \\x1c and U+2028), and only a line at least the cap long can be wide: found by a
      regex, never by splitting the file (550 MB for 46 MB of short lines: security review);
    - quotes: a quoted newline joins short lines into one record (1.6 GB proven: test analyst),
      so records holding a quote are counted field by field, quote-free lines skipped whole.
    ponytail: a large file quoted throughout pays a Python step per field (~1 s a 10 MB)."""
    if text.count(sep) < _MAX_COLUMNS:
        return 0
    # anchored at a line's start: unanchored, finditer retried from every character of a line
    # just short of the cap, O(L²) a line (audit pass 2: ~25 CPU minutes, GIL held, at 50 MB)
    long_line = re.compile(rf"(?<![^\r\n])[^\r\n]{{{_MAX_COLUMNS},}}")
    if '"' not in text:
        wide = any(m.group().count(sep) >= _MAX_COLUMNS for m in long_line.finditer(text))
        return _MAX_COLUMNS + 1 if wide else 0
    quote_free_lines = re.compile(r'(?:[^"\r\n]*+(?:\r\n|\n|\r))++')   # possessive: no state
    # kept per line (automated review: millions of short lines then a quote)
    pos = 0
    while pos < len(text):
        if (run := quote_free_lines.match(text, pos)) is not None and run.end() > pos:
            if any(m.group().count(sep) >= _MAX_COLUMNS
                   for m in long_line.finditer(text, pos, run.end())):
                return _MAX_COLUMNS + 1
            pos = run.end()
            continue
        fields, pos = _record_fields(text, sep, pos)
        if fields > _MAX_COLUMNS:
            return fields
    return 0


def _read_text_table(content: bytes, suffix: str) -> tuple[pd.DataFrame, dict]:
    text, encoding = _decode(content)
    if sum(ch < " " and ch not in "\t\r\n" for ch in text[:4096]) > 40:   # control bytes: not text
        raise IngestionError("binary content", _NOT_A_TABLE)
    sep, header, decimal = _layout(text)
    if suffix == ".tsv" and sep != "\t" and "\t" in text[:4096]:
        sep = "\t"
    # the header the read below will take (its delimiter, past its preamble, quotes honoured),
    # counted first, stopping at the cap: millions of columns would exhaust memory in the full
    # read (5.8b), and a header read with pandas built them all before the count (hardening)
    # Each counter's refusal has its own detail (r2b, Q3): a test of one counter can't pass on
    # another's; the user's words are shared
    width = _header_fields(text, sep, header)
    if width > _MAX_COLUMNS:
        raise IngestionError("too many columns (csv header)", _TOO_MANY_COLUMNS)
    if _widest_record(text, sep) > _MAX_COLUMNS:
        raise IngestionError("too many columns (csv record)", _TOO_MANY_COLUMNS)
    # lines × header width, or the delimiters (a row wider than its header): at least the cells
    # the parse builds (a quoted newline or delimiter only adds to the count)
    lines = max(text.count("\n"), text.count("\r"))
    if max(lines * width, text.count(sep) + lines) > _MAX_CELLS:
        raise IngestionError("too many cells (csv)", _TOO_MANY_CELLS)
    # Codes written with a leading zero (ZIP 02134, account 00731) are text: read as numbers they
    # lose the zero for good; and long whole numbers (ids past 2**53) a blank turns into rounded
    # floats. Only when the file has either, the columns are re-read as text (below).
    long_digits = re.search(r"\d{16,}", text) is not None
    as_text_needed = long_digits or re.search(rf"(?:^|{re.escape(sep)})\s*\"?0\d", text, re.M)
    del text   # 5.8c: the decoded copy is let go before the parse, not held through it
    # pandas reads the bytes with the codec _decode chose, never io.StringIO(text): StringIO
    # widens the text to 4 bytes a character (5.8c: +720 MB at a 250 MB file). A UTF-8 BOM
    # needs no "utf-8-sig": pandas' parser drops it (the mutation gate: the two read the same)
    codec = encoding
    try:
        # index_col=False: a trailing delimiter must not turn the first column into the index.
        df = pd.read_csv(io.BytesIO(content), encoding=codec, sep=sep, skiprows=header,
                         decimal=decimal, index_col=False, low_memory=False)
    except pd.errors.ParserError as exc:
        raise IngestionError(f"parse error: {exc}",
                             "The file's rows don't line up into columns. Check that it is a plain "
                             "table with one header row.") from exc
    except pd.errors.EmptyDataError as exc:
        raise IngestionError("no columns", "The file is empty.") from exc
    info = {"format": suffix.lstrip("."), "encoding": encoding, "delimiter": sep,
            "decimal": decimal, "header_line": header + 1, "notes": []}
    if as_text_needed:
        try:
            as_text = pd.read_csv(io.BytesIO(content), encoding=codec, sep=sep, skiprows=header,
                                  index_col=False,
                                  dtype=str, low_memory=False)
        except (pd.errors.ParserError, ValueError):   # the first read worked: keep its types
            as_text = pd.DataFrame(columns=df.columns)
        def code_like(t: pd.Series) -> bool:   # 00731, 02134: one width, 1 in 10 zero-padded
            t = t.dropna().str.strip()
            if not (len(t) > 0 and t.str.fullmatch(r"\d+").all() and t.str.len().nunique() == 1
                    and t.str.match(r"0\d").mean() >= 0.1):
                return False
            # 01..12 months, 00..31 days and 0930 / 1400 times are numbers written padded
            return not (t.str.len().iloc[0] == 2 and t.astype(int).max() <= 31) and not (
                t.str.len().iloc[0] == 4 and (t.astype(int) % 100 < 60).all()
                and (t.astype(int) // 100 < 24).all())
        zeros = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])
                 and not (_MEASURE_HEADER_RE.search(str(c)) and not _CODE_HEADER_RE.search(str(c)))
                 and code_like(as_text[c])]
        for col in zeros:
            df[col] = as_text[col].str.strip()
        if zeros:
            info["notes"].append(f"Kept as text (leading zeros): {', '.join(map(str, zeros[:5]))}.")
        for col in df.columns if long_digits else ():
            if col not in zeros and not pd.api.types.is_integer_dtype(df[col]) and \
                    (exact := exact_whole_numbers(as_text[col])) is not None:
                df[col] = exact
    if header:
        info["notes"].append(f"Skipped {header} line{'s' * (header != 1)} above the header "
                             "(a report title).")
    if decimal == ",":   # "1.249,00": a thousands dot read_csv's decimal mark can't take
        for col in df.columns:
            s = df[col]
            if pd.api.types.is_string_dtype(s) and s.dropna().astype(str).str.match(_EU_NUMBER_RE).all() \
                    and s.notna().any():
                df[col] = pd.to_numeric(s.str.replace(".", "", regex=False)
                                        .str.replace(",", ".", regex=False))
    if len(df) and isinstance(df.iloc[-1, 0], str) and _FOOTER_RE.match(df.iloc[-1, 0]) \
            and df.iloc[-1, 1:].isna().mean() >= 0.5:
        df = df.iloc[:-1].copy()
        for col in df.select_dtypes("float").columns:   # the total's blanks made ints float
            if df[col].notna().all() and (df[col] % 1 == 0).all():
                df[col] = df[col].astype("int64")
        info["notes"].append("Dropped the last row: a report total, not a record.")
    return df, info


# What a file may expand to when read (5.8b: uploads and share links): a workbook is a zip that
# openpyxl unpacks whole, so a 50 MB upload could declare gigabytes; a CSV header could name
# millions of columns. zipfile never unpacks a part past its declared size, so the declared
# sizes are a real bound.
# Unpacked: 1000 MB (sheet XML packs 5 to 10 times: Excel's 1,048,576 rows of 8 columns is a 49 MB
# workbook unpacking to 419 MB, read in 35 s at 1.0 GB, measured 5.8c; 5.8b review: 150 MB refused
# 20-30 MB workbooks); a bomb packs a thousand times. Its own number, never a multiple of the
# upload cap: 5.8c's cap rise would have let a bomb declare 2 GB (red-team).
_MAX_UNPACKED, _MAX_COLUMNS = 1000 * 2**20, 10_000
# Cells (rows × columns) a read may build: the bytes cap alone doesn't bound one (5.8c measured: a
# 100 MB CSV of single digits is 52M cells and peaked at 2.49 GB; 25M cells stays near 1.2 GB)
_MAX_CELLS = 25_000_000
_TOO_MANY_CELLS = (f"The file has more than {_MAX_CELLS // 1_000_000} million cells (rows × "
                   "columns), past what can be read. Upload fewer rows or columns.")
_TOO_MANY_COLUMNS = f"The file has more than {_MAX_COLUMNS:,} columns, past what can be read."
# cells a JSON read builds: the bound every JSON the connectors parse shares (bounded_json, its
# measurements)
_MAX_JSON_CELLS = _MAX_JSON_VALUES
_TOO_MANY_JSON_CELLS = _TOO_MANY_CELLS.replace(f"{_MAX_CELLS // 1_000_000} million",
                                               f"{_MAX_JSON_CELLS // 1_000_000} million")
# a parquet file's decoded data (5.8c measured: its 4M-row, 8-column file decodes to ~280 MB and
# peaks at 1.3 GB read; 30 strings of 10 MB, 300 MB, peaked at 1.05 GB)
_MAX_PARQUET_UNPACKED = 400 * 2**20
_PARQUET_TOO_LARGE = (f"The file unpacks to more than {_MAX_PARQUET_UNPACKED // 2**20} MB, past "
                      "what can be read.")
_MAX_NESTED_VALUES = 2_000_000   # values inside list or struct columns (3M read at 431 MB)
# what pyarrow raises on a damaged file (ArrowInvalid, a corrupt page's OSError); anything else, a
# MemoryError or a bug of ours, is not said as "not a table" (U19: `except Exception` said both)
# (KeyError, TypeError: pyarrow's to_pandas on the footer's pandas metadata, which the uploader
# writes: silent-failure review, a 500 once narrowed without them)
_PARQUET_ERRORS = (pa.ArrowException, OSError, ValueError, KeyError, TypeError)


def _not_a_table(exc: Exception, kind: str) -> IngestionError:
    """A parser's exception on a damaged file, said as no table; the same type raised by this
    module's own code is a bug, re-raised as one (silent-failure review: an allow list of
    KeyError and TypeError also caught ours). Decided by the frame that raised it."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    if tb is not None and tb.tb_frame.f_code.co_filename == __file__:
        raise RuntimeError(f"{kind} reader") from exc
    return IngestionError(f"{kind}: {type(exc).__name__}", _NOT_A_TABLE)


class _TooWide(Exception):
    pass


_NOT_RECORDS = "The JSON isn't a list of records (one object per row, or one per line)."


def _json_records(content: bytes) -> bool:
    """Whether a JSON file is JSON Lines (else one array), once it is known to be records, the
    only shape read (an allow list, 5.8c: three review passes each found a shape past the last
    count, a dict of columns and arrays of arrays among them): a top-level array of objects, or
    one object a line. Its cells are counted first, records × columns (a frame has a column per
    flattened path any record has: 20k one-key records were 20k × 20k, 78 s and 4 GB). Each
    object becomes the set of its flattened paths (a nested {"x": 1} under "a" is a_x: review 4,
    bare names undercounted), interned so equal records share one; every object's paths join
    one set, a bound above the columns. Anything else is refused here, never left to a reader
    that accepts more than was counted."""
    paths: set[str] = set()
    interned: dict[frozenset, frozenset] = {}

    def hook(pairs):   # counted by bounded_json before it is called
        own = set()
        for k, v in pairs:
            for p in ([f"{k}_{c}" for c in v] if isinstance(v, frozenset) else [k]):
                # the same name shared, never built again. A name's length isn't counted: no
                # ordinary file has a long one, and long keys nested deep (security review 5)
                # are bounded by the reader's child (r2b, Q3: _MAX_PATH deleted)
                p = sys.intern(p)
                own.add(p)
                paths.add(p)   # the cap as each path is added, never after (review 6)
                if len(paths) > _MAX_COLUMNS:
                    raise _TooWide
        own = frozenset(own)
        return interned.setdefault(own, own)

    try:
        text = content.decode("utf-8")
        try:   # every object and value counted as the decoder builds it (bounded_json, U6)
            # no separator count: it miscounted text inside strings (R13); the child bounds memory
            top, lines = bounded_json(_MAX_JSON_CELLS, hook, count_separators=False)(text), False
            if isinstance(top, frozenset):   # one object: a JSON Lines file of one record
                top, lines = [top], True
            elif not isinstance(top, list):
                raise IngestionError("json shape", _NOT_RECORDS)
        except ValueError:   # JSON Lines: a record a line, each counted
            paths.clear()   # the failed whole-text read counted its first record: start again
            # a record a line, each at least its own dict: more lines than the bound can't read,
            # said before 8 M lines are decoded one at a time (`{}` lines: 6.7 s CPU, measured)
            if text.count("\n") > _MAX_JSON_CELLS:
                raise IngestionError("too many cells (json lines)", _TOO_MANY_JSON_CELLS)
            decode, top, lines, pos = (bounded_json(_MAX_JSON_CELLS, hook, count_separators=False),
                                       [], True, 0)
            while pos < len(text):   # lines end at \n only (U+2028 is a character in JSON)
                end = text.find("\n", pos)
                end = len(text) if end < 0 else end
                if (line := text[pos:end]).strip():
                    top.append(decode(line))
                    if not isinstance(top[-1], frozenset):   # never build the rest (debate)
                        raise IngestionError("json shape", _NOT_RECORDS)
                pos = end + 1
    except JsonTooLarge:
        raise IngestionError("too many cells (json values)", _TOO_MANY_JSON_CELLS) from None
    except _TooWide:
        raise IngestionError("too many columns (json paths)", _TOO_MANY_COLUMNS) from None
    # not JSON, not UTF-8 (JSON's own encoding), or nested past the parser's depth (a 500 before)
    except (ValueError, RecursionError) as exc:
        raise IngestionError("json", _NOT_RECORDS) from exc
    if not top or any(not isinstance(r, frozenset) for r in top):
        raise IngestionError("json shape", _NOT_RECORDS)
    # a column a path, and a dict a record: `{"a":1}` costs 341 B a record, `{}` 172 B (U6)
    if len(top) * (len(paths) + 1) > _MAX_JSON_CELLS:
        raise IngestionError("too many cells (json records)", _TOO_MANY_JSON_CELLS)
    return lines


# Not a counter but a check that the zip is a workbook's (user, r2b): real sheet XML packs 7-24
# times (measured r2b: zeros 16.9, flags 15.3, one text everywhere 23.8, Excel's own 18.4); a
# bomb ~1000. It reads only the sizes the zip declares (zipfile never unpacks past them), so it
# models no parser, and refuses in 0 s a 0.9 MB file that otherwise takes the reader's child to
# its memory limit (3.3 GB with no limit, 5 s CPU), holding the read gate meanwhile.
_MAX_RATIO, _RATIO_FROM = 200, 10 * 2**20   # a part over 10 MB packed more than 200 times


def _readable_size(content: bytes, suffix: str) -> None:
    if suffix == ".xlsx":
        try:
            parts = zipfile.ZipFile(io.BytesIO(content)).infolist()
        # a broken file's every way of failing to open (5.8b audit: a part's version raised
        # NotImplementedError past the check: a 500 for the user's file)
        except (zipfile.BadZipFile, NotImplementedError, ValueError, OSError, EOFError) as exc:
            raise _not_a_table(exc, "excel") from exc
        # the total sized to real workbooks, and the packing of each large part and of the whole
        # to real XML's (5-10x; a bomb packs ~1000x: 5.8b security review of the raised total;
        # the whole too: a bomb spread over parts under 10 MB each, automated review of the push)
        unpacked, packed = (sum(p.file_size for p in parts), sum(p.compress_size for p in parts))
        too_large = ("The workbook unpacks to more than "
                     f"{_MAX_UNPACKED // 2**20} MB, past what can be read.")
        if unpacked > _MAX_UNPACKED:   # a counter: an ordinary compressible workbook at the cap
            raise IngestionError("workbook too large (unpacked)", too_large)
        if any(p.file_size > _RATIO_FROM and p.file_size > _MAX_RATIO * max(p.compress_size, 1)
               for p in parts) or (unpacked > _RATIO_FROM and unpacked > _MAX_RATIO * max(packed, 1)):
            raise IngestionError("workbook too large (packing)", too_large)
        # no count of parts (r2b, Q3: no ordinary workbook nears 10,000; the child bounds the rest)
        if any(p.filename.startswith("/") or ".." in p.filename for p in parts):
            raise IngestionError("workbook parts", "The workbook's parts aren't an Excel "
                                 "workbook's. Save it again from Excel and upload that.")
    if suffix == ".parquet":   # its footer declares rows and columns: read before any data
        from memory.session_data import parquet_file
        try:   # the footer's every field read here: a damaged one decodes as it is read
            meta = parquet_file(content).metadata   # (a path's UTF-8: silent-failure review)
            groups = [meta.row_group(i) for i in range(meta.num_row_groups)]
            # values: a list column's every element counts (security review of WP1: rows ×
            # columns missed a nested column). Its unpacked size is measured as it is read.
            chunks = [g.column(j) for g in groups for j in range(g.num_columns)]
            values = sum(c.num_values for c in chunks)
            # under a list or struct: each value a Python object once read (security review 2)
            nested = sum(c.num_values for c in chunks if "." in c.path_in_schema)
            declared = sum(c.total_uncompressed_size for c in chunks)
        except MemoryError:   # pyarrow's ArrowMemoryError is one: never "not a table" (U19)
            raise
        except (*_PARQUET_ERRORS, UnicodeDecodeError) as exc:   # a corrupt file
            raise _not_a_table(exc, "parquet") from exc
        if max(values, meta.num_rows * meta.num_columns) > _MAX_CELLS:
            raise IngestionError("too many cells (parquet)", _TOO_MANY_CELLS)
        if nested > _MAX_NESTED_VALUES:   # embeddings: 10 k rows × 384 floats
            raise IngestionError("too many cells (parquet nested)", _TOO_MANY_CELLS)
        # the footer's unpacked size, before any page is decoded (security review 2: plain,
        # compressed text decoded before _read_parquet measured it). ponytail: a page header
        # that disagrees with its footer isn't caught; pyarrow sizes a page by its header.
        if declared > _MAX_PARQUET_UNPACKED:
            raise IngestionError("parquet too large (footer)", _PARQUET_TOO_LARGE)
    # A CSV's width is checked once, exactly, as the reader takes its header (_read_text_table).
    # 5.8b's cheap per-line gate counted raw delimiters, quotes included, and refused a two-column
    # file with one long quoted cell (senior audit); without it a 5M-comma line is still refused
    # in 0.3 s (tests/test_share_links.py).


# ── xlsx: rows counted as pandas builds them (P58-39) ─────────────────────────────────────────
# What openpyxl builds besides the rows (styles, names, shared strings, a sheet's tail, elements it
# doesn't know) is bounded by the reader's child (read_untrusted), not counted: 1a's expat count of
# it modelled openpyxl, and each review found what the model left out (R1, R2, R9, R11, R12). The
# cells stay counted: a big ordinary workbook is refused early, in words that say what to do.
# rows × widest column, every visible sheet read (6c-fixes-1a, each read in a fresh process,
# 125,000 × 16: Linux 8.0 s / 277 MB numbers, 15.8 s / 354 MB text, 16.6 s / 505 MB with 2 M
# distinct shared strings; 2.5 M took 20.8 s, past the 20 s bound)
_MAX_XLSX_CELLS = 2_000_000
_XLSX_TOO_MANY_CELLS = (f"This workbook has more than {_MAX_XLSX_CELLS / 1e6:g} million cells "
                        "(rows × columns, blanks up to the widest column), past what can be read "
                        "from Excel. Save the sheet as CSV UTF-8 (File → Save As) and upload that: "
                        "it reads in seconds.")
# what openpyxl, zipfile and the XML parsers raise on a damaged workbook (probed: a missing part,
# a string index past the list, a bad attribute, broken XML, a truncated zip, a bad deflate)
_XLSX_ERRORS = (zipfile.BadZipFile, zlib.error, KeyError, IndexError, ValueError, TypeError,
                SyntaxError, EOFError, NotImplementedError, OSError)


class _BoundedReader(OpenpyxlReader):
    """pandas' own openpyxl reader, each sheet's rows counted as built: row index × widest row so
    far (openpyxl fills the rows between, pandas pads each to the widest), all visible sheets
    read against one count (`cells`)."""

    def __init__(self, content: bytes) -> None:
        self.cells = 0
        super().__init__(io.BytesIO(content), engine_kwargs={})

    def get_sheet_data(self, sheet, file_rows_needed=None):
        sheet.reset_dimensions()
        budget, built = self, [0]

        def counted():
            width = 0
            for i, row in enumerate(sheet.rows, 1):
                width = max(width, len(row))   # a row is as long as its last cell's column
                if width > _MAX_COLUMNS:
                    raise IngestionError("too many columns (xlsx)", _TOO_MANY_COLUMNS)
                built[0] = i * width
                if budget.cells + built[0] > _MAX_XLSX_CELLS:
                    raise IngestionError("too many cells (xlsx)", _XLSX_TOO_MANY_CELLS)
                yield row

        class Rows:   # what pandas' get_sheet_data reads of a sheet
            rows = counted()

            def reset_dimensions(self):
                pass
        data = super().get_sheet_data(Rows(), file_rows_needed)
        budget.cells += built[0]
        return data


def _read_xlsx(content: bytes) -> tuple[pd.DataFrame, dict]:
    """The largest visible sheet (hidden ones are lookups, never the data: U15)."""
    try:
        reader = _BoundedReader(content)
    except _XLSX_ERRORS as exc:
        raise _not_a_table(exc, "excel") from exc
    try:
        visible = [ws.title for ws in reader.book.worksheets if ws.sheet_state == "visible"]
        sheets = {}
        for name in visible:
            try:
                df = reader.parse(sheet_name=name)
            except _XLSX_ERRORS as exc:
                raise _not_a_table(exc, "excel") from exc
            if not df.empty:
                sheets[name] = df
        hidden = len(reader.book.worksheets) - len(visible)
    finally:
        reader.close()
    if not sheets:
        raise IngestionError("no rows", "The workbook has no data.")
    info = {"format": "xlsx", "sheets": len(sheets), "notes": []}
    if len(sheets) > 1:
        info["notes"].append(f"Loaded the largest of {len(sheets)} sheets; the others were "
                             "ignored.")
    if hidden:
        info["notes"].append(f"{hidden} hidden sheet{'s' * (hidden != 1)} not read.")
    return sheets[max(sheets, key=lambda k: sheets[k].size)], info


def _read_parquet(content: bytes) -> pd.DataFrame:
    """A parquet file as pandas reads it, its decoded size measured first: repeated text is
    stored once (a dictionary), so 60 copies of a 10 MB string are a small file and 600 MB once
    read (security review of WP1). Text columns are read with their dictionaries kept, and the
    size they decode to is summed without decoding them. A list or struct column becomes JSON
    text, as the JSON reader writes one (5.8c: a list column crashed normalize_frame).
    ponytail: text inside a list column isn't measured this way; its values count as cells."""
    import pyarrow as pa
    import pyarrow.compute as pc
    from memory.session_data import parquet_file, read_arrow, read_frame
    try:   # every read on this thread: the exit abort (parquet_file)
        fields = parquet_file(content).schema_arrow
        text = [f.name for f in fields if pa.types.is_string(f.type) or pa.types.is_binary(f.type)
                or pa.types.is_large_string(f.type) or pa.types.is_large_binary(f.type)]
        packed = read_arrow(content, read_dictionary=text)
        unpacked = sum(packed.column(n).nbytes for n in packed.column_names if n not in text)
        for name in text:
            for chunk in packed.column(name).chunks:
                lengths = pc.take(pc.binary_length(chunk.dictionary), chunk.indices)
                unpacked += pc.sum(lengths).as_py() or 0
        del packed
        if unpacked > _MAX_PARQUET_UNPACKED:
            raise IngestionError("parquet too large (decoded)", _PARQUET_TOO_LARGE)
        df = read_frame(content)
        for f in fields:
            if pa.types.is_nested(f.type):
                df[f.name] = [None if v is None else json.dumps(v, default=str)
                              for v in read_arrow(content, [f.name]).column(0).to_pylist()]
    except MemoryError:   # never "not a table" (U19)
        raise
    except _PARQUET_ERRORS as exc:   # pyarrow raises its own types for a corrupt file
        raise _not_a_table(exc, "parquet") from exc
    return df


# THE reader's version, stamped on each dataset version it read (1b-3d-3): bytes an older one read
# are read again before they are answered "existing" or "unchanged". Bumped when what
# `_read_bytes` reads changes (its code, its bounds, the parsers' versions):
# tests/test_reader_version.py fails on any such change until it is bumped and pinned.
READER_VERSION = 1


def _read_bytes(content: bytes, suffix: str) -> tuple[pd.DataFrame, dict]:
    """The one reader behind every upload: (frame, how it was read). Unreadable input raises
    IngestionError with a message for the user; nothing loads silently wrong."""
    _readable_size(content, suffix)
    if suffix in (".xlsx", ".xls"):
        if suffix == ".xls":
            raise IngestionError("xls needs xlrd", XLS_REFUSAL)
        df, info = _read_xlsx(content)
    elif suffix == ".parquet":
        df = _read_parquet(content)
        info = {"format": "parquet", "notes": []}
    elif suffix in (".json", ".jsonl"):
        content = content.removeprefix(b"\xef\xbb\xbf")   # a byte-order mark (Windows tools write one)
        lines = _json_records(content)   # records only, counted: the shape read is the one counted
        try:
            # dtype=False: values keep the type they were written with ("02134" stays text).
            # precise_float: the fast parser reads 2.76 as 2.7600000000000002 (5.8a source oracle)
            # convert_axes=False: keys are names as written; dateutil made a monthly export's
            # keys Timestamps and spent minutes on one long key before any bound (1b-1)
            df = pd.read_json(io.BytesIO(content), orient="records", lines=lines, dtype=False,
                              precise_float=True, convert_axes=False)
        except ValueError as exc:
            raise IngestionError("json", _NOT_RECORDS) from exc
        info = {"format": "json", "notes": []}
        # Nested records ({"holder": {"name": ...}}) become columns (holder_name), so every value
        # is profiled and masked like any other; lists become JSON text.
        if any(df[c].map(lambda v: isinstance(v, dict)).any() for c in df.columns):
            df = pd.json_normalize(df.to_dict(orient="records"), sep="_")
            info["notes"].append("Nested fields were flattened into columns (a_b for a.b).")
        for c in df.columns:
            if df[c].map(lambda v: isinstance(v, list)).any():
                df[c] = df[c].map(lambda v: json.dumps(v, default=str) if isinstance(v, list) else v)
    else:
        df, info = _read_text_table(content, suffix)
    if df.shape[1] == 1 and any(d in str(df.columns[0]) for d in _DELIMITERS if d != " "):
        raise IngestionError("one column", "All the data landed in one column. Check the file's "
                             "delimiter and upload it again.")
    # one column read, but a record holds a table past the cap (a report title above it threw the
    # layout off): said as too wide, never junk text. Counted as records, quotes honoured: a raw
    # count refused a one-column file with a long quoted cell (hardening audit). latin-1: every
    # byte one character, so the ASCII delimiters and quotes are where they are in the file
    # the first 4 MB: a table behind a title shows there, and four full scans of a large quoted
    # one-column file cost seconds each (automated review)
    head = content[:4 * 2**20].decode("latin-1")
    if df.shape[1] == 1 and suffix in (".csv", ".tsv") and any(
            _widest_record(head, d) > _MAX_COLUMNS for d in (",", ";", "\t", "|")):
        raise IngestionError("too many columns (one-column head)", _TOO_MANY_COLUMNS)
    if df.empty:
        raise IngestionError("no rows", "The file has column headers but no data rows.")
    return normalize_frame(df), info


# ── the child: every read of untrusted bytes, bounded by the OS (P58-39, 6c-fixes-1a-r2a) ──────
# A counter predicts what a parser builds through the hooks the parser offers, and the hooks don't
# see everything (json has none for lists or strings; openpyxl fills gap rows before pandas sees a
# row; pyarrow can abort the process): every review round found the next thing a model left out.
# The child's memory and CPU are bounded by the kernel instead, and anything it can't finish is a
# refusal. A resource boundary, not a privilege sandbox: same user, environment and files.
# Linux only (CI, Docker): macOS enforces neither limit (Darwin 25, measured).
# Measured at the cap, each in a fresh child (2026-12-04, Linux): ordinary high-cardinality text
# needs up to ~1.8 GiB of data (a 16-column CSV of short codes crashed pandas' C tokenizer at 1.5);
# the slowest ordinary read is 16 s of CPU (2 M xlsx text cells). CI's runner read that workbook in
# ~16 s and once past 30 s (the 2026-12-19 nightly): the CPU bound is 60 s, the user's call on
# docs/proof/2-tools/read_cpu.txt (docs/measurements/bounds.json checks it at 2×).
_READ_DATA = int(2.5 * 2**30)   # RLIMIT_DATA, bytes
_READ_CPU = 60                  # RLIMIT_CPU soft, seconds (SIGXCPU ends the child; hard +5)
_READ_WALL = 120                # seconds from the child's start: a child stuck off the CPU
_MAX_RESULT = 512 * 2**20       # the pickled result (frames at the cap measured 52-239 MB)
_MEMORY_SHARE = 0.8             # a refusal this close to the limit is said as memory (lxml says
                                # a failed allocation as a syntax error: U1 at 91 %, debate)
_CTX = multiprocessing.get_context("forkserver")
_CTX.set_forkserver_preload([__name__])   # a child starts in ~13 ms, not ~0.35 s of imports
# ponytail: each child also re-imports the parent's main script (multiprocessing's spawn
# preparation; preloading "__main__" doesn't stop it on 3.11, measured): under uvicorn that is its
# guarded console script (~0.1 s), `python -m worker` is skipped; an unguarded main would run again
# The read gate (6c-fixes-1b-2, U7): one child per reader lock, fair across users. In a process,
# reads wait in asyncio (no thread: r2a review), FIFO per user and round-robin between users
# (`_Turns`); the head then takes the reader lock, an flock on one file every process sharing it
# takes: a bare host's API and worker on `session_data`, or under compose each container its own
# (1b-3d-2, K1: each mem_limit holds one child). `_LOCK_POLL` on the event loop, so a cancel or a
# timer needs no thread (a thread blocked in flock ignores both). A process that just released
# waits `_LOCK_BACKOFF` before its next try, longer than the other's poll, so a waiting process
# gets the next turn (under compose, the API's worker in development: the same container).
# ponytail: ~150 ms a read in a row; a ticket queue across processes if that ever matters.
_LOCK_POLL, _LOCK_BACKOFF = 0.1, 0.15
_TURNS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
# who a read is for: (user, request). A request read has a caller waiting for its answer; a
# background one (a run, an import's refresh) has no one to tell it was refused. Set by
# api.auth.get_current_user, orchestrator.runner and the imports refresh task; unset (evals,
# scripts, tests) is the shared background user "".
reading_for: contextvars.ContextVar[tuple[str, bool] | None] = contextvars.ContextVar(
    "reading_for", default=None)
# What every API request starts as (api.middleware.ReadsForRequests) until get_current_user names
# its user: a read still UNSIGNED is a route reading without it, refused loudly (review: an unset
# user silently read as background, never bounded or timed). Compared by identity.
UNSIGNED: tuple[str, bool] = ("", True)
# The request's ASGI `receive` (1b-3c), set by api.middleware.ReadsForRequests for every request:
# a request read listens on it, so a client that leaves (a closed tab) stops its wait and its read.
# Starlette never cancels a plain handler when its client goes. Every reading route has read its
# body before it reads a file (FastAPI parses the form or the JSON before the handler runs), so
# what `receive` answers then is only the disconnect. None: no request (a run, a script, a test).
request_receive: contextvars.ContextVar = contextvars.ContextVar("request_receive", default=None)


def _reader() -> tuple[str, bool]:
    """(user, request) of this read: a run's, a refresh's or a dev script's is background."""
    who = reading_for.get()
    if who is UNSIGNED:
        raise RuntimeError("a file read in an API request with no signed-in user: the route must "
                           "depend on api.auth.get_current_user")
    return who or ("", False)
# The queue's bounds (U8: a waiting read holds its bytes), each above the busiest ordinary case,
# measured first (tests/test_read_queue.py, Linux, the gate in place, the 95 MB corpus CSV): 8
# users uploading at once read in 51.8 s with the worker idle and 77.4 s with the worker reading 4
# of the same file between them (the processes alternate); the container peaked at 3.0 / 3.3 GB.
# A request read past one is refused in words (`ReaderBusy`); a background read is counted and
# waits (a run or a refresh has no one to tell).
_QUEUE_READS = 16             # reads in a process (8 users: 2x)
_QUEUE_BYTES = 2**30          # their bytes (8 x 95 MB = 760 MB: 1.35x)
_QUEUE_PER_USER = 5           # one user's request reads (an xlsx, its re-upload and a link: 3)
_QUEUE_WAIT = 120             # a request read's wait for its turn, s (8th: 71 s waited, 1.7x)
_BUSY = "The server is reading other files right now. Try again in a minute."
_BUSY_YOURS = ("Several of your files are being read right now. Wait for one to finish, then try "
               "again.")


class ReaderBusy(Exception):
    """A request read the queue can't take now: said as 503 with Retry-After (api.main). Not an
    IngestionError: the file isn't at fault, and the routes say those as a 400."""

    def __init__(self, detail: str, user_message: str = _BUSY, retry_after: int = 60) -> None:
        super().__init__(detail)
        self.detail, self.user_message, self.retry_after = detail, user_message, retry_after


def _limits() -> tuple[int, int]:
    """The child's (data, CPU) limits: ours, clamped to the hard limits this process inherited
    (a host can set them lower; the child can't raise them, and a failed setrlimit left it
    unbounded: r2a review). The refusal words say these, the limits in force."""
    import resource

    def clamp(res: int, want: int, below: int = 0) -> int:
        hard = resource.getrlimit(res)[1]
        return want if hard == resource.RLIM_INFINITY else min(want, hard - below)
    # CPU: the soft limit a second under a host's hard one, so SIGXCPU (said as time) comes before
    # the hard limit's SIGKILL (said as memory: 1a-r2a re-review)
    return clamp(resource.RLIMIT_DATA, _READ_DATA), clamp(resource.RLIMIT_CPU, _READ_CPU, 1)


def _result_cap() -> int:
    """The child's RLIMIT_FSIZE (its result's size), clamped as `_limits`' are."""
    import resource
    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
    return _MAX_RESULT if hard == resource.RLIM_INFINITY else min(_MAX_RESULT, hard - 1)


def start_reader() -> None:
    """Start the forkserver before the first upload (its ~0.9 s once), and say where the limits
    don't hold as set. Called by the API's lifespan and the worker's main."""
    if sys.platform != "linux":
        logger.warning("file reads aren't memory- or CPU-bounded here: %s enforces no "
                       "RLIMIT_DATA or RLIMIT_CPU (Linux and Docker do)", sys.platform)
    else:
        if (limits := (*_limits(), _result_cap())) != (_READ_DATA, _READ_CPU, _MAX_RESULT):
            logger.warning("this host's hard limits bound file reads below the reader's: %.2g "
                           "GiB, %d s of CPU, a %d MB result", limits[0] / 2**30, limits[1],
                           limits[2] // 2**20)
        if not _oom_steerable():   # the child's own write fails the same way, unsaid (1b-3c)
            logger.warning("the reader child can't make itself the OOM killer's first pick "
                           "(/proc/self/oom_score_adj not writable): a read at the memory limit "
                           "may take this whole process instead")
    multiprocessing.forkserver.ensure_running()   # before any lock fd: no child can hold one
    try:   # a lock file it can't open would refuse every read: said at start, with its path
        holds = lock_holds()
    except OSError as exc:
        raise RuntimeError(f"the host's read lock can't be opened at {_lock_path()}: {exc} "
                           "(set READER_LOCK_PATH or SESSION_DATA_DIR to a writable volume)") from exc
    if not holds:
        logger.warning("file reads may not be gated per host: %s doesn't keep one descriptor's "
                       "lock from another (NFS gives per-process locks)", _lock_path())


def _oom_steerable() -> bool:
    """Whether this process may write its own `oom_score_adj`, as each reader child does: its own
    value written back (no privilege needed for an unchanged score), probed once at start."""
    try:
        with open("/proc/self/oom_score_adj", "r+") as f:
            score = f.read()
            f.seek(0)
            f.write(score)
        return True
    except OSError:
        return False


_ADVICE = "Upload fewer rows or columns, or save it as CSV UTF-8 and upload that."
SHEET_ADVICE = "Make the sheet smaller (fewer rows or columns), or connect a smaller range."


def _outcome(exitcode: int | None, payload: tuple | None, killed_by_us: bool,
             limits: tuple[int, int], advice: str = _ADVICE, result: int = _MAX_RESULT):
    """How a child ended, as the caller hears it: (frame, info), or the refusal in the words of
    what ran out (`advice`: what the user can do, an upload's or a sheet's). Our own bug, or a
    child that ended without a word, is a bug, never the file's fault. payload: (kind, value,
    extra, peak bytes, CPU seconds) or None."""
    data, cpu = limits
    memory = IngestionError("read memory", f"This file needs more memory to read than a file "
                            f"read may use ({data / 2**30:g} GB). {advice}")
    if payload is not None:
        kind, value, extra, peak, _ = payload
        if kind == "ok":
            return value, extra
        if kind == "too large":   # the result's own size, past the cap
            raise IngestionError("read result too large", f"This file reads into more than "
                                 f"{result // 2**20} MB of data, past what a file read may hold. "
                                 f"{advice}")
        if kind == "retry":   # the server's trouble (its disk, its file table), never the file's
            again = IngestionError(value, extra)
            again.retryable = True
            raise again
        if kind == "memory" or (kind == "refused" and peak >= _MEMORY_SHARE * data):
            raise memory
        if kind == "refused":
            raise IngestionError(value, extra)
        raise RuntimeError(f"file reader: {value}")   # "bug": the child's traceback
    if killed_by_us:   # the wall clock: a child off the CPU, never its own computing
        raise IngestionError("read wall time", f"This file took longer than {_READ_WALL // 60} "
                             f"minutes to read. {advice}")
    if exitcode == -signal.SIGXCPU:
        raise IngestionError("read time", f"This file took more than {cpu} seconds of computing "
                             f"to read. {advice}")
    # a failed allocation in C ends as SIGSEGV/SIGBUS (pandas' tokenizer, measured); a SIGKILL we
    # didn't send is the OOM killer
    if exitcode in (-signal.SIGSEGV, -signal.SIGBUS, -signal.SIGKILL):
        raise memory
    # a stop sent to the service (a deploy, Ctrl-C), never the file's fault: try again
    if exitcode in (-signal.SIGTERM, -signal.SIGINT, -signal.SIGHUP):
        stopped = IngestionError("read interrupted", "The server stopped while reading this file. "
                                 "Try again in a minute.")
        stopped.retryable = True
        raise stopped
    if exitcode is not None and exitcode < 0:   # SIGABRT: pyarrow's C++ on a damaged file (R5)
        raise IngestionError(f"read signal {-exitcode}", _NOT_A_TABLE)
    raise RuntimeError(f"file reader ended ({exitcode}) without a result")


def _runs_in_child(fn):
    """Marks the function that runs in the forkserver child. mutmut skips a decorated function,
    and couldn't judge this one: it picks a mutant by an environment variable the forkserver never
    passes on. Its tests are tests/test_read_child.py's."""
    return fn


def _said(exc: BaseException) -> tuple:
    """How the child tells the parent a read ended: a MemoryError anywhere in the chain is memory
    (P58-39 recurrence, r2b: pandas' `_parse_sheet` raises IndexError from `err.args[0]` of an
    arg-less MemoryError, said as a damaged file); then our refusal; else our bug. ponytail: a C
    parser that says a failed allocation as its own error (libxml2: a syntax error) leaves no
    MemoryError; the resident-peak share in _outcome catches it only near the limit."""
    # Both links, unlike a traceback (which drops a suppressed context): `raise X from Y` while
    # handling a MemoryError keeps the memory only as X's context (r2b review). Memory anywhere
    # wins over a later error: running out is the cause the user can act on. A group's members
    # too (1b-3c): `subgroup` would miss a member's own chain.
    seen, links, table_full = set(), [exc], False
    while links:
        link = links.pop()
        if link is None or id(link) in seen:   # a cycle ends
            continue
        if isinstance(link, MemoryError):
            return ("memory", None, None)
        # the host's file table full: freed as other processes close, so try again (1b-3c
        # follow-up), under a parser's own error too (review 1b-3d-2). Not EMFILE (a fresh child's
        # own limit: a host misconfigured) nor ESTALE (Linux retried it)
        table_full |= isinstance(link, OSError) and link.errno == errno.ENFILE
        seen.add(id(link))
        links += [link.__cause__, link.__context__,
                  *(link.exceptions if isinstance(link, BaseExceptionGroup) else ())]
    if table_full:
        return ("retry", "read descriptors", _BUSY_SERVER)
    if isinstance(exc, IngestionError):   # plain values only: IngestionError doesn't unpickle
        return ("refused", exc.detail, exc.user_message)
    import traceback
    return ("bug", "".join(traceback.format_exception(exc)), None)


_DISK_FULL = "The server ran out of disk space while reading this file. Try again later."
_BUSY_SERVER = "The server is too busy to open this file right now. Try again in a minute."


def _missing_upload() -> IngestionError:
    return IngestionError("missing upload", "The file behind this dataset is no longer available. "
                          "Upload it again to continue.")


def _bytes_of(source: bytes | Path) -> bytes:
    """The bytes a read reads: as given, or a stored upload opened here, in the child (1b-3c: the
    API never holds a waiting read's file). Never through a symlink as the last component (the
    parent's path checks cover the rest). A purged upload or a planted link is a refusal in words;
    any other failure (out of descriptors, a volume's owner, an I/O error) is the server's, so it
    stays our bug with its traceback and errno (review: said as "upload again", no one heard)."""
    if not isinstance(source, Path):
        return source
    try:
        with open(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:   # close-on-exec: PEP 446
            return f.read()
    except FileNotFoundError:
        raise _missing_upload() from None
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
        raise _link_refused() from None


def _shape_of(out: tuple, size: int, result: int) -> tuple:
    """What a shape read writes in place of the frame it dumped (1b-3c): the frame's (columns,
    rows), when its dump fit the result cap. The dump runs first, as a run's read does, so a file
    the upload passes is one every run can read (r2a); where no RLIMIT_FSIZE stopped a dump past
    the cap, it is still too large."""
    if size > result:
        return ("too large", None, None)
    kind, frame, info = out
    return (kind, (list(frame.columns), len(frame)), info)


@_runs_in_child
def _child(out_path: str, source: bytes | Path, suffix: str, data: int, cpu: int, result: int,
           target=None, shape: bool = False) -> None:
    import resource
    signal.signal(signal.SIGINT, signal.SIG_DFL)   # Ctrl-C ends it as a signal, not our "bug"
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))   # a crash dumps nothing in the work dir
    # what it writes, too: a result past the cap filled /tmp before the parent saw its size (1.1 GB
    # measured, r2a review 2); Python ignores SIGXFSZ, so the write fails with EFBIG
    for res, soft, hard in ((resource.RLIMIT_DATA, data, data),
                            (resource.RLIMIT_FSIZE, result + 1, result + 1),
                            (resource.RLIMIT_CPU, cpu, cpu + 5)):   # each its own: one failing
        cap = resource.getrlimit(res)[1]                           # never skips the other
        try:
            resource.setrlimit(res, (soft, hard if cap == resource.RLIM_INFINITY
                                     else min(hard, cap)))
        except (ValueError, OSError):   # macOS: no limit (start_reader said so)
            pass
    try:   # the OOM killer's first pick, never the API holding every waiting request (1b-3c); an
        with open("/proc/self/oom_score_adj", "w") as f:   # unprivileged process may raise its own
            f.write("1000")
    except OSError:   # not Linux: no OOM killer to steer (the RLIMITs still bound it)
        pass
    pa.set_memory_pool(pa.system_memory_pool())   # Arrow's default pool reserves 0.5-0.7 GB more
    try:
        out = ("ok", *(target or _read_bytes)(_bytes_of(source), suffix))
    except BaseException as exc:   # noqa: BLE001 — each said below by what ended the read
        try:
            out = _said(exc)
        except MemoryError:   # walking or formatting the chain ran out too, near the limit: a
            out = ("memory", None, None)   # memory refusal, never "ended without a result" (CI 1b-1)
    del source
    usage = resource.getrusage(resource.RUSAGE_SELF)
    peak = usage.ru_maxrss * (1024 if sys.platform == "linux" else 1)   # KiB on Linux
    cpu_s = usage.ru_utime + usage.ru_stime
    try:   # streamed to a file: pickle.dumps grew a second copy of the frame and failed a 99 MB
        with open(out_path, "wb") as f:   # file of short codes at the limit (r2a review)
            pickle.dump((*out, peak, cpu_s), f, protocol=5)
            size = f.tell()
        if shape and out[0] == "ok":   # the frame dumped whole first, then only its shape kept
            with open(out_path, "wb") as f:
                pickle.dump((*_shape_of(out, size, result), peak, cpu_s), f)
        said = None
    except MemoryError:
        said = ("memory", None, None)
    except OSError as exc:
        # past its own cap; the server's disk or file table full (ours to fix or wait out, never
        # the file's: the table's too here, review 1b-3d-2)
        said = {errno.EFBIG: ("too large", None, None), errno.ENOSPC: (
            "retry", "read disk full", _DISK_FULL), errno.ENFILE: (
            "retry", "read descriptors", _BUSY_SERVER)}.get(exc.errno)
        if not said:
            raise
    if said:
        out = None
        with open(out_path, "wb") as f:   # truncated: the words fit under the cap
            pickle.dump((*said, peak, None), f)
    os._exit(0)


def _read_in_child(source: bytes | Path, suffix: str, target, started: list,
                   left: threading.Event, advice: str = _ADVICE, shape: bool = False) -> tuple:
    """One read in a child, waited for on this thread: (frame, info) or the refusal. The child is
    put on `started` as it starts, so a caller that leaves can kill it; one that left while it
    was starting (`left` set before it was on the list) is killed here."""
    limits, result = _limits(), _result_cap()
    fd, out = tempfile.mkstemp(prefix="analystai-read-")
    os.close(fd)
    began, payload = time.monotonic(), None
    try:
        # the result cap clamped to the host's hard FSIZE: one above it failed setrlimit in the
        # child, which then wrote unbounded (1a-r2a re-review)
        child = _CTX.Process(target=_child, args=(out, source, suffix, *limits, result, target,
                                                  shape))
        child.start()
        started.append(child)
        if left.is_set():   # the caller sets `left`, then kills what is on the list: one of us
            child.kill()     # sees the other (r2a review 2: a cancel mid-start left it 120 s)
        child.join(_READ_WALL)
        if left.is_set():   # killed for a caller that left: no one hears the outcome
            child.join()
            return None
        killed = child.is_alive()
        if killed:
            child.kill()
            child.join()
        size = os.path.getsize(out)
        if child.exitcode == 0 and size > result:   # never read into memory
            payload = ("too large", size, None, None, None)
        elif child.exitcode == 0 and size:
            with open(out, "rb") as f:   # our own child's, ≤ the cap: no privilege boundary
                payload = pickle.load(f)  # noqa: S301
        try:
            return _outcome(child.exitcode, payload, killed, limits, advice, result)
        except IngestionError as exc:
            peak, cpu = payload[3:] if payload else (None, None)
            # the result: its size, or past the cap when the child stopped writing at it
            written = (f"past {result // 2**20}" if payload and payload[0] == "too large"
                       else size // 2**20)
            # the server's own trouble (a stop, a full disk) is a warning: ours to see and fix
            logger.log(logging.WARNING if exc.retryable else logging.INFO,
                       "file read refused: %s (exit %s, peak %s MB, CPU %s s, %.1f s, result "
                        "%s MB)", exc.detail, child.exitcode,
                        "unknown" if peak is None else peak // 2**20,
                        "unknown" if cpu is None else f"{cpu:.1f}", time.monotonic() - began,
                        written)
            raise
    finally:
        os.unlink(out)


class _Turns:
    """One event loop's reads: one at a time, the waiting ones FIFO per user and round-robin
    between users (a user's tenth upload never goes before another user's first)."""

    def __init__(self) -> None:
        self.busy = False
        self.waiting: dict[str, collections.deque] = {}   # insertion order: the round
        self.released = 0.0   # when this process last let the host's lock go
        self.last: str | None = None   # whose read had the last turn: the round goes on past them
        self.reads, self.bytes = 0, 0   # admitted (waiting or reading), background ones included
        self.asked: collections.Counter = collections.Counter()   # a user's request reads

    def refusal(self, user: str, size: int) -> str | None:
        """Why a request read of `size` bytes can't join the queue now, else None. The count is of
        request reads only: background reads (runs, refreshes, retries) filling it would refuse
        every upload (security review); their bytes still count, the memory is real."""
        if sum(self.asked.values()) >= _QUEUE_READS:
            return "queue full (reads)"
        if self.bytes + size > _QUEUE_BYTES:
            return "queue full (bytes)"
        if self.asked[user] >= _QUEUE_PER_USER:
            return "queue full (user)"
        return None

    async def take(self, user: str) -> None:
        if not self.busy and not self.waiting:
            self.busy, self.last = True, user
            return
        turn = asyncio.get_running_loop().create_future()
        self.waiting.setdefault(user, collections.deque()).append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():   # handed the turn as it left: pass it on
                self.give()
            else:
                queue = self.waiting.get(user)
                if queue is not None and turn in queue:
                    queue.remove(turn)
                    if not queue:
                        del self.waiting[user]
            raise

    def give(self) -> None:
        """The turn to the next user in the round (the one after the last served), else free."""
        while self.waiting:
            users = iter(self.waiting)
            user = next(users)
            if user == self.last and len(self.waiting) > 1:
                user = next(users)
            queue = self.waiting.pop(user)
            turn = queue.popleft()
            if queue:
                self.waiting[user] = queue   # to the end of the round
            if not turn.done():
                self.last = user
                turn.set_result(None)
                return
        self.busy = False


def _turns() -> _Turns:
    loop = asyncio.get_running_loop()
    if (turns := _TURNS.get(loop)) is None:
        turns = _TURNS[loop] = _Turns()
    return turns


def _lock_path() -> Path:
    """The reader lock: READER_LOCK_PATH (compose: each container's own /tmp), else on the
    session data volume a bare host's API and worker share."""
    from api.config import settings
    return Path(settings.reader_lock_path or Path(settings.session_data_dir) / "reader.lock")


def _open_lock(path: Path) -> int:
    """The lock file's descriptor; never through a symlink (one planted in the shared volume
    would lock, or create, whatever it names: security review)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)


async def _host_lock(turns: _Turns) -> int:
    """The host's lock, polled on the event loop: the fd holding it (closing it lets it go; so
    does the process ending)."""
    if (wait := turns.released + _LOCK_BACKOFF - time.monotonic()) > 0:
        await asyncio.sleep(wait)   # the other process's turn, if it is waiting
    try:
        fd = _open_lock(_lock_path())
    except OSError as exc:   # a read-only or missing volume: ours to fix, never the file's
        logger.error("the host's read lock can't be opened (%s): %s", _lock_path(), exc)
        raise ReaderBusy(f"reader lock: {exc.strerror}") from exc
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                await asyncio.sleep(_LOCK_POLL)
    except BaseException:
        os.close(fd)
        raise


def check_room(size: int) -> None:
    """Refuses (ReaderBusy) a request read of `size` bytes the queue couldn't take now: the
    upload route asks before it reads the body into memory. ponytail: requests arriving together
    can each pass here; `_gate` counts again as each joins."""
    _admit(*_reader(), size)


def _admit(user: str, request: bool, size: int) -> None:
    """A request read past a bound: refused in words, logged (its reason, no data)."""
    turns = _turns()
    if request and (why := turns.refusal(user, size)):
        logger.info("file read refused: %s (%d reads, %d MB waiting)", why, turns.reads,
                    turns.bytes // 2**20)
        raise ReaderBusy(why, _BUSY_YOURS if why == "queue full (user)" else _BUSY)


@contextlib.asynccontextmanager
async def _gate(size: int):
    """Admission (a request read past a bound is refused), this process's turn (a request read
    waits at most _QUEUE_WAIT), then the host's lock; each let go however the read ends."""
    user, request = _reader()
    turns = _turns()
    _admit(user, request, size)
    turns.reads, turns.bytes = turns.reads + 1, turns.bytes + size
    turns.asked[user] += request
    try:
        try:
            async with asyncio.timeout(_QUEUE_WAIT if request else None):
                await turns.take(user)
                try:
                    fd = await _host_lock(turns)
                except BaseException:
                    turns.give()
                    raise
        except TimeoutError:
            logger.info("file read refused: waited %d s for its turn", _QUEUE_WAIT)
            raise ReaderBusy("queue wait") from None
        try:
            yield
        finally:
            os.close(fd)
            turns.released = time.monotonic()
            turns.give()
    finally:
        turns.reads, turns.bytes = turns.reads - 1, turns.bytes - size
        turns.asked[user] -= request
        if turns.asked[user] <= 0:
            del turns.asked[user]


def lock_holds() -> bool:
    """Whether the host lock's filesystem keeps one descriptor's lock from another (NFS gives
    per-process locks; a mount may ignore them). Probed on a file beside the lock, never the lock
    itself: the other process may be reading (review: a restart mid-read crashed at start)."""
    path = _lock_path()
    probe = path.with_name(path.name + ".probe")
    a = _open_lock(probe)
    b = os.open(probe, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(a, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:   # the other process probing at the same start: locks hold
            return True           # (re-review: it crashed the start as "can't be opened")
        try:
            fcntl.flock(b, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(b)
        os.close(a)


async def read_untrusted(source: bytes | Path, suffix: str, *, shape: bool = False,
                         advice: str = _ADVICE, _target=None):
    """Read untrusted bytes as `_read_bytes` does, in a child the OS bounds: (frame, info), or
    IngestionError in the words of what ran out (`advice`: what the user can do about a file too
    big, an upload's by default). `source`: the bytes, or a stored upload's path the child opens
    (1b-3c: a waiting read holds no file in the API, so it counts no bytes). `shape`: ((columns,
    rows), info) instead of the frame, after the frame passed the result cap (the upload's check).
    One child per reader lock (`_gate`), fair across users; a caller that leaves kills its child. A
    request's read that ended for the server's reason (a stop, a full disk) is ReaderBusy: a 503,
    try again, never the file's 400. `_target`: a parser run in the child in place of
    `_read_bytes`, top-level so it pickles (the REST source's pages, 1b-3d-3; a test's crash)."""
    if isinstance(source, Path):   # checked off the loop; the child gets it as given (below)
        await asyncio.to_thread(_stored_upload, source)
    receive = request_receive.get() if _reader()[1] else None   # a background read: no one to leave
    if receive is None:
        return await _read_gated(source, suffix, shape, advice, _target)
    try:
        async with asyncio.timeout(None) as left:
            watcher = asyncio.ensure_future(_watch(receive, left))
            try:
                return await _read_gated(source, suffix, shape, advice, _target)
            finally:   # never left running. A client that leaves once the read returned
                watcher.cancel()   # gets its answer sent to no one; nothing here tells
                await asyncio.wait([watcher])
                # retrieved, so asyncio never warns: `_watch` says each Exception itself, so only
                # a BaseException other than the cancel (SystemExit, KeyboardInterrupt) gets here
                if not watcher.cancelled() and (bug := watcher.exception()):
                    logger.error("file read: its caller's watch failed", exc_info=bug)
    except TimeoutError:   # ETIMEDOUT is one too (an NFS temp dir): only `left`'s is the caller's
        if not left.expired():
            raise
        logger.info("file read dropped: its caller left")
        raise ReaderBusy("caller left") from None


def _stored_upload(source: Path) -> None:
    """A stored upload's checks before its turn (1b-3d-2, every caller's: chat's switch skipped
    them): the upload root is there (gone is a volume lost: ours, said once at ERROR, never "upload
    again"); the path is inside it; it is a file (purged: said now, never after a turn). The child
    opens `source` unresolved, so its O_NOFOLLOW still refuses a planted last-component link (the
    resolved path would follow it). ponytail: a directory swapped for a link during the wait is
    followed; only this app writes under the root (a check of the opened fd's own path if not)."""
    if not _UPLOADS_DIR.is_dir():   # logged once, with its trace, by the caller (_fail, chat)
        raise RuntimeError(f"the upload root {_UPLOADS_DIR} is gone (an unmounted uploads volume?)")
    inside = _validate_upload_path(str(source))
    if not source.is_file():   # under the root: whose and which, never the server's path; many
        logger.warning("file read refused: stored upload missing (%s)",   # at once: a volume
                       inside.relative_to(_UPLOADS_DIR))                  # mounted empty
        raise _missing_upload()


async def _watch(receive, left: asyncio.Timeout) -> None:
    """Ends `left` (the read, through its own cancel path: the child killed, the gate freed) when
    the request's client disconnects. A `receive` that fails, or answers anything else (a body
    the route never read: listening on would eat it), stops listening, said: the read goes on,
    bounded as ever."""
    try:
        said = (await receive()).get("type")
    except Exception:   # noqa: BLE001 — logged; the read itself is unaffected
        logger.warning("file read: can't tell whether its caller left", exc_info=True)
        return
    if said != "http.disconnect":   # a route broke "body read first": ours (1b-3c audit)
        logger.error("file read: its request's body was not read (%s); not listening", said)
        return
    left.reschedule(asyncio.get_running_loop().time())


async def _read_gated(source: bytes | Path, suffix: str, shape: bool, advice: str, _target):
    """read_untrusted's read: its turn at the gate, then the child."""
    async with _gate(0 if isinstance(source, Path) else len(source)):
        started: list = []
        left = threading.Event()
        reading = asyncio.ensure_future(asyncio.to_thread(_read_in_child, source, suffix,
                                                          _target, started, left, advice, shape))
        try:
            return await asyncio.shield(reading)
        except IngestionError as exc:
            if exc.retryable and _reader()[1]:
                raise ReaderBusy(exc.detail, exc.user_message) from exc
            raise
        except asyncio.CancelledError:   # the caller left: stop the read, then free the gate
            left.set()
            for child in started:
                child.kill()
            while not reading.done():   # a second cancel never frees the gate early (review 2)
                try:
                    await asyncio.wait([reading])
                except asyncio.CancelledError:
                    pass
            # retrieved, so asyncio never warns; our own bug is still said (a refusal is logged
            # where it is made)
            if not reading.cancelled() and not isinstance(exc := reading.exception(),
                                                          (IngestionError, type(None))):
                logger.error("file read failed after its caller left", exc_info=exc)
            raise


class CSVConnector(DataConnector):
    async def _read(self) -> pd.DataFrame:
        raw_path = self.config.file_path
        if not raw_path:
            raise ValueError("file_path is required for CSV connector")
        path = Path(raw_path)   # checked in read_untrusted; the child opens it unresolved
        df, self.read_info = await read_untrusted(path, path.suffix.lower())
        return df

    async def test_connection(self) -> tuple[bool, str]:
        raw_path = self.config.file_path
        if not raw_path:
            return False, "file_path not provided"
        try:
            path = _validate_upload_path(raw_path)
        except ValueError as exc:
            return False, str(exc)
        except IngestionError as exc:   # a looped link (review 1b-3d-2: a 500)
            return False, exc.user_message
        if not path.exists():   # never the server's path (review 1b-3d-2)
            return False, "File not found."
        return True, "File accessible"
