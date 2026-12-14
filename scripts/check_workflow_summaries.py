#!/usr/bin/env python3
"""Reject a hardcoded "Passed" status in a workflow's job summary.

A summary row written under `if: always()` must be derived from a step's real
`outcome`; a literal check-mark-plus-"Passed" table cell can only be a constant
that renders green even when the step failed (#460).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"

# The literal offending string. Written as a concatenation so this file
# itself is never flagged by the check it implements.
BANNED = "✅" + " Passed"

# Only a table cell holding the literal is flagged; a guarded shell assignment
# or a comment mentioning the phrase is legitimate.
TABLE_CELL = re.compile(r"\|\s*" + re.escape(BANNED) + r"\s*\|")


def find_violations(workflows_dir: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(workflows_dir.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if TABLE_CELL.search(line):
                violations.append(
                    f"{path}:{lineno}: hardcoded '{BANNED}' table cell (not derived from a step outcome)"
                )
    return violations


def main() -> int:
    violations = find_violations(WORKFLOWS_DIR)
    if violations:
        print("Hardcoded step-summary status found (must reflect a real step outcome instead):")
        for v in violations:
            print("  " + v.encode("ascii", "backslashreplace").decode("ascii"))
        return 1
    print("No hardcoded summary statuses found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
