"""The must-read corpus (6c, D1-38): ordinary files of every accepted format, made the way real tools
make them, each read to the exact frame an analyst expects, before any refusal or bound is judged.
Through `_read_bytes`, the one reader behind uploads, share links, Sheets and imports.

A normal file that reads wrong today is pinned xfail-strict to its finding in
`docs/baselines/phase5_8c.md` → Part 6c (F10 a file named for one format holding another; F11 the
xlsx path missing the text path's report-title and totals rules) and turns green with its fix."""
from __future__ import annotations

import datetime as dt
import decimal
import io
import json

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from openpyxl import Workbook

from connectors.csv_connector import _read_bytes

ORDERS = {"order_id": [1, 2, 3], "amount": [1234.56, 7.25, 3.0], "region": ["North", "South", "East"]}


def _xlsx(*sheets: tuple[str, list[list]], merge: str | None = None) -> bytes:
    """A workbook as openpyxl writes one (shared strings, styles, a date per cell)."""
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
        if merge:
            ws.merge_cells(merge)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parquet(table: pa.Table, **kw) -> bytes:
    buf = io.BytesIO()
    pq.write_table(table, buf, **kw)
    return buf.getvalue()


def _frame(content: bytes, suffix: str) -> pd.DataFrame:
    return _read_bytes(content, suffix)[0]


# ── text tables ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("name", "content"), [
    # Excel "CSV UTF-8": a BOM and CRLF
    ("excel csv utf-8", "﻿order_id,amount,region\r\n1,1234.56,North\r\n2,7.25,South\r\n"
                        "3,3.00,East\r\n".encode()),
    # Windows Excel "CSV": cp1252, a trailing blank line
    ("windows cp1252 csv", "order_id,amount,region\n1,1234.56,North\n2,7.25,South\n3,3,East\n\n"
                           .encode("cp1252")),
    # a European export: semicolons, decimal commas, a thousands dot
    ("eu semicolon csv", b"order_id;amount;region\n1;1.234,56;North\n2;7,25;South\n3;3,00;East\n"),
    # a database dump: tab-separated, LF
    ("db dump tsv", b"order_id\tamount\tregion\n1\t1234.56\tNorth\n2\t7.25\tSouth\n3\t3\tEast\n"),
])
def test_a_text_export_reads_to_its_table(name, content):
    suffix = ".tsv" if name.endswith("tsv") else ".csv"
    df = _frame(content, suffix)
    assert df.to_dict("list") == ORDERS, name


def test_a_google_sheets_export_keeps_its_formatted_numbers_whole():
    """CRLF, no BOM, "1,234.56" quoted: the reader keeps the text exactly; cleaning converts it and
    logs the stripped separator (`try_numeric_conversion`), so no value is lost or guessed here."""
    df = _frame(b'order_id,amount,region\r\n1,"1,234.56",North\r\n2,7.25,South\r\n3,3,East\r\n',
                ".csv")
    assert df["amount"].tolist() == ["1,234.56", "7.25", "3"] and len(df) == 3


def test_a_bank_export_drops_its_title_and_total():
    """The total's "Total" made the first column text; its values are the records' own."""
    df, info = _read_bytes(b"Acme Inc. statement\n\norder_id,amount,region\n1,1234.56,North\n"
                           b"2,7.25,South\n3,3,East\nTotal,1244.81,\n", ".csv")
    assert df["order_id"].astype(int).tolist() == ORDERS["order_id"]
    assert df[["amount", "region"]].to_dict("list") == {k: ORDERS[k] for k in ("amount", "region")}
    assert info["notes"] == ["Skipped 2 lines above the header (a report title).",
                             "Dropped the last row: a report total, not a record."]


def test_codes_with_leading_zeros_stay_text():
    df = _frame(b"zip,amount\n02134,1.5\n10001,2\n00731,3\n", ".csv")
    assert df["zip"].tolist() == ["02134", "10001", "00731"]


# ── workbooks ──────────────────────────────────────────────────────────────────────────────────

_ROWS = [["order_id", "amount", "region"], [1, 1234.56, "North"], [2, 7.25, "South"],
         [3, 3.0, "East"]]


def test_a_pandas_workbook_with_dates_reads():
    df = pd.DataFrame({**ORDERS, "day": pd.to_datetime(["2024-01-05", "2024-01-06", "2024-01-07"])})
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    out = _frame(buf.getvalue(), ".xlsx")
    assert out[list(ORDERS)].to_dict("list") == ORDERS
    assert out["day"].dt.strftime("%Y-%m-%d").tolist() == ["2024-01-05", "2024-01-06", "2024-01-07"]


