"""Round 11 graph findings R11G-1..7: each repro, plus guards for the edges that must stay."""

from pathlib import Path

import pytest

from repo2graph.graph import build


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str, float]]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {
        (e["src"].split("::")[1], e["dst"].removeprefix("sym:"), e["confidence"])
        for e in build(root, jobs=1).edges
        if e["type"] == "CALLS"
    }


# R11G-1: calling a local or parameter is no call of a same-named repo function.
_SHADOWS = {
    "go": {
        "srv/s.go": "package srv\nfunc cancel(){}\nfunc run(){}\nfunc check(){}\n",
        "c/c.go": "package c\nfunc t(run func()){\n  ctx, cancel := mk()\n  defer cancel()\n"
        "  check := func(){}\n  check()\n  run()\n  _ = ctx\n}\n",
        "c/d.go": "package c\nfunc u(){\n  f := func(run func()){ run() }\n  f(nil)\n}\n",
    },
    "rust": {
        "src/a.rs": "pub fn check(x: i32) {}\npub fn run() {}\npub fn visit() {}\n"
        "pub fn step() {}\n",
        "src/b.rs": "fn t(run: fn()) {\n  let check = |x| x;\n  check(1);\n  run();\n"
        "  if let Some(visit) = opt() { visit(); }\n  apply(|step| step());\n}\n",
    },
    "kotlin": {
        "A.kt": "fun check(){}\nfun block(){}\nfun each(){}\n",
        "B.kt": "fun t(block: () -> Unit){\n  val check = { 1 }\n  check()\n  block()\n"
        "  list.forEach { each -> each() }\n}\n",
    },
    "swift": {
        "A.swift": "func check(){}\nfunc completion(){}\n",
        "B.swift": "func t(completion: @escaping () -> Void){\n  let check = { 1 }\n  check()\n"
        "  completion()\n}\n",
    },
    "cpp": {
        "a.cpp": "void check(){}\nvoid cb(){}\nvoid done(){}\n",
        "b.cpp": "void t(void (*cb)(), Callback done){\n  auto check = [](){ return 1; };\n"
        "  check();\n  cb();\n  done();\n}\n",
    },
    "csharp": {
        "A.cs": "class A { public void check(){} public void cb(){} }\n",
        "B.cs": "class B { void t(Action cb){\n var check = () => 1;\n check();\n cb();\n } }\n",
    },
}


@pytest.mark.parametrize("lang", _SHADOWS)
def test_calling_a_local_or_parameter_makes_no_edge(tmp_path: Path, lang: str) -> None:
    assert _calls(tmp_path, _SHADOWS[lang]) == set()


def test_a_call_in_its_own_initialiser_or_before_the_binding_keeps_its_edge(
    tmp_path: Path,
) -> None:
    calls = _calls(
        tmp_path,
        {
            "src/a.rs": "pub fn has_flatten(x: i32) -> bool { true }\npub fn helper() {}\n"
            "pub fn size() -> i32 { 1 }\n",
            "src/b.rs": "fn t(x: i32) {\n  let has_flatten = has_flatten(x);\n  helper();\n"
            "  let helper = 1;\n  let size = size(\n  );\n}\n",
        },
    )
    assert calls == {
        ("t", "src/a.rs::has_flatten", 1.0),
        ("t", "src/a.rs::helper", 1.0),
        ("t", "src/a.rs::size", 1.0),
    }


# R11G-2: Go and Rust cannot call a method bare.
@pytest.mark.parametrize(
    "files",
    [
        {
            "a.rs": "pub struct B; impl B { pub fn select(&self, x: i32) {} }\n",
            "b.rs": "fn t() { select(1); }\n",
        },
        {
            "a/a.go": "package a\ntype B struct{}\nfunc (b B) Select(){}\n",
            "b/b.go": "package b\nfunc t(){ Select() }\n",
        },
    ],
)
def test_a_bare_go_or_rust_call_reaches_no_method(tmp_path: Path, files: dict[str, str]) -> None:
    assert _calls(tmp_path, files) == set()


def test_a_bare_call_in_a_method_still_reaches_the_free_function(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "a/a.go": "package a\ntype B struct{}\nfunc (b B) Go(){ assist() }\n"
            "func (b B) assist(){}\n",
            "a/b.go": "package a\nfunc assist(){}\n",
        },
    )
    assert calls == {("B.Go", "a/b.go::assist", 1.0)}


