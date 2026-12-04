"""The recording aid's scrub (5.8c): a vendor export holds people; what is committed holds none.
Fail-closed (5.8: allow lists over deny lists): the first rule wiped Shopify's order number and
product name, the second let Billing City through (security review)."""
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_a_recording_of_a_store_its_export_no_longer_matches_is_refused(tmp_path):
    """Retro 5.8c Part 6b (P58-72): the pages were recorded from a store a failed seed had changed
    (12 orders against the export's 8); the oracle found it only after the file was written."""
    from scripts.record_import import mismatched
    (tmp_path / "export_orders.csv").write_text("Name,Total\n#1,1\n#2,2\n#3,3\n")
    assert mismatched({"orders": 3, "refunds": 7}, tmp_path) == []   # no export of refunds
    assert mismatched({"orders": 5}, tmp_path) == [
        "orders: the store has 5 rows, its export 3: export it again first"]
    # PR #40 review: an export of headers only crashed the reader ("no rows"); it holds 0
    (tmp_path / "export_refunds.csv").write_text("Name,Total\n")
    assert mismatched({"refunds": 0}, tmp_path) == []
    assert mismatched({"refunds": 2}, tmp_path) == [
        "refunds: the store has 2 rows, its export 0: export it again first"]
    # review round 2: only "no rows" is 0; an export the reader can't read at all is never 0
    # rows beside an empty store (the half-seeded store P58-72 exists to catch)
    (tmp_path / "export_payouts.csv").write_bytes(b"\x00\x01\x02\xff" * 100)
    from agents.errors import IngestionError
    with pytest.raises(IngestionError):
        mismatched({"payouts": 0}, tmp_path)
    # round 3: the reason is read from the error's own detail, never its formatted text
    assert IngestionError("no rows", "x").detail == "no rows"
    src = (Path(__file__).parents[1] / "scripts/record_import.py").read_text()
    assert 'exc.detail != "no rows"' in src and '"ingestion: no rows"' not in src


def test_an_export_keeps_its_data_and_loses_its_people(tmp_path):
    from scripts.record_import import scrub_csv
    f = tmp_path / "orders.csv"
    f.write_text("Name,Email,Lineitem name,Billing City,Shipping Zip,Customer Name,Shipping,Total\n"
                 "#1001,ann@shop.test,Mug,Leeds,LS1,Ann Lee,4.00,12.50\n")
    scrub_csv(f)
    row = f.read_text().splitlines()[1].split(",")
    assert row[0] == "#1001" and row[2] == "Mug" and row[6:] == ["4.00", "12.50"]
    assert row[3] == row[4] == row[5] == "[scrubbed]"
    assert row[1].endswith("@mail.invalid") and "ann" not in row[1]
    once = f.read_text()
    scrub_csv(f)
    assert f.read_text() == once   # a scrubbed file scrubs to itself (its placeholders kept)


def test_an_unknown_header_that_may_be_a_person_is_scrubbed(tmp_path):
    """Fail closed: a header the safe list doesn't know is scrubbed when its words may mean a
    person or a place, whatever the vendor calls it."""
    from scripts.record_import import scrub_csv
    f = tmp_path / "x.csv"
    f.write_text("Recipient Name,Delivery Province,Amount\nBo,Ontario,3\n")
    scrub_csv(f)
    assert f.read_text().splitlines()[1] == "[scrubbed],[scrubbed],3"


def test_the_api_layers_import_without_the_processs_logging():
    """5.8c: the route tests imported api.main for its layers, which installed the log scrubber
    on pytest's capture handler; later tests' records lost exc_info (order-dependent). The layers
    live in api.middleware, which installs nothing."""
    import importlib
    from api.logging_scrub import ScrubFilter
    root = logging.getLogger()
    before = [f for h in root.handlers for f in h.filters if isinstance(f, ScrubFilter)]
    importlib.reload(importlib.import_module("api.middleware"))
    after = [f for h in root.handlers for f in h.filters if isinstance(f, ScrubFilter)]
    assert len(after) == len(before)
