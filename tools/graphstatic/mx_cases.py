# ---------------- GS-1: unrelated member / nested type
M = {
 # ext: (decoy(body of Decoy), caller-template(imports, body), import-line)
 "java": ("package {pkg};\npublic class Decoy {{ public static void inh(){{}} public static class Nest {{}} }}\n",
          "package a;\n{imp}class Child {{ void m1() {{ {body} }} }}\n", "import c.Decoy;\n"),
 "cs": ("namespace {Pkg} {{ public class Decoy {{ public static void inh(){{}} public class Nest {{}} }} }}\n",
        "{imp}namespace A {{ class Child {{ void m1() {{ {body} }} }} }}\n", "using c;\n"),
 "kt": ("package {pkg}\nclass Decoy {{ fun inh(){{}}\n class Nest }}\n",
        "package a\n{imp}class Child {{ fun m1() {{ {body} }} }}\n", "import c.Decoy\n"),
 "scala": ("package {pkg}\nclass Decoy {{ def inh(): Unit = ()\n class Nest }}\n",
        "package a\n{imp}class Child {{ def m1() = {{ {body} }} }}\n", "import c.Decoy\n"),
 "swift": ("class Decoy {{ func inh(){{}}\n class Nest {{}} }}\n", "class Child {{ func m1() {{ {body} }} }}\n", ""),
 "cpp": ("class Decoy {{ public: void inh(){{}}\n struct Nest {{}}; }};\n", "class Child {{ void m1() {{ {body} }} }};\n", ""),
}
CALL = {"java": ("inh();", "new Nest();"), "cs": ("inh();", "new Nest();"), "kt": (None, "Nest()"),
        "scala": ("inh()", None), "swift": ("inh()", "_ = Nest()"), "cpp": ("inh();", "new Nest();")}
TOPFN = {"kt": "package a\n{imp}fun m1() {{ {body} }}\n", "swift": "func m1() {{ {body} }}\n",
         "scala": "package a\n{imp}object Top {{ def m1() = {{ {body} }} }}\n", "cpp": "void m1() {{ {body} }}\n"}
for ext, (decoy, caller, imp) in M.items():
    for what, body, target in (("method", CALL[ext][0], "Decoy.inh"), ("nested", CALL[ext][1], "Decoy.Nest")):
        if body is None:
            continue
        for place, ddir, pkg in (("samedir", "a", "a"), ("otherdir", "c", "c")):
            for tmpl_name, tmpl in (("cls", caller), ("top", TOPFN.get(ext))):
                if tmpl is None:
                    continue
                for imported in ([False, True] if imp and place == "otherdir" else [False]):
                    case(f"gs1.{ext}.{what}.{place}.{tmpl_name}.{'imp' if imported else 'noimp'}",
                         {f"{ddir}/Decoy.{ext}": decoy.format(pkg=pkg, Pkg=pkg),
                          f"a/Child.{ext}": tmpl.format(imp=imp if imported else "", body=body)},
                         [("nosure", target)])
case("gs1.cs.static_type", {"c/D.cs": "namespace C { public class D { public class Result {} } }\n",
     "a/A.cs": "namespace A { class Child { void m() { var x = Result.Ok(); } } }\n",
     "c/E.cs": "namespace C { public class D2 { public class Result { public static int Ok() => 1; } } }\n"},
     [("nosure", "Result.Ok")])
case("gs1.java.imported_beats_inherited", {"a/Base.java": "package a;\npublic class Base { public void inherited(){} }\n",
     "b/B.java": "package b;\npublic class B { public void inherited(){} }\n",
     "a/A.java": "package a;\nimport b.B;\nclass A extends Base { void m(){ inherited(); } }\n"},
     [("sure", "Base.inherited"), ("none", "B.inherited")])
case("gs1.swift.stdlib_result", {"a/P.swift": "class PathMonitor { enum Result { case a } }\n",
     "b/U.swift": "class U { func m() -> Int { let r = Result { 1 }; return 0 } }\n"}, [("nosure", "PathMonitor.Result")])

# ---------------- GS-2: explicit external import
def ext2(cid, decoy_path, decoy, caller_path, caller, target):
    for place in ("otherdir", "samedir"):
        if cid == "go.dot" and place == "samedir":
            continue
        dp = decoy_path if place == "otherdir" else caller_path.rsplit("/", 1)[0] + "/" + decoy_path.rsplit("/", 1)[1]
        case(f"gs2.{cid}.{place}", {dp: decoy, caller_path: caller}, [("nosure", target)])
ext2("java.class", "c/Builder.java", "package c;\npublic class Builder {}\n", "a/A.java",
     "package a;\nimport com.ext.Builder;\nclass A { void m(){ new Builder(); } }\n", "::Builder")
ext2("java.type_static", "c/Builder.java", "package c;\npublic class Builder { public static void of(){} }\n", "a/A.java",
     "package a;\nimport com.ext.Builder;\nclass A { void m(){ Builder.of(); } }\n", "Builder.of")
ext2("java.jdk", "c/Deflater.java", "package c;\npublic class Deflater { public void end(){} }\n", "a/A.java",
     "package a;\nimport java.util.zip.Deflater;\nclass A { void m(){ Deflater d = new Deflater(); d.end(); } }\n", "Deflater.end")
ext2("kt.fn", "c/D.kt", "package c\nfun deflate() {}\n", "a/A.kt", "package a\nimport platform.zlib.deflate\nfun m() { deflate() }\n", "::deflate")
ext2("kt.class", "c/D.kt", "package c\nclass Builder\n", "a/A.kt", "package a\nimport com.ext.Builder\nfun m() { Builder() }\n", "::Builder")
ext2("kt.method", "c/D.kt", "package c\nclass Sink { fun deflate() {} }\n", "a/A.kt", "package a\nimport platform.zlib.deflate\nclass D { fun process() { deflate() } }\n", "Sink.deflate")
ext2("scala.class", "c/D.scala", "package c\nclass Builder\n", "a/A.scala", "package a\nimport com.ext.Builder\nclass A { def m() = new Builder() }\n", "::Builder")
ext2("scala.member", "c/D.scala", "package c\nobject O { def emit(): Unit = () }\n", "a/A.scala", "package a\nimport com.ext.Obj.emit\nclass A { def m() = emit() }\n", "O.emit")
ext2("cs.alias", "c/D.cs", "namespace C { public class Builder {} }\n", "a/A.cs",
     "using Builder = Ext.Lib.Builder;\nclass A { void M() { new Builder(); } }\n", "::C.Builder")
