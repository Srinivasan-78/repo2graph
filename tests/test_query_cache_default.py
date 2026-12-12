"""A build saves the sqlite query cache for a large index, not for a small one or in CI."""

import pytest

import repo2graph.cli_build as cli_build
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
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
        assert store is None or store.has("sym:m.py::f")
    finally:
        if store is not None:
            store.close()
