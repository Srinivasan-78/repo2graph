from t import case
import json
from pathlib import Path
T = "const app = require('../lib/app');\nit('r', function(){ app.go('a') });\n"
def proto(meth):
    return {"lib/view.js": "function View(n){ this.n = n }\nView.prototype.%s = function %s(o){ return o.toUpperCase() };\nmodule.exports = View;\n" % (meth, meth),
            "lib/app.js": "var app = exports;\napp.go = function go(o){ return tryIt(this.get('view'), o) };\nfunction tryIt(view, o){ return view.%s(o) }\n" % meth, "test/app.js": T}
for m in ["render", "paint", "lookup"]:
    case("proto-" + m, proto(m), "lib/view.js", "toUpperCase", "toLowerCase")
    print("   ", [(e["dst"], e["confidence"]) for e in map(json.loads, open(f"rep/proto-{m}/.r2g/agent/edges.jsonl")) if e["type"].startswith("CALLS") and "tryIt" in e["src"]])
F = proto("paint"); F["lib/view.js"] = "class View { paint(o){ return o.toUpperCase() } }\nmodule.exports = View;\n"
case("class-paint", F, "lib/view.js", "toUpperCase", "toLowerCase")
F = proto("paint"); F["lib/app.js"] = F["lib/app.js"] + "app.paint = function paint(o){ return o };\n"
case("samefile-paint", F, "lib/view.js", "toUpperCase", "toLowerCase")
print("   ", [(e["dst"], e["confidence"]) for e in map(json.loads, open("rep/samefile-paint/.r2g/agent/edges.jsonl")) if e["type"].startswith("CALLS") and "tryIt" in e["src"]])
