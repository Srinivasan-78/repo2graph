"""Each pass over the sources opens a file once: opens dominate a cold Windows build."""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

import repo2graph.chunks as chunks_mod
import repo2graph.discovery as discovery
from repo2graph.chunks import iter_chunks
from repo2graph.graph import build

pytestmark = pytest.mark.usefixtures("_no_rust")


@pytest.fixture
def _no_rust(monkeypatch):
    # The Rust core batches its own reads; these pin the pure-Python passes.
    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")


def _repo(root: Path) -> Path:
    for i in range(4):
        (root / f"m{i}.py").write_text(
            f"import os\n\nLIMIT = {i}\n\n\ndef f{i}(v):\n    return v + LIMIT\n", encoding="utf8"
        )
    (root / "data.py").write_text("ROWS = [1, 2, 3]\n", encoding="utf8")  # no symbols
    (root / "lfs.py").write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:ab\nsize 1\n", encoding="utf8"
    )
    (root / "blob.py").write_bytes(b"\0\1\2" * 10)
    return root


def _count_opens(monkeypatch, root: Path) -> list[str]:
    opened: list[str] = []
    real_open = builtins.open

    def counting(file, *args, **kwargs):
        if str(file).startswith(str(root)):
            opened.append(Path(str(file)).name)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting)
    return opened


def test_discovery_opens_each_candidate_once(tmp_path, monkeypatch):
    root = _repo(tmp_path).resolve()
    opened = _count_opens(monkeypatch, root)
    stats = {"skipped_binary": 0, "skipped_too_large": 0, "skipped_dotfile": 0}
    stats |= {"skipped_vendor": 0, "skipped_secret": 0}
    found = sorted(rel for rel, _ in discovery.discover(root, stats=stats))

    assert found == ["data.py", "m0.py", "m1.py", "m2.py", "m3.py"]
    assert stats["skipped_lfs"] == 1 and stats["skipped_binary"] == 1
    assert sorted(opened) == sorted([*found, "blob.py", "lfs.py"])


def _source_reads(monkeypatch, root: Path) -> list[str]:
    import repo2graph.graph as graph_mod

    reads: list[str] = []
    real = graph_mod._safe_read_bytes

    def counting(path):
        reads.append(path.name)
        return real(path)

    monkeypatch.setattr(graph_mod, "_safe_read_bytes", counting)
    return reads


def test_chunk_writer_reads_each_source_once(tmp_path, monkeypatch):
    root = _repo(tmp_path).resolve()
    g = build(root)
    reads = _source_reads(monkeypatch, root)
    chunks = list(iter_chunks(g))

    assert {c["path"] for c in chunks} >= {"m0.py", "data.py"}
    assert sorted(reads) == sorted(n["path"] for n in g.nodes.values() if n["type"] == "file")


def test_chunks_are_identical_when_the_retain_budget_is_exhausted(tmp_path, monkeypatch):
    root = _repo(tmp_path).resolve()
    g = build(root)
    retained = list(iter_chunks(g))

    monkeypatch.setattr(chunks_mod, "_RETAIN_CHARS", 0)
    reads = _source_reads(monkeypatch, root)
    reread = list(iter_chunks(g))

    assert reread == retained
    assert reads.count("m0.py") == 2  # past the budget the file pass re-reads


def test_discovery_sniffs_a_large_tree_on_threads_with_the_same_result(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    for i in range(discovery._SNIFF_MIN_PARALLEL * 2):
        (root / f"m{i:03}.py").write_text(f"X = {i}\n", encoding="utf8")
    (root / "blob.py").write_bytes(b"\0" * 32)
    (root / "lfs.py").write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:ab\nsize 1\n", encoding="utf8"
    )

    def run() -> tuple[list[str], dict]:
        stats = dict.fromkeys(("skipped_binary", "skipped_too_large", "skipped_dotfile"), 0)
        stats |= {"skipped_vendor": 0, "skipped_secret": 0}
        return [rel for rel, _ in discovery.discover(root, stats=stats)], stats

    threaded = run()
    monkeypatch.setattr(discovery, "_SNIFF_MIN_PARALLEL", 10**9)  # force the serial path
    assert run() == threaded
    assert len(threaded[0]) == discovery._SNIFF_THREADS * 8
    assert threaded[1]["skipped_binary"] == 1 and threaded[1]["skipped_lfs"] == 1
