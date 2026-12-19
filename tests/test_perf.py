"""The product's time bound and the full-size refusals, run alone: `pytest -m perf tests/test_perf.py`
(on Linux: `scripts/linux_tests.sh -m perf tests/test_perf.py`). Never in the suite, the hook or
CI: tests/conftest.py deselects `perf` unless `-m` names it (R14, P58-77: a CPU bound under suite
load measures the load). Only the guard below runs everywhere."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import nested_pytest_env
from tests.test_big_uploads import _in_a_child

ROOT = Path(__file__).resolve().parent.parent
PERF = pytest.mark.perf
_BUILD = "import zipfile\nfrom tests.test_parser_bounds import xlsx, _sheet\n"


def _read(path: Path) -> tuple[float, int, str]:
    """`path` read with `_read_bytes` in a fresh process: (CPU seconds, peak MB, what it said)."""
    took, peak, *said = _in_a_child(f"""
import time
from agents.errors import IngestionError
from connectors.csv_connector import _read_bytes
content = open({str(path)!r}, "rb").read()
started = time.process_time()
try:
    df, _ = _read_bytes(content, ".xlsx")
    said = f"read {{df.shape[0]}}x{{df.shape[1]}}"
except IngestionError as e:
    said = e.detail
print(round(time.process_time() - started, 1), round(peak_mb()), said)
""")
    return float(took), int(peak), " ".join(said)


@PERF
def test_a_workbook_at_its_cell_bound_reads_inside_the_products_20_s(tmp_path):
    """2 M cells of distinct strings, the slowest ordinary read (6c-fixes-1a: 16.6 s on Linux).
    The product's bound is 20 s of CPU; the suite can't hold it (R14: 20.2 s under load)."""
    path = tmp_path / "bound.xlsx"
    _in_a_child(f"""
from openpyxl import Workbook
from connectors.csv_connector import _MAX_XLSX_CELLS
wb = Workbook(write_only=True)
ws = wb.create_sheet("Data")
ws.append([f"c{{j}}" for j in range(16)])
for i in range(_MAX_XLSX_CELLS // 16 - 1):
    ws.append([f"s{{i * 16 + j:08d}}" for j in range(16)])
wb.save({str(path)!r})
""")
    took, peak, said = _read(path)
    print(f"at the bound: {took} s CPU, {peak} MB")
    assert said == f"read {2_000_000 // 16 - 1}x16" and took < 20


@PERF
def test_a_workbook_one_row_past_its_cell_bound_is_refused_in_words(tmp_path):
    """Full size, the counter's own row (Q3): 125,001 rows × 16 numbers, refused as built."""
    path = tmp_path / "past.xlsx"
    _in_a_child(f"""
from openpyxl import Workbook
wb = Workbook(write_only=True)
ws = wb.create_sheet("Data")
ws.append([f"c{{j}}" for j in range(16)])
for i in range(125_000):
    ws.append([i * 16 + j + 0.5 for j in range(16)])
wb.save({str(path)!r})
""")
    took, peak, said = _read(path)
    print(f"one row past: {took} s CPU, {peak} MB")
    assert said == "too many cells (xlsx)" and peak < 500


@PERF
def test_an_ordinary_workbook_unpacking_past_1000_mb_is_refused_from_the_zip(tmp_path):
    """Full size (Q3): 1 M rows × 50 zeros, Excel's own layout, unpacks past 1000 MB and packs
    ~17× (an ordinary sheet, under the 200× zip check): refused from the zip's declared sizes,
    before any part is read."""
    path = tmp_path / "unpacked.xlsx"
    _in_a_child(_BUILD + f"""
from tests.test_parser_bounds import _col
small = xlsx([("Data", _sheet("PART"), "visible")])
cols = [_col(j) for j in range(1, 51)]
with zipfile.ZipFile(__import__("io").BytesIO(small)) as src, \\
        zipfile.ZipFile({str(path)!r}, "w", zipfile.ZIP_DEFLATED) as out:
    for item in src.infolist():
        if item.filename != "xl/worksheets/sheet1.xml":
            out.writestr(item, src.read(item.filename))
            continue
        head, tail = src.read(item.filename).decode().split("PART")
        with out.open(item.filename, "w", force_zip64=True) as part:
            part.write(head.encode())
            for start in range(1, 1_000_001, 10_000):
                part.write("".join(f'<row r="{{i}}">' + "".join(f'<c r="{{c}}{{i}}"><v>0</v></c>'
                                   for c in cols) + "</row>"
                                   for i in range(start, start + 10_000)).encode())
            part.write(tail.encode())
""")
    took, peak, said = _read(path)
    print(f"unpacked past 1000 MB: {path.stat().st_size // 2**20} MB file, {took} s, {peak} MB")
    assert path.stat().st_size < 100 * 2**20
    assert said == "workbook too large (unpacked)" and took < 1 and peak < 500


def _collect(*args: str) -> str:
    run = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q",
                          "-p", "no:cacheprovider", *args, "tests/test_perf.py"],
                         cwd=ROOT, env=nested_pytest_env(), capture_output=True, text=True)
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]   # never vacuous
    return run.stdout


def test_a_nested_pytest_gets_only_the_allowed_environment(monkeypatch):
    """P58-85: an allow list, so a worker's id, the shard, the order seed and the renamed
    database URLs never reach a child (they made <db>_gwN_gwN databases on CI's servers)."""
    for k in ("PYTEST_XDIST_WORKER", "CI_SHARD", "TEST_ORDER_SEED", "TEST_PG_URL", "ANYTHING"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("UV_CACHE_DIR", "/c")
    env = nested_pytest_env(TEST_MSSQL_URL="u")
    assert {k for k in env if not k.startswith("UV_")} <= {
        "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV", "CI", "SSL_CERT_FILE",
        "TEST_MSSQL_URL"}
    assert env["PATH"] == os.environ["PATH"] and env["UV_CACHE_DIR"] == "/c"
    assert env["TEST_MSSQL_URL"] == "u"


def test_a_nested_pytest_keeps_the_locale_and_the_certificates(monkeypatch):
    """1b-3c (r2b): LC_ALL overrides LANG, so a child without it parsed in another locale; and
    SSL_CERT_FILE is how a host behind a TLS proxy trusts it."""
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("SSL_CERT_FILE", "/certs.pem")
    env = nested_pytest_env()
    assert (env.get("LC_ALL"), env.get("SSL_CERT_FILE")) == ("C.UTF-8", "/certs.pem")


def test_perf_tests_run_only_when_asked_for():
    """The guard (runs everywhere): no `-m`, or a `-m` that doesn't name perf, collects no perf
    test; `-m perf` collects them all."""
    perf = ["test_a_workbook_at_its_cell_bound", "test_a_workbook_one_row_past",
            "test_an_ordinary_workbook_unpacking_past"]
    for args in ((), ("-m", "not slow"), ("-m", "perfect or not perfect")):
        out = _collect(*args)
        assert not any(name in out for name in perf), (args, out)
    out = _collect("-m", "perf")
    assert all(name in out for name in perf), out
