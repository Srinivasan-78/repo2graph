"""Regressions for the CLI review findings (CLI-1..CLI-4)."""

import json
from pathlib import Path

import pytest

from repo2graph.cli import main
from repo2graph.integrity import validate_outdir


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "secrets").mkdir()
    (repo / "docs" / "a.py").write_text("def f():\n    return 1\n")
    (repo / "secrets" / "s.py").write_text("def g():\n    return 2\n")
    return repo


def test_build_without_jsonl_refuses_over_existing_index(tmp_path, capsys):
    repo = _repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out), "--formats", "jsonl"]) == 0
    with pytest.raises(SystemExit) as exc:
        main(["build", str(repo), "-o", str(out), "--formats", "html"])
    assert "jsonl" in str(exc.value)
    assert (out / "agent" / "nodes.jsonl").is_file()


def test_outdir_refuses_home_and_its_parents_even_with_force(tmp_path, monkeypatch):
    home = tmp_path / "users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    for bad in (home, home.parent):
        with pytest.raises(ValueError, match="home directory"):
            validate_outdir(bad, force=True)
    validate_outdir(home / "proj" / ".r2g", force=True)


def test_outdir_refuses_dir_holding_a_git_dir_even_with_force(tmp_path):
    (tmp_path / "proj" / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match=r"\.git"):
        validate_outdir(tmp_path / "proj", force=True)


def test_index_status_flags_truncated_nodes(tmp_path, capsys):
    repo = _repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out)]) == 0
    capsys.readouterr()
    assert main(["index-status", str(out), "-r", str(repo)]) == 0
    nodes = out / "agent" / "nodes.jsonl"
    nodes.write_bytes(nodes.read_bytes()[:50])
    capsys.readouterr()
    assert main(["index-status", str(out), "-r", str(repo)]) == 1
    text = capsys.readouterr().out
    assert "[CORRUPT]" in text and "[CURRENT]" not in text


def test_secret_skip_counts_only_files_the_include_selected(tmp_path):
    repo = _repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out), "--include", "docs/**"]) == 0
    stats = json.loads((out / "agent" / "stats.json").read_text())
    assert not stats.get("skipped_secret")
    assert not stats.get("skipped_secret_dir_source")
