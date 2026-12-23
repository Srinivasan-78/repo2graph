"""Round 12 graph findings R12G-1..4, and the matrix of what does and does not declare a local."""

import time
from pathlib import Path

import pytest

from repo2graph.graph import build
from repo2graph.parse import parse_source


def _build(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {
        (e["src"].split("::")[1], e["dst"].split("::")[-1])
        for e in build(root, jobs=1).edges
        if e["type"] == "CALLS"
    }


# Each case is one function: (parameters, body). `LOCAL` cases call a parameter or local, so
# they reach nothing; `REPO` cases only look like a declaration and reach the repo's `zz`/`Zz`.
_LOCAL: dict[str, dict[str, tuple[str, str]]] = {
    "go": {
        "param": ("zz func()", "zz()"),
        "grouped_param": ("a, zz func()", "zz()"),
        "variadic": ("zz ...func()", "zz[0](); zz()"),
        "named_result": ("", "r := func() (zz func()) { zz(); return }; r()"),
        "literal_param": ("", "r := func(zz func()) { zz() }; r(nil)"),
        "short": ("", "zz := mk(); zz()"),
        "short_multi": ("", "a, zz := mk(); zz()"),
        "var": ("", "var zz func(); zz()"),
        "const": ("", "const zz = T(1); zz()"),
        "range": ("", "for _, zz := range list { zz() }"),
        "for_init": ("", "for zz := mk(); ok; { zz() }"),
        "if_init": ("", "if zz := mk(); zz != nil { zz() } else { zz() }"),
        "switch_alias": ("v any", "switch zz := v.(type) { case func(): zz() }"),
        "select": ("", "select { case zz := <-ch: zz() }"),
        "closure_sees_outer": ("", "zz := mk(); func() { zz() }()"),
    },
    "rust": {
        "param": ("zz: fn()", "zz();"),
        "tuple_param": ("(a, zz): (i32, fn())", "zz();"),
        "let": ("", "let zz = mk(); zz();"),
        "let_typed": ("", "let zz: fn() = mk(); zz();"),
        "let_tuple": ("", "let (a, mut zz) = mk(); zz();"),
        "let_struct": ("", "let P { zz, .. } = mk(); zz();"),
        "let_field": ("", "let P { a: zz } = mk(); zz();"),
        "let_else": ("", "let Some(zz) = mk() else { return }; zz();"),
        "if_let": ("", "if let Some(zz) = mk() { zz(); }"),
        "while_let": ("", "while let Some(zz) = mk() { zz(); }"),
        "for": ("", "for zz in mk() { zz(); }"),
        "match": ("", "match mk() { Some(zz) => zz(), _ => {} }"),
        "match_at": ("", "match mk() { zz @ Some(_) => zz(), _ => {} }"),
        "closure": ("", "run(|zz| zz());"),
        "closure_typed": ("", "run(move |a: i32, zz: fn()| { zz() });"),
        "closure_in_macro": ("", "assert!(v.iter().any(|zz| zz()));"),
        "let_in_macro": ("", "m!(let zz = mk(); zz());"),
        "macro_after_let": ("", "let zz = mk(); assert!(zz());"),
    },
    "kotlin": {
        "param": ("zz: () -> Unit", "zz()"),
        "val": ("", "val zz = mk()\n zz()"),
        "typed": ("", "var zz: () -> Unit = mk()\n zz()"),
        "destructured": ("", "val (a, zz) = mk()\n zz()"),
        "lambda": ("", "list.forEach { zz -> zz() }"),
        "lambda_pair": ("", "list.forEach { (a, zz) -> zz() }"),
        "lambda_typed": ("", "list.forEach { (a, zz): Pair<A, B> -> zz() }"),
        "anonymous": ("", "val g = fun(zz: () -> Unit) { zz() }"),
        "for": ("", "for (zz in mk()) { zz() }"),
        "for_pair": ("", "for ((a, zz) in mk()) zz()"),
        "when_subject": ("", "when (val zz = mk()) { else -> zz() }"),
        "catch": ("", "try { } catch (zz: Exception) { zz() }"),
    },
    "swift": {
        "param": ("zz: () -> Void", "zz()"),
        "labelled_param": ("with zz: @escaping () -> Void", "zz()"),
        "let": ("", "let zz = mk()\n zz()"),
        "tuple": ("", "var (a, zz) = mk()\n zz()"),
        "second": ("", "let a = 1, zz = mk()\n zz()"),
        "if_let": ("", "if let zz = mk() { zz() }"),
        "if_let_later_clause": ("", "if let zz = mk(), zz() {}"),
        "if_shorthand": ("", "if let zz { zz() }"),
        "guard": ("", "guard let zz = mk() else { return }\n zz()"),
        "while_let": ("", "while let zz = mk() { zz() }"),
        "if_case": ("", "if case let .some(zz) = mk() { zz() }"),
        "if_case_inner": ("", "if case .some(let zz) = mk() { zz() }"),
        "for": ("", "for zz in mk() { zz() }"),
        "for_tuple": ("", "for (a, zz) in mk() { zz() }"),
        "for_case": ("", "for case let zz as Item in mk() { zz() }"),
        "switch": ("", "switch mk() { case .some(let zz): zz()\n default: break }"),
        "switch_let": ("", "switch mk() { case let .pair(a, zz): zz()\n default: break }"),
        "switch_as": ("", "switch mk() { case let zz as Item: zz()\n default: break }"),
        "closure": ("", "list.forEach { zz in zz() }"),
        "closure_typed": ("", "run { (a: Int, zz: () -> Void) in zz() }"),
        "closure_capture": ("", "run { [zz = mk()] in zz() }"),
        "catch": ("", "do { } catch let zz as E { zz() }"),
    },
    "scala": {
        "param": ("zz: () => Unit", "zz()"),
        "second_list": ("a: Int)(implicit zz: () => Unit", "zz()"),
        "val": ("", "val zz = mk()\n zz()"),
        "var": ("", "var zz: () => Unit = mk()\n zz()"),
        "tuple": ("", "val (a, zz) = mk()\n zz()"),
        "extractor": ("", "val Foo(a, Bar(zz)) = mk()\n zz()"),
        "several": ("", "val a, zz = mk()\n zz()"),
        "lambda": ("", "list.foreach(zz => zz())"),
        "lambda_two": ("", "list.foreach { (a, zz) => zz() }"),
        "generator": ("", "for (zz <- mk()) zz()"),
        "generator_pair": ("", "for { (a, zz) <- mk() } yield zz()"),
        "enumerator": ("", "for (a <- mk(); zz = a) zz()"),
        "case": ("", "mk() match { case Some(zz) => zz() }"),
        "case_bare": ("", "mk() match { case zz => zz() }"),
        "case_at": ("", "mk() match { case zz @ Some(_) => zz() }"),
        "catch": ("", "try {} catch { case zz: Exception => zz() }"),
    },
    "c": {
        "pointer_param": ("void (*zz)(void)", "zz();"),
        "typedef_param": ("Callback zz", "zz();"),
        "pointer_local": ("", "void (*zz)(void) = mk(); zz();"),
        "table": ("", "void (*zz[2])(void); zz();"),
        "typedef_local": ("", "Callback zz; zz();"),
        "several": ("", "Callback a, zz = mk(); zz();"),
        "for_init": ("", "for (Callback zz = mk(); zz; ) { zz(); }"),
    },
    "cpp": {
        "param": ("Callback zz", "zz();"),
        "reference": ("const Callback& zz", "zz();"),
        "forwarding": ("F&& zz", "zz();"),
        "default": ("Callback zz = nullptr", "zz();"),
        "pointer": ("void (&zz)()", "zz();"),
        "auto": ("", "auto zz = [](){}; zz();"),
        "templated": ("", "std::function<void(int)> zz = mk(); zz(1);"),
        "brace_init": ("", "Callback zz{mk()}; zz();"),
        "binding": ("", "auto [a, zz] = mk(); zz();"),
        "range_for": ("", "for (const auto& zz : list) { zz(); }"),
        "range_binding": ("", "for (auto& [a, zz] : list) zz();"),
        "if_init": ("", "if (auto zz = mk(); zz) { zz(); }"),
        "while": ("", "while (Callback* zz = mk()) { zz(); }"),
        "catch": ("", "try {} catch (const E& zz) { zz(); }"),
        "lambda_param": ("", "auto g = [](auto&& zz) { zz(); };"),
        "capture": ("", "auto g = [zz = mk()]() { zz(); };"),
    },
    "csharp": {
        "param": ("Action zz", "zz();"),
        "params": ("params Action[] zz", "zz();"),
        "var": ("", "var zz = Mk(); zz();"),
        "generic": ("", "Func<int, int> zz = null; zz(1);"),
        "second": ("", "Action a = null, zz = null; zz();"),
        "deconstruct": ("", "var (a, zz) = Mk(); zz();"),
        "declared_tuple": ("", "(int a, var zz) = Mk(); zz();"),
        "foreach": ("", "foreach (var zz in list) { zz(); }"),
        "using": ("", "using (var zz = Mk()) { zz(); }"),
        "catch": ("", "try {} catch (Exception zz) { zz(); }"),
        "is_pattern": ("object o", "if (o is Action zz) { zz(); }"),
        "is_guard": ("object o", "if (!(o is Action zz)) return; zz();"),
        "property_pattern": ("object o", "if (o is P { X: var zz }) zz();"),
        "switch_case": ("object o", "switch (o) { case Action zz: zz(); break; }"),
        "switch_arm": ("object o", "var y = o switch { Action zz => zz(), _ => 0 };"),
        "out_var": ("", "G(out var zz); zz();"),
        "lambda": ("", "Run(zz => zz());"),
        "lambda_two": ("", "Run((a, zz) => zz());"),
        "delegate": ("", "Run(delegate(Action zz) { zz(); });"),
        "local_function_param": ("", "void Inner(Action zz) { zz(); }"),
        "query": ("", "var q = from zz in list select zz();"),
    },
}

_REPO: dict[str, dict[str, tuple[str, str]]] = {
    "go": {
        "func_type_param": ("f func(zz T) R", "zz()"),
        "func_type_var": ("", "var f func(zz T); zz()"),
        "after_range": ("", "for _, zz := range list { zz(1) }\n zz()"),
        "after_if_init": ("", 'if zz := get(); zz != "" { skip() }\n zz()'),
        "after_for_init": ("", "for zz := 0; zz < 1; zz++ { }\n zz()"),
        "after_block": ("", "{ zz := mk(); use(zz) }\n zz()"),
        "after_literal": ("", "r := func(zz int) { }; r(1)\n zz()"),
        "other_case": ("v int", "switch v { case 1: zz := mk(); use(zz)\n case 2: zz() }"),
        "assignment": ("", "zz = mk()\n zz()"),
        "own_initialiser": ("", "zz := zz()\n use(zz)"),
        "before": ("", "zz()\n zz := mk()\n use(zz)"),
        "comment": ("", "// zz := mk()\n zz()"),
        "string": ("", 'use("var zz func()")\n zz()'),
        "struct_field": ("", "type L struct { zz func() }\n zz()"),
        "composite_key": ("", "v := T{zz: 1}\n zz()"),
    },
    "rust": {
        "fn_type_param": ("f: fn(zz: i32)", "zz();"),
        "after_for": ("", "for zz in mk() { } zz();"),
        "after_if_let": ("", "if let Some(zz) = mk() { } zz();"),
        "after_match_arm": ("", "match mk() { Some(zz) => {} None => zz() }"),
        "after_block": ("", "{ let zz = 1; } zz();"),
        "after_closure": ("", "run(|zz| zz); zz();"),
        "own_initialiser": ("", "let zz = zz();"),
        "unsafe_initialiser": ("", "let zz = unsafe { zz() };"),
        "variant": ("", "match mk() { zz::A => {} _ => {} } zz();"),
        "type_annotation": ("", "let a: zz = mk(); zz();"),
        "cast": ("", "let a = b as zz; zz();"),
        "comment": ("", "/* let zz = 1; */ zz();"),
        "string": ("", 'use_it("|zz|"); zz();'),
        "struct_expr": ("", "let a = P { zz: 1 }; zz();"),
        "bit_or_in_macro": ("", "assert!(a | zz() | c);"),
    },
    "kotlin": {
        "when_is": ("s: Any", "when (s) { is Zz -> Zz() }"),
        "function_type": ("f: (Zz) -> Unit", "val x = Zz()\n f(x)"),
        "function_type_local": ("", "val g: (Zz) -> Unit = mk()\n Zz()"),
        "named_function_type": ("f: (zz: Int) -> Unit", "zz()"),
        "is_check": ("s: Any", "if (s is Zz) { Zz() }"),
        "cast": ("s: Any", "val a = s as Zz\n Zz()"),
        "generic": ("", "val a = listOf<Zz>()\n Zz()"),
        "after_for": ("", "for (zz in mk()) { }\n zz()"),
        "after_lambda": ("", "list.forEach { zz -> use(zz) }\n zz()"),
        "after_catch": ("", "try { } catch (zz: Exception) { }\n zz()"),
        "after_block": ("", "if (ok) { val zz = 1 }\n zz()"),
        "own_initialiser": ("", "val zz = zz()"),
        "comment": ("", "// val zz = 1\n zz()"),
        "string": ("", 'use("{ zz -> }")\n zz()'),
        "assignment": ("", "zz = mk()\n zz()"),
        "named_argument": ("", "use(zz = 1)\n zz()"),
        "own_for": ("", "for (zz in zz()) { use(zz) }"),
    },
    "swift": {
        "function_type": ("f: (Zz) -> Void", "f(Zz())"),
        "for_case_as": ("", "for case let x as Zz in mk() { use(x) }\n Zz()"),
        "case_is": ("s: Any", "switch s { case is Zz: _ = Zz()\n default: break }"),
        "case_as": ("s: Any", "switch s { case let x as Zz: _ = Zz()\n default: break }"),
        "cast": ("s: Any", "if let a = s as? Zz { use(a) }\n Zz()"),
        "closure_type": ("", "let h = { (a: Zz) -> Zz in a }\n Zz()"),
        "after_for": ("", "for zz in mk() { }\n zz()"),
        "after_if_let": ("", "if let zz = mk() { }\n zz()"),
        "after_closure": ("", "list.forEach { zz in use(zz) }\n zz()"),
        "own_initialiser": ("", "let zz = zz()"),
        "enum_case_name": ("s: E", "switch s { case .zz(let v): zz()\n default: break }"),
        "comment": ("", "// let zz = 1\n zz()"),
        "string": ("", 'use("zz in")\n zz()'),
        "argument_label": ("", "use(zz: 1)\n zz()"),
        "own_if_let": ("", "if let zz = zz() { use(zz) }"),
        "own_guard": ("", "guard let zz = zz() else { return }"),
        "own_while_let": ("", "while let zz = zz() { use(zz) }"),
        "own_if_case": ("", "if case .some(let zz) = zz() { use(zz) }"),
        "own_for": ("", "for zz in zz() { use(zz) }"),
        "implicit_member": ("zz: Int", "use(kind: .zz(zz))"),
    },
    "scala": {
        "case_type": ("s: Any", "s match { case c: Zz => Zz() }"),
        "case_extractor": ("s: Any", "s match { case Zz(a) => Zz() }"),
        "function_type": ("f: Zz => Unit", "f(Zz())"),
        "function_type_val": ("", "val g: (Int, Zz) => Unit = mk()\n Zz()"),
        "stable_identifier": ("s: Any", "s match { case `zz` => zz() }"),
        "after_generator": ("", "for (zz <- mk()) use(zz)\n zz()"),
        "after_case": ("", "mk() match { case Some(zz) => zz\n case None => zz() }"),
        "after_lambda": ("", "list.foreach(zz => use(zz))\n zz()"),
        "own_initialiser": ("", "val zz = zz()"),
        "comment": ("", "// val zz = 1\n zz()"),
        "string": ("", 'use("zz => 1")\n zz()'),
        "named_argument": ("", "use(zz = 1)\n zz()"),
    },
    "c": {
        "prototype": ("", "void zz(void); zz();"),
        "pointer_type_param": ("void (*f)(int zz)", "zz();"),
        "cast": ("", "x = (zz)y; zz();"),
        "sizeof": ("", "x = sizeof(zz); zz();"),
        "after_block": ("", "if (ok) { int zz = 1; } zz();"),
        "after_for": ("", "for (int zz = 0; zz < 1; zz++) {} zz();"),
        "own_initialiser": ("", "int zz = zz();"),
        "struct_field": ("", "struct S { int zz; } s; zz();"),
        "comment": ("", "// int zz = 1;\n zz();"),
        "string": ("", 'use("int zz;"); zz();'),
        "multiply": ("", "x = a * zz; zz();"),
        "return": ("", "if (ok) return zz; zz();"),
    },
    "cpp": {
        "global_scope": ("Callback zz", "::zz();"),
        "template_argument": ("", "std::vector<zz> v; zz();"),
        "std_function_signature": ("", "std::function<void(zz)> f = mk(); zz();"),
        "static_cast": ("", "auto a = static_cast<zz>(b); zz();"),
        "parameter_type": ("const zz& key", "zz();"),
        "local_of_type": ("", "zz a = mk(); zz();"),
        "after_range_for": ("", "for (auto zz : list) {} zz();"),
        "after_if_init": ("", "if (auto zz = mk(); zz) {} zz();"),
        "after_lambda": ("", "auto g = [](int zz) { return zz; }; zz();"),
        "comment": ("", "/* auto zz = 1; */ zz();"),
    },
    "csharp": {
        "generic_type": ("Func<zz, int> f", "zz();"),
        "cast": ("object o", "var a = (zz)o; zz();"),
        "is_type": ("object o", "if (o is zz) zz();"),
        "after_foreach": ("", "foreach (var zz in list) {} zz();"),
        "after_using": ("", "using (var zz = Mk()) {} zz();"),
        "after_lambda": ("", "Run(zz => 1); zz();"),
        "after_block": ("", "if (ok) { var zz = 1; } zz();"),
        "own_initialiser": ("", "var zz = zz();"),
        "comment": ("", "// var zz = 1;\n zz();"),
        "string": ("", 'Use("var zz = 1;"); zz();'),
        "named_argument": ("", "Use(zz: 1); zz();"),
    },
}

# language -> (library file, its text, caller file, one function, the file around them)
_LANGS = {
    "go": (
        "a.go",
        "package a\nfunc zz(){}\n",
        "b.go",
        "func {n}({p}) {{\n {b}\n}}\n",
        "package a\n{}",
    ),
    "rust": ("src/a.rs", "pub fn zz() {}\n", "src/b.rs", "fn {n}({p}) {{\n {b}\n}}\n", "{}"),
    "kotlin": ("A.kt", "fun zz(){}\nclass Zz\n", "B.kt", "fun {n}({p}) {{\n {b}\n}}\n", "{}"),
    "swift": (
        "A.swift",
        "func zz(){}\nclass Zz {}\n",
        "B.swift",
        "func {n}({p}) {{\n {b}\n}}\n",
        "{}",
    ),
    "scala": (
        "A.scala",
        "object A {\n def zz(): Unit = ()\n}\ncase class Zz()\n",
        "B.scala",
        "def {n}({p}): Unit = {{\n {b}\n}}\n",
        "import A._\nobject B {{\n{}}}\n",
    ),
    "c": ("a.c", "void zz(void){}\n", "b.c", "void {n}({p}) {{\n {b}\n}}\n", "{}"),
    "cpp": ("a.cpp", "void zz(){}\n", "b.cpp", "void {n}({p}) {{\n {b}\n}}\n", "{}"),
    "csharp": (
        "A.cs",
        "class A { public static void zz(){} }\n",
        "B.cs",
        "void {n}({p}) {{\n {b}\n}}\n",
        "using static A;\nclass B {{\n{}}}\n",
    ),
}


@pytest.mark.parametrize("lang", _LANGS)
def test_only_a_declared_local_takes_a_call_from_the_repo(tmp_path: Path, lang: str) -> None:
    lib, lib_text, rel, function, around = _LANGS[lang]
    cases = {
        **{f"local_{k}": v for k, v in _LOCAL[lang].items()},
        **{f"repo_{k}": v for k, v in _REPO[lang].items()},
    }
    text = around.format("".join(function.format(n=n, p=p, b=b) for n, (p, b) in cases.items()))
    edges = _build(tmp_path, {lib: lib_text, rel: text})
    reached = {src.split(".")[-1] for src, dst in edges if dst.split(".")[-1] in ("zz", "Zz")}
    wrong = sorted(reached ^ {n for n in cases if n.startswith("repo_")})
    assert wrong == []


# R12G-1: a type named in a pattern or function type kept its constructor edge.
@pytest.mark.parametrize(
    ("ext", "files"),
    [
        (
            "kt",
            {
                "Circle.kt": "package a\ndata class Circle(val r: Int)\n",
                "Scale.kt": "package a\nfun twice(s: Any): Any {\n return when (s) {\n"
                "  is Circle -> Circle(s.r * 2)\n  else -> s\n }\n}\n",
            },
        ),
        (
            "scala",
            {
                "Circle.scala": "package a\ncase class Circle(r: Int)\n",
                "Scale.scala": "package a\nobject Scale {\n def twice(s: Any): Any = s match {\n"
                "  case c: Circle => Circle(c.r * 2)\n  case _ => s\n }\n}\n",
            },
        ),
    ],
)
def test_a_matched_type_keeps_its_constructor_edge(
    tmp_path: Path, ext: str, files: dict[str, str]
) -> None:
    assert ("Circle") in {dst for _, dst in _build(tmp_path, files)}


# R12G-3: `Stack::<u8>::new()` inside a macro keeps the qualifier.
def test_a_turbofish_call_in_a_rust_macro_keeps_its_type(tmp_path: Path) -> None:
    edges = _build(
        tmp_path,
        {
            "src/s.rs": "pub struct Stack<T>(T);\nimpl<T> Stack<T> { pub fn new() -> Self {"
            " todo!() } }\n",
            "src/m.rs": "use crate::s::Stack;\nfn t() { assert_eq!(Stack::<u8>::new(), x); }\n"
            "fn u() { assert_eq!(Stack::<Vec<Vec<u8>>>::new(), x); }\n",
        },
    )
    assert edges == {("t", "Stack.new"), ("u", "Stack.new")}


def test_a_qualified_trait_path_in_a_macro_is_still_recorded() -> None:
    code = b"fn t() { m!(<T as Tr>::make(), a::b::<X>::c::<Y>::d()); }"
    calls = parse_source(code, "rust").symbols[0].call_details
    assert {(c["name"], c.get("receiver_head", "")) for c in calls if c["name"] != "m"} == {
        ("make", ""),
        ("d", "a::b::c"),
    }


def test_a_local_does_not_take_a_macro_of_its_name() -> None:
    code = b"fn t() { let zz = 1; zz!(); }"
    calls = parse_source(code, "rust").symbols[0].call_details
    assert [c.get("local") for c in calls] == [None]


def _cpu(root: Path, names: int) -> float:
    body = "".join(f" v{i} := 1; fn{i}(v{i})\n" for i in range(names))
    root.mkdir()
    (root / "a.go").write_text(f"package a\nfunc f() {{\n{body}}}\n", encoding="utf-8")
    start = time.process_time()
    build(root, jobs=1)
    return time.process_time() - start


# R12G-4: finding a function's locals is linear in its size.
def test_local_detection_is_linear_in_function_size(tmp_path: Path) -> None:
    small, large = _cpu(tmp_path / "n", 1000), _cpu(tmp_path / "4n", 4000)
    assert large < 1 or large < 8 * small  # 4x the input: linear is 4x, quadratic 16x
