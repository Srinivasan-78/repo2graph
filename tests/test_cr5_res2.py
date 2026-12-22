"""Shorthand object members, Rust lifetimes under redaction, external crate paths."""

from pathlib import Path

import pytest

from repo2graph.graph import build
from repo2graph.parse import BuildConfig


def edges(root: Path, files: dict[str, str], **kw) -> set[tuple[str, str, str, float]]:
    """(type, caller, target, confidence) of every call edge."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {
        (e["type"], e["src"].removeprefix("sym:"), e["dst"].removeprefix("sym:"), e["confidence"])
        for e in build(root, **kw).edges
        if e["type"] in ("CALLS", "CALLS_EXTERNAL")
    }


WRAP = "export function wrap(x) { return x; }\n"
USE = "export function use() { return helpers.wrap(2); }\n"


@pytest.mark.parametrize(
    "helpers, imp",
    [
        ("export const helpers = { wrap };", 'import { helpers } from "./helpers";'),
        (
            "export const helpers = { other: f(1, 2), wrap: wrap };",
            'import { helpers } from "./helpers";',
        ),
        ("export default { wrap };", 'import helpers from "./helpers";'),
        ("const api = { wrap };\nexport default api;", 'import helpers from "./helpers";'),
        ("module.exports = { wrap };", 'const helpers = require("./helpers");'),
    ],
)
def test_object_member_binds_the_listed_function(tmp_path, helpers, imp):
    got = edges(
        tmp_path,
        {
            "wrap.js": WRAP,
            "helpers.js": f'import {{ wrap }} from "./wrap";\n{helpers}\n',
            "service.js": f"{imp}\n{USE}",
        },
    )
    assert ("CALLS", "service.js::use", "wrap.js::wrap", 1.0) in got


def test_local_object_member(tmp_path):
    got = edges(
        tmp_path,
        {
            "wrap.js": WRAP,
            "service.js": f'import {{ wrap }} from "./wrap";\nconst helpers = {{ wrap }};\n{USE}',
        },
    )
    assert ("CALLS", "service.js::use", "wrap.js::wrap", 1.0) in got


def test_unknown_receiver_is_not_certainly_external(tmp_path):
    got = edges(tmp_path, {"wrap.js": WRAP, "service.js": f"const helpers = make();\n{USE}"})
    assert ("CALLS_EXTERNAL", "service.js::use", "external:wrap", 0.5) in got
    assert not [e for e in got if e[0] == "CALLS" and e[2] == "wrap.js::wrap"]


LIFETIMES = """pub struct Lexer<'a> { s: &'a str }
pub struct Other;
impl<'a> Lexer<'a> {
    pub fn lex_next(x: &'a str) -> &'static str { "" }
}
impl Other {
    pub fn lex_next(x: u8) {}
}
pub fn run(x: &str) {
    let c = ('a', '\\n', '\\'', '_', b'"');
    Lexer::<'_>::lex_next(x);
}
"""


def test_rust_lifetimes_are_no_literals(tmp_path):
    on = edges(tmp_path, {"lib.rs": LIFETIMES})
    assert on == edges(tmp_path, {}, config=BuildConfig(secret_policy="off"))
    assert ("CALLS", "lib.rs::run", "lib.rs::Lexer.lex_next", 1.0) in on


@pytest.mark.parametrize(
    "decl, call",
    [
        ("pub type HashMap<K, V> = std::collections::HashMap<K, V>;", "fnv::HashMap::default()"),
        ("pub type HashMap<K, V> = fnv::FnvHashMap<K, V>;", "HashMap::default()"),
        ("use fnv::FnvHashMap;\npub type Map = FnvHashMap<u8, u8>;", "Map::default()"),
        ("pub struct HashMap;", "fnv::HashMap::default()"),
    ],
)
def test_rust_external_type_path_binds_no_repo_method(tmp_path, decl, call):
    got = edges(
        tmp_path,
        {
            "src/lib.rs": f"{decl}\npub struct GlobSet;\nimpl Default for GlobSet {{\n"
            "    fn default() -> GlobSet { GlobSet }\n}\n"
            f"pub fn make() {{ let a = {call}; }}\n"
        },
    )
    assert not [e for e in got if e[0] == "CALLS"]
