from t import case
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n  opt(){ return this }\n}\n"
pk = '{"type":"module","scripts":{"test":"node --test"}}'
def T(imp, body): return {"lib/command.js": C, "index.js": "export * from './lib/command.js';\n", "tests/a.test.js": "import { test, describe } from 'node:test';\n%s\n%s\n" % (imp, body)}
N = "import * as commander from '../index.js';"; B = "import { Command } from '../index.js';"
for n, i, b in [("ns-top", N, "test('t', () => { const p = new commander.Command(); p.cfg('a') });"),
                ("ns-describe", N, "describe('d', () => { test('t', () => { const p = new commander.Command(); p.cfg('a') }) });"),
                ("named-describe", B, "describe('d', () => { test('t', () => { const p = new Command(); p.cfg('a') }) });"),
                ("ns-chain", N, "test('t', () => { const p = new commander.Command(); p.opt().cfg('a') });")]:
    case("esm-" + n, T(i, b), "lib/command.js", "toUpperCase", "toLowerCase", pkg=pk)
