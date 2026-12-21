"""A PR-time guard on the secret scanner's speed.

Absolute timings vary with the runner, so the scan is measured against a plain regex pass
over the same text on the same machine at the same moment. The rounds that grew the rule
set took the scan from about 9x to about 40x that pass; this budget stops further growth.
shortcut: the budget is a ratio, not a target; tighten it when the scanner gets faster.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from repo2graph.security import scan_content_secrets

_BUDGET = 80  # scan time over calibration time


def _best(fn, runs: int = 3) -> float:
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        times.append(time.perf_counter() - start)
    return min(times)


def test_the_secret_scan_stays_within_its_speed_budget():
    pkg = Path(__file__).resolve().parent.parent / "repo2graph"
    text = "\n".join(p.read_text("utf8") for p in sorted(pkg.glob("*.py")))[:400_000]
    calibration = _best(lambda: [re.findall(p, text) for p in (r"\w+", r"[A-Za-z_]\w*\(", r"\S+")])
    scan = _best(lambda: scan_content_secrets(text), runs=2)
    assert scan / calibration < _BUDGET, (
        f"scan {scan:.2f}s is {scan / calibration:.0f}x a plain regex pass "
        f"({calibration:.3f}s); budget {_BUDGET}x"
    )
