import pathlib, tempfile, shutil, sys, logging
logging.disable(logging.WARNING)
import repo2graph.graph as G
def jv(extra_imp, body, what="new Foo()"):
    return {"a/A.java":"package a;\npublic class Foo { public static int make() { return 1; } }\n" if False else "package a;\npublic class Foo { public Foo() {} public static int make() { return 1; } }\n",
            "a/Foo.java":None}
CASES={
"go.g1":({"go.mod":"module x\n","a/new.go":"package a\nfunc New() int { return 1 }\n","a/run.go":"package a\nimport \"x/b\"\nfunc Run() int { b.Init(); return New() }\n","b/b.go":"package b\nfunc New() int { return 7 }\nfunc Init() {}\n"},"a/run.go::Run","a/new.go::New","b/b.go::New"),
"go.alias":({"go.mod":"module x\n","a/new.go":"package a\nfunc New() int { return 1 }\n","a/run.go":"package a\nimport c \"x/b\"\nfunc Run() int { c.Init(); return New() }\n","b/b.go":"package b\nfunc New() int { return 7 }\nfunc Init() {}\n"},"a/run.go::Run","a/new.go::New","b/b.go::New"),
"go.builtin":({"go.mod":"module x\n","a/run.go":"package a\nimport \"x/b\"\nfunc Run() int { b.Init(); return len(\"a\") }\n","b/b.go":"package b\nfunc len(s string) int { return 7 }\nfunc Init() {}\n"},"a/run.go::Run",None,"b/b.go::len"),
"go.nowhere":({"go.mod":"module x\n","a/run.go":"package a\nimport \"x/b\"\nfunc Run() int { b.Init(); return New() }\n","b/b.go":"package b\nfunc New() int { return 7 }\nfunc Init() {}\n"},"a/run.go::Run",None,"b/b.go::New"),
"go.dot":({"go.mod":"module x\n","a/run.go":"package a\nimport . \"x/b\"\nfunc Run() int { return New() }\n","b/b.go":"package b\nfunc New() int { return 7 }\n"},"a/run.go::Run","b/b.go::New",None),
"go.type":({"go.mod":"module x\n","a/new.go":"package a\ntype ID int\n","a/run.go":"package a\nimport \"x/b\"\nfunc Run() int { b.Init(); return int(ID(1)) }\n","b/b.go":"package b\ntype ID int\nfunc Init() {}\n"},"a/run.go::Run","a/new.go::ID","b/b.go::ID"),
"java.wild":({"a/Foo.java":"package a;\npublic class Foo { }\n","a/Run.java":"package a;\nimport b.*;\nclass Run { void run() { new Foo(); Bar.go(); } }\n","b/Foo.java":"package b;\npublic class Foo { }\n","b/Bar.java":"package b;\npublic class Bar { public static void go() {} }\n"},"a/Run.java::Run.run","a/Foo.java::Foo","b/Foo.java::Foo"),
"java.static_q":({"a/Foo.java":"package a;\npublic class Foo { public static void go() {} }\n","a/Run.java":"package a;\nimport b.*;\nclass Run { void run() { Foo.go(); Bar.go(); } }\n","b/Foo.java":"package b;\npublic class Foo { public static void go() {} }\n","b/Bar.java":"package b;\npublic class Bar { public static void go() {} }\n"},"a/Run.java::Run.run","a/Foo.java::Foo.go","b/Foo.java::Foo.go"),
"java.other_import":({"a/Foo.java":"package a;\npublic class Foo { public static void go() {} }\n","a/Run.java":"package a;\nimport b.Bar;\nclass Run { void run() { Foo.go(); new Foo(); } }\n","b/Foo.java":"package b;\npublic class Foo { public static void go() {} }\n","b/Bar.java":"package b;\npublic class Bar { }\n"},"a/Run.java::Run.run","a/Foo.java::Foo.go","b/Foo.java::Foo.go"),
"kt.wild":({"a/F.kt":"package a\nfun make() = 1\nclass Foo\n","a/R.kt":"package a\nimport b.*\nfun run() { make(); Foo(); other() }\n","b/F.kt":"package b\nfun make() = 2\nclass Foo\nfun other() = 0\n"},"a/R.kt::run","a/F.kt::make","b/F.kt::make"),
"kt.other_import":({"a/F.kt":"package a\nfun make() = 1\n","a/R.kt":"package a\nimport b.other\nfun run() { make(); other() }\n","b/F.kt":"package b\nfun make() = 2\nfun other() = 0\n"},"a/R.kt::run","a/F.kt::make","b/F.kt::make"),
"cs.using":({"A/Foo.cs":"namespace A { public class Foo { public static void Go() {} } }\n","A/Run.cs":"using B;\nnamespace A { class Run { void R() { Foo.Go(); new Foo(); Bar.Go(); } } }\n","B/Foo.cs":"namespace B { public class Foo { public static void Go() {} } public class Bar { public static void Go() {} } }\n"},"A/Run.cs::Run.R","A/Foo.cs::Foo.Go","B/Foo.cs::Foo.Go"),
"cs.using_new":({"A/Foo.cs":"namespace A { public class Foo { } }\n","A/Run.cs":"using B;\nnamespace A { class Run { void R() { new Foo(); Bar.Go(); } } }\n","B/Foo.cs":"namespace B { public class Foo { } public class Bar { public static void Go() {} } }\n"},"A/Run.cs::Run.R","A/Foo.cs::Foo","B/Foo.cs::Foo"),
"rs.use":({"Cargo.toml":"[package]\nname=\"x\"\n","src/lib.rs":"mod a;\nmod b;\n","src/a.rs":"use crate::b::init;\nfn make() -> i32 { 1 }\npub fn run() { init(); make(); }\n","src/b.rs":"pub fn make() -> i32 { 2 }\npub fn init() {}\n"},"src/a.rs::run","src/a.rs::make","src/b.rs::make"),
"rs.modfile":({"Cargo.toml":"[package]\nname=\"x\"\n","src/lib.rs":"mod b;\nfn make() -> i32 { 1 }\nmod a;\n","src/a.rs":"use super::*;\nuse crate::b::init;\npub fn run() { init(); make(); }\n","src/b.rs":"pub fn make() -> i32 { 2 }\npub fn init() {}\n"},"src/a.rs::run","src/lib.rs::make","src/b.rs::make"),
"swift.mod":({"Sources/A/Make.swift":"func make() -> Int { 1 }\n","Sources/A/Run.swift":"import B\nfunc run() { make(); other() }\n","Sources/B/B.swift":"public func make() -> Int { 2 }\npublic func other() {}\n"},"Sources/A/Run.swift::run","Sources/A/Make.swift::make","Sources/B/B.swift::make"),
"scala.other_import":({"a/F.scala":"package a\nobject Foo { def go() = 1 }\n","a/R.scala":"package a\nimport b.Bar\nobject R { def run() = { Foo.go(); Bar.go() } }\n","b/F.scala":"package b\nobject Foo { def go() = 2 }\nobject Bar { def go() = 3 }\n"},"a/R.scala::R.run","a/F.scala::Foo.go","b/F.scala::Foo.go"),
"cpp.ns":({"a/a.h":"namespace a { int New(); }\n","a/new.cc":"#include \"a.h\"\nnamespace a { int New() { return 1; } }\n","a/run.cc":"#include \"a.h\"\n#include \"../b/b.h\"\nnamespace a { int Run() { b::Init(); return New(); } }\n","b/b.h":"namespace b { inline int New() { return 7; } inline void Init() {} }\n"},"a/run.cc::a.Run","a/new.cc::a.New","b/b.h::b.New"),
"cpp.ns2":({"a/new.cc":"namespace a { int New() { return 1; } }\n","a/run.cc":"#include \"../b/b.h\"\nnamespace a { int New(); int Run() { b::Init(); return New(); } }\n","b/b.h":"namespace b { inline int New() { return 7; } inline void Init() {} }\n"},"a/run.cc::a.Run","a/new.cc::a.New","b/b.h::b.New"),
"go.generic":({"go.mod":"module x\n","a/new.go":"package a\nfunc New() int { return 1 }\n","a/run.go":"package a\nimport \"x/b\"\nfunc Run() { go b.New[int](); _ = b.ID(1) }\n","b/b.go":"package b\ntype ID int\nfunc New[T any]() int { return 7 }\n"},"a/run.go::Run","b/b.go::New","a/new.go::New"),
"go.dot_sub":({"go.mod":"module x\n","a/run.go":"package a\nimport (\n\t. \"x/pkg/b\"\n\t\"x/c\"\n)\nfunc Run() int { c.Init(); return New() }\n","pkg/b/b.go":"package b\nfunc New() int { return 7 }\n","c/c.go":"package c\nfunc New() int { return 7 }\nfunc Init(){}\n"},"a/run.go::Run","pkg/b/b.go::New","c/c.go::New"),
"java.noimport":({"a/Foo.java":"package a;\npublic class Foo { public static void go() {} }\n","a/Run.java":"package a;\nclass Run { void run() { Foo.go(); } }\n","b/Foo.java":"package b;\npublic class Foo { public static void go() {} }\n"},"a/Run.java::Run.run","a/Foo.java::Foo.go","b/Foo.java::Foo.go"),
"java.explicit":({"a/Foo.java":"package a;\npublic class Foo { public static void go() {} }\n","a/Run.java":"package a;\nimport b.Foo;\nclass Run { void run() { Foo.go(); } }\n","b/Foo.java":"package b;\npublic class Foo { public static void go() {} }\n"},"a/Run.java::Run.run","b/Foo.java::Foo.go","a/Foo.java::Foo.go"),
"kt.q_noimport":({"a/F.kt":"package a\nobject Foo { fun go() = 1 }\n","a/R.kt":"package a\nimport b.*\nfun run() { Foo.go() }\n","b/F.kt":"package b\nobject Foo { fun go() = 2 }\n"},"a/R.kt::run","a/F.kt::Foo.go","b/F.kt::Foo.go"),
"cs.q_alias":({"A/Foo.cs":"namespace A { public class Foo { public static void Go() {} } }\n","A/Run.cs":"using Foo = B.Foo;\nnamespace A { class Run { void R() { Foo.Go(); } } }\n","B/Foo.cs":"namespace B { public class Foo { public static void Go() {} } }\n"},"A/Run.cs::Run.R","B/Foo.cs::Foo.Go",None),
"swift.q":({"Sources/A/Make.swift":"struct Foo { static func go() {} }\n","Sources/A/Run.swift":"import B\nfunc run() { Foo.go() }\n","Sources/B/B.swift":"public struct Foo { public static func go() {} }\n"},"Sources/A/Run.swift::run","Sources/A/Make.swift::Foo.go","Sources/B/B.swift::Foo.go"),
"swift.only_import":({"Sources/A/Run.swift":"import B\nfunc run() { make() }\n","Sources/B/B.swift":"public func make() -> Int { 2 }\n"},"Sources/A/Run.swift::run","Sources/B/B.swift::make",None),
"cpp.using":({"a/run.cc":"#include \"../b/b.h\"\nusing b::Make;\nnamespace a { int Run() { return Make(); } }\n","b/b.h":"namespace b { inline int Make() { return 7; } }\n"},"a/run.cc::a.Run","b/b.h::b.Make",None),
"cpp.global":({"a/run.cc":"#include \"../b/b.h\"\nnamespace a { int Make() { return 1; } int Run() { return Make(); } }\n","b/b.h":"inline int Make() { return 7; }\n"},"a/run.cc::a.Run","a/run.cc::a.Make","b/b.h::Make"),
"py.ctl":({"a/__init__.py":"","a/new.py":"def New(): pass\n","a/run.py":"import b.b\ndef run():\n    b.b.Init()\n    New()\n","b/__init__.py":"","b/b.py":"def New(): pass\ndef Init(): pass\n"},"a/run.py::run",None,"b/b.py::New"),
}
for name,(files,src,want,bad) in CASES.items():
    if len(sys.argv)>1 and not any(a in name for a in sys.argv[1:]): continue
    d=pathlib.Path(tempfile.mkdtemp(dir='.'))
    for f,t in files.items():
        (d/f).parent.mkdir(parents=True,exist_ok=True); (d/f).write_text(t)
    g=G.build(d,jobs=1)
    got={e['dst'].split('sym:')[-1]:(e['confidence'],e.get('resolution_kind')) for e in g.edges if e['type'] in('CALLS',) and e['src']=='sym:'+src}
    bads=[k for k in got if bad and (k==bad or k.startswith(bad+'.'))]
    wants=[k for k in got if want and (k==want or k.startswith(want+'.'))]
    ok = not bads and (not want or wants)
    print("ok  " if ok else "FAIL", name, got)
    shutil.rmtree(d)
