"""Which test jobs CI runs (`.github/scripts/test_jobs.py`), and how machines share the suite."""

from __future__ import annotations

import itertools
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import in_part

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "test_jobs.py"
test_jobs = runpy.run_path(str(SCRIPT))["test_jobs"]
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


@pytest.mark.parametrize(
    "event, base, change, jobs",
    [
        ("pull_request", "main", {}, 0),
        ("push", "", {}, 1),
        ("workflow_dispatch", "", {}, 16),  # started by hand: all of them
        ("pull_request", "develop", {}, 9),
        ("pull_request", "main", {"CHANGELOG.md": "# 5.4.0\n"}, 0),
        ("pull_request", "main", {"repo2graph/__init__.py": '__version__ = "5.4.0"\nx = 1\n'}, 16),
        ("pull_request", "main", {"repo2graph/new.py": "x = 1\n"}, 16),
        ("pull_request", "main", {"repo2graph/__init__.py": '__version__ = "5.4.0"\r\n'}, 16),
        ("pull_request", "main", {"pyproject.toml": '[project]\nversion = "5.3.0"\nx = 1\n'}, 16),
        ("pull_request", "release/6", {}, 16),
        # Code that compares versions, as a release does not touch it.
        ("pull_request", "main", {"repo2graph/old.py": 'MIN = "5.4.0"\n'}, 16),
    ],
)
def test_a_release_pull_request_runs_no_test_job(tmp_path, event, base, change, jobs):
    """The release pull request took 27 to 60 minutes, waiting for macOS machines to test
    code that had passed on every system before."""

    def commit(files):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_bytes(text.encode())
        for args in (["add", "-A"], ["commit", "-qm", "x"]):
            subprocess.run(["git", *who, *args], cwd=tmp_path, check=True)

    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    who += ["-c", "core.autocrlf=false"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    bumped = {
        "pyproject.toml": '[project]\nversion = "{}"\n',
        "repo2graph/__init__.py": '__version__ = "{}"\n',
        "uv.lock": 'name = "attrs"\nversion = "25.3.0"\nname = "pkg"\nversion = "{}"\n',
    }
    before = {name: text.format("5.3.0") for name, text in bumped.items()}
    commit(before | {"repo2graph/old.py": 'MIN = "5.3.0"\n'})
    commit({name: text.format("5.4.0") for name, text in bumped.items()} | change)
    out = subprocess.run(
        [sys.executable, str(SCRIPT), base],
        cwd=tmp_path,
        env=os.environ | {"GITHUB_EVENT_NAME": event},
        check=True,
        capture_output=True,
    ).stdout
    assert len(json.loads(out)) == jobs


#: The programs a step of publish.yml runs, as functions: they log the call and answer as told.
STAND_INS = r"""
git() {
  echo "git $*" >> "$LOG"
  case "$*" in
    "rev-parse -q --verify refs/tags/"*) return 1 ;;
    "rev-parse -q --verify "*) echo "sha-of-$4" ;;
    "diff --quiet "*) [ "$SAME_FILES" = yes ] ;;
  esac
}
python() {
  case "$*" in
    *tomllib*) echo 6.0.0 ;;
    *--files*) echo a b c d e ;;
    *commit_release*) echo tested-sha ;;
  esac
}
sleep() { SECONDS=$((SECONDS + $1)); }
gh() {
  echo "gh $*" >> "$LOG"
  case "$*" in
    "pr list"*) local call="$*"; jq -r "${call##* -q }" <<< "$PRS" ;;
    "pr create"*) echo https://example.invalid/pull/2 ;;
    "pr view"*) echo "$PR" ;;
    *"--json name,bucket"*) echo "$FAILED" ;;
    *"/sha-of-HEAD^{commit}/"*) printf "$HEAD_GATE" ;;
    *"/sha-of-HEAD^2^{commit}/"*) printf "$MERGED_GATE" ;;
  esac
}
"""


def run_release_step(tmp_path, name, **answers):
    """(exit code, output, calls, step outputs) of one step of publish.yml's first job."""
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(text)["jobs"]["prepare-release"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == name)
    log, outputs = tmp_path / "log", tmp_path / "outputs"
    log.touch()
    (tmp_path / "server.json").write_text('{"name": "x"}', encoding="utf-8")
    script = script.replace("import json;print(json.load(open('server.json'))['name'])", "tomllib")
    (tmp_path / "README.md").write_text("mcp-name: 6.0.0\n", encoding="utf-8")
    env = {
        "SAME_FILES": "yes",
        "PR": "",
        "PRS": '[{"url": "https://example.invalid/pull/1", "isCrossRepository": false}]',
        "FAILED": "",
        "HEAD_GATE": "",
        "MERGED_GATE": "",
    } | answers
    env |= {"LOG": "log", "GITHUB_OUTPUT": "outputs", "RELEASE_BASE": "main"}
    env |= {"GITHUB_REPOSITORY": "o/r"}
    got = subprocess.run(
        [shutil.which("bash"), "-c", STAND_INS + script],
        cwd=tmp_path,
        env=os.environ | env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    said = outputs.read_text(encoding="utf-8") if outputs.exists() else ""
    return got.returncode, got.stdout + got.stderr, log.read_text(encoding="utf-8"), said


needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("bash") and shutil.which("jq")),
    reason="the step runs on Linux",
)


