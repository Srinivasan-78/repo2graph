"""The native exporters must produce the Python writers' bytes, or decline."""

from __future__ import annotations

import io
import json
import random
import struct
from collections import Counter, OrderedDict
from collections.abc import Callable
from enum import IntEnum
from pathlib import Path
from typing import Any

import pytest

import repo2graph._native as native
import repo2graph.export as export
from repo2graph._native import get_rust_core
from repo2graph.chunks import iter_chunks
from repo2graph.graph import Graph, build
from repo2graph.query import write_bm25
from repo2graph.security import escape_hidden_unicode

needs_native = pytest.mark.skipif(
    not hasattr(get_rust_core(), "jsonl_lines"), reason="native _rust extension not built"
)

NASTY_CHARS = (
    "ab Z09_`'\"\\/<>&\t\n\r\x00\x01\x08\x0b\x0c\x1f\x7f\x80\x85\xa0é漢"
    "\u061c\u0619\u0700\u200a\u200b\u200f\u2010\u2028\u2029\u202a\u202e\u202f\u205f\u2060\u2064"
    "\u2065\u2066\u2069\u206a\ud7ff\ue000\ufdd0\ufeff\ufffd\ufffe\uffff"
    "😀\U0001fffd\U0001fffe\U0001ffff\U0002f000\U0010fffe\U0010ffff"
)


class Level(IntEnum):
    HIGH = 3


class Text(str):
    pass


def _floats(rng: random.Random, n: int) -> list[float]:
    raw = [struct.unpack("<d", rng.randbytes(8))[0] for _ in range(n)]
    return [
        *raw,
        *(round(rng.uniform(0, 1), 3) for _ in range(n)),
        *(rng.uniform(-1e17, 1e17) for _ in range(n)),
        *(0.0, -0.0, 1.0, 1e15, 1e16, 1e17, 1e-4, 1e-5, 5e-324, 1.7976931348623157e308),
        *(float("inf"), float("-inf"), float("nan")),
    ]


def _value(rng: random.Random, floats: list[float], depth: int = 0) -> Any:
    kind = rng.randrange(8 if depth < 3 else 5)
    if kind == 0:
        return rng.choice([None, True, False])
    if kind == 1:
        return rng.choice([0, -1, 7, 2**63 - 1, -(2**63), 2**63, 10**30, -(10**30)])
    if kind == 2:
        return rng.choice(floats)
    if kind in (3, 4):
        return "".join(rng.choices(NASTY_CHARS, k=rng.randrange(12)))
    if kind == 5:
        return [_value(rng, floats, depth + 1) for _ in range(rng.randrange(4))]
    if kind == 6:
        return tuple(_value(rng, floats, depth + 1) for _ in range(rng.randrange(3)))
    return {f"k{i}{rng.choice(NASTY_CHARS)}": _value(rng, floats, depth + 1) for i in range(2)}


def _graph(seed: int = 5, nodes: int = 300) -> Graph:
    rng = random.Random(seed)
    floats = _floats(rng, 50)
    g = Graph(Path("."), 'odd & <name> "q"\n\ttab')
    ids = [f"n{i}" + "".join(rng.choices(NASTY_CHARS, k=3)) for i in range(nodes)]
    for nid in ids:
        attrs = {
            f"a{rng.randrange(30)}{rng.choice(NASTY_CHARS)}": _value(rng, floats) for _ in range(6)
        }
        label = "".join(rng.choices(NASTY_CHARS, k=rng.randrange(4)))
        g.add_node(nid, type=rng.choice(["file", "symbol", "Odd_kind"]), name=label, **attrs)
    for _ in range(nodes * 2):
        src, dst = rng.choice(ids), rng.choice(ids)
        g.add_edge(src, dst, rng.choice(["CALLS", "DEFINES"]), odd=_value(rng, floats))
    g.edges.append({"src": ids[0], "dst": ids[1], "type": "BARE"})
    return g


def _with_python(
    monkeypatch: pytest.MonkeyPatch, write: Callable[[Path], object], path: Path
) -> bytes:
    with monkeypatch.context() as m:
        m.setenv("REPO2GRAPH_NO_RUST", "1")
        write(path)
    return path.read_bytes()


