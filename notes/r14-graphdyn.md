# r14-graphdyn review: dynamic-language call/import/inheritance resolution

Code: /home/user/wt/rev-dyn (5e01f30). Compared with /home/user/wt/main (4840161). No repo file edited.
Line numbers are in rev-dyn/repo2graph. Scripts and repros: this directory (h.py + m1..m26.py).
Verdict: not clean. GD13-2, 7, 6 and 8 are only partly fixed, and there are two regressions.

## P0-1 REGRESSION: `const x = require('pkg'); x()` binds to any repo `x` at 1.0
    z.js: export function express(){}
    a.js: const express = require('express'); function run(){ express() }
- Actual: CALLS run -> z.js::express 1.0. Expected (and main, and 8aef44a~1): external.
- Also `new Stripe()`, a require inside the function, and a missing relative path (`require('./missing')`).
  Destructured and `.member` requires are unaffected.
- Cause: bindings.py:819-821 (commit 8aef44a) marks every require-bound name FREE (not local), so an external one reaches the name-only tiers.
- Frequency: very common (`debug`, `express`, `moment`); it needs a same-named repo function.
- Fix: a require of a non-repo module makes the name external; only an in-repo require is "looked up".

## P0-2 A name bound to an external package binds to a repo namesake at 1.0 (also on main)
- JS: `import {Client} from 'vendor'`; `Client.build()` -> z.js::Client.build 1.0; `class E extends Client` -> INHERITS 1.0; `import Stripe from 'stripe'; new Stripe().charge()` -> repo Stripe.charge 1.0.
- PHP: `use Illuminate\...\Facades\Log; Log::info()` -> Z\Log.info 1.0; `use Carbon\Carbon; (new Carbon)->addDay()` 1.0; `\Vendor\Client::build()` and `extends \Vendor\Client` 1.0; `use function Vendor\collect; collect()` 1.0; `class U extends Model` (external `use`) + `$this->save()` -> Z\Model.save 1.0.
- Ruby: `HTTP::Client.build`, `ActiveRecord::Base.connection` -> repo Client/Base 1.0.
- Python is clean for the same matrix.
- Cause: graph.py:2626 `_outside_receiver` gives up when `m.group(1) in self.by_name`; graph.py ~2440 consults external_names only for dotted bases.
- Fix: decide from the file's own binding (external import, FQN, or `X::` prefix that is no repo module) before any name match, for bare names, receivers, constructors and bases.

## P0-3 GD13-2 is fixed for bare calls only: imported non-symbol still binds via bases and receivers
    db.py:       Base = declarative_base()
    other.py:    class Base: ...
    app.py:      from db import Base ; class User(Base)
- `Point = namedtuple(..)` + decoy `class Point` -> INHERITS z/p.py::Point 1.0, and self.norm() 1.0.
- `Client = make()`, then `from lib.mod import Client; Client.send(None)` -> zzz Client.send 1.0.
- JS `export const Client = make()`; `new Client().send()`, `Client.send()` -> zzz 1.0.
- Cause: graph.py:4916 is the only consumer of `receivers.imported()`, and only for receiver "none". `_match_bases` (graph.py:2413) and receiver typing do not use it.
- Fix: ask `imported()` for every root name (base, receiver, constructor); "proven no definition" stops the name tiers.

## P0-4 Object-literal / property-assigned methods are treated as module-level names
    db.js: export function save(x){}
    a.js:  import {save} from './db'; export const api = { save(x) { return save(x) } }
- Actual: api's save -> itself 1.0, none to db.js. Same for `save: (x) => save(x)` and `inst.refine = function(c){ return refine(c) }`.
- zod: schemas.ts refine, superRefine, optional, exactOptional, nullable... are 1.0 self-loops; the TS checker says the top-level function (14 of the 31 wrong 1.0 edges are same-file function ones; `z.safeEncode` -> the method is the same class).
- Namespace call through a barrel (`z.array()`) reaches only the object method at 0.5 and misses the real function. Most of zod's 103 missing `z.fn()` edges look like this (one minimal repro run, not classified one by one).
- REGRESSION part: `s.ts: export const proto = { array(){} }; export function array(x){}` + `import {array} from './s'` -> main 1.0 to the function; rev 0.5 + 0.5.
- Cause: imports.py:1277 (`qualname == name` counts them as module defs), and graph.py:4448ff (bare candidates and self-recursion include them).
- Fix: record that a symbol is a member (object key or assigned property) and exclude it from bare-name, import and recursion candidates.

## P0-5 A function-local import is read as a module binding (click, real code)
    pkg/__init__.py: from .termui import pager as pager
    pkg/_impl.py:    def pager(): pass
    pkg/termui.py:   def pager():
                         from ._impl import pager
                         return pager()
    t.py:            import pkg ; import pkg._impl ; def run(): pkg.pager()
- Actual: run -> _impl.pager 1.0. Expected: termui.pager. Runtime trace of click: 3 such wrong edges in tests/test_termui.py (L694, L801, L980). Also on main.
- REGRESSION part: `from pkg.termui import pager; pager()` -> main 1.0 correct; rev 0.5 + 0.5. JS with `require` inside the same-named function does the same.
- Cause: imports.py:1279-1289 puts every import_details entry, nested ones included, into the module's `_imports`.
- Fix: module bindings take module-scope imports only; nested ones belong to their function.

## P0-6 `this.x()` on a data property binds to another file's `obj.x = function` at 1.0 (also on main)
    app.js:  var app = module.exports = {}; app.engine = function engine(){}
    view.js: function View(o){ this.engine = o.e }  View.prototype.render = function(){ this.engine() }