@needs_bash
@pytest.mark.parametrize("same, tested", [("yes", "true"), ("no", "false")])
def test_a_release_is_tagged_once_its_checks_pass(tmp_path, same, tested):
    code, out, calls, said = run_release_step(
        tmp_path, "Prepare release version and tag", PR="OPEN CLEAN", SAME_FILES=same
    )
    assert code == 0, out
    assert calls.index("gh pr merge") < calls.index("git push origin refs/tags/v6.0.0")
    assert f"tested={tested}\n" in said and "tag=v6.0.0\n" in said


@needs_bash
@pytest.mark.parametrize(
    "pr, failed, message",
    [
        ("OPEN BLOCKED", "CI gate", "failed: CI gate"),
        ("OPEN BLOCKED", "", "could not be merged in 40 minutes"),
        ("OPEN BEHIND", "", "has moved"),
        ("CLOSED UNKNOWN", "", "was closed"),
        ("", "", "could not be merged in 40 minutes"),  # `gh` answers nothing
    ],
)
def test_a_release_that_cannot_merge_stops_with_a_reason(tmp_path, pr, failed, message):
    """It asked 30 times in an hour whether the pull request could merge, with a required
    check red for half of it, and ended on its own expired token."""
    code, out, calls, _ = run_release_step(
        tmp_path, "Prepare release version and tag", PR=pr, FAILED=failed
    )
    assert code == 1 and message in out
    asked = calls.count("gh pr view")
    assert asked == 1 if failed or pr.startswith(("OPEN BEHIND", "CLOSED")) else 100 < asked <= 160
    # Nor may auto-merge do it, when a check passes after this run has ended.
    assert "refs/tags" not in calls and "gh pr merge" not in calls


@needs_bash
@pytest.mark.parametrize("fork, merged", [("false", 1), ("true", 2)])
def test_a_release_never_merges_a_fork_with_a_branch_of_that_name(tmp_path, fork, merged):
    prs = f'[{{"url": "https://example.invalid/pull/1", "isCrossRepository": {fork}}}]'
    name = "Prepare release version and tag"
    code, out, calls, _ = run_release_step(tmp_path, name, PR="OPEN UNSTABLE", PRS=prs)
    assert code == 0, out
    assert re.findall(r"gh pr merge \S+/(\d)", calls) == [str(merged)]


@needs_bash
@pytest.mark.parametrize(
    "answers, code",
    [
        ({"HEAD_GATE": "success"}, 0),
        ({"HEAD_GATE": "in_progress", "MERGED_GATE": "success"}, 0),
        ({"HEAD_GATE": "in_progress", "MERGED_GATE": "success", "SAME_FILES": "no"}, 1),
        ({"HEAD_GATE": "failure", "MERGED_GATE": "success"}, 1),
        ({"MERGED_GATE": "failure\\nsuccess"}, 1),
        ({}, 1),
    ],
)
def test_a_release_starts_only_from_a_commit_that_passed_ci(tmp_path, answers, code):
    got = run_release_step(tmp_path, "Check the release branch has passed CI", **answers)
    assert got[0] == code, got


def test_the_workflow_runs_the_listed_jobs_and_the_gate_needs_them():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'test_jobs.py "$BASE"' in text and "BASE: ${{ github.base_ref }}" in text
    tests = text.split("\n  tests:", 1)[1].split("\n  drift:", 1)[0]
    assert "include: ${{ fromJSON(needs.code-quality.outputs.test_jobs) }}" in tests
    assert "R2G_TEST_PART: ${{ matrix.part }}" in tests
    gate = text.split("\n  ci-gate:", 1)[1]
    assert {"code-quality", "tests"} <= set(re.search(r"needs: \[(.+)\]", gate)[1].split(", "))


def test_a_release_pull_request_skips_the_slow_jobs_and_checks_the_new_version():
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    jobs = yaml.safe_load(text)["jobs"]
    skipped = {name for name, job in jobs.items() if "test_jobs != '[]'" in str(job.get("if"))}
    assert skipped == {"tests", "container", "windows-cp1252-pipe", "action"}
    assert all(jobs[name]["needs"] == "code-quality" for name in skipped)
    assert set(jobs["ci-gate"]["needs"]) == skipped | {"code-quality", "packaging"}


@needs_bash
@pytest.mark.parametrize(
    "jobs, results, code",
    [
        ([{}], "success success", 0),
        ([{}], "success skipped", 1),
        ([{}], "success cancelled", 1),
        ([], "success skipped", 0),
        ([], "success cancelled", 1),
        ([], "failure skipped", 1),
    ],
)
def test_only_a_release_pull_request_passes_the_gate_with_skipped_jobs(jobs, results, code):
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = yaml.safe_load(text)["jobs"]["ci-gate"]["steps"][0]
    assert step["env"]["RELEASE"] == "${{ needs.code-quality.outputs.test_jobs == '[]' }}"
    env = {"RESULTS": results, "RELEASE": json.dumps(json.dumps(jobs) == "[]")}
    got = subprocess.run([shutil.which("bash"), "-c", step["run"]], env=os.environ | env)
    assert got.returncode == code


def test_the_parts_of_the_suite_hold_each_test_once():
    ids = [f"tests/test_x{n % 50}.py::test_y[{n}]" for n in range(3000)]
    parts = [[i for i in ids if in_part(i, f"{n}/3")] for n in (1, 2, 3)]
    assert sorted(itertools.chain(*parts)) == sorted(ids)
    assert min(map(len, parts)) > 900
    with pytest.raises(AssertionError):
        in_part("tests/test_x.py::test_y", "4/3")
