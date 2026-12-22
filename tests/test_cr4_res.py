"""Builtin and receiver-aware call resolution: no wrong confidence-1.0 CALLS edges."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.graph import build

pytest.importorskip("tree_sitter_language_pack")


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str, float]]:
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return {
        (e["src"].rpartition("::")[2], e["dst"].rpartition("::")[2], e["confidence"])
        for e in build(root).edges
        if e["type"] == "CALLS"
    }


def _certain(calls: set[tuple[str, str, float]]) -> set[tuple[str, str]]:
    return {(s, d) for s, d, c in calls if c == 1.0}


def test_csharp_chained_call_is_not_the_callers_own_method(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "C.cs": "public class Config { public Config Sink() { return this; } "
            "public void Create() {} }\n",
            "T.cs": "public class Tests {\n static void Create() {}\n"
            " void Run() { new Config().Sink().Create(); }\n void Bare() { Create(); }\n}\n",
        },
    )
    assert ("Tests.Run", "Tests.Create") not in {(s, d) for s, d, _ in calls}
    assert ("Tests.Bare", "Tests.Create") in _certain(calls)


def test_typed_receiver_of_own_class_stays_certain(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "A.java": "class A {\n boolean same() { return true; }\n"
            " void run(A other) { other.same(); }\n}\n"
        },
    )
    assert ("A.run", "A.same") in _certain(calls)


def test_php_bare_call_never_binds_a_method(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Utils.php": "<?php\nclass Utils { static function substr($s) {} }\n",
            "F.php": "<?php\nfunction helper() {}\n"
            "class F { function substr($m) { helper(); return substr($m, 0); } }\n",
        },
    )
    assert {(s, d) for s, d, _ in calls} == {("F.substr", "helper")}


def test_kotlin_stdlib_call_binds_only_own_class_or_bases(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "D.kt": "class DateTester { fun check() {} }\n",
            "S.kt": "open class Base { fun require() {} }\n"
            "class Sink : Base() { fun write() { check(true); require() } }\n",
        },
    )
    assert {(s, d) for s, d, _ in calls} == {("Sink.write", "Base.require")}


def test_cpp_std_call_is_external(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "a.cc": "namespace detail { int move(int a) { return a; } }\n"
            "int run(int a) { return std::move(a); }\n"
        },
    )
    assert not calls


def test_ruby_constant_receiver_binds_only_in_that_class(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "b.rb": "class Base\n  def self.new(app = nil)\n  end\n"
            "  def call(ts)\n    IndifferentHash.new\n    ts.length\n  end\nend\n"
            "class Child < Base\n  def go\n    Child.new\n  end\nend\n",
            "j.rb": "class Jar\n  def length\n  end\nend\n",
        },
    )
    assert _certain(calls) == {("Child.go", "Base.new")}


def test_kotlin_class_initializer_and_nested_class_stay_bound(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "E.kt": "class Executor {\n val pool = factory()\n fun factory() = 1\n"
            " class Source\n fun open() = Source()\n}\n"
        },
    )
    assert {("Executor", "Executor.factory"), ("Executor.open", "Executor.Source")} <= _certain(
        calls
    )


def test_self_rooted_fluent_chain_is_kept_as_a_guess(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "A.php": "<?php\nclass A { function a() { return $this; } function b() {}\n"
            "function run() { $this->a()->b(); } }\n",
            "B.php": "<?php\nclass B { function b() {} }\n",
        },
    )
    assert ("A.run", "A.b", 0.2) in calls


def test_cpp_constructor_call_is_one_edge_to_the_class(tmp_path):
    """`Point(2)` with out-of-line constructors: one 1.0 edge to the class, not a 3-way split."""
    from repo2graph.graph import build

    (tmp_path / "p.h").write_text(
        "class Point {\npublic:\n  Point(int x);\n  Point();\n  int x;\n};\n"
        "Point::Point(int x) : x(x) {}\nPoint::Point() : x(0) {}\n",
        encoding="utf8",
    )
    (tmp_path / "u.cpp").write_text(
        '#include "p.h"\nint use() { Point q = Point(2); return q.x; }\n', encoding="utf8"
    )
    g = build(str(tmp_path))
    calls = [(e["dst"], e.get("confidence")) for e in g.edges if e.get("type") == "CALLS"]
    assert calls == [("sym:p.h::Point", 1.0)]
