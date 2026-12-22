"""C/C++/C#/Lua extraction and C include resolution."""

from pathlib import Path

from repo2graph.graph import build


def _graph(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return build(root)


def _symbols(g) -> dict[str, str]:
    return {n["qualname"]: n["kind"] for n in g.nodes.values() if n.get("type") == "symbol"}


def _edges(g, kind: str) -> set[tuple[str, str]]:
    return {(e["src"], e["dst"]) for e in g.edges if e["type"] == kind}


def test_cpp_reference_returns_and_operators(tmp_path):
    g = _graph(
        tmp_path,
        {
            "a.cpp": "int& f() { static int a; return a; }\n"
            "const int& C::name() const { return n_; }\n"
            "bool operator<(int a, int b) { return 1; }\n"
            "struct S { bool operator==(const S&) const { return 1; } };\n"
        },
    )
    assert {"f", "C.name", "operator<", "S.operator=="} <= set(_symbols(g))


def test_c_include_uses_includer_dir_and_path(tmp_path):
    g = _graph(
        tmp_path,
        {
            "src/a.h": "",
            "include/proj/a.h": "",
            "src/m.c": '#include "a.h"\n#include <string.h>\n',
            "aa/util.h": "",
            "zz/util.h": "",
            "zz/m.c": '#include "zz/util.h"\n',
            "lib/x/string.h": "",
            "q/m.c": "#include <proj/a.h>\n",
        },
    )
    got = {(s, d) for s, d in _edges(g, "IMPORTS") if d.startswith("file:")}
    assert got == {
        ("file:src/m.c", "file:src/a.h"),
        ("file:zz/m.c", "file:zz/util.h"),
        ("file:q/m.c", "file:include/proj/a.h"),
    }


def test_cpp_out_of_line_method_name_and_scope(tmp_path):
    g = _graph(
        tmp_path,
        {"a.cpp": "void N::M::C::f() {}\nvoid C::start() {}\nvoid run() { f(); }\n"},
    )
    assert {"N.M.C.f", "C.start"} <= set(_symbols(g))
    assert ("sym:a.cpp::run", "sym:a.cpp::N.M.C.f") in _edges(g, "CALLS")


def test_c_typedef_struct_and_union(tmp_path):
    src = "typedef struct { int x; } Pt;\nunion U { int a; };\n"
    g = _graph(tmp_path, {"a.c": src, "b.cpp": src})
    ids = {n for n, d in g.nodes.items() if d.get("type") == "symbol"}
    assert {f"sym:{f}::{n}" for f in ("a.c", "b.cpp") for n in ("Pt", "U")} <= ids


def test_csharp_constructor_and_enum(tmp_path):
    g = _graph(
        tmp_path,
        {
            "a.cs": "class A { public A() { Init(); } void Init() {} }\n"
            "enum E { X }\n"
            "class B { public A A { get; set; } void M() { new A(); } }\n"
        },
    )
    assert _symbols(g)["A.A"] == "method"
    assert _symbols(g)["E"] == "enum"
    calls = _edges(g, "CALLS")
    assert ("sym:a.cs::A.A", "sym:a.cs::A.Init") in calls
    assert ("sym:a.cs::B.M", "sym:a.cs::A") in calls


def test_csharp_other_members(tmp_path):
    g = _graph(
        tmp_path,
        {
            "a.cs": "class A {\n"
            "  public int P => Calc();\n"
            "  public static A operator +(A a, A b) => a;\n"
            "  public static implicit operator int(A a) => 1;\n"
            "  public int this[int i] => i;\n"
            "  public delegate void D(int x);\n"
            "  ~A() {}\n"
            "  void Loc() { void Local() {} Local(); }\n"
            "  int Calc() => 1;\n"
            "}\n"
        },
    )
    want = {"P", "operator+", "operator int", "this[]", "D", "~A", "Loc.Local"}
    assert {f"A.{n}" for n in want} <= set(_symbols(g))
    assert ("sym:a.cs::A.P", "sym:a.cs::A.Calc") in _edges(g, "CALLS")


def test_lua_assigned_functions(tmp_path):
    g = _graph(
        tmp_path,
        {
            "a.lua": "local M = {}\nM.d = function() end\nlocal e = function() end\n"
            "local t = { f = function() end, [k] = function() end, n = 1 }\n"
            "local x = 2\n"
        },
    )
    assert set(_symbols(g)) == {"M.d", "e", "t.f"}
