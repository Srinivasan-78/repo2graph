"""The streamed writers must produce exactly what the straightforward ones did."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import repo2graph.export as export
from repo2graph.export import (
    GRAPHML_NS,
    Y_NS,
    _cy,
    _flat,
    _xml_safe,
    artifact_checksum,
    atomic_write,
    dump_all,
    write_graphml,
)
from repo2graph.graph import Graph, build
from repo2graph.integrity import compute_file_checksum
from repo2graph.query import SUBTOKEN_RE, TOKEN_RE, tokenize

NASTY = "line1\nline2\r\n\ttab \"q\" 'a' & <x> \u2028 \ud800 \U0001fffe \ufffe \x00\x1f end"


def _reference_xml_safe(text: str) -> str:
    return "".join(
        c
        for c in text
        if c in "\t\n\r"
        or 0x20 <= ord(c) <= 0xD7FF
        or 0xE000 <= ord(c) <= 0xFFFD
        or (0x10000 <= ord(c) <= 0x10FFFF and (ord(c) & 0xFFFE) != 0xFFFE)
    )


def test_xml_safe_agrees_with_the_xml_char_rule_on_every_code_point():
    every = "".join(map(chr, range(0x110000)))
    assert _xml_safe(every) == _reference_xml_safe(every)


def _reference_graphml(g: Graph) -> bytes:
    """GraphML built as an element tree, the way the exporter used to."""
    keys: dict[tuple[str, str], str] = {}
    root = ET.Element("graphml", {"xmlns": GRAPHML_NS})
    for kind in ("node", "edge"):
        ET.SubElement(
            root, "key", {"id": f"d_{kind}graphics", "for": kind, "yfiles.type": f"{kind}graphics"}
        )

    def add_data(parent: ET.Element, scope: str, attrs: dict) -> None:
        for name, value in attrs.items():
            if (scope, name) not in keys:
                keys[(scope, name)] = f"d{len(keys)}"
                kind = {bool: "boolean", int: "long", float: "double"}.get(type(value), "string")
                ET.SubElement(
                    root,
                    "key",
                    {"id": keys[(scope, name)], "for": scope, "attr.name": name, "attr.type": kind},
                )
            data = ET.SubElement(parent, "data", {"key": keys[(scope, name)]})
            data.text = str(value).lower() if isinstance(value, bool) else _xml_safe(str(value))

    graph = ET.Element("graph", {"id": _xml_safe(str(g.name)), "edgedefault": "directed"})
    for nid, n in g.nodes.items():
        node = ET.SubElement(graph, "node", {"id": _xml_safe(nid)})
        add_data(node, "node", _flat(n))
        ET.SubElement(node, "data", {"key": "d_nodegraphics"})
    for e in g.edges:
        edge = ET.SubElement(
            graph, "edge", {"source": _xml_safe(e["src"]), "target": _xml_safe(e["dst"])}
        )
        add_data(edge, "edge", _flat({k: v for k, v in e.items() if k not in ("src", "dst")}))
        ET.SubElement(edge, "data", {"key": "d_edgegraphics"})
    root.append(graph)
    return ET.tostring(root)


def _nasty_graph() -> Graph:
    g = Graph(Path("."), 'odd & <name> "q"\n\ttab')
    g.add_node(
        "n\x0c1",
        type="file",
        path="a&b<c>.py",
        lines=3,
        ratio=0.5,
        flag=True,
        off=False,
        nothing=None,
        note=NASTY,
        empty="",
        blank="  ",
        listy=[1, "a", {"k": None}],
    )
    g.add_node('sym:"q"\n\t<&>', type="symbol", name="", path="a.py", qualname="")
    g.add_node("sym:é漢字😀", type="symbol", name="é漢字😀", path="a.py", qualname="é漢字😀")
    g.add_edge("n\x0c1", 'sym:"q"\n\t<&>', "DEFINES", confidence=0.25, evidence={"n": [1, 2]})
    g.add_edge("sym:é漢字😀", "n\x0c1", "CALLS", weird="\x00\x01ctl\x1f", empty="")
    return g


def test_graphml_carries_the_same_data_as_an_element_tree_export(tmp_path):
    g = _nasty_graph()
    out = tmp_path / "graph.graphml"
    write_graphml(g, out)

    written = ET.canonicalize(ET.tostring(_strip_graphics(ET.parse(out).getroot())))
    reference = ET.canonicalize(_reference_graphml(g))
    assert _strip_ws(written) == _strip_ws(reference)


def _strip_graphics(root: ET.Element) -> ET.Element:
    for data in root.iter(f"{{{GRAPHML_NS}}}data"):
        if data.get("key") in ("d_nodegraphics", "d_edgegraphics"):
            for child in list(data):
                data.remove(child)
            data.text = None
    return root


def _strip_ws(xml: str) -> str:
    """Drop the indentation between elements (text inside <data> is kept)."""
    root = ET.fromstring(xml)
    for el in root.iter():
        if len(el) and el.text is not None and not el.text.strip():
            el.text = None
        if el.tail is not None and not el.tail.strip():
            el.tail = None
    return ET.tostring(root, encoding="unicode")


def test_graphml_layout_is_stable(tmp_path):
    g = Graph(Path("."), "solo")
    g.add_node("only", type="file", path="only.py")
    out = tmp_path / "graph.graphml"
    write_graphml(g, out)
    text = out.read_bytes().decode("utf8")

    assert text.startswith(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        f'<graphml xmlns="{GRAPHML_NS}" xmlns:y="{Y_NS}">\n'
        '  <key id="d_nodegraphics" for="node" yfiles.type="nodegraphics" />\n'
        '  <key id="d_edgegraphics" for="edge" yfiles.type="edgegraphics" />\n'
        '  <key id="d0" for="node" attr.name="id" attr.type="string" />\n'
    )
    assert '      <data key="d0">only</data>\n' in text
    assert '          <y:Shape type="roundrectangle" />\n' in text
    assert text.endswith("    </node>\n  </graph>\n</graphml>\n")


def test_an_empty_graph_declares_no_yfiles_namespace(tmp_path):
    out = tmp_path / "graph.graphml"
    write_graphml(Graph(Path("."), "empty"), out)
    text = out.read_text(encoding="utf8")
    assert f'<graphml xmlns="{GRAPHML_NS}">\n' in text
    assert text.endswith('  <graph id="empty" edgedefault="directed" />\n</graphml>\n')


@pytest.mark.parametrize(
    "value", ["plain", NASTY.replace("\ud800", ""), "", True, False, 0, -3, 1.5, [1, "a"], {"k": 1}]
)
def test_cypher_value_encoding_matches_json(value):
    scalar = isinstance(value, str | int | float | bool)
    assert _cy(value) == json.dumps(value if scalar else json.dumps(value))


def test_tokenize_expands_each_token_as_before():
    text = "parseHTTPResponse parse_http_response __init__ x1 ab HTMLParser parseHTTPResponse"
    expected: list[str] = []
    for t in TOKEN_RE.findall(text):
        low = t.lower()
        expected.append(low)
        expected += [p.lower() for p in SUBTOKEN_RE.split(t) if len(p) > 2 and p.lower() != low]
    assert tokenize(text) == expected


def test_a_text_artifact_is_checksummed_while_it_is_written(tmp_path, monkeypatch):
    target = tmp_path / "a.jsonl"
    with atomic_write(target, "w", encoding="utf8", newline="\n") as fh:
        fh.write("héllo\nwörld\n" * 5000)
    expected = compute_file_checksum(target)

    monkeypatch.setattr(
        "repo2graph.integrity.compute_file_checksum",
        lambda _p: pytest.fail("re-read a file whose digest was recorded"),
    )
    assert artifact_checksum(target) == expected


def test_a_file_changed_after_writing_is_read_again(tmp_path):
    target = tmp_path / "a.txt"
    with atomic_write(target, "w", encoding="utf8", newline="\n") as fh:
        fh.write("first\n")
    target.write_text("tampered, and longer\n", encoding="utf8")
    assert artifact_checksum(target) == compute_file_checksum(target)


def test_manifest_checksums_match_the_files_on_disk(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text("def f(v):\n    return v\n", encoding="utf8")
    out = tmp_path / "out"
    g = build(src)
    dump_all(g, None, out, {"jsonl", "graphml", "cypher", "overview", "html"})

    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert len(manifest["checksums"]) >= 8
    for rel, digest in manifest["checksums"].items():
        assert digest == compute_file_checksum(out / rel), rel


def test_the_write_digest_table_stays_bounded(tmp_path):
    for i in range(export._WRITE_DIGESTS_MAX + 20):
        with atomic_write(tmp_path / f"f{i}.txt", "w", encoding="utf8") as fh:
            fh.write(str(i))
    assert len(export._WRITE_DIGESTS) <= export._WRITE_DIGESTS_MAX


@pytest.mark.parametrize(
    "value",
    [
        '"',
        "'",
        "\\",
        '\\"',
        "\\u0022",
        "\\\\u0027",
        '"}) DETACH DELETE n //',
        "a\nb\r\t\0",
        "\u2028é😀",
        "`",
    ],
)
def test_a_cypher_string_holds_exactly_its_value(value):
    """Read back by Cypher's own rules: a double-quoted string and its escapes."""
    text = _cy(value)
    escape = r'\\(?:[\\\'"bfnrt]|u[0-9a-f]{4})'
    assert re.fullmatch(rf'"(?:[^"\\\x00-\x1f]|{escape})*"', text)

    def decode(m):
        e = m.group(0)[1:]
        return (
            chr(int(e[1:], 16))
            if e[0] == "u"
            else dict(zip("bfnrt", "\b\f\n\r\t", strict=True)).get(e, e)
        )

    decoded = re.sub(escape, decode, text[1:-1])
    assert decoded.encode("utf-16", "surrogatepass").decode("utf-16") == value