ext2("rust.fn", "src/c/decoy.rs", "pub fn deflate() {}\n", "src/a/a.rs", "use flate2::deflate;\nfn m() { deflate(); }\n", "::deflate")
ext2("rust.assoc", "src/c/decoy.rs", "pub struct Builder;\nimpl Builder { pub fn new() -> Self { Builder } }\n", "src/a/a.rs",
     "use extlib::Builder;\nfn m() { Builder::new(); }\n", "Builder.new")
ext2("go.dot", "c/d.go", "package c\nfunc Deflate() {}\n", "a/a.go", "package a\nimport . \"github.com/ext/zlib\"\nfunc m() { Deflate() }\n", "::Deflate")
ext2("cpp.using", "c/decoy.cpp", "namespace nc { void sort() {} }\n", "a/a.cpp", "#include <algorithm>\nusing std::sort;\nvoid m() { sort(); }\n", "sort")
case("gs2.kt.companion_import", {"a/Buffer.kt": "package a\nclass Buffer { private fun toPath() {} }\n",
     "b/U.kt": "package b\nimport okio.Path.Companion.toPath\nfun m() { \"x\".toPath() }\n"}, [("nosure", "Buffer.toPath")])

# ---------------- GS-3: invisible symbols
H = {"c": ("d.c", "static void sec(void) {}\n", "a.c", "void m(void) { sec(); }\n"),
     "cpp_static": ("d.cpp", "static void sec() {}\n", "a.cpp", "void m() { sec(); }\n"),
     "cpp_anon": ("d.cpp", "namespace { void sec() {} }\n", "a.cpp", "void m() { sec(); }\n"),
     "cpp_anon_in_ns": ("d.cpp", "namespace x { namespace {\nvoid sec() {}\n} }\n", "a.cpp", "namespace x { void m() { sec(); } }\n"),
     "go": ("d.go", "package c\nfunc sec() {}\n", "a.go", "package a\nfunc m() { sec() }\n"),
     "rust": ("d.rs", "fn sec() {}\n", "a.rs", "fn m() { sec(); }\n"),
     "kotlin": ("D.kt", "package c\nprivate fun sec() {}\n", "A.kt", "package c\nfun m() { sec() }\n"),
     "swift_fp": ("D.swift", "fileprivate func sec() {}\n", "A.swift", "func m() { sec() }\n"),
     "swift_p": ("D.swift", "private func sec() {}\n", "A.swift", "func m() { sec() }\n")}
for k, (dn, d, an, a) in H.items():
    for place, dd, ad in (("samedir", "src/a", "src/a"), ("otherdir", "src/c", "src/a")):
        if k == "go" and place == "samedir":
            continue
        case(f"gs3.{k}.{place}", {f"{dd}/{dn}": d, f"{ad}/{an}": a}, [("none", "::sec")])
case("gs3.c.libc_name", {"src/c/d.c": "static int printf(const char *f) { return 0; }\n",
     "src/a/a.c": "#include <stdio.h>\nvoid m(void) { printf(\"x\"); }\n"}, [("none", "::printf")])

# ---------------- GS-4: declared receiver type narrows
T = {
 "java": ("package {p};\npublic class {N} {{ public void zap(){{}} }}\n", "java",
          "package a;\n{imp}class A {{ void m(B b){{ b.zap(); }} }}\n", "package a;\n{imp}class A {{ B f; void m(){{ f.zap(); }} }}\n", "import b.B;\n"),
 "kt": ("package {p}\nclass {N} {{ fun zap(){{}} }}\n", "kt",
        "package a\n{imp}class A {{ fun m(b: B){{ b.zap() }} }}\n", "package a\n{imp}class A(val f: B) {{ fun m(){{ f.zap() }} }}\n", "import b.B\n"),
 "cs": ("namespace {p} {{ public class {N} {{ public void zap(){{}} }} }}\n", "cs",
        "{imp}class A {{ void m(B b){{ b.zap(); }} }}\n", "{imp}class A {{ B f; void m(){{ f.zap(); }} }}\n", "using b;\n"),
 "scala": ("package {p}\nclass {N} {{ def zap(): Unit = () }}\n", "scala",
        "package a\n{imp}class A {{ def m(b: B) = {{ b.zap() }} }}\n", "package a\n{imp}class A(val f: B) {{ def m() = {{ f.zap() }} }}\n", "import b.B\n"),
 "swift": ("class {N} {{ func zap(){{}} }}\n", "swift",
        "class A {{ func m(b: B){{ b.zap() }} }}\n", "class A {{ let f: B\n func m(){{ f.zap() }} }}\n", ""),
 "go": ("package {p}\ntype {N} struct{{}}\nfunc (x *{N}) zap() {{}}\nfunc (x *{N}) Zap() {{}}\n", "go",
        "package a\n{imp}func m(b *b.B) {{ b.Zap() }}\n", "package a\n{imp}type A struct{{ f *b.B }}\nfunc (a *A) m() {{ a.f.Zap() }}\n", "import \"x/b\"\n"),
 "cpp": ("class {N} {{ public: void zap(){{}} }};\n", "cpp",
        "class A {{ void m(B& b){{ b.zap(); }} }};\n", "class A {{ B* f; void m(){{ f->zap(); }} }};\n", ""),
 "rs": ("pub struct {N};\nimpl {N} {{ pub fn zap(&self) {{}} }}\n", "rs",
        "{imp}fn m(b: &B) {{ b.zap(); }}\n", "{imp}struct A {{ f: B }}\nimpl A {{ fn m(&self) {{ self.f.zap(); }} }}\n", "use crate::b::B;\n"),
}
for k, (decl, ext, param, field, imp) in T.items():
    pre = {"cpp": '#include "../b/B.cpp"\n'}.get(k, "")
    for how, caller in (("param", param), ("field", field)):
        for bdir, ddir, imported in ([("b", "c", True)] + ([("a", "c", False)] if k in ("java", "kt", "cs", "scala") else [])):
            z = "Zap" if k == "go" else "zap"
            files = {f"{bdir}/B.{ext}": decl.format(p=bdir, N="B"), f"{ddir}/D.{ext}": decl.format(p=ddir, N="D"),
                     f"a/A.{ext}": pre + caller.format(imp=imp if imported else "")}
            if k == "go":
                files["go.mod"] = "module x\n"
            case(f"gs4.{k}.{how}.{'imp' if imported else 'samepkg'}", files, [("sure", f"B.{z}"), ("none", f"D.{z}")])
case("gs4.cs.using_static", {"b/S.cs": "namespace B { public static class S { public static void Util(){} } }\n",
     "c/T.cs": "namespace C { public static class T { public static void Util(){} } }\n",
     "a/A.cs": "using static B.S;\nclass A { void M() { Util(); } }\n"}, [("sure", "S.Util"), ("none", "T.Util")])

