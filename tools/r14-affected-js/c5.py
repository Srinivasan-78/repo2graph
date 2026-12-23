from t import case
T = "const a = require('../lib/a');\nit('s', function(){ a.shout('x') });\n"
for n, u in [("fn-shorthand", "function up(s){ return s.toUpperCase() }\nmodule.exports = { up };\n"), ("fn-exports-assign", "function up(s){ return s.toUpperCase() }\nexports.up = up;\n")]:
    case("mb-" + n, {"lib/u.js": u, "lib/a.js": "var up = require('./u').up;\nexports.shout = function(s){ return up(s) };\n", "test/a.js": T}, "lib/u.js", "toUpperCase", "toLowerCase")
# chained builder then call, ESM test
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n  opt(){ return this }\n}\n"
for n, body in [("chain", "new Command().opt().cfg('a')"), ("var", "const program = new Command(); program.cfg('a')"), ("chain-var", "const program = new Command(); program.opt().cfg('a')")]:
    case("esm-" + n, {"lib/command.js": C, "index.js": "export * from './lib/command.js';\n", "tests/a.test.js": "import test from 'node:test';\nimport { Command } from '../index.js';\ntest('t', () => { %s; });\n" % body}, "lib/command.js", "toUpperCase", "toLowerCase", pkg='{"type":"module","scripts":{"test":"node --test"}}')
