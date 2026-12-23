from t import case
T = "const app = require('../lib/app');\nit('r', function(){ app.go('a') });\n"
P = "var app = exports;\napp.go = function go(o){ return tryIt(this.get('view'), o) };\nfunction tryIt(view, o){ return view.paint(o) }\n"
E = ("lib/view.js", "toUpperCase", "toLowerCase")
for n, v in [("proto-anon", "function View(){}\nView.prototype.paint = function(o){ return o.toUpperCase() };\nmodule.exports = View;\n"),
             ("proto-arrow-obj", "var proto = module.exports = {};\nproto.paint = function paint(o){ return o.toUpperCase() };\n"),
             ("proto-literal", "function View(){}\nView.prototype = { paint: function(o){ return o.toUpperCase() } };\nmodule.exports = View;\n")]:
    case(n, {"lib/view.js": v, "lib/app.js": P, "test/app.js": T}, *E)
