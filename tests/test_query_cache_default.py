"""A build saves the sqlite query cache for a large index, not for a small one or in CI."""

import pytest

import repo2graph.cli_build as cli_build
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.query import Index
from repo2graph.store import open_graph_store


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    # The default path, not a cache directory this machine's environment names.
    monkeypatch.delenv("REPO2GRAPH_CACHE_DIR", raising=False)
    # dump_all writes the machine key under the home directory: keep it in the sandbox.
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "home").mkdir()
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text("def f():\n    return g()\n\n\ndef g():\n    return 1\n")
    out = tmp_path / "out"
    g = build(src, jobs=1)
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    return out


def _save(out):
    cli_build._save_query_cache(out)
    return (out / "graph.sqlite").exists()


def test_a_large_index_gets_a_cache(index, monkeypatch):
    monkeypatch.setattr(cli_build, "_CACHE_WORTH_BYTES", 0)
    assert _save(index)


def test_a_small_index_does_not(index):
    assert not _save(index)


def test_ci_does_not(index, monkeypatch):
    monkeypatch.setattr(cli_build, "_CACHE_WORTH_BYTES", 0)
    monkeypatch.setenv("CI", "true")
    assert not _save(index)


def test_a_failed_save_never_breaks_the_query(index, monkeypatch):
    monkeypatch.setattr(cli_build, "_CACHE_WORTH_BYTES", 0)
    failed = []

    def boom(*_args):
        failed.append(True)
        raise OSError("disk full")

    monkeypatch.setattr("repo2graph.store.refresh_cache", boom)
    assert not _save(index)
    assert failed, "the save never reached the cache writer"
    # Automatic store selection falls back to the JSONL and still answers.
    store = open_graph_store(index, "auto")
    try:
        assert "sym:m.py::f" in Index(index, store=store).nodes
    finally:
        if store is not None:
            store.close()


def test_cache_discards_records_replaced_before_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from repo2graph import store

    out = tmp_path / "index"
    agent = out / "agent"
    agent.mkdir(parents=True)
    manifest = agent / "manifest.json"
    nodes = agent / "nodes.jsonl"
    manifest.write_text('{"build_id":"A"}', encoding="utf8")
    nodes.write_text('{"id":"A"}\n', encoding="utf8")
    for name in ("edges.jsonl", "chunks.jsonl"):
        (agent / name).write_text("", encoding="utf8")

    @contextmanager
    def publish_before_acquisition(*_args, **_kwargs):
        manifest.write_text('{"build_id":"B"}', encoding="utf8")
        nodes.write_text('{"id":"B"}\n', encoding="utf8")
        yield

    monkeypatch.setattr("repo2graph.lock.BuildLock", publish_before_acquisition)
    records = {"nodes.jsonl": [{"id": "A"}], "edges.jsonl": [], "chunks.jsonl": []}
    cached = store._materialize_at(out, out / "graph.sqlite", "A", records=records, records_for="A")
    try:
        assert cached.meta("build_id") == "B"
        assert cached.node("B") == {"id": "B"}
        assert cached.node("A") is None
    finally:
        cached.close()
