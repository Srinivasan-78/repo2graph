from t import case
T = "const app = require('../lib/app');\nit('r', function(){ app.go('a') });\n"
def V(extra=""): return ("function inner(o){ return o.toUpperCase() }\nfunction View(o){ return mid(o) }\nfunction mid(o){ return deep(o) }\nfunction deep(o){ return inner(o) }\nmodule.exports = View;\n" + extra)
APP = "const View = require('./view');\nconst reg = {};\nreg.view = View;\nexports.go = function go(o){ return reg['view'](o) };\n"
for n, old in [("edit-View", "return mid(o)"), ("edit-mid", "return deep(o)"), ("edit-deep", "return inner(o)"), ("edit-inner", "return o.toUpperCase()")]:
    case("val-" + n, {"lib/view.js": V(), "lib/app.js": APP, "test/app.js": T, "test/view.js": "const View = require('../lib/view');\nit('v', function(){ View('a') });\n"}, "lib/view.js", old, old + " || 0")
