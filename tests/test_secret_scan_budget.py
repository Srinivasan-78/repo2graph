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

from repo2graph.security import redact_content, scan_content_secrets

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


_REDACT_BUDGET = 40  # redaction time over calibration time; the unskipped rule set was ~50


def test_redacting_a_megabyte_of_source_stays_within_its_speed_budget():
    pkg = Path(__file__).resolve().parent.parent / "repo2graph"
    files, size = [], 0
    for p in sorted(pkg.glob("*.py")):
        files.append(p.read_text("utf8"))
        size += len(files[-1])
        if size >= 1_000_000:
            break
    text = "\n".join(files)
    calibration = _best(lambda: [re.findall(p, text) for p in (r"\w+", r"[A-Za-z_]\w*\(", r"\S+")])
    redact = _best(lambda: [redact_content(f) for f in files], runs=2)
    assert redact / calibration < _REDACT_BUDGET, (
        f"redaction {redact:.2f}s is {redact / calibration:.0f}x a plain regex pass "
        f"({calibration:.3f}s); budget {_REDACT_BUDGET}x"
    )
