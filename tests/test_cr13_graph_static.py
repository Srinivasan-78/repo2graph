"""R13 graph-static: a name binds only what the source can reach from where it is written."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repo2graph.graph import build


def calls(root: Path, files: dict[str, str], etype: str = "CALLS") -> set[tuple[str, str, float]]:
    """(calling file, target as `path::qualname`, confidence) of every `etype` edge."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {
        (
            e["src"][4:].split("::")[0],
            re.sub(r"@L\d+$", "", e["dst"][4:]),
            e["confidence"],
        )
        for e in build(root, jobs=1).edges
        if e["type"] == etype and e["dst"].startswith("sym:")
    }


def sure(edges: set[tuple[str, str, float]]) -> set[str]:
    return {dst for _, dst, conf in edges if conf == 1.0}


# GS-1: a bare call never reaches a member or nested type of an unrelated class.
MEMBER = {
    "java": (
        "package c;\npublic class Decoy { public void inh(){} public static class Nest {} }\n",
        "package a;\nclass Child {\n  void m1() { inh(); }\n  void m2() { new Nest(); }\n}\n",
    ),
    "kt": (
        "package c\nclass Decoy { fun inh(){}\n class Nest }\n",
        "package a\nclass Child {\n  fun m1() { inh() }\n  fun m2() { Nest() }\n}\n",
    ),
    "cs": (
        "namespace C { public class Decoy { public void inh(){} public class Nest {} } }\n",
        "using C;\nclass Child {\n  void m1() { inh(); }\n  void m2() { new Nest(); }\n"
        "  void m3() { Nest.Go(); }\n}\n",
    ),
    "scala": (
        "package c\nclass Decoy { def inh(): Unit = ()\n class Nest }\n",
        "package a\nclass Child {\n  def m1() = { inh() }\n  def m2() = { new Nest() }\n}\n",
    ),
    "swift": (
        "class Decoy { func inh(){}\n class Nest {} }\n",
        "class Child {\n  func m1() { inh() }\n  func m2() { _ = Nest() }\n}\n",
    ),
    "cpp": (
        "class Decoy { public: void inh(){}\n struct Nest {}; };\n",
        "class Child {\n  void m1() { inh(); }\n  void m2() { new Nest(); }\n};\n",
    ),
}


@pytest.mark.parametrize("ext", MEMBER)
def test_bare_name_skips_unrelated_member(tmp_path: Path, ext: str) -> None:
    decoy, child = MEMBER[ext]
    edges = calls(tmp_path, {f"c/Decoy.{ext}": decoy, f"a/Child.{ext}": child})
    assert not sure(edges)


@pytest.mark.parametrize(
    "files, target",
    [
        (  # inherited, through a chain
            {
                "z/Zed.java": "package z;\npublic class Zed { public void inh(){} }\n",
                "a/Mid.java": "package a;\nimport z.Zed;\npublic class Mid extends Zed {}\n",
                "a/Child.java": "package a;\nclass Child extends Mid { void m() { inh(); } }\n",
            },
            "z/Zed.java::Zed.inh",
        ),
        (  # outer class
            {
                "a/Outer.java": "package a;\nclass Outer { void inh(){}\n"
                "  class In { void y() { inh(); } } }\n"
            },
            "a/Outer.java::Outer.inh",
        ),
        (  # static import
            {
                "b/S.java": "package b;\npublic class S { public static void inh(){} }\n",
                "a/A.java": "package a;\nimport static b.S.inh;\nclass A { void m(){ inh(); } }\n",
            },
            "b/S.java::S.inh",
        ),
        (  # imported nested type
            {
                "b/B.java": "package b;\npublic class B { public static class Inner {} }\n",
                "a/A.java": "package a;\nimport b.B.Inner;\nclass A { void m(){ new Inner(); } }\n",
            },
            "b/B.java::B.Inner",
        ),
        (  # anonymous subclass
            {
                "b/Base.java": "package a;\npublic class Base { public void inh(){} }\n",
                "a/A.java": "package a;\nclass A { void m(){\n"
                "  new Base(){ void run(){ inh(); } };\n } }\n",
            },
            "b/Base.java::Base.inh",
        ),
        (  # using static
            {
                "b/S.cs": "namespace B { public static class S { public static void Util(){} } }\n",
                "a/A.cs": "using static B.S;\nclass A { void M() { Util(); } }\n",
            },
            "b/S.cs::S.Util",
        ),
        (  # Scala object import
            {
                "b/O.scala": "package b\nobject Obj { def member(): Unit = () }\n",
                "a/A.scala": "package a\nimport b.Obj.member\nclass A { def m() = member() }\n",
            },
            "b/O.scala::Obj.member",
        ),
        (  # Swift extension in another file
            {
                "Sources/A/E.swift": "extension Child { func inh() {} }\n",
                "Sources/A/A.swift": "class Child { func m() { inh() } }\n",
            },
            "Sources/A/E.swift::Child.inh",
        ),
        (  # C++ out-of-line method calling a member declared in the header
            {
                "t.hpp": "class T { public: void run(); void inh(){} };\n",
                "t.cpp": '#include "t.hpp"\nvoid T::run() { inh(); }\n',
            },
            "t.hpp::T.inh",
        ),
    ],
)
def test_reachable_member_kept(tmp_path: Path, files: dict[str, str], target: str) -> None:
    assert target in {dst for _, dst, _ in calls(tmp_path, files)}