# ---------------- GS-5
case("gs5.same", {"A.scala": "class B(i: Int)\nclass A { def a() = new B(1) }\n"}, [("sure", "::B")])
case("gs5.imported", {"b/B.scala": "package b\nclass B(i: Int)\n", "a/A.scala": "package a\nimport b.B\nclass A { def a() = new B(1) }\n"}, [("sure", "::B")])
case("gs5.generic", {"A.scala": "class G[T]\nclass A { def a() = new G[Int]() }\n"}, [("sure", "::G")])
case("gs5.body", {"A.scala": "class B\nclass A { def a() = new B { def x = 1 } }\n"}, [("edge", "::B")])
case("gs5.qualified", {"b/B.scala": "package b\nclass B(i: Int)\n", "a/A.scala": "package a\nclass A { def a() = new b.B(1) }\n"}, [("edge", "::B")])

# ---------------- GS-6
for name in ("Base", "Component", "Model", "Interface", "Record"):
    D = {
     "cs": (f"namespace A {{ public class {name} {{ public void Inh(){{}} }} }}\n",
            f"namespace A {{ class Child : {name} {{ void M() {{ {{c}} }} }} }}\n",
            "namespace C { public class D { public void Inh(){} } }\n", ["this.Inh();", "base.Inh();", "Inh();"]),
     "scala": (f"package a\nclass {name} {{ def Inh(): Unit = () }}\n",
            f"package a\nclass Child extends {name} {{ def m() = {{ {{c}} }} }}\n",
            "package c\nclass D { def Inh(): Unit = () }\n", ["this.Inh()", "super.Inh()", "Inh()"]),
     "swift": (f"class {name} {{ func Inh() {{}} }}\n",
            f"class Child: {name} {{ func m() {{ {{c}} }} }}\n",
            "class D { func Inh() {} }\n", ["self.Inh()", "super.Inh()", "Inh()"]),
    }
    for ext, (base, child, decoy, calls) in D.items():
        for i, c in enumerate(calls):
            for where in ("a", "b"):
                if ext == "swift" and where == "b":
                    continue
                b, ch = base, child.replace("{c}", c)
                if where == "b":  # base in another folder, same namespace/package
                    pass
                case(f"gs6a.{ext}.{name}.{i}.{where}", {f"{where}/{name}.{ext}": b, f"a/Child.{ext}": ch, f"c/D.{ext}": decoy},
                     [("sure", f"{name}.Inh"), ("sure", f"I:::{name}"), ("none", "D.Inh")])
# 6a with namespace/package imported explicitly
case("gs6a.cs.using", {"b/Base.cs": "namespace B { public class Base { public void Inh(){} } }\n",
     "a/Child.cs": "using B;\nnamespace A { class Child : Base { void M() { base.Inh(); } } }\n"}, [("sure", "Base.Inh"), ("sure", "I:::Base")])
case("gs6a.scala.import", {"b/Base.scala": "package b\nclass Base { def Inh(): Unit = () }\n",
     "a/Child.scala": "package a\nimport b.Base\nclass Child extends Base { def m() = super.Inh() }\n"}, [("sure", "Base.Inh"), ("sure", "I:::Base")])
case("gs6a.swift.module", {"Sources/B/Base.swift": "public class Base { public func Inh() {} }\n",
     "Sources/A/Child.swift": "import B\nclass Child: Base { func m() { super.Inh() } }\n"}, [("edge", "Base.Inh"), ("edge", "I:::Base")])
# 6b bare inherited with decoy
case("gs6b.cs.folder", {"lib/Par.cs": "namespace A { public class Par { public void Inh(){} } }\n",
     "a/Child.cs": "namespace A { class Child : Par { void M() { Inh(); } } }\n",
     "a/D.cs": "namespace C { public class D { public void Inh(){} } }\n"}, [("sure", "Par.Inh"), ("nosure", "D.Inh")])
for ext, files in {
  "java": {"g/G.java": "package g;\npublic class G { public void inh(){} }\n", "p/P.java": "package p;\nimport g.G;\npublic class P extends G {}\n",
           "a/C.java": "package a;\nimport p.P;\nclass C extends P { void m(){ inh(); } }\n", "a/D.java": "package a;\nclass D { void inh(){} }\n"},
  "scala": {"g/G.scala": "package a\nclass G { def inh(): Unit = () }\n", "p/P.scala": "package a\nclass P extends G\n",
           "a/C.scala": "package a\nclass C extends P { def m() = inh() }\n", "a/D.scala": "package a\nclass D { def inh(): Unit = () }\n"},
  "cs": {"g/G.cs": "namespace A { public class G { public void inh(){} } }\n", "p/P.cs": "namespace A { public class P : G {} }\n",
           "a/C.cs": "namespace A { class C : P { void m(){ inh(); } } }\n", "a/D.cs": "namespace A { class D { void inh(){} } }\n"},
  "swift": {"g/G.swift": "class G { func inh(){} }\n", "p/P.swift": "class P: G {}\n",
           "a/C.swift": "class C: P { func m(){ inh() } }\n", "a/D.swift": "class D { func inh(){} }\n"},
  "cpp": {"g/G.hpp": "class G { public: void inh(){} };\n", "p/P.hpp": "#include \"../g/G.hpp\"\nclass P : public G {};\n",
           "a/C.cpp": "#include \"../p/P.hpp\"\nclass C : public P { void m(){ inh(); } };\n", "a/D.cpp": "class D { void inh(){} };\n"},
}.items():
    case(f"gs6b.{ext}.grandparent", files, [("sure", "G.inh"), ("none", "D.inh")])

# ---------------- GS-7
case("gs7.kt.alias_fn", {"b/B.kt": "package b\nfun other() {}\n", "a/A.kt": "package a\nimport b.other as renamed\nfun m() { renamed() }\n"}, [("sure", "::other")])
case("gs7.kt.alias_cls", {"b/B.kt": "package b\nclass Thing\n", "a/A.kt": "package a\nimport b.Thing as Th\nfun m() { Th() }\n"}, [("sure", "::Thing")])
0 and case("gs7.kt.alias_static", {"b/B.kt": "package b\nclass Thing { companion object { fun of() {} } }\n", "a/A.kt": "package a\nimport b.Thing as Th\nfun m() { Th.of() }\n"}, [("edge", "of")])
case("gs7.rs.turbofish", {"src/lib.rs": "fn zed<T>(x: T) {}\nfn m() { zed::<i32>(1); }\n"}, [("sure", "::zed")])
case("gs7.rs.turbofish_imp", {"src/b.rs": "pub fn zed<T>(x: T) {}\n", "src/a.rs": "use crate::b::zed;\nfn m() { zed::<i32>(1); }\n", "src/lib.rs": "mod a;\nmod b;\n"}, [("sure", "::zed")])
case("gs7.java.anon", {"a/A.java": "package a;\nclass A { void helper(){}\n void m(){ new Runnable(){ public void run(){ helper(); } }; } }\n"}, [("sure", "A.helper")])
case("gs7.java.anon_decoy", {"a/A.java": "package a;\nclass A { void helper(){}\n void m(){ new Runnable(){ public void run(){ helper(); } }; } }\n",
     "b/D.java": "package b;\nclass D { void helper(){} }\n"}, [("sure", "A.helper"), ("none", "D.helper")])