def _line(row: Any) -> str:
    text = json.dumps(row, ensure_ascii=False, default=str)
    return (
        escape_hidden_unicode(text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")) + "\n"
    )


def _jsonl(rows: Any, render: Callable[[Any], str] = _line) -> tuple[int | None, bytes]:
    raw = io.BytesIO()
    fh = io.TextIOWrapper(raw, encoding="utf8", errors="surrogateescape", newline="\n")
    n = native.write_jsonl_rows(fh, rows, render)
    fh.flush()
    return n, raw.getvalue()


def _no_python(row: Any) -> str:
    raise AssertionError(f"left to Python: {row!r}")


def _graphml_native(g: Graph) -> bytes | None:
    """What export.write_graphml writes, from the native renderer's two parts."""
    degree = Counter(e["src"] for e in g.edges) + Counter(e["dst"] for e in g.edges)
    labels = {nid: export.node_label(n) for nid, n in g.nodes.items()}
    sizes = {nid: export._node_size(labels[nid], degree[nid]) for nid in g.nodes}
    pos = export._layout(g, sizes)
    parts = native.graphml(
        g.nodes, g.edges, labels, sizes, pos, export.NODE_COLORS, export.OTHER_COLOR
    )
    if parts is None:
        return None
    name = export._xml_attr(export._xml_safe(str(g.name)))
    head = (
        "<?xml version='1.0' encoding='utf-8'?>\n"
        f'<graphml xmlns="{export.GRAPHML_NS}" xmlns:y="{export.Y_NS}">\n'
    )
    opening = f'  <graph id="{name}" edgedefault="directed">\n'
    return b"".join(
        [head.encode(), parts[0], opening.encode(), parts[1], b"  </graph>\n</graphml>\n"]
    )


# --- always run: the fallback contract --------------------------------------


def test_every_renderer_declines_when_native_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
    rows = iter([{"a": 1}])
    assert native.write_jsonl_rows(io.StringIO(), rows, _line) is None
    assert next(rows) == {"a": 1}, "declining must leave the rows for the caller"
    assert native.cypher({}, []) is None
    assert native.graphml({}, [], {}, {}, {}, {}, "#fff") is None
    assert native.bm25([]) is None


def test_a_generator_that_reuses_one_row_is_left_to_the_caller(tmp_path: Path) -> None:
    """A generator may yield the same dict twice with different values: the
    writer must render each row before asking for the next."""

    def rows() -> Any:
        row = {"n": 1}
        yield row
        row["n"] = 2
        yield row

    assert native.write_jsonl_rows(io.StringIO(), rows(), _line) is None
    p = tmp_path / "r.jsonl"
    assert export.write_jsonl(p, rows()) == 2
    assert p.read_text(encoding="utf8") == '{"n": 1}\n{"n": 2}\n'


def test_a_sized_lazy_iterable_that_reuses_one_row_is_left_to_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sized iterable can still be lazy and mutate a single yielded dict."""
    monkeypatch.setattr(
        native,
        "get_rust_core",
        lambda: type("FakeCore", (), {"jsonl_lines": staticmethod(lambda batch: b"bad\n")})(),
    )

    class SizedLazyRows:
        def __len__(self) -> int:
            return 2

        def __iter__(self) -> Any:
            row = {"n": 1}
            yield row
            row["n"] = 2
            yield row

    rows = SizedLazyRows()
    assert native.write_jsonl_rows(io.StringIO(), rows, _line) is None
    p = tmp_path / "r.jsonl"
    assert export.write_jsonl(p, rows) == 2
    assert p.read_text(encoding="utf8") == '{"n": 1}\n{"n": 2}\n'


def test_a_list_subclass_with_lazy_iteration_is_left_to_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list subclass can override __iter__ lazily, so exact type is required."""
    monkeypatch.setattr(
        native,
        "get_rust_core",
        lambda: type("FakeCore", (), {"jsonl_lines": staticmethod(lambda batch: b"bad\n")})(),
    )

    class LazyList(list[dict[str, int]]):
        def __iter__(self) -> Any:
            row = {"n": 1}
            yield row
            row["n"] = 2
            yield row

    rows = LazyList([{"n": 0}, {"n": 0}])
    assert native.write_jsonl_rows(io.StringIO(), rows, _line) is None
    p = tmp_path / "r.jsonl"
    assert export.write_jsonl(p, rows) == 2
    assert p.read_text(encoding="utf8") == '{"n": 1}\n{"n": 2}\n'


def test_an_extension_older_than_this_module_is_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native, "get_rust_core", lambda: object())
    assert native.write_jsonl_rows(io.StringIO(), [], _line) is None
    assert native.cypher({}, []) is None
    assert native.graphml({}, [], {}, {}, {}, {}, "#fff") is None
    assert native.bm25([]) is None


