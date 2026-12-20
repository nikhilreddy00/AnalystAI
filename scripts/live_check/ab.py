"""An A/B number said only beside its A/A control (Part 2-tools, item 6). 1b-3c's P3 compared a
cold main worker with a warm branch one, and the difference was the warm-up, not the change (it
was withdrawn at S12). A side measured twice under the same setup gives the noise; a B−A inside it
is said as within noise.

    from scripts.live_check.ab import ab
    print(ab("worker RSS growth", [304, 0], [21], "MiB"))
"""
from statistics import mean


def ab(name: str, a: list[float], b: list[float], unit: str) -> str:
    """`a`: the A side's samples, at least two (A and A again: the control); `b`: the B side's."""
    if len(a) < 2:
        raise ValueError(f"{name}: no A/A control (A measured {len(a)} time(s), needs 2+): "
                         "measure A again under the same setup before saying B−A")
    if not b:
        raise ValueError(f"{name}: no B sample")
    delta, spread = mean(b) - mean(a), max(a) - min(a)
    verdict = "within noise" if abs(delta) <= spread else "beyond noise"
    return (f"{name}: B−A = {delta:+.4g} {unit} (A/A spread {spread:.4g} {unit}: {verdict}; "
            f"A {a}, B {b})")
