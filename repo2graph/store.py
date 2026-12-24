"""Graph storage behind one small interface (#306).

Traversal and retrieval read the graph through `GraphStore`: a node by id, a
node's incident edges, and the nodes and edges in file order. That is the whole
surface the call sites in `query.py`, `explain.py` and `mcp/` actually use, so
a different backend is one implementation rather than a change at every site.

`MemoryGraphStore` is the default and the reference: dicts and lists built from
`nodes.jsonl` / `edges.jsonl`, exactly what `Index` always held.
`SqliteGraphStore` is for graphs too big to keep resident. It uses only the
standard library's `sqlite3`, so the zero-dependency promise holds, and it
answers every call from disk.

Reach it with `query`/`rag --store sqlite`, through `open_graph_store` below.

**Order is part of the contract.** Every backend returns nodes in
`nodes.jsonl` order, edges in `edges.jsonl` order, and a node's incident edges
by edge position, the outgoing side before the incoming one (they differ only
for a self-loop). Every SQL query here therefore carries an `ORDER BY`.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import sqlite3
import struct
import sys
import tempfile
import threading
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from typing import Any, Protocol, Self

from . import safeio

Record = dict[str, Any]
#: (other node id, edge type, "out" | "in", the edge record)
Incident = tuple[str, str, str, Record]


class StoreUnusable(ValueError):
    """Raised when a store cache cannot be read, written, or replaced."""


class GraphStore(Protocol):
    """Read-only graph access with a deterministic iteration order."""

    def node(self, node_id: str) -> Record | None: ...

    def has(self, node_id: str) -> bool: ...

    def neighbours(self, node_id: str) -> Sequence[Incident]: ...

    def iter_nodes(self) -> Iterator[Record]: ...

    def iter_edges(self) -> Iterator[Record]: ...

    def node_count(self) -> int: ...

    def close(self) -> None: ...

    def __enter__(self) -> GraphStore: ...

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None: ...


class _ClosingContext:
    """`with store:` closes the store on exit."""

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class MemoryGraphStore(_ClosingContext):
    """The default: everything resident, as `Index` has always held it."""

    def __init__(self, nodes: Iterable[Record], edges: Iterable[Record]) -> None:
        self.nodes: dict[str, Record] = {}
        for n in nodes:
            if "id" not in n:
                raise ValueError(f"corrupt node record missing 'id': {n}")
            self.nodes[n["id"]] = n
        self.edges: list[Record] = list(edges)
        self.adj: dict[str, list[Incident]] = defaultdict(list)
        for e in self.edges:
            # The record itself rides along, so traversal reads its fields directly.
            if "src" not in e or "dst" not in e or "type" not in e:
                raise ValueError(f"corrupt edge record missing required fields: {e}")
            self.adj[e["src"]].append((e["dst"], e["type"], "out", e))
            self.adj[e["dst"]].append((e["src"], e["type"], "in", e))

    def node(self, node_id: str) -> Record | None:
        return self.nodes.get(node_id)

    def has(self, node_id: str) -> bool:
        return node_id in self.nodes

    def neighbours(self, node_id: str) -> Sequence[Incident]:
        return self.adj.get(node_id, ())

    def iter_nodes(self) -> Iterator[Record]:
        return iter(self.nodes.values())

    def iter_edges(self) -> Iterator[Record]:
        return iter(self.edges)

    def node_count(self) -> int:
        return len(self.nodes)


_SCHEMA = """
CREATE TABLE nodes (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, rec TEXT NOT NULL);
CREATE TABLE edges (seq INTEGER PRIMARY KEY, src TEXT NOT NULL, dst TEXT NOT NULL,
                    type TEXT NOT NULL, rec TEXT NOT NULL);
