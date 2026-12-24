"""R13 graph-static: a name binds only what the source can reach from where it is written."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repo2graph.graph import build


def calls(
    root: Path, files: dict[str, str], etype: str = "CALLS", newline: str | None = None
) -> set[tuple[str, str, float]]:
    """(calling file, target as `path::qualname`, confidence) of every `etype` edge."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline=newline)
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


def lines(*body: str) -> str:
    return "".join(f"{line}\n" for line in body)


PHP_A = lines(
    "<?php",
    "namespace App\\Lib;",
    "class A {",
    "    public function m() {}",
    "    public static function s() {}",
    "    public static function make(): A { return new A(); }",
    "}",
)
PHP_Z = lines(
    "<?php",
    "namespace App\\Other;",
    "class Z {",
    "    public function m() {}",
    "    public static function s() {}",
    "}",
)


@pytest.mark.parametrize(
    "use, member",
    [
        ("", "private \\App\\Lib\\A $x;\n    function run() { $this->x->m(); }"),
        ("use App\\Lib;", "function run(Lib\\A $x) { $x->m(); }"),
        ("use App\\Lib;", "function run() { (new Lib\\A())->m(); }"),
        ("use App\\Lib;", "function run() { $x = Lib\\A::make(); $x->m(); }"),
        ("use App\\Lib\\A as B;", "function run(B $x) { $x->m(); }"),
        ("use App\\Lib\\A;", "function run($x) { if ($x instanceof A) { $x->m(); } }"),
        ("use App\\Lib\\A;", "function run($x) { assert($x instanceof A); $x->m(); }"),
        ("", "function run() { \\App\\Lib\\A::s(); }"),
    ],
)
@pytest.mark.parametrize("decoy", [True, False])
def test_php_receiver_type_picks_the_method(
    tmp_path: Path, use: str, member: str, decoy: bool
) -> None:
    files = {
        "app/Lib/A.php": PHP_A,
        "app/Web/U.php": lines(
            "<?php", "namespace App\\Web;", use, "class U {", f"    {member}", "}"
        ),
    }
    if decoy:
        files["app/Other/Z.php"] = PHP_Z
    edges = calls(tmp_path, files)
    want = "A.s" if "::s()" in member else "A.m"
    assert f"app/Lib/A.php::{want}" in sure(edges)
    assert not any("::Z." in dst for _, dst, _ in edges)


def test_php_instanceof_does_not_type_the_other_branch(tmp_path: Path) -> None:
    files = {
        "a/A.php": "<?php\nclass A {\n    function m() {}\n}\n",
        "a/Z.php": "<?php\nclass Z {\n    function m() {}\n}\n",
        "a/U.php": "<?php\nfunction run($x) {\n    if ($x instanceof A) {\n        return 1;\n"
        "    }\n    $x->m();\n}\n",
    }
    assert {dst.split("::")[1] for _, dst, _ in calls(tmp_path, files)} == {"A.m", "Z.m"}


RB = {
    "lib/a.rb": "class A\n  def m\n  end\n  def self.s\n  end\nend\n",
    "lib/z.rb": "class Z\n  def m\n  end\n  def self.s\n  end\nend\n",
}


