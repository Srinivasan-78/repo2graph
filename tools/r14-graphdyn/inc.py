import pathlib, shutil, io, contextlib, json
from repo2graph.cli import main
W=pathlib.Path("inc"); shutil.rmtree(W, ignore_errors=True)
def w(p,t): f=W/"src"/p; f.parent.mkdir(parents=True,exist_ok=True); f.write_text(t)
def build(out):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try: main(["build", str(W/"src"), "-o", str(out), "--jobs","1"])
        except SystemExit as e: assert not e.code, e.code
    return sorted(l for f in ("agent/nodes.jsonl","agent/edges.jsonl") for l in (out/f).read_text().splitlines())
base={"lib/mod.js":"export function f(){}\n","lib/index.js":"export * from './mod';\n","app/main.js":"import {f} from '../lib';\nexport function run(){ f() }\n",
"zzz/other.js":"export function f(){}\n","lib/c.js":"module.exports = require('./d')\n","lib/d.js":"exports.g = function(){}\n","app/c.js":"const m = require('../lib/c');\nfunction go(){ m.g() }\n",
"py/__init__.py":"from .a import h\n","py/a.py":"def h(): pass\n","py/b.py":"def h(): pass\n","u.py":"from py import h\ndef run():\n    h()\n",
"rb/base.rb":"class Base\n  def m; end\nend\n","rb/s.rb":"class S < Base\n  def m\n    super\n  end\nend\n",
"php/L.php":"<?php\nnamespace L;\nclass C { function p(){} }\n","php/U.php":"<?php\nnamespace U;\nuse L\\C as B;\nclass U extends B { function r(){ parent::p(); } }\n",
"tsconfig.json":'{"compilerOptions":{"baseUrl":".","paths":{"@l/*":["ts/x/*"]}}}',"ts/x/m.ts":"export function q(){}\n","ts/y/m.ts":"export function q(){}\n","ts/u.ts":"import {q} from '@l/m';\nexport function run(){ q() }\n",
"package.json":'{"name":"r"}'}
steps=[("value export",{"lib/mod.js":"export const f = wrap(x);\n"}),("function again",{"lib/mod.js":"export function f(){}\n"}),("barrel retarget",{"lib/index.js":"export * from '../zzz/other';\n"}),
("barrel remove",{"lib/index.js":None}),("barrel back",{"lib/index.js":"export * from './mod';\n"}),("cjs target",{"lib/c.js":"module.exports = {}\n"}),("cjs back",{"lib/c.js":"module.exports = require('./d')\n"}),
("delete d",{"lib/d.js":None}),("py init",{"py/__init__.py":"from .b import h\n"}),("py value",{"py/b.py":"h = make()\n"}),("rb base",{"rb/base.rb":"class Base\nend\n"}),
("php ns",{"php/L.php":"<?php\nnamespace M;\nclass C { function p(){} }\n"}),("tsconfig",{"tsconfig.json":'{"compilerOptions":{"baseUrl":".","paths":{"@l/*":["ts/y/*"]}}}'}),("add shadow",{"lib.js":"export function f(){}\n"}),("add ts",{"ts/x/m.d.ts":"export declare function q(): void;\n"})]
for p,t in base.items(): w(p,t)
build(W/"inc")
for name,ed in steps:
    for p,t in ed.items():
        if t is None: (W/"src"/p).unlink()
        else: w(p,t)
    a=build(W/"inc"); shutil.rmtree(W/"clean",ignore_errors=True); b=build(W/"clean")
    d=set(a)^set(b)
    print(name, len(a), "OK" if a==b else "DIFF %d %s"%(len(d), list(d)[:3]))
print(sorted(p.name for p in (W/"clean").iterdir()))
