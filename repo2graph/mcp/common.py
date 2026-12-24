"""Helpers shared by the MCP tools: argument guards, paging, node lookup, index cache."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
import weakref
from contextlib import suppress
from pathlib import Path
from typing import Any

from .. import safeio
from ..cache import ResultCache
from ..cli_common import _require_graph_index
from ..edgemeta import cite as edge_cite
from ..events import is_debug_mode, reraise_if_debug, shell_arg
from ..export import path as artifact_path
from ..indexcheck import DAMAGE_ERRORS, index_damage
from ..integrity import MAX_METADATA_BYTES, _is_link_like, read_bounded
from ..lock import BuildLock
from ..query import Index
from ..security import _is_secret_path
from ..tasks import AUTO_BUILD_FORMATS as AUTO_BUILD_FORMATS
from ..tasks import AUTO_BUILD_GITIGNORE, SECRET_RULES, build_index
from ..viz import EDGE_TYPES, FRAMEWORK_EDGE_TYPES, REFERENCE_EDGE_TYPES

# --- Guardrail constants, clamping, and token/query bounds for MCP tools.

# Re-exported (`as` makes it explicit, for strict mypy): the tools address it here.

INDEX_DIRNAME = ".r2g"

# JSON replies carry no padding: the reader is a model paying per token.
JSON_COMPACT = (",", ":")
MCP_BUDGET_TOKENS = 6000
MCP_MAX_BUDGET_TOKENS = 12000
# Room for every note a reply can carry plus the "no content fit" message, so
# no reply is ever longer than the budget it used.
MCP_MIN_BUDGET_TOKENS = 256
# Budgets are counted at 4 characters a token, which under-counts code against
# real tokenizers (12,000 heuristic measured 12,584 cl100k); packs are filled to
# budget / (1 + margin) so a cl100k count stays under the advertised ceiling.
MCP_TOKEN_MARGIN = 0.2


def dumps(obj: Any) -> str:
    """Compact JSON for a reply; non-ASCII stays as is (escapes cost tokens)."""
    return json.dumps(obj, separators=JSON_COMPACT, ensure_ascii=False)


def rel_path(value: Any, max_chars: int = 2000) -> str:
    """A client-supplied repo-relative path in the index's form: `/`, no leading `./`."""
    text = _str(value, max_chars).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


MCP_NEIGHBOUR_LIMIT = 20
MCP_MAX_NEIGHBOURS = 50
MCP_MAX_SEARCH_NEIGHBOURS = 50
# Paging walks every edge of a hop rather than sampling, so it needs its own bound (#389).
MCP_MAX_PAGED_NEIGHBOURS = 1000

MCP_MAX_HOPS = 4
MCP_MAX_K = 50

MCP_MAX_QUERY_CHARS = 4000
MCP_MAX_NODE_ID_CHARS = 2000
MCP_MAX_TASK_ID_CHARS = 200

MCP_FIND_LIMIT = 20
MCP_MAX_FIND_LIMIT = 50

MCP_MAX_READ_CHARS = 20000
MCP_READ_CONTEXT = 0
MCP_MAX_READ_CONTEXT = 500

MCP_PATH_HOPS = 6
MCP_MAX_PATH_HOPS = 8
MCP_PATH_PATHS = 3
MCP_MAX_PATHS = 10
MCP_MAX_PATH_VISITED = 4000

DEFAULT_PATH_EDGE_TYPES = ("CALLS", "DEFINES", "IMPORTS")
# Every edge type a graph can hold, so a new one is followed once it has a description.
PATH_EDGE_TYPES = frozenset({*EDGE_TYPES, *REFERENCE_EDGE_TYPES, *FRAMEWORK_EDGE_TYPES})

MCP_IMPACT_HOPS = 3
MCP_MAX_IMPACT_HOPS = 6
MCP_IMPACT_LIMIT = 40
MCP_MAX_IMPACT_VISITED = 4000

EMPTY_RESULT = (
    "no content fit in a {budget}-token budget: nothing matched, "
    "or the budget was too small to render a single line. Retry "
    "with a broader query or budget_tokens up to {ceiling}."
)

