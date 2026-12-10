#!/usr/bin/env python3
"""Fail when any recorded version disagrees with `pyproject.toml`.

The surfaces are listed in `version_surfaces.py`, shared with `bump_version.py`.
Runs in pre-commit and CI so drift is caught before release time, when a burnt
version number cannot be reused. A surface whose pattern matches nothing is an
error: it would otherwise be a check that silently became a no-op.
"""

import pathlib
import sys
import tomllib  # stdlib on the 3.11 floor; the tomli fallback went with 3.10

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from version_surfaces import ROOT, findings


def main() -> int:
    """Compare every recorded version; return 1 on any disagreement."""
    content = (ROOT / "pyproject.toml").read_text(encoding="utf8")
    want = tomllib.loads(content)["project"]["version"]

    results = findings(want)
    wrong = [(path, pattern, got, exp) for path, pattern, got, exp in results if got != exp]

    if wrong:
        print(f"version mismatch: pyproject.toml says {want!r}", file=sys.stderr)
        for path, pattern, got, exp in wrong:
            print(f"  {path}: found {got!r}, expected {exp!r}   [{pattern}]", file=sys.stderr)
        print(
            "\nRun `python scripts/bump_version.py " + want + "` to rewrite every surface,",
            file=sys.stderr,
        )
        print("or fix the ones listed above by hand.", file=sys.stderr)
        return 1

    paths = len({path for path, _, _, _ in results})
    print(f"version {want} is consistent across {len(results)} sites in {paths} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