def test_member_under_external_base_is_kept_but_unsure(tmp_path: Path) -> None:
    edges = calls(
        tmp_path,
        {
            "c/D.java": "package c;\npublic class D { public void inh(){} }\n",
            "a/A.java": "package a;\nclass A extends android.Activity { void m(){ inh(); } }\n",
        },
    )
    assert {(dst, conf < 1) for _, dst, conf in edges} == {("c/D.java::D.inh", True)}


# GS-2 / GD13-1: an explicit import of an external name claims it.
EXTERNAL = {
    "java": (
        "c/Decoy.java",
        "package c;\npublic class Builder {}\n",
        "a/A.java",
        "package a;\nimport com.ext.Builder;\nclass A { void m(){ new Builder(); } }\n",
    ),
    "kotlin": (
        "c/Decoy.kt",
        "package c\nfun deflate() {}\n",
        "a/A.kt",
        "package a\nimport platform.zlib.deflate\nfun m() { deflate() }\n",
    ),
    "scala": (
        "c/Decoy.scala",
        "package c\nclass Builder\n",
        "a/A.scala",
        "package a\nimport com.ext.Builder\nclass A { def m() = new Builder() }\n",
    ),
    "csharp": (
        "c/Decoy.cs",
        "namespace C { public class Builder {} }\n",
        "a/A.cs",
        "using Builder = Ext.Lib.Builder;\nclass A { void M() { new Builder(); } }\n",
    ),
    "rust": (
        "src/c/decoy.rs",
        "pub fn deflate() {}\n",
        "src/a/a.rs",
        "use flate2::deflate;\nfn m() { deflate(); }\n",
    ),
    "cpp": (
        "c/decoy.cpp",
        "namespace nc { void sort() {} }\n",
        "a/a.cpp",
        "#include <algorithm>\nusing std::sort;\nvoid m() { sort(); }\n",
    ),
    "php": (
        "src/Lib/Client.php",
        "<?php\nnamespace App\\Lib;\nclass Client { public static function make() {} }\n",
        "src/Web/U.php",
        "<?php\nnamespace App\\Web;\nuse Vendor\\Pkg\\Client;\n"
        "class U { function run() { Client::make(); } }\n",
    ),
    "typescript": (
        "lib/client.ts",
        "export class Client { send() {} }\n",
        "web/u.ts",
        "import { Client } from 'pg';\nexport function run() { new Client().send(); }\n",
    ),
    "ruby": (
        "lib/a.rb",
        "class Client\n  def self.make\n  end\nend\n",
        "lib/u.rb",
        "class U\n  def run\n    Ext::Client.make\n  end\nend\n",
    ),
}