- express: View.render and GithubView.render -> lib/application.js::app.engine 1.0 (TS checker: the own property). Class field + `this.handler()` does the same.
- Cause: graph.py:4637 `_js_free_on_member` exempts member-assigned definitions (the final `not re.search(rf"\.{n}\s*=", line)`).
- Fix: when the caller's class assigns `this.x`, or the receiver is `this` and the file does not import the target's file, do not bind to it.

## P0-7 Lua: no local/file scoping, and same-name module calls get no edge (also on main)
- 1.0 wrong: `local log = ngx.log; log()` -> z.lua's `local function log` 1.0; parameter `go` called -> global go 1.0; `M.go()` with a global `go` elsewhere -> that global 1.0; `local split = require('pl.utils').split` -> repo split 1.0.
- Missing: `local M = require('lib.m'); M.go()` where lib/m.lua has `local M = {}; function M.go()` -> external:go 1.0, no IMPORTS edge (no decoy needed). This is the standard module pattern; KNOWN covers only a different alias name.
- Cause: Lua is outside BINDING_LANGS; `_lua_reachable` (graph.py:4854) checks table names only.
- Fix: file-private `local function` and locally bound names; resolve require to the file and its returned table.

## P1-1 JS/TS import or export-from longer than 300 chars loses its IMPORTS edge: tests silently not selected (also on main)
    x.js: 20 x `export const someExportedNameN = 1`
    x.test.js: import { <those 20, one per line> } from '../s/x'
- Edit a constant, rebuild, `diff --affected-tests --base-commit HEAD`: empty output, no incomplete warning. A short import of the same constant selects x.test.js.
- zod: 6 of 675 relative import/export-from statements exceed 300 chars (checks.ts has no IMPORTS edge at all).
- Cause: parse.py:3199 `raw[: ... else 300]` cuts off the `from '...'` specifier.
- Fix: keep the specifier separately from the display text, or do not truncate JS/TS statements before resolution.

## P1-2 Bash: a command binds at 1.0 to a function in a script that is never sourced (also on main)
- `test.sh: run(){ log hi; }` + `deploy.sh: log(){..}` -> 1.0. Same for `install -m`, `test -f`, `git`, `docker`.
- Cause: name-only global tier for bash (graph.py:4705 `_lone_global`).
- Fix: across files, require a `source` path for 1.0 (else 0.5), and never bind standard command names.

## P2
1. Ruby `super` inside a module (include/prepend) -> CALLS_EXTERNAL external:<name> 1.0, no edge to the base or prepended class method (graph.py `_ruby_super`, module has no bases). GD13-6 residue. Fix: use the including classes' MRO.
2. `.mts`/`.cts` imported as `./mod.mjs`/`./mod.cjs` (TS nodenext) -> unresolved, CALLS_EXTERNAL. imports.py:288 lacks .mts/.cts for the stem swap. `import g = require()` of `export = f` -> external:g.
3. GD13-7 residue: `module.exports = { g: impl.f }` -> no edge; `let x; x = require(..); x()` -> no edge.
4. GD13-8 residue: `from ext import Base` inside a function + `class K(Base)` -> INHERITS the module-level Base 1.0. PHP `use function Y\collect as c; c()` -> external:c.

## Seen, not counted
- PHP `extends \App\Lib\Client` / `L\Client` with a same-named class elsewhere: 0.5 to both (overlaps GD13-4).
- flask: 10 edges that were 1.0 on main are now 0.5 (mostly `cli.command()` on a local `click.group(cls=AppGroup)` function). express lost 4 and gained 11; all inspected ones are corrections.
- Nested shadow or sibling-block `const logger` lowers an outer `logger.flush()` to 0.5.

## Covered
- About 300 generated cases: ESM, CJS, mixed, barrels, chains and cycles, default/namespace/alias, tsconfig paths, package exports, mjs/cjs/mts/cts/jsx/tsx, value exports, shadowing, nesting, class bodies, conditional imports, Python, Ruby super, PHP alias, Lua, Bash, external names.
- TypeScript checker oracle: express (25 ok, 2 wrong, 45 with no type info, 11 with no site found) and zod (2802 ok, 31 wrong, 22 no info, 68 no site). zod INHERITS 1.0: 44/44 ok. Express IMPORTS 154/154. zod IMPORTS 927 ok, 4 missing (P1-1); 37 "extra" are docs path aliases the oracle did not configure (spot list only).
- Of zod's 31 wrong, 15 are `this.clone()`/`this.safeParse()` against interface signatures (oracle artefact, not wrong).
- Runtime trace (sys.setprofile): flask 493 passed/1 failed (package metadata), click 2682 passed. CALLS 1.0 observed: flask 689 ok/17 flagged, click 2801 ok/35 flagged. Flagged ones are dynamic dispatch or inherited __init__ except click's 3 (P0-5); inspected by category and sample.
- Main vs rev edge diff on zod/express/flask/click.
- Determinism: PYTHONHASHSEED 1 vs 4242 identical on express/flask/zod; shuffled discovery order identical on express, flask and a matrix repo.
- Incremental = clean: 15 successive resolution-changing edits, nodes+edges identical at each.

## Not covered
No ast/symtable static oracle (runtime trace used instead). Python/Ruby/PHP INHERITS not checked against an oracle on real repos. No real Ruby/PHP/Lua/Bash corpus oracle (laravel, monolog not run). .vue/.svelte, SCIP, MCP/query surface, namespace packages. Unobserved runtime edges (flask 874, click 340) unchecked. No test-suite, lint or mypy run (review only).
