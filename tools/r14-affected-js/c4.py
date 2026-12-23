from t import case
T = "const a = require('../lib/a');\nit('s', function(){ a.shout('x') });\n"
A = "const { up } = require('./u');\nexports.shout = function(s){ return up(s) };\n"
for n, u in [("obj-shorthand", "function up(s){ return s.toUpperCase() }\nmodule.exports = { up };\n"),
             ("exports-named-fnexpr", "exports.up = function up(s){ return s.toUpperCase() };\n"),
             ("exports-arrow", "exports.up = (s) => s.toUpperCase();\n"),
             ("module-exports-dot", "module.exports.up = function(s){ return s.toUpperCase() };\n")]:
    case("d-" + n, {"lib/u.js": u, "lib/a.js": A, "test/a.js": T}, "lib/u.js", "toUpperCase", "toLowerCase")
case("d-go-free-steals", {"go.mod": "module x\ngo 1.22\n", "v/v.go": "package v\ntype View struct{}\nfunc (v *View) Paint() int { return 1 }\n",
     "app/app.go": "package app\nimport \"x/v\"\ntype H interface{ Paint() int }\nfunc Paint() int { return 0 }\nfunc Go(h H) int { return h.Paint() }\nvar _ = v.View{}\n",
     "app/app_test.go": "package app\nimport (\"testing\"; \"x/v\")\nfunc TestGo(t *testing.T){ Go(&v.View{}) }\n"}, "v/v.go", "return 1", "return 2", pkg="{}")
case("d-py-free-steals", {"v.py": "class View:\n    def paint(self):\n        return 1\n", "app.py": "def paint():\n    return 0\n\ndef go(h):\n    return h.paint()\n", "test_app.py": "from app import go\nfrom v import View\ndef test_go():\n    go(View())\n"}, "v.py", "return 1", "return 2", pkg="{}")
