"""Reading a file the repository (or an old index) supplies, whatever is at its path.

A manifest name can be a directory, a FIFO, a device, a dangling or looping
symlink, or a file this process may not read. None of those may crash a build or
park it in `open()`: each reads as "no file there".
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import IO, Any

#: Larger than any hand-written config or lock file a build reads.
MAX_CONFIG_BYTES = 32 << 20


class NotRegularFileError(OSError, ValueError):
    """Something other than a regular file is at the path. Both kinds of caller catch it."""


def regular_opener(path: str, flags: int) -> int:
    """An `open(..., opener=)` that never blocks and accepts only a regular file."""
    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise NotRegularFileError(f"{path} is not a regular file")
    return fd


def open_regular(path: Path | str) -> IO[bytes]:
    """`open(path, "rb")` through `regular_opener`."""
    return open(path, "rb", opener=regular_opener)


def read_regular(path: Path | str) -> bytes:
    """All of the regular file at `path`; OSError for anything else there."""
    with open_regular(path) as fh:
        return fh.read()


#: Levels a JSON document may nest. No file read here comes near it.
MAX_JSON_DEPTH = 500


_CONTAINERS = frozenset((dict, list))


def _too_deep(data: Any) -> bool:
    level = [data]
    for _ in range(MAX_JSON_DEPTH):
        level = [
            v
            for c in level
            for v in (c.values() if type(c) is dict else c)
            if type(v) in _CONTAINERS
        ]
        if not level:
            return False
    return True


def loads(text: str | bytes) -> Any:
    """`json.loads` whose only failure is ValueError, however deep the document nests.

    The limit is ours, not the interpreter's: Python 3.14 parses 100,000 levels when
    the stack is large, and writing them back with an indent takes 10 GB.
    """
    try:
        data = json.loads(text)
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None
    # Each level takes two characters, so a shorter text cannot nest too deeply.
    if len(text) > 2 * MAX_JSON_DEPTH and type(data) in _CONTAINERS and _too_deep(data):
        raise ValueError("JSON is nested too deeply")
    return data


def read_bytes(path: Path | str, limit: int = MAX_CONFIG_BYTES) -> bytes | None:
    """The bytes of the regular file at `path` (symlinks followed), else None."""
    try:
        with open_regular(path) as fh:
            size = os.fstat(fh.fileno()).st_size
            if size > limit:
                return None
            # `read(n)` sets aside n bytes, 4 ms for the whole limit on Windows.
            data = fh.read(size + 1)
            return data + fh.read(limit - len(data)) if len(data) > size else data
    except (OSError, ValueError):  # ValueError: a NUL in the path
        return None


def read_text(path: Path | str, limit: int = MAX_CONFIG_BYTES) -> str | None:
    """`read_bytes` as text: BOM dropped, newlines normalised, bad bytes replaced."""
    raw = read_bytes(path, limit)
    if raw is None:
        return None
    return raw.decode("utf-8-sig", "replace").replace("\r\n", "\n").replace("\r", "\n")