CREATE TABLE chunks (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, node_id TEXT NOT NULL, path TEXT NOT NULL, rec TEXT NOT NULL);
CREATE TABLE idents (name TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (name, seq)) WITHOUT ROWID;
CREATE TABLE postings (term TEXT PRIMARY KEY, p BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE lengths (p BLOB NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

#: Created after the rows: indexing a finished table is much cheaper.
_INDEXES = """
CREATE INDEX edges_src ON edges (src, seq);
CREATE INDEX edges_dst ON edges (dst, seq);
CREATE INDEX chunks_node_id ON chunks (node_id, seq);
"""

#: The artifacts a cache is derived from, whose state it records.
_SOURCES = ("nodes.jsonl", "edges.jsonl", "chunks.jsonl", "bm25.jsonl", "bm25.meta.json")

#: Bumped when the schema changes, so a database written by an older version is
#: rebuilt rather than queried through a reader that expects a new table.
SQLITE_STORE_FORMAT = 4


class SqliteGraphStore(_ClosingContext):
    """An on-disk store: one SQLite file, nothing resident but the page cache.

    `build()` writes the database from records (streamed, so a graph larger
    than memory can be loaded); opening it afterwards reads nothing up front.
    Records come back as fresh dicts, so a caller cannot mutate the store.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        # Read-only: a query must never write to the index it reads.
        self._db = sqlite3.connect(
            f"{self.path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False
        )

    @classmethod
    def build(
        cls,
        path: Path | str,
        nodes: Iterable[Record],
        edges: Iterable[Record],
        chunks: Iterable[Record] | None = None,
        build_id: str | None = None,
    ) -> SqliteGraphStore:
        """Write a database from records, recording which build it came from.

        `build_id` (from `manifest.json`) lets `open_graph_store` tell a current
        cache from a stale one.
        """

        def lines(records: Iterable[Record]) -> Iterator[tuple[Record, str]]:
            return ((r, json.dumps(r, ensure_ascii=False)) for r in records)

        with _staged_db(Path(path)) as db:
            chunk_lines = None if chunks is None else lines(chunks)
            _fill(db, lines(nodes), lines(edges), chunk_lines, build_id)
        return cls(path)

    @classmethod
    def from_index(
        cls,
        index_dir: Path | str,
        path: Path | str,
        build_id: str | None = None,
        records: Mapping[str, Iterable[Record]] | None = None,
    ) -> SqliteGraphStore:
        """Load an index's JSONL graph, chunks and BM25 postings into a database at `path`.

        `records` holds the records each JSONL file was just written from, by
        file name, so that the files need not be read back.
        """
        from .export import _jsonl_line
        from .export import path as artifact_path
        from .integrity import MAX_JSONL_LINE_BYTES, _iter_raw_lines

        index_dir = Path(index_dir)

        def lines(name: str) -> Iterator[tuple[Record, str]]:
            if records is not None:
                yield from ((r, _jsonl_line(r).strip()) for r in records[name])
                return
            file_path = artifact_path(index_dir, name)
            if not file_path.exists():
                return
            with open(file_path, "rb") as fh:
                for raw in _iter_raw_lines(fh, MAX_JSONL_LINE_BYTES, name):
                    text = raw.decode("utf8").strip()
                    if text:
                        yield safeio.loads(text), text

        # Read before the artifacts: one rewritten meanwhile must not look current.
        sources = _source_state(index_dir, trust_manifest=records is not None)
        with _staged_db(Path(path), artifact_path(index_dir, "chunks.jsonl")) as db:
            chunk_ids = _fill(
                db, lines("nodes.jsonl"), lines("edges.jsonl"), lines("chunks.jsonl"), build_id
            )
            _fill_bm25(db, index_dir, chunk_ids, build_id)
            db.execute("INSERT INTO meta VALUES ('sources', ?)", (json.dumps(sources),))
        return cls(path)

    def meta(self, key: str) -> str | None:
        """One `meta` value, or None when the table or the key is absent.

        Tolerant of both, because a database written before `meta` existed is a
        stale cache to be rebuilt, not a corrupt file to fail on.
        """
        try:
            with self._lock:
                row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        except sqlite3.DatabaseError:
            return None
        return None if row is None else str(row[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def node(self, node_id: str) -> Record | None:
        with self._lock:
            row = self._db.execute("SELECT rec FROM nodes WHERE id = ?", (node_id,)).fetchone()
        return None if row is None else safeio.loads(row[0])

    def has(self, node_id: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT 1 FROM nodes WHERE id = ?", (node_id,)).fetchone()
        return row is not None

    def neighbours(self, node_id: str) -> Sequence[Incident]:
        with self._lock:
            rows = self._db.execute(
                "SELECT other, type, dir, rec FROM ("
                " SELECT seq, 0 AS side, dst AS other, type, 'out' AS dir, rec FROM edges WHERE src = ?"
                " UNION ALL"
                " SELECT seq, 1 AS side, src AS other, type, 'in' AS dir, rec FROM edges WHERE dst = ?"
                ") ORDER BY seq, side",
                (node_id, node_id),
            ).fetchall()
        return [(other, etype, d, safeio.loads(rec)) for other, etype, d, rec in rows]

    def iter_nodes(self) -> Iterator[Record]:
        with self._lock:
            rows = self._db.execute("SELECT rec FROM nodes ORDER BY seq").fetchall()
        for (rec,) in rows:
            yield safeio.loads(rec)

    def iter_edges(self) -> Iterator[Record]:
        with self._lock:
            rows = self._db.execute("SELECT rec FROM edges ORDER BY seq").fetchall()
        for (rec,) in rows:
            yield safeio.loads(rec)

    def node_count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM nodes").fetchone()
        return int(row[0])

    def has_chunks(self) -> bool:
        try:
            with self._lock:
                row = self._db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
                ).fetchone()
            return row is not None
        except sqlite3.DatabaseError:
            return False

    def chunk_count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()
        return int(row[0])

    def get_chunks_by_node(self, node_id: str) -> list[Record]:
        with self._lock:
            rows = self._db.execute(
                "SELECT rec FROM chunks WHERE node_id = ? ORDER BY seq", (node_id,)
            ).fetchall()
        return [safeio.loads(rec) for (rec,) in rows]

    def get_chunk_by_seq(self, seq: int) -> Record | None:
        with self._lock:
            row = self._db.execute("SELECT rec FROM chunks WHERE seq = ?", (seq + 1,)).fetchone()
        return None if row is None else safeio.loads(row[0])

    def chunk_positions(self) -> dict[str, int]:
        """Chunk id -> its zero-based position in `chunks.jsonl`."""
        with self._lock:
            return dict(self._db.execute("SELECT id, seq - 1 FROM chunks ORDER BY seq"))

    def chunks_named(self, names: Iterable[str]) -> set[int]:
        """Positions of the chunks declaring one of `names` (lower-cased)."""
        with self._lock:
            return {
                seq
                for name in names
                for (seq,) in self._db.execute("SELECT seq FROM idents WHERE name = ?", (name,))
            }

    def bm25_lengths(self) -> tuple[list[int], float] | None:
        """(chunk lengths, average length), or None when the cache holds no postings."""
        avgdl = self.meta("avgdl")
        if avgdl is None:
            return None
        with self._lock:
            row = self._db.execute("SELECT p FROM lengths").fetchone()
        return [n for (n,) in struct.iter_unpack("<I", row[0])], float(avgdl)

    def posting(self, term: str) -> list[tuple[int, int]] | None:
        """A term's (chunk position, count) pairs, or None for a term no chunk has."""
        with self._lock:
            row = self._db.execute("SELECT p FROM postings WHERE term = ?", (term,)).fetchone()
        return None if row is None else list(struct.iter_unpack("<II", row[0]))

    def terms(self) -> list[str]:
        with self._lock:
            return [t for (t,) in self._db.execute("SELECT term FROM postings ORDER BY term")]

    def iter_chunks(self) -> Iterator[Record]:
        with self._lock:
            rows = self._db.execute("SELECT rec FROM chunks ORDER BY seq").fetchall()
        for (rec,) in rows:
            yield safeio.loads(rec)


@contextmanager
def _staged_db(path: Path, mode_of: Path | None = None) -> Iterator[sqlite3.Connection]:
    """A connection to a new database that replaces `path` once the block succeeds.

    `mode_of` names the file whose permissions the database takes: it holds the
    same source text, which an unredacted build restricts to its owner.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        mode = mode_of.stat().st_mode & 0o666 if mode_of and mode_of.exists() else 0o600
        os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        db = sqlite3.connect(tmp)
        try:
            # The file is discarded on any failure, so it needs no journal.
            db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + _SCHEMA)
            yield db
            db.commit()
            db.executescript(_INDEXES)
        finally:
            db.close()
        with open(tmp, "rb+") as fh:
            os.fsync(fh.fileno())
        if sys.platform != "win32":
            os.chmod(tmp, mode)
        tmp.replace(path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _fill(
    db: sqlite3.Connection,
    nodes: Iterable[tuple[Record, str]],
    edges: Iterable[tuple[Record, str]],
    chunks: Iterable[tuple[Record, str]] | None,
    build_id: str | None,
) -> list[str]:
    """Insert (record, its JSON) rows; returns the chunk ids in order."""
    from .query import declared_names

    db.executemany("INSERT INTO nodes (id, rec) VALUES (?, ?)", ((n["id"], t) for n, t in nodes))
    db.executemany(
        "INSERT INTO edges (src, dst, type, rec) VALUES (?, ?, ?, ?)",
        ((e["src"], e["dst"], e["type"], t) for e, t in edges),
    )
    chunk_ids: list[str] = []
    idents: set[tuple[str, int]] = set()

    def chunk_rows(rows: Iterable[tuple[Record, str]]) -> Iterator[tuple[str, str, str, str]]:
        for c, text in rows:
            idents.update((name.lower(), len(chunk_ids)) for name in declared_names(c))
            chunk_ids.append(c.get("id") or "")
            yield chunk_ids[-1], c.get("node_id") or "", c.get("path") or "", text

    if chunks is not None:
        db.executemany(
            "INSERT INTO chunks (id, node_id, path, rec) VALUES (?, ?, ?, ?)", chunk_rows(chunks)
        )
    db.executemany("INSERT INTO idents VALUES (?, ?)", sorted(idents))
    db.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        [("format", str(SQLITE_STORE_FORMAT)), ("build_id", build_id or "")],
    )
    return chunk_ids


def _fill_bm25(
    db: sqlite3.Connection, index_dir: Path, chunk_ids: list[str], build_id: str | None
) -> None:
    """Copy the index's BM25 postings in, or leave them out when `Index` would reject them."""
    from .query import read_bm25

    loaded = read_bm25(index_dir, chunk_ids, build_id)
    if loaded is None:
        return
    postings, lengths, avgdl = loaded
    n = len(chunk_ids)
    packed: list[tuple[str, bytes]] = []
    try:
        for term in sorted(postings):
            flat = list(chain.from_iterable(postings[term]))
            if max(flat[::2], default=0) >= n:
                return
            packed.append((term, struct.pack(f"<{len(flat)}I", *flat)))
        packed_lengths = struct.pack(f"<{n}I", *lengths)
    except struct.error:  # a hand-edited negative or huge value
        return
    db.executemany("INSERT INTO postings VALUES (?, ?)", packed)
    db.execute("INSERT INTO lengths VALUES (?)", (packed_lengths,))
    # repr() round-trips a float exactly, so scores match the JSONL's.
    db.execute("INSERT INTO meta VALUES ('avgdl', ?)", (repr(avgdl),))


def _source_state(index_dir: Path, *, trust_manifest: bool = False) -> dict[str, list[Any]]:
    """Each source artifact's [size, mtime_ns, checksum].

    `trust_manifest` takes the checksums a build that just finished recorded.
    """
    from .export import path as artifact_path
    from .export import rel
    from .integrity import compute_file_checksum

    known: dict[str, str] = {}
    if trust_manifest:
        manifest = safeio.loads(safeio.read_regular(artifact_path(index_dir, "manifest.json")))
        known = manifest.get("checksums") or {}
    state: dict[str, list[Any]] = {}
    for name in _SOURCES:
        p = artifact_path(index_dir, name)
        if p.is_file():
            st = p.stat()
            checksum = known.get(rel(name)) or compute_file_checksum(p)
            state[name] = [st.st_size, st.st_mtime_ns, checksum]
    return state


def _sources_match(store: SqliteGraphStore, index_dir: Path, *, rehash: bool) -> bool:
    """Whether the artifacts on disk are the ones `store` was built from.

    `build_id` alone cannot say so: the JSONL is hand-editable and an edit keeps
    the id. `rehash` settles a changed mtime by content; without it any
    difference is a mismatch.
    """
    from .export import path as artifact_path
    from .integrity import compute_file_checksum

    try:
        recorded = safeio.loads(store.meta("sources") or "")
        for name in _SOURCES:
            p = artifact_path(index_dir, name)
            if not p.is_file():
                if name in recorded:
                    return False
                continue
            size, mtime_ns, checksum = recorded[name]
            st = p.stat()
            if st.st_size != size:
                return False
            if st.st_mtime_ns != mtime_ns and not (rehash and compute_file_checksum(p) == checksum):
                return False
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return True


#: Where a sqlite store lives for an index: at the index root, beside
#: `local.json`, because it is a derived local cache, not a published artifact.
SQLITE_CACHE_NAME = "graph.sqlite"

#: The store backends `--store` accepts.
STORE_KINDS = ("memory", "sqlite")
#: `open_graph_store`'s opportunistic kind: a current cache if there is one.
STORE_AUTO = "auto"


def _cache_file_name(index_dir: Path) -> str:
    """The cache file's name when it cannot live beside the index.

    The digest disambiguates same-named index directories; it is deliberately
    reproducible so the relocated cache is found again next run.
    """
    resolved = index_dir.resolve()
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:8]
    return f"{resolved.name}_{digest}_{SQLITE_CACHE_NAME}"


def _restrict_to_owner(path: Path) -> None:
    """Narrow `path` to owner-only, best effort.

    The cache holds source text, and its fallback lives in the shared temp
    directory. Skipped on Windows, where the inherited ACL governs. Guards use
    `sys.platform`, the form mypy narrows on (`os.getuid` is POSIX-only).
    """
    if sys.platform == "win32":
        return
    try:
        os.chmod(path, 0o600 if path.is_file() else 0o700)
    except OSError:
        pass


def _private_cache_dir(base: Path) -> Path:
    """A cache directory under `base` that only this user can read or write.

    `base` is the shared, world-writable temp directory (CWE-377), so the
    directory is per-uid and an existing one is verified, not trusted: not a
    symlink, owned by this uid, tightened to 0700. On Windows `gettempdir()` is
    already per-user, so only the symlink checks apply.
    """
    if sys.platform == "win32":
        target = base / "repo2graph_cache"
        if target.is_symlink():
            raise StoreUnusable(
                f"{target} is a symlink; refusing to place the store cache through it"
            )
        target.mkdir(parents=True, exist_ok=True)
        # Re-checked: the check above races with `mkdir`, and Windows has no uid
        # comparison to close that window.
        if target.is_symlink() or not target.is_dir():
            raise StoreUnusable(
                f"{target} is not a real directory; refusing to place the store cache there"
            )
        return target

    uid = os.getuid()
    target = base / f"repo2graph_cache_{uid}"
    if target.is_symlink():
        raise StoreUnusable(f"{target} is a symlink; refusing to place the store cache through it")
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = target.lstat()
    if st.st_uid != uid:
        raise StoreUnusable(
            f"{target} is owned by uid {st.st_uid}, not {uid}; "
            "refusing to write the store cache into another user's directory"
        )
    # `mkdir(mode=...)` applies only on creation.
    if st.st_mode & 0o077:
        _restrict_to_owner(target)
    return target


def _manifest_build_id(manifest_p: Path) -> str:
    """The index's `build_id`, or "" when the manifest is absent or unusable."""
    try:
        loaded = safeio.loads(safeio.read_regular(manifest_p).decode("utf-8"))
    except (OSError, ValueError):
        return ""
    return str(loaded.get("build_id") or "") if isinstance(loaded, dict) else ""


def _cache_db_path(index_dir: Path) -> Path:
    env_cache = os.environ.get("REPO2GRAPH_CACHE_DIR")
    if not env_cache:
        return index_dir / SQLITE_CACHE_NAME
    target_dir = Path(env_cache)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoreUnusable(
            f"REPO2GRAPH_CACHE_DIR={env_cache!r} is not a usable directory: {exc}"
        ) from None
    return target_dir / _cache_file_name(index_dir)


def _open_if_fresh(
    index_dir: Path,
    db: Path,
    build_id: str,
    errors: tuple[type[Exception], ...] = (sqlite3.DatabaseError,),
    *,
    rehash: bool = True,
) -> SqliteGraphStore | None:
    """The store at `db` when it was built from these artifacts, else None (closed)."""
    try:
        store = SqliteGraphStore(db)
    except errors:
        return None
    # An empty or unknown build_id proves nothing.
    if (
        build_id
        and store.meta("format") == str(SQLITE_STORE_FORMAT)
        and store.meta("build_id") == build_id
        and _sources_match(store, index_dir, rehash=rehash)
    ):
        return store
    store.close()
    return None


def _materialize_at(
    index_dir: Path,
    target_db: Path,
    build_id: str,
    lock_for: Path | None = None,
    lock_timeout: float = 60.0,
    records: Mapping[str, Iterable[Record]] | None = None,
    records_for: str | None = None,
) -> SqliteGraphStore:
    """Build the cache at `target_db`, one builder at a time.

    `lock_for` is the path whose build lock is taken (its lock file is a
    sibling); the directory holding the cache when not given. `records` are
    used only while the manifest, re-read under the lock, still names
    `records_for`: another build may have published between the caller's read
    and the lock, and its cache must not be replaced by an older generation.
    """
    from .lock import BuildLock

    with BuildLock(lock_for or target_db.parent, timeout=lock_timeout):
        if records is not None:
            from .export import path as artifact_path

            build_id = _manifest_build_id(artifact_path(index_dir, "manifest.json")) or build_id
            if build_id != records_for:
                records = None
        if target_db.exists():
            existing = _open_if_fresh(index_dir, target_db, build_id)
            if existing is not None:
                return existing
            try:
                target_db.unlink(missing_ok=True)
            except OSError as exc:
                raise StoreUnusable(
                    f"{target_db} exists but is not a usable store and could not be "
                    f"replaced ({exc}); remove it and retry"
                ) from None
        try:
            return SqliteGraphStore.from_index(index_dir, target_db, build_id, records)
        except sqlite3.Error as exc:
            raise StoreUnusable(f"cannot write the store cache {target_db}: {exc}") from None


def _materialize_in_temp(index_dir: Path, build_id: str) -> SqliteGraphStore | None:
    """The read-only-index fallback: a private cache under the system temp dir."""
    from .events import diagnostic

    try:
        private = _private_cache_dir(Path(tempfile.gettempdir()))
        fallback_db = private / _cache_file_name(index_dir)
        # The parent is world-writable, so another user could plant a link here.
        if fallback_db.is_symlink():
            raise StoreUnusable(
                f"{fallback_db} is a symlink; refusing to read or write a store through it"
            )
        # Locked inside the private directory: in the shared one, another user
        # could hold the lock and stall this for its whole timeout.
        store = _materialize_at(index_dir, fallback_db, build_id, lock_for=private / "cache")
        _restrict_to_owner(fallback_db)
        return store
    except OSError:
        diagnostic("warning: cannot write sqlite store cache to disk; falling back to memory store")
        return None


def _open_existing(index_dir: Path) -> SqliteGraphStore | None:
    """A current cache of `index_dir`, or None for anything else. Never writes."""
    from .export import path as artifact_path
    from .integrity import is_foreign_index

    env_cache = os.environ.get("REPO2GRAPH_CACHE_DIR")
    try:
        db = (
            Path(env_cache) / _cache_file_name(index_dir)
            if env_cache
            else index_dir / SQLITE_CACHE_NAME
        )
        # `verify` covers the JSONL and not this cache, so one that arrived with
        # somebody else's index, or through a link, is not read unasked.
        if db.is_symlink() or not db.is_file() or is_foreign_index(index_dir):
            return None
        if sys.platform != "win32":
            owners = {os.getuid(), artifact_path(index_dir, "chunks.jsonl").stat().st_uid}
            if db.stat().st_uid not in owners:
                return None
        build_id = _manifest_build_id(artifact_path(index_dir, "manifest.json"))
        return _open_if_fresh(index_dir, db, build_id, rehash=False)
    except (OSError, ValueError, sqlite3.Error):
        return None


def refresh_cache(
    index_dir: Path | str,
    built: str | None = None,
    records: Mapping[str, Iterable[Record]] | None = None,
) -> bool:
    """Bring `index_dir`'s cache up to date for later `auto` opens, if it can be.

    For the end of a build, after its lock is released. True when a current
    cache is in place; every failure is False, since the cache is optional.
    `records` are what build `built` wrote (see `from_index`), used only if that
    is still the build on disk.
    """
    index_dir = Path(index_dir)
    existing = _open_existing(index_dir)
    try:
        if existing is None:
            from .export import path as artifact_path
            from .integrity import is_foreign_index

            if not all(artifact_path(index_dir, n).is_file() for n in _SOURCES):
                return False
            db = _cache_db_path(index_dir)
            if db.is_symlink() or is_foreign_index(index_dir):
                return False
            build_id = _manifest_build_id(artifact_path(index_dir, "manifest.json"))
            existing = _materialize_at(
                index_dir,
                db,
                build_id,
                lock_timeout=1.0,
                records=records if build_id == built else None,
                records_for=built,
            )
    except (OSError, ValueError, KeyError):
        return False
    existing.close()
    return True


def open_graph_store(index_dir: Path | str, kind: str = "memory") -> GraphStore | None:
    """The store for an index, or None to let `Index` build the default.

    `memory` returns None rather than a `MemoryGraphStore`, so the default path
    is byte-for-byte the one `Index` has always taken.

    `sqlite` materialises `graph.sqlite` beside the index on first use and
    reuses it while its recorded `build_id` matches `manifest.json`'s and the
    artifacts are the ones it was built from. Identities, not an mtime order: a
    source file with a future timestamp made an mtime test rebuild the cache on
    every query. An empty or unknown id is never fresh.

    `auto` opens that cache when a current one exists and otherwise returns
    None; it never writes, raises or reports.

    Raises:
        StoreUnusable: the cache path is a symlink or unremovable non-file.
        ValueError: `kind` is not one of `STORE_KINDS`.
        FileNotFoundError: the index has no `nodes.jsonl` / `edges.jsonl`.
    """
    if kind == STORE_AUTO:
        return _open_existing(Path(index_dir))
    if kind not in STORE_KINDS:
        raise ValueError(f"unknown store {kind!r}; choose from {', '.join(STORE_KINDS)}")
    if kind == "memory":
        return None

    from .export import path as artifact_path
    from .lock import LockUnavailableError

    index_dir = Path(index_dir)
    for name in ("nodes.jsonl", "edges.jsonl"):
        if not artifact_path(index_dir, name).exists():
            raise FileNotFoundError(
                f"{artifact_path(index_dir, name)} is missing; "
                "build the index before --store sqlite"
            )

    build_id = _manifest_build_id(artifact_path(index_dir, "manifest.json"))
    db = _cache_db_path(index_dir)

    # A symlinked cache would let a writable link redirect where this writes.
    if db.is_symlink():
        raise StoreUnusable(f"{db} is a symlink; refusing to read or write a store through it")

    if db.is_file():
        # OSError too: a Windows OS-level lock or changed permissions mean rebuild.
        existing = _open_if_fresh(index_dir, db, build_id, (sqlite3.DatabaseError, OSError))
        if existing is not None:
            return existing

    try:
        return _materialize_at(index_dir, db, build_id)
    except OSError as exc:
        if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM) or isinstance(
            exc, (PermissionError, LockUnavailableError)
        ):
            return _materialize_in_temp(index_dir, build_id)
        raise
