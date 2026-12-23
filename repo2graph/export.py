"""Serialize the graph: JSONL, GraphML, Cypher, overview, HTML map."""

from __future__ import annotations

import base64
import errno
import functools
import hashlib
import http.client
import io
import json
import math
import os
import random
import re
import shutil
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid as _uuid_mod
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from .edgemeta import EDGE_SCHEMA_VERSION, METHOD_SCIP, counts_as_call, is_test_path
from .events import diagnostic
from .integrity import hide_userinfo
from .security import escape_hidden_unicode
from .viz import (
    EDGE_TYPES,
    FRAMEWORK_EDGE_TYPES,
    FRAMEWORK_NODE_TYPES,
    MAX_NODES,
    NODE_COLORS,
    NODE_TYPES,
    OTHER_COLOR,
    REFERENCE_EDGE_TYPES,
    node_label,
    write_html,
)

if TYPE_CHECKING:
    # Type-only: `graph` pulls in tree-sitter, and query.py imports this module,
    # so a query-only install must not; runtime uses are function-local.
    from .graph import Graph


# --- Push `graph.cypher` into Neo4j over its HTTP API (#401).

BATCH_STATEMENTS = 500
TIMEOUT = 60


class PushError(RuntimeError):
    """A push that stopped part-way; the message says how far it got."""


def read_statements(path: str | Path) -> list[str]:
    """The statements of a `graph.cypher` file, one per line, without the `;`."""
    out = []
    for line in Path(path).read_text(encoding="utf8").split("\n"):
        line = line.strip()
        if line:
            out.append(line[:-1] if line.endswith(";") else line)
    return out


def endpoint(uri: str, database: str) -> str:
    parts = urllib.parse.urlsplit(uri.rstrip("/"))
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(
            "--neo4j-uri must be an http(s) URL such as http://localhost:7474, "
            f"got {hide_userinfo(uri)!r}"
        )
    # The raw text: a password holding "/" or "#" hides the "@" from urlsplit.
    if "@" in uri:
        raise ValueError(
            "--neo4j-uri must not carry credentials; set NEO4J_USER and NEO4J_PASSWORD"
        )
    db = urllib.parse.quote(database, safe="")
    return f"{parts.scheme}://{parts.netloc}{parts.path}/db/{db}/tx/commit"


def _headers(env: Any) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    password = env.get("NEO4J_PASSWORD")
    if password:
        user = env.get("NEO4J_USER") or "neo4j"
        token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
    return headers


