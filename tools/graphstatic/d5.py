import repo2graph.graph as G, pathlib, tempfile, shutil
o=G._CallResolver._decide
def g(self,rel,sym,sid,cal,facts,in_type):
    if cal.startswith("Zap"): print(rel, facts.details.get(cal))
    return o(self,rel,sym,sid,cal,facts,in_type)
G._CallResolver._decide=g
files={"a.cs":"class A { void M(B x, C y) { x?.Zap1(); y.P?.Zap2(); x?.Q.Zap3(); Zap4?.Invoke(); x!.Zap5(); x?.Zap6<int>(); this.q?.Zap7(); x?.Zap8()?.Zap9(); F().Zap0(); arr[0].ZapA(); ((B)y).ZapB(); } }\n",
"b.kt":"fun m(x: B?) { x?.Zap1(); x!!.Zap2(); x?.p?.Zap3(); f()?.Zap4(); xs[0].Zap5(); (x as B).Zap6() }\n",
"c.swift":"func m(x: B?) { x?.Zap1(); x!.Zap2(); x?.p?.Zap3(); f()?.Zap4(); xs[0].Zap5(); (x as! B).Zap6(); x.map { $0.Zap7() } }\n",
"d.scala":"object O { def m(x: B) = { x.Zap1(); x.p.Zap2(); f().Zap3(); xs(0).Zap4(); x.Zap5[Int](); new B().Zap6() } }\n",
"e.java":"class E { void m(B x) { x.p().Zap1(); ((B)x).Zap2(); xs[0].Zap3(); x.<Integer>Zap4(); new B().Zap5(); E.super.Zap6(); } }\n",
"f.cpp":"void m(B* x) { x->Zap1(); x->p->Zap2(); f()->Zap3(); xs[0].Zap4(); (*x).Zap5(); x->Zap6<int>(); x->template Zap7<int>(); static_cast<B*>(x)->Zap8(); }\n",
}
d=pathlib.Path(tempfile.mkdtemp(dir='.'))
for n,t in files.items(): (d/n).write_text(t)
(d/"z.cs").write_text("class Z { void Zap1(){} void Zap2(){} void Zap3(){} void Zap4(){} void Zap5(){} void Zap6(){} void Zap7(){} void Zap8(){} void Zap9(){} void Zap0(){} void ZapA(){} void ZapB(){} }\n")
for e in ("kt","swift","scala","java","cpp"):
    body={"kt":"class Z { "+" ".join(f"fun Zap{i}(){{}}" for i in range(9))+" }\n","swift":"class Z { "+" ".join(f"func Zap{i}(){{}}" for i in range(9))+" }\n",
    "scala":"class Z { "+"; ".join(f"def Zap{i}() = 1" for i in range(9))+" }\n","java":"class Z { "+" ".join(f"void Zap{i}(){{}}" for i in range(9))+" }\n","cpp":"class Z { "+" ".join(f"void Zap{i}(){{}}" for i in range(9))+" };\n"}[e]
    (d/f"z.{e}").write_text(body)
G.build(d,jobs=1); shutil.rmtree(d)