@pytest.mark.parametrize("lang", EXTERNAL)
def test_external_import_claims_the_name(tmp_path: Path, lang: str) -> None:
    decoy, decoy_text, caller, text = EXTERNAL[lang]
    assert not sure(calls(tmp_path, {decoy: decoy_text, caller: text}))


def test_external_base_is_no_inherits(tmp_path: Path) -> None:
    files = {
        "src/Lib/Model.php": "<?php\nnamespace App\\Lib;\nclass Model {}\n",
        "src/Web/U.php": "<?php\nnamespace App\\Web;\nuse Vendor\\Orm\\Model;\n"
        "class U extends Model {}\n",
    }
    assert not calls(tmp_path, files, "INHERITS")


def test_repo_import_still_binds(tmp_path: Path) -> None:
    files = {
        "src/Lib/Client.php": "<?php\nnamespace App\\Lib;\n"
        "class Client { public static function make() {} }\n",
        "src/Web/U.php": "<?php\nnamespace App\\Web;\nuse App\\Lib\\Client;\n"
        "class U { function run() { Client::make(); } }\n",
        "b/util/D.kt": "package b.util\nfun helper() {}\n",
        "a/A.kt": "package a\nimport b.util.helper as h\nfun m() { h() }\n",
    }
    assert {"src/Lib/Client.php::Client.make", "b/util/D.kt::helper"} <= sure(
        calls(tmp_path, files)
    )


# GS-3: what another file cannot see.
HIDDEN = {
    "c": ("c/d.c", "static void sec(void) {}\n", "a/a.c", "void m(void) { sec(); }\n"),
    "anonymous": ("c/d.cpp", "namespace { void sec() {} }\n", "a/a.cpp", "void m() { sec(); }\n"),
    "go": ("c/d.go", "package c\nfunc sec() {}\n", "a/a.go", "package a\nfunc m() { sec() }\n"),
    "rust": ("src/c/d.rs", "fn sec() {}\n", "src/a/a.rs", "fn m() { sec(); }\n"),
    "kotlin": (
        "c/D.kt",
        "package c\nprivate fun sec() {}\n",
        "c/A.kt",
        "package c\nfun m() { sec() }\n",
    ),
    "swift": ("c/D.swift", "fileprivate func sec() {}\n", "c/A.swift", "func m() { sec() }\n"),
}


@pytest.mark.parametrize("lang", HIDDEN)
def test_private_to_its_file(tmp_path: Path, lang: str) -> None:
    decoy, decoy_text, caller, text = HIDDEN[lang]
    assert not calls(tmp_path, {decoy: decoy_text, caller: text})


@pytest.mark.parametrize(
    "files, target",
    [
        (
            {
                "d.h": "static inline void sec(void) {}\n",
                "a.c": '#include "d.h"\nvoid m() { sec(); }\n',
            },
            "d.h::sec",
        ),
        (
            {"d.c": "static void sec(void) {}\n", "a.c": '#include "d.c"\nvoid m() { sec(); }\n'},
            "d.c::sec",
        ),
        (
            {
                "p/d.go": "package p\nfunc sec() {}\n",
                "p/a_test.go": "package p\nfunc m() { sec() }\n",
            },
            "p/d.go::sec",
        ),
        (
            {"src/foo.rs": "fn sec() {}\nmod tests;\n", "src/foo/tests.rs": "fn m() { sec(); }\n"},
            "src/foo.rs::sec",
        ),
        (
            {"src/lib.rs": "pub(crate) fn sec() {}\nmod a;\n", "src/a.rs": "fn m() { sec(); }\n"},
            "src/lib.rs::sec",
        ),
    ],
)
def test_visible_private_kept(tmp_path: Path, files: dict[str, str], target: str) -> None:
    assert target in {dst for _, dst, _ in calls(tmp_path, files)}