def _post(url: str, headers: dict[str, str], statements: list[str]) -> None:
    from .answer import _OPENER

    body = json.dumps({"statements": [{"statement": s} for s in statements]}).encode("utf8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310 - scheme checked by the caller
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        reply = json.loads(resp.read(8 << 20) or b"{}")
    if (
        not isinstance(reply, dict)
        or not isinstance(reply.get("results"), list)
        or not isinstance(reply.get("errors"), list)
    ):
        raise PushError(
            "neo4j returned an unexpected response (expected JSON with results and errors lists)"
        )
    errors = reply["errors"]
    if errors:
        item = errors[0]
        first = item if isinstance(item, dict) else {}
        raise PushError(f"{first.get('code', 'error')}: {first.get('message', item)}")
    results = reply["results"]
    if len(results) < len(statements):
        raise PushError(
            f"neo4j returned {len(results)} result entries for {len(statements)} statements"
        )


def push(
    cypher_path: str | Path,
    uri: str,
    database: str = "neo4j",
    *,
    env: Any = None,
    batch: int = BATCH_STATEMENTS,
) -> int:
    """Send every statement in `cypher_path`; return how many were applied.

    Raises:
        ValueError: A malformed URI.
        PushError: The server refused, or the connection failed, part-way.
    """
    env = os.environ if env is None else env
    url = endpoint(uri, database)
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or "?"
    if (
        env.get("NEO4J_PASSWORD")
        and parsed.scheme == "http"
        and host.lower() not in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError(
            "refusing to send NEO4J_PASSWORD over unencrypted http:// to a non-local host; use https://"
        )
    statements = read_statements(cypher_path)
    diagnostic(
        f"repo2graph: pushing {len(statements)} Cypher statements to neo4j at {host} "
        f"(database {database})"
    )
    headers = _headers(env)
    # The constraint is schema; Neo4j will not run it in a transaction that
    # also writes data, so it goes alone.
    batches = [statements[:1]] + [
        statements[i : i + batch] for i in range(1, len(statements), max(1, batch))
    ]
    applied = 0
    for chunk in batches:
        if not chunk:
            continue
        try:
            _post(url, headers, chunk)
        except (
            PushError,
            urllib.error.URLError,
            http.client.HTTPException,
            OSError,
            ValueError,
            RecursionError,
        ) as exc:
            reason = getattr(exc, "reason", None) or exc
            if isinstance(exc, http.client.HTTPException):
                # It quotes what the server sent: keep it short and printable.
                reason = f"{type(exc).__name__}: {str(exc)[:200]!r}"
            if isinstance(exc, urllib.error.HTTPError):
                reason = f"HTTP {exc.code}"
            raise PushError(
                f"neo4j push stopped after {applied} of {len(statements)} statements: {reason}. "
                f"{Path(cypher_path).name} is complete on disk; pushing again is safe."
            ) from None
        applied += len(chunk)
    return applied


# edgemeta is stdlib-only (typing), so importing it here does not pull the
# tree-sitter stack into a query-only install -- the constraint the graph
# import below is deferred for.


HUMAN_DIR = "human"
AGENT_DIR = "agent"

# A node, edge or artifact record. Values are whatever the graph put there.
Record = dict[str, Any]
# (x, y) in points, and (width, height) in points.
Point = tuple[float, float]
Size = tuple[float, float]


class _Sha256Writer(io.RawIOBase):
    """A write-only raw file that hashes exactly the bytes it stores."""

    def __init__(self, raw: io.FileIO) -> None:
        self._raw = raw
        self.sha256 = hashlib.sha256()

    def writable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._raw.fileno()

    def write(self, data: Any) -> int:
        written = self._raw.write(data)
        self.sha256.update(memoryview(data)[:written])
        return written

    def close(self) -> None:
        if not self.closed:
            self._raw.close()
            super().close()


# path -> (size, mtime_ns, "sha256:<hex>") of text artifacts as they were
# written, so `artifact_checksum` need not read a file back: re-opening a file
# just written is the slowest step of a build wherever an on-access scanner
# holds new files. Bounded; an entry is used once.
_WRITE_DIGESTS: dict[str, tuple[int, int, str]] = {}
_WRITE_DIGESTS_MAX = 512


@contextmanager
def atomic_write(path: Path, mode: str = "w", **open_kw: Any) -> Iterator[IO[Any]]:
    """Write `path` through a temporary sibling, renamed into place on clean exit.

    Yields the open file handle; on any error the temporary file is removed
    and `path` is left untouched. A text-mode ("w") write is hashed on the way
    to disk for `artifact_checksum`.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    hash_text = mode == "w" and not {"buffering", "opener", "closefd"} & open_kw.keys()
    hashed = _Sha256Writer(open(tmp, "wb", buffering=0)) if hash_text else None
    st: os.stat_result | None = None
    try:
        with (
            io.TextIOWrapper(io.BufferedWriter(hashed, 1 << 20), **open_kw)
            if hashed is not None
            else open(tmp, mode, **open_kw)
        ) as fh:
            yield fh
            # fsync before the rename, or a power loss can leave the new name
            # pointing at an empty file that passes every "index exists" check.
            fh.flush()
            os.fsync(fh.fileno())
            if hashed is not None:
                st = os.fstat(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if hashed is not None:
            hashed.close()
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if hashed is None or st is None:
        _WRITE_DIGESTS.pop(str(path), None)
    else:
        while len(_WRITE_DIGESTS) >= _WRITE_DIGESTS_MAX:
            del _WRITE_DIGESTS[next(iter(_WRITE_DIGESTS))]
        _WRITE_DIGESTS[str(path)] = (
            st.st_size,
            st.st_mtime_ns,
            f"sha256:{hashed.sha256.hexdigest()}",
        )


def artifact_checksum(path: Path) -> str:
    """`sha256:<hex>` of an artifact: the digest taken while writing it when the
    file is still that write (same size and mtime), else a fresh read."""
    known = _WRITE_DIGESTS.pop(str(path), None)
    if known is not None:
        st = path.stat()
        if (st.st_size, st.st_mtime_ns) == known[:2]:
            return known[2]
    from .integrity import compute_file_checksum

    return compute_file_checksum(path)


SECTIONS: dict[str, tuple[str, ...]] = {
    "overview.md": (HUMAN_DIR, AGENT_DIR),
    "CHANGELOG.md": (HUMAN_DIR,),
    "graph.html": (HUMAN_DIR,),
    "graph.graphml": (HUMAN_DIR,),
    "nodes.jsonl": (AGENT_DIR,),
    "edges.jsonl": (AGENT_DIR,),
    "chunks.jsonl": (AGENT_DIR,),
    "graph.cypher": (AGENT_DIR,),
    "stats.json": (AGENT_DIR,),
    "index.json": (AGENT_DIR,),
    "index.state.json": (AGENT_DIR,),
    "parse.cache.json": (AGENT_DIR,),
    "vectors.npy": (AGENT_DIR,),
    "vectors.meta.json": (AGENT_DIR,),
    "bm25.jsonl": (AGENT_DIR,),
    "bm25.meta.json": (AGENT_DIR,),
    "manifest.json": (AGENT_DIR,),
}


def rels(name: str) -> list[str]:
    """Every path an artifact is written to, relative to the output directory."""
    return [f"{section}/{name}" for section in SECTIONS[name]]


def rel(name: str) -> str:
    """'nodes.jsonl' -> 'agent/nodes.jsonl'. The path readers should use."""
    return rels(name)[0]


def path(outdir: Path | str, name: str) -> Path:
    """The path an artifact is read back from."""
    return Path(outdir) / rel(name)


def paths(outdir: Path | str, name: str) -> list[Path]:
    return [Path(outdir) / r for r in rels(name)]


def make_path(outdir: Path | str, name: str) -> Path:
    """Like path(), but creates the section directory first."""
    p = path(outdir, name)
    if not p.parent.is_dir():
        p.parent.mkdir(parents=True, exist_ok=True)
    return p


def make_paths(outdir: Path | str, name: str) -> list[Path]:
    out = paths(outdir, name)
    for p in out:
        if not p.parent.is_dir():
            p.parent.mkdir(parents=True, exist_ok=True)
    return out


SCALAR = (str, int, float, bool)


def _flat(d: Mapping[str, Any]) -> dict[str, Any]:
    return {
        k: (v if isinstance(v, SCALAR) else json.dumps(v)) for k, v in d.items() if v is not None
    }


# One encoder: json.dumps builds a new one per call when given options.
_encode_row = json.JSONEncoder(ensure_ascii=False, default=str).encode


def _jsonl_line(row: Any) -> str:
    line = _encode_row(row)
    if line.isascii():  # nothing below to escape
        return line + "\n"
    line = line.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return escape_hidden_unicode(line) + "\n"


def write_jsonl(path: Path, rows: Iterable[Any]) -> int:
    """Stream rows to `path` as LF-terminated JSONL, atomically. Returns the row count."""
    with atomic_write(path, "w", encoding="utf8", errors="surrogateescape", newline="\n") as fh:
        n = 0
        for r in rows:
            fh.write(_jsonl_line(r))
            n += 1
    return n


# yEd draws whatever geometry the file carries, and networkx writes none, so a
# plain export opens as one stack of boxes at the origin. Lay the graph out here
# and ship yFiles node/edge graphics alongside the data keys.
Y_NS = "http://www.yworks.com/xml/graphml"
GRAPHML_NS = "http://graphml.graphdrawing.org/xmlns"
NODE_HEIGHT = 26.0
CHAR_WIDTH = 7.0
# Label length comes from viz.node_label (viz.LABEL_CHARS).


_NEIGHBOR_CELLS = ((1, 0), (1, 1), (0, 1), (-1, 1))


def _grid_pairs(pos: Mapping[str, Any], cell: float) -> Iterator[tuple[str, str]]:
    """Yield the node pairs sitting within one grid cell of each other.

    Every pair lands in the same bucket or in two adjacent ones, and each
    unordered pair is yielded once: only four of the eight neighbouring cells
    are scanned, the other four see the pair from their own side.
    """
    cells: dict[tuple[int, int], list[str]] = defaultdict(list)
    for nid, (x, y) in pos.items():
        cells[(int(x // cell), int(y // cell))].append(nid)
    for (cx, cy), members in cells.items():
        near = [b for dx, dy in _NEIGHBOR_CELLS for b in cells.get((cx + dx, cy + dy), ())]
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                yield a, b
            for b in near:
                yield a, b


def _spring(
    nodes: list[str], adjacency: list[tuple[str, str]], iterations: int
) -> dict[str, Point]:
    """Fruchterman-Reingold in pure Python: networkx's needs numpy, we do not.

    Repulsion runs only between nodes less than 2k apart, bucketed on a grid.
    Past that distance the k^2/d term moves a node by a rounding error, while
    the all-pairs form costs O(n^2) per iteration and dominates big exports.
    """
    n = len(nodes)
    # Seeded: byte-identical artifacts across machines are a documented
    # guarantee (docs/architecture.md, Determinism). Not a secret.
    rng = random.Random(17)  # noqa: S311
    pos = {nid: [rng.uniform(-1.0, 1.0), rng.uniform(-1.0, 1.0)] for nid in nodes}
    k = 1.0 / math.sqrt(n)
    k2 = k * k
    cutoff = 2.0 * k
    temp = 0.1
    cooling = temp / (iterations + 1)
    for _ in range(iterations):
        disp = {nid: [0.0, 0.0] for nid in nodes}
        for a, b in _grid_pairs(pos, cutoff):
            ax, ay = pos[a]
            dx, dy = ax - pos[b][0], ay - pos[b][1]
            dist2 = dx * dx + dy * dy
            if dist2 < 1e-9:
                dx, dy = rng.uniform(-1e-3, 1e-3), rng.uniform(-1e-3, 1e-3)
                dist2 = dx * dx + dy * dy
            force = k2 / dist2  # repulsion, 1/d scaled by 1/d
            disp[a][0] += dx * force
            disp[a][1] += dy * force
            disp[b][0] -= dx * force
            disp[b][1] -= dy * force
        for a, b in adjacency:
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            dist = math.hypot(dx, dy) or 1e-6
            force = dist * dist / k  # attraction along the edge
            ux, uy = dx / dist * force, dy / dist * force
            disp[a][0] -= ux
            disp[a][1] -= uy
            disp[b][0] += ux
            disp[b][1] += uy
        for nid in nodes:
            dx, dy = disp[nid]
            dist = math.hypot(dx, dy) or 1e-6
            step = min(dist, temp)
            pos[nid][0] += dx / dist * step
            pos[nid][1] += dy / dist * step
        temp -= cooling
    return {nid: (xy[0], xy[1]) for nid, xy in pos.items()}


def _shelf(nodes: list[str], sizes: Mapping[str, Size], pad: float = 24.0) -> dict[str, Point]:
    """Row-pack the boxes for graphs too big to force-lay-out in Python.

    Rows are filled in node order, which keeps a file next to the symbols it
    defines, and boxes cannot overlap, so no separation pass is needed.
    """
    area = sum((sizes[nid][0] + pad) * (sizes[nid][1] + pad) for nid in nodes)
    row_width = max(math.sqrt(area * 1.6), max(sizes[nid][0] for nid in nodes) + pad)
    pos: dict[str, Point] = {}
    x = y = row_height = 0.0
    for nid in nodes:
        width, height = sizes[nid]
        if x and x + width > row_width:
            x, y, row_height = 0.0, y + row_height + pad, 0.0
        pos[nid] = (x + width / 2, y + height / 2)
        x += width + pad
        row_height = max(row_height, height)
    return pos


# Even bucketed, force layout costs seconds once the graph collapses into dense
# clusters, and its clustering stops being readable at that size anyway: past
# this many nodes the packed rows are both faster and easier to look at.
SPRING_MAX_NODES = 1500


def _layout(g: Graph, sizes: Mapping[str, Size]) -> dict[str, Point]:
    """Node positions in points, spread so labels do not collide."""
    nodes = list(g.nodes)
    n = len(nodes)
    if n == 0:
        return {}
    if n == 1:
        return {nodes[0]: (0.0, 0.0)}
    if n > SPRING_MAX_NODES:
        return _shelf(nodes, sizes)
    seen: set[tuple[str, str]] = set()
    adjacency: list[tuple[str, str]] = []
    for e in g.edges:
        u, v = e["src"], e["dst"]
        if u != v:
            key = (u, v) if u < v else (v, u)
            if key not in seen:
                seen.add(key)
                adjacency.append((u, v))
    pos = _spring(nodes, adjacency, 120 if n <= 400 else 50)
    # Scale the unit layout so the median node box fits between neighbours.
    span = max(sum(w for w, _ in sizes.values()) / n * 2.0, 160.0) * (n**0.5)
    xs = [p[0] for p in pos.values()]
    ys = [p[1] for p in pos.values()]
    width = (max(xs) - min(xs)) or 1.0
    height = (max(ys) - min(ys)) or 1.0
    pos = {
        nid: ((x - min(xs)) / width * span, (y - min(ys)) / height * span)
        for nid, (x, y) in pos.items()
    }
    return _separate(pos, sizes, 200 if n <= 400 else 60 if n <= 800 else 25)


def _node_size(label: str, degree: int) -> Size:
    """Box a node needs: wide enough for its label, bigger for hubs."""
    scale = min(2.5, 1.0 + degree / 40.0)
    return max(60.0, len(label) * CHAR_WIDTH + 16.0) * scale, NODE_HEIGHT * scale


def _separate(
    pos: dict[str, Point], sizes: Mapping[str, Size], iterations: int
) -> dict[str, Point]:
    """Push overlapping boxes apart; the spring layout only knows points.

    The grid cell is as wide as the widest box, so two overlapping boxes always
    share a cell or sit in adjacent ones and no pair is missed.
    """
    nodes = list(pos)
    pad = 16.0
    cell = max(max(w, h) for w, h in sizes.values()) + pad
    for _ in range(iterations):
        shift = {nid: [0.0, 0.0] for nid in nodes}
        overlaps = 0
        for a, b in _grid_pairs(pos, cell):
            ax, ay = pos[a]
            aw, ah = sizes[a]
            bx, by = pos[b]
            bw, bh = sizes[b]
            gap_x = (aw + bw) / 2 + pad - abs(ax - bx)
            gap_y = (ah + bh) / 2 + pad - abs(ay - by)
            if gap_x <= 0 or gap_y <= 0:
                continue
            overlaps += 1
            # Separate along the axis that needs the smaller move.
            if gap_x < gap_y:
                push = gap_x / 2 * (1.0 if ax >= bx else -1.0)
                shift[a][0] += push
                shift[b][0] -= push
            else:
                push = gap_y / 2 * (1.0 if ay >= by else -1.0)
                shift[a][1] += push
                shift[b][1] -= push
        if not overlaps:
            break
        # Apply every pair's push at once, so a node squeezed by two
        # neighbours settles between them instead of ping-ponging.
        for nid in nodes:
            dx, dy = shift[nid]
            pos[nid] = (pos[nid][0] + dx, pos[nid][1] + dy)
    return pos


# Everything XML 1.0 forbids: C0 controls, surrogates, and the U+xFFFE/U+xFFFF
# non-characters of every plane.
_XML_ILLEGAL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff"
    + "".join(f"\\U{plane << 16 | low:08x}" for plane in range(1, 17) for low in (0xFFFE, 0xFFFF))
    + "]"
)


def _xml_safe(text: str) -> str:
    """Drop characters that are not legal in XML 1.0 (C0 controls, surrogates, U+FFFE/F)."""
    return _XML_ILLEGAL_RE.sub("", text)


def _xml_text(text: str) -> str:
    """Escape element text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _xml_attr(text: str) -> str:
    """Escape an attribute value; whitespace becomes character references."""
    return (
        _xml_text(text)
        .replace('"', "&quot;")
        .replace("\r", "&#13;")
        .replace("\n", "&#10;")
        .replace("\t", "&#09;")
    )


def _graphml_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "long"
    return "double" if isinstance(value, float) else "string"


_NODE_GRAPHICS_TAIL = (
    '          <y:BorderStyle color="#4a4f57" type="line" width="1.0" />\n'
    '          <y:NodeLabel alignment="center" fontSize="11" textColor="#1c2330" visible="true"'
)
_EDGE_GRAPHICS = (
    '      <data key="d_edgegraphics">\n'
    "        <y:PolyLineEdge>\n"
    '          <y:LineStyle color="#a5adba" type="line" width="1.0" />\n'
    '          <y:Arrows source="none" target="standard" />\n'
    '          <y:BendStyle smoothed="false" />\n'
    "        </y:PolyLineEdge>\n"
    "      </data>\n"
    "    </edge>\n"
)


def write_graphml(g: Graph, path: Path) -> None:
    """Export the graph to GraphML, with a layout and yFiles graphics for yEd.

    Written as text, line by line: building an element tree first cost several
    times the graph's size in memory and most of the export's time. The layout
    is two-space indented, attributes in the order given, empty elements as
    `<tag />`.
    """
    degree = Counter(e["src"] for e in g.edges) + Counter(e["dst"] for e in g.edges)
    labels = {nid: node_label(n) for nid, n in g.nodes.items()}
    sizes = {nid: _node_size(labels[nid], degree.get(nid, 0)) for nid in g.nodes}
    pos = _layout(g, sizes)

    # One data key per attribute name, typed from the first value it carries
    # and declared in first-seen order, ahead of the graph.
    keys: dict[tuple[str, str], str] = {}
    key_lines = [
        '  <key id="d_nodegraphics" for="node" yfiles.type="nodegraphics" />\n',
        '  <key id="d_edgegraphics" for="edge" yfiles.type="edgegraphics" />\n',
    ]

    def data_line(scope: str, name: str, value: Any) -> str:
        key = keys.get((scope, name))
        if key is None:
            key = keys[(scope, name)] = f"d{len(keys)}"
            key_lines.append(
                f'  <key id="{key}" for="{scope}" attr.name="{_xml_attr(name)}" '
                f'attr.type="{_graphml_type(value)}" />\n'
            )
        if value is True or value is False:
            text = "true" if value else "false"
        else:
            text = _xml_text(_xml_safe(str(value)))
        return (
            f'      <data key="{key}">{text}</data>\n' if text else f'      <data key="{key}" />\n'
        )

    # Cached: an edge's attributes repeat the same few values. Typed, as 1 == 1.0 == True,
    # and never for a falsy value, as 0.0 == -0.0.
    cached_line = functools.lru_cache(maxsize=1 << 16, typed=True)(data_line)

    @functools.lru_cache(maxsize=1 << 16)
    def xml_id(nid: str) -> str:
        return _xml_attr(_xml_safe(nid))

    body: list[str] = []
    for nid, n in g.nodes.items():
        attrs = _flat(n)
        x, y = pos.get(nid, (0.0, 0.0))
        width, height = sizes[nid]
        label = _xml_text(_xml_safe(labels[nid]))
        colour = NODE_COLORS.get(attrs.get("type") or "", OTHER_COLOR)
        shape = "ellipse" if attrs.get("type") == "symbol" else "roundrectangle"
        body.append(f'    <node id="{xml_id(nid)}">\n')
        body.extend([(cached_line if v else data_line)("node", k, v) for k, v in attrs.items()])
        body.append(
            '      <data key="d_nodegraphics">\n'
            "        <y:ShapeNode>\n"
            f'          <y:Geometry x="{x - width / 2:.2f}" y="{y - height / 2:.2f}" '
            f'width="{width:.2f}" height="{height:.2f}" />\n'
            f'          <y:Fill color="{_xml_attr(colour)}" transparent="false" />\n'
            + _NODE_GRAPHICS_TAIL
            + (f">{label}</y:NodeLabel>\n" if label else " />\n")
            + f'          <y:Shape type="{shape}" />\n'
            "        </y:ShapeNode>\n"
            "      </data>\n"
            "    </node>\n"
        )
    for e in g.edges:
        attrs = _flat(e)
        del attrs["src"], attrs["dst"]
        body.append(f'    <edge source="{xml_id(e["src"])}" target="{xml_id(e["dst"])}">\n')
        body.extend([(cached_line if v else data_line)("edge", k, v) for k, v in attrs.items()])
        body.append(_EDGE_GRAPHICS)

    graph_open = f'  <graph id="{_xml_attr(_xml_safe(str(g.name)))}" edgedefault="directed"'
    # The yFiles namespace is declared only when something uses it.
    has_body = bool(body)
    y_ns = f' xmlns:y="{Y_NS}"' if has_body else ""
    # xmlcharrefreplace: a lone surrogate in an attribute name must not abort the export.
    with atomic_write(path, "w", encoding="utf-8", errors="xmlcharrefreplace", newline="\n") as fh:
        fh.write(
            f"<?xml version='1.0' encoding='utf-8'?>\n<graphml xmlns=\"{GRAPHML_NS}\"{y_ns}>\n"
        )
        fh.writelines(key_lines)
        if has_body:
            fh.write(graph_open + ">\n")
            fh.writelines(body)
            fh.write("  </graph>\n")
        else:
            fh.write(graph_open + " />\n")
        fh.write("</graphml>\n")


# What `json.dumps` does to a str, minus the per-call setup.
_json_str = json.encoder.encode_basestring_ascii


def _cy(v: Any) -> str:
    if isinstance(v, str):
        return _json_str(v)
    return json.dumps(v) if isinstance(v, SCALAR) else _json_str(json.dumps(v))


def _cy_key(k: str) -> str:
    # Always backtick-quote (reserved words, odd keys); a doubled backtick is
    # Cypher's escape, so a key containing one cannot break out of the quoting.
    return "`" + k.replace("`", "``") + "`"


@functools.cache
def _cy_label(value: str) -> str:
    """Backtick-quote a label/reltype. Types are internal constants; anything
    else reaching here is a bug, not a value to escape our way out of."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"not a valid Cypher label: {value!r}")
    return "`" + value + "`"


def write_cypher(g: Graph, path: Path) -> None:
    """Export the graph as an idempotent Cypher MERGE script for Neo4j."""
    lines = ["CREATE CONSTRAINT r2g_id IF NOT EXISTS FOR (n:R2G) REQUIRE n.id IS UNIQUE;"]
    for nid, n in g.nodes.items():
        lab = _cy_label(n["type"].capitalize())
        props = ", ".join(f"{_cy_key(k)}: {_cy(v)}" for k, v in n.items() if k != "type")
        lines.append(f"MERGE (n:R2G:{lab} {{id: {_cy(nid)}}}) SET n += {{{props}}};")

    def prop(key: str, value: Any) -> str:
        return f"{_cy_key(key)}: {_cy(value)}"

    # Cached as in write_graphml.
    cached_prop = functools.lru_cache(maxsize=1 << 16, typed=True)(prop)

    for e in g.edges:
        rel_type = _cy_label(e["type"])
        props = ", ".join(
            [
                (cached_prop if v else prop)(k, v if isinstance(v, SCALAR) else json.dumps(v))
                for k, v in e.items()
                if k not in ("src", "dst", "type")
            ]
        )
        pstr = f" {{{props}}}" if props else ""
        lines.append(
            f"MATCH (a:R2G {{id: {_cy(e['src'])}}}), (b:R2G {{id: {_cy(e['dst'])}}}) "
            f"MERGE (a)-[:{rel_type}{pstr}]->(b);"
        )
    # newline="\n" on every artifact writer: Windows and Linux builds must be byte-identical.
    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


# Text Markdown shows as written: no emphasis, link, HTML, entity, table or list
# syntax. `_` is safe between letters and digits only (`__init__` is bold).
_MD_PLAIN = re.compile(r"(?!\d+[.)](?: |$))(?:[^\W_]|(?<=[^\W_])_+(?=[^\W_])|[ ./():,=@+-])+")


def md_name(text: Any, *, cell: bool = False) -> str:
    """A file or symbol name as Markdown that renders as the name itself.

    Plain names are left alone; anything else becomes a code span. `cell`
    escapes `|`, which would split a table row even inside one.
    """
    name = " ".join(str(text).splitlines())
    if not (_MD_PLAIN.fullmatch(name) and name[:1] not in ("-", "+", " ") and name[-1:] != " "):
        fence = "`"
        while re.search(f"(?<!`){fence}(?!`)", name):
            fence += "`"
        # A span holding only spaces keeps them all; any other drops one pair.
        pad = " " if "`" in (name[:1], name[-1:]) or (name[:1] == name[-1:] == " ") else ""
        name = f"{fence}{pad}{name}{pad}{fence}"
    return name.replace("|", "\\|") if cell else name


def write_overview(g: Graph, path: Path, top: int = 25) -> None:
    """Write agent/overview.md: languages, the `top` hub files and most-called symbols."""
    indeg: Counter[str] = Counter()
    outdeg: Counter[str] = Counter()
    for e in g.edges:
        if e["type"] in ("IMPORTS", "CALLS"):
            # A guessed target (untyped receiver, repo-wide name split) is not
            # a call; overload fan-outs still count (edgemeta.counts_as_call).
            if e["type"] == "CALLS" and not counts_as_call(e):
                continue
            indeg[e["dst"]] += 1
            outdeg[e["src"]] += 1
    files = [n for n in g.nodes.values() if n["type"] == "file"]
    langs = Counter(n.get("lang") for n in files)
    # Test helpers are used a lot and say nothing about the code's layout.
    code = [n for n in g.nodes.values() if not is_test_path(n.get("path") or "")]
    hubs = sorted((n for n in code if n["type"] == "file"), key=lambda n: -indeg[n["id"]])[:top]
    key_syms = sorted((n for n in code if n["type"] == "symbol"), key=lambda n: -indeg[n["id"]])[
        :top
    ]
    out = [
        f"# Repo map: {md_name(g.name)}",
        "",
        f"files: {len(files)}  nodes: {len(g.nodes)}  edges: {len(g.edges)}",
        "languages: " + ", ".join(f"{k}={v}" for k, v in langs.most_common(12) if k),
    ]
    if limits_hit := getattr(g, "limits_hit", {}):
        out.append("")
        out.append("WARNING: Incomplete graph -- resource limits breached:")
        for k, v in sorted(limits_hit.items()):
            out.append(f"  - {k}: {v}")
    out += [
        "",
        "## Most depended-on files",
    ]
    out += [f"- {md_name(n['path'])} (in={indeg[n['id']]})" for n in hubs if indeg[n["id"]]]
    out += ["", "## Most called symbols"]
    out += [
        # The id minus `sym:`, so two overloads (`...@L<line>`) never share a label.
        f"- {md_name(n['id'].removeprefix('sym:'))} ({n['kind']}, in={indeg[n['id']]})"
        for n in key_syms
        if indeg[n["id"]]
    ]
    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write("\n".join(out))


def _git_short_sha(root: Path | str) -> str | None:
    """The short HEAD sha at `root`, or None outside a git checkout."""
    from .integrity import run_git

    sha = run_git(root, ["rev-parse", "--short", "HEAD"])
    return sha.split("\n")[0].strip() or None if sha else None


_SKIP_STAT_LABELS = (
    ("skipped_binary", "binary files"),
    ("skipped_too_large", "files over 1.5 MB"),
    ("skipped_vendor", "vendor/build folders"),
    ("skipped_dotfile", "dotfiles"),
    ("skipped_gitignore", ".gitignore entries"),
    ("skipped_secret", "secret / credential files"),
    ("skipped_secret_dir_source", "of which source files under secret-named directories"),
    ("skipped_lfs", "Git LFS pointer files"),
    ("skipped_case_collision", "case-colliding files"),
    ("skipped_unreadable", "unreadable files"),
    ("skipped_unreadable_dir", "directories that could not be listed"),
    ("skipped_vendor_dir", "vendor/build folders the walk pruned"),
    ("skipped_not_regular", "symlinks and submodule entries"),
    ("skipped_outside", "files reached through a link out of the repo"),
    ("skipped_undecodable_path", "non-UTF-8 filenames"),
    ("skipped_unsafe_path", "filenames with control or hidden characters"),
    ("skipped_parse_timeout", "files kept without symbols: parse timed out"),
    ("skipped_parse_crash", "files kept without symbols: parse crashed"),
)


def write_overview_human(g: Graph, path: Path, top: int = 25, *, sha: str | None = None) -> None:
    """Write human/overview.md: tables of counts, hubs, co-change and skips for a person.

    Edge-type and symbol-kind counts come from `g.stats`, so they match stats.json.
    `sha` is HEAD's short sha when the caller already has it, "" when there is none.
    """
    files = [n for n in g.nodes.values() if n["type"] == "file"]
    langs = Counter(n.get("lang") for n in files)

    indeg: Counter[str] = Counter()
    dominant: dict[str, Counter[str]] = defaultdict(Counter)
    for e in g.edges:
        dst = e["dst"]
        if g.nodes.get(dst, {}).get("type") == "file":
            indeg[dst] += 1
            dominant[dst][e["type"]] += 1

    out = [f"# Repo overview: {md_name(g.name)}", ""]

    out += ["## At a glance", "", "| Metric | Value |", "| --- | --- |"]
    out.append(f"| Files indexed | {len(files)} |")
    out.append(f"| Functions | {g.stats.get('symbol:function', 0)} |")
    out.append(f"| Methods | {g.stats.get('symbol:method', 0)} |")
    out.append(f"| Classes | {g.stats.get('symbol:class', 0)} |")
    out.append(f"| Total edges | {g.stats.get('edges', len(g.edges))} |")
    lang_str = ", ".join(f"{k}={v}" for k, v in langs.most_common(12) if k) or "none detected"
    out.append(f"| Languages | {lang_str} |")
    if sha is None:
        sha = _git_short_sha(g.root)
    if sha:
        out.append(f"| Built at | {sha} |")
    out.append("")

    out.append("## Top 10 most-connected files (by in-degree)")
    out.append("")
    hubs = sorted((n for n in files if indeg[n["id"]]), key=lambda n: -indeg[n["id"]])[:10]
    if hubs:
        out += ["| Rank | File | In-degree | Dominant edge type |", "| --- | --- | --- | --- |"]
        for i, n in enumerate(hubs, 1):
            dom_type, _ = dominant[n["id"]].most_common(1)[0]
            where = md_name(n["path"], cell=True)
            out.append(f"| {i} | {where} | {indeg[n['id']]} | {dom_type} |")
    else:
        out.append("No file has an incoming edge yet.")
    out.append("")

    cochange = [e for e in g.edges if e["type"] == "CO_CHANGE"]
    if cochange:
        out.append("## CO_CHANGE hotspots")
        out.append("")
        out.append(
            "These files are frequently edited together — treat as implicit "
            "dependencies even if no CALLS edge exists."
        )
        out.append("")
        out += ["| File A | File B | Co-change count |", "| --- | --- | --- |"]
        for e in sorted(cochange, key=lambda e: -e.get("count", 0))[:5]:
            a = g.nodes.get(e["src"], {}).get("path", e["src"])
            b = g.nodes.get(e["dst"], {}).get("path", e["dst"])
            out.append(
                f"| {md_name(a, cell=True)} | {md_name(b, cell=True)} | {e.get('count', 0)} |"
            )
        out.append("")

    out.append("## Edge type breakdown")
    out.append("")
    edge_counts = sorted(
        ((k[len("edge:") :], v) for k, v in g.stats.items() if k.startswith("edge:")),
        key=lambda kv: -kv[1],
    )
    total_edges = sum(v for _, v in edge_counts)
    if edge_counts:
        out += ["| Edge type | Count | % of total |", "| --- | --- | --- |"]
        for etype, count in edge_counts:
            pct = (count / total_edges * 100) if total_edges else 0.0
            out.append(f"| {etype} | {count} | {pct:.1f}% |")
    else:
        out.append("No edges were recorded.")
    out.append("")

    max_bytes = getattr(getattr(g, "config", None), "max_file_bytes", 1_500_000)
    mb = max_bytes / 1_000_000
    skip_labels = [
        (k, f"files over {mb:g} MB" if k == "skipped_too_large" else lbl)
        for k, lbl in _SKIP_STAT_LABELS
    ]
    skip_bullets = [f"- {label}: {g.stats[key]}" for key, label in skip_labels if g.stats.get(key)]
    if skip_bullets:
        out.append("## What was skipped")
        out.append("")
        out += skip_bullets
        out.append("")

    if limits_hit := getattr(g, "limits_hit", {}):
        out.append("## Incomplete graph warning")
        out.append("")
        out.append(
            "> **Warning:** This graph is partial. The build reached one or more configured resource limits:"
        )
        out.append("")
        for k, v in sorted(limits_hit.items()):
            out.append(f"- **{k}**: {v}")
        out.append("")

    out.append("## How to explore")
    out.append("")
    out.append("```")
    out.append("open .r2g/human/graph.html        # interactive picture")
    out.append('repo2graph query -o .r2g "your question here"   # ask a question')
    out.append("repo2graph stats -o .r2g          # full stats")
    out.append("```")

    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write("\n".join(out) + "\n")


# Every edge carries these (repo2graph/edgemeta.py). Written into manifest.json
# so a consumer can learn what the fields mean without the source.
EDGE_FIELDS = {
    "type": "the relationship; one of the edge_types above",
    "method": (
        "how the relationship was extracted: tree-sitter/<lang> (read from a parse tree), "
        "name-resolver (a parsed name matched against this repo's definitions -- the only "
        "method whose confidence is routinely below 1), filesystem, git-log, or call-graph "
        "(derived from a path of CALLS edges; TESTS only)"
    ),
    "confidence": (
        "P(dst is the correct target | the relationship at `evidence` exists), 0..1. "
        "Not a probability that the relationship exists: that is what `evidence` is for. "
        "An ambiguous name matching n candidates yields n edges at 1/n each. "
        "Never encodes dynamic dispatch -- see call_kind and docs/architecture.md"
    ),
    "evidence": (
        "{path, line} where the relationship is written, 1-based, or null when there is "
        "none to cite: CONTAINS is a filesystem fact and CO_CHANGE is a history fact, and "
        "citing a line for either would be a fabricated citation"
    ),
    "candidate_count": "how many definitions the name could have meant (CALLS, INHERITS)",
    "ambiguous": "present and true when the name matched more than one definition",
    "untyped_receiver": (
        "present and true when a builtin-collection method name (get, pop, append, ...) was "
        "called on a receiver of unknown type; confidence is capped at 0.2"
    ),
    "count": "how many times this relationship occurs; `evidence` cites the first",
    "hops": (
        "TESTS only: how many CALLS edges the best path from the test to dst spans; "
        "`evidence` cites the call in the test where that path starts"
    ),
}
# Appended to EDGE_FIELDS["method"] only when the graph has `build --scip`
# edges (#380), so a default build's manifest is unchanged.
SCIP_METHOD_NOTE = (
    "; scip (build --scip only: the target a SCIP index names for that call site or base, "
    "confidence 1.0, resolution_kind scip)"
)

ID_GRAMMAR = {
    "repo": "repo:<name>",
    "dir": "dir:<path>",
    "file": "file:<path>",
    "symbol": "sym:<path>::<qualname>[@L<line>]",
    "module": "module:<import target>",
    "external": "external:<name>",
    "note": (
        "Ids are stable and constructible by hand; paths are relative to the repo root. "
        "A symbol id is sym:<path>::<qualname> for the first definition of a qualname in a "
        "file; a later definition with the same qualname (an overload, a conditional "
        "redefinition) appends @L<start_line> so every definition keeps its own node and chunk."
    ),
}

FILE_NOTES = {
    "nodes.jsonl": "one JSON object per node; `id` and `type` always present, the rest depends on type",
    "edges.jsonl": "one JSON object per edge: src, dst, type, plus edge attributes",
    "chunks.jsonl": "retrieval chunks, written whenever chunks are built regardless of --formats (split at ~4000 chars) plus residual and whole-file chunks; `text` opens with a header naming the chunk's neighbours",
    "graph.cypher": "idempotent MERGE script for Neo4j / Memgraph",
    "stats.json": "node, edge and symbol counts, parse errors, entrypoint count",
    "overview.md": "the repo map in prose: languages, most depended-on files, most called symbols",
    "index.json": "repo slug and indexed commit; written by `repo2graph github` only",
    "index.state.json": "per-file sha256 of the bytes that were indexed, for change detection between builds",
    "parse.cache.json": "per-file symbols, imports and content hash, so `repo2graph build --incremental` can skip re-parsing files that did not change",
    "vectors.npy": "chunk embeddings as a plain NPY v1.0 array (C-order, <f4, or |i1 with per-row `scales` in vectors.meta.json after `embed --quantize int8`; one row per chunk id there); written by `repo2graph embed` only",
    "vectors.meta.json": "the embedding model id, vector width and the chunk ids and text hashes each vectors.npy row belongs to",
    "bm25.jsonl": "lexical inverted index: term postings with term counts",
    "bm25.meta.json": "BM25 index metadata: build_id, avgdl, chunk lengths",
    "manifest.json": "this file",
    "graph.html": "the interactive map, for a person in a browser",
    "graph.graphml": "the graph with a layout and yFiles node graphics, for yEd, Gephi, NetworkX or igraph",
}

# Manifest prose templates: `{n}` is the build's --max-call-candidates,
# substituted by _fanout() so the prose matches the index it ships with (#245).
HOW_TO_READ = [
    "Start with overview.md: it names the languages, the hub files and the most called symbols.",
    "To trace a flow, start at a node with entrypoint: true — nothing in the repo calls it — and follow CALLS edges forward; nodes.jsonl also carries `reach`, the number of symbols an entry point can reach, for the busiest 200 of them.",
    "To answer a question about code, score chunks.jsonl lexically or by embedding, then walk one hop out over CALLS/DEFINES/IMPORTS to pull in the neighbours. repo2graph.query.Index does both.",
    "Chunk `callees` holds in-repo targets as path::qualname; `callees_external` holds bare stdlib and third-party names that were never resolved.",
    "CALLS resolution is name-based, not type-based: an overloaded or shadowed name emits up to {n} candidate edges, each with confidence 1/n. Filter on confidence == 1.0 when a wrong edge would be costly.",
    "GraphRAG retrieval protocol: score chunks.jsonl for the question, then expand one hop from each seed over CALLS out (callees), CALLS in (callers), DEFINES in (the defining file) and INHERITS out (base classes), keeping only CALLS edges whose confidence >= 1.0; pack the seeds first and the neighbours after, under a character budget, and cite every chunk as path:start-end from its start_line/end_line.",
    'repo2graph.query.Index.pack_context implements that protocol and returns the packed markdown; `repo2graph rag "<question>" -o <outdir>` is the same thing from the command line (--min-conf sets the confidence filter, --no-expand turns the graph hop off).',
]


# manifest.json's usage_hints: a keyed lookup, unlike the HOW_TO_READ prose.
TOOL_DECISION_TREE = {
    "orient_first": (
        "Call repo_map once to get languages, hub files and entry points before any other tool."
    ),
    "search_by_question": (
        "Use repo_search for natural-language questions; it returns cited "
        "chunks plus graph neighbours."
    ),
    "trace_relationships": (
        "Use repo_neighbours with a node_id to hop through callers, callees, "
        "base classes and defining files."
    ),
    "node_id_format": (
        "sym:pkg/relative/path.py::function_name -- read the 'id' field off "
        "nodes.jsonl or a chunk's node_id directly; or take a chunk's "
        "caller_edges/callee_edges/base_edges target (which is a bare "
        "path::qualname) and prefix 'sym:' to construct one."
    ),
}

CONFIDENCE_SEMANTICS = {
    "1.0": "Certain: the call name resolved to exactly one definition.",
    "lt_1.0": (
        "Ambiguous: the name matched multiple candidates, fanned out to up "
        "to {n} CALLS edges at 1/n confidence each. Filter to confidence == 1.0 "
        "when correctness matters more than recall. IMPORTS, DEFINES and "
        "INHERITS edges carry no confidence key -- they are never ambiguous."
    ),
}

APPROXIMATIONS = [
    "Call resolution is name-based; ambiguous names fan out to up to {n} edges at 1/n confidence.",
    "Dynamic dispatch, reflection and generated code are invisible to a parser.",
    "Absence of an edge is not proof of absence of a call.",
    "A TESTS edge means a test reaches the symbol through CALLS edges, not that it asserts on it.",
]

DYNAMIC_CALLS_NOTE = (
    "No CALLS edge does not prove no call happens at runtime. Dynamic "
    "dispatch, reflection and generated code are invisible to a parser -- "
    "hedge answers about them accordingly."
)


def _fanout(text: str, max_call_candidates: int) -> str:
    """Substitute a build's fan-out limit into one manifest prose template.

    `str.replace`, not `str.format`: a literal brace in the prose must not fail a build.
    """
    return text.replace("{n}", str(max_call_candidates))


def _source_revision(g: Any) -> dict[str, Any]:
    """The git provenance of the tree `g` was built from; {} when there is none."""
    try:
        from .integrity import get_source_provenance

        root = getattr(g, "root", None)
        return {} if root is None else get_source_provenance(root)
    except OSError:
        return {}


def write_manifest(
    g: Any,
    path: Path,
    written: list[str],
    *,
    checksums: dict[str, Any] | None = None,
    source_revision: dict[str, Any] | None = None,
) -> None:
    """Write manifest.json describing index metadata, schemas, and statistics.

    Args:
        g: Graph instance or duck-typed object carrying nodes and stats.
        path: Target file path for the manifest.
        written: List of relative artifact paths generated during export.
        checksums: Optional mapping of relative artifact paths to SHA-256 hashes.
        source_revision: The git provenance, when the caller already has it.
    """
    from .graph import DEFAULT_MAX_CALL_CANDIDATES

    # A hand-built or duck-typed `g` gets build()'s default rather than failing.
    mcc = getattr(g, "max_call_candidates", DEFAULT_MAX_CALL_CANDIDATES)
    if not isinstance(mcc, int) or isinstance(mcc, bool) or mcc < 1:
        mcc = DEFAULT_MAX_CALL_CANDIDATES
    entry = sorted(
        (n for n in g.nodes.values() if n.get("entrypoint")),
        key=lambda n: (-n.get("reach", 0), n["path"], n["qualname"]),
    )
    present = {e.get("type") for e in getattr(g, "edges", ())}
    edge_types = {
        **EDGE_TYPES,
        **{k: v for k, v in REFERENCE_EDGE_TYPES.items() if k in present},
        **{k: v for k, v in FRAMEWORK_EDGE_TYPES.items() if k in present},
    }
    present_nodes = {n.get("type") for n in getattr(g, "nodes", {}).values()}
    node_types = {
        **NODE_TYPES,
        **{k: v for k, v in FRAMEWORK_NODE_TYPES.items() if k in present_nodes},
    }
    edge_fields = EDGE_FIELDS
    if any(e.get("method") == METHOD_SCIP for e in getattr(g, "edges", ())):
        edge_fields = {**EDGE_FIELDS, "method": EDGE_FIELDS["method"] + SCIP_METHOD_NOTE}
    cfg = getattr(g, "config", None)
    if cfg and getattr(cfg, "include_secrets", False):
        secret_filter_policy = "include-secrets"  # noqa: S105 - a policy/method name, not a credential
    else:
        secret_filter_policy = (
            getattr(cfg, "secret_policy", "redact-match") if cfg else "redact-match"
        )

    try:
        from . import __version__ as _tool_ver
    except ImportError:
        _tool_ver = "unknown"

    if source_revision is None:
        source_revision = _source_revision(g)

    build_id = getattr(g, "build_id", None) or str(_uuid_mod.uuid4())
    g.build_id = build_id

    limits_hit = dict(getattr(g, "limits_hit", {}) or {})
    incomplete = bool(limits_hit)

    manifest = {
        "format": "repo2graph/1",
        "build_id": build_id,
        "tool_version": _tool_ver,
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "source_revision": source_revision,
        "complete": not incomplete,
        "incomplete": incomplete,
        "limits_hit": limits_hit,
        "checksums": checksums or {},
        "repo": g.name,
        # Never an absolute source root: this file ships, and the build
        # machine's path is private (it lives in LOCAL_FILE). A remote build
        # records `github:owner/repo@sha` since its clone is gone.
        "source_remote": getattr(g, "source_remote", None),
        "written": written,
        "secret_filter_policy": secret_filter_policy,
        "sections": {
            HUMAN_DIR: "for people: prose map and drawings",
            AGENT_DIR: "for programs: the graph, the chunks, this manifest",
        },
        "files": {
            name: FILE_NOTES[name]
            for name in sorted({w.split("/", 1)[1] for w in written} & set(FILE_NOTES))
        },
        "node_types": node_types,
        "edge_types": edge_types,
        "edge_fields": edge_fields,
        "edge_schema_version": EDGE_SCHEMA_VERSION,
        "id_grammar": ID_GRAMMAR,
        "chunk_fields": [
            "id",
            "node_id",
            "type",
            "kind",
            "path",
            "lang",
            "name",
            "qualname",
            "start_line",
            "end_line",
            "entrypoint",
            "callers",
            "callees",
            "callees_external",
            "caller_edges",
            "callee_edges",
            "base_edges",
            "text",
        ],
        "chunk_optional_fields": ["split"],
        "counts": dict(g.stats),
        "quality_metrics": {
            "files_discovered": g.stats.get("files", 0),
            "files_parsed": g.stats.get("parsed", 0),
            "parse_errors": g.stats.get("parse_errors", 0),
            "files_with_parse_errors": g.stats.get("files_with_parse_errors", 0),
            "imports_resolved": g.stats.get("imports_resolved", 0),
            "imports_unresolved": g.stats.get("imports_unresolved", 0),
            "calls_scoped": g.stats.get("calls_scoped", 0),
            "calls_unique_global": g.stats.get("calls_unique_global", 0),
            "calls_ambiguous": g.stats.get("calls_ambiguous", 0),
            "calls_external": g.stats.get("calls_external", 0),
            "calls_untyped_receiver": g.stats.get("calls_untyped_receiver", 0),
        },
        "entrypoints": [
            {
                "id": n["id"],
                "path": n["path"],
                "qualname": n["qualname"],
                "kind": n["kind"],
                "reach": n.get("reach"),
            }
            for n in entry[:25]
        ],
        "entrypoint_rule": (
            "a function or method that no CALLS edge points at and that is "
            "not nested inside another function, and that is not test code"
        ),
        # As a number, for consumers calibrating a confidence filter; in no other artifact.
        "max_call_candidates": mcc,
        "how_to_read": [_fanout(s, mcc) for s in HOW_TO_READ],
        "approximations": [_fanout(s, mcc) for s in APPROXIMATIONS],
        "usage_hints": {
            "tool_decision_tree": TOOL_DECISION_TREE,
            "confidence_semantics": {k: _fanout(v, mcc) for k, v in CONFIDENCE_SEMANTICS.items()},
            "edge_type_meanings": edge_types,
            # Everything excluded by policy, not just what this build skipped.
            "what_is_not_indexed": [label for _, label in _SKIP_STAT_LABELS]
            + ["dynamic dispatch -- code that decides at runtime which function to call"],
            "dynamic_calls_note": DYNAMIC_CALLS_NOTE,
        },
    }
    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(manifest, indent=2) + "\n")


STATE_FORMAT = "repo2graph/state-1"

INDEX_SCHEMA_VERSION = "2"


def _stats_extra(g: Graph, sha: str | None = None) -> dict[str, Any]:
    """Additive stats.json fields, computed from the in-memory graph at write time."""
    indeg: Counter[str] = Counter()
    for e in g.edges:
        # Ambiguous CALLS are guesses (every `dict.get` "calls" each `.get` method), not hubs.
        if e["type"] == "IMPORTS" or (e["type"] == "CALLS" and not e.get("ambiguous")):
            indeg[e["dst"]] += 1
    testable = g.stats.get("testable_symbols", 0)
    hubs = sorted(
        (n for n in g.nodes.values() if n["type"] in ("file", "symbol") and indeg[n["id"]]),
        key=lambda n: -indeg[n["id"]],
    )[:10]
    extra: dict[str, Any] = {
        "total_symbols": sum(
            v for k, v in g.stats.items() if k.startswith("symbol:") and isinstance(v, int)
        ),
        "top_hub_nodes": [
            {
                "node_id": n["id"],
                "label": n.get("qualname") or n.get("path") or n.get("name") or n["id"],
                "in_degree": indeg[n["id"]],
            }
            for n in hubs
        ],
        "languages": dict(
            Counter(
                n.get("lang") for n in g.nodes.values() if n["type"] == "file" and n.get("lang")
            ).most_common()
        ),
        # Flipped by _mark_has_vectors when the later `embed` command runs.
        "has_vectors": False,
        "index_schema_version": INDEX_SCHEMA_VERSION,
        # Which resource ceilings bound this build. Recorded under every
        # --limit-policy (truncate silences stderr, never this): it is the only
        # way to tell a dropped edge from a missing one.
        "limits_hit": dict(getattr(g, "limits_hit", {}) or {}),
        # Non-test functions reachable from a test: an upper bound on coverage, not a measure.
        "tested_symbol_fraction": (
            round(g.stats.get("tested_symbols", 0) / testable, 3) if testable else 0.0
        ),
    }
    if sha is None:
        sha = _git_short_sha(g.root)
    if sha:
        extra["built_at_commit"] = sha
    cochange = sorted(
        (e for e in g.edges if e["type"] == "CO_CHANGE"), key=lambda e: -e.get("count", 0)
    )[:5]
    if cochange:
        extra["co_change_hotspots"] = [
            {
                "file_a": g.nodes.get(e["src"], {}).get("path", e["src"]),
                "file_b": g.nodes.get(e["dst"], {}).get("path", e["dst"]),
                "weight": e.get("count", 0),
            }
            for e in cochange
        ]
    return extra


def _mark_has_vectors(outdir: Path | str) -> bool:
    """Flip stats.json's has_vectors to True after `embed`. Best-effort, like register_written."""
    target = path(outdir, "stats.json")
    try:
        with open(target, encoding="utf8", newline="\n") as fh:
            stats = json.load(fh)
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not isinstance(stats, dict):
        return False
    stats["has_vectors"] = True
    with atomic_write(target, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(stats, indent=2) + "\n")
    return True


def register_written(outdir: Path | str, names: Iterable[str]) -> bool:
    """Merge `names` into an existing manifest's `written`, `files`, and `checksums`.

    For commands that run after `build` (embed, the changelog): every other
    manifest key is left as it was. False when there is no readable manifest.
    """
    name_list = list(names)
    if rel("vectors.npy") in name_list and _mark_has_vectors(outdir):
        name_list.append(rel("stats.json"))  # rewritten, so its checksum is too
    target = path(outdir, "manifest.json")
    try:
        with open(target, encoding="utf8", newline="\n") as fh:
            manifest = json.load(fh)
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not isinstance(manifest, dict):
        return False
    written = [w for w in (manifest.get("written") or []) if isinstance(w, str)]
    files = dict(manifest.get("files") or {})
    checksums = dict(manifest.get("checksums") or {})
    for name in name_list:
        if name not in written:
            written.append(name)
        base = name.split("/", 1)[-1]
        if base in FILE_NOTES:
            files[base] = FILE_NOTES[base]
        artifact_file = Path(outdir) / name
        if artifact_file.exists():
            try:
                from .integrity import compute_file_checksum

                checksums[name] = compute_file_checksum(artifact_file)
            except OSError:
                pass
    manifest["written"] = written
    manifest["files"] = files
    manifest["checksums"] = checksums
    with atomic_write(target, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(manifest, indent=2) + "\n")
    return True


def write_state(g: Graph, path: Path, n_chunks: int) -> None:
    """The per-file content hashes a later incremental build reads back.

    `filters` records this build's discovery filters: a freshness check that
    re-discovers with different ones reports every excluded file as added.
    """
    cfg = getattr(g, "config", None)
    state = {
        "format": STATE_FORMAT,
        "files": dict(getattr(g, "file_hashes", {}) or {}),
        "chunks": n_chunks,
        "filters": {
            "include": getattr(g, "include_globs", None),
            "exclude": getattr(g, "exclude_globs", None),
            "include_vendor": bool(getattr(cfg, "include_vendor", False)),
            "include_secrets": bool(getattr(cfg, "include_secrets", False)),
            "extra_exclude_dirs": list(getattr(cfg, "extra_exclude_dirs", None) or []),
            "extra_secret_keywords": list(getattr(cfg, "extra_secret_keywords", None) or []),
            "extra_secret_dirs": list(getattr(cfg, "extra_secret_dirs", None) or []),
            "max_file_bytes": int(getattr(cfg, "max_file_bytes", 0) or 0),
            "chunk_large_files": bool(getattr(cfg, "chunk_large_files", False)),
            # The caps too: a capped index re-discovered without them reads stale.
            "max_files": int(getattr(g, "max_files", 0) or 0),
            "max_bytes": int(getattr(g, "max_bytes", 0) or 0),
        },
    }
    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(state, indent=2) + "\n")


def write_parse_cache(g: Graph, path: Path) -> None:
    """Write the per-file parse cache the next `--incremental` build reads.

    Args:
        g: The Graph just built; its `parse_cache` is the payload.
        path: Destination for `parse.cache.json`.
    """
    from .parse import PARSE_CACHE_FORMAT, grammar_fingerprint, parse_cache_identity

    payload = {
        "format": STATE_FORMAT,
        "cache_format": PARSE_CACHE_FORMAT,
        # Cache key, not metadata: a grammar upgrade changes what the same bytes
        # parse to without bumping PARSE_CACHE_FORMAT.
        "grammars": grammar_fingerprint(),
        # The rest of the key: language tables and parse options (#302).
        "identity": parse_cache_identity(getattr(g, "config", None)),
        "files": dict(getattr(g, "parse_cache", {}) or {}),
    }
    with atomic_write(path, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def load_parse_cache(outdir: Path, config: Any = None) -> dict[str, Any]:
    """`load_parse_cache_report` without the reason."""
    return load_parse_cache_report(outdir, config)[0]


def load_parse_cache_report(outdir: Path, config: Any = None) -> tuple[dict[str, Any], str | None]:
    """Read a previous build's parse cache out of an index directory.

    Every failure mode -- missing, foreign, unreadable, malformed, a format
    bump, a grammar or parse-option change -- returns an empty dict and so a
    full build: silently reusing entries it does not understand is the one
    unsafe outcome. A cache with no `grammars` key never matches, by design.

    Args:
        outdir: The index directory (the one holding `agent/`).
        config: The `BuildConfig` of the build about to run. Its parse options
            are part of the key; None means the defaults.

    Returns:
        `({relpath: entry}, reason)`. The dict is empty when no usable cache is
        present; `reason` then says why a cache that *was* there was discarded
        (None when there was simply no cache).
    """
    from .integrity import is_foreign_index
    from .parse import PARSE_CACHE_FORMAT, grammar_fingerprint, parse_cache_identity

    out = Path(outdir)
    cache_path = path(out, "parse.cache.json")
    # Checked first: a first build has no local.json either, and is not foreign.
    if not cache_path.exists():
        return {}, None
    if is_foreign_index(out):
        return {}, "the index was built on another machine"

    try:
        if cache_path.is_symlink():
            return {}, "parse.cache.json is a symlink"
        try:
            if not cache_path.resolve().is_relative_to(out.resolve()):
                return {}, "parse.cache.json resolves outside the index"
        except OSError:
            return {}, "parse.cache.json could not be resolved"
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(cache_path, flags)
        with os.fdopen(fd, "r", encoding="utf8") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}, "parse.cache.json is not a regular file"
            data = json.load(fh)
    except (OSError, ValueError, KeyError) as exc:
        return {}, f"parse.cache.json is unreadable ({type(exc).__name__})"
    if not isinstance(data, dict):
        return {}, "parse.cache.json is malformed"
    if data.get("cache_format") != PARSE_CACHE_FORMAT:
        return {}, f"cache format {data.get('cache_format')} -> {PARSE_CACHE_FORMAT}"
    if data.get("grammars") != grammar_fingerprint():
        return {}, f"grammars {data.get('grammars')} -> {grammar_fingerprint()}"
    recorded = data.get("identity")
    current = parse_cache_identity(config)
    if not isinstance(recorded, dict):
        return {}, "cache predates the parse-option key"
    # Both sides: an option that is off leaves no key, so it can only be seen as dropped.
    keys = sorted(current.keys() | recorded.keys())
    changed = [k for k in keys if recorded.get(k) != current.get(k)]
    if changed:
        return {}, "; ".join(f"{k} {recorded.get(k)} -> {current.get(k)}" for k in changed)
    files = data.get("files")
    return (files, None) if isinstance(files, dict) else ({}, "parse.cache.json has no files")


def _fsync_dir(path: Path) -> None:
    """Persist a directory's entries (POSIX). Windows cannot open a directory
    for fsync, and NTFS journals renames itself, so there it is a no-op."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


_WINDOWS = os.name == "nt"
#: Delays between rename attempts on Windows; ~3 s in all.
_RENAME_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8, 1.6)


def _rename(src: Path, dst: Path) -> None:
    """`src.rename(dst)`, retried on Windows while something holds a file open.

    OneDrive, antivirus and editors briefly open fresh files, and NTFS refuses
    the rename with a transient sharing violation. Elsewhere it raises at once.
    """
    for delay in (*_RENAME_RETRY_DELAYS, None):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if not _WINDOWS or delay is None:
                raise
            time.sleep(delay)


#: Errnos meaning the parent of `outdir` is read-only. ENOENT/ENOTDIR are
#: deliberately absent: they mean a wrong path, which must stay an error.
_UNWRITABLE_PARENT_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})


def _merge_staging_into(staging: Path, target: Path) -> None:
    """Move staged entries into `target`, replacing what is there.

    The fallback for a read-only parent, where `_atomic_dir_swap` cannot rename.
    Each top-level entry is replaced in one rename, but not the directory as a
    whole. `AGENT_DIR` goes **last**: everything query/rag/MCP read (manifest
    and build_id included) arrives in a single rename, so a concurrent reader
    sees the old index or the new one, at worst beside a newer `human/`.
    """
    entries = sorted(staging.iterdir(), key=lambda p: (p.name == AGENT_DIR, p.name))
    for entry in entries:
        dest = target / entry.name
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest, ignore_errors=True)
        elif dest.exists() or dest.is_symlink():
            try:
                dest.unlink()
            except OSError:
                pass
        _rename(entry, dest)
    _fsync_dir(target)
    shutil.rmtree(staging, ignore_errors=True)


def _swap_entries(staging: Path, target: Path) -> None:
    """Replace each entry of `target` that `staging` holds, `AGENT_DIR`
    second to last and the build id that vouches for it last.

    Every old entry is moved aside and kept until the last replacement has
    landed, so a failure anywhere puts all of them back: the old index stays
    whole, never a new manifest beside an old build id. What the previous
    build wrote and this one did not is then removed, as a directory swap
    would have, except the open cache (whose build id retires it) and dotfiles.
    """
    late = {AGENT_DIR: 1, LOCAL_FILE: 2}
    # Per attempt: a backup left behind by a failed rollback must not block the
    # next attempt's rename onto the same name (and is kept as a recovery copy).
    tag = f".old.{os.getpid()}.{_uuid_mod.uuid4().hex[:8]}"
    moved: list[tuple[Path, Path, Path | None]] = []  # (staged entry, dest, backup)
    try:
        for entry in sorted(staging.iterdir(), key=lambda p: (late.get(p.name, 0), p.name)):
            dest, old = target / entry.name, target / f".{entry.name}{tag}"
            if dest.exists() or dest.is_symlink():
                moved.append((entry, dest, old))
                _rename(dest, old)
            else:
                moved.append((entry, dest, None))
            _rename(entry, dest)
    except BaseException as swap_exc:
        for entry, dest, backup in reversed(moved):
            try:
                has_backup = backup is not None and (backup.exists() or backup.is_symlink())
                # Only move `dest` back to `entry` if we actually moved `dest` to `backup`
                # (or there was no old `dest`); otherwise `dest` is still the old index.
                if (backup is None or has_backup) and (dest.exists() or dest.is_symlink()):
                    _rename(dest, entry)  # the new entry, back to staging
                if backup is not None and has_backup:
                    _rename(backup, dest)
            except OSError as restore_exc:
                # Keep restoring the rest; the caller learns of each failure.
                swap_exc.add_note(f"rollback failed for {dest} (backup {backup}): {restore_exc}")
        raise
    kept = {entry.name for entry, _, _ in moved} | {"graph.sqlite"}
    for p in [*target.iterdir(), *(b for _, _, b in moved if b is not None)]:
        if p.name in kept or (p.name.startswith(".") and not p.name.endswith(tag)):
            continue
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            # Publication is complete; a stale file held open must not fail the build.
            with suppress(OSError):
                p.unlink(missing_ok=True)
    shutil.rmtree(staging, ignore_errors=True)


def _atomic_dir_swap(staging: Path, target: Path) -> None:
    """Replace `target` with `staging`: target -> backup, staging -> target, drop backup.

    A rename dance because os.replace cannot replace a non-empty directory on
    Windows. If the second rename fails the backup is restored.
    """
    for d in (staging, *(p for p in staging.rglob("*") if p.is_dir())):
        _fsync_dir(d)
    if not target.exists():
        _rename(staging, target)
        _fsync_dir(target.parent)
        return

    backup = target.parent / f".{target.name}.backup.{os.getpid()}"
    if backup.exists():  # a stale backup from a crashed build
        shutil.rmtree(backup, ignore_errors=True)
    try:
        _rename(target, backup)
    except PermissionError:
        if not _WINDOWS or not (target / "graph.sqlite").exists():
            raise
        # A running query holds the cache open, and Windows will not rename a
        # directory around an open file. Replace what is beside it instead.
        _swap_entries(staging, target)
        return
    try:
        _rename(staging, target)
    except OSError as swap_exc:
        try:
            _rename(backup, target)
        except OSError as restore_exc:
            # The previous index is neither at `target` nor restorable: say where it is.
            raise RuntimeError(
                f"failed to swap the new index into {target}, and failed to restore the "
                f"previous one: it is still at {backup} -- move it back by hand. "
                f"(swap: {swap_exc}; restore: {restore_exc})"
            ) from swap_exc
        raise
    _fsync_dir(target.parent)
    shutil.rmtree(backup, ignore_errors=True)


#: Machine-local build facts, at the index root (not under agent/ or human/).
#: Never shipped: the GitHub Action strips it from uploads and pushes, and the
#: index root's own `.gitignore` keeps it out of a committed `.r2g`.
LOCAL_FILE = "local.json"
_LOCAL_GITIGNORE = (
    f"# written by repo2graph: machine-local build facts, never commit them\n{LOCAL_FILE}\n"
    "graph.sqlite\n"
)
# This file as any release wrote it: 5.1.0 and earlier had no graph.sqlite.
LOCAL_GITIGNORES = (_LOCAL_GITIGNORE, _LOCAL_GITIGNORE.removesuffix("graph.sqlite\n"))


def write_local(g: Any, index_root: Path, auto_built: bool = False) -> None:
    """Write `local.json` (build id, machine marker, source root) and a `.gitignore` for it.

    `auto_built` marks an index nobody asked for by hand, which may be rebuilt unasked.
    """
    root = getattr(g, "root", None)
    build_id = getattr(g, "build_id", None)
    machine_marker = None
    if build_id:
        from .integrity import compute_machine_marker

        machine_marker = compute_machine_marker(str(build_id))
    local: dict[str, Any] = {
        "note": "machine-local; do not commit or ship",
        "build_id": build_id,
        "machine_marker": machine_marker,
        "source_root": (
            str(Path(root).resolve()) if root and not getattr(g, "source_remote", None) else None
        ),
        # Here, not in an artifact: a clock reading would break byte-identical rebuilds.
        "sources_read_after": getattr(g, "started_at", None),
    }
    if auto_built:
        local["auto_built"] = True
    index_root = Path(index_root)
    with atomic_write(index_root / LOCAL_FILE, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(local, indent=2) + "\n")
    ignore = index_root / ".gitignore"
    if (
        not ignore.exists()
        or ignore.read_text(encoding="utf8", errors="replace") in LOCAL_GITIGNORES
    ):
        with atomic_write(ignore, "w", encoding="utf8", newline="\n") as fh:
            fh.write(_LOCAL_GITIGNORE)


# Files written by commands other than dump_all (embed, github), plus a user's
# own .gitignore edits, carried across the staging swap.
_PRESERVE_ACROSS_BUILDS = (
    "agent/vectors.npy",
    "agent/vectors.meta.json",
    "agent/index.json",
    ".gitignore",
)


def _restrict_if_unredacted(g: Graph, staging_dir: Path) -> None:
    """`chmod 0600` the artifacts when this build was told not to redact.

    `warn-only`, `off` and `--include-secrets` write matched secrets through,
    so the index is as sensitive as the repository's secrets and must not be
    left at the umask's 0644. Applied in staging, so the mode is in place
    before the artifacts become reachable at `outdir`. The whole staging tree
    is walked rather than the manifest's `written` list, because `local.json`
    (source root, machine marker) is written after the manifest. Best-effort,
    and POSIX-only in effect: a second line behind redaction, never a substitute.
    """
    cfg = getattr(g, "config", None)
    if cfg is None:
        return
    unredacted = getattr(cfg, "include_secrets", False) or getattr(
        cfg, "secret_policy", "redact-match"
    ) in ("warn-only", "off")
    if not unredacted:
        return
    for p in staging_dir.rglob("*"):
        try:
            # Directories keep owner `x` so the owner can still traverse them.
            p.chmod(0o700 if p.is_dir() else 0o600)
        except OSError:
            # A refused mode change must not fail a build whose artifacts are written.
            pass


def _make_staging(outdir: Path) -> tuple[Path, bool]:
    """A staging directory for `outdir`, and whether it had to go inside it.

    A sibling makes the final swap atomic but needs a writable parent. A
    read-only container that mounts only `-o` writable cannot create one, so
    stage inside the target instead and give up whole-directory atomicity for
    per-entry replacement (`_merge_staging_into`).
    """
    suffix = f"staging.{os.getpid()}.{_uuid_mod.uuid4().hex[:8]}"
    staging_dir = outdir.parent / f".{outdir.name}.{suffix}"
    try:
        staging_dir.mkdir(parents=True, exist_ok=True)
        return staging_dir, False
    except OSError as exc:
        if exc.errno not in _UNWRITABLE_PARENT_ERRNOS:
            raise
    outdir.mkdir(parents=True, exist_ok=True)
    staging_dir = outdir / f".{suffix}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    return staging_dir, True


def _preserve_into(outdir: Path, staging_dir: Path) -> None:
    """Copy the files other commands wrote (embed, github) so they survive the swap."""
    if not outdir.is_dir():
        return
    for preserved in _PRESERVE_ACROSS_BUILDS:
        src = outdir / preserved
        if src.exists():
            dst = staging_dir / preserved
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


def _write_artifacts(
    g: Graph,
    chunks: Iterable[Record] | None,
    formats: set[str],
    viz_nodes: int | None,
    out: Callable[[str], list[Path]],
    short_sha: Callable[[], str | None],
) -> int:
    """Write every artifact except the manifest; returns the chunk count.

    `out(name)` records the artifact as written and returns its staging paths.
    """
    n_chunks = 0
    if "jsonl" in formats:
        write_jsonl(out("nodes.jsonl")[0], g.nodes.values())
        write_jsonl(out("edges.jsonl")[0], g.edges)
    if chunks is not None:
        # Written whenever chunks are built, regardless of --formats (see FILE_NOTES).
        chunk_list = list(chunks)
        n_chunks = write_jsonl(out("chunks.jsonl")[0], chunk_list)
        from .query import write_bm25

        write_bm25(chunk_list, out("bm25.jsonl")[0], out("bm25.meta.json")[0])
    if "graphml" in formats:
        write_graphml(g, out("graph.graphml")[0])
    if "cypher" in formats:
        write_cypher(g, out("graph.cypher")[0])
    sha = short_sha() or ""
    if "overview" in formats:
        # human/ gets the tables; agent/ keeps the terse prose that the
        # GraphRAG repo-map protocol (query.Index.overview) reads.
        human, agent = out("overview.md")
        write_overview_human(g, human, sha=sha)
        write_overview(g, agent)
    if "html" in formats:
        write_html(g, out("graph.html")[0], viz_nodes)
    with atomic_write(out("stats.json")[0], "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps({**dict(g.stats), **_stats_extra(g, sha)}, indent=2) + "\n")
    write_state(g, out("index.state.json")[0], n_chunks)
    write_parse_cache(g, out("parse.cache.json")[0])
    return n_chunks


def _checksums(staging_dir: Path, written: list[str]) -> dict[str, str]:
    """sha256 of each written artifact; one that cannot be read is left out."""
    checksums: dict[str, str] = {}
    for rel_path in written:
        p = staging_dir / rel_path
        if p.exists():
            try:
                checksums[rel_path] = artifact_checksum(p)
            except OSError:
                pass
    return checksums


_KNOWN_INDEX_ENTRIES = frozenset(
    {
        AGENT_DIR,
        HUMAN_DIR,
        "manifest.json",
        LOCAL_FILE,
        ".gitignore",
        "graph.sqlite",
        "index.json",
        ".r2glock",
    }
)


#: Written into `agent/` besides SECTIONS: the ANN sidecar, and the Action's pack.
_SECTION_EXTRAS = ("vectors.usearch", "pack.md", "pack.json")


def _is_own_index(target: Path) -> bool:
    """Whether `target` holds an index any release wrote, even one since damaged."""
    if (target / AGENT_DIR / "nodes.jsonl").is_file():
        return True
    for manifest in (target / AGENT_DIR / "manifest.json", target / "manifest.json"):
        with suppress(OSError), open(manifest, "rb") as fh:
            if b'"format": "repo2graph/' in fh.read(4096):
                return True
    return False


def check_no_foreign_files(target: Path, staging_dir: Path | None = None) -> None:
    """Refuse replacement when `target` contains non-index entries."""
    if not target.is_dir():
        return
    known = set(_KNOWN_INDEX_ENTRIES)
    if not _is_own_index(target):
        known -= {AGENT_DIR, HUMAN_DIR, "manifest.json", "index.json"}  # someone else's
    elif not (target / AGENT_DIR).is_dir():
        known.update(SECTIONS)  # the old flat layout: every artifact at the root
    entries = list(target.iterdir())
    for section in (target / AGENT_DIR, target / HUMAN_DIR):
        if AGENT_DIR in known and section.is_dir():
            entries += section.iterdir()
    for entry in entries:
        if staging_dir is not None and entry == staging_dir:
            continue
        name = entry.name
        # Our own leftovers (a crashed write, a lock), and what a file browser drops.
        files = {*SECTIONS, *_SECTION_EXTRAS} if entry.parent != target else known
        if entry.is_dir():
            ours = (entry.parent == target and name in known & {AGENT_DIR, HUMAN_DIR}) or (
                name.startswith(".") and (".staging." in name or ".old." in name)
            )
        else:
            ours = (
                name in files
                or name in (".DS_Store", "Thumbs.db")
                or name.startswith("graph.sqlite.tmp.")
                or name in ("graph.sqlite-journal", "graph.sqlite-wal", "graph.sqlite-shm")
                or (
                    name.startswith(".")
                    and (
                        name.endswith((".tmp", ".r2glock"))
                        or ".staging." in name
                        or ".old." in name
                    )
                )
            )
        if ours:
            continue
        raise ValueError(
            f"Output directory exists and contains non-repo2graph files: {target} ({entry.relative_to(target)}). "
            "Pick another -o; --force replaces the directory, deleting everything in it."
        )


def dump_all(
    g: Graph,
    chunks: Iterable[Record] | None,
    outdir: Path,
    formats: set[str],
    viz_nodes: int | None = MAX_NODES,
    *,
    auto_built: bool = False,
    force: bool = False,
) -> tuple[list[str], int]:
    """Write all requested index artifacts to the output directory.

    Artifacts are staged in a temporary directory and swapped into `outdir`
    only once every write has succeeded; on any failure the staging directory
    is removed and the previous build is left intact.

    Args:
        g: Graph instance containing nodes, edges, and build statistics.
        chunks: Optional iterable of code chunks to export.
        outdir: Output directory path.
        formats: Set of format strings to write ('jsonl', 'graphml', 'cypher', 'overview', 'html').
        viz_nodes: Maximum number of nodes to include in HTML visualization (None: all).
        auto_built: Whether the tool, not the user, asked for this index.
        force: Replace `outdir` even when it holds files that are not an index's.

    Returns:
        Tuple of (list of written artifact relative paths, count of chunks written).
    """
    from concurrent.futures import ThreadPoolExecutor

    outdir = Path(outdir).resolve()
    if outdir.exists() and not outdir.is_dir():
        raise ValueError(f"output path exists and is not a directory: {outdir}")

    if not getattr(g, "build_id", None):
        g.build_id = str(_uuid_mod.uuid4())

    staging_dir, in_target_staging = _make_staging(outdir)
    written: list[str] = []

    def out(name: str) -> list[Path]:
        written.extend(rels(name))
        return make_paths(staging_dir, name)

    # A dozen git processes, run while this one renders.
    pool = ThreadPoolExecutor(2)
    try:
        sha = pool.submit(_git_short_sha, g.root)
        revision = pool.submit(_source_revision, g)
        _preserve_into(outdir, staging_dir)
        n_chunks = _write_artifacts(g, chunks, formats, viz_nodes, out, sha.result)
        checksums = _checksums(staging_dir, written)  # before the manifest joins `written`
        write_manifest(
            g,
            out("manifest.json")[0],
            written,
            checksums=checksums,
            source_revision=revision.result(),
        )
        write_local(g, staging_dir, auto_built)
        _restrict_if_unredacted(g, staging_dir)
        if not force:
            check_no_foreign_files(outdir, staging_dir)
        if in_target_staging:
            _merge_staging_into(staging_dir, outdir)
        else:
            _atomic_dir_swap(staging_dir, outdir)
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    finally:
        pool.shutdown()

    _sweep_dead_staging(outdir)
    return written, n_chunks


def _sweep_dead_staging(outdir: Path) -> None:
    """Remove staging directories a killed build left beside or inside `outdir`.

    Only ones named by `_make_staging` whose pid is no longer running: a live
    pid (or a reused one) may be another build still writing.
    """
    from .integrity import _is_link_like
    from .lock import _is_pid_alive

    tail = r"\.staging\.(\d+)\.[0-9a-f]{8}"
    beside = re.compile(rf"\.{re.escape(outdir.name)}{tail}")
    for parent, pattern in ((outdir.parent, beside), (outdir, re.compile(tail))):
        try:
            entries = list(parent.iterdir())
        except OSError:
            continue
        for entry in entries:
            m = pattern.fullmatch(entry.name)
            if not m:
                continue
            pid = int(m.group(1))
            # No build has a pid past a C int: not ours to judge, and os.kill overflows.
            if pid >= 2**31 or pid == os.getpid() or _is_pid_alive(pid) or _is_link_like(entry):
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
