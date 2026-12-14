"""Regression tests for CodeRabbit round-2 fixes in export.py and fetch.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph import export, fetch, graph


def test_index_github_refuses_foreign_file_created_during_build(tmp_path, mini_repo, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    real_build = graph.build

    def fake_clone(spec, workdir, ref=None, depth=0, token=None):
        return mini_repo

    def build_and_drop_foreign(*args, **kwargs):
        (out / "notes.txt").write_text("keep me", encoding="utf8")
        return real_build(*args, **kwargs)

    monkeypatch.setattr(fetch, "clone", fake_clone)
    monkeypatch.setattr(fetch, "head_sha", lambda _p: "deadbeef1234")
    monkeypatch.setattr(graph, "build", build_and_drop_foreign)

    with pytest.raises(ValueError, match="non-repo2graph files"):
        fetch.index_github("owner/repo", out, formats="jsonl", no_chunks=True)

    assert (out / "notes.txt").read_text(encoding="utf8") == "keep me"
    assert not (out / "agent").exists()


def test_index_github_allows_rebuild_over_existing_index(tmp_path, mini_repo, monkeypatch):
    out = tmp_path / "out"

    monkeypatch.setattr(fetch, "clone", lambda *a, **k: mini_repo)
    monkeypatch.setattr(fetch, "head_sha", lambda _p: "deadbeef1234")

    meta1 = fetch.index_github("owner/repo", out, formats="jsonl", no_chunks=True)
    assert meta1["repo"] == "owner/repo"
    assert (out / "agent" / "manifest.json").is_file()

    # Re-indexing over an existing repo2graph index (including index.json) succeeds with force=False.
    meta2 = fetch.index_github("owner/repo", out, formats="jsonl", no_chunks=True, force=False)
    assert meta2["repo"] == "owner/repo"
    assert (out / "agent" / "manifest.json").is_file()


def test_dump_all_force_false_refuses_foreign_file_beside_index(tmp_path, mini_repo):
    out = tmp_path / "out"
    g = graph.build(mini_repo, jobs=1)
    export.dump_all(g, None, out, {"jsonl"}, force=False)
    (out / "foreign.txt").write_text("do not delete", encoding="utf8")

    with pytest.raises(ValueError, match="non-repo2graph files"):
        export.dump_all(g, None, out, {"jsonl"}, force=False)

    assert (out / "foreign.txt").read_text(encoding="utf8") == "do not delete"


def _make_swap_dirs(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "target"
    staging = tmp_path / "staging"
    (target / "agent").mkdir(parents=True)
    (target / "agent" / "manifest.json").write_text('{"build":"old"}', encoding="utf8")
    (target / "local.json").write_text('{"build_id":"old"}', encoding="utf8")
    (staging / "agent").mkdir(parents=True)
    (staging / "agent" / "manifest.json").write_text('{"build":"new"}', encoding="utf8")
    (staging / "local.json").write_text('{"build_id":"new"}', encoding="utf8")
    return staging, target


def test_swap_entries_restores_old_index_when_backup_rename_interrupted_after_move(
    tmp_path, monkeypatch
):
    staging, target = _make_swap_dirs(tmp_path)
    real_rename = export._rename

    def interrupt_after_backup(src: Path, dst: Path) -> None:
        real_rename(src, dst)
        if src.parent == target and dst.name.startswith(".agent.old."):
            raise KeyboardInterrupt("interrupted right after backup rename")

    monkeypatch.setattr(export, "_rename", interrupt_after_backup)

    with pytest.raises(KeyboardInterrupt):
        export._swap_entries(staging, target)

    assert (target / "agent" / "manifest.json").read_text(encoding="utf8") == '{"build":"old"}'
    assert (target / "local.json").read_text(encoding="utf8") == '{"build_id":"old"}'


def test_swap_entries_preserves_old_index_when_backup_rename_fails_before_move(
    tmp_path, monkeypatch
):
    staging, target = _make_swap_dirs(tmp_path)
    real_rename = export._rename

    def fail_before_backup(src: Path, dst: Path) -> None:
        if src.parent == target and dst.name.startswith(".agent.old."):
            raise OSError("sharing violation before move")
        real_rename(src, dst)

    monkeypatch.setattr(export, "_rename", fail_before_backup)

    with pytest.raises(OSError, match="sharing violation"):
        export._swap_entries(staging, target)

    assert (target / "agent" / "manifest.json").read_text(encoding="utf8") == '{"build":"old"}'
    assert (target / "local.json").read_text(encoding="utf8") == '{"build_id":"old"}'
