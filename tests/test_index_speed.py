"""The sqlite cache answers exactly as the JSONL does, reading only what a query needs."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

import repo2graph.store as store_mod
from repo2graph.cli import main
from repo2graph.export import path as artifact_path
from repo2graph.lock import BuildLock, LockUnavailableError
from repo2graph.query import Index, SqlitePostings, read_bm25
from repo2graph.store import (
    SQLITE_CACHE_NAME,
    SqliteGraphStore,
    open_graph_store,
    refresh_cache,
)

SOURCE = Path(store_mod.__file__).parent
QUESTIONS = (
    "how does the store decide a cache is fresh",
    "what calls open_graph_store",
    "Index.score",
    "where is BuildLock released",
    "validation of tokens",
    "x",
    "zzz_no_such_word",
)


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    repo = tmp_path_factory.mktemp("src")
    for name in ("store", "lock", "query", "explain", "edgemeta"):
        text = (SOURCE / f"{name}.py").read_text(encoding="utf8")
        (repo / f"{name}.py").write_text(text, encoding="utf8", newline="\n")
    return repo


@pytest.fixture
def out(repo, tmp_path, monkeypatch):
    monkeypatch.delenv("REPO2GRAPH_CACHE_DIR", raising=False)
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl,overview"])
    return out


@pytest.fixture
def cached(out):
    store = open_graph_store(out, "sqlite")
    assert isinstance(store, SqliteGraphStore)
    store.close()
    return out


def _auto(out: Path) -> SqliteGraphStore | None:
    store = open_graph_store(out, "auto")
    assert store is None or isinstance(store, SqliteGraphStore)
    return store


def _is_current(out: Path) -> bool:
    store = _auto(out)
    if store is not None:
        store.close()
    return store is not None


def test_scores_order_and_text_match_the_jsonl_exactly(cached):
    mem = Index(cached)
    with _auto(cached) as store:
        disk = Index(cached, store=store)
        assert isinstance(disk.postings, SqlitePostings)
        assert dict(disk.postings) == mem.postings and dict(disk.df) == mem.df
        assert (disk.lengths, disk.avgdl, disk.N) == (mem.lengths, mem.avgdl, mem.N)
        for q in QUESTIONS:
            assert disk.score(q) == mem.score(q)
            assert disk.retrieve(q, hops=2) == mem.retrieve(q, hops=2)
            for budget in (1500, 24000):
                assert disk.pack_context(q, budget_chars=budget) == mem.pack_context(
                    q, budget_chars=budget
                )


def test_a_query_reads_only_the_rows_it_touches(cached):
    q = "how does the store decide a cache is fresh"
    statements: list[str] = []
    with _auto(cached) as store:
        store._db.set_trace_callback(statements.append)
        idx = Index(cached, store=store)
        ranked = idx.score(q)
        assert len(ranked) > 50
        # Ranking deserialises no record at all, however many chunks matched.
        assert not [s for s in statements if "SELECT rec" in s]
        idx.pack_context(q)
        assert sum("COUNT(*) FROM chunks" in s for s in statements) == 1
        assert not [s for s in statements if "SELECT rec" in s and "WHERE" not in s]


def test_dense_vectors_find_their_chunks_without_reading_them(cached):
    mem = Index(cached)
    with _auto(cached) as store:
        assert store.chunk_positions() == {c["id"]: i for i, c in enumerate(mem.chunks)}


def test_auto_never_creates_a_cache(out):
    assert not _is_current(out)
    assert not (out / SQLITE_CACHE_NAME).exists()


def test_refresh_cache_makes_a_rebuilt_index_current_again(cached, repo):
    assert refresh_cache(cached) and _is_current(cached)
    main(["build", str(repo), "-o", str(cached), "--formats", "jsonl,overview"])
    assert not _is_current(cached)
    assert refresh_cache(cached) and _is_current(cached)


def test_refresh_cache_leaves_an_index_without_a_graph_alone(repo, tmp_path):
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out), "--formats", "overview"])
    assert not refresh_cache(out)
    assert not (out / SQLITE_CACHE_NAME).exists()


def _edit_chunks(out: Path) -> None:
    p = artifact_path(out, "chunks.jsonl")
    p.write_bytes(p.read_bytes().replace(b"BuildLock", b"buildlocK"))


def _other_build(out: Path) -> None:
    p = artifact_path(out, "manifest.json")
    manifest = json.loads(p.read_text(encoding="utf8"))
    p.write_text(json.dumps({**manifest, "build_id": "other"}), encoding="utf8")


def _foreign(out: Path) -> None:
    (out / "local.json").unlink()


def _corrupt(out: Path) -> None:
    (out / SQLITE_CACHE_NAME).write_bytes(b"not a database")


def _truncated(out: Path) -> None:
    db = out / SQLITE_CACHE_NAME
    db.write_bytes(db.read_bytes()[: db.stat().st_size // 2])


def _directory(out: Path) -> None:
    (out / SQLITE_CACHE_NAME).unlink()
    (out / SQLITE_CACHE_NAME).mkdir()


def _no_bm25(out: Path) -> None:
    artifact_path(out, "bm25.jsonl").unlink()


@pytest.mark.parametrize(
    "spoil", [_edit_chunks, _other_build, _foreign, _corrupt, _truncated, _directory, _no_bm25]
)
def test_auto_falls_back_silently_on_anything_unusual(cached, capsys, spoil):
    assert _is_current(cached)
    capsys.readouterr()
    spoil(cached)
    assert not _is_current(cached)
    assert capsys.readouterr() == ("", "")


def test_auto_ignores_a_symlinked_cache(cached, tmp_path):
    db = cached / SQLITE_CACHE_NAME
    moved = tmp_path / "moved.sqlite"
    db.rename(moved)
    try:
        db.symlink_to(moved)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert not _is_current(cached)
    assert not refresh_cache(cached)


def test_explicit_sqlite_serves_an_edited_artifact_not_the_old_cache(cached):
    """The JSONL is hand-editable, and an edit keeps the build_id."""
    _edit_chunks(cached)  # same size, so only the content differs
    q = "where is BuildLock released"
    want = Index(cached).pack_context(q)["markdown"]
    store = open_graph_store(cached, "sqlite")
    try:
        got = Index(cached, store=store).pack_context(q)["markdown"]
    finally:
        store.close()
    assert "buildlocK" in want and got == want


def test_unusable_postings_are_left_out_of_the_cache(out):
    p = artifact_path(out, "bm25.jsonl")
    with open(p, "a", encoding="utf8") as fh:
        fh.write(json.dumps({"t": "zz", "p": [[10**6, 1]]}) + "\n")
    store = open_graph_store(out, "sqlite")
    try:
        assert store.bm25_lengths() is None
        assert Index(out, store=store).score("lock") == Index(out).score("lock")
    finally:
        store.close()


def test_read_bm25_refuses_another_index_s_postings(out):
    ids = [c["id"] for c in Index(out).chunks]
    assert read_bm25(out, ids) is not None
    assert read_bm25(out, ids[:-1]) is None
    assert read_bm25(out, [*ids[:-1], "other"]) is None


def test_an_index_sql_cannot_hold_is_diagnosed(out):
    """Two nodes with one id violate the table's key; that must not be a traceback."""
    p = artifact_path(out, "nodes.jsonl")
    first = p.read_bytes().split(b"\n", 1)[0]
    p.write_bytes(p.read_bytes() + first + b"\n")
    with pytest.raises(SystemExit, match="cannot use --store"):
        main(["query", "lock", "-o", str(out), "--store", "sqlite"])
    assert not refresh_cache(out)
    assert not list(out.glob("*.tmp.*"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_cache_is_no_more_readable_than_the_chunks(out):
    """An unredacted build restricts its artifacts; the cache holds the same text."""
    chunks = artifact_path(out, "chunks.jsonl")
    for mode in (0o600, 0o640):
        os.chmod(chunks, mode)
        (out / SQLITE_CACHE_NAME).unlink(missing_ok=True)
        open_graph_store(out, "sqlite").close()
        assert (out / SQLITE_CACHE_NAME).stat().st_mode & 0o777 == mode


def test_the_temp_fallback_locks_inside_its_private_directory(out, tmp_path, monkeypatch):
    """A lock in the shared temp directory lets another user stall the fallback."""
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(store_mod.tempfile, "gettempdir", lambda: str(shared))
    taken: list[Path] = []
    real_acquire = BuildLock.acquire

    def acquire(self):
        if self.lock_file.parent == out.parent.resolve():
            raise LockUnavailableError("read-only")
        taken.append(self.lock_file)
        real_acquire(self)

    monkeypatch.setattr(BuildLock, "acquire", acquire)
    store = open_graph_store(out, "sqlite")
    # Also the proof that an index whose lock cannot be made reaches the fallback.
    assert isinstance(store, SqliteGraphStore)
    store.close()
    private = next(p for p in shared.iterdir() if p.is_dir())
    assert [p.parent for p in taken] == [private.resolve()]
    assert store.path.parent == private


def test_the_cache_reads_as_sqlite_with_every_table(cached):
    con = sqlite3.connect(cached / SQLITE_CACHE_NAME)
    try:
        tables = {n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        con.close()
    assert tables == {"nodes", "edges", "chunks", "idents", "postings", "lengths", "meta"}


@pytest.mark.parametrize("data", [b"", b"5\n", b"{}\n", b"cut"])
def test_damaged_postings_are_recomputed_not_read_as_no_matches(out, data):
    want = Index(out).score("lock")
    p = artifact_path(out, "bm25.jsonl")
    if data == b"cut":  # truncated at a line boundary: still valid JSON lines
        lines = p.read_bytes().splitlines(keepends=True)
        data = b"".join(lines[: len(lines) // 2])
    p.write_bytes(data)
    ids = [c["id"] for c in Index(out).chunks]
    assert read_bm25(out, ids) is None
    assert want and Index(out).score("lock") == want