# --- differential ------------------------------------------------------------


@needs_native
def test_jsonl_matches_json_dumps_on_odd_values() -> None:
    rng = random.Random(11)
    floats = _floats(rng, 2000)
    rows = [{"v": _value(rng, floats), "w": _value(rng, floats)} for _ in range(5000)]
    rows += [{"f": f} for f in floats]
    rows += [{}, {"": ""}, {c: c for c in NASTY_CHARS}, {"long": NASTY_CHARS * 5000}]
    # `_no_python`: every one of these is within what the native side renders.
    assert _jsonl(rows, _no_python) == (len(rows), "".join(map(_line, rows)).encode())


@needs_native
def test_jsonl_escapes_exactly_what_the_writer_does_on_every_code_point() -> None:
    every = [chr(c) for c in range(0x110000) if not 0xD800 <= c <= 0xDFFF]
    rows = ["".join(every[i : i + 4096]) for i in range(0, len(every), 4096)]
    assert _jsonl(rows, _no_python)[1] == "".join(map(_line, rows)).encode()


@needs_native
@pytest.mark.parametrize(
    "odd",
    [
        {"v": Level.HIGH},
        {"v": Text("x")},
        {"v": OrderedDict(b=1, a=2)},
        {"v": {1}},
        {"v": Path("p")},
        {1: "int key", None: "none key", 1.5: 0, False: 1},
        {"bytes\udcff": "surrogate\udc80"},
    ],
)
def test_rows_left_to_the_fallback_keep_their_place(odd: dict[Any, Any]) -> None:
    rows = [{"i": i} for i in range(700)]
    rows[600] = odd
    want = "".join(map(_line, rows)).encode("utf8", "surrogateescape")
    assert _jsonl(rows) == (700, want)


@needs_native
def test_a_lone_high_surrogate_fails_the_same_way_in_both() -> None:
    with pytest.raises(UnicodeEncodeError):
        _jsonl([{"a": "\ud800"}])


@needs_native
def test_a_cyclic_row_raises_rather_than_overflowing_the_stack() -> None:
    row: dict[str, Any] = {}
    row["self"] = row
    with pytest.raises((ValueError, RecursionError)):
        _jsonl([row])


@needs_native
def test_jsonl_follows_text_already_written_to_the_handle() -> None:
    raw = io.BytesIO()
    fh = io.TextIOWrapper(raw, encoding="utf8", newline="\n")
    fh.write("first\n")
    native.write_jsonl_rows(fh, [1], _no_python)
    fh.write("last\n")
    fh.flush()
    assert raw.getvalue() == b"first\n1\nlast\n"


@needs_native
@pytest.mark.parametrize("seed", range(5))
def test_cypher_matches_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    g = _graph(seed)
    want = _with_python(monkeypatch, lambda p: export.write_cypher(g, p), tmp_path / "c")
    assert native.cypher(g.nodes, g.edges) == want


@needs_native
@pytest.mark.parametrize("seed", range(5))
def test_graphml_matches_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    g = _graph(seed)
    want = _with_python(monkeypatch, lambda p: export.write_graphml(g, p), tmp_path / "g")
    assert _graphml_native(g) == want