def test_a_workbook_reads_its_largest_sheet():
    content = _xlsx(("Notes", [["note"], ["read the orders sheet"]]), ("Orders", _ROWS))
    df, info = _read_bytes(content, ".xlsx")
    assert df.to_dict("list") == ORDERS and info["sheets"] == 2


@pytest.mark.xfail(strict=True, reason="F11: the xlsx path skips no report title (Part 6c)")
def test_a_workbook_with_a_report_title_reads_its_table():
    content = _xlsx(("Report", [["Acme Inc. — Sales report"], []] + _ROWS), merge="A1:C1")
    assert _frame(content, ".xlsx").to_dict("list") == ORDERS


@pytest.mark.xfail(strict=True, reason="F11: the xlsx path keeps a totals row (Part 6c)")
def test_a_workbook_with_a_totals_row_drops_it():
    content = _xlsx(("Report", _ROWS + [["Total", 1244.81, None]]))
    assert _frame(content, ".xlsx").to_dict("list") == ORDERS


@pytest.mark.xfail(strict=True, reason="F10: a CSV named .xlsx is refused (Part 6c)")
def test_csv_text_named_xlsx_reads_as_csv():
    content = b"order_id,amount,region\n1,1234.56,North\n2,7.25,South\n3,3,East\n"
    assert _frame(content, ".xlsx").to_dict("list") == ORDERS


@pytest.mark.xfail(strict=True, reason="F10: a workbook named .csv is refused (Part 6c)")
def test_a_workbook_named_csv_reads_as_a_workbook():
    assert _frame(_xlsx(("Orders", _ROWS)), ".csv").to_dict("list") == ORDERS


# ── JSON ───────────────────────────────────────────────────────────────────────────────────────

def test_an_api_array_with_nested_objects_flattens():
    content = json.dumps([{"id": 1, "customer": {"name": "Ann", "tier": "gold"}, "total": 12.5},
                          {"id": 2, "customer": {"name": "Bo", "tier": None}, "total": 3}]).encode()
    df = _frame(content, ".json")
    assert list(df.columns) == ["id", "total", "customer_name", "customer_tier"]
    assert df["customer_name"].tolist() == ["Ann", "Bo"] and df["total"].tolist() == [12.5, 3]
    assert df["customer_tier"].iloc[0] == "gold" and pd.isna(df["customer_tier"].iloc[1])


def test_a_jsonl_log_with_missing_keys_reads():
    content = (b'{"ts": "2024-03-01T09:00:00Z", "level": "info", "ms": 12}\n'
               b'{"ts": "2024-03-01T09:00:01Z", "level": "error"}\n'
               b'{"ts": "2024-03-01T09:00:02Z", "level": "info", "ms": 30}\n')
    df = _frame(content, ".jsonl")
    assert df["level"].tolist() == ["info", "error", "info"]
    assert df["ms"].isna().tolist() == [False, True, False] and len(df) == 3


# ── parquet ────────────────────────────────────────────────────────────────────────────────────

def test_a_spark_style_parquet_reads():
    """int96 timestamps, several row groups, a dictionary-encoded text column, decimals."""
    table = pa.table({
        "order_id": pa.array(range(1, 7), pa.int64()),
        "ts": pa.array([dt.datetime(2024, 3, d, 9) for d in range(1, 7)], pa.timestamp("ns")),
        "region": pa.array(["North", "South"] * 3).dictionary_encode(),
        "amount": pa.array([decimal.Decimal("12.34")] * 6, pa.decimal128(12, 2)),
    })
    df = _frame(_parquet(table, row_group_size=2, use_deprecated_int96_timestamps=True), ".parquet")
    assert df["order_id"].tolist() == [1, 2, 3, 4, 5, 6]
    assert df["ts"].dt.day.tolist() == [1, 2, 3, 4, 5, 6]
    assert df["region"].astype(str).tolist() == ["North", "South"] * 3
    assert [float(v) for v in df["amount"]] == [12.34] * 6


@pytest.mark.xfail(strict=True, reason="F10: a parquet file named .csv is refused (Part 6c)")
def test_a_parquet_file_named_csv_reads_as_parquet():
    content = _parquet(pa.table(ORDERS))
    assert _frame(content, ".csv").to_dict("list") == ORDERS
