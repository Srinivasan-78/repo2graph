from t import case
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n}\n"
pk = '{"type":"module","scripts":{"test":"node --test"}}'
T = "import test from 'node:test';\nimport * as commander from '../index.js';\ntest('t', () => { const p = new commander.Command(); p.cfg('a') });\n"
E = ("lib/command.js", "toUpperCase", "toLowerCase")
for n, idx in [("star", "export * from './lib/command.js';\n"), ("export-from", "export { Command } from './lib/command.js';\nexport const make = () => 1;\n"),
               ("import-export-only", "import { Command } from './lib/command.js';\nexport { Command };\n"),
               ("import-export+symbol", "import { Command } from './lib/command.js';\nexport { Command };\nexport const make = () => 1;\n")]:
    case("bar-" + n, {"lib/command.js": C, "index.js": idx, "tests/a.test.js": T}, *E, pkg=pk)
# a helper file elsewhere calls the method too
F = {"lib/command.js": C, "index.js": "import { Command } from './lib/command.js';\nexport { Command };\nexport const make = () => 1;\n", "tests/a.test.js": T,
     "tests/b.test.js": "import test from 'node:test';\nimport { Command } from '../index.js';\nfunction mk(){ const p = new Command(); p.cfg('b') }\ntest('t', () => mk());\n"}
case("bar-mixed", F, *E, pkg=pk)
# CJS equivalent
F = {"lib/command.js": "class Command { cfg(x){ return x.toUpperCase() } }\nexports.Command = Command;\n", "index.js": "const { Command } = require('./lib/command');\nexports.Command = Command;\nexports.make = () => 1;\n",
     "test/a.js": "const c = require('..');\nit('t', () => { const p = new c.Command(); p.cfg('a') });\n",
     "test/b.js": "const { Command } = require('..');\nfunction mk(){ const p = new Command(); p.cfg('b') }\nit('t', () => mk());\n"}
case("bar-cjs-mixed", F, *E)
