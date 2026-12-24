"""Review round 3, extraction: Swift, Rust, C/C++, Scala, Go/TS signatures."""

from pathlib import Path

from repo2graph.graph import build


def graph(tmp_path: Path, files: dict[str, str]):
    for name, src in files.items():
        (tmp_path / name).write_text(src, encoding="utf8")
    g = build(tmp_path)
    symbols = {nid[4:]: n["kind"] for nid, n in g.nodes.items() if n["type"] == "symbol"}
    calls = {
        (e["src"].split("::")[-1], e["dst"].removeprefix("sym:")): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }
    return symbols, calls


def test_swift_extension_is_no_class_and_no_call_target(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "E.swift": "extension String {\n  var trimmed: String { self }\n}\n",
            "m.swift": "func t(n: Int) -> String { return String(n) }\n",
            "S.swift": (
                "extension Store {\n  func extra() {}\n}\n"
                "struct Store {\n  func own() {}\n}\n"
                "extension Store: Equatable {}\n"
                "func use() { let s = Store(); s.extra() }\n"
            ),
        },
    )
    assert symbols["E.swift::String@L1"] == "extension"
    # The plain id is the struct's; its extensions declare no type of their own.
    assert symbols["S.swift::Store"] == "class"  # the grammar's kind for a Swift struct
    assert [v for k, v in symbols.items() if k.startswith("S.swift::Store@")] == ["extension"] * 2
    assert not [c for c in calls if c[0] == "t"]
    assert calls[("use", "S.swift::Store")] == 1.0
    assert ("use", "S.swift::Store.extra") in calls


def test_rust_generic_impl_is_named_by_its_type(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "w.rs": (
                "pub struct W<T>(T);\nimpl<'a, T> W<T> {\n    pub fn new() {}\n}\n"
                "pub struct V;\nimpl V {\n    pub fn new() {}\n}\n"
            ),
            "m.rs": "use crate::w::W;\nfn run() { W::new(); }\n",
            "v.rs": (
                "trait Tr { fn t(); }\nimpl<T> Tr for Vec<T> { fn t() {} }\n"
                "struct Q;\nimpl Q { fn with_capacity() {} }\n"
                "fn std_call() { Vec::with_capacity(1); }\n"
            ),
        },
    )
    assert symbols["w.rs::W.new"] == "method"
    assert calls[("run", "w.rs::W.new")] == 1.0
    assert not [c for c in calls if c[0] == "std_call"]


def test_rust_macros_type_aliases_and_unions(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "a.rs": (
                "pub type Res = Result<(), ()>;\npub union U { a: u32 }\n"
                "macro_rules! log_it { () => {} }\n"
                "pub fn run() { log_it!(); }\n"
                "pub fn not_a_macro() { log_it(); }\n"
            ),
            "b.rs": "fn other() { log_it!(); }\n",
        },
    )
    assert symbols["a.rs::Res"] == "type"
    assert symbols["a.rs::U"] == "struct"
    assert symbols["a.rs::log_it"] == "macro"
    assert calls[("run", "a.rs::log_it")] == 1.0
    assert ("other", "a.rs::log_it") in calls
    assert ("not_a_macro", "a.rs::log_it") not in calls


def test_c_function_like_macros(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {"a.c": "#define SQUARE(x) ((x)*(x))\nint f(void) { return SQUARE(2); }\n"},
    )
    assert symbols["a.c::SQUARE"] == "function"
    assert calls[("f", "a.c::SQUARE")] == 1.0


def test_cpp_compact_namespace_matches_out_of_line_methods(tmp_path):
    symbols, _ = graph(
        tmp_path,
        {
            "a.cpp": (
                "namespace a::b {\ntemplate<class T> struct V { void push(T); };\n}\n"
                "template<class T> void a::b::V<T>::push(T) {}\n"
            )
        },
    )
    assert {"a.cpp::a.b", "a.cpp::a.b.V", "a.cpp::a.b.V.push"} <= symbols.keys()


