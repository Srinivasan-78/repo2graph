exec(open("n1.py").read().split('A = "import')[0])
case
def c(n, f, p, old, new): case(n, f, p, old, new, pkg=pk)
base = F("export function up(){ return 1 }\n", "import { up } from './u';\nexport function go(){ return up() }\n")
c("new-file", base, "src/new.ts", None, "export function n(){ return 1 }\n")
c("new-test", base, "tests/n.test.ts", None, H + "it('n', () => {});\n")
def D(u): 
    return F(u, "import * as u from './u';\nexport function mid(){ return u }\n", "import { go } from '../src/b';\nit('t', () => go());\n", **{"src/b.ts": "import { mid } from './a';\nexport function go(){ return mid() }\n"})
c("deep-delete-method", D("export class C {\n  up(){ return 1 }\n  keep(){ return 1 }\n}\n"), "src/u.ts", "  up(){ return 1 }\n", "")
c("deep-delete-exports", D("exports.up = function(){ return 1 };\nexports.keep = function(){ return 1 };\n"), "src/u.ts", "exports.up = function(){ return 1 };\n", "")
c("deep-const", D("export const X = 1;\n"), "src/u.ts", "1", "2")
c("deep-field", D("export class C {\n  size = 10;\n}\n"), "src/u.ts", "size = 10", "size = 11")
G = {"go.mod": "module x\ngo 1.22\n", "u/u.go": "package u\nconst Max = 1\ntype T struct {\n\tSize int\n}\nvar Def = T{Size: 1}\nfunc Keep() int { return 1 }\nfunc Up() int { return 1 }\n",
     "a/a.go": "package a\nimport \"x/u\"\nfunc Go() int { return u.Max + u.Def.Size + u.Keep() }\n", "a/a_test.go": "package a\nimport \"testing\"\nfunc TestGo(t *testing.T){ Go() }\n",
     "b/b.go": "package b\nimport \"x/a\"\nfunc Go() int { return a.Go() }\n", "b/b_test.go": "package b\nimport \"testing\"\nfunc TestB(t *testing.T){ Go() }\n"}
for n, o, w in [("go-const", "Max = 1", "Max = 2"), ("go-field", "Size int", "Size int64"), ("go-var", "Size: 1", "Size: 2"), ("go-delete-fn", "func Up() int { return 1 }\n", "")]:
    case(n, G, "u/u.go", o, w, pkg="{}")
