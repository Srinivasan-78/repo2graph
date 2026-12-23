from t import case
import json
pk = '{"type":"module","scripts":{"test":"node --test"}}'
E = ("src/u.js", "toUpperCase", "toLowerCase")
U = "export function up(s){ return s.toUpperCase() }\n"
A = "import { up } from './u.js';\nexport function shout(s){ return up(s) }\n"
H = "import test from 'node:test';\n"
case("two-level-anon", {"src/u.js": U, "src/app.js": A, "tests/a.test.js": H + "import { shout } from '../src/app.js';\ntest('t', () => shout('a'));\n"}, *E, pkg=pk)
case("two-level-anon+other", {"src/u.js": U, "src/app.js": A, "tests/a.test.js": H + "import { shout } from '../src/app.js';\ntest('t', () => shout('a'));\n",
     "tests/b.test.js": H + "import { up } from '../src/u.js';\ntest('t', () => up('a'));\n"}, *E, pkg=pk)
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n  run(x){ return this.cfg(x) }\n}\n"
case("method-two-level", {"src/u.js": C, "src/app.js": "import { Command } from './u.js';\nexport function shout(s){ return new Command().run(s) }\n", "tests/a.test.js": H + "import { shout } from '../src/app.js';\ntest('t', () => shout('a'));\n"}, *E, pkg=pk)
case("ts-vitest-two-level", {"src/u.ts": U, "src/app.ts": A.replace("u.js", "u"), "tests/a.test.ts": "import {it} from 'vitest';\nimport { shout } from '../src/app';\nit('t', () => { shout('a') });\n"}, "src/u.ts", "toUpperCase", "toLowerCase", pkg='{"type":"module","devDependencies":{"vitest":"1"},"scripts":{"test":"vitest"}}')
for n in ["two-level-anon"]:
    print([(e["src"], e["type"], e["dst"]) for e in map(json.loads, open(f"rep/{n}/.r2g/agent/edges.jsonl")) if "tests/a" in e["src"]])
