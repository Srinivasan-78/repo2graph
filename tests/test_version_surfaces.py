"""The version-bump surface table: that it is complete, and that a bump moves all of it.

The bug these encode: `bump_version.py` knew about `pyproject.toml`,
`server.json` and `repo2graph/__init__.py`, and `check_version.py` knew about the
same three. Nothing knew about the *documented* surfaces -- the `@vN` tag every
Action consumer is told to put in `uses:`, and the `repo2graph==X.Y.Z` pin
examples -- so after 2.0.0 shipped, the README still said `@v1` and described it
as following "every 1.x release", pointing users at a dead release line.

Per CONTRIBUTING.md, values here are hand-derived from the repo's own files, never
recomputed by the code under test: the expected version comes from
`pyproject.toml` read directly, and the things that must *not* move are literal
strings.
"""

import ast
import re
import subprocess
import sys
import tomllib  # stdlib on the 3.11 floor; the tomli fallback went with 3.10
from pathlib import Path

import pytest
from conftest import REPO_ROOT

SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import version_surfaces as vs  # noqa: E402


def declared_version() -> str:
    content = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf8")
    version: str = tomllib.loads(content)["project"]["version"]
    return version


def test_every_surface_matches_something_in_every_file_it_claims():
    """A pattern that matches nothing is a check that has become a no-op, which
    is exactly how the documented `@v1` survived the 2.0.0 release. `findings`
    reports that as a `<no match>` sentinel rather than silently passing."""
    results = vs.findings(declared_version())
    assert results, "the surface table produced no findings at all"
    sentinels = [(p, pat) for p, pat, got, _ in results if got.startswith("<")]
    assert not sentinels, sentinels


def test_the_repo_is_currently_consistent():
    """check_version.py is a required CI step; this is the same assertion at
    unit level so a failure names the surface rather than a subprocess exit."""
    want = declared_version()
    wrong = [(p, pat, got, exp) for p, pat, got, exp in vs.findings(want) if got != exp]
    assert not wrong, wrong


def test_check_version_script_agrees():
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_version.py")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_release_commit_paths_cover_every_bumped_path_plus_the_changelog():
    """publish.yml passes this list to `--files`. A path `rewrite()` touches but
    the list omits produces a release commit that bumps some surfaces and not
    others, on a tag PyPI will not let you reuse."""
    release = set(vs.release_commit_paths())
    assert set(vs.bumped_paths()) <= release
    # CHANGELOG.md is rewritten by bump_changelog but is deliberately not a
    # checked surface: before a bump its only header is [Unreleased].
    assert "CHANGELOG.md" in release
    assert "CHANGELOG.md" not in set(vs.bumped_paths())


