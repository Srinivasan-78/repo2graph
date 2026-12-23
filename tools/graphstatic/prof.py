import pathlib, tempfile, time, shutil, sys
import repo2graph.graph as G
N=int(sys.argv[1])
def gen(lang,n):
    I=range(n)
    if lang=="kotlin": return {"a/B.kt":"package x\n"+"".join(f"class C{i} {{\n  fun go{i}() = 1\n  fun use{i}(v: C{i}) {{ v.go{i}(); shared(); ext{i}() }}\n}}\n" for i in I),"h/E.kt":"package y\n"+"".join(f"fun T.ext{i}() = 1\nfun T.shared{i}() = 1\n" for i in I)+"class T {\n  fun shared() = 1\n}\n"}
    if lang=="scala": return {"a/B.scala":"package x\n"+"".join(f"class C{i} {{ def go{i}() = 1; def use{i}(v: C{i}) = {{ v.go{i}(); shared() }} }}\n" for i in I),"h/E.scala":"package x\npackage object T { def shared() = 1 }\n"}
    if lang=="swift": return {"B.swift":"".join(f"class C{i} {{\n  func go{i}() {{}}\n  func use{i}(v: C{i}) {{ v.go{i}(); shared(); f(.go{i}()) }}\n}}\n" for i in I),"E.swift":"class T { func shared() {} }\n"}
    if lang=="java": return {"a/B.java":"package x;\nclass B {\n"+"".join(f"  void go{i}() {{}}\n  void use{i}(Object v, B b) {{ if (v instanceof B) {{ ((B) v).go{i}(); }} b.go{i}(); shared(); }}\n" for i in I)+"}\nclass T { void shared() {} }\n"}
    if lang=="csharp": return {"B.cs":"namespace X {\nclass B {\n"+"".join(f"  void Go{i}() {{}}\n  void Use{i}(B b) {{ b?.Go{i}(); Shared(); }}\n" for i in I)+"}\nclass T { void Shared() {} }\n}\n"}
    if lang=="php": return {"a.php":"<?php\nnamespace X;\n"+"".join(f"class C{i} {{ function go{i}() {{}} function use{i}($v) {{ if ($v instanceof C{i}) {{ $v->go{i}(); }} \\Ext\\f{i}(); C{i}::go{i}(); }} }}\n" for i in I)}
    if lang=="ruby": return {"a.rb":"module X\n"+"".join(f"class C{i}\n  def go{i}; end\n  def use{i}(v)\n    C{i}.new.go{i}\n    self.class.go{i}\n    Ext::Y.go{i}\n  end\nend\n" for i in I)+"end\n"}
    if lang=="javascript": return {"a.js":"".join(f"const e{i} = require('ext{i}');\nfunction go{i}() {{ e{i}.go{i}(); go{i}() }}\n" for i in I)}
import cProfile,pstats
for lang in [sys.argv[2]]:
    d=pathlib.Path(tempfile.mkdtemp(dir='.'))
    for name,t in gen(lang,N).items():
        (d/name).parent.mkdir(parents=True,exist_ok=True); (d/name).write_text(t)
    pr=cProfile.Profile(); pr.enable(); G.build(d,jobs=1); pr.disable(); pstats.Stats(pr).sort_stats("tottime").print_stats("graph.py",10)
    shutil.rmtree(d)