# GS-4 / GD13-4: a declared receiver type narrows.
TYPED = {
    "java": {
        "b/B.java": "package b;\npublic class B { public void zap(){} }\n",
        "c/D.java": "package c;\npublic class D { public void zap(){} }\n",
        "a/A.java": "package a;\nimport b.B;\nclass A { void m(B b){ b.zap(); } }\n",
    },
    "rs": {
        "src/b.rs": "pub struct B;\nimpl B { pub fn zap(&self) {} }\n",
        "src/c.rs": "pub struct D;\nimpl D { pub fn zap(&self) {} }\n",
        "src/a.rs": "use crate::b::B;\nfn m(b: &B) { b.zap(); }\n",
    },
    "php": {
        "a/B.php": "<?php\nclass B { function zap() {} }\n",
        "a/D.php": "<?php\nclass D { function zap() {} }\n",
        "a/A.php": "<?php\nclass A { function m() { $x = new B(); $x->zap(); } }\n",
    },
    "rb": {
        "a/b.rb": "class B\n  def zap\n  end\nend\n",
        "a/d.rb": "class D\n  def zap\n  end\nend\n",
        "a/a.rb": "class A\n  def m\n    x = B.new\n    x.zap\n  end\nend\n",
    },
}


@pytest.mark.parametrize("lang", TYPED)
def test_declared_type_narrows(tmp_path: Path, lang: str) -> None:
    zaps = {(dst, conf) for _, dst, conf in calls(tmp_path, TYPED[lang]) if dst.endswith("zap")}
    assert [dst.split("::")[1] for dst, conf in zaps] == ["B.zap"]
    assert {conf for _, conf in zaps} == {1.0}


@pytest.mark.parametrize(
    "files",
    [
        {
            "p/i.go": "package p\ntype I interface { Zap() }\nfunc M(x I) { x.Zap() }\n",
            "p/b.go": "package p\ntype B struct{}\nfunc (B) Zap() {}\n",
        },
        {
            "I.java": "public interface I { void Zap(); }\n",
            "B.java": "public class B implements I { public void Zap(){} }\n",
            "A.java": "class A { void m(I x){ x.Zap(); } }\n",
        },
    ],
)
def test_implementations_kept(tmp_path: Path, files: dict[str, str]) -> None:
    assert any(dst.endswith("B.Zap") for _, dst, _ in calls(tmp_path, files))


# GS-5, GS-6, GS-7: edges that were missing.
def test_scala_new_is_a_call(tmp_path: Path) -> None:
    files = {"A.scala": "class B(i: Int)\nclass A { def a() = new B(1) }\n"}
    assert "A.scala::B" in sure(calls(tmp_path, files))


@pytest.mark.parametrize(
    "ext, base, child",
    [
        (
            "cs",
            "namespace A { public class Base { public void Inh(){} } }\n",
            "namespace A { class Child : Base { void M() { Inh(); }\n void N() { base.Inh(); } } }\n",
        ),
        (
            "scala",
            "package a\nclass Base { def Inh(): Unit = () }\n",
            "package a\nclass Child extends Base { def m() = Inh()\n def n() = super.Inh() }\n",
        ),
        (
            "swift",
            "class Base { func Inh() {} }\n",
            "class Child: Base { func m() { Inh() }\n func n() { super.Inh() } }\n",
        ),
    ],
)
def test_common_base_name_is_inherited(tmp_path: Path, ext: str, base: str, child: str) -> None:
    decoy = {
        "cs": "namespace C { public class D { public void Inh(){} } }\n",
        "scala": "package c\nclass D { def Inh(): Unit = () }\n",
        "swift": "class D { func Inh() {} }\n",
    }[ext]
    files = {f"a/Base.{ext}": base, f"a/Child.{ext}": child, f"c/D.{ext}": decoy}
    edges = calls(tmp_path, files)
    assert {(dst, conf) for _, dst, conf in edges} == {(f"a/Base.{ext}::Base.Inh", 1.0)}


def test_kotlin_import_alias(tmp_path: Path) -> None:
    files = {
        "b/util/B.kt": "package b.util\nfun other() {}\n",
        "a/A.kt": "package a\nimport b.util.other as renamed\nfun m() { renamed() }\n",
    }
    assert "b/util/B.kt::other" in sure(calls(tmp_path, files))