def test_go_interface_methods_and_func_vars(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "a.go": (
                "package p\n\ntype Doer interface {\n\tDo()\n\tOnly()\n}\n\n"
                "type X struct{}\n\nfunc (x X) Do() {}\n\n"
                "var Handler = func() { helper() }\n\nfunc helper() {}\n\n"
                "func run(s X, d Doer) {\n\ts.Do()\n\td.Only()\n\tHandler()\n}\n"
            )
        },
    )
    assert symbols["a.go::Doer.Do"] == symbols["a.go::Doer.Only"] == "method_signature"
    assert symbols["a.go::Handler"] == "function"
    assert calls[("run", "a.go::X.Do")] == 1.0
    assert calls[("run", "a.go::Handler")] == 1.0
    assert calls[("Handler", "a.go::helper")] == 1.0
    assert not [c for c in calls if ".Only" in c[1] or "Doer.Do" in c[1]]


def test_ts_interface_method_signatures(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "a.ts": (
                "interface Doer { do(): void; only(): void }\n"
                "class X implements Doer { do() {} only2() {} }\n"
                "export function run(s: X, d: Doer, o: { lit(): void }) "
                "{ s.do(); d.only(); }\n"
            )
        },
    )
    assert symbols["a.ts::Doer.do"] == symbols["a.ts::Doer.only"] == "method_signature"
    assert not [k for k in symbols if k.endswith(".lit")]
    assert calls[("run", "a.ts::X.do")] == 1.0
    assert not [c for c in calls if "Doer." in c[1]]


def test_rust_trait_method_signatures(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "a.rs": (
                "trait Shape {\n    fn area(&self);\n    fn only(&self);\n"
                "    fn show(&self) { self.area(); }\n}\n"
                "struct C;\nimpl Shape for C { fn area(&self) {} }\n"
                'extern "C" { fn ext(); }\n'
                "fn run(c: C, d: &dyn Shape) { c.area(); d.only(); }\n"
            )
        },
    )
    assert symbols["a.rs::Shape.area"] == symbols["a.rs::Shape.only"] == "method_signature"
    assert not [k for k in symbols if k.endswith("::ext")]
    assert calls[("run", "a.rs::C.area")] == 1.0
    assert not [c for c in calls if "Shape." in c[1] and not c[1].endswith(".show")]


def test_scala_type_members_and_givens(tmp_path):
    symbols, _ = graph(
        tmp_path,
        {
            "O.scala": (
                "object O {\n  given intOrd: Ordering[Int] with\n"
                "    def compare(a: Int, b: Int) = 0\n"
                "  given Ordering[String] = foo\n"
                "  type Alias = Int\n}\n"
            )
        },
    )
    assert symbols["O.scala::O.Alias"] == "type"
    assert symbols["O.scala::O.intOrd"] == "object"
    assert symbols["O.scala::O.intOrd.compare"] == "method"
    assert not [k for k in symbols if k.endswith(".foo")]


def test_java_and_csharp_constructors_do_not_split_new(tmp_path):
    symbols, calls = graph(
        tmp_path,
        {
            "Calc.cs": "class Calc {\n  public Calc() {}\n  public Calc(int a) {}\n}\n",
            "T.cs": "class T {\n  void Builds() { new Calc(); }\n}\n",
            "Box.java": "public class Box {\n  public Box() {}\n  static Box make() { return new Box(); }\n}\n",
            "U.java": "class U {\n  void builds() { new Box(); }\n}\n",
        },
    )
    assert symbols["Calc.cs::Calc.Calc"] == "method"  # still a symbol, for spans and chunks
    assert {c: v for c, v in calls.items() if c[0] in ("T.Builds", "U.builds", "Box.make")} == {
        ("T.Builds", "Calc.cs::Calc"): 1.0,
        ("U.builds", "Box.java::Box"): 1.0,
        ("Box.make", "Box.java::Box"): 1.0,
    }


def test_deeply_nested_rust_use_does_not_crash_the_build(tmp_path):
    symbols, _ = graph(
        tmp_path, {"a.rs": "use " + "{" * 1500 + "a" + "}" * 1500 + ";\nfn f() {}\n"}
    )
    assert symbols["a.rs::f"] == "function"
