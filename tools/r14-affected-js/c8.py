from t import case
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n}\n"
pk = '{"type":"module","scripts":{"test":"node --test"}}'
H = "import test from 'node:test';\nimport * as commander from '../index.js';\n"
F = {"lib/command.js": C, "index.js": "export * from './lib/command.js';\n",
     "tests/a.test.js": H + "test('t', () => { const p = new commander.Command(); p.cfg('a') });\n",
     "tests/b.test.js": H + "function make(){ const p = new commander.Command(); p.cfg('b'); return p }\ntest('t', () => { make() });\n"}
E = ("lib/command.js", "toUpperCase", "toLowerCase")
case("barrel-anon+named", F, *E, pkg=pk)
G = dict(F); G["index.js"] = "export * from './lib/command.js';\nimport { Command } from './lib/command.js';\nexport const program = new Command();\n"
case("barrel-anon+named+global", G, *E, pkg=pk)
G = dict(F); del G["index.js"]; 
for k in list(G): G[k] = G[k].replace("'../index.js'", "'../lib/command.js'")
case("direct-anon+named", G, *E, pkg=pk)
