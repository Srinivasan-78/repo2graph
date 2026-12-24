"""Extraction and import-resolution gaps in Rust, Go, TS/JS and Python."""

from pathlib import Path

from repo2graph.graph import build
from repo2graph.parse import parse_source

CARGO = '[package]\nname = "c"\n'


def _build(tmp_path: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    return build(tmp_path)


def _imports(g) -> set[tuple[str, str]]:
    return {
        (e["src"].removeprefix("file:"), e["dst"].removeprefix("file:"))
        for e in g.edges
        if e["type"] == "IMPORTS"
    }


def _symbols(g) -> dict[str, str]:
    return {n["qualname"]: n["kind"] for n in g.nodes.values() if n["type"] == "symbol"}


def test_rust_self_and_super_resolve_from_the_module_not_the_folder(tmp_path):
    g = _build(
        tmp_path,
        {
            "Cargo.toml": CARGO,
            "src/lib.rs": "mod geo; mod net;\n",
            "src/geo/mod.rs": "mod shapes; mod other;\n",
            "src/geo/shapes.rs": "use super::other::Thing;\n",
            "src/geo/other.rs": "pub struct Thing;\n",
            "src/net.rs": "mod tcp;\nuse self::tcp::Conn;\npub fn helper() {}\n",
            # The inline module's `super` is this file, not `net.rs`.
            "src/net/tcp.rs": "pub struct Conn;\nuse super::helper;\n"
            "mod tests {\n    use super::*;\n}\n",
        },
    )
    assert _imports(g) == {
        ("src/geo/shapes.rs", "src/geo/other.rs"),
        ("src/net.rs", "src/net/tcp.rs"),
        ("src/net/tcp.rs", "src/net.rs"),
    }


def test_rust_grouped_use_imports_every_item(tmp_path):
    long_group = "".join(f"    ext{i}::Thing,\n" for i in range(30))
    g = _build(
        tmp_path,
        {
            "Cargo.toml": CARGO,
            "src/lib.rs": "pub mod util; pub mod geo;\n",
            "src/geo/mod.rs": "pub mod shapes;\n",
            "src/geo/shapes.rs": "pub struct Circle;\n",
            "src/util.rs": "pub fn a() {}\n",
            "src/a.rs": "use crate::geo::{shapes::Circle};\n",
            "src/b.rs": f"use crate::{{\n{long_group}    util, // note\n    geo,\n}};\n",
            "src/d.rs": "use {crate::util::a, crate::geo::{self, shapes::{Circle as C}}};\n",
            "src/e.rs": "use c::{util, geo::shapes};\n",
        },
    )
    got = {(s, d) for s, d in _imports(g) if not d.startswith("module:")}
    assert got >= {
        ("src/a.rs", "src/geo/shapes.rs"),
        ("src/b.rs", "src/util.rs"),
        ("src/b.rs", "src/geo/mod.rs"),
        ("src/d.rs", "src/util.rs"),
        ("src/d.rs", "src/geo/mod.rs"),
        ("src/d.rs", "src/geo/shapes.rs"),
        ("src/e.rs", "src/util.rs"),
        ("src/e.rs", "src/geo/shapes.rs"),
    }


def test_go_type_alias_is_a_symbol(tmp_path):
    g = _build(tmp_path, {"a.go": "package m\n\ntype ID = string\n"})
    assert _symbols(g) == {"ID": "type"}


def test_ts_namespace_and_abstract_method_are_symbols(tmp_path):
    g = _build(
        tmp_path,
        {
            "a.ts": "export namespace NS {\n  export function inner() {}\n"
            "  export function outer() { inner() }\n}\n"
            "export abstract class Base { abstract run(): void; }\n"
        },
    )
    symbols = _symbols(g)
    assert symbols["NS"] == "namespace"
    assert symbols["NS.inner"] == "function"
    assert symbols["Base.run"] == "method"
    # A namespace member is still callable bare from inside the namespace.
    assert ("sym:a.ts::NS.outer", "sym:a.ts::NS.inner") in {
        (e["src"], e["dst"]) for e in g.edges if e["type"] == "CALLS"
    }


def test_js_object_literal_function_properties_are_symbols(tmp_path):
    g = _build(
        tmp_path,
        {
            "a.js": "export const api = { get: () => 1, post() {} };\n"
            "module.exports = { bar: function () {}, baz: () => {} };\n"
            "run({ onDone: () => {} });\n"
        },
    )
    assert set(_symbols(g)) == {"get", "post", "bar", "baz"}


def test_js_class_expressions_are_symbols(tmp_path):
    g = _build(
        tmp_path,
        {"a.js": "module.exports = class Foo { m() {} };\nconst A = class { z() {} };\n"},
    )
    assert _symbols(g) == {"Foo": "class", "Foo.m": "method", "A": "class", "A.z": "method"}


def test_python_class_keywords_are_not_bases():
    # Bases are not exported on graph nodes, so this one reads the parser.
    source = b"class G(Base[T], metaclass=M): pass\nclass H(object, flag=True): pass\n"
    bases = {s.name: s.bases for s in parse_source(source, "python").symbols}
    assert bases == {"G": ["Base[T]"], "H": ["object"]}