def test_files_mode_prints_exactly_those_paths():
    """The `--files` CLI is what publish.yml shells out to; if its output stops
    being a plain space-separated list, `read -ra` silently builds the wrong
    array."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "version_surfaces.py"), "--files"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().split(" ") == list(vs.release_commit_paths())


def test_every_surface_path_exists():
    """A renamed doc silently drops its surface from both the bump and the
    check, so the table naming a file that is gone must fail loudly."""
    missing = [p for p in vs.bumped_paths() if not (REPO_ROOT / p).is_file()]
    assert not missing, missing


def test_precommit_hook_fires_for_every_surface_it_guards():
    """The `version-consistency` hook's `files:` regex must match every path in
    the surface table.

    The regex is maintained by hand next to a comment claiming it mirrors
    `version_surfaces.SURFACES`, and it had drifted both ways: it still named
    four deleted docs, and it had never been updated for `npm/package.json`,
    `CITATION.cff` or `docs/cli.md`, so a commit touching only those bumped a
    version the local hook never checked. CI runs `check_version.py`
    unconditionally, so this was a local-hook gap rather than a missed gate --
    which is exactly why nothing caught it.
    """
    import re

    import yaml

    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [h for repo in config["repos"] for h in repo["hooks"]]
    hook = next(h for h in hooks if h["id"] == "version-consistency")
    pattern = re.compile(hook["files"].strip())

    unmatched = [p for p in vs.bumped_paths() if not pattern.match(p)]
    assert not unmatched, (
        f"the version-consistency hook does not fire for {unmatched}; "
        "add them to its `files:` regex in .pre-commit-config.yaml"
    )


# --------------------------------------------------------------------------
# What a bump must NOT touch
# --------------------------------------------------------------------------

# Literal strings, hand-copied from the files. Each is a version that records
# history or illustrates a *form*, and a pattern loose enough to reach one of
# them would rewrite the past or break an example.
MUST_SURVIVE = (
    # The CITATION.cff surface anchors on `^version:`; `cff-version` is the
    # citation-file-format spec version, not ours. A pattern that reached it
    # would claim the repo emits CFF 9.9.9, which no parser accepts -- and
    # test_bump_moves_every_surface_to_the_new_version could not see it, since
    # both lines would agree on the new value.
    ("CITATION.cff", "cff-version: 1.2.0"),
    ("docs/cli.md", "repo2graph>=1.4,<2"),
    ("docs/cli.md", "actions/checkout@v7"),
    ("README.md", "actions/checkout@v7"),
)

# Files that record which version produced an artifact. Not surfaces, and a
# bump that edited them would falsify a measurement.
HISTORICAL = ("benchmarks/results.json",)


@pytest.mark.parametrize("path,literal", MUST_SURVIVE)
def test_bump_leaves_unrelated_version_strings_alone(tmp_path, path, literal):
    before = (REPO_ROOT / path).read_text(encoding="utf8")
    assert literal in before, f"fixture is stale: {literal!r} not in {path}"
    rewritten = _rewrite_in_sandbox(tmp_path, "9.9.9")
    assert literal in rewritten[path], (path, literal)


def test_bump_does_not_touch_files_that_record_history(tmp_path):
    present = [p for p in HISTORICAL if (REPO_ROOT / p).is_file()]
    assert present, "no historical fixture files found"
    for path in present:
        assert path not in vs.bumped_paths(), path


def test_bump_moves_every_surface_to_the_new_version(tmp_path):
    """The whole point: after a bump, nothing still reads the old version."""
    rewritten = _rewrite_in_sandbox(tmp_path, "9.9.9")
    for surface in vs.SURFACES:
        want = surface.expected("9.9.9")
        for path in surface.paths:
            found = [m.group("v") for m in surface.regex.finditer(rewritten[path])]
            assert found, (path, surface.pattern)
            assert set(found) == {want}, (path, surface.pattern, found, want)


def test_bump_rewrites_the_documented_major_tag(tmp_path):
    """Named separately because it is the surface that was missed. `@v9` and
    "every 9.x release", hand-derived from a 9.9.9 target."""
    rewritten = _rewrite_in_sandbox(tmp_path, "9.9.9")
    assert "Srinivasan-78/repo2graph@v9" in rewritten["README.md"]
    assert "`@v9` follows every 9.x release" in rewritten["README.md"]
    assert "`@v9.9.9`" in rewritten["README.md"]
    assert "repo2graph==9.9.9" in rewritten["docs/cli.md"]


def _rewrite_in_sandbox(tmp_path: Path, version: str) -> dict[str, str]:
    """Run `rewrite(version)` against copies, never the real checkout.

    `version_surfaces.ROOT` is module state, so it is swapped for the duration
    and restored -- a test that bumped the working tree and failed halfway would
    leave the repo claiming a version it never released.
    """
    for path in vs.bumped_paths():
        dst = tmp_path / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text((REPO_ROOT / path).read_text(encoding="utf8"), encoding="utf8")
    real_root = vs.ROOT
    vs.ROOT = tmp_path
    try:
        vs.rewrite(version)
    finally:
        vs.ROOT = real_root
    return {p: (tmp_path / p).read_text(encoding="utf8") for p in vs.bumped_paths()}


def test_the_sandbox_helper_leaves_the_real_tree_alone(tmp_path):
    """The guard on the guard: if `_rewrite_in_sandbox` ever edited the checkout,
    every other test here would still pass while corrupting the repo."""
    before = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf8")
    _rewrite_in_sandbox(tmp_path, "9.9.9")
    assert (REPO_ROOT / "pyproject.toml").read_text(encoding="utf8") == before
    assert vs.ROOT == REPO_ROOT


def test_major_surfaces_carry_only_the_major():
    """`kind="major"` exists because publish.yml's floating tag is `vN`. If a
    major surface started expecting a full version, every bump would write
    `@v2.1.0` into a `uses:` line and point users at a tag that does not move."""
    for surface in vs.SURFACES:
        if surface.kind == "major":
            assert surface.expected("4.5.6") == "4"
            assert not re.search(r"\\d\+\\\.", surface.pattern), surface.pattern
        else:
            assert surface.expected("4.5.6") == "4.5.6"


def test_every_changelog_heading_has_a_link_definition():
    """`## [3.0.0]` is a markdown reference link, so a heading without a
    matching `[3.0.0]: <url>` definition renders as the literal text `[3.0.0]`.

    The bug: `bump_changelog` wrote the heading and nothing wrote the
    definition, so every release from 1.5.1 on added a dead reference -- nine of
    them by 3.0.0 -- and `[Unreleased]` still diffed from v1.5.0. Nothing could
    fail on it, because no test read the foot of the file.
    """
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf8")
    headings = re.findall(r"^## \[([^\]]+)\]", text, re.MULTILINE)
    defined = set(re.findall(r"^\[([^\]]+)\]: \S+$", text, re.MULTILINE))
    assert headings, "CHANGELOG.md has no `## [version]` headings"
    missing = [h for h in headings if h not in defined]
    assert not missing, (
        f"these CHANGELOG.md headings render as literal text, not links: {missing}. "
        f"Add a `[version]: .../compare/vPREV...vVERSION` definition at the foot of the file."
    )


def test_unreleased_diffs_from_the_newest_released_heading():
    """`[Unreleased]` must compare against the latest release, not whichever one
    happened to be current when the definition was last hand-edited."""
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf8")
    headings = re.findall(r"^## \[([^\]]+)\]", text, re.MULTILINE)
    newest = next(h for h in headings if h != "Unreleased")
    unreleased = re.search(r"^\[Unreleased\]: (\S+)$", text, re.MULTILINE)
    assert unreleased, "CHANGELOG.md has no [Unreleased] link definition"
    assert unreleased.group(1).endswith(f"/compare/v{newest}...HEAD"), (
        f"[Unreleased] diffs from {unreleased.group(1)}, but the newest released "
        f"section is {newest}"
    )


def test_bumping_the_changelog_adds_the_new_version_s_link_definition():
    """The regression guard on the fix: heading and definition move together."""
    sys.path.insert(0, str(SCRIPTS))
    import bump_version

    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf8")
    newest = next(
        h for h in re.findall(r"^## \[([^\]]+)\]", text, re.MULTILINE) if h != "Unreleased"
    )
    out = bump_version.bump_changelog_links(text, "9.9.9")
    assert f"[9.9.9]: https://github.com/Srinivasan-78/repo2graph/compare/v{newest}...v9.9.9" in out
    assert "[Unreleased]: https://github.com/Srinivasan-78/repo2graph/compare/v9.9.9...HEAD" in out
    # Idempotent: a re-run on a version already defined is a no-op, so a retried
    # release does not stack two definitions for the same tag.
    assert bump_version.bump_changelog_links(out, "9.9.9") == out


def test_no_assertion_in_the_suite_spells_out_the_current_version():
    """A test that hardcodes the version under release is red the moment the
    bump lands -- and the first run that can see it is publish.yml's `pypi`
    job, which tests the already-tagged commit.

    The bug: tests/test_export_hardening.py asserted the static `__version__`
    fallback equalled `"2.2.0"`. Nothing could fail that until a bump rewrote
    the literal it was shadowing, so it passed every PR and aborted the 3.0.0
    release after the tag was cut and the bump PR merged. The fix is to read
    the surface -- `declared_version()` here, or the literal in
    `repo2graph/__init__.py` -- never to copy its value.

    Only `assert` statements count, which is why this walks the AST instead of
    grepping: prose about a past release ("regressed in 2.1.0", and the
    docstring above naming 2.2.0) is history, and history must survive every
    bump untouched. Non-test surfaces are check_version.py's job.
    """
    version = declared_version()
    offenders = []
    for path in sorted((REPO_ROOT / "tests").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assert):
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and sub.value == version:
                    # Deduped: `assert x == "3.0.0"` reaches the same line twice
                    # when both sides of the comparison are the literal.
                    where = f"{path.relative_to(REPO_ROOT)}:{sub.lineno}"
                    if where not in offenders:
                        offenders.append(where)
    assert not offenders, (
        f"these assertions hardcode the current version ({version}), so the next "
        f"bump breaks them inside the release pipeline: {offenders}. Read the "
        f"version from pyproject.toml or repo2graph/__init__.py instead."
    )


def test_sibling_dist_info_invalid_utf8_metadata_falls_back_to_dir_version(tmp_path):
    from repo2graph import _sibling_dist_info_version

    dist = tmp_path / "repo2graph-1.2.3.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_bytes(b"\xff\xfe\x00")
    assert _sibling_dist_info_version(tmp_path) == "1.2.3"


def test_bump_stamps_citation_date_released_and_keeps_the_rest(tmp_path, monkeypatch):
    import datetime

    import bump_version

    cff = tmp_path / "CITATION.cff"
    cff.write_text("cff-version: 1.2.0\nversion: 1.0.0\ndate-released: 2020-01-01\n", "utf8")

    class Fixed(datetime.date):
        @classmethod
        def today(cls):
            return cls(2030, 5, 6)

    monkeypatch.setattr(bump_version, "ROOT", tmp_path)
    monkeypatch.setattr(bump_version.datetime, "date", Fixed)
    bump_version.bump_citation_date()
    assert cff.read_text("utf8") == (
        "cff-version: 1.2.0\nversion: 1.0.0\ndate-released: 2030-05-06\n"
    )
