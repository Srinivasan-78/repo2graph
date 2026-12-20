"""Optional native Rust acceleration loader (`repo2graph._rust`).

When the compiled PyO3 extension (`_rust.pyd` / `_rust.so`) is present and
`REPO2GRAPH_NO_RUST` is not set, hot-path operations (parallel file discovery,
single-open LFS/binary sniffing, SHA-256 hashing, BM25 tokenization/indexing,
hidden-Unicode scanning and artifact rendering) delegate to Rust. When it is
not built, every caller falls back transparently to pure Python.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Iterable, Mapping
from itertools import islice
from typing import IO, Any, Protocol, cast


class RustCore(Protocol):
    """Typed surface of the compiled `repo2graph._rust` PyO3 module."""

    def inspect_files(
        self,
        paths: list[str],
        max_file_bytes: int,
        chunk_large_files: bool,
        read_max_bytes: int,
    ) -> list[tuple[int, int, int, str, bytes | None]]:
        """(status, size, lines, sha256, bytes) per path. A file over
        `read_max_bytes` has only its header read: no lines, digest or bytes."""
        ...

    def hash_files(self, paths: list[str]) -> list[tuple[int, int, str] | None]: ...

    def read_files_bytes(self, paths: list[str]) -> list[bytes | None]: ...

    def walk_files_counted(self, root: str, skip_dirs: list[str]) -> tuple[list[str], int]:
        """(files, directories that could not be listed)."""
        ...

    def tokenize(self, text: str) -> list[str]: ...

    def build_bm25(
        self,
        texts: list[str],
        qualnames: list[str],
        names: list[str],
        default_avg_len: float,
    ) -> tuple[dict[str, int], dict[str, list[tuple[int, int]]], list[int], float]: ...

    def count_hidden_unicode(self, text: str) -> int: ...

    # The renderers `_native_export` wraps are looked up by name there, so an
    # extension built before them still loads.


_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _load_rust() -> RustCore | None:
    if os.environ.get("REPO2GRAPH_NO_RUST", "").strip().lower() in _TRUTHY:
        return None
    try:
        mod = importlib.import_module("repo2graph._rust")
    except (ImportError, OSError):
        return None
    return cast(RustCore, mod)


RUST_CORE: RustCore | None = _load_rust()


def get_rust_core() -> RustCore | None:
    """Return the active Rust extension module, or None if unavailable/disabled."""
    if os.environ.get("REPO2GRAPH_NO_RUST", "").strip().lower() in _TRUTHY:
        return None
    return RUST_CORE


# --- Optional native renderers for the artifacts `export.py` and `query.py` write.

Record = dict[str, Any]

# Rows rendered per native call: bounds both the memory held and what one
# unusual row sends back to Python.
_JSONL_BATCH = 512


def _native(name: str) -> Callable[..., Any] | None:
    return getattr(get_rust_core(), name, None)


def emit(fh: IO[Any], data: bytes) -> None:
    """Write already-encoded text to a text handle, after anything pending in it."""
    fh.flush()
    fh.buffer.write(data)  # type: ignore[attr-defined]


_MATERIALIZED_CONTAINERS: frozenset[type[Any]] = frozenset(
    {
        list,
        tuple,
        set,
        frozenset,
        type({}.values()),
        type({}.keys()),
    }
)


def write_jsonl_rows(fh: IO[Any], rows: Iterable[Any], render: Callable[[Any], str]) -> int | None:
    """Write every row to `fh` as JSONL and return the count, or None with
    `rows` untouched. `render(row)` is the Python line, newline included.

    Only a materialized collection is batched: a generator or sized lazy
    iterable may yield one dict, mutate it and yield it again, so each of its
    rows must be rendered before the next is asked for, which the caller's
    one-at-a-time fallback does."""
    jsonl_lines = _native("jsonl_lines")
    if jsonl_lines is None or type(rows) not in _MATERIALIZED_CONTAINERS:
        return None
    n = 0
    it = iter(rows)
    while batch := list(islice(it, _JSONL_BATCH)):
        data = jsonl_lines(batch)
        if data is not None:
            emit(fh, data)
        else:
            fh.writelines(map(render, batch))
        n += len(batch)
    return n


def cypher(nodes: Mapping[str, Record], edges: list[Record]) -> bytes | None:
    """All of graph.cypher."""
    render = _native("cypher")
    if render is None or type(nodes) is not dict or type(edges) is not list:
        return None
    out: bytes | None = render(nodes, edges)
    return out


def graphml(
    nodes: Mapping[str, Record],
    edges: list[Record],
    labels: Mapping[str, str],
    sizes: Mapping[str, tuple[float, float]],
    pos: Mapping[str, tuple[float, float]],
    colours: Mapping[str, str],
    other_colour: str,
) -> tuple[bytes, bytes] | None:
    """graph.graphml's (`<key>` declarations, contents of `<graph>`)."""
    render = _native("graphml")
    maps = (nodes, labels, sizes, pos, colours)
    if render is None or any(type(m) is not dict for m in maps) or type(edges) is not list:
        return None
    out: tuple[bytes, bytes] | None = render(
        nodes, edges, labels, sizes, pos, colours, other_colour
    )
    return out


def bm25(chunks: Iterable[Record]) -> tuple[list[int], bytes] | None:
    """(document lengths, all of bm25.jsonl) for `chunks`."""
    render = _native("bm25_lines")
    if render is None or type(chunks) is not list:
        return None
    out: tuple[list[int], bytes] | None = render(chunks)
    return out