# ---------------- GD13-1 PHP
MODEL = "<?php\nnamespace App\\Models;\nclass Model { public function save() {} public static function s() {} }\n"
def php_u(use, ref, form):
    body = {"new": f"function run() {{ (new {ref}())->save(); }}",
            "var": f"function run() {{ $c = new {ref}(); $c->save(); }}",
            "static": f"function run() {{ {ref}::s(); }}",
            "param": f"function run({ref} $c) {{ $c->save(); }}",
            "prop": f"private {ref} $c; function run() {{ $this->c->save(); }}",
            "extends_parent": f"function run() {{ parent::save(); }}",
            "extends_this": f"function run() {{ $this->save(); }}",
            "extends": "function run() {}"}[form]
    ext = f" extends {ref}" if form.startswith("extends") else ""
    body = body.replace("; function", ";\n    function").replace("} function", "}\n    function").replace("{ ", "{\n        ").replace("; }", ";\n    }")
    return f"<?php\nnamespace App\\Web;\n{use}class User{ext}\n{{\n    {body}\n}}\n"
FORMS = {"use": ("use Illuminate\\Database\\Eloquent\\Model;\n", "Model"),
         "group": ("use Illuminate\\Database\\Eloquent\\{Model, Other};\n", "Model"),
         "nsuse": ("use Illuminate\\Database;\n", "Database\\Eloquent\\Model"),
         "fqn": ("", "\\Vendor\\Pkg\\Model"),
         "global": ("", "\\Model"),
         "alias": ("use Illuminate\\Database\\Eloquent\\Model as Base;\n", "Base")}
for fname, (use, ref) in FORMS.items():
    for form in ("new", "var", "static", "param", "prop", "extends_parent", "extends_this", "extends"):
        exp = [("nosure", "Model.save"), ("nosure", "Model.s"), ("nosure", "::Model"), ("none", "I:::Model")]
        case(f"gd1.php.{fname}.{form}", {"app/Models/Model.php": MODEL, "app/Web/User.php": php_u(use, ref, form)}, exp)
for k, src in {"usefn": "<?php\nuse function Vendor\\f;\nfunction run() { f(); }\n",
               "fqnfn": "<?php\nfunction run() { \\Vendor\\f(); }\n"}.items():
    case(f"gd1.php.{k}", {"lib/f.php": "<?php\nfunction f() {}\n", "web/u.php": src}, [("nosure", "::f")])
# controls: in-repo psr-4 names
for fname, (use, ref) in {"use": ("use App\\Models\\Model;\n", "Model"), "group": ("use App\\Models\\{Model, Other};\n", "Model"),
                          "nsuse": ("use App\\Models;\n", "Models\\Model"), "fqn": ("", "\\App\\Models\\Model"),
                          "alias": ("use App\\Models\\Model as Base;\n", "Base")}.items():
    for form in ("new", "var", "static", "param", "prop", "extends_parent", "extends_this", "extends"):
        if fname in ("nsuse", "fqn", "alias") and form.startswith("extends"):
            continue
        target = {"static": "Model.s", "extends": "I:::Model"}.get(form, "Model.save")
        case(f"gd1.phpin.{fname}.{form}", {"composer.json": '{"autoload":{"psr-4":{"App\\\\":"app/"}}}',
             "app/Models/Model.php": MODEL, "app/Web/User.php": php_u(use, ref, form)}, [("sure" if form != "new" else "edge", target)])
# ---------------- GD13-1 JS/TS
CL = "export class Client { send() {} static create() {} on() {} }\n"
for ext in ("ts", "js"):
    for k, src in {
        "new_call": "import { Client } from 'pg';\nexport function run() { new Client().send(); }\n",
        "var": "import { Client } from 'pg';\nexport function run() { const c = new Client(); c.send(); }\n",
        "static": "import { Client } from 'pg';\nexport function run() { Client.create(); }\n",
        "default": "import Client from 'pg';\nexport function run() { const c = new Client(); c.send(); Client.create(); }\n",
        "require": "const { Client } = require('pg');\nexport function run() { const c = new Client(); c.send(); Client.create(); }\n",
        "require_def": "const Client = require('pg');\nexport function run() { const c = new Client(); c.send(); Client.create(); }\n",
        "extends": "import { Client } from 'pg';\nexport class U extends Client { run() { this.send(); super.send(); } }\n",
        "extends_ns": "import * as React from 'react';\nexport class U extends React.Client { run() { this.send(); super.send(); } }\n",
        "new_ns": "import * as Sentry from '@sentry/node';\nexport function run() { const c = new Sentry.Client(); c.send(); Sentry.Client.create(); }\n",
        **({"typed": "import { Client } from 'pg';\nexport function run(c: Client) { c.send(); }\n",
            "typed_ns": "import * as Sentry from '@sentry/node';\nexport function run(c: Sentry.Client) { c.send(); }\n",
            "typed_field": "import { Client } from 'pg';\nexport class U { c: Client; run() { this.c.send(); } }\n"} if ext == "ts" else {}),
    }.items():
        for place in ("lib", "web"):
            case(f"gd1.{ext}.{k}.{place}", {f"{place}/client.{ext}": CL, f"web/u.{ext}": src},
                 [("nosure", "Client.send"), ("nosure", "Client.create"), ("nosure", "::Client"), ("none", "I:::Client")])
case("gd1.js.events", {"lib/e.js": "export class EventEmitter { on() {} }\n",
     "web/u.js": "import {EventEmitter} from 'events';\nexport function run() { const e = new EventEmitter(); e.on('x'); }\n"},
     [("nosure", "EventEmitter.on")])
