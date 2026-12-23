exec(open("n1.py").read().split('A = "import')[0])
def c(n, f, p, old, new): case(n, f, p, old, new, pkg=pk)
def D(u, mid): 
    return F(u, mid, "import { go } from '../src/b';\nit('t', () => go());\n", **{"src/b.ts": "import { mid } from './a';\nexport function go(){ return mid() }\n"})
M = "import { C } from './u';\nexport function mid(){ return new C().up() }\n"
c("deep-delete-method", D("export class C {\n  up(){ return 1 }\n  keep(){ return 1 }\n}\n", M), "src/u.ts", "  up(){ return 1 }\n", "")
c("deep-field", D("export class C {\n  size = 10;\n}\n", "import { C } from './u';\nexport function mid(){ return new C().size }\n"), "src/u.ts", "size = 10", "size = 11")
c("deep-const", D("export const X = 1;\n", "import { X } from './u';\nexport function mid(){ return X }\n"), "src/u.ts", "1", "2")
c("deep-type-field", D("export class C {\n  static opts = { a: 1 };\n}\n", "import { C } from './u';\nexport function mid(){ return C.opts.a }\n"), "src/u.ts", "a: 1", "a: 2")
