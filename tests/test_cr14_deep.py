"""Regression tests: trees and chains deeper than the recursion limit."""

from __future__ import annotations

import inspect
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from repo2graph import discovery, fetch
from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def _index(tmp_path: Path, files: dict[str, str]) -> Path:
    src, out = tmp_path / "src", tmp_path / "idx"
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text, encoding="utf8", newline="\n")
    assert main(["build", str(src), "-o", str(out)]) in (0, None)
    return out


DEEP = 1100  # past the default recursion limit of 1000


def test_the_outside_link_check_takes_a_tree_deeper_than_the_recursion_limit(tmp_path):
    root = tmp_path.resolve()
    deep = root.joinpath(*["a"] * DEEP)
    assert discovery._drop_linked_out([("x.py", deep / "x.py")], root, {}) == [
        ("x.py", deep / "x.py")
    ]


@pytest.mark.skipif(os.name == "nt", reason="Windows path length limit")
def test_a_deep_tree_is_walked_and_removed(tmp_path, monkeypatch):
    # Before 3.12 `os.walk`, and before 3.13 `shutil.rmtree`, recurse once per level.
    # macOS has no path over 1024 characters, so the limit comes down to the tree instead.
    levels = 300
    top = tmp_path / "deep"
    top.mkdir()
    here = str(top)
    for _ in range(levels):
        here = os.path.join(here, "a")
        os.mkdir(here)
    Path(here, "x.py").write_text("x = 1\n", encoding="utf8")
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + levels - 50)
    try:
        assert [p.name for p in discovery._walk_files(top)] == ["x.py"]

        def too_deep(*a, **k):
            raise RecursionError

        monkeypatch.setattr(shutil, "rmtree", too_deep)
        fetch._rmtree(top)
        assert not top.exists()
    finally:
        sys.setrecursionlimit(limit)
        monkeypatch.undo()
        if top.exists():
            fetch._remove_deep(str(top))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_a_long_chain_of_test_helpers_is_followed_without_recursion(tmp_path):
    files = {"m.py": "def f():\n    return 1\n", "tests/__init__.py": ""}
    files["tests/h0.py"] = "import m\n"
    for i in range(1, DEEP):
        files[f"tests/h{i}.py"] = f"from tests import h{i - 1}\n"
    files["tests/test_x.py"] = f"from tests import h{DEEP - 1}\n\n\ndef test_a():\n    pass\n"
    out = _index(tmp_path, files)
    repo = tmp_path / "src"
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    (repo / "m.py").write_text("def f():\n    return 2\n", encoding="utf8")
    found = find_affected_tests(Index(out), base_commit="HEAD", repo_path=repo)
    assert "tests/test_x.py" in found["affected_tests"]
