# r14-affected-js: `diff --affected-tests` against real coverage (rev-base 534a00e)

No repo file was edited.

## Method
Oracle: a probe in every function body (JS/TS), or a per-Test `-coverprofile` with package init subtracted (Go).
Load/import-time-only execution does not count. Each sampled function (seed 14) got a same-line body edit
(`void 0;` / `_ = 0;`), then `find_affected_tests(base_commit="HEAD")` ran in-process on an index of the
unedited tree (same symbols and lines). Silent miss = a test file runs the function, is not selected,
and the result is not flagged incomplete.

| repo (runner) | sampled / functions | executed | recall (micro) | precision | flagged | silent-miss functions |
|---|---|---|---|---|---|---|
| express (mocha) | 109/109 | 105 | 0.850 | 0.201 | 36% | **13** |
| commander (node:test) | 170/297 | 168 | 0.934 | 0.201 | 98% | **1** |
| express-validator (jest, TS) | 170/262 | 170 | 0.908 | 0.268 | 100% | 0 |
| zod (vitest) | 170/2496 | 154 | 1.000 | 0.063 | 100% | 0 |
| TanStack query-core + react-query (vitest monorepo) | 150/513 | 150 | 0.997 | 0.048 | 100% | 0 |
| gin (go test) | 170/503 | 162 | 0.942 | 0.328 | 53% | **3** |
| cobra | 170/270 | 149 | 0.853 | 0.337 | 69% | 0 |
| viper | 170/257 | 87 | 0.993 | 0.561 | 92% | 0 |

Where flagged is near 100%, "0 silent misses" says little: the flag hides any missing edge.
express has all 109 functions (fewer than 150 exist). zod was indexed with 4 files lost to parse timeouts
(it is flagged 100% anyway by its vitest config). gin was first indexed with 1 timeout: flagged 100%,
0 silent; rebuilt with `--parse-timeout 0`: the numbers above.

Non-body edits: exported constants (plain, object, default, through a barrel, 2 hops), enum, type, class/static
fields, tsconfig/package.json/JSON, deleted/renamed functions, deleted/renamed files, new test (tracked), and
Go const/var/field/delete: every case selected the test or flagged. 30 top-level function deletions in express:
29 flagged, recall 0.994, 0 silent.

## P0

### G1. A bare Go call binds to an imported package's same-named function at confidence 1.0
Repro (`module x`):
- `a/new.go`: `package a; func New() int { return 1 }`
- `a/run.go`: `package a; import "x/b"; func Run() int { b.Init(); return New() }`
- `b/b.go`: `package b; func New() int { return 7 }; func Init() {}`
- `a/run_test.go`: `TestRun` calls `Run()`; `a/direct_test.go`: `TestNew` calls `New()`

Edit `a.New`. Expected: both test files. Actual: only `direct_test.go`, `incomplete=false`.
Edges: `Run -> b/b.go::New` 1.0 `imported_symbol`; `a.New` gets no edge from `Run`.
Real hit: gin `context_test.go:3458` `Default()` -> `binding/binding.go::Default` (0.5), which hides
`context_test.go` from edits to `LoggerWithConfig` and `responseWriter.Size`.
Cause: graph.py:4445-4450, tier 3 (imported files) runs for Go bare calls, before the same-directory tier.
Go imports bring no bare names into scope.
Fix: for Go, a call with no receiver skips tier 3 unless that import is a dot import (same class of rule
for any language whose import binds only a qualifier).

## P1

### J1. CommonJS member-bound and `exports.x` functions are unreachable by bare name (express, 9 functions)
`lib/u.js`: `exports.up = function(s){...}`; `lib/a.js`: `var up = require('./u').up; exports.shout = s => up(s)`;
test calls `shout`. Edit `up`: `[]`, `incomplete=false`. Edge: `external:up` 1.0.
Also silent: `const { up } = require('./u')`, `const up = u.up`, `import { up } from './u'` when the export is
`exports.up =` / `module.exports.up =`; TS `const { up } = u`; and `var up = require('./u').up` even for
`module.exports = { up }`. `u.up()` and `const {up}` of a shorthand export work.
express: editing `compileETag` selects 5 files, 68 execute it (same for `compileTrust`, `setCharset`,
`compileQueryParser`, `normalizeType(s)`).
Causes (two): (a) graph.py:2345-2352, `exports.up` counts as a member of a type "exports" (checked: it is in
`self.methods`), and a bare call never names a method; (b) bindings.py:768-777 and 796-803, only a direct
`require()`/`import()` value binds an import; `require('./m').name` and `ns.name` are opaque locals.
Fix: do not treat `exports.*` / `module.exports.*` assignments as type members; bind `require(m).x`,
`ns.x` and `{x} = ns` as an import of `x` from `m`.