@needs_native
def test_graphml_rounds_coordinates_as_format_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Halves included: `.2f` is exact-value, ties-to-even, and keeps -0.00."""
    rng = random.Random(3)
    xs = [k / 8 for k in range(-400, 400)] + [k / 200 for k in range(-400, 400)]
    xs += [rng.uniform(-1e5, 1e5) for _ in range(2000)] + [-0.0, -0.001, 1e15, 1e22, 0.005, 1.005]
    g = Graph(Path("."), "g")
    for i, _ in enumerate(xs):
        g.add_node(f"n{i}", type="file")
    pos = {f"n{i}": (x, -x) for i, x in enumerate(xs)}
    monkeypatch.setattr(export, "_layout", lambda g, sizes: pos)
    monkeypatch.setattr(export, "_node_size", lambda label, degree: (0.0, 0.125))
    want = _with_python(monkeypatch, lambda p: export.write_graphml(g, p), tmp_path / "g")
    assert _graphml_native(g) == want


@needs_native
@pytest.mark.parametrize(
    "attrs",
    [
        {"odd": Level.HIGH},
        {"odd": Text("x")},
        {"odd": {1, 2}},
        {"odd": "\ud800"},
        {"odd": [{1: 2}]},
        {"key\ud800": "x"},
    ],
)
def test_values_outside_the_contract_are_declined(attrs: dict[str, Any]) -> None:
    g = Graph(Path("."), "g")
    g.add_node("n", type="file", **attrs)
    assert native.cypher(g.nodes, g.edges) is None
    sized = {"n": (1.0, 1.0)}
    assert native.graphml(g.nodes, g.edges, {"n": "n"}, sized, sized, {}, "#fff") is None


@needs_native
@pytest.mark.parametrize("label", ["", "a b", "1a", "é", "x`y"])
def test_a_label_cypher_rejects_still_reaches_the_error(tmp_path: Path, label: str) -> None:
    g = Graph(Path("."), "g")
    g.add_node("n", type="file")
    g.edges.append({"src": "n", "dst": "n", "type": label})
    assert native.cypher(g.nodes, g.edges) is None
    with pytest.raises(ValueError, match="not a valid Cypher label"):
        export.write_cypher(g, tmp_path / "c")


@needs_native
def test_an_empty_graph_renders_no_body() -> None:
    parts = native.graphml({}, [], {}, {}, {}, {}, "#fff")
    assert parts is not None and parts[1] == b""
    assert native.cypher({}, []) == (
        b"CREATE CONSTRAINT r2g_id IF NOT EXISTS FOR (n:R2G) REQUIRE n.id IS UNIQUE;\n"
    )
    assert native.bm25([]) == ([], b"")
    assert _jsonl([]) == (0, b"")


@needs_native
def test_bm25_matches_the_writer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    words = [
        "getUserById",
        "snake_case_fn",
        "__init__",
        "T",
        "x",
        "HTMLParser2Go",
        "a1B2",
        "é",
        "_",
    ]
    rng = random.Random(1)
    chunks: list[dict[str, Any]] = [
        {
            "id": f"c{i}",
            "text": rng.choice([" ", "\n", ".", "\u2028"]).join(rng.choices(words, k=40)),
            "qualname": ".".join(rng.choices(words, k=2)),
            "name": rng.choice(words),
        }
        for i in range(300)
    ]
    chunks += [
        {"id": "none", "text": None, "qualname": None, "name": None},
        {"id": "missing"},
        {"id": "surrogate", "text": "before\udcffafter", "name": "\ud800"},
        {"id": "huge", "text": "camelCase_" * 50_000 + " tail"},
    ]
    meta = tmp_path / "m"
    want = _with_python(monkeypatch, lambda p: write_bm25(chunks, p, meta), tmp_path / "b")
    got = native.bm25(chunks)
    assert got is not None
    assert got == (json.loads(meta.read_text("utf8"))["lengths"], want)
    assert native.bm25([{"id": "n", "text": 5}]) is None
    assert native.bm25([["not a dict"]]) is None  # type: ignore[list-item]


@needs_native
def test_a_build_writes_the_same_artifacts_either_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text(
        'GREETING = "caf\u00e9 \u200b \u2028 \U0001f600"\n\n\ndef alpha(x):\n    return beta(x)\n',
        encoding="utf8",
    )
    (repo / "b.py").write_bytes(
        b"from a import alpha\r\n\r\n\r\ndef beta(x):\r\n    return alpha(x)\r\n"
    )
    g = build(repo, jobs=1)
    formats = {"jsonl", "graphml", "cypher"}
    export.dump_all(g, iter_chunks(g), tmp_path / "native", formats)
    with monkeypatch.context() as m:
        m.setenv("REPO2GRAPH_NO_RUST", "1")
        export.dump_all(g, iter_chunks(g), tmp_path / "pure", formats)
    for name in ("nodes.jsonl", "edges.jsonl", "chunks.jsonl", "bm25.jsonl", "bm25.meta.json",
                 "graph.cypher", "graph.graphml"):  # fmt: skip
        pure = export.path(tmp_path / "pure", name).read_bytes()
        assert pure and export.path(tmp_path / "native", name).read_bytes() == pure, name
    sums = [
        json.loads(export.path(tmp_path / d, "manifest.json").read_text("utf8"))["checksums"]
        for d in ("native", "pure")
    ]
    assert sums[0] == sums[1]