# R11G-3: `Some`/`Ok` are the prelude's unless this file defines or imports another.
def test_rust_prelude_names_bind_no_unimported_struct(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "tests/gen.rs": "struct Some;\nstruct Ok;\nfn here() { Some; Ok(1); }\n",
            "tests/other.rs": "fn t() -> Result<Option<i32>, ()> { Ok(Some(1)) }\n",
        },
    )
    assert calls == {("here", "tests/gen.rs::Ok", 1.0)}


# R11G-4: a written qualifier names the one definition.
_TWO_UTILS = {
    "A.cs": "namespace N {\n public static class MathUtil {\n  public static int Twice(int x) => x;\n"
    " }\n}\n",
    "B.cs": "namespace M {\n public static class MathUtil {\n  public static int Twice(int x) => x;\n"
    " }\n}\n",
    "T.cs": "namespace Tests {\n public class T {\n  public void A(){ N.MathUtil.Twice(2); }\n }\n}\n",
}


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {
                "a.cpp": "namespace a {\nvoid helper(){}\n}\n",
                "b.cpp": "namespace b {\nvoid helper(){}\n}\n",
                "t.cpp": "void test(){\n  a::helper();\n}\n",
            },
            ("test", "a.cpp::a.helper", 1.0),
        ),
        (_TWO_UTILS, ("T.A", "A.cs::MathUtil.Twice", 1.0)),
        (
            {
                "a.rb": "module Billing\n  class Invoice\n    def self.build; end\n  end\nend\n",
                "b.rb": "module Shipping\n  class Invoice\n    def self.build; end\n  end\nend\n",
                "t.rb": "def t\n  Billing::Invoice.build\nend\n",
            },
            ("t", "a.rb::Billing.Invoice.build", 1.0),
        ),
    ],
    ids=["cpp", "csharp", "ruby"],
)
def test_an_explicit_qualifier_names_the_target(
    tmp_path: Path, files: dict[str, str], expected: tuple[str, str, float]
) -> None:
    assert _calls(tmp_path, files) == {expected}


# R11G-5: the parts of a partial class are one class.
def test_a_partial_class_reaches_its_other_part(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "P1.cs": "namespace N { public partial class Foo { public void Go(){ Helper(); "
            "this.Helper(); } } }\n",
            "P2.cs": "namespace N { public partial class Foo { void Helper(){} } }\n",
            "Q.cs": "namespace M { public class Bar { void Helper(){} } }\n",
        },
    )
    assert calls == {("Foo.Go", "P2.cs::Foo.Helper", 1.0)}


# R11G-6
def test_a_kotlin_explicit_import_beats_a_wildcard(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "a/A.kt": "package a\nfun load() = 2\n",
            "b/B.kt": "package b\nfun load() = 3\n",
            "t/T.kt": "package t\nimport b.*\nimport a.load\nfun test() {\n  load()\n}\n",
        },
    )
    assert calls == {("test", "a/A.kt::load", 1.0)}


# R11G-7
def test_ruby_stdlib_constants_reach_no_repo_method(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "p.rb": "class Parser\n  def parse(x); end\n  def generate(x); end\nend\n",
            "t.rb": "def t\n  JSON.parse('1')\n  YAML.generate(1)\nend\n",
        },
    )
    assert calls == set()


def test_a_type_name_or_a_closed_scope_is_not_a_local(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "s.cpp": "class Slice {};\nvoid m(){}\n",
            "t.cpp": "void t(){\n  const Slice& key = k();\n  Slice();\n}\n",
            "m.rs": "pub fn pos(a: i32) {}\n",
            "c.cpp": "void Erase(){}\nTEST_F(CacheTest, Erase) {\n  Erase();\n}\n",
            "u.rs": "fn u() {\n  v.push(|pos| pos + 1);\n  pos(1);\n  {\n    let pos = 2;\n  }\n}\n",
        },
    )
    assert calls == {
        ("t", "s.cpp::Slice", 1.0),
        ("u", "m.rs::pos", 1.0),
        ("TEST_F", "c.cpp::Erase", 1.0),
    }
