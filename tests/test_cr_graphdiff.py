"""Regression tests for the graphdiff review findings GD-1 to GD-9."""

from __future__ import annotations

import subprocess
from pathlib import Path

from repo2graph.graphdiff import (
    DiffSpans,
    _spans_to_check,
    diff_graphs,
    get_git_diff_spans,
    pytest_python_files,
    render_pr_summary_text,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b")
    _git(tmp_path, "config", "user.name", "a")
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "1")
    return tmp_path


def _sym(path: str, qual: str, body: str):
    nid = f"sym:{path}::{qual}"
    node = {"id": nid, "type": "symbol", "kind": "method", "path": path, "qualname": qual}
    return node, {"node_id": nid, "start_line": 1, "end_line": 1, "text": "hdr\n" + body}


def test_gd1_directive_comments_are_not_inert(tmp_path):
    repo = _repo(
        tmp_path,
        {
            "f.go": "//go:build linux\npackage x\n",
            "s.rb": "# frozen_string_literal: true\n",
            "s.sh": "#!/bin/bash\n",
        },
    )
    (repo / "f.go").write_text("//go:build windows\npackage x\n")
    (repo / "s.rb").write_text("# frozen_string_literal: false\n")
    (repo / "s.sh").write_text("#!/bin/sh\n")
    assert set(get_git_diff_spans("HEAD", repo)) == {"f.go", "s.rb", "s.sh"}


def test_gd2_text_summary_escapes_names():
    out = render_pr_summary_text(
        {
            "modified_symbols": ["x\n::error::a"],
            "impacted_callers": ["y\n::error::b"],
            "affected_tests": ["t\n::error::c"],
            "module_level_changes": ["m\n::warning::d"],
        }
    )
    assert not any(ln.lstrip().startswith("::") for ln in out.splitlines())


def test_gd3_ambiguous_removed_bodies_are_not_paired():
    body = "def __init__(self): pass"
    (a, ca), (b, cb), (c, cc) = (
        _sym("a.py", "A.__init__", body),
        _sym("b.py", "B.__init__", body),
        _sym("c.py", "C.__init__", body),
    )
    d = diff_graphs([a, b], [], [c], [], old_chunks=[ca, cb], new_chunks=[cc])
    assert d["renamed"] == []
    assert len(d["removed_nodes"]) == 2


def test_gd3_ambiguous_removed_qualnames_are_not_possible_renames():
    (a, ca), (b, cb), (c, cc) = (
        _sym("a.py", "run", "return 1"),
        _sym("b.py", "run", "return 2"),
        _sym("c.py", "run", "return 3"),
    )
    d = diff_graphs([a, b], [], [c], [], old_chunks=[ca, cb], new_chunks=[cc])
    assert d["possible_renames"] == []


def test_gd5_file_named_like_revision(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    (repo / "HEAD").write_text("x\n")
    _git(repo, "add", "-A")
    assert "HEAD" in get_git_diff_spans("HEAD", repo)


def test_gd6_untracked_file_marks_selection_incomplete(tmp_path):
    repo = _repo(tmp_path, {"m.py": "x = 1\n"})
    assert not get_git_diff_spans("HEAD", repo).incomplete
    (repo / "new.py").write_text("def h(): pass\n")
    assert "untracked" in " ".join(get_git_diff_spans("HEAD", repo).incomplete)


def test_gd8_spans_to_check_keeps_incomplete():
    given = DiffSpans()
    given.incomplete.append("why")
    given["a.py"] = []
    assert _spans_to_check(None, None, None, None, given, None).incomplete == ["why"]


def test_gd9_non_table_pytest_config_is_ignored(tmp_path):
    (tmp_path / ".git").mkdir()
    for text in ("[tool.pytest]\nini_options = 1\n", "[tool]\npytest = 1\n"):
        (tmp_path / "pyproject.toml").write_text(text)
        assert pytest_python_files(tmp_path) == ()
