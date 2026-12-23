import sys, tempfile, pathlib, textwrap
from repo2graph.graph import build
def run(files):
    d=pathlib.Path(tempfile.mkdtemp())
    for p,t in files.items():
        (d/p).parent.mkdir(parents=True,exist_ok=True); (d/p).write_text(t)
    g=build(d,jobs=1)
    return sorted((e["type"],e["src"].split(":",1)[1],e["dst"].split(":",1)[1],e.get("confidence",1.0)) for e in g.edges if e["type"] in("CALLS","INHERITS","CALLS_EXTERNAL"))
def case(tag, files, src="main"):
    got=[x for x in run(files) if x[1].startswith(src)]
    print(tag, [(x[0][:6],x[2],x[3]) for x in got])
other={"zzz/other.js":"export function f(){}\nexport class K {}\n"}
M="import {f} from '../lib/mod';\nexport function run(){ f(); }\n"
for tag,mod in {"wrap":"export const f = wrap(impl);\n","destr":"export const { f } = makeApi();\n","multi":"export const {\n  a,\n  f,\n} = makeApi();\n",
 "ext":"export {f} from 'pkg';\n","extimp":"import {f} from 'pkg';\nexport {f};\n","barrel-val":"export * from './v';\n","alias":"export const f = other.f;\n","unknown":"declare_something();\n"}.items():
    case("js "+tag,{**other,"lib/mod.js":mod,"lib/v.js":"export const f = wrap(x);\n","app/main.js":M},"app/main")
case("js default",{"zzz/o.js":"export function make(){}\n","lib/mod.js":"export default makeApi();\n","app/main.js":"import make from '../lib/mod';\nexport function run(){ make(); }\n"},"app/main")
case("js cjs-val",{**other,"lib/mod.js":"exports.f = wrap(x);\n","app/main.js":"const {f} = require('../lib/mod');\nfunction run(){ f(); }\n"},"app/main")
case("js cjs-whole",{"zzz/o.js":"export function g(){}\n","lib/mod.js":"module.exports = makeApp();\n","app/main.js":"const g = require('../lib/mod');\nfunction run(){ g(); }\n"},"app/main")
case("js cjs-forward",{**other,"index.js":"module.exports = require('./lib/impl');\n","lib/impl.js":"module.exports = create;\nfunction create(){}\n","app/main.js":"const express = require('../');\nfunction run(){ express(); }\n"},"app/main")
case("js barrel-ok",{**other,"lib/index.js":"export * from './a';\n","lib/a.js":"export function f(){}\n","app/main.js":"import {f} from '../lib';\nexport function run(){ f(); }\n"},"app/main")
case("js rename-ok",{**other,"lib/index.js":"export {g as f} from './a';\n","lib/a.js":"export function g(){}\n","app/main.js":"import {f} from '../lib';\nexport function run(){ f(); }\n"},"app/main")
case("js base",{"zzz/o.js":"export class Base {}\n","lib/mod.js":"export const Base = makeBase();\n","app/main.js":"import {Base} from '../lib/mod';\nexport class C extends Base {}\n"},"app/main")
z={"z.py":"def f():\n    pass\n","pkg/__init__.py":""}
m="from .mod import f\ndef run():\n    f()\n"
for tag,mod in {"partial":"f = partial(g, 1)\n","meth":"f = inst.run\n","lambda":"f = lambda: 1\n","cache":"f = lru_cache(None)(g)\n","tuple":"f, g = make()\n","alias":"f = other.f\n",
 "cond":"try:\n    from ._x import f\nexcept ImportError:\n    def f():\n        pass\n","getattr":"def __getattr__(n):\n    pass\n","ext":"from json import f\n","cycle":"from .main import f\n","indented":"if X:\n    f = make()\n","star":"from .v import *\n","nothing":"pass\n"}.items():
    case("py "+tag,{**z,"pkg/mod.py":mod,"pkg/v.py":"f = make()\n","pkg/main.py":m},"pkg/main")
case("py abs",{**z,"pkg/mod.py":"f = make()\n","main.py":"from pkg.mod import f as h\nfrom pkg.mod import f\ndef run():\n    f()\n    h()\n","zz/h.py":"def h():\n    pass\n"})
case("py init",{**z,"pkg/__init__.py":"from .impl import f\n","pkg/impl.py":"def f():\n    pass\n","main.py":"from pkg import f\ndef run():\n    f()\n"})
case("lua",{"mod.lua":"local M = {}\nM.f = wrap(x)\nreturn M\n","z.lua":"function f() end\n","main.lua":"local f = require('mod').f\nfunction run() f() end\n"})
case("lua2",{"mod.lua":"local M = {}\nM.f = wrap(x)\nreturn M\n","z.lua":"function f() end\n","main.lua":"local m = require('mod')\nlocal f = m.f\nfunction run() f() end\n"})
case("php",{"lib/m.php":"<?php\nnamespace App\\Lib;\n$f = 1;\n","z.php":"<?php\nfunction f() {}\n","main.php":"<?php\nuse function App\\Lib\\f;\nfunction run() { f(); }\n"})
case("rb super top",{"main.rb":"def go\n  super\nend\n"})
