from t import case
U = "exports.up = function(s){ return s.toUpperCase() };\n"
T = "const a = require('../lib/a');\nit('s', function(){ a.shout('x') });\n"
E = ("lib/u.js", "toUpperCase", "toLowerCase")
def A(body): return {"lib/u.js": U, "lib/a.js": body, "test/a.js": T}
case("direct-member", A("const u = require('./u');\nexports.shout = function(s){ return u.up(s) };\n"), *E)
case("req-member-bind", A("var up = require('./u').up;\nexports.shout = function(s){ return up(s) };\n"), *E)
case("destructure", A("const { up } = require('./u');\nexports.shout = function(s){ return up(s) };\n"), *E)
case("alias-local", A("const u = require('./u');\nconst up = u.up;\nexports.shout = function(s){ return up(s) };\n"), *E)
case("inline-require-call", A("exports.shout = function(s){ return require('./u').up(s) };\n"), *E)
case("esm-import-of-cjs", A("import { up } from './u';\nexport function shout(s){ return up(s) }\n"), *E)
case("test-direct-bind", {"lib/u.js": U, "test/a.js": "var up = require('../lib/u').up;\nit('s', function(){ up('x') });\n"}, *E)
case("renamed-destructure", A("const { up: big } = require('./u');\nexports.shout = function(s){ return big(s) };\n"), *E)
case("ts-destructure", {"lib/u.ts": "export function up(s){ return s.toUpperCase() }\n", "lib/a.ts": "import * as u from './u';\nconst { up } = u;\nexport function shout(s){ return up(s) }\n", "test/a.test.ts": "import {shout} from '../lib/a';\nit('s', () => shout('x'));\n"}, "lib/u.ts", "toUpperCase", "toLowerCase")
# member call on unknown receiver: same-file candidate steals it
V = "function View(n){ this.n = n }\nView.prototype.render = function render(o){ return o.toUpperCase() };\nmodule.exports = View;\n"
APP = "var app = exports;\napp.render = function render(n, o){ var view = new (this.get('view'))(n); return tryRender(view, o) };\nfunction tryRender(view, o){ return view.render(o) }\n"
F = {"lib/view.js": V, "lib/app.js": APP, "test/app.js": "const app = require('../lib/app');\nit('r', function(){ app.render('a','b') });\n", "test/view.js": "const View = require('../lib/view');\nit('v', function(){ new View('a').render('x') });\n"}
case("samefile-steals-method", F, "lib/view.js", "toUpperCase", "toLowerCase")
F2 = dict(F); F2["lib/app.js"] = "var app = exports;\napp.go = function go(n, o){ return tryRender(this.get('view'), o) };\nfunction tryRender(view, o){ return view.render(o) }\n"; F2["test/app.js"] = "const app = require('../lib/app');\nit('r', function(){ app.go('a','b') });\n"
case("control-no-samefile-render", F2, "lib/view.js", "toUpperCase", "toLowerCase")
