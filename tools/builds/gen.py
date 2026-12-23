import sys
R=range
def J(xs): return "".join(xs)
def gen(lang, shape, n):
    f = []
    d = min(n, 1000)
    if lang=="java":
        if shape=="funcs": return "A.java", "public class A {\n"+J(f"  public int f{i}(int x) {{ return f{i-1 if i else 0}(x); }}\n" for i in R(n))+"}\n"
        if shape=="classes": return "A.java", J(f"class C{i} extends C{i-1 if i else 'x'} {{ int m(C{i} o) {{ return o.m(o); }} }}\n" for i in R(n))
        if shape=="big": return "A.java", "class A {\n void f() {\n"+J(f"  int v{i} = g{i}(1); h.use(v{i});\n" for i in R(n))+" }\n}\n"
        if shape=="imports": return "A.java", J(f"import p{i}.Q{i};\n" for i in R(n))+"class A { void f(){\n"+J(f" new Q{i}().go();\n" for i in R(n))+"}}\n"
        if shape=="nest": return "A.java", "class A { void f(){\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}}\n"
    if lang=="csharp":
        if shape=="funcs": return "A.cs", "namespace N {\npublic class A {\n"+J(f"  public int F{i}(int x) {{ return F{i-1 if i else 0}(x); }}\n" for i in R(n))+"}\n}\n"
        if shape=="classes": return "A.cs", "namespace N {\n"+J(f"class C{i} : C{i-1 if i else 'x'} {{ int M(C{i} o) {{ return o.M(o); }} }}\n" for i in R(n))+"}\n"
        if shape=="big": return "A.cs", "class A {\n void F() {\n"+J(f"  var v{i} = G{i}(1); h.Use(v{i});\n" for i in R(n))+" }\n}\n"
        if shape=="imports": return "A.cs", J(f"using P{i}.Q{i};\n" for i in R(n))+"class A { void F(){\n"+J(f" new Q{i}().Go();\n" for i in R(n))+"}}\n"
        if shape=="nest": return "A.cs", "class A { void F(){\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}}\n"
    if lang in ("typescript","javascript"):
        e = "a.ts" if lang=="typescript" else "a.js"
        t = ": number" if lang=="typescript" else ""
        if shape=="funcs": return e, J(f"export function f{i}(x{t}) {{ return f{i-1 if i else 0}(x); }}\n" for i in R(n))
        if shape=="classes": return e, J(f"export class C{i} extends C{i-1 if i else 'x'} {{ m(x{t}) {{ return this.m(x); }} }}\n" for i in R(n))
        if shape=="big": return e, "export function f() {\n"+J(f"  const v{i} = g{i}(1); h.use(v{i});\n" for i in R(n))+"}\n"
        if shape=="imports": return e, J(f"import {{ q{i} }} from './m{i}';\n" for i in R(n))+"export function f(){\n"+J(f" q{i}();\n" for i in R(n))+"}\n"
        if shape=="nest": return e, "export function f(){\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}\n"
    if lang=="go":
        if shape=="funcs": return "a.go", "package a\n"+J(f"func F{i}(x int) int {{ return F{i-1 if i else 0}(x) }}\n" for i in R(n))
        if shape=="classes": return "a.go", "package a\n"+J(f"type C{i} struct {{ C{i-1 if i else 'x'} }}\nfunc (c *C{i}) M(o *C{i}) int {{ return o.M(o) }}\n" for i in R(n))
        if shape=="big": return "a.go", "package a\nfunc F() {\n"+J(f"  v{i} := g{i}(1)\n  h.Use(v{i})\n" for i in R(n))+"}\n"
        if shape=="imports": return "a.go", "package a\nimport (\n"+J(f' "x/p{i}"\n' for i in R(n))+")\nfunc F(){\n"+J(f" p{i}.Go()\n" for i in R(n))+"}\n"
        if shape=="nest": return "a.go", "package a\nfunc F(){\n"+J("if x(1) {\n" for i in R(n))+"}"*n+"}\n"
    if lang=="python":
        if shape=="funcs": return "a.py", J(f"def f{i}(x):\n    return f{i-1 if i else 0}(x)\n" for i in R(n))
        if shape=="classes": return "a.py", J(f"class C{i}(C{i-1 if i else 'x'}):\n    def m(self, o: 'C{i}'):\n        return self.m(o) + o.m(o)\n" for i in R(n))
        if shape=="big": return "a.py", "def f():\n"+J(f"    v{i} = g{i}(1)\n    h.use(v{i})\n" for i in R(n))
        if shape=="imports": return "a.py", J(f"from m{i} import q{i}\n" for i in R(n))+"def f():\n"+J(f"    q{i}()\n" for i in R(n))
        if shape=="nest": return "a.py", "def f():\n"+J(" "*(i+1)+"if x(1):\n" for i in R(min(n,90)))+" "*(min(n,90)+1)+"pass\n"+J(f"def g{i}():\n  def h():\n    return g{i}()\n  return h()\n" for i in R(n))
    if lang=="rust":
        if shape=="funcs": return "a.rs", J(f"pub fn f{i}(x: i32) -> i32 {{ f{i-1 if i else 0}(x) }}\n" for i in R(n))
        if shape=="classes": return "a.rs", J(f"pub struct C{i};\nimpl C{i} {{ fn m(&self, o: &C{i}) -> i32 {{ self.m(o) + o.m(o) }} }}\n" for i in R(n))
        if shape=="big": return "a.rs", "fn f() {\n"+J(f"  let v{i} = g{i}(1); h.use_(v{i});\n" for i in R(n))+"}\n"
        if shape=="imports": return "a.rs", J(f"use crate::m{i}::q{i};\n" for i in R(n))+"fn f(){\n"+J(f" q{i}();\n" for i in R(n))+"}\n"
        if shape=="nest": return "a.rs", "fn f(){\n"+J("if x(1) {\n" for i in R(n))+"}"*n+"}\n"
    if lang in ("c","cpp"):
        e="a.c" if lang=="c" else "a.cpp"
        if shape=="funcs": return e, J(f"int f{i}(int x) {{ return f{i-1 if i else 0}(x); }}\n" for i in R(n))
        if shape=="classes": return e, (J(f"class C{i} : public C{i-1 if i else 'x'} {{ public: int m(C{i}& o) {{ return o.m(o); }} }};\n" for i in R(n)) if lang=="cpp" else J(f"struct S{i} {{ int (*m)(int); }};\nint u{i}(struct S{i}* s) {{ return s->m(u{i}(s)); }}\n" for i in R(n)))
        if shape=="big": return e, "void f() {\n"+J(f"  int v{i} = g{i}(1); h.use(v{i});\n" for i in R(n))+"}\n"
        if shape=="imports": return e, J(f'#include "h{i}.h"\n' for i in R(n))+"void f(){\n"+J(f" q{i}();\n" for i in R(n))+"}\n"
        if shape=="nest": return e, "void f(){\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}\n"
    if lang=="ruby":
        if shape=="funcs": return "a.rb", J(f"def f{i}(x)\n  f{i-1 if i else 0}(x)\nend\n" for i in R(n))
        if shape=="classes": return "a.rb", J(f"class C{i} < C{i-1 if i else 'x'}\n  def m(o)\n    self.m(o)\n    o.m(o)\n  end\nend\n" for i in R(n))
        if shape=="big": return "a.rb", "def f\n"+J(f"  v{i} = g{i}(1)\n  h.use(v{i})\n" for i in R(n))+"end\n"
        if shape=="imports": return "a.rb", J(f"require_relative 'm{i}'\n" for i in R(n))+"def f\n"+J(f" q{i}()\n" for i in R(n))+"end\n"
        if shape=="nest": return "a.rb", "def f\n"+J("if x(1)\n" for i in R(n))+"end\n"*n+"end\n"
    if lang=="php":
        if shape=="funcs": return "a.php", "<?php\n"+J(f"function f{i}($x) {{ return f{i-1 if i else 0}($x); }}\n" for i in R(n))
        if shape=="classes": return "a.php", "<?php\n"+J(f"class C{i} extends C{i-1 if i else 'x'} {{ function m(C{i} $o) {{ return $this->m($o) + $o->m($o); }} }}\n" for i in R(n))
        if shape=="big": return "a.php", "<?php\nfunction f() {\n"+J(f"  $v{i} = g{i}(1); $h->use($v{i});\n" for i in R(n))+"}\n"
        if shape=="imports": return "a.php", "<?php\n"+J(f"use P\\Q{i};\n" for i in R(n))+"function f(){\n"+J(f" new Q{i}();\n" for i in R(n))+"}\n"
        if shape=="nest": return "a.php", "<?php\nfunction f(){\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}\n"
    if lang in ("kotlin","swift","scala"):
        e={"kotlin":"a.kt","swift":"a.swift","scala":"a.scala"}[lang]
        kw={"kotlin":"fun","swift":"func","scala":"def"}[lang]
        val={"kotlin":"val","swift":"let","scala":"val"}[lang]
        eq=" =" if lang=="scala" else ""
        arrow={"kotlin":": Int","swift":" -> Int","scala":": Int"}[lang]
        sup=lambda i:{"kotlin":f" : C{i-1 if i else 'x'}()","swift":f" : C{i-1 if i else 'x'}","scala":f" extends C{i-1 if i else 'x'}"}[lang]
        if shape=="funcs": return e, J(f"{kw} f{i}(x: Int){arrow}{eq} {{ return f{i-1 if i else 0}(x) }}\n" for i in R(n))
        if shape=="classes": return e, J(f"class C{i}{sup(i)} {{ {kw} m(o: C{i}){arrow}{eq} {{ return o.m(o) }} }}\n" for i in R(n))
        if shape=="big": return e, f"{kw} f(){eq} {{\n"+J(f"  {val} v{i} = g{i}(1)\n  h.use(v{i})\n" for i in R(n))+"}\n"
        if shape=="imports": return e, J(f"import p{i}.Q{i}\n" for i in R(n))+f"{kw} f(){eq} {{\n"+J(f" Q{i}()\n" for i in R(n))+"}\n"
        if shape=="nest": return e, f"{kw} f(){eq} {{\n"+J("if (x(1)) {\n" for i in R(n))+"}"*n+"}\n"
    if lang=="bash":
        if shape=="funcs": return "a.sh", J(f"f{i}() {{ f{i-1 if i else 0} 1; }}\n" for i in R(n))
        if shape=="classes": return "a.sh", J(f"V{i}=1\nfunction g{i} {{ echo $V{i}; g{i}; }}\n" for i in R(n))
        if shape=="big": return "a.sh", "f() {\n"+J(f"  v{i}=$(g{i} 1); h{i} \"$v{i}\"\n" for i in R(n))+"}\n"
        if shape=="imports": return "a.sh", J(f"source ./m{i}.sh\n" for i in R(n))+"f(){\n"+J(f" q{i}\n" for i in R(n))+"}\n"
        if shape=="nest": return "a.sh", "f(){\n"+J("if x; then\n" for i in R(n))+"echo\n"+"fi\n"*n+"}\n"
    if lang=="lua":
        if shape=="funcs": return "a.lua", J(f"function f{i}(x) return f{i-1 if i else 0}(x) end\n" for i in R(n))
        if shape=="classes": return "a.lua", J(f"C{i} = {{}}\nfunction C{i}:m(o) return self:m(o) end\n" for i in R(n))
        if shape=="big": return "a.lua", "function f()\n"+J(f"  local v{i} = g{i}(1)\n  h.use(v{i})\n" for i in R(n))+"end\n"
        if shape=="imports": return "a.lua", J(f"local q{i} = require('m{i}')\n" for i in R(n))+"function f()\n"+J(f" q{i}.go()\n" for i in R(n))+"end\n"
        if shape=="nest": return "a.lua", "function f()\n"+J("if x(1) then\n" for i in R(n))+"end\n"*n+"end\n"
    if lang=="hcl":
        if shape=="funcs": return "a.tf", J(f'resource "a" "r{i}" {{\n  x = a.r{i-1 if i else 0}.id\n}}\n' for i in R(n))
        if shape=="classes": return "a.tf", J(f'variable "v{i}" {{}}\noutput "o{i}" {{ value = var.v{i} }}\n' for i in R(n))
        if shape=="big": return "a.tf", 'locals {\n'+J(f"  v{i} = local.v{i-1 if i else 0}\n" for i in R(n))+"}\n"
        if shape=="imports": return "a.tf", J(f'module "m{i}" {{ source = "./m{i}" }}\n' for i in R(n))
        if shape=="nest": return "a.tf", 'resource "a" "r" {\n'+"b {\n"*n+"}\n"*n+"}\n"
    return None
