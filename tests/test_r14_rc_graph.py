"""R14 recheck of the merged call-graph fixes: right links they had lowered or diluted."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_cr13_graph_static import calls, sure

from repo2graph.graph import build


def test_java_type_import_brings_in_no_nested_namesake(tmp_path: Path) -> None:
    files = {
        "p/Tag.java": "package p;\npublic class Tag {}\n",
        "s/Evaluator.java": "package s;\npublic class Evaluator {\n  public static class Tag extends Evaluator {}\n}\n",
        "t/T.java": "package t;\nimport p.Tag;\nimport s.Evaluator;\n"
        "class T { void f() { new Tag(); } }\n",
    }
    assert calls(tmp_path, files) == {("t/T.java", "p/Tag.java::Tag", 1.0)}


def test_java_static_import_of_a_nested_type_hides_the_inherited_one(tmp_path: Path) -> None:
    files = {
        "o/Conn.java": "package o;\npublic interface Conn {\n  interface Base {}\n"
        "  interface Response extends Base {}\n}\n",
        "o/h/Http.java": "package o.h;\nimport o.Conn;\npublic class Http implements Conn {\n"
        "  static abstract class Base implements Conn.Base {}\n"
        "  public static class Response extends Http.Base implements Conn.Response {}\n}\n",
        "o/h/Exec.java": "package o.h;\nimport o.Conn;\nimport static o.h.Http.Response;\n"
        "class Exec { void f() { new Response(); } }\n",
    }
    assert calls(tmp_path, files) == {("o/h/Exec.java", "o/h/Http.java::Http.Response", 1.0)}


def test_go_call_on_the_declaring_type_stays_certain(tmp_path: Path) -> None:
    files = {
        "go.mod": "module ex\n",
        "c/c.go": 'package c\nimport "net/http"\n'
        "type Writer interface {\n  http.ResponseWriter\n}\n"
        "type Ctx struct {\n  W Writer\n}\n"
        "func (c *Ctx) Header(k string) {}\n"
        'func F(c *Ctx) {\n  c.Header("a")\n  c.W.Header()\n}\n',
    }
    assert "c/c.go::Ctx.Header" in sure(calls(tmp_path, files))


SWIFT = (
    "enum Element {\n  static func value(_ v: Int) -> Element { fatalError() }\n}\n"
    "struct Split: CustomStringConvertible {\n  var items: [Element] = []\n"
    "  mutating func add() { items.append(.value(1)) }\n}\n"
)


def test_swift_implicit_member_is_no_member_of_self(tmp_path: Path) -> None:
    got = calls(tmp_path, {"Sources/M/S.swift": SWIFT})
    assert ("Sources/M/S.swift", "Sources/M/S.swift::Element.value", 1.0) in got


@pytest.mark.parametrize(
    "other",
    [
        "enum Other { static func value(_ v: Int) -> Other { fatalError() } }\n",
        "enum Parsed {\n  case value(Int)\n}\n",
    ],
    ids=["another-function", "an-enum-case"],
)
def test_swift_implicit_member_with_a_namesake_is_a_guess(tmp_path: Path, other: str) -> None:
    got = calls(tmp_path, {"Sources/M/S.swift": SWIFT, "Sources/M/O.swift": other})
    assert not [conf for _, dst, conf in got if dst.endswith("Element.value") and conf == 1.0]
    assert [dst for _, dst, _ in got if dst.endswith(".value")]


@pytest.mark.parametrize(
    "declared, conf",
    [
        ("func long() {}", 0.5),
        ("static func long() {}", 1.0),
        ("@available(macOS 13, *)\n  public static func long() {}", 1.0),
        ("override class func long() {}", 1.0),
    ],
    ids=["instance", "static", "attribute", "class"],
)
def test_swift_implicit_member_is_never_an_instance_method(
    tmp_path: Path, declared: str, conf: float
) -> None:
    files = {
        "Sources/M/T.swift": f"class T {{\n  {declared}\n}}\n",
        "Sources/M/U.swift": "func names() { check(.long()) }\n",
    }
    got = {(dst, c) for _, dst, c in calls(tmp_path, files)}
    assert got == {("Sources/M/T.swift::T.long", conf)}


def test_swift_dot_init_builds_the_expected_type_not_this_one(tmp_path: Path) -> None:
    files = {
        "Sources/M/Box.swift": "struct Box {\n  init(_ v: Int) {}\n}\n",
        "Sources/M/Ext.swift": "extension Box {\n  func wrap(_ o: Sink) { o.put(.init(1)) }\n}\n",
    }
    got = {(dst, conf) for _, dst, conf in calls(tmp_path, files)}
    assert got == {("Sources/M/Box.swift::Box.init", 0.5)}


def test_swift_self_assigned_dot_init_stays_certain(tmp_path: Path) -> None:
    files = {
        "Sources/M/Box.swift": "struct Box {\n  init(_ v: Int) {}\n}\n",
        "Sources/M/Ext.swift": "extension Box {\n  mutating func reset() { self = .init(0) }\n}\n",
    }
    assert "Sources/M/Box.swift::Box.init" in sure(calls(tmp_path, files))


def test_cpp_member_below_a_friend_class_line_is_no_friend(tmp_path: Path) -> None:
    files = {
        "a.h": "class A {\n  friend class B;\n  void swap(A& o) {}\n};\n",
        "b.cc": '#include "a.h"\nvoid f(int x, int y) { swap(x, y); }\n',
    }
    assert not sure(calls(tmp_path, files))


def test_cpp_friend_named_on_a_line_of_its_own_is_reached(tmp_path: Path) -> None:
    files = {
        "a.h": "class A {\n  friend int\n  helper(const A&) { return 1; }\n};\n",
        "b.cc": '#include "a.h"\nint f(A a) { return helper(a); }\n',
    }
    assert "a.h::A.helper" in sure(calls(tmp_path, files))


def test_java_method_named_like_its_class_is_called(tmp_path: Path) -> None:
    files = {
        "a/Foo.java": "package a;\nclass Foo { void Foo() {} }\n",
        "a/U.java": "package a;\nclass U { void f(Foo x) { x.Foo(); } }\n",
    }
    assert "a/Foo.java::Foo.Foo" in {dst for _, dst, _ in calls(tmp_path, files)}


@pytest.mark.parametrize(
    "name, base, caller",
    [
        (
            "a.java",
            "class Base { void p() {} }\n",
            "class C extends Base { void f() { this.p(); p(); } }\n",
        ),
        (
            "a.cs",
            "class Base { public void p() {} }\n",
            "class C : Base { void F() { this.p(); p(); } }\n",
        ),
    ],
    ids=["java", "csharp"],
)
def test_inherited_method_called_both_ways_is_the_base_one(
    tmp_path: Path, name: str, base: str, caller: str
) -> None:
    other = "class Other { public void p() {} }\n"
    got = calls(tmp_path, {"B" + name: base, "C" + name: caller + other})
    assert got == {("C" + name, "B" + name + "::Base.p", 1.0)}


def test_one_js_function_assigned_twice_under_one_name_is_one_candidate(tmp_path: Path) -> None:
    source = "function P() {}\nexports.ping = P.prototype.ping = function () {};\n"
    (tmp_path / "r.js").write_text(source, encoding="utf-8")
    (tmp_path / "u.js").write_text("function g(x) { x.ping(); }\n", encoding="utf-8")
    edges = [e for e in build(tmp_path, jobs=1).edges if e["type"] == "CALLS"]
    assert [e["candidate_count"] for e in edges] == [1]


@pytest.mark.parametrize("path", ["store::open", "crate::store::open"])
def test_rust_module_path_call_is_no_call_of_a_same_named_method(tmp_path: Path, path: str) -> None:
    files = {
        "src/lib.rs": "mod store;\nmod a;\n",
        "src/store.rs": "pub fn open() {}\n",
        "src/a.rs": "use crate::store;\npub struct C;\nimpl C { pub fn open(&self) {} }\n"
        f"pub fn start() {{ {path}(); }}\n",
    }
    assert calls(tmp_path, files) == {("src/a.rs", "src/store.rs::open", 1.0)}


def test_rust_std_path_call_is_external_even_inside_a_same_named_method(tmp_path: Path) -> None:
    source = (
        "use std::{fs, mem};\npub struct C { b: Vec<u8> }\nimpl C {\n"
        "  pub fn read(&self) {}\n"
        "  pub fn take(&mut self) -> Vec<u8> { mem::take(&mut self.b) }\n}\n"
        'pub fn a() { fs::read("x"); std::fs::read("x"); }\n'
    )
    assert calls(tmp_path, {"src/lib.rs": source}) == set()


@pytest.mark.parametrize("alias", ["", "st "], ids=["plain", "alias"])
def test_go_package_call_beside_a_same_named_method_keeps_the_function(
    tmp_path: Path, alias: str
) -> None:
    head = alias.strip() or "store"
    files = {
        "go.mod": "module x\n",
        "store/s.go": "package store\nfunc Open() {}\n",
        "a.go": f'package x\nimport {alias}"x/store"\ntype C struct{{}}\n'
        f"func (c *C) Open() {{}}\nfunc Start() {{ {head}.Open() }}\n",
    }
    assert ("a.go", "store/s.go::Open", 0.5) in calls(tmp_path, files)


@pytest.mark.parametrize(
    "body",
    [
        'pub fn a() { std::fs::read("x"); std::io::stdout(); }\n',
        'use std::{fs, io::{self, Write}};\npub fn a() { fs::read("x"); io::stdout(); }\n',
    ],
    ids=["full-path", "grouped-use"],
)
def test_rust_std_path_call_never_binds_a_repo_function(tmp_path: Path, body: str) -> None:
    files = {
        "src/lib.rs": "mod util;\n" + body,
        "src/util.rs": "pub fn read() {}\npub fn stdout() {}\n",
    }
    assert calls(tmp_path, files) == set()


def test_rust_module_path_call_skips_a_same_file_namesake(tmp_path: Path) -> None:
    files = {
        "src/lib.rs": "mod store;\npub fn open() {}\npub fn start() { store::open() }\n",
        "src/store.rs": "pub fn open() {}\n",
    }
    assert calls(tmp_path, files) == {("src/lib.rs", "src/store.rs::open", 1.0)}
