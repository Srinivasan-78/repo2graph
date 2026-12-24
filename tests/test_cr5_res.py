"""Receiver-aware call resolution: no confidence-1.0 edge on a name alone."""

from pathlib import Path

from repo2graph.graph import build


def calls(root: Path, files: dict[str, str]) -> dict[tuple[str, str], float]:
    """(caller, target) -> confidence of every CALLS edge."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    g = build(root)
    return {
        (e["src"].split("::", 1)[1], e["dst"][4:]): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }


def sure(edges: dict[tuple[str, str], float], caller: str) -> set[str]:
    return {dst for (src, dst), conf in edges.items() if src == caller and conf == 1.0}


def test_js_member_call_never_names_another_files_free_function(tmp_path):
    edges = calls(
        tmp_path,
        {
            "helpers.js": "function send(x) {}\nfunction parse(x) {}\nmodule.exports = {send, parse};\n",
            "users.js": "var users = {\n  get: function (a) {},\n};\n",
            "use.js": "function use(s, thing) {\n  this.send(s);\n  thing.parse('x');\n  this.get('env');\n}\n",
        },
    )
    assert not edges


def test_js_module_receiver_still_reaches_the_free_function(tmp_path):
    edges = calls(
        tmp_path,
        {
            "utils.js": "function f() {}\nexports.g = function () {};\nmodule.exports.f = f;\n",
            "use.js": "const utils = require('./utils');\nfunction use() {\n  utils.f();\n  utils.g();\n}\n",
        },
    )
    assert sure(edges, "use") == {"utils.js::f", "utils.js::exports.g"}


def test_rust_path_and_self_calls_stay_on_their_type(tmp_path):
    edges = calls(
        tmp_path,
        {
            "src/big.rs": (
                "pub struct Big;\nimpl Big {\n    pub fn default() -> Big { Big }\n"
                "    pub fn from(x: u8) -> Big { Big }\n    pub fn len(&self) -> usize { 0 }\n}\n"
            ),
            "src/lib.rs": (
                "mod big;\nuse serde_bytes::ByteBuf;\ntrait Hi { fn hi(&self) -> usize; }\n"
                "impl Hi for [u32] {\n    fn hi(&self) -> usize { self.len() }\n}\n"
                "fn make() {\n    let a = Vec::<u8>::default();\n    let b = ByteBuf::from(a);\n}\n"
            ),
        },
    )
    assert not edges


def test_rust_self_call_through_a_reference_impl_is_kept(tmp_path):
    edges = calls(
        tmp_path,
        {
            "src/lib.rs": (
                "struct V;\nimpl V {\n    fn bad(&self) {}\n}\ntrait T { fn go(&self); }\n"
                "impl<'a> T for &'a V {\n    fn go(&self) { self.bad() }\n}\n"
            ),
        },
    )
    assert any(dst == "src/lib.rs::V.bad" for _, dst in edges)


def test_modules_and_traits_are_never_called(tmp_path):
    edges = calls(
        tmp_path,
        {
            "src/parse.rs": "pub fn other() {}\n",
            "src/lib.rs": (
                "mod parse;\ntrait Float {}\nenum N { Int(u8) }\n"
                "fn go(buf: Buf) {\n    buf.parse();\n    let x = N::Float(1);\n}\n"
            ),
        },
    )
    assert not edges


def test_java_library_receivers_are_not_certain(tmp_path):
    edges = calls(
        tmp_path,
        {
            "p/select/Collector.java": (
                "package p.select;\npublic class Collector {\n"
                "  public static void collect(Object o) {}\n}\n"
            ),
            "p/Element.java": (
                "package p;\npublic class Element {\n"
                "  public java.util.Iterator<Element> iterator() { return null; }\n}\n"
            ),
            "p/Nodes.java": (
                "package p;\nimport p.select.Collector;\nimport java.util.ArrayList;\n"
                "public class Nodes extends ArrayList<Element> {\n"
                "  void chain() { this.stream().map(x -> x).collect(null); }\n"
                "  void own() { this.iterator(); }\n}\n"
            ),
        },
    )
    assert not sure(edges, "Nodes.chain")
    assert not sure(edges, "Nodes.own")


def test_cpp_new_is_a_call_of_the_class(tmp_path):
    edges = calls(
        tmp_path,
        {
            "a.cpp": (
                "class Foo {\npublic:\n  Foo(int x) {}\n};\n"
                "void go() {\n  Foo* f = new Foo(1);\n  int* n = new int[3];\n}\n"
            ),
        },
    )
    assert edges == {("go", "a.cpp::Foo"): 1.0}