# in-repo hard paths
for k, files in {
  "relative": {"pkg/client.ts": CL, "web/u.ts": "import { Client } from '../pkg/client';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "tsconfig": {"tsconfig.json": '{"compilerOptions":{"baseUrl":".","paths":{"@app/*":["src/*"]}}}', "src/client.ts": CL,
               "web/u.ts": "import { Client } from '@app/client';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "baseurl": {"tsconfig.json": '{"compilerOptions":{"baseUrl":"src"}}', "src/lib/client.ts": CL,
               "src/web/u.ts": "import { Client } from 'lib/client';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "monorepo": {"package.json": '{"workspaces":["packages/*"]}', "packages/core/package.json": '{"name":"@m/core","main":"src/index.ts"}',
               "packages/core/src/index.ts": CL, "packages/web/src/u.ts": "import { Client } from '@m/core';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "monorepo_dist": {"package.json": '{"workspaces":["packages/*"]}', "packages/core/package.json": '{"name":"@m/core","main":"dist/index.js"}',
               "packages/core/src/index.ts": CL, "packages/web/src/u.ts": "import { Client } from '@m/core';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "alias_unmapped": {"src/client.ts": CL, "web/u.ts": "import { Client } from '~/client';\nexport function run() { const c = new Client(); c.send(); }\n"},
  "alias_at": {"src/client.ts": CL, "web/u.ts": "import { Client } from '@/client';\nexport function run() { const c = new Client(); c.send(); }\n"},
}.items():
    case(f"gd1.jsin.{k}", files, [("edge" if k.startswith(("alias", "monorepo_dist")) else "sure", "Client.send")])
# ---------------- GD13-1 Ruby
RB = "class Client\n  def self.s\n  end\n  def send_it\n  end\nend\nmodule M\n  def mm\n  end\nend\n"
for k, src in {"new": "class U\n  def run\n    Ext::Client.new.send_it\n  end\nend\n",
               "var": "class U\n  def run\n    c = Ext::Client.new\n    c.send_it\n  end\nend\n",
               "static": "class U\n  def run\n    Ext::Client.s\n  end\nend\n",
               "inherit": "class U < Ext::Client\n  def run\n    self.send_it\n    super\n  end\nend\n",
               "include": "class U\n  include Ext::M\n  def run\n    self.mm\n  end\nend\n",
               "abs": "class U\n  def run\n    ::Ext::Client.s\n  end\nend\n",
               "gem": "class U\n  def run\n    Gem::Specification::Client.s\n  end\nend\n"}.items():
    case(f"gd1.rb.{k}", {"lib/a.rb": RB, "app/u.rb": src},
         [("nosure", "Client.s"), ("nosure", "Client.send_it"), ("nosure", "M.mm"), ("none", "I:::Client"), ("none", "I:::M")])
for k, files in {"mod": {"lib/a.rb": "module Lib\n  class Client\n    def self.s\n    end\n  end\nend\n", "app/u.rb": "class U\n  def run\n    Lib::Client.s\n  end\nend\n"},
                 "compact": {"lib/a.rb": "class Lib::Client\n  def self.s\n  end\nend\n", "app/u.rb": "class U\n  def run\n    Lib::Client.s\n  end\nend\n"},
                 "abs": {"lib/a.rb": "class Client\n  def self.s\n  end\nend\n", "app/u.rb": "class U\n  def run\n    ::Client.s\n  end\nend\n"},
                 "const_mod": {"lib/a.rb": "module Lib\n  Client = Struct.new(:a) do\n    def self.s\n    end\n  end\nend\n", "app/u.rb": "class U\n  def run\n    Lib::Client.s\n  end\nend\n"},
                }.items():
    case(f"gd1.rbin.{k}", files, [("edge" if k == "const_mod" else "sure", "s")])

# ---------------- GD13-4 PHP
A = "<?php\nnamespace App\\Lib;\nclass A { public function m() {} public static function s() {} public static function make(): A { return new A(); } }\n"
Z = "<?php\nnamespace App\\Other;\nclass Z { public function m() {} public static function s() {} }\n"
AF = "<?php\nnamespace App\\Lib;\nfunction f() {}\n"; ZF = "<?php\nnamespace App\\Other;\nfunction f() {}\n"
P = {
 "new": "function run() {{ $x = new {A}(); $x->m(); }}",
 "inline": "function run() {{ (new {A}())->m(); }}",
 "param": "function run({A} $x) {{ $x->m(); }}",
 "nullable": "function run(?{A} $x) {{ $x->m(); }}",
 "union": "function run({A}|null $x) {{ $x->m(); }}",
 "prop": "private {A} $x; function run() {{ $this->x->m(); }}",
 "promoted": "function __construct(private {A} $x) {{}} function run() {{ $this->x->m(); }}",
 "assigned": "private $x; function __construct() {{ $this->x = new {A}(); }} function run() {{ $this->x->m(); }}",
 "factory": "function run() {{ $x = {A}::make(); $x->m(); }}",
 "closure": "function run() {{ $x = new {A}(); $f = function () use ($x) {{ $x->m(); }}; }}",
 "arrow": "function run() {{ $x = new {A}(); $f = fn () => $x->m(); }}",
 "instanceof": "function run($x) {{ if ($x instanceof {A}) {{ $x->m(); }} }}",
 "static": "function run() {{ {A}::s(); }}",
}
REF = {"use": ("use App\\Lib\\A;\n", "A"), "alias": ("use App\\Lib\\A as B;\n", "B"), "qual": ("use App\\Lib;\n", "Lib\\A"), "fqn": ("", "\\App\\Lib\\A")}
for rname, (use, ref) in REF.items():
    for k, body in P.items():
        for decoy in (True, False):
            files = {"composer.json": '{"autoload":{"psr-4":{"App\\\\":"app/"}}}', "app/Lib/A.php": A,
                     "app/Web/U.php": f"<?php\nnamespace App\\Web;\n{use}class U\n{{\n    " + body.format(A=ref).replace("; function", ";\n    function").replace("} function", "}\n    function").replace("{ ", "{\n        ").replace("; }", ";\n    }") + "\n}\n"}
            if decoy:
                files["app/Other/Z.php"] = Z
            t = "A.s" if k == "static" else "A.m"
            case(f"gd4.php.{rname}.{k}.{'decoy' if decoy else 'alone'}", files, [("sure", t), ("none", "Z." + t[-1])])
case("gd4.php.fn", {"app/Lib/f.php": AF, "app/Other/f.php": ZF, "app/Web/U.php": "<?php\nnamespace App\\Web;\nfunction run() { \\App\\Lib\\f(); }\n"},
     [("sure", "Lib/f.php::f"), ("none", "Other/f.php::f")])
# ---------------- GD13-4 Ruby
RA = "class A\n  def m\n  end\n  def self.s\n  end\nend\n"; RZ = "class Z\n  def m\n  end\n  def self.s\n  end\nend\n"
for k, body in {"var": "  def run\n    x = A.new\n    x.m\n  end\n", "inline": "  def run\n    A.new.m\n  end\n",
                "inline_p": "  def run\n    A.new().m()\n  end\n", "ivar": "  def initialize\n    @a = A.new\n  end\n  def run\n    @a.m\n  end\n",
                "ivar_same": "  def run\n    @a = A.new\n    @a.m\n  end\n", "memo": "  def a\n    @a ||= A.new\n  end\n  def run\n    a.m\n  end\n",
                "memo_local": "  def run\n    @a ||= A.new\n    @a.m\n  end\n",
                "const": "  X = A.new\n  def run\n    X.m\n  end\n"}.items():
    for decoy in (True, False):
        files = {"lib/a.rb": RA, "app/u.rb": "class U\n" + body + "end\n"}
        if decoy:
            files["lib/z.rb"] = RZ
        case(f"gd4.rb.{k}.{'decoy' if decoy else 'alone'}", files, [("sure", "A.m"), ("none", "Z.m")])
case("gd4.rb.self_class", {"lib/a.rb": RA, "lib/z.rb": RZ, "app/u.rb": "class U < A\n  def run\n    self.class.s\n  end\nend\n"}, [("sure", "A.s"), ("none", "Z.s")])
case("gd4.rb.extend", {"lib/a.rb": "module M\n  def s\n  end\nend\n", "lib/z.rb": RZ, "app/u.rb": "class U\n  extend M\nend\nclass V\n  def run\n    U.s\n  end\nend\n"}, [("edge", "M.s"), ("nosure", "Z.s")])
case("gd4.rb.extend_self", {"lib/a.rb": "module M\n  def s\n  end\nend\n", "lib/z.rb": RZ, "app/u.rb": "class U\n  extend M\n  def self.run\n    self.s\n  end\nend\n"}, [("sure", "M.s"), ("none", "Z.s")])
case("gd4.rb.nested_const", {"lib/a.rb": "module P\n  class A\n    def self.s\n    end\n  end\n  class U\n    def run\n      A.s\n    end\n  end\nend\n",
     "lib/z.rb": "class A\n  def self.s\n  end\nend\n"}, [("sure", "P.A.s")])
for decoy in (True, False):
    files = {"lib/a.rb": "module Lib\n  class A\n    def m\n    end\n  end\nend\n", "app/u.rb": "class U\n  def run\n    x = Lib::A.new\n    x.m\n  end\nend\n"}
    if decoy:
        files["lib/z.rb"] = RZ
    case(f"gd4.rb.qualnew.{'decoy' if decoy else 'alone'}", files, [("sure", "A.m"), ("none", "Z.m")])
# Java / Go share _declared_target
case("gd4.java.new", {"A.java": "class A { void m(){} }\n", "Z.java": "class Z { void m(){} }\n", "U.java": "class U { void run(){ A x = new A(); x.m(); var y = new A(); y.m(); } }\n"}, [("sure", "A.m"), ("none", "Z.m")])
case("gd4.go.lit", {"a.go": "package p\ntype A struct{}\nfunc (a *A) M() {}\n", "z.go": "package p\ntype Z struct{}\nfunc (a *Z) M() {}\n", "u.go": "package p\nfunc run() { x := &A{}\n x.M() }\n"}, [("sure", "A.M"), ("none", "Z.M")])
# ---------------- controls: correct edges survive
def keep(cid, files, *targets, kind="edge"):
    case(f"ctl.{cid}", files, [(kind, t) for t in targets])
keep("cpp.ns", {"a/h.hpp": "namespace n { void f() {} struct T {}; }\n", "b/u.cpp": "namespace n { void g() { f(); new T(); } }\n"}, "n.f", "n.T", kind="sure")
keep("cpp.ns_using", {"a/h.cpp": "namespace n { void f() {} }\n", "b/u.cpp": "using namespace n;\nvoid g() { f(); }\n"}, "n.f", kind="sure")
keep("cpp.using_repo", {"a/h.cpp": "namespace n { void f() {} }\n", "b/u.cpp": "using n::f;\nvoid g() { f(); }\n"}, "n.f", kind="sure")
keep("cpp.extern", {"a/h.cpp": "void f() {}\n", "b/u.cpp": "void f();\nvoid g() { f(); }\n"}, "::f", kind="sure")
keep("cpp.header_class", {"a/h.hpp": "struct B { void f(){} static void s(){} };\n", "b/u.cpp": '#include "../a/h.hpp"\nstruct C : B { void g() { f(); s(); } };\n'}, "B.f", "B.s", kind="sure")
keep("c.header", {"a/h.h": "void f(void);\n", "a/h.c": "void f(void) {}\n", "b/u.c": '#include "../a/h.h"\nvoid g(void) { f(); }\n'}, "h.c::f")
keep("scala.pkgobj", {"a/package.scala": "package object a { def f(): Unit = () }\n", "a/U.scala": "package a\nclass U { def g() = f() }\n"}, "a.f", kind="sure")
keep("scala.pkgobj2", {"a/package.scala": "package x\npackage object a { def f(): Unit = () }\n", "b/U.scala": "package b\nimport x.a._\nclass U { def g() = f() }\n"}, "f")
keep("scala.wildcard", {"o/O.scala": "package o\nobject O { def f(): Unit = () }\n", "a/U.scala": "package a\nimport o.O._\nclass U { def g() = f() }\n"}, "O.f", kind="sure")
keep("scala.braces", {"o/O.scala": "package o\nobject O { def f(): Unit = () }\n", "a/U.scala": "package a\nimport o.O.{f, h}\nclass U { def g() = f() }\n"}, "O.f", kind="sure")
keep("scala.trait", {"o/T.scala": "package o\ntrait T { def f(): Unit = () }\n", "a/U.scala": "package a\nimport o.T\nclass U extends AnyRef with T { def g() = f() }\n"}, "T.f", kind="sure")
keep("scala.selftype", {"o/T.scala": "package a\ntrait T { def f(): Unit = () }\n", "a/U.scala": "package a\ntrait U { self: T => def g() = f() }\n"}, "T.f")
keep("java.roots", {"core/src/main/java/com/x/B.java": "package com.x;\npublic class B { public static void f(){} }\n",
     "app/src/main/java/com/y/U.java": "package com.y;\nimport com.x.B;\nclass U { void g(){ B.f(); new B(); } }\n"}, "B.f", "::B", kind="sure")
keep("java.flat_dirs", {"one/B.java": "package com.x;\npublic class B { public static void f(){} }\n",
     "two/U.java": "package com.y;\nimport com.x.B;\nclass U { void g(){ B.f(); new B(); } }\n"}, "B.f", "::B")
keep("java.wild", {"one/com/x/B.java": "package com.x;\npublic class B { public void f(){} }\n",
     "two/U.java": "package com.y;\nimport com.x.*;\nclass U { void g(B b){ b.f(); new B(); } }\n"}, "B.f", "::B", kind="sure")
keep("java.iface_impl", {"a/I.java": "package a;\npublic interface I { void f(); }\n", "a/B.java": "package a;\npublic class B implements I { public void f(){} }\n",
     "a/U.java": "package a;\nclass U { I i; void g(){ i.f(); } }\n"}, "B.f", "I.f")
keep("java.iface_default", {"a/I.java": "package a;\npublic interface I { default void f(){} }\n", "a/B.java": "package a;\npublic class B implements I { void g(){ f(); } }\n"}, "I.f", kind="sure")
keep("java.enum_const_body", {"a/E.java": "package a;\nenum E { X { void run(){ f(); } }; void f(){} }\n"}, "E.f", kind="sure")
keep("java.local_class", {"a/A.java": "package a;\nclass A { void m(){ class L { void q(){} } new L().q(); } }\n"}, "L.q")
keep("kt.pkg_dir_mismatch", {"src/one/B.kt": "package com.x.util\nfun f() {}\nclass B\n", "src/two/U.kt": "package com.y\nimport com.x.util.f\nimport com.x.util.B\nfun g() { f(); B() }\n"}, "::f", "::B", kind="sure")
keep("kt.kmp", {"common/src/commonMain/kotlin/B.kt": "package x\nexpect fun f()\n", "jvm/src/jvmMain/kotlin/B.kt": "package x\nactual fun f() {}\n", "common/src/commonMain/kotlin/U.kt": "package x\nfun g() { f() }\n"}, "::f")
keep("kt.companion", {"a/A.kt": "package a\nclass A { companion object { fun f() {} }\n fun g() { f() } }\n"}, "f", kind="sure")
keep("kt.object_member_import", {"a/O.kt": "package a\nobject O { fun f() {} }\n", "b/U.kt": "package b\nimport a.O.f\nfun g() { f() }\n"}, "O.f", kind="sure")
keep("cs.nested_ns", {"a/B.cs": "namespace Outer { namespace Inner { public class B { public static void F(){} } } }\n",
     "b/U.cs": "using B = Outer.Inner.B;\nclass U { void G(){ B.F(); new B(); } }\n"}, "B.F", "::B")
keep("cs.filescoped", {"a/B.cs": "namespace My.Lib;\npublic static class B { public static void F(){} }\n",
     "b/U.cs": "using static My.Lib.B;\nclass U { void G(){ F(); } }\n"}, "B.F", kind="sure")
keep("cs.partial", {"a/B1.cs": "namespace A { partial class P { void F(){} } }\n", "a/B2.cs": "namespace A { partial class P { void G(){ F(); } } }\n"}, "P.F", kind="sure")
keep("cs.global_static", {"a/B.cs": "namespace A { public static class H { public static void F(){} } }\n", "g.cs": "global using static A.H;\n", "b/U.cs": "class U { void G(){ F(); } }\n"}, "H.F", kind="sure")
keep("swift.ext_protocol", {"a/P.swift": "protocol P {}\nextension P { func f() {} }\n", "a/U.swift": "class U: P { func g() { f() } }\n"}, "P.f", kind="sure")
keep("swift.ext_of_type", {"a/B.swift": "class B {}\n", "a/E.swift": "extension B { func f() {} }\n", "a/U.swift": "class C: B { func g() { f() } }\n"}, "B.f", kind="sure")
keep("swift.nested_in_ext", {"a/B.swift": "struct B { struct Item {} }\n", "a/E.swift": "extension B { func g() { _ = Item() } }\n"}, "B.Item", kind="sure")
keep("rust.workspace", {"Cargo.toml": '[workspace]\nmembers=["core","app"]\n', "core/Cargo.toml": '[package]\nname="my-core"\n', "core/src/lib.rs": "pub fn zed() {}\npub struct S;\nimpl S { pub fn new() -> S { S } }\n",
     "app/Cargo.toml": '[package]\nname="app"\n[dependencies]\nmy-core={path="../core"}\n', "app/src/main.rs": "use my_core::zed;\nuse my_core::S;\nfn main() { zed(); S::new(); }\n"}, "::zed", "S.new", kind="sure")
keep("rust.reexport", {"src/lib.rs": "mod inner;\npub use inner::zed;\n", "src/inner.rs": "pub fn zed() {}\n", "tests/t.rs": "use mycrate::zed;\nfn t() { zed(); }\n", "Cargo.toml": '[package]\nname="mycrate"\n'}, "::zed", kind="sure")
keep("rust.mod_private_child", {"src/lib.rs": "mod a;\nfn zed() {}\n", "src/a.rs": "use super::*;\nfn m() { zed(); }\n"}, "lib.rs::zed", kind="sure")
keep("rust.trait_typed", {"src/a.rs": "pub trait T { fn f(&self); }\npub struct B;\nimpl T for B { fn f(&self) {} }\n", "src/u.rs": "use crate::a::T;\nfn g(x: &dyn T) { x.f(); }\n", "src/lib.rs": "mod a;\nmod u;\n"}, "f")
keep("go.work", {"go.work": "go 1.22\nuse (\n ./core\n ./app\n)\n", "core/go.mod": "module example.com/core\n", "core/b.go": "package core\nfunc Zed() {}\ntype B struct{}\nfunc (B) M() {}\n",
     "app/go.mod": "module example.com/app\n", "app/u.go": 'package app\nimport "example.com/core"\nfunc g(b core.B) { core.Zed(); b.M() }\n'}, "::Zed", "B.M", kind="sure")
keep("go.dot_repo", {"go.mod": "module x\n", "p/b.go": "package p\nfunc Zed() {}\n", "q/u.go": 'package q\nimport . "x/p"\nfunc g() { Zed() }\n'}, "::Zed", kind="sure")
0 and keep("go.embedded", {"p/a.go": "package p\ntype A struct{}\nfunc (A) M() {}\ntype B struct{ A }\n", "p/u.go": "package p\nfunc g(b B) { b.M() }\n"}, "A.M", kind="sure")
keep("php.psr4_classmap", {"composer.json": '{"autoload":{"classmap":["lib/"]}}', "lib/B.php": "<?php\nclass B { static function f() {} }\n", "web/u.php": "<?php\nnamespace App;\nfunction g() { \\B::f(); new \\B(); }\n"}, "B.f", "::B")
keep("php.global_fn_fallback", {"lib/h.php": "<?php\nfunction helper() {}\n", "web/u.php": "<?php\nnamespace App;\nfunction g() { helper(); \\helper(); }\n"}, "::helper", kind="sure")
keep("php.trait", {"app/T.php": "<?php\nnamespace App;\ntrait T {\n  function f() {}\n}\n", "app/U.php": "<?php\nnamespace App;\nclass U {\n  use T;\n  function g() { $this->f(); }\n}\n"}, "T.f", kind="sure")
keep("php.iface_typed", {"app/I.php": "<?php\nnamespace App;\ninterface I {\n  function f();\n}\n", "app/B.php": "<?php\nnamespace App;\nclass B implements I {\n  function f() {}\n}\n",
     "app/U.php": "<?php\nnamespace App;\nclass U {\n  function g(I $i) { $i->f(); }\n}\n"}, "B.f", "I.f")
keep("rb.include_repo", {"lib/m.rb": "module Lib\n  module M\n    def f\n    end\n  end\nend\n", "lib/u.rb": "class U\n  include Lib::M\n  def g\n    self.f\n  end\nend\n"}, "M.f", kind="sure")
keep("rb.duck", {"lib/a.rb": "class A\n  def m\n  end\nend\nclass Z\n  def m\n  end\nend\n", "lib/u.rb": "class U\n  def initialize(dep)\n    @a = dep\n  end\n  def d\n    @a = A.new\n  end\n  def g\n    @a.m\n  end\nend\n"}, "A.m", "Z.m")
keep("ts.ns_import_repo", {"lib/s.ts": "export class Client { send() {} }\n", "web/u.ts": "import * as S from '../lib/s';\nexport function g() { const c = new S.Client(); c.send(); }\n"}, "::Client", "Client.send", kind="sure")
keep("js.require_repo", {"lib/s.js": "class Client { static create() {} }\nmodule.exports = Client;\n", "web/u.js": "const Client = require('../lib/s');\nfunction g() { Client.create(); }\n"}, "Client.create", kind="sure")
keep("py.src_layout", {"src/pkg/__init__.py": "", "src/pkg/a.py": "def f():\n    pass\n", "tests/t.py": "from pkg.a import f\ndef test():\n    f()\n"}, "::f", kind="sure")
# ---------------- r14 P0-2 variants
NOTR = lambda *t: [("nosure", x) for x in t]
for place in ("z", "app"):
    for ext in ("js", "ts"):
        z = "export class Client { static build() {} }\nexport class Stripe { charge() {} }\n"
        for k, src in {
            "named_static": "import {Client} from 'vendor';\nexport function run() { Client.build(); }\n",
            "extends": "import {Client} from 'vendor';\nexport class E extends Client { r() { this.constructor.build(); } }\n",
            "default_new": "import Stripe from 'stripe';\nexport function run() { new Stripe().charge(); }\n",
            "default_var": "import Stripe from 'stripe';\nconst s = new Stripe();\nexport function run() { s.charge(); }\n",
            "ns_static": "import * as v from 'vendor';\nexport function run() { v.Client.build(); }\n",
            "ns_extends": "import * as v from 'vendor';\nexport class E extends v.Client {}\n",
            "scoped": "import {Client} from '@scope/vendor';\nexport function run() { Client.build(); new Client(); }\n",
            "subpath": "import Stripe from 'stripe/lib/x';\nexport function run() { new Stripe().charge(); }\n",
            "reexport_alias": "import {Client as C} from 'vendor';\nexport function run() { C.build(); new C(); }\nexport class E extends C {}\n",
        }.items():
            case(f"r14.{ext}.{k}.{place}", {f"{place}/z.{ext}": z, f"app/u.{ext}": src},
                 NOTR("Client.build", "Stripe.charge", "::Client", "::Stripe") + [("none", "I:::Client")])
    Z = lambda body: "<?php\nnamespace Z;\n" + body
    for k, (zsrc, usrc) in {
        "facade": (Z("class Log {\n    public static function info() {}\n}\n"), "use Illuminate\\Support\\Facades\\Log;\nfunction run() { Log::info(); }\n"),
        "carbon": (Z("class Carbon {\n    public function addDay() {}\n}\n"), "use Carbon\\Carbon;\nfunction run() { (new Carbon)->addDay(); }\n"),
        "carbon_var": (Z("class Carbon {\n    public function addDay() {}\n}\n"), "use Carbon\\Carbon;\nfunction run() { $d = new Carbon; $d->addDay(); }\n"),
        "fqn_static": (Z("class Client {\n    public static function build() {}\n}\n"), "function run() { \\Vendor\\Client::build(); }\n"),
        "fqn_extends": (Z("class Client {\n    public static function build() {}\n}\n"), "class U extends \\Vendor\\Client {\n    function run() { $this->build(); parent::build(); static::build(); self::build(); }\n}\n"),
        "usefn": (Z("function collect() {}\n"), "use function Vendor\\collect;\nfunction run() { collect(); }\n"),
        "model_this": (Z("class Model {\n    public function save() {}\n}\n"), "use Illuminate\\Database\\Eloquent\\Model;\nclass U extends Model {\n    function run() { $this->save(); }\n}\n"),
    }.items():
        case(f"r14.php.{k}.{place}", {f"{place}/z.php": zsrc, "app/u.php": "<?php\nnamespace App;\n" + usrc},
             NOTR("Log.info", "Carbon.addDay", "Client.build", "::collect", "Model.save", "::Carbon", "::Model", "::Client") + [("none", "I:::Client"), ("none", "I:::Model")])
    for k, (zsrc, usrc) in {
        "http": ("class Client\n  def self.build\n  end\nend\n", "class U\n  def run\n    HTTP::Client.build\n  end\nend\n"),
        "ar": ("class Base\n  def self.connection\n  end\nend\n", "class U\n  def run\n    ActiveRecord::Base.connection\n  end\nend\n"),
        "ar_sub": ("class Base\n  def self.connection\n  end\n  def save\n  end\nend\n", "class U < ActiveRecord::Base\n  def run\n    self.save\n    self.class.connection\n    U.connection\n  end\nend\n"),
        "nested_ns": ("module Api\n  class Client\n    def self.build\n    end\n  end\nend\n", "class U\n  def run\n    HTTP::Client.build\n  end\nend\n"),
    }.items():
        case(f"r14.rb.{k}.{place}", {f"{place}/z.rb": zsrc, "app/u.rb": usrc},
             NOTR("Client.build", "Base.connection", "Base.save") + [("none", "I:::Base")])