@pytest.mark.parametrize(
    "body, target",
    [
        ("  def run\n    x = A.new\n    x.m\n  end\n", "A.m"),
        ("  def run\n    A.new().m()\n  end\n", "A.m"),
        ("  def initialize\n    @a = A.new\n  end\n  def run\n    @a.m\n  end\n", "A.m"),
        ("  def a\n    @a ||= A.new\n  end\n  def run\n    a.m\n  end\n", "A.m"),
        ("  X = A.new\n  def run\n    X.m\n  end\n", "A.m"),
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_ruby_receiver_type_picks_the_method(
    tmp_path: Path, body: str, target: str, newline: str
) -> None:
    files = {**RB, "app/u.rb": f"class U\n{body}end\n"}
    edges = calls(tmp_path, files, newline=newline)
    assert {(dst, conf) for _, dst, conf in edges if dst.endswith(".m")} == {
        (f"lib/a.rb::{target}", 1.0)
    }


def test_ruby_memoised_reader_in_a_crlf_file(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    body = "class U\r\n  def a\r\n    @a ||= A.new\r\n  end\r\n  def run\r\n    a.m\r\n  end\r\nend\r\n"
    (tmp_path / "app" / "u.rb").write_bytes(body.encode())
    edges = calls(tmp_path, RB)
    assert {(dst, conf) for _, dst, conf in edges if dst.endswith(".m")} == {("lib/a.rb::A.m", 1.0)}


def test_ruby_self_class_and_lexical_constant(tmp_path: Path) -> None:
    files = {
        **RB,
        "app/u.rb": "class U < A\n  def run\n    self.class.s\n  end\nend\n",
        "app/p.rb": "module P\n  class Q\n    def self.t\n    end\n  end\n  class R\n"
        "    def run\n      Q.t\n    end\n  end\nend\n",
        "app/q.rb": "class Q\n  def self.t\n  end\nend\n",
    }
    edges = calls(tmp_path, files)
    assert {("app/u.rb", "lib/a.rb::A.s", 1.0), ("app/p.rb", "app/p.rb::P.Q.t", 1.0)} <= edges
    assert not any(dst in ("lib/z.rb::Z.s", "app/q.rb::Q.t") for _, dst, _ in edges)


def test_guessed_type_takes_no_candidate_away(tmp_path: Path) -> None:
    files = {
        **RB,
        "lib/u.rb": "class U\n  def initialize(dep)\n    @a = dep\n  end\n  def d\n"
        "    @a = A.new\n  end\n  def g\n    @a.m\n  end\nend\n",
    }
    assert {dst.split("::")[1] for _, dst, _ in calls(tmp_path, files)} >= {"A.m", "Z.m"}


def test_two_typed_receivers_in_one_function(tmp_path: Path) -> None:
    files = {
        "A.java": "class A { void m(){} }\n",
        "Z.java": "class Z { void m(){} }\n",
        "U.java": "class U { void run(){ A x = new A(); x.m(); var y = new A(); y.m(); } }\n",
    }
    assert {(dst, conf) for _, dst, conf in calls(tmp_path, files) if dst.endswith(".m")} == {
        ("A.java::A.m", 1.0)
    }


@pytest.mark.parametrize(
    "caller",
    [
        "use Illuminate\\Database;\nfunction f() { $c = new Database\\Eloquent\\Model(); }\n",
        "function f() { $c = new \\Vendor\\Pkg\\Model(); $c->save(); }\n",
        "function f() { $c = new \\Model(); $c->save(); }\n",
        "function f() { \\Vendor\\helper(); }\n",
    ],
)
def test_php_written_external_name(tmp_path: Path, caller: str) -> None:
    files = {
        "app/Models/Model.php": "<?php\nnamespace App\\Models;\n"
        "class Model {\n    function save() {}\n}\nfunction helper() {}\n",
        "app/u.php": f"<?php\nnamespace App\\Web;\n{caller}",
    }
    assert not sure(calls(tmp_path, files))


@pytest.mark.parametrize("ext", ["js", "ts"])
@pytest.mark.parametrize(
    "src",
    [
        "const Client = require('pg');\nexport function run() { Client.create(); }\n",
        "import * as S from '@sentry/node';\nexport function run() { new S.Client(); }\n",
    ],
)
def test_js_external_binding(tmp_path: Path, ext: str, src: str) -> None:
    files = {
        f"lib/client.{ext}": "export class Client { static create() {} }\n",
        f"web/u.{ext}": src,
    }
    assert not sure(calls(tmp_path, files))


def test_ruby_external_mixin(tmp_path: Path) -> None:
    files = {
        "lib/a.rb": "module M\n  def mm\n  end\nend\n",
        "app/u.rb": "class U\n  include Ext::M\n  def run\n    self.mm\n  end\nend\n",
    }
    assert not sure(calls(tmp_path, files))


def test_scala_package_object_member_is_bare(tmp_path: Path) -> None:
    files = {
        "a/package.scala": "package object a { def f(): Unit = () }\n",
        "a/U.scala": "package a\nclass U { def g() = f() }\n",
    }
    assert "a/package.scala::a.f" in sure(calls(tmp_path, files))


@pytest.mark.parametrize(
    "files",
    [
        {
            "z/z.php": "<?php\nnamespace Z;\nclass Client {\n    static function build() {}\n}\n",
            "app/u.php": "<?php\nnamespace App;\nclass U extends \\Vendor\\Client {\n"
            "    function run() { $this->build(); parent::build(); static::build(); }\n}\n",
        },
        {
            "z/z.rb": "class Base\n  def self.build\n  end\nend\n",
            "app/u.rb": "class U < ActiveRecord::Base\n  def run\n    self.class.build\n"
            "    U.build\n  end\nend\n",
        },
    ],
)
def test_own_call_under_external_base_is_unsure(tmp_path: Path, files: dict[str, str]) -> None:
    assert not sure(calls(tmp_path, files))


@pytest.mark.parametrize(
    "src",
    [
        "import {Client} from 'vendor';\nexport function run() { Client.build(); }\n",
        "import {Client} from 'vendor';\nexport class E extends Client {}\n",
        "import Client from 'vendor';\nexport function run() { new Client().build(); }\n",
    ],
)
def test_js_external_import_namesake(tmp_path: Path, src: str) -> None:
    files = {"lib/z.js": "export class Client { static build() {} }\n", "app/u.js": src}
    assert not sure(calls(tmp_path, files))
    assert not calls(tmp_path, files, "INHERITS")


def test_csharp_conditional_call_keeps_its_receiver(tmp_path: Path) -> None:
    files = {
        "a/Log.cs": "namespace A { class Log { public void Persist(){} public Log Next() => this; } }\n",
        "a/U.cs": "namespace A { class U { Log log; void M() { log?.Persist(); } } }\n",
        "a/V.cs": "namespace A { class V { Log log; void M() { log?.Next()?.Persist(); } } }\n",
    }
    edges = calls(tmp_path, files)
    assert ("a/U.cs", "a/Log.cs::Log.Persist", 1.0) in edges
    assert any(src == "a/V.cs" and dst.endswith("Log.Persist") for src, dst, _ in edges)


def test_inherited_from_same_named_generic_classes_is_one_call(tmp_path: Path) -> None:
    files = {
        "a/Database.cs": "class Database {\n  public class Table<T, TId> {\n"
        "    public void Names(){}\n  }\n  public class Table<T> : Table<T, int> {}\n}\n",
        "a/Compact.cs": "class Compact : Database {\n  public class Small<T> : Table<T> {\n"
        "    void M() { Names(); }\n  }\n}\n",
    }
    assert [conf for _, dst, conf in calls(tmp_path, files) if dst.endswith("Names")] == [1.0]


def test_kotlin_class_with_private_members_is_not_private(tmp_path: Path) -> None:
    files = {
        "h/Sha.kt": "package x.internal\ninternal class Sha {\n  private var n = 0L\n"
        "  private val words = IntArray(16)\n}\n",
        "a/B.kt": "package x\nimport x.internal.Sha\nfun m() { Sha() }\n",
    }
    assert "h/Sha.kt::Sha" in sure(calls(tmp_path, files))


def test_kotlin_imported_extension_is_called_bare(tmp_path: Path) -> None:
    files = {
        "h/E.kt": "package x.internal\ninternal fun Bytes.commonArray() = data\n",
        "a/B.kt": "package x\nimport x.internal.commonArray\nclass Bytes {\n"
        "  fun array() = commonArray()\n}\n",
    }
    assert "h/E.kt::Bytes.commonArray" in sure(calls(tmp_path, files))


def test_extension_of_an_external_type_keeps_its_receiver(tmp_path: Path) -> None:
    files = {
        "h/E.kt": "package x\nimport java.lang.reflect.Type\nfun Type.canon(): Type = this\n",
        "a/B.kt": "package x\nimport java.lang.reflect.Type\nfun m(t: Type) { t.canon() }\n",
    }
    assert "h/E.kt::Type.canon" in sure(calls(tmp_path, files))


def test_swift_leading_dot_call_is_not_a_bare_call(tmp_path: Path) -> None:
    files = {
        "E.swift": "struct Endpoint {\n  static func delay(_ n: Int) -> Endpoint { Endpoint() }\n}\n",
        "T.swift": "final class T {\n  func m() { session.request(.delay(1)) }\n}\n",
    }
    assert "E.swift::Endpoint.delay" in sure(calls(tmp_path, files))


def test_kotlin_extension_receiver_named_only_by_a_declaration(tmp_path: Path) -> None:
    files = {
        "h/A.kt": "package x\nclass Buffer {\n  class Cursor {\n    fun seek(n: Long) = n\n  }\n}\n",
        "h/B.kt": "package x.internal\nimport x.Buffer\n"
        "internal fun Buffer.seek(n: Long) = n\n"
        "internal fun Cursor.next() = seek(0L)\n",
    }
    assert "h/B.kt::Buffer.seek" not in sure(calls(tmp_path, files))


_GO_TWO_NEWS = {
    "go.mod": "module x\n",
    "a/new.go": "package a\nfunc New() int { return 1 }\n",
    "b/b.go": "package b\nfunc New() int { return 7 }\nfunc Init() {}\n",
}


@pytest.mark.parametrize("name", ["", "c"])
def test_bare_go_call_is_the_own_packages_not_an_imports(tmp_path: Path, name: str) -> None:
    run = (
        f'package a\nimport {name} "x/b"\nfunc Run() int {{ {name or "b"}.Init(); return New() }}\n'
    )
    got = calls(tmp_path, {**_GO_TWO_NEWS, "a/run.go": run})
    assert "a/new.go::New" in sure(got)
    assert "b/b.go::New" not in {target for _, target, _ in got}


def test_go_dot_import_still_brings_bare_names(tmp_path: Path) -> None:
    files = {
        "go.mod": "module x\n",
        "a/run.go": 'package a\nimport (\n\t. "x/pkg/b"\n)\nfunc Run() int { return New() }\n',
        "pkg/b/b.go": "package b\nfunc New() int { return 7 }\n",
    }
    assert "pkg/b/b.go::New" in sure(calls(tmp_path, files))


@pytest.mark.parametrize(
    ("files", "own", "other"),
    [
        (
            {
                "a/Foo.java": "package a;\npublic class Foo { static void go() {} }\n",
                "a/Run.java": "package a;\nimport b.Bar;\nclass Run { void run() { Foo.go(); } }\n",
                "b/Foo.java": "package b;\npublic class Foo { public static void go() {} }\n",
                "b/Bar.java": "package b;\npublic class Bar { }\n",
            },
            "a/Foo.java::Foo.go",
            "b/Foo.java::Foo.go",
        ),
        (
            {
                "a/Foo.java": "package a;\npublic class Foo { static void go() {} }\n",
                "a/Run.java": "package a;\nimport b.Foo;\nclass Run { void run() { Foo.go(); } }\n",
                "b/Foo.java": "package b;\npublic class Foo { public static void go() {} }\n",
            },
            "b/Foo.java::Foo.go",
            "a/Foo.java::Foo.go",
        ),
        (
            {
                "Sources/A/Make.swift": "func assemble() -> Int { 1 }\n",
                "Sources/A/Run.swift": "import B\nfunc run() { assemble() }\n",
                "Sources/B/B.swift": "public func assemble() -> Int { 2 }\n",
            },
            "Sources/A/Make.swift::assemble",
            "Sources/B/B.swift::assemble",
        ),
        (
            {
                "a/new.cc": "namespace a { int New() { return 1; } }\n",
                "a/run.cc": '#include "../b/b.h"\nnamespace a { int New(); int Run() { return New(); } }\n',
                "b/b.h": "namespace b { inline int New() { return 7; } }\n",
            },
            "a/new.cc::a.New",
            "b/b.h::b.New",
        ),
    ],
    ids=["java-same-package", "java-explicit-import", "swift-module", "cpp-namespace"],
)
def test_own_package_beats_another_one(
    tmp_path: Path, files: dict[str, str], own: str, other: str
) -> None:
    got = calls(tmp_path, files)
    assert own in sure(got)
    assert other not in {target for _, target, _ in got}


@pytest.mark.parametrize(
    "run",
    [
        "function f(M $a) { $a->setFmt(); }",
        "class K extends A {\n    function f() { $this->setFmt(); }\n}",
    ],
)
def test_php_trait_method_beats_an_interface_declaration(tmp_path: Path, run: str) -> None:
    head = "<?php\nnamespace X;\n"
    files = {
        "I.php": head + "interface I { public function setFmt(); }\n",
        "T.php": head + "trait T { public function setFmt() {} }\n",
        "A.php": head + "abstract class A implements I {\n    use T;\n}\n",
        "M.php": head + "class M extends A {}\n",
        "R.php": head + run + "\n",
    }
    assert "T.php::T.setFmt" in sure(calls(tmp_path, files))


def test_common_base_name_is_not_another_files_nested_type(tmp_path: Path) -> None:
    files = {
        "Tests/T/A.swift": "struct Throwing {\n  struct Error: Swift.Error {}\n}\n",
        "Tests/T/B.swift": "struct Failure: Error {}\n",
    }
    inherited = calls(tmp_path, files, "INHERITS")
    assert not [t for s, t, _ in inherited if s.endswith("B.swift") and t.endswith("Error")]


def test_jvm_package_qualified_type_beats_an_external_import_of_the_name(tmp_path: Path) -> None:
    files = {
        "a/n/Document.java": "package a.n;\npublic class Document { public void location() {} }\n",
        "a/h/W.java": "package a.h;\nimport org.w3c.dom.Document;\nclass W {\n"
        "  void mine(a.n.Document in) { in.location(); }\n"
        "  void theirs(Document out) { out.location(); }\n}\n",
    }
    calls(tmp_path, files)
    sure = {
        e["src"].split("::")[1].split("@")[0]
        for e in build(tmp_path, jobs=1).edges
        if e["type"] == "CALLS" and e["dst"].startswith("sym:") and e["confidence"] == 1.0
    }
    assert sure == {"W.mine"}


def test_php_return_type_of_a_base_method_under_an_external_ancestor(tmp_path: Path) -> None:
    files = {
        "R.php": "<?php\nnamespace M;\nclass R { public function toArray(): array { return []; } }\n",
        "Z.php": "<?php\nnamespace M;\nclass Z { public function toArray(): array { return []; } }\n",
        "TC.php": "<?php\nnamespace M;\nclass TC extends \\Vendor\\TestCase {\n"
        "  protected function record(): R { return new R(); }\n}\n",
        "T.php": "<?php\nnamespace M;\nclass T extends TC {\n  public function run() {\n"
        "    $m = $this->record();\n    $m->toArray();\n  }\n}\n",
    }
    edges = calls(tmp_path, files)
    assert ("T.php", "R.php::R.toArray", 1.0) in edges
    assert not any(dst == "Z.php::Z.toArray" for _, dst, _ in edges)


def test_kotlin_inherited_call_means_the_actual_of_its_own_source_set(tmp_path: Path) -> None:
    actual = "package a\nactual abstract class FS {\n  actual fun exists(): Boolean = true\n}\n"
    edges = calls(
        tmp_path,
        {
            "common/a/FS.kt": "package a\nexpect abstract class FS {\n  fun exists(): Boolean\n}\n",
            "jvm/a/FS.kt": actual,
            "js/a/FS.kt": actual,
            "jvm/a/J.kt": "package a\nclass J : FS() {\n  fun req() { exists() }\n}\n",
        },
    )
    assert {(dst, conf) for _, dst, conf in edges if dst.endswith(".exists")} == {
        ("jvm/a/FS.kt::FS.exists", 1.0)
    }


def test_a_called_function_literal_is_no_call_named_by_its_body(tmp_path: Path) -> None:
    (tmp_path / "m.go").write_bytes(
        b"package m\r\nfunc run() {\r\n\tdefer func() {\r\n\t\tjson.API = old\r\n\t}()\r\n"
        b"\tfunc() {\r\n\t\ta.b = 1\r\n\t\tstop()\r\n\t}()\r\n}\r\n"
    )
    names = [e["dst"] for e in build(tmp_path, jobs=1).edges if e["type"] == "CALLS_EXTERNAL"]
    assert not [n for n in names if "}" in n or "\n" in n]


def test_php_trait_used_by_a_package_base_keeps_the_guessed_link(tmp_path: Path) -> None:
    """Testbench's TestCase uses Laravel's own traits, so `$this->m()` may be the repo's."""
    files = {
        "src/MakesHttp.php": "<?php\nnamespace Lib;\ntrait MakesHttp {\n"
        "  public function withAuth() { return 1; }\n}\n",
        "tests/AuthTest.php": "<?php\nnamespace Tests;\nuse Orchestra\\Testbench\\TestCase;\n"
        "class AuthTest extends TestCase {\n  public function testA() { $this->withAuth(); }\n}\n",
    }
    assert calls(tmp_path, files) == {
        ("tests/AuthTest.php", "src/MakesHttp.php::MakesHttp.withAuth", 0.5)
    }