BUDGET_RAISED = (
    "_note: budget_tokens={given} is below the minimum; used {floor} (max {ceiling})._\n\n"
)

BUDGET_DEFAULTED = (
    "_note: budget_tokens={given} is not a positive token count; used the default "
    "{default} (max {ceiling})._\n\n"
)


def _int(value: Any, fallback: int) -> int:
    """Safely coerce argument to int, falling back to default on error/overflow."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _defaulted_notes(**args: tuple[Any, int]) -> str:
    """Format diagnostic note lines for non-integer arguments that took defaults."""
    notes = ""
    for name, (value, default) in args.items():
        if value is None or isinstance(value, bool):
            continue
        try:
            int(value)
        except (TypeError, ValueError, OverflowError):
            notes += (
                f"_note: {name}={repr(value)[:40]} is not an integer; "
                f"used the default {default}._\n\n"
            )
    return notes


def _clamp(value: Any, fallback: int, low: int, high: int) -> int:
    """Coerce value to int and clamp between [low, high]."""
    return max(low, min(_int(value, fallback), high))


def _str(value: Any, max_chars: int) -> str:
    """Coerce string argument and clamp length to max_chars."""
    text = "" if value is None else str(value)
    return text[:max_chars]


# --- Opaque continuation cursors for paged MCP tool results (#389).

# The plain-text line a paged result ends with while another page remains.
# Clients that only read text continue by passing <token> back as `cursor`.
NEXT_CURSOR_PREFIX = "next_cursor: "

# Seconds a cursor stays valid after it is issued.
CURSOR_TTL_S = 600

# Longest cursor accepted; anything issued here is well under it.
MAX_CURSOR_CHARS = 512

# Tokens kept free in every page for the `next_cursor` line, so a page plus its
# continuation still fits the ceiling the unpaged answer is held to.
CURSOR_RESERVE_TOKENS = 96

_KEY = secrets.token_bytes(32)
_SIG_BYTES = 16


class PagedText(str):
    """A tool result that carries the cursor for the page after it, if any.

    Behaves as a plain string; the stdio transport reads `next_cursor` to set
    the result's `_meta.nextCursor`.
    """

    next_cursor: str | None = None


class CursorError(Exception):
    """A cursor that cannot be honoured; the message is shown to the caller."""


def index_identity(index: Index) -> str:
    """A short fingerprint of the index build that answered."""
    try:
        build_id = index.manifest.get("build_id")
    except Exception:  # noqa: BLE001 - an unreadable manifest falls back to mtime
        build_id = None
    if not build_id:
        build_id = f"mtime:{_index_mtime(index.dir)!r}"
    return hashlib.sha256(str(build_id).encode("utf8")).hexdigest()[:16]


def args_digest(tool: str, ordering_args: dict[str, Any]) -> str:
    """Digest of the normalized arguments that determine a result's order."""
    body = json.dumps(ordering_args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{tool}\x00{body}".encode("utf8", "surrogatepass")).hexdigest()[:16]


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_cursor(tool: str, digest: str, offset: int, identity: str) -> str:
    """Sign and encode the position of the next page."""
    payload = {
        "t": tool,
        "a": digest,
        "o": int(offset),
        "i": identity,
        "e": int(time.time()) + CURSOR_TTL_S,
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf8")
    sig = hmac.new(_KEY, body, hashlib.sha256).digest()[:_SIG_BYTES]
    return f"{_b64(body)}.{_b64(sig)}"


def decode_cursor(cursor: Any, tool: str, digest: str, identity: str) -> int:
    """The page offset a cursor names, or CursorError saying why it is refused.

    An empty cursor is the opt-in for paging and names the first page.
    """
    if cursor is None or cursor == "":
        return 0
    restart = f're-run {tool} without `cursor` (or with cursor="") to start over.'
    if not isinstance(cursor, str) or len(cursor) > MAX_CURSOR_CHARS or "." not in cursor:
        raise CursorError(f"invalid cursor: not a cursor this server issued; {restart}")
    body_b64, _, sig_b64 = cursor.partition(".")
    try:
        body, sig = _unb64(body_b64), _unb64(sig_b64)
    except (binascii.Error, ValueError):
        raise CursorError(f"invalid cursor: not a cursor this server issued; {restart}") from None
    expected = hmac.new(_KEY, body, hashlib.sha256).digest()[:_SIG_BYTES]
    if not hmac.compare_digest(sig, expected):
        raise CursorError(
            "invalid cursor: it was altered, or issued by another server process "
            f"(cursors do not survive a restart); {restart}"
        )
    try:
        payload = json.loads(body)
        offset = int(payload["o"])
        expires = int(payload["e"])
    except (ValueError, TypeError, KeyError):
        raise CursorError(f"invalid cursor: unreadable payload; {restart}") from None
    if payload.get("t") != tool:
        raise CursorError(
            f"invalid cursor: it was issued by {payload.get('t')!r}, not {tool}; {restart}"
        )
    if payload.get("i") != identity:
        raise CursorError(
            f"index was rebuilt; re-run the query without cursor. The cursor pages a "
            f"result from an earlier build of the index, so its positions no longer "
            f"line up -- {restart}"
        )
    if payload.get("a") != digest:
        raise CursorError(
            "invalid cursor: it belongs to a different query -- keep the arguments "
            f"that fix the order the same across pages; {restart}"
        )
    if time.time() > expires:
        raise CursorError(f"cursor expired (cursors last {CURSOR_TTL_S} seconds); {restart}")
    if offset < 0:
        raise CursorError(f"invalid cursor: negative position; {restart}")
    return offset


def prepend_note(note: str, result: str) -> str:
    """`note + result`, keeping an error an error and a page's cursor."""
    from .schemas import ToolError

    if isinstance(result, ToolError):
        return ToolError(note + result)
    cursor = getattr(result, "next_cursor", None)
    if not cursor:
        return note + result
    out = PagedText(note + result)
    out.next_cursor = cursor
    return out


def with_next_cursor(text: str, next_cursor: str | None) -> PagedText:
    """Append the continuation line (when there is one) and attach the cursor."""
    out = PagedText(f"{text}\n\n{NEXT_CURSOR_PREFIX}{next_cursor}" if next_cursor else text)
    out.next_cursor = next_cursor
    return out


# --- Shared node helpers for the MCP tools.

#: Seconds one index's staleness check is reused (`repo2graph-mcp --staleness-ttl`).
#: Set once by `server.main`; the default, 0, re-checks the working tree on every call.
STALENESS_TTL: dict[str, float] = {"seconds": 0.0}

# index -> (monotonic time, note). Keyed by object: a rebuild opens a new Index.
_STALENESS_MEMO: weakref.WeakKeyDictionary[Index, tuple[float, str]] = weakref.WeakKeyDictionary()


def secret_path(path: str) -> bool:
    """A path the server must not show: the built-in rules plus `--secret-*` ones.

    The extra rules are checked here, not only at build time: a prebuilt index
    (a CI artifact, one built before the flag) was not filtered by them.
    """
    return _is_secret_path(
        path,
        extra_keywords=SECRET_RULES["keywords"] or None,
        extra_dirs=SECRET_RULES["dirs"] or None,
    )


def _path_secret(index: Index, node_id: str) -> bool:
    node = index.store.node(node_id) or {}
    path = node.get("path") or ""
    # A dir node's path is the dir itself: its basename is tested as a name (keywords),
    # and as a folder over another name (secret directory names).
    if node_id.startswith("dir:"):
        return secret_path(path) or secret_path(f"{path}/_")
    return secret_path(path)


def _containing_file(index: Index, node_id: str) -> str | None:
    if node_id.startswith("file:"):
        return node_id if index.store.has(node_id) else None
    node = index.store.node(node_id) or {}
    path = node.get("path") or ""
    if not path:
        return None
    fid = f"file:{path}"
    return fid if index.store.has(fid) else None


def _impact_root(index: Index) -> Path:
    raw = getattr(index, "repo_root", None)
    if raw:
        return Path(str(raw))
    index_dir = Path(getattr(index, "dir", ".") or ".")
    from ..status import stored_source_root

    stored = stored_source_root(artifact_path(index_dir, "manifest.json").parent)
    if stored is not None:
        return stored
    return index_dir.resolve().parent


def _staleness_note(index: Index) -> str:
    """The stale-index warning a tool result leads with, or "" when the index is current.

    Checking re-discovers the working tree, so `--staleness-ttl` reuses the answer
    for that long.
    """
    ttl = STALENESS_TTL["seconds"]
    if ttl > 0:
        hit = _STALENESS_MEMO.get(index)
        if hit is not None and time.monotonic() - hit[0] < ttl:
            return hit[1]
    note = _compute_staleness_note(index)
    if ttl > 0:
        _STALENESS_MEMO[index] = (time.monotonic(), note)
    return note


#: For an index served with `--allow-foreign-index`, whose tree is not compared.
UNCHECKED_NOTE = (
    "_note: freshness was not checked, because this index was not built on this machine; "
    "[cite: path:start-end] line numbers may not match the source._\n\n"
)


def _compute_staleness_note(index: Index) -> str:
    try:
        index_dir = Path(getattr(index, "dir", ".") or ".")
        from ..integrity import is_foreign_index

        if is_foreign_index(index_dir):
            # A publish in progress looks foreign too: its marker is written last.
            served = _has_index(index_dir) and not publishing(index_dir)
            return UNCHECKED_NOTE if served else ""
        repo_root = _impact_root(index)
        if not repo_root.is_dir():
            return ""
        agent_dir = artifact_path(index_dir, "index.state.json").parent

        from ..status import compute_freshness

        fresh = compute_freshness(repo_root, index_dir, agent_dir)
    except (OSError, ValueError):
        return ""
    if fresh.status != "stale":
        return ""
    bits = "; ".join(fresh.reasons) or "the working tree has moved since the build"
    return (
        f"_note: index may be stale relative to the working tree ({bits}). "
        f"[cite: path:start-end] line numbers may no longer match the source. "
        f"Rebuild with `repo2graph build` before trusting citations, or check "
        f"`repo2graph index-status` for the full report._\n\n"
    )


def _edge_record(
    index: Index, src: str, dst: str, etype: str, direction: str | None = None
) -> dict[str, Any] | None:
    """The `etype` edge between `src` and `dst`, as `src`'s adjacency holds it; with
    `direction`, only that way round (`send` calls `_auth`, and a guess calls `send`)."""
    edges = _ADJACENCY.setdefault(index, {})
    if src not in edges:
        if len(edges) >= 64:  # one request renders rows of a few sources; keep the memo small
            edges.clear()
        by_pair: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
        for other, other_type, way, record in index.store.neighbours(src):
            by_pair.setdefault((other, other_type), []).append((way, record))
        edges[src] = by_pair
    for way, record in edges[src].get((dst, etype), ()):
        if direction in (None, way):
            return record
    return None


# index -> {src: {(dst, type): [(direction, edge)]}}: a hub's adjacency is scanned once,
# not once per rendered row. Keyed by object: a rebuild opens a new Index.
_ADJACENCY: weakref.WeakKeyDictionary[
    Index, dict[str, dict[tuple[str, str], list[tuple[str, dict[str, Any]]]]]
] = weakref.WeakKeyDictionary()


def _node_fields(index: Index, node_id: str) -> dict[str, Any]:
    """The fields a client needs to show a node and jump to it."""
    node = index.store.node(node_id) or {}
    return {
        "node_id": node_id,
        "type": node.get("type") or "",
        "name": node.get("name") or "",
        "qualname": node.get("qualname") or "",
        "kind": node.get("kind") or "",
        "path": node.get("path") or "",
        "start_line": node.get("start_line"),
        "end_line": node.get("end_line"),
        "lang": node.get("lang") or "",
    }


def _cochange_pairs(index: Index, file_id: str) -> list[tuple[str, dict[str, Any]]]:
    """`file_id`'s CO_CHANGE partners and their edges, most frequent first, secrets excluded."""
    pairs = [
        (dst, edge)
        for dst, etype, _direction, edge in index.store.neighbours(file_id)
        if etype == "CO_CHANGE" and not _path_secret(index, dst)
    ]
    pairs.sort(key=lambda p: -(p[1].get("count") or 0))
    return pairs


def _edge_note(index: Index, src: str, dst: str, etype: str, direction: str | None = None) -> str:
    edge = _edge_record(index, src, dst, etype, direction)
    if edge is None:
        return ""

    bits = []
    where = edge_cite(edge)
    if where:
        bits.append(f"at {where}")
    conf = edge.get("confidence")
    if isinstance(conf, (int, float)) and conf < 1.0:
        n = edge.get("candidate_count")
        bits.append(f"AMBIGUOUS {conf} of {n} candidates" if n else f"AMBIGUOUS {conf}")
    return f"  -- {', '.join(bits)}" if bits else ""


def _label(index: Index, node_id: str) -> str:
    node = index.store.node(node_id) or {}
    name = node.get("qualname") or node.get("name") or node_id
    where = node.get("path") or ""
    start = node.get("start_line")
    where = f"{where}:{start}" if where and start else where
    return f"`{name}` ({where}) [{node_id}]" if where else f"`{name}` [{node_id}]"


# --- Index lifecycle for MCP tools: open, cache, lock, and auto-build.

#: Re-exported: `mcp.tools`, `mcp.__init__` and the tests address it here.
_build_index = build_index

__all__ = [
    "AUTO_BUILD_GITIGNORE",
    "SECRET_RULES",
    "_build_index",
    "open_index",
    "open_index_or_task",
    "secret_path",
]

_INDEXES: dict[str, Index] = {}
_INDEX_MTIMES: dict[str, float] = {}
_INDEX_BUILD_IDS: dict[str, str | None] = {}
_INDEX_LOCKS_GUARD = threading.Lock()
_INDEX_LOCKS: dict[str, threading.Lock] = {}
_CACHE_BIND_LOCK = threading.Lock()
_CACHE_INDEXES: weakref.WeakKeyDictionary[ResultCache, tuple[str, Index]] = (
    weakref.WeakKeyDictionary()
)


def _bind_cache(cache: ResultCache | None, key: str, index: Index) -> None:
    """Clear `cache` when it moves to a different index instance or directory."""
    if cache is None:
        return
    try:
        with _CACHE_BIND_LOCK:
            prev = _CACHE_INDEXES.get(cache)
            if prev is not None and (prev[0] != key or prev[1] is not index):
                cache.clear()
            _CACHE_INDEXES[cache] = (key, index)
    except TypeError:
        pass


def _index_lock(key: str) -> threading.Lock:
    """The lock covering one index directory, created on first use."""
    with _INDEX_LOCKS_GUARD:
        lock = _INDEX_LOCKS.get(key)
        if lock is None:
            lock = _INDEX_LOCKS[key] = threading.Lock()
        return lock


def _index_mtime(out_path: Path) -> float:
    manifest = artifact_path(out_path, "manifest.json")
    target = manifest if manifest.is_file() else artifact_path(out_path, "chunks.jsonl")
    try:
        return target.stat().st_mtime if target.is_file() else 0.0
    except OSError:
        return 0.0


def _index_build_id(out_path: Path) -> str | None:
    import os
    import stat

    manifest = artifact_path(out_path, "manifest.json")
    if manifest.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(manifest, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf8") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            data = safeio.loads(fh.read())
    except (OSError, ValueError):
        return None
    val = data.get("build_id") if isinstance(data, dict) else None
    return str(val) if val else None


def _has_index(out_path: Path) -> bool:
    """True when `out_path` holds an index a tool can actually read."""
    return out_path.exists() and artifact_path(out_path, "chunks.jsonl").is_file()


def _corrupt(out_path: Path, what: object) -> str:
    """The message for a damaged index, worded as the CLI words it."""
    return (
        f"corrupt index at {out_path}: {what}\n"
        f"rebuild it with `repo2graph build <repo> -o {shell_arg(out_path)}`"
    )


def damaged_index(out_path: Path) -> str | None:
    """The corrupt-index message when the files at `out_path` are malformed, else None."""
    if is_debug_mode():
        return None
    problem = index_damage(out_path)
    return _corrupt(out_path, problem) if problem else None


def _manifest_problem(out_path: Path) -> str | None:
    """Why the manifest cannot be read, or None. A missing or damaged one says
    nothing about where the index was built, so it is not reported as foreign."""
    manifest = artifact_path(out_path, "manifest.json")
    if _is_link_like(manifest):
        return None  # left to the foreign-index check, which refuses a link
    if not manifest.exists():
        return (
            f"index at {out_path} has no manifest.json: the last build was interrupted "
            f"and the index may be incomplete; rebuild it with "
            f"`repo2graph build <repo> -o {shell_arg(out_path)}`"
        )
    try:
        if manifest.is_file():
            data = safeio.loads(read_bounded(manifest, MAX_METADATA_BYTES, what="manifest.json"))
            if isinstance(data, dict) and data.get("build_id"):
                return None
        return _corrupt(out_path, "manifest.json is not a JSON object with a build_id")
    except (OSError, ValueError, RecursionError) as exc:
        return _corrupt(out_path, f"manifest.json is unreadable ({exc})")


def _load_index(out_path: Path, replaced: Index | None = None) -> Index:
    """`_read_index`, with a missing or damaged artifact reported as a ValueError
    naming the rebuild command: a tool call or resource read can answer with that."""
    from ..store import SqliteGraphStore

    if replaced is not None and isinstance(replaced.store, SqliteGraphStore):
        replaced.store.close()  # Windows cannot replace a graph.sqlite that is still open
    try:
        _require_graph_index(out_path)
    except SystemExit as exc:
        raise ValueError(str(exc)) from None
    try:
        return _read_index(out_path)
    except (OSError, ValueError) as exc:
        reraise_if_debug()
        raise ValueError(_corrupt(out_path, exc)) from None
    except DAMAGE_ERRORS as exc:  # a record of the wrong shape, or a bug
        if problem := damaged_index(out_path):
            raise ValueError(problem) from exc
        raise


def _read_index(out_path: Path) -> Index:
    """`Index` on the build's sqlite cache when it is current, as `repo2graph query` opens it.

    Otherwise the JSONL, as before.
    """
    from ..store import SqliteGraphStore, open_graph_store

    store = open_graph_store(out_path, "auto")
    if store is None:
        # Stale (a refresh could not replace it while it was open) or never written.
        from ..cli_build import _save_query_cache  # here: it loads the parser

        _save_query_cache(out_path)
        store = open_graph_store(out_path, "auto")
    for _ in range(3):
        idx = Index(out_path, store=store)
        # A refresh published between opening the store and reading the manifest leaves
        # the old store's graph under the new manifest: reopen until they agree.
        if not isinstance(store, SqliteGraphStore):
            return idx
        if (store.meta("build_id") or None) == (idx.manifest.get("build_id") or None):
            return idx
        store.close()
        store = open_graph_store(out_path, "auto")
    return Index(out_path, store=store)


def publishing(out_path: Path) -> bool:
    """Whether a build holds `out_path`; its swap leaves the index half there for a moment."""
    return BuildLock(out_path).is_taken()


def open_index(
    out: str | Path,
    repo: str | Path | None = None,
    cache: ResultCache | None = None,
    *,
    allow_foreign_index: bool = False,
) -> Index:
    """Open or build an index for `out`, reusing instances across calls."""
    out_path = Path(out)
    busy = publishing(out_path)
    try:
        return _open_index(out_path, repo, cache, allow_foreign_index)
    except (SystemExit, ValueError):
        if not (busy or publishing(out_path)):
            raise
    # "foreign", "no manifest" and the like may be the swap itself: look again after it.
    with suppress(OSError), BuildLock(out_path):
        pass
    return _open_index(out_path, repo, cache, allow_foreign_index)


def _open_index(
    out_path: Path,
    repo: str | Path | None,
    cache: ResultCache | None,
    allow_foreign_index: bool,
) -> Index:
    key = str(out_path.resolve())

    with _index_lock(key):
        if artifact_path(out_path, "chunks.jsonl").is_dir():
            raise ValueError(_corrupt(out_path, "chunks.jsonl is a directory"))
        if _has_index(out_path) and not allow_foreign_index:
            if problem := _manifest_problem(out_path):
                raise ValueError(problem)
            from ..integrity import is_foreign_index

            if is_foreign_index(out_path):
                raise ValueError(
                    f"Refusing to serve foreign index at '{out_path}'. "
                    "The index was not built on this machine. "
                    "Rebuild it with 'repo2graph build' or pass --allow-foreign-index."
                )

        current_mtime = _index_mtime(out_path)
        current_build_id = _index_build_id(out_path)

        index = _INDEXES.get(key)
        if (
            index is not None
            and key in _INDEX_MTIMES
            and current_mtime <= _INDEX_MTIMES[key]
            and current_build_id == _INDEX_BUILD_IDS.get(key)
        ):
            _bind_cache(cache, key, index)
            return index

        if index is not None and _has_index(out_path):
            if cache is not None:
                cache.clear()
            del _INDEXES[key]  # its store is closed below, so it must not be served again
            index = _INDEXES[key] = _load_index(out_path, index)
            _INDEX_MTIMES[key] = current_mtime
            _INDEX_BUILD_IDS[key] = current_build_id
            if repo is not None:
                index.repo_root = Path(repo).resolve()
            _bind_cache(cache, key, index)
            return index

        if index is not None:
            _bind_cache(cache, key, index)
            return index

        if not _has_index(out_path):
            if repo is None:
                # The default layout is <repo>/.r2g, so its parent is the repo to name.
                source = f'"{out_path.parent}"' if out_path.name == INDEX_DIRNAME else "<repo>"
                raise SystemExit(
                    f"error: no repo2graph index found at '{out_path}'. "
                    f'Build one first with: repo2graph build {source} -o "{out_path}"'
                )
            build_fn = getattr(sys.modules.get("repo2graph.mcp"), "_build_index", _build_index)
            build_fn(Path(repo), out_path)
            if cache is not None:
                cache.clear()
            current_mtime = _index_mtime(out_path)
            current_build_id = _index_build_id(out_path)
        index = _INDEXES[key] = _load_index(out_path)
        _INDEX_MTIMES[key] = current_mtime
        _INDEX_BUILD_IDS[key] = current_build_id
        if repo is not None:
            index.repo_root = Path(repo).resolve()
        _bind_cache(cache, key, index)
        return index


OVERRUN_MESSAGE = (
    "the index for this repository is still being built, {overrun_s}s past its "
    "estimate (the last phase, writing the index, can take a while). Call "
    "repo_build_status with task_id {task_id!r} to check."
)


def build_snapshot(task: Any) -> dict[str, Any]:
    """A build task's status, saying so once it runs past its estimate.

    The estimate pins a late build at 99% with eta 0; `eta_s` becomes null and
    `overrun_s` counts the seconds past it, so a client can tell slow from stuck.
    """
    snap: dict[str, Any] = dict(task.snapshot())
    snap.setdefault("overrun_s", None)
    elapsed = getattr(task, "_elapsed", None)
    if snap.get("status") == "building" and callable(elapsed):
        try:
            over = float(elapsed()) - float(getattr(task, "estimated_s", 0) or 0)
        except (TypeError, ValueError):
            over = 0.0
        if over > 0:
            snap["eta_s"] = None
            snap["overrun_s"] = round(over)
    return snap


def open_index_or_task(
    out: str | Path,
    repo: str | Path | None = None,
    cache: ResultCache | None = None,
    tasks: Any = None,
    *,
    allow_foreign_index: bool = False,
) -> tuple[Index | None, str | None]:
    """Open index or launch a background build task if asynchronous builds are enabled."""
    from ..tasks import BUILDING, BUILDING_MESSAGE, FAILED, FAILED_MESSAGE

    out_path = Path(out)
    if tasks is None or _has_index(out_path) or repo is None:
        return open_index(out, repo, cache, allow_foreign_index=allow_foreign_index), None

    task = tasks.for_dir(out_path)
    if task is None:
        task = tasks.start(repo, out_path)

    if task.status == BUILDING:
        snap = build_snapshot(task)
        if snap.get("overrun_s") is not None:
            return None, OVERRUN_MESSAGE.format(**snap)
        return None, BUILDING_MESSAGE.format(**snap)
    if task.status == FAILED:
        return None, FAILED_MESSAGE.format(error=task.error)
    if cache is not None:
        cache.clear()
    return open_index(out, repo, cache, allow_foreign_index=allow_foreign_index), None
