#!/usr/bin/env python3
"""List the jobs of ci.yml's test matrix as JSON, for `include:`.

usage: test_jobs.py [base branch of the pull request]

A pull request into develop runs fewer than the 12 systems and versions, and one that
changes only documentation runs a single job, for the tests that read the docs. Anything
else runs all of them, so nothing reaches main without them.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

VERSIONS = ("3.11", "3.12", "3.13", "3.14")
DOCS = re.compile(r"docs/.+|[^/]+\.md|(\.github|npm|cloudflare|editors/vscode)/[^/]+\.md")


def test_jobs(base: str, changed: list[str]) -> list[dict[str, str]]:
    linux = [("ubuntu-latest", v) for v in VERSIONS]
    if base != "develop":
        cells = [(system, v) for system in ("macos-latest", "windows-latest") for v in VERSIONS]
        cells = linux + cells
    elif changed and all(DOCS.fullmatch(path) for path in changed):
        cells = [("ubuntu-latest", "3.13")]
    else:
        # Windows: the oldest and the newest. macOS: one, as jobs wait longest for a machine.
        cells = [*linux, ("windows-latest", "3.11"), ("windows-latest", "3.14")]
        cells += [("macos-latest", "3.13")]
    # A Windows machine takes about three times as long as a Linux one, and more test
    # workers do not help it, so two machines share the suite.
    return [
        {"os": system, "python-version": version, "part": part}
        for system, version in cells
        for part in (("1/2", "2/2") if system == "windows-latest" else ("1/1",))
    ]


def changed_files() -> list[str]:
    """The files of a pull request, whose checkout is its merge commit. Both names of a moved one."""
    diff = ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"]
    out = subprocess.run(diff, check=True, capture_output=True, text=True, encoding="utf-8")
    return [name for name in out.stdout.split("\0") if name]


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else ""
    print(json.dumps(test_jobs(target, changed_files() if target == "develop" else [])))
