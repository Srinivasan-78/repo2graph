"""The MCP server reads the sqlite cache a build writes, and its own builds write one."""

from __future__ import annotations

import pytest

import repo2graph.cli_build as cli_build
import repo2graph.tasks as tasks
from repo2graph.mcp import common
from repo2graph.query import Index
from repo2graph.store import MemoryGraphStore, SqliteGraphStore


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("REPO2GRAPH_CACHE_DIR", raising=False)
    monkeypatch.setattr(cli_build, "_CACHE_WORTH_BYTES", 0)  # every fixture index is "large"
    monkeypatch.setattr(common, "_INDEXES", {})
    monkeypatch.setattr(common, "_INDEX_MTIMES", {})
    monkeypatch.setattr(common, "_INDEX_BUILD_IDS", {})
    root = tmp_path / "project"
    root.mkdir()
    (root / "billing.py").write_text(
        "class Gateway:\n    def charge(self, amount):\n        return amount\n",
        encoding="utf8",
        newline="\n",
    )
    (root / "orders.py").write_text(
        "from billing import Gateway\n\n\ndef checkout(cart):\n    return Gateway().charge(cart)\n",
        encoding="utf8",
        newline="\n",
    )
    yield root
    for index in common._INDEXES.values():
        if isinstance(index.store, SqliteGraphStore):
            index.store.close()


def test_an_mcp_build_writes_the_cache(project):
    out = project / ".r2g"
    assert tasks.build_index(project, out)
    assert (out / "graph.sqlite").is_file()


def test_the_server_serves_from_the_cache_with_the_same_answers(project):
    out = project / ".r2g"
    index = common.open_index(out, repo=project)  # a first-time user: builds, then opens
    assert isinstance(index.store, SqliteGraphStore)
    memory = Index(out)
    assert isinstance(memory.store, MemoryGraphStore)
    for question in ("charge a gateway", "checkout cart"):
        assert index.pack_context(question, exclude_secrets=True) == memory.pack_context(
            question, exclude_secrets=True
        )


def test_without_a_cache_it_falls_back_to_the_jsonl(project, monkeypatch):
    monkeypatch.setattr(cli_build, "_CACHE_WORTH_BYTES", 1 << 60)  # small: no cache written
    out = project / ".r2g"
    index = common.open_index(out, repo=project)
    assert not (out / "graph.sqlite").exists()
    assert isinstance(index.store, MemoryGraphStore)
    assert "checkout" in index.pack_context("checkout cart")["markdown"]


def test_a_rebuild_is_served_from_a_fresh_cache(project):
    """The open cache is closed before the next one is opened: Windows cannot replace it."""
    out = project / ".r2g"
    first = common.open_index(out, repo=project)
    old_build = first.opened_build_id
    (project / "refunds.py").write_text("def settle():\n    return 1\n", encoding="utf8")
    assert tasks.build_index(project, out, refresh=True)
    second = common.open_index(out, repo=project)
    assert second is not first
    assert second.opened_build_id != old_build
    assert isinstance(second.store, SqliteGraphStore)
    assert second.store.meta("build_id") == second.opened_build_id
    assert "settle" in second.pack_context("settle refunds")["markdown"]
