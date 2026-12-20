"""`index-status` freshness and discovery counting: false STALE and false CURRENT.

Each test pins one defect: an edit hidden by a later manifest rewrite, a capped
index that read stale forever, HEAD checks that ignored the indexed subdirectory
and already-indexed commits, the Python walk entering junctions, uncounted walk
prunes, deleted tracked files counted as unreadable, and staging dirs left by a
killed build.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from repo2graph._native import get_rust_core
from repo2graph.cli import main
from repo2graph.discovery import _walk_files, discover
from repo2graph.export import register_written
from repo2graph.status import format_status, index_status

_ENGINES = [
    pytest.param(False, id="python"),
    pytest.param(
        True,
        id="rust",
        marks=pytest.mark.skipif(get_rust_core() is None, reason="native core not built"),
    ),
]


def _engine(monkeypatch: pytest.MonkeyPatch, native: bool) -> None:
    if not native:
        monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, timeout=60)
    if proc.returncode != 0:
        pytest.skip(f"git unavailable: {proc.stderr.decode('utf8', 'replace')[:120]}")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8")


def _fresh(out: Path, src: Path | None = None) -> dict[str, Any]:
    return index_status(out, src)["freshness"]


# --- 1: a manifest rewritten after the build does not hide earlier edits


def test_an_edit_before_a_manifest_rewrite_is_still_modified(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.py", "def f():\n    return 1\n")
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl"]) == 0
    manifest = out / "agent" / "manifest.json"

    from repo2graph.export import LOCAL_FILE

    # Explicit, ordered times, no clock: build cutoff < edit < manifest rewrite.
    cutoff = json.loads((out / LOCAL_FILE).read_text(encoding="utf8"))["sources_read_after"]
    target = src / "a.py"
    _write(target, "def f():\n    return 2\n")
    os.utime(target, (cutoff + 10, cutoff + 10))  # edited after the build, before `map`/`embed`
    assert register_written(out, ["agent/stats.json"])  # what `map` and `embed` do
    os.utime(manifest, (cutoff + 20, cutoff + 20))

    fresh = _fresh(out, src)
    assert fresh["status"] == "stale"
    assert fresh["modified"] == ["a.py"]


# --- 2: a capped index is not stale forever, and reports what it discovered


@pytest.mark.parametrize("cap", [["--max-files", "1"], ["--max-bytes", "30"]])
def test_a_capped_index_reads_current(tmp_path: Path, cap: list[str]) -> None:
    src = tmp_path / "src"
    _write(src / "a.py", "def f():\n    return 1\n")
    _write(src / "b.py", "def g():\n    return 2\n")
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl", *cap]) == 0

    report = index_status(out, src)
    assert report["freshness"]["status"] == "current", report["freshness"]
    assert report["contents"]["files_discovered"] == 2
    assert report["contents"]["files_parsed"] == 1

    _write(src / "c.py", "def h():\n    return 3\n")  # sorts after the cut: cut again
    assert _fresh(out, src)["status"] == "current"

    _write(src / "0.py", "def e():\n    return 0\n")  # sorts first: a rebuild swaps it in
    fresh = _fresh(out, src)
    assert (fresh["added"], fresh["removed"]) == (["0.py"], ["a.py"])


def test_the_refresh_hint_does_not_drop_the_builds_flags(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.py", "def f():\n    return 1\n")
    _write(src / "b.py", "def g():\n    return 2\n")
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out), "--exclude", "b.py"]) == 0
    _write(src / "c.py", "def h():\n    return 3\n")

    text = format_status(index_status(out, src))
    assert "[STALE]" in text
    # A bare `build SRC -o OUT --incremental` would index the excluded b.py.
    assert f"-o {out} --incremental" not in text
    assert "--incremental" in text and "flags" in text


# --- 3: HEAD checks: an indexed subdirectory, and commits already indexed


def test_a_commit_outside_the_indexed_subdirectory_is_not_stale(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sub = repo / "sub"
    _write(sub / "a.py", "def f():\n    return 1\n")
    _write(repo / "sibling" / "x.py", "X = 1\n")
    _write(repo / ".gitignore", ".r2g/\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    out = sub / ".r2g"
    assert main(["build", str(sub), "-o", str(out), "--formats", "jsonl"]) == 0

    _write(repo / "sibling" / "x.py", "X = 2\n")
    _git(repo, "commit", "-qam", "sibling only")

    fresh = _fresh(out, sub)
    assert fresh["commit_moved"] is False
    assert fresh["status"] == "current", fresh


def test_committing_already_indexed_edits_is_not_stale(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "a.py", "def f():\n    return 1\n")
    _write(repo / ".gitignore", ".r2g/\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _write(repo / "a.py", "def f():\n    return 2\n")
    out = repo / ".r2g"
    assert main(["build", str(repo), "-o", str(out), "--formats", "jsonl"]) == 0
    _git(repo, "commit", "-qam", "commit the indexed edit")

    fresh = _fresh(out, repo)
    assert fresh["commit_moved"] is False
    assert fresh["status"] == "current", fresh

    # A commit that does change an indexed file still reads as stale.
    _write(repo / "a.py", "def f():\n    return 3\n")
    _git(repo, "commit", "-qam", "a real change")
    assert _fresh(out, repo)["commit_moved"] is True


# --- 4: the Python walk does not enter junctions or directory links


def _link_dir(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"cannot create a directory link: {exc}")


@pytest.mark.parametrize("native", _ENGINES)
def test_the_walk_does_not_follow_a_directory_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    root = tmp_path / "root"
    _write(root / "pkg" / "a.py", "x = 1\n")
    _write(tmp_path / "elsewhere" / "b.py", "y = 2\n")
    _link_dir(root / "pkg" / "out", tmp_path / "elsewhere")
    _link_dir(root / "pkg" / "loop", root)  # a loop the walk must not chase

    assert _walk_files(root) == [root / "pkg" / "a.py"]


# --- 5: walk mode counts the vendor/build directories it prunes


@pytest.mark.parametrize("native", _ENGINES)
def test_both_walks_count_pruned_vendor_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    _write(tmp_path / "a.py", "x = 1\n")
    _write(tmp_path / "node_modules" / "m.js", "var m;\n")
    _write(tmp_path / "pkg" / "build" / "b.py", "y = 2\n")
    stats: dict[str, Any] = {}
    assert _walk_files(tmp_path, stats=stats) == [tmp_path / "a.py"]
    assert stats == {"skipped_vendor_dir": 2}


# --- 6: a tracked file deleted from the tree is not "unreadable"


@pytest.mark.parametrize("native", _ENGINES)
def test_a_deleted_tracked_file_is_not_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    _write(tmp_path / "a.py", "x = 1\n")
    _write(tmp_path / "b.py", "y = 2\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    (tmp_path / "b.py").unlink()

    stats: dict[str, Any] = defaultdict(int)
    found = [rel for rel, _ in discover(tmp_path, stats=stats, announce=False)]
    assert found == ["a.py"]
    assert stats["discovery"] == "git"
    assert not stats.get("skipped_unreadable")


# --- 7: a build removes the staging dirs a killed build left behind


def test_a_build_sweeps_staging_dirs_of_dead_builds(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.py", "def f():\n    return 1\n")
    out = tmp_path / "out"
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    dead = tmp_path / f".out.staging.{proc.pid}.deadbeef"
    live = tmp_path / f".out.staging.{os.getpid()}.0badc0de"
    other = tmp_path / f".other.staging.{proc.pid}.deadbeef"
    huge = tmp_path / ".out.staging.2147483648.deadbeef"  # overflowed os.kill
    for d in (dead, live, other, huge):
        _write(d / "agent" / "nodes.jsonl", "{}\n")

    assert main(["build", str(src), "-o", str(out), "--formats", "jsonl"]) == 0
    assert not dead.exists()
    assert live.exists() and other.exists() and huge.exists()
    assert json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))


def test_nul_delimited_git_paths_keep_a_leading_space(tmp_path: Path) -> None:
    from repo2graph.integrity import run_git

    repo = tmp_path / "repo"
    _write(repo / " a.py", "X = 1\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _write(repo / " a.py", "X = 2\n")
    _git(repo, "commit", "-qam", "edit")
    out = run_git(repo, ["diff", "--name-only", "-z", "HEAD~1", "HEAD"], strip=False)
    assert out is not None and out.split("\0")[0] == " a.py"


def test_the_output_dir_takes_no_slot_under_max_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "z.py", "Z = 1\n")
    out = repo / "out"
    assert (
        main(["build", str(repo), "-o", str(out), "--formats", "overview", "--max-files", "1"]) == 0
    )
    fresh = _fresh(out, repo)
    assert fresh["status"] == "current" and not fresh.get("removed"), fresh


def test_a_path_re_created_after_a_rename_is_still_compared(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "a.py", "A = 1\n")
    _write(repo / ".gitignore", ".r2g/\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    before = (repo / "a.py").stat().st_mtime
    out = repo / ".r2g"
    assert (
        main(["build", str(repo), "-o", str(out), "--formats", "jsonl", "--include", "a.py"]) == 0
    )
    _git(repo, "mv", "a.py", "z.py")
    _write(repo / "a.py", "A = 2\n")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-qm", "rename and re-create")
    os.utime(repo / "a.py", (before, before))  # an mtime from before the build

    fresh = _fresh(out, repo)
    assert fresh["status"] == "stale", fresh
