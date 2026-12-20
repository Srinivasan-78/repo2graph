"""What the index build leaves out is counted, and the count is shown.

Discovery used to drop tracked symlinks, submodule entries and unlistable
directories with no record; `index-status` hid some skip counters and every
sign that a build hit a limit; MCP replies from an incomplete index carried no
warning.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from repo2graph import discovery
from repo2graph._native import get_rust_core
from repo2graph.cli import main
from repo2graph.discovery import _walk_files, discover
from repo2graph.export import _SKIP_STAT_LABELS
from repo2graph.mcp.server import run_tool
from repo2graph.status import _SKIP_LABELS, format_status, index_status
from tests.conftest import build_mini_index, write_mini_repo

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


def _discover_stats(root: Path) -> tuple[list[str], dict[str, Any]]:
    stats: dict[str, Any] = defaultdict(int)
    found = [rel for rel, _ in discover(root, stats=stats, announce=False)]
    return found, dict(stats)


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env)
    if proc.returncode != 0:
        pytest.skip(f"git unavailable: {proc.stderr.decode('utf8', 'replace')[:120]}")


# --- 11: symlinks and submodule entries are counted, not silently dropped


@pytest.mark.parametrize("native", _ENGINES)
def test_a_tracked_submodule_entry_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "sub").mkdir()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "a.py")
    # A gitlink: what `git submodule add` records, without needing a remote.
    sha = "1" * 40
    _git(tmp_path, "update-index", "--add", "--cacheinfo", f"160000,{sha},sub")

    found, stats = _discover_stats(tmp_path)
    assert found == ["a.py"]
    assert stats["discovery"] == "git"
    assert stats.get("skipped_not_regular") == 1


@pytest.mark.parametrize("native", _ENGINES)
def test_a_symlinked_file_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    try:
        (tmp_path / "link.py").symlink_to(tmp_path / "a.py")
    except OSError as e:
        pytest.skip(f"cannot create symlinks here: {e}")

    found, stats = _discover_stats(tmp_path)
    assert found == ["a.py"]  # still not indexed: only the drop is new
    assert stats.get("skipped_not_regular") == 1


# --- 13: a directory the walk cannot list is counted


@pytest.mark.parametrize("native", _ENGINES)
def test_walking_an_unlistable_root_counts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    _engine(monkeypatch, native)
    stats: dict[str, Any] = {}
    assert _walk_files(tmp_path / "missing", stats=stats) == []
    assert stats == {"skipped_unreadable_dir": 1}


def test_a_directory_the_python_walk_cannot_list_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "locked").mkdir()
    (tmp_path / "locked" / "b.py").write_text("y = 2\n", encoding="utf8")
    real_scandir = os.scandir
    locked = str(tmp_path / "locked")

    def scandir(path: Any = ".") -> Any:
        if os.fspath(path) == locked:
            raise PermissionError(13, "Permission denied", locked)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(discovery, "_git_files", lambda root: None)

    found, stats = _discover_stats(tmp_path)
    assert found == ["a.py"]
    assert stats["discovery"] == "walk"
    assert stats.get("skipped_unreadable_dir") == 1


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid"), reason="POSIX permissions")
@pytest.mark.parametrize("native", _ENGINES)
def test_an_unreadable_directory_is_counted_by_both_walks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every directory")
    _engine(monkeypatch, native)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "b.py").write_text("y = 2\n", encoding="utf8")
    locked.chmod(0)
    try:
        stats: dict[str, Any] = {}
        files = _walk_files(tmp_path, stats=stats)
    finally:
        locked.chmod(0o755)
    assert files == [tmp_path / "a.py"]
    assert stats == {"skipped_unreadable_dir": 1}


# --- 16: every skip counter discovery writes has a label in both tables


def test_every_discovery_skip_counter_is_labelled() -> None:
    source = Path(discovery.__file__).read_text(encoding="utf8")
    written = set(re.findall(r'"(skipped_[a-z_]+)"', source))
    assert {"skipped_outside", "skipped_not_regular", "skipped_unreadable_dir"} <= written
    assert written - {k for k, _ in _SKIP_LABELS} == set()
    assert written - {k for k, _ in _SKIP_STAT_LABELS} == set()


@pytest.fixture
def built(tmp_path: Path) -> tuple[Path, Path]:
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.py").write_text("def f():\n    return g()\n\n\ndef g():\n    return 1\n")
    (src / "b.py").write_text("def h():\n    return 2\n")
    # Outside the source tree, so no ignore rule (the checkout's own included) touches it.
    out = tmp_path / "out"
    assert main(["build", str(src), "-o", str(out)]) == 0
    return src, out


def _patch_stats(out: Path, **extra: int) -> None:
    path = out / "agent" / "stats.json"
    stats = json.loads(path.read_text(encoding="utf8"))
    stats.update(extra)
    path.write_text(json.dumps(stats), encoding="utf8")


def test_index_status_shows_files_dropped_through_an_outside_link(built: tuple[Path, Path]) -> None:
    src, out = built
    assert index_status(out, src)["discovery"]["skipped"] == {}
    _patch_stats(out, skipped_outside=2)
    report = index_status(out, src)
    assert report["discovery"]["skipped"]["skipped_outside"] == 2
    assert report["discovery"]["skipped_total"] == 2
    text = format_status(report)
    assert "skipped        nothing" not in text
    assert "reached through a directory link out of the repo" in text


def test_skipped_total_counts_files_not_subsets_or_directories(built: tuple[Path, Path]) -> None:
    src, out = built
    assert index_status(out, src)["discovery"]["skipped"] == {}
    _patch_stats(out, skipped_secret=3, skipped_secret_dir_source=2, skipped_unreadable_dir=1)
    # The 3 secret files; the 2 are a subset of those 3 and the 1 is a
    # directory, so neither adds.
    assert index_status(out, src)["discovery"]["skipped_total"] == 3


# --- 12a: index-status reports an incomplete build and parse skips


def test_index_status_reports_a_build_that_hit_a_limit(tmp_path: Path) -> None:
    src = write_mini_repo(tmp_path)
    out = tmp_path / "idx"
    assert (
        main(["build", str(src), "-o", str(out), "--max-nodes", "3", "--limit-policy", "truncate"])
        == 0
    )
    report = index_status(out, src)
    assert report["index"]["incomplete"] is True
    assert "nodes_dropped" in report["index"]["limits_hit"]
    text = format_status(report)
    assert "[INCOMPLETE]" in text.splitlines()[0]
    assert "nodes_dropped=" in text


def test_index_status_reports_files_parsed_without_symbols(built: tuple[Path, Path]) -> None:
    src, out = built
    _patch_stats(out, skipped_parse_timeout=2, skipped_parse_crash=1)
    report = index_status(out, src)
    assert report["index"]["incomplete"] is False
    assert report["parsing"]["files_parse_timeout"] == 2
    assert report["parsing"]["files_parse_crash"] == 1
    assert "3 file(s) indexed bare: 2 parse timeout(s), 1 crash(es)" in format_status(report)


def test_a_complete_index_says_nothing_new(built: tuple[Path, Path]) -> None:
    src, out = built
    report = index_status(out, src)
    assert report["index"]["incomplete"] is False
    assert report["index"]["limits_hit"] == {}
    text = format_status(report)
    assert "[INCOMPLETE]" not in text and "no symbols" not in text


# --- 12b: MCP replies from an incomplete index lead with a note


def test_mcp_replies_from_a_truncated_index_lead_with_a_note(tmp_path: Path) -> None:
    src = write_mini_repo(tmp_path)
    out = tmp_path / "idx"
    main(
        [
            "build",
            str(src),
            "-o",
            str(out),
            "--formats",
            "jsonl,overview",
            "--max-edges",
            "2",
            "--limit-policy",
            "truncate",
        ]
    )
    for tool, args in (("repo_search", {"query": "a"}), ("repo_map", {})):
        text = run_tool(out, None, tool, args)
        assert text.startswith(
            "_note: this index is incomplete: the build hit a limit (edges_dropped)"
        )


def test_mcp_note_names_files_kept_without_symbols(tmp_path: Path) -> None:
    out = build_mini_index(write_mini_repo(tmp_path), tmp_path / "idx")
    manifest_path = out / "agent" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    manifest["counts"]["skipped_parse_crash"] = 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    text = run_tool(out, None, "repo_search", {"query": "a"})
    assert text.startswith("_note: this index is incomplete: 1 file(s) have no symbols")


def test_mcp_replies_from_a_complete_index_carry_no_incomplete_note(tmp_path: Path) -> None:
    out = build_mini_index(write_mini_repo(tmp_path), tmp_path / "idx")
    assert "this index is incomplete" not in run_tool(out, None, "repo_search", {"query": "a"})


# --- the notes the server prepends are paid for out of the tool's budget


def test_mcp_notes_on_an_incomplete_index_stay_within_budget_tokens(tmp_path: Path) -> None:
    from repo2graph.query import count_tokens

    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "m.py").write_text(
        "".join(
            f"def ledger_total_{i}(x):\n    '''ledger total {i}'''\n"
            + "    y = x + 1\n" * 12
            + f"    return ledger_total_{(i + 1) % 200}(y)\n\n\n"
            for i in range(200)
        )
    )
    out = tmp_path / "idx"
    main(["build", str(src), "-o", str(out), "--formats", "jsonl,overview", "--max-edges", "5",
          "--limit-policy", "truncate"])  # fmt: skip
    for budget in (300, 600, 2000):
        for paging in ({}, {"cursor": ""}):
            args = {"query": "ledger total", "budget_tokens": budget, **paging}
            reply = run_tool(out, None, "repo_search", args)
            assert reply.startswith("_note: this index is incomplete")
            assert count_tokens(reply) <= budget, (budget, paging)


def test_a_reply_from_a_moved_index_stays_within_budget_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    from repo2graph.query import count_tokens

    server = importlib.import_module("repo2graph.mcp.server")  # the package exports a wrapper
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "m.py").write_text(
        "".join(
            f"def ledger_total_{i}(x):\n    '''ledger total {i}'''\n"
            + "    y = x + 1\n" * 12
            + f"    return ledger_total_{(i + 1) % 200}(y)\n\n\n"
            for i in range(200)
        )
    )
    out = tmp_path / "idx"
    assert main(["build", str(src), "-o", str(out)]) == 0
    monkeypatch.setattr(server, "_generation_moved", lambda *a: True)
    for budget in (300, 600, 2000):
        for paging in ({}, {"cursor": ""}):
            args = {"query": "ledger total", "budget_tokens": budget, **paging}
            reply = run_tool(out, None, "repo_search", args)
            assert reply.startswith(server.MOVED_NOTE)
            assert count_tokens(reply) <= budget, (budget, paging)


@pytest.mark.parametrize("query", ["handler request", "zzqx nothing matches this"])
def test_no_reply_is_longer_than_the_budget_it_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    """Every note at once (incomplete, moved, defaulted args, cut) and the empty message."""
    import importlib
    import re

    from repo2graph.query import count_tokens

    server = importlib.import_module("repo2graph.mcp.server")
    out = build_mini_index(write_mini_repo(tmp_path), tmp_path / "idx")
    manifest_path = out / "agent" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    manifest["counts"].update(skipped_parse_crash=3, skipped_parse_timeout=2)
    manifest["limits_hit"] = ["edges_dropped", "nodes_dropped", "chunks_dropped"]
    manifest["incomplete"] = True
    manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    monkeypatch.setattr(server, "_generation_moved", lambda *a: True)
    for budget in (1, 2, 17, 64, 128, 200, 255, 256, 300, 400):
        for paging in ({}, {"cursor": ""}):
            args = {"query": query, "budget_tokens": budget, "k": "x", "hops": "y", **paging}
            reply = run_tool(out, None, "repo_search", args)
            raised = re.search(r"budget_tokens=\d+ is below the minimum; used (\d+)", reply)
            used = int(raised.group(1)) if raised else budget
            assert used >= 256 and count_tokens(reply) <= used, (budget, paging, reply[:300])


def test_an_extension_without_walk_files_counted_falls_back_to_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    (tmp_path / "a.py").write_text("x = 1\n")
    old = SimpleNamespace(walk_files=lambda *a: pytest.fail("the old walk cannot count"))
    monkeypatch.setattr(discovery, "get_rust_core", lambda: old)
    stats: dict[str, Any] = {}
    files = _walk_files(tmp_path / "missing", stats=stats)
    assert files == [] and stats.get("skipped_unreadable_dir") == 1
    assert [p.name for p in _walk_files(tmp_path, stats={})] == ["a.py"]


def test_a_complete_fresh_index_reserves_nothing_from_the_budget(
    built: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No note is coming, so the tool gets the whole budget and is called as before."""
    import repo2graph.mcp as pkg

    _, out = built
    seen: list[dict[str, Any]] = []

    def spy(index: Any, query: str, **kw: Any) -> str:  # no reserve_tokens parameter
        seen.append(kw)
        return "ok"

    monkeypatch.setattr(pkg, "tool_repo_search", spy)
    assert run_tool(out, None, "repo_search", {"query": "a", "budget_tokens": 120}) == "ok"
    assert seen and "reserve_tokens" not in seen[0]
