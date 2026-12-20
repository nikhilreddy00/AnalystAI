"""Part 2-tools, item 6: a live A/B number is printed only beside its A/A control."""
import pytest

from scripts.live_check.ab import ab


def test_an_ab_number_is_never_printed_without_its_aa_control():
    with pytest.raises(ValueError, match="no A/A control"):
        ab("worker RSS growth", [87], [21], "MiB")
    with pytest.raises(ValueError, match="no B sample"):
        ab("worker RSS growth", [87, 90], [], "MiB")


def test_1b_3cs_p3_reads_within_noise_once_main_is_measured_twice():
    """1b-3c P3 (docs/proof/1b-3c/live.txt): main's worker grew +304 MiB cold, +0 warm (S12); the
    branch +21. The A/A spread (304) holds the whole B−A: the withdrawn claim, said as noise."""
    said = ab("worker RSS growth while a read waits", [304, 0], [21], "MiB")
    assert "B−A = -131 MiB" in said and "A/A spread 304 MiB: within noise" in said
    assert "beyond noise" in ab("stats phase", [4290, 4321], [120], "s")
    assert "within noise" in ab("at the edge", [10, 20], [25], "s")   # B−A 10 = the spread
