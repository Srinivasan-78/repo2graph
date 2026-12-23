from t import case
import json
T = "const app = require('../lib/app');\nit('r', function(){ app.go('a') });\n"
def edges(n): print("   ", [(e["src"][4:], e["dst"], e["confidence"]) for e in map(json.loads, open(f"rep/{n}/.r2g/agent/edges.jsonl")) if e["type"].startswith("CALLS") and ("paint" in e["dst"])])
proto = "function View(n){ this.n = n }\nView.prototype.paint = function paint(o){ return o.toUpperCase() };\nmodule.exports = View;\n"
cls = "class View { paint(o){ return o.toUpperCase() } }\nmodule.exports = View;\n"
def F(view, app): return {"lib/view.js": view, "lib/app.js": app, "test/app.js": T}
P = "var app = exports;\napp.go = function go(o){ return tryIt(this.get('view'), o) };\nfunction tryIt(view, o){ return view.paint(o) }\n"
E = ("lib/view.js", "toUpperCase", "toLowerCase")
case("p-proto-new", F(proto, "const View = require('./view');\nexports.go = function go(o){ const v = new View(o); return v.paint(o) };\n"), *E); edges("p-proto-new")
case("p-class-param", F(cls, P), *E); edges("p-class-param")
case("p-class-samefile", F(cls, P + "app.paint = function paint(o){ return o };\n"), *E); edges("p-class-samefile")
case("p-class-samefile-class", F(cls, "class App { paint(o){ return o } go(o, view){ return view.paint(o) } }\nexports.go = (o) => new App().go(o, this.v);\n"), *E); edges("p-class-samefile-class")
case("p-objlit-param", F("module.exports = { paint(o){ return o.toUpperCase() } };\n", P), *E); edges("p-objlit-param")
case("p-ts-class-samefile", {"src/view.ts": "export class View { paint(o){ return o.toUpperCase() } }\n", "src/app.ts": "export function paint(o){ return o }\nexport function go(view: any, o){ return view.paint(o) }\n", "test/app.test.ts": "import {go} from '../src/app';\nit('r', () => go(x,'a'));\n"}, "src/view.ts", "toUpperCase", "toLowerCase"); edges("p-ts-class-samefile")
