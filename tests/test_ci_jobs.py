"""Which test jobs CI runs (`.github/scripts/test_jobs.py`), and how machines share the suite."""

from __future__ import annotations

import itertools
import re
import runpy
from pathlib import Path

import pytest
from conftest import in_part

ROOT = Path(__file__).resolve().parent.parent
test_jobs = runpy.run_path(str(ROOT / ".github" / "scripts" / "test_jobs.py"))["test_jobs"]
test_jobs.__test__ = False  # a function of the script, not a test
ALL = {
    (f"{system}-latest", version)
    for system in ("ubuntu", "macos", "windows")
    for version in ("3.11", "3.12", "3.13", "3.14")
}


def cells(base, changed):
    """The systems and versions that run the whole suite, in one part or in several."""
    parts = {}
    for job in test_jobs(base, changed):
        parts.setdefault((job["os"], job["python-version"]), []).append(job["part"])
    for got in parts.values():
        assert got == [f"{n}/{len(got)}" for n in range(1, len(got) + 1)]
    return set(parts)


@pytest.mark.parametrize("base", ["main", "", "release/6"])
def test_every_system_and_version_runs_unless_the_target_is_develop(base):
    assert cells(base, ["README.md"]) == ALL


def test_a_pull_request_into_develop_still_covers_every_system_and_version():
    got = cells("develop", ["repo2graph/parse.py", "README.md"])
    assert len(got) == 7
    assert {system for system, _ in got} == {system for system, _ in ALL}
    assert {(s, v) for s, v in ALL if s == "ubuntu-latest"} <= got
    assert {("windows-latest", "3.11"), ("windows-latest", "3.14")} <= got


def test_only_documentation_runs_one_job():
    docs = ["README.md", "docs/cli.md", "docs/images/a.png", ".github/SECURITY.md"]
    assert cells("develop", docs) == {("ubuntu-latest", "3.13")}
    assert len(cells("develop", [])) == 7
    for path in (
        "repo2graph/parse.py",
        "tests/golden/pack.md",
        "benchmarks/corpus/ts_app/README.md",
        "examples/django/overview.md",
        ".github/workflows/ci.yml",
        "pyproject.toml",
    ):
        assert len(cells("develop", [*docs, path])) == 7, path


def test_the_workflow_runs_the_listed_jobs_and_the_gate_needs_them():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'test_jobs.py "$BASE"' in text and "BASE: ${{ github.base_ref }}" in text
    tests = text.split("\n  tests:", 1)[1].split("\n  drift:", 1)[0]
    assert "include: ${{ fromJSON(needs.code-quality.outputs.test_jobs) }}" in tests
    assert "R2G_TEST_PART: ${{ matrix.part }}" in tests
    gate = text.split("\n  ci-gate:", 1)[1]
    assert {"code-quality", "tests"} <= set(re.search(r"needs: \[(.+)\]", gate)[1].split(", "))


def test_the_parts_of_the_suite_hold_each_test_once():
    ids = [f"tests/test_x{n % 50}.py::test_y[{n}]" for n in range(3000)]
    parts = [[i for i in ids if in_part(i, f"{n}/3")] for n in (1, 2, 3)]
    assert sorted(itertools.chain(*parts)) == sorted(ids)
    assert min(map(len, parts)) > 900
    with pytest.raises(AssertionError):
        in_part("tests/test_x.py::test_y", "4/3")
