"""Tell a damaged index apart from a bug, after a read of it has failed.

The readers trust the shape of what `build` wrote, so a file holding the wrong
JSON surfaces as a TypeError or KeyError deep in a query. Catching those around
every reader would hide real bugs; instead the failure is looked at afterwards,
and only an index that really is malformed is reported as corrupt. Nothing here
runs while reads succeed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import safeio
from .export import path as artifact_path

#: What reading a malformed index can raise. A programming error raises these too,
#: which is why `index_damage` decides between them.
DAMAGE_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    AttributeError,
    IndexError,
    KeyError,
    TypeError,
    RecursionError,
)

_NUMBER = (int, float)
# Per JSONL record: the fields that must be there, then those that may be null or absent.
_RECORDS: dict[str, tuple[dict[str, type], dict[str, type | tuple[type, ...]]]] = {
    "nodes.jsonl": (
        {"id": str, "type": str},
        {
            "name": str,
            "qualname": str,
            "path": str,
            "kind": str,
            "lang": str,
            "start_line": int,
            "end_line": int,
        },
    ),
    "edges.jsonl": (
        {"src": str, "dst": str, "type": str},
        {"confidence": _NUMBER, "line": int, "count": int},
    ),
    "chunks.jsonl": (
        {"id": str, "node_id": str, "text": str},
        {"path": str, "name": str, "qualname": str, "start_line": int, "end_line": int},
    ),
    "bm25.jsonl": ({}, {}),
}
_OBJECTS = (
    "manifest.json",
    "stats.json",
    "index.state.json",
    "bm25.meta.json",
    "vectors.meta.json",
)
_OTHER = ("overview.md", "vectors.npy")


def _record_problem(rec: Any, name: str) -> str | None:
    if not isinstance(rec, dict):
        return "is not a JSON object"
    required, optional = _RECORDS[name]
    for key, kind in required.items():
        if not isinstance(rec.get(key), kind):
            return f"has no usable {key!r} field"
    for key, kinds in optional.items():
        if rec.get(key) is not None and not isinstance(rec[key], kinds):
            return f"has a {key!r} field of the wrong type"
    return None


def _problems(out: Path) -> Iterator[str]:
    for name in (*_RECORDS, *_OBJECTS, *_OTHER):
        p = artifact_path(out, name)
        try:
            if not os.path.lexists(p):
                continue
            if not p.is_file():
                yield f"{name} is not a regular file"
            elif name in _RECORDS:
                with open(p, "rb") as fh:
                    for lineno, raw in enumerate(fh, 1):
                        if not raw.strip():
                            continue
                        try:
                            why = _record_problem(safeio.loads(raw), name)
                        except (ValueError, RecursionError):
                            why = "is not valid JSON"
                        if why:
                            yield f"{name} line {lineno} {why}"
                            break
            elif name in _OBJECTS:
                try:
                    if not isinstance(safeio.loads(p.read_bytes()), dict):
                        yield f"{name} is not a JSON object"
                except (ValueError, RecursionError):
                    yield f"{name} is not valid JSON"
        except OSError:
            continue  # unreadable is not damaged: the caller reports the OSError


def index_damage(out: Path | str) -> str | None:
    """What is wrong with the index at `out`, or None when nothing is."""
    return next(_problems(Path(out)), None)