### J2. ES5 prototype methods count as nested functions, so `obj.method()` never reaches them
`function View(){}; View.prototype.paint = function(o){...}; module.exports = View;` and elsewhere
`function tryIt(view,o){ return view.paint(o) }` (or `const v = new View(); v.paint()`).
Edit `paint`: `[]`, `incomplete=false`; edge `external:paint` 1.0. The `class View { paint(){} }` form works.
Cause: graph.py:2375-2382 `_nested_in_function`: `View.paint`'s holder `View` is a function (the same test is
at 4288-4293).
Fix: a symbol made by `X.prototype.y =` / `X.y =` is a member, not a nested def; mark it so at parse time.

### J3. A same-file namesake takes a member call on an unknown receiver (express `View.render`, 4 functions)
`src/view.ts`: `export class View { paint(o){...} }`; `src/app.ts`: `export function paint(o){return o}` and
`export function go(view: any, o){ return view.paint(o) }`; test calls `go`.
Edit `View.paint`: `[]`, `incomplete=false`; the only edge is `go -> app.ts::paint` 0.5.
express: `view.render(options, cb)` in `tryRender` binds only `app.render` (11 candidates), so
`View.render`/`resolve`/nested callbacks select `test/view.js` alone (9 files run them).
Cause: graph.py:4428-4441, tier 2 returns same-file candidates for a receiver nothing ties to this file.
Fix: for `receiver == "other"` with no typed or named home, union same-file candidates with the other
method candidates (low confidence), do not return tier 2 alone.

### J4. An import-then-export barrel that also defines something stops the importer walk (commander)
`index.js`: `import { Command } from './lib/command.js'; export { Command }; export const make = () => 1;`
`tests/a.test.js`: `test('t', () => { const p = new commander.Command(); p.cfg('a') })` (import `* as commander`
from `../index.js`). Edit `Command.cfg`: `[]`, `incomplete=false`. `export * from`, `export {..} from`, or a
barrel with no symbol of its own all work. With a second test calling from a named helper, only that one is
selected. commander: `configureOutput` misses 6 of 31 files.
It bites because calls inside anonymous `test()` callbacks make no CALLS edge, so only the import walk
finds those files.
Cause: graphdiff.py:3510-3518 follows a non-test importer only if it has no symbols or the edge is marked
`reexport`.
Fix: mark the IMPORTS edge `reexport` when an imported binding is exported again (`export {X}`,
`export default X`, `exports.X = X`, `module.exports = {X}`).

### G2. A Go method called through a stdlib interface is silent once any name guess exists (gin `Error.Unwrap`)
`func (e E) Unwrap() error`; `errors_test.go` calls `errors.Is(E{io.EOF}, io.EOF)`; `w_test.go` calls
`.Unwrap()` on an unrelated interface. Edit `E.Unwrap`: `['w_test.go']`, `incomplete=false`.
Without `w_test.go` it is correctly flagged ("no callers").
Cause: the "no callers" flag (graphdiff.py `_uncalled_go_functions`, ~1814) is cleared by any caller,
including a 0.1-0.2 name guess.
Fix: flag when a reached Go method has no caller above a guess (no typed/1.0 caller), or when its name and
signature match a stdlib interface method (Error, Unwrap, Is, As, String, MarshalJSON, ServeHTTP, Less...).

## P2

### B1. The 10 s parse budget is wall-clock, so results depend on machine load
gin `context_test.go` (121 KB, 3.5 s CPU) was dropped "parse exceeded the 10s budget" at load ~19, which
flagged every gin selection (and would drop its symbols from the graph). zod lost 4 files.
Cause: cli_common.py:17 `PARSE_TIMEOUT_S`, enforced by parsepool. Fix: budget CPU time of the worker, with a
larger wall-clock backstop.

## Observed, not filed
- Selection is very broad on JS/TS (median selected files: zod 206, TanStack 294 of the suite, commander 107)
  and often always flagged (jest `testRegex`, vitest config patterns, max_hops=4, module-level values), so CI
  would run everything. Precision and safe-side flags are outside the rubric.
- A function two or more hops below a value kept in a registry (`app.set('view', View)`) is not flagged,
  while 0-1 hops is (graphdiff.py "near" set). Dynamic dispatch is a documented limit.

## Not covered
- Recall is over test files that run the function during a test; load-time-only use was excluded by design.
- Silent causes under a 100% flag (express-validator, zod, TanStack; most of commander) were not traced.
- Sampled edits were scored in-process, not through the CLI; every minimal repro went through CLI build + diff.
- Failing tests give partial coverage: zod 4 timeouts, gin 2, cobra 8 that fail when run alone.
- zod typecheck-only tests, browser/e2e suites, angular/vue/solid/svelte TanStack packages, Go build tags,
  Go subtests as separate units; non-body edits on zod/cobra/viper.

Oracle scripts: SCRATCH/covoracle-js/ (README.txt has usage).
