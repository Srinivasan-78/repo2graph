#!/usr/bin/env python3
"""Every place this project's own version is written, in one table.

Shared by `bump_version.py` (rewrites) and `check_version.py` (verifies), so the
two cannot drift. `version` surfaces carry `X.Y.Z`; `major` surfaces carry only
the floating `vN` tag that publish.yml advances on each release.

`paths` is an allowlist, never a glob: `benchmarks/results.json` records the
version that produced an artifact and must not be rewritten, and the pin
pattern matches `==` only so docs/cli.md's range-spec example survives.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

SEMVER = r"\d+\.\d+\.\d+"


@dataclasses.dataclass(frozen=True)
class Surface:
    """One pattern, and the files it must appear in.

    `pattern` must capture the version text as the named group `v`; both
    consumers splice on that group's span rather than re-rendering the whole
    match, so neither has to know the surrounding syntax.
    """

    kind: str  # "version" or "major"
    pattern: str
    paths: tuple[str, ...]

    @property
    def regex(self) -> re.Pattern[str]:
        return re.compile(self.pattern, re.MULTILINE)

    def expected(self, version: str) -> str:
        return version if self.kind == "version" else version.split(".", 1)[0]


SURFACES: tuple[Surface, ...] = (
    # ---- machine-readable -------------------------------------------------
    # The source of truth: the version PyPI publishes.
    Surface(kind="version", pattern=r'^version\s*=\s*"(?P<v>[^"]+)"', paths=("pyproject.toml",)),
    # repo2graph.__version__ in a source checkout with no dist-info.
    Surface(
        kind="version",
        pattern=r'__version__\s*=\s*"(?P<v>[^"]+)"',
        paths=("repo2graph/__init__.py",),
    ),
    # The MCP Registry version, at the top level and once per package.
    Surface(kind="version", pattern=r'"version"\s*:\s*"(?P<v>[^"]+)"', paths=("server.json",)),
    # The npx launcher ships from the same tag as PyPI. The only `"version":`
    # key in the file (`engines.node` has a different key).
    Surface(kind="version", pattern=r'"version"\s*:\s*"(?P<v>[^"]+)"', paths=("npm/package.json",)),
    # What the MCP Registry entry and the npx launcher run, pinned so a client
    # gets the release it was configured from, not whatever PyPI serves later.
    Surface(
        kind="version",
        pattern=rf"repo2graph\[mcp\]==(?P<v>{SEMVER})",
        paths=("server.json", "npm/bin/repo2graph-mcp.js"),
    ),
    # GitHub's "Cite this repository". Anchored so `cff-version:` is untouched.
    Surface(kind="version", pattern=rf"^version:\s*(?P<v>{SEMVER})\s*$", paths=("CITATION.cff",)),
    # `uv export --locked` in publish.yml fails on a stale lock after the tag
    # is cut. uv writes LF; a Windows autocrlf checkout may give CRLF.
    Surface(
        kind="version",
        pattern=r'name = "repo2graph"\r?\nversion = "(?P<v>[^"]+)"',
        paths=("uv.lock",),
    ),
    # ---- documented ------------------------------------------------------
    # The `uses:` line every copied workflow starts from.
    Surface(
        kind="major",
        pattern=r"repo2graph@v(?P<v>\d+)(?![.\d])",
        paths=("README.md", "docs/cli.md"),
    ),
    # Prose about the floating tag.
    Surface(
        kind="major",
        pattern=r"`@v(?P<v>\d+)`",
        paths=("README.md", "docs/cli.md", ".github/SECURITY.md"),
    ),
    # The worked example of pinning an exact tag.
    Surface(kind="version", pattern=rf"`@v(?P<v>{SEMVER})`", paths=("README.md", "docs/cli.md")),
    # Install pins an operator is meant to copy.
    Surface(
        kind="version",
        pattern=rf"repo2graph(?:\[[a-z,]+\])?==(?P<v>{SEMVER})",
        paths=("docs/cli.md",),
    ),
    # Which release line the floating tag tracks.
    Surface(
        kind="major", pattern=r"every (?P<v>\d+)\.x release", paths=("README.md", "docs/cli.md")
    ),
)


def read(path: str) -> str:
    """File text, or "" when the file is absent."""
    p = ROOT / path
    return p.read_text(encoding="utf8") if p.is_file() else ""


def findings(version: str) -> list[tuple[str, str, str, str]]:
    """Every surface occurrence, as (path, pattern, found, expected)."""
    out: list[tuple[str, str, str, str]] = []
    for surface in SURFACES:
        want = surface.expected(version)
        for path in surface.paths:
            text = read(path)
            if not text:
                out.append((path, surface.pattern, "<file missing>", want))
                continue
            matches = list(surface.regex.finditer(text))
            if not matches:
                # A surface that stops matching is a check that has quietly
                # become a no-op -- the reason this is an error and not a skip.
                out.append((path, surface.pattern, "<no match>", want))
                continue
            for m in matches:
                out.append((path, surface.pattern, m.group("v"), want))
    return out


def rewrite(version: str) -> list[str]:
    """Point every surface at `version`. Returns the paths actually changed."""
    changed: list[str] = []
    for path in sorted({p for s in SURFACES for p in s.paths}):
        target = ROOT / path
        if not target.is_file():
            continue
        text = original = target.read_text(encoding="utf8")
        for surface in SURFACES:
            if path not in surface.paths:
                continue
            want = surface.expected(version)
            # Right to left, so an earlier replacement cannot move a later span.
            for m in reversed(list(surface.regex.finditer(text))):
                text = text[: m.start("v")] + want + text[m.end("v") :]
        if text != original:
            target.write_text(text, encoding="utf8", newline="\n")
            changed.append(path)
    return changed


def bumped_paths() -> tuple[str, ...]:
    """Every path `rewrite()` may touch."""
    return tuple(sorted({p for s in SURFACES for p in s.paths}))


def release_commit_paths() -> tuple[str, ...]:
    """What `publish.yml` must include in the release commit.

    `bumped_paths()` plus `CHANGELOG.md`, which `bump_version.bump_changelog`
    rewrites but which is not a checked surface (before a bump its only header
    is `[Unreleased]`). publish.yml reads this so a partial release commit,
    on a tag that cannot be reused, is impossible.
    """
    return tuple(sorted({*bumped_paths(), "CHANGELOG.md"}))


if __name__ == "__main__":
    # `python scripts/version_surfaces.py --files` -> the release commit's paths.
    import sys as _sys

    if "--files" in _sys.argv:
        print(" ".join(release_commit_paths()))
    else:
        for _s in SURFACES:
            print(f"[{_s.kind}] {_s.pattern}")
            for _p in _s.paths:
                print(f"    {_p}")
