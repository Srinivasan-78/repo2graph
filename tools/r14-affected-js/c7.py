from t import case
import json
C = "export class Command {\n  cfg(x){ return x.toUpperCase() }\n}\n"
pk = '{"type":"module","scripts":{"test":"node --test"}}'
H = "import test from 'node:test';\nimport { Command } from '../lib/command.js';\n"
F = {"lib/command.js": C, "tests/a.test.js": H + "test('t', () => { const p = new Command(); p.cfg('a') });\n",
     "tests/b.test.js": H + "function make(){ const p = new Command(); p.cfg('b'); return p }\ntest('t', () => { make() });\n"}
E = ("lib/command.js", "toUpperCase", "toLowerCase")
case("anon-only", {k: v for k, v in F.items() if "b.test" not in k}, *E, pkg=pk)
case("anon+named", F, *E, pkg=pk)
F2 = dict(F); F2["tests/b.test.js"] = H + "test('t', () => {});\n"; F2["lib/other.js"] = "import { Command } from './command.js';\nexport function run(){ return new Command().cfg('z') }\n"; F2["tests/b.test.js"] = "import test from 'node:test';\nimport { run } from '../lib/other.js';\ntest('t', () => { run() });\n"
case("anon+src-caller", F2, *E, pkg=pk)
for n in ["anon-only", "anon+named"]:
    print(n, [(e["src"], e["dst"], e["confidence"]) for e in map(json.loads, open(f"rep/{n}/.r2g/agent/edges.jsonl")) if e["type"].startswith("CALLS") and "tests/" in e["src"]])
