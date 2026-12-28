#!/usr/bin/env python3
"""List the jobs of ci.yml's test matrix as JSON, for `include:`.

usage: test_jobs.py [base branch of the pull request]

A pull request into develop runs fewer than the 12 systems and versions, and one that
changes only documentation runs a single job, for the tests that read the docs. A release
pull request into main runs none: only the version differs from a commit all 12 passed
(publish.yml checks that first). One job runs once it is merged, and nothing waits for it.
Anything else runs all of them, so no code reaches main without them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
from version_surfaces import SURFACES

VERSIONS = ("3.11", "3.12", "3.13", "3.14")
DOCS = re.compile(
    r"docs/.+|[^/]+\.md|(\.github|npm|cloudflare|editors/vscode)/[^/]+\.md|CITATION\.cff"
)


def test_jobs(base: str, changed: list[str], release: bool = False) -> list[dict[str, str]]:
    linux = [("ubuntu-latest", v) for v in VERSIONS]
    if release and base:
        cells = []
    elif release or (base == "develop" and changed and all(map(DOCS.fullmatch, changed))):
        cells = [("ubuntu-latest", "3.13")]
    elif base != "develop":
        cells = [(system, v) for system in ("macos-latest", "windows-latest") for v in VERSIONS]
        cells = linux + cells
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


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def changed_files() -> list[str]:
    """The files that differ from the checkout's first parent: for a pull request, whose
    checkout is its merge commit, from the base. Both names of a moved one."""
    out = git("diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD").decode()
    return [name for name in out.split("\0") if name]


def is_release(changed: list[str]) -> bool:
    """Whether the version is all that `changed` changes, documentation aside."""
    if "pyproject.toml" not in changed:
        return False
    try:
        files = {
            path: [git("show", f"{commit}:{path}").split(b"\n") for commit in ("HEAD^1", "HEAD")]
            for path in changed
            if not DOCS.fullmatch(path)
        }
    except subprocess.CalledProcessError:
        return False  # added or deleted
    if not {*files} <= {path for surface in SURFACES for path in surface.paths}:
        return False
    old, new = (
        tomllib.loads(b"\n".join(lines).decode())["project"]["version"].encode()
        for lines in files["pyproject.toml"]
    )
    # By line: uv.lock may hold a dependency at the old version, which stays.
    return old != new and all(
        len(a) == len(b) and all(y in (x, x.replace(old, new)) for x, y in zip(a, b, strict=True))
        for a, b in files.values()
    )


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else ""
    # A run started by hand is for all the systems, whatever the commit holds.
    paths = [] if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else changed_files()
    print(json.dumps(test_jobs(target, paths, target in ("", "main") and is_release(paths))))
