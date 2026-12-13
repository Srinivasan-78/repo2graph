"""When the background refresh may rebuild an index, and what it says when it cannot."""

from __future__ import annotations

import json
import os
import pkgutil
import threading
import time

import pytest

import repo2graph.tasks as tasks
from repo2graph import cli
from repo2graph.mcp.server import REFRESHING_NOTE, run_tool
from repo2graph.status import compute_freshness


@pytest.fixture(autouse=True)
def _fresh_refresh_state(monkeypatch):
    monkeypatch.setattr(tasks, "_next_refresh", {})
    monkeypatch.setattr(tasks, "_refresh_failed", set(), raising=False)
    monkeypatch.setattr("repo2graph.cli_build.shutil.which", lambda name: name)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf8")
    return root


def _refreshes_settled():
    for t in threading.enumerate():
        if t.name == "r2g-refresh":
            t.join(30)


def _build(project, *extra):
    argv = ["build", str(project), "-o", str(project / ".r2g"), "--jobs", "1", *extra]
    assert cli.main(argv) == 0


def _fresh(project):
    out = project / ".r2g"
    return compute_freshness(project, out, out / "agent")


# ---------- whose index it is ----------


def test_a_build_by_hand_over_a_set_up_index_is_the_users(project):
    out = project / ".r2g"
    assert cli.main(["setup", str(project)]) == 0
    _build(project, "--formats", "jsonl,overview,graphml")
    (project / "new.py").write_text("x = 1\n", encoding="utf8")
    assert not tasks.refresh_in_background(project, out)
    _refreshes_settled()
    assert (out / "human" / "graph.graphml").is_file()
    assert (out / ".gitignore").read_text(encoding="utf8") == tasks.AUTO_BUILD_GITIGNORE


def test_an_incremental_build_by_hand_is_the_users_even_when_it_skips(project, capsys):
    assert cli.main(["setup", str(project)]) == 0
    capsys.readouterr()
    for unchanged in (False, True):
        _build(project, "--incremental")
        assert json.loads(capsys.readouterr().out).get("unchanged", False) is unchanged
        assert not tasks.refresh_in_background(project, project / ".r2g")


def test_a_set_up_index_goes_on_refreshing(project, monkeypatch):
    out = project / ".r2g"
    assert cli.main(["setup", str(project)]) == 0
    for name in ("b.py", "c.py"):
        monkeypatch.setattr(tasks, "_next_refresh", {})
        (project / name).write_text("y = 1\n", encoding="utf8")
        assert _fresh(project).added == [name]
        assert tasks.refresh_in_background(project, out)
        _refreshes_settled()
        assert _fresh(project).is_current
    assert (out / ".gitignore").read_text(encoding="utf8") == tasks.AUTO_BUILD_GITIGNORE


@pytest.mark.parametrize(
    "step", ["repo2graph.lock.BuildLock.acquire", "repo2graph.integrity.validate_outdir"]
)
def test_a_refresh_yields_to_a_build_that_beat_it(project, monkeypatch, step):
    out = project / ".r2g"
    tasks.build_index(project, out)
    real = pkgutil.resolve_name(step)
    built = []

    def user_got_there_first(*args, **kwargs):
        if not built:
            built.append(True)
            _build(project, "--formats", "jsonl,graphml")
        return real(*args, **kwargs)

    monkeypatch.setattr(step, user_got_there_first)
    tasks.build_index(project, out)
    assert built
    assert (out / "human" / "graph.graphml").is_file()


def test_an_ignore_file_that_is_not_utf8_does_not_fail_the_refresh(project):
    out = project / ".r2g"
    tasks.build_index(project, out)
    (out / ".gitignore").write_bytes(b"# caf\xe9\n*\n")
    tasks.build_index(project, out)
    assert (out / ".gitignore").read_bytes() == b"# caf\xe9\n*\n"


# ---------- what counts as stale ----------


def test_a_chunked_large_file_is_not_stale(project):
    (project / ".repo2graph.toml").write_text(
        "chunk-large-files = true\nmax-file-mb = 0.1\n", encoding="utf8"
    )
    (project / "big.py").write_text("value = 1\n" * 15_000, encoding="utf8", newline="\n")
    tasks.build_index(project, project / ".r2g")
    later = time.time() + 5
    os.utime(project / "big.py", (later, later))
    fresh = _fresh(project)
    assert fresh.is_current, fresh.reasons
    assert fresh.files_checked == 3


def test_a_state_file_without_the_chunking_filter_still_works(project):
    _build(project)
    state_file = project / ".r2g" / "agent" / "index.state.json"
    state = json.loads(state_file.read_text(encoding="utf8"))
    del state["filters"]["chunk_large_files"]
    state_file.write_text(json.dumps(state), encoding="utf8")
    assert _fresh(project).is_current


# ---------- a refresh that keeps failing ----------


def test_a_refresh_that_fails_stops_being_promised(project, monkeypatch):
    pytest.importorskip("mcp")
    from types import SimpleNamespace

    # A frozen clock: the cooldown must not expire because the host paused.
    monkeypatch.setattr(tasks, "time", SimpleNamespace(monotonic=lambda: 1.0))
    out = project / ".r2g"
    tasks.build_index(project, out)
    (project / "new.py").write_text("x = 1\n", encoding="utf8")
    bad = project / ".repo2graph.toml"
    bad.write_text("no-such-key = 1\n", encoding="utf8")

    def ask():
        text = run_tool(out, project, "repo_find_symbol", {"name": "alpha"})
        _refreshes_settled()
        return text

    assert ask().startswith(REFRESHING_NOTE)
    assert ask().startswith("_note: index may be stale")  # within the gap
    monkeypatch.setattr(tasks, "_next_refresh", {})
    assert ask().startswith("_note: index may be stale")  # while retrying

    bad.unlink()
    monkeypatch.setattr(tasks, "_next_refresh", {})
    ask()  # this retry works
    assert not ask().startswith("_note")
    (project / "newer.py").write_text("x = 1\n", encoding="utf8")
    assert ask().startswith("_note: index may be stale")  # cooling down: nothing is running
    monkeypatch.setattr(tasks, "_next_refresh", {})
    assert ask().startswith(REFRESHING_NOTE)