LANGS="java csharp typescript javascript go python rust c cpp ruby php kotlin swift scala bash lua hcl".split()
SHAPES="funcs classes flat big imports nest".split()
_g=gen
def gen(lang, shape, n):
    if shape!="flat": return _g(lang,shape,n)
    name,text=_g(lang,"classes",n)
    import re
    text=re.sub(r" extends C(\d+|x)(\(\))?| : public C(\d+|x)| : C(\d+|x)(\(\))?| < C(\d+|x)|\(C(\d+|x)\):|(?<=struct \{) C(\d+|x)(?= \})",lambda m: ":" if m.group(0).endswith("):") else "",text)
    return name,text

_g2=gen
def gen(lang, shape, n):
    if shape!="rich": return _g2(lang,shape,n)
    R=range; J="".join
    if lang=="java": return "A.java", "public class A {\n"+J(f"  /** doc {i} */\n  @Override\n  public String f{i}(A other, int x) {{ StringBuilder sb = new StringBuilder(); sb.append(x); other.f{i-1 if i else 0}(this, x); this.field.toString(); return sb.toString(); }}\n" for i in R(n))+"  private A field;\n}\n"
    if lang=="csharp": return "A.cs", "namespace N {\npublic class A {\n"+J(f"  /// doc\n  [Obsolete]\n  public string F{i}(A other, int x) {{ var sb = new StringBuilder(); sb.Append(x); other.F{i-1 if i else 0}(this, x); _field.ToString(); return sb.ToString(); }}\n" for i in R(n))+"  private A _field;\n}\n}\n"
    if lang=="typescript": return "a.ts", J(f"export class C{i} {{ private a: C{i-1 if i else 0}; m{i}(x: number): string {{ const y = new C{i}(); y.m{i}(x); this.a.m{i-1 if i else 0}(x); return String(x); }} }}\n" for i in R(n))
    if lang=="go": return "a.go", "package a\ntype S struct{ s *S }\n"+J(f"// F{i} doc\nfunc (s *S) F{i}(o *S, x int) error {{ y := &S{{}}; y.F{i}(o, x); s.s.F{i-1 if i else 0}(o, x); return nil }}\n" for i in R(n))
    if lang=="python": return "a.py", "class A:\n"+J(f"    def f{i}(self, o: 'A', x=1):\n        y = A()\n        y.f{i}(o)\n        self.f{i-1 if i else 0}(o)\n        o.f{i}(o)\n" for i in R(n))
