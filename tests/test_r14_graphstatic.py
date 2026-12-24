"""R14 graph-static: links a repository type really has, across split files and extensions."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_cr13_graph_static import calls, sure

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.parse import parse_source
from repo2graph.query import Index

KT = "src/main/kotlin/a/"

SURE = {
    "cs-extension-under-external-base": (
        {
            "E.cs": "static class E {\n  public static void Ping(this ControllerBase c) {}\n}\n",
            "C.cs": "class C : ControllerBase {\n  void F() { this.Ping(); }\n}\n",
        },
        {"E.cs::E.Ping"},
    ),
    "cs-extension-of-a-listed-interface": (
        {
            "E.cs": "interface IThing {}\n"
            "static class E { public static void Ping(this IThing c) {} }\n",
            "C.cs": "class C : IThing, IDisposable {\n  void F() { this.Ping(); }\n}\n",
        },
        {"E.cs::E.Ping"},
    ),
    "kotlin-extension-under-external-base": (
        {
            KT + "E.kt": "package a\nfun Activity.toast(s: String) {}\n",
            KT + "M.kt": 'package a\nclass M : Activity() {\n  fun f() { this.toast("x") }\n}\n',
        },
        {KT + "E.kt::Activity.toast"},
    ),
    "kotlin-companion-extension": (
        {
            KT + "A.kt": "package a\nclass Foo { companion object }\n"
            "fun Foo.Companion.create() {}\n",
            KT + "B.kt": "package a\nfun f() { Foo.create() }\n",
        },
        {KT + "A.kt::Foo.Companion.create"},
    ),
    "kotlin-companion-inherits": (
        {
            KT + "A.kt": "package a\nopen class Factory { fun make() {} }\n"
            "class Foo { companion object : Factory() }\n",
            KT + "B.kt": "package a\nfun f() { Foo.make() }\n",
        },
        {KT + "A.kt::Factory.make"},
    ),
    "kotlin-annotation-import-is-no-constructor": (
        {
            KT + "T.kt": "package a\nclass Timeout\n",
            KT + "U.kt": "package a\nimport org.junit.jupiter.api.Timeout\n"
            "@Timeout(5)\nclass U { fun f() { Timeout() } }\n",
        },
        {KT + "T.kt::Timeout"},
    ),
    "java-static-import-of-inherited": (
        {
            "a/V.java": "package a;\npublic class V { public static void helper() {} }\n",
            "a/U.java": "package a;\npublic class U extends V {}\n",
            "b/T.java": "package b;\nimport static a.U.helper;\n"
            "class T { void f() { helper(); } }\n",
        },
        {"a/V.java::V.helper"},
    ),
    "cpp-friend": (
        {
            "a.h": "class A {\n  friend int helper(const A&) { return 1; }\n};\n",
            "b.cc": '#include "a.h"\nint f(A a) { return helper(a); }\n',
        },
        {"a.h::A.helper"},
    ),
    "cs-base-named-in-another-partial-part": (
        {
            "B.cs": "class RepoBase { public void Ping() {} public void Pong() {} }\n",
            "D.cs": "class Decoy { public void Ping() {} public void Pong() {} }\n",
            "C1.cs": "partial class C : RepoBase { }\n",
            "C2.cs": "partial class C : IDisposable {\n"
            "  void F() { this.Ping(); base.Pong(); }\n}\n",
        },
        {"B.cs::RepoBase.Ping", "B.cs::RepoBase.Pong"},
    ),
    "swift-base-named-in-the-type-not-the-extension": (
        {
            "Sources/M/B.swift": "class RepoBase { func ping() {}\n func pong() {} }\n",
            "Sources/M/D.swift": "class Decoy { func ping() {}\n func pong() {} }\n",
            "Sources/M/C.swift": "class C: RepoBase {}\n",
            "Sources/M/X.swift": "extension C {\n  func f() { self.ping()\n super.pong() }\n}\n",
        },
        {"Sources/M/B.swift::RepoBase.ping", "Sources/M/B.swift::RepoBase.pong"},
    ),
}


@pytest.mark.parametrize("case", SURE)
def test_link_is_certain(tmp_path: Path, case: str) -> None:
    files, targets = SURE[case]
    assert targets <= sure(calls(tmp_path, files))


def test_java_this_under_external_base_stays_external(tmp_path: Path) -> None:
    files = {
        "D.java": "class D { void add(int x) {} }\n",
        "C.java": "class C extends ArrayList { void f() { this.add(1); } }\n",
    }
    assert not calls(tmp_path, files)


def test_cpp_base_does_not_call_a_subclass_method_it_never_declares(tmp_path: Path) -> None:
    files = {
        "a.h": "class Base {\n  void f(double x) { log(x); }\n};\n"
        "class Derived : public Base {\n  void log(double x) {}\n};\n",
    }
    assert not sure(calls(tmp_path, files))


@pytest.mark.parametrize(
    "body",
    [
        "class M : Activity() {\n  fun f() { Builder().apply { this.build() } }\n}\n",
        "class M : Activity() {\n  fun Builder.g() { this.build() }\n}\n",
    ],
)
def test_kotlin_rebound_this_keeps_a_link(tmp_path: Path, body: str) -> None:
    files = {
        KT + "B.kt": "package a\nclass Builder { fun build() {} }\n",
        KT + "M.kt": "package a\n" + body,
    }
    assert KT + "B.kt::Builder.build" in {dst for _, dst, _ in calls(tmp_path, files)}


CPP_SHAPE = {
    "shape.h": "class Shape {\n public:\n  virtual int Area();\n};\n",
    "shape.cc": '#include "shape.h"\nint Shape::Area() {\n  return 0;\n}\n',
    "circle.h": '#include "shape.h"\nclass Circle : public Shape {\n public:\n'
    "  int Area() override;\n};\n",
    "circle.cc": '#include "circle.h"\nint Circle::Area() {\n  return 1;\n}\n',
    # `H.Area` is the name's pick in this file, so only the override walk reaches `Circle`.
    "total.cc": '#include "shape.h"\nstruct H { void Area() {} };\n'
    "struct box { Shape* s; };\nint total(box* b) {\n  return b->s->Area();\n}\n",
    "tests/total_test.cc": "int total(void*);\nTEST(Total, Area) {\n  total(0);\n}\n",
}
PURE = {
    "shape.h": "class Shape {\n public:\n  virtual int Area() = 0;\n"
    "  int Twice() { return Area() * 2; }\n};\n",
    "shape.cc": '#include "shape.h"\n',
}

OVERRIDES = {
    "cpp-out-of-line": (CPP_SHAPE, "circle.cc", 3),
    "cpp-inline-override": (
        {
            **CPP_SHAPE,
            "circle.h": '#include "shape.h"\nclass Circle : public Shape {\n public:\n'
            "  int Area() override {\n    return 1;\n  }\n};\n",
            "circle.cc": '#include "circle.h"\n',
        },
        "circle.h",
        5,
    ),
    "cpp-pure-virtual-typed-receiver": ({**CPP_SHAPE, **PURE}, "circle.cc", 3),
    "cpp-pure-virtual-template-method": (
        {
            **CPP_SHAPE,
            **PURE,
            "total.cc": '#include "shape.h"\nint total(Shape* s) {\n  return s->Twice();\n}\n',
        },
        "circle.cc",
        3,
    ),
    "cs-base-named-in-another-partial-part": (
        {
            "Shape.cs": "public class Shape { public virtual int Area() { return 0; } }\n",
            "Circle.Base.cs": "public partial class Circle : Shape { }\n",
            "Circle.cs": "public partial class Circle {\n  public override int Area() {\n"
            "    return 1;\n  }\n}\n",
            "Total.cs": "class H { void Area() {} }\n"
            "public static class Total { public static int Sum(Shape s) { return s.Area(); } }\n",
            "Tests/TotalTests.cs": "class TotalTests { [Fact] public void T() "
            "{ Total.Sum(null); } }\n",
        },
        "Circle.cs",
        3,
    ),
}


@pytest.mark.parametrize("case", OVERRIDES)
def test_override_selects_tests_that_call_through_the_base(tmp_path: Path, case: str) -> None:
    files, edited, line = OVERRIDES[case]
    repo = tmp_path / "repo"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    main(["build", str(repo), "-o", str(tmp_path / "idx"), "--formats", "jsonl", "--jobs", "1"])
    got = find_affected_tests(
        Index(tmp_path / "idx"), modified_spans={edited: [(line, line)]}, repo_path=repo
    )
    assert [t for t in got["affected_tests"] if "est" in t], got


@pytest.mark.parametrize(
    "embedded, conf", [("sync.Mutex", 0.5), ("*log.Logger", 0.5), ("d.D", 1.0)]
)
def test_go_method_promoted_from_an_external_embed_is_a_guess(
    tmp_path: Path, embedded: str, conf: float
) -> None:
    files = {
        "go.mod": "module ex\n",
        "d/d.go": "package d\ntype D struct{}\nfunc (D) Lock() {}\n",
        "c/c.go": f'package c\nimport (\n "sync"\n "log"\n "ex/d"\n)\n'
        f"type S struct {{\n {embedded}\n}}\nfunc (s *S) F() {{ s.Lock() }}\n",
    }
    assert ("c/c.go", "d/d.go::D.Lock", conf) in calls(tmp_path, files)


def test_builtin_named_extension_of_a_library_type_keeps_a_link(tmp_path: Path) -> None:
    files = {
        "E.cs": "static class E {\n"
        "  public static void AddRange<T>(this ICollection<T> s, IEnumerable<T> a) {}\n}\n",
        "C.cs": "class C { void F(ICollection<int> xs) { xs.AddRange(null); } }\n",
        "D.cs": "class D { void F(List<int> ys) { ys.AddRange(null); } }\n",
    }
    got = {(src, dst) for src, dst, _ in calls(tmp_path, files)}
    assert got == {("C.cs", "E.cs::E.AddRange")}


# C++ whose `#if` splits what tree-sitter needs whole: the symbols after it were lost or
# filed under the wrong owner, so editing them selected no test.
CONDITIONAL_CPP = {
    "initializer-list": "class L {\n public:\n  L(int n)\n      :\n#ifndef NDEBUG\n        max_(n),\n"
    "#endif\n        left_(n) {\n  }\n};\n",
    "parameters": "class L {\n  void L2(int a\n#if !defined(NDEBUG)\n           , int b\n#endif\n"
    "  ) {\n  }\n};\n",
    "two-openings": "#ifndef STRICT\nint check(int x) {\n#else\nint check(long x) {\n#endif\n"
    "  return 1;\n}\n",
    "continued-condition": "#if defined(A) || \\\n    defined(B)\nint check(int a) {\n#else\n"
    "int check(long a) {\n#endif\n  return 1;\n}\n",
}


@pytest.mark.parametrize("case", CONDITIONAL_CPP)
def test_cpp_conditional_does_not_swallow_symbols(case: str) -> None:
    source = "namespace a {\n" + CONDITIONAL_CPP[case] + "void Env::Run() {\n}\n}  // namespace a\n"
    names = {s.qualname for s in parse_source(source.encode(), "cpp").symbols}
    assert {"a.Env.Run", "a.L.L2" if case == "parameters" else "a.Env.Run"} <= names
