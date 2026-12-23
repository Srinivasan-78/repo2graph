import os,sys,pathlib
r=pathlib.Path(sys.argv[1]); r.mkdir(parents=True)
def w(p,t):
    p=r/p; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(t)
w('a"b\'c.py','def f():\n    "doc \\" </script><script>alert(1)</script> ` ${x} \\\\u0022"\n    return g()\ndef g():\n    pass\n')
w('<!--<script>/x.py','class K:\n    def m(self): self.n()\n    def n(self): pass\n')
w('</script>.py','def h(): pass\n')
w('pipe|`tick`*[x](y).py','def i(): h()\n')
w('<img src=x onerror=alert(1)>.py','def j(): pass\n')
w('uni\U0001F600.py','def k(): pass\n')
w('a.ts','export function `x`(){}\nexport const o = {"</script>": () => 1, "a\\nb"(){}, "q\'\\"q"(){}}\n')
w('r.md','# </script> `x` | <b>\n\ntext\n## ]]> &amp; \x0c \n\nmore\n')
w('pkg.json','{"name":"</script>","dependencies":{"\\"evil\\n":"1"}}')
w('R.java','import a.b; class R { void f(int a){} void f(String b){ f(1);} }\n')
