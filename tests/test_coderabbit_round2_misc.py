"""Regression tests for CodeRabbit round-2 review fixes."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from repo2graph import graphdiff, tasks
from repo2graph.cache import ResultCache
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.mcp.common import INDEX_DIRNAME, open_index
from repo2graph.mcp.server import REFRESHING_NOTE, run_resource_read, run_tool


def _write_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf8")
    return root


# ---------------------------------------------------------------------------
# 1. Renamed files: old path unavailable to test selection, destination kept.
# ---------------------------------------------------------------------------


def test_renamed_file_old_path_is_marked_deleted_and_destination_is_kept():
    diff = (
        "diff --git a/tests/test_old.py b/tests/test_new.py\n"
        "similarity index 100%\n"
        "rename from tests/test_old.py\n"
        "rename to tests/test_new.py\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert dict(spans) == {"tests/test_new.py": []}
    assert spans.deleted == {"tests/test_old.py"}


def test_renamed_modified_quoted_file_marks_old_path_deleted():
    diff = (
        'diff --git "a/tests/test old.py" "b/tests/test new.py"\n'
        "similarity index 80%\n"
        'rename from "tests/test old.py"\n'
        'rename to "tests/test new.py"\n'
        '--- "a/tests/test old.py"\n'
        '+++ "b/tests/test new.py"\n'
        "@@ -1,2 +1,2 @@\n"
        "-def test_a(): pass\n"
        "+def test_b(): pass\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert dict(spans) == {"tests/test new.py": [(1, 2)]}
    assert spans.deleted == {"tests/test old.py"}


def test_copied_file_does_not_mark_source_deleted():
    diff = (
        "diff --git a/src/orig.py b/src/copy.py\n"
        "similarity index 100%\n"
        "copy from src/orig.py\n"
        "copy to src/copy.py\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert dict(spans) == {"src/copy.py": []}
    assert spans.deleted == set()


def test_rename_swap_keeps_repopulated_old_path_available_in_both_orders():
    block_a_to_b = (
        "diff --git a/a.py b/b.py\nsimilarity index 100%\nrename from a.py\nrename to b.py\n"
    )
    block_c_to_a = (
        "diff --git a/c.py b/a.py\nsimilarity index 100%\nrename from c.py\nrename to a.py\n"
    )
    spans_forward = graphdiff.parse_git_diff_ranges(block_a_to_b + block_c_to_a)
    assert spans_forward.deleted == {"c.py"}
    assert "a.py" in spans_forward
    assert "b.py" in spans_forward

    spans_reverse = graphdiff.parse_git_diff_ranges(block_c_to_a + block_a_to_b)
    assert spans_reverse.deleted == {"c.py"}
    assert "a.py" in spans_reverse
    assert "b.py" in spans_reverse


# ---------------------------------------------------------------------------
# 2. Resource read installing a refreshed index invalidates cached tool replies.
# ---------------------------------------------------------------------------


def test_search_after_resource_read_refreshes_index_does_not_return_stale_cache(tmp_path):
    repo = _write_repo(tmp_path / "repo", {"mod.py": "def alpha_v1():\n    return 1\n"})
    out = tmp_path / "index"
    dump_all(build(repo, jobs=1), iter_chunks(build(repo, jobs=1)), out, {"jsonl"})

    cache = ResultCache(max_size=32, ttl=60.0)
    first = run_tool(out, repo, "repo_search", {"query": "alpha"}, cache=cache)
    assert "alpha_v1" in first

    # Rebuild the index with a new symbol and ensure mtime/build_id advance.
    time.sleep(0.02)
    _write_repo(repo, {"mod.py": "def alpha_v2():\n    return 2\n"})
    g2 = build(repo, jobs=1)
    dump_all(g2, iter_chunks(g2), out, {"jsonl"})

    # A resource read without `cache` opens and installs the refreshed index.
    map_text, _mime = run_resource_read(out, "repo2graph://map")
    assert "mod.py" in map_text

    # Subsequent search with `cache` must answer from the refreshed index, not v1.
    second = run_tool(out, repo, "repo_search", {"query": "alpha"}, cache=cache)
    assert "alpha_v2" in second
    assert "alpha_v1" not in second

    # Subsequent identical search on the same generation hits the cache.
    before_hits = cache.stats()["hits"]
    third = run_tool(out, repo, "repo_search", {"query": "alpha"}, cache=cache)
    assert third == second
    assert cache.stats()["hits"] == before_hits + 1


# ---------------------------------------------------------------------------
# 3. Recover if the background refresh worker cannot start.
# ---------------------------------------------------------------------------


def test_refresh_in_background_releases_reservation_when_thread_start_fails(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path / "repo", {"mod.py": "def alpha():\n    return 1\n"})
    out = repo / INDEX_DIRNAME
    open_index(out, repo)

    orig_start = threading.Thread.start

    def fail_start(self):
        if self.name == "r2g-refresh":
            raise RuntimeError("can't start new thread")
        return orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    assert tasks.refresh_in_background(repo, out) is False
    assert out.resolve() not in tasks._next_refresh

    # Once threads can start again, a later call retries instead of staying stuck.
    monkeypatch.undo()
    started = threading.Event()
    monkeypatch.setattr(tasks, "build_index", lambda *a, **kw: started.set())
    try:
        assert tasks.refresh_in_background(repo, out) is True
        assert started.wait(timeout=2.0)
    finally:
        with tasks._refresh_lock:
            tasks._next_refresh.pop(out.resolve(), None)
            tasks._refresh_failed.discard(out.resolve())


def test_run_tool_returns_reply_with_stale_note_when_refresh_worker_cannot_start(
    tmp_path, monkeypatch
):
    repo = _write_repo(tmp_path / "repo", {"mod.py": "def alpha():\n    return 1\n"})
    out = repo / INDEX_DIRNAME
    open_index(out, repo)

    # Make the index stale relative to the working tree.
    time.sleep(0.02)
    _write_repo(repo, {"mod.py": "def alpha():\n    return 2\n"})

    orig_start = threading.Thread.start

    def fail_start(self):
        if self.name == "r2g-refresh":
            raise RuntimeError("can't start new thread")
        return orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    reply = run_tool(out, repo, "repo_search", {"query": "alpha"})
    assert "alpha" in reply
    assert reply.startswith("_note: index may be stale")
    assert REFRESHING_NOTE not in reply

    # Reservation was released, so when thread startup recovers, the next call refreshes.
    monkeypatch.undo()
    started = threading.Event()
    monkeypatch.setattr(tasks, "build_index", lambda *a, **kw: started.set())
    try:
        reply2 = run_tool(out, repo, "repo_search", {"query": "alpha"})
        assert reply2.startswith(REFRESHING_NOTE)
        assert started.wait(timeout=2.0)
    finally:
        with tasks._refresh_lock:
            tasks._next_refresh.pop(out.resolve(), None)
            tasks._refresh_failed.discard(out.resolve())
