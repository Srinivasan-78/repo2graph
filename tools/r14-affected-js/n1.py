from t import case
pk = '{"type":"module","devDependencies":{"vitest":"1"},"scripts":{"test":"vitest"}}'
H = "import {it} from 'vitest';\n"
def F(u, a, t="import { go } from '../src/a';\nit('t', () => { go() });\n", other="import { z } from '../src/z';\nit('z', () => z());\n", **kw):
    return {"src/u.ts": u, "src/a.ts": a, "src/z.ts": "export function z(){ return 0 }\n", "tests/a.test.ts": H + t, "tests/z.test.ts": H + other, **kw}
def c(n, f, p, old, new): case(n, f, p, old, new, pkg=pk)
A = "import { X } from './u';\nexport function go(){ return X }\n"
c("const", F("export const X = 1;\n", A), "src/u.ts", "1", "2")
c("const-obj", F("export const X = {\n  a: 1,\n};\n", A), "src/u.ts", "a: 1", "a: 2")
c("const-default", F("export default {\n  a: 1,\n};\n", "import cfg from './u';\nexport function go(){ return cfg.a }\n"), "src/u.ts", "a: 1", "a: 2")
c("const-barrel", F("export const X = 1;\n", A.replace("'./u'", "'./index'"), **{"src/index.ts": "import { X } from './u';\nexport { X };\nexport function mk(){ return 1 }\n"}), "src/u.ts", "1", "2")
c("enum", F("export enum E {\n  A = 1,\n}\n", "import { E } from './u';\nexport function go(){ return E.A }\n"), "src/u.ts", "A = 1", "A = 2")
c("type", F("export type T = {\n  a: number;\n};\n", "import type { T } from './u';\nexport function go(): T { return { a: 1 } }\n"), "src/u.ts", "a: number", "a: string")
c("field", F("export class C {\n  size = 10;\n  get(){ return this.size }\n}\n", "import { C } from './u';\nexport function go(){ return new C().get() }\n"), "src/u.ts", "size = 10", "size = 11")
c("static-field", F("export class C {\n  static size = 10;\n}\n", "import { C } from './u';\nexport function go(){ return C.size }\n"), "src/u.ts", "size = 10", "size = 11")
c("proto-value", F("export const C: any = function(){};\nC.prototype.size = 10;\n", "import { C } from './u';\nexport function go(){ return new C().size }\n"), "src/u.ts", "size = 10", "size = 11")
c("tsconfig", F("export const X = 1;\n", A, **{"tsconfig.json": '{"compilerOptions":{"strict": true}}\n'}), "tsconfig.json", "true", "false")
c("pkgjson-dep", F("export const X = 1;\n", A), "package.json", '"vitest":"1"', '"vitest":"2"')
c("json-data", F("import d from './d.json';\nexport const X = d.a;\n", A, **{"src/d.json": '{"a": 1}\n'}), "src/d.json", "1", "2")
base = F("export function up(){ return 1 }\nexport function keep(){ return 1 }\n", "import { up } from './u';\nexport function go(){ return up() }\n")
c("delete-fn", base, "src/u.ts", "export function up(){ return 1 }\n", "")
c("rename-fn", base, "src/u.ts", "function up()", "function up2()")
c("delete-fn-exports", {"package.json": "", **base} if False else F("exports.up = function(){ return 1 };\nexports.keep = function(){ return 1 };\n", "const u = require('./u');\nexport function go(){ return u.up() }\n"), "src/u.ts", "exports.up = function(){ return 1 };\n", "")
c("delete-method", F("export class C {\n  up(){ return 1 }\n  keep(){ return 1 }\n}\n", "import { C } from './u';\nexport function go(){ return new C().up() }\n"), "src/u.ts", "  up(){ return 1 }\n", "")
c("delete-file", base, "src/u.ts", "RM", None)
c("rename-file", base, "src/u.ts", "MV", "src/u2.ts")
c("new-file", base, "src/new.ts", None, "export function n(){ return 1 }\n")
c("new-test", base, "tests/n.test.ts", None, H + "it('n', () => {});\n")
