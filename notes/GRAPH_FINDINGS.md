Reference 2 of 3: graph findings to finish (R12G on r12/graph, GS on r13/graphstatic, GD13 on r13/graphdyn). Do not reply; keep working. Paths marked 'local, not copied' are gone; rebuild repros from the text.
  
  # R12G
  # Round 12: graph call/import resolution (snapshot 1f6d8d76 vs base d9dead4b)
  
  Repros: r12/graph/rep.py (`run(files)` builds a temp repo), r1.py, r2.py, r4.py, perf.py, aff_scala/, aff_kt/.
  
  ## R12G-1 (P1) A type named in a pattern or function type is read as a local, so its constructor edge is lost and affected tests are silently missed
  graph.py:302 (`_declaration_re`, `_ARROW_LANGS` alternative `name\)? (->|=>)`), graph.py:333 (swift `name\)? in`), used by `_declared_ends`/`_mark_locals` (graph.py:343, 2908).
  
      // Circle.kt:  package a
      data class Circle(val r: Int)
      // Scale.kt:   package a
      fun twice(s: Any): Any {
          return when (s) {
              is Circle -> Circle(s.r * 2)
              else -> s
          }
      }
      // src/test/ScaleTest.kt: @Test fun t() { assertEquals(1, twice(1)) }
  
  Change Circle.kt, then `diff --base-commit HEAD --affected-tests`: base prints src/test/ScaleTest.kt; HEAD prints nothing, with no incomplete warning. Same for Scala `case c: Circle => Circle(c.r * 2)`.
  Also lost (edge verified, affected not run): Kotlin `fun each(f: (Item) -> Unit) { val x = Item(1); f(x) }`; Swift `for case let x as Item in xs {...}; Item(v: 1)`.
  Expected: CALLS to the class at 1.0, as at base.
  Fix: in Kotlin/Scala/Swift do not let the arrow / `in` alternatives bind a Capitalised name (or reject one preceded by `is`, `as`, `:` or sitting in a type position).
  
  ## R12G-2 (P2) A for/if header binding stays "in scope" after its block
  graph.py:359 `_in_scope_at` (depth returns to 0 after the header's `{...}`, never goes negative).
  
      func TestA() {
          for _, parse := range list { parse(1) }
          parse("x")            // the package func parse
      }
      // and: if check := os.Getenv("X"); check != "" { t.Skip() }
      //      check("x")
  
  Observed: no CALLS/TESTS edge (base: 1.0). Expected: edge for the call after the block.
  Fix: when the binding is in an `if`/`for`/`switch`/`while` header, end its scope at the `}` that closes that statement's first block.
  
  ## R12G-3 (P2) Turbofish call inside a Rust macro now loses its edge altogether
  parse.py `_record_macro_calls` (about line 2703-2745) stops walking the head at `>`, records bare `new`; graph.py `_uncallable_bare` (new in r11) then excludes every method.
  
      // s.rs: pub struct Stack<T>(T); impl<T> Stack<T> { pub fn new() -> Self { todo!() } }
      // m.rs: use crate::s::Stack;  #[test] fn t() { assert_eq!(Stack::<u8>::new(), x); }
  
  Observed: no edge (base: t -> Stack.new 1.0). Same-file `mod tests` too. Effect is limited: an integration-test affected run still picked the test via its `use` import, and on ripgrep/serde every such removed edge was a wrong one (`Vec::<String>::new()`). Real loss needs a repo type's method, turbofish, inside a macro, with no other path.
  Fix: in the head walk, on `>` skip back over the balanced `<...>` and the `::` before it, then continue to the type name.
  
  ## R12G-4 (P2) Local-call detection is quadratic in function size (about 15x on a 5000-line function)
  graph.py:2922 `_calls_local`: per distinct called name, `_declared_ends` regex + `_parameter_names` over the whole function; per site a line-offset loop. Not profiled to a single line.
  perf.py (Go `v{i} := fn{i}(1); fn{i}(v{i})` in one function): 1000 names 8.4 s vs 1.9 s base; 2500 names 49.3 s vs 3.3 s. C++ 1000: 12.4 s vs 2.0 s. Real corpora in LOCAL_CALL_LANGS were within 1.3x.
  Fix: cache line offsets per span; skip `_declared_ends` when every occurrence of the name is followed by `(` (one cheap search), or collect bound names in one pass per function.
  
  ## Corpus comparison
  25 corpora. Removed 1.0 edges: cobra 7, gin 49, leveldb 8, serde 135, ripgrep 24, json 2. Over 60 sampled against source: all were wrong edges at base (bare call bound to a method, `Some`/`Ok`/`drop` bound to repo items, local closures, `Status::Corruption` bound to a LogReporter, `Vec::<T>::new`). No new crash seen. Only removed edges were source-checked, not the added ones beyond spot checks (ripgrep's 3 are correct). Nondeterminism not specifically tested.
  
  # GS
  # R13 graph-static (snapshot 26ecadfe)
  
  All scripts in <local, not copied>/r13/graph-static/m: `run.py <cases>.py` (annotation `//= name>Qual`; `-` = no 1.0 edge allowed).
  Corpora (graph-static/repos): Dapper, MediatR (C#), okio, moshi (Kotlin/Java), Alamofire, swift-argument-parser (Swift).
  All build without crash, 4-21 s. ~60 sampled 1.0 CALLS edges per language.
  
  ## R13GS-1 P0: a bare call binds at 1.0 to a member or nested type of an unrelated class
  Repro: `class Child { void m(){ inh(); new Nest(); } }` + elsewhere `class Decoy { void inh(){} static class Nest{} }`.
  Expected: no 1.0 edge. Observed: 1.0 (bare.py, 36/54 cells).
  Variants: methods in Java, C#, Scala, Swift, C++ (not Kotlin/Go/Rust); nested types in Java, C#, Kotlin, Swift, C++;
  tiers unique_global_name, same_module, imported_symbol, static_type (C# `Result.Ok()` -> nested D.Result).
  Java: an imported class's method even beats the inherited one (`class A extends Base` + `import b.B;` -> `inherited()` -> B.inherited 1.0; dbg.py d_inh_imp).
  Real: Alamofire 160 edges `Result {` (stdlib) -> PathMonitor.Result; swift-argument-parser `first`, `contains(where:)`, `Key(..)`, `Value(..)`.
  Where: graph.py:3799 `_kotlin_unreachable` (Kotlin only, skips classes); `_choose` 4358+.
  Fix: apply that filter to java/csharp/scala/swift/cpp and to nested types: a bare name reaches a member only from the lexical
  owner chain, its bases, or a static import (`import static`, `using static`, Scala `import X.m/_`); unresolved base -> <1.0.
  C++ namespace members and Scala package objects are not class members: do not filter them.
  
  ## R13GS-2 P0: an explicit import of an external name is ignored; the call binds to a same-named repo symbol at 1.0
  Repro: `import platform.zlib.deflate` + `deflate()`; repo has top-level `fun deflate` elsewhere.
  Variants (ext.py, 22/24): Java `import com.ext.Builder; new Builder()`; Kotlin function/class; Scala class and object member;
  C# `using Builder = Ext.Lib.Builder;`; Rust `use flate2::deflate;` and `use extlib::Builder; Builder::new()`;
  Go dot import of an external module; C++ `using std::sort;`.
  Real: okio Deflater.process `deflate(..)` (import platform.zlib.deflate) -> DeflaterSink.deflate 1.0;
  DeflateKotlinTest `import java.util.zip.Deflater` -> okio native Deflater 1.0; `import okio.Path.Companion.toPath` -> private Buffer.toPath.
  Where: graph.py:3807 and 3519 (`callee in import_bound` switches filtering OFF); `_stays_external`.
  Fix: in all languages, a single-name import whose path resolves to no repo file/package makes that name external in the file.
  
  ## R13GS-3 P1: symbols invisible outside their file/package are bound from outside at 1.0
  Variants (vis.py, 15/15): C `static`; C++ `static` and anonymous namespace; Go unexported in another package;
  Rust non-`pub` fn in another module; Kotlin `private` top-level; Swift `private`/`fileprivate`.
  Real shape: repo `static int printf/strlen` in one .c takes every other file's libc call (native.py c_basic).
  Fix: drop candidates whose visibility excludes the caller's file/package before every name tier.
  
  ## R13GS-4 P1: a declared receiver type does not narrow when the name tier already contains that type's method
  Repro: `import b.B; void m(B b){ b.zap(); }` + unrelated `D.zap` -> both 0.5 (expected B.zap 1.0). Very common; `rag` (min-conf 1.0) skips it.
  Variants: Java, Kotlin, C#, Scala, Swift, Go, C++ (params and fields); C# `using static` likewise 0.5.
  Rust never narrows at all, imported or not (rs.py).
  Where: graph.py:3313 `any(c in typed ...)` returns "keep chosen" as soon as ONE candidate matches; graph.py:4842 omits
  imported_symbol/import_alias; graph.py:234 `_DECLARED_TYPE_LANGS` lacks "rust".
  Fix (tried on a copy, m/patch; test suite NOT run): `any` -> `all`, add the two tiers, add "rust". The matrix LOWs for typed
  params/fields clear; moshi +42 edges to 1.0 and 533 fan-out guesses removed, Dapper +14 / 80.
  Check that interface implementors are still kept (`_is_subtype_member`).
  
  ## R13GS-5 P1: Scala `new X(...)` makes no CALLS edge
  `class B(i:Int); def a() = new B(1)` -> nothing (same file, imported, generic `new G[Int]()`; more.py sc_new1). `C(1)` case-class form works.
  Where: parse.py:455 Scala `call_types` = {"call_expression"}. Fix: handle `instance_expression` (and bump PARSE_CACHE_FORMAT).
  
  ## R13GS-6 P2: inherited calls missing or downgraded
  a) A repo class named Base/Component/Model/Interface/Record in another file: C#, Scala, Swift resolve no INHERITS;
     `this.x()`/`base.x()`/`super.x()` get no edge (inh.py). graph.py:2462 COMMON_STDLIB_BASES + 2483 `_same_package` java/kotlin only.
     Fix: give csharp/scala/swift the same-namespace/module fallback.
  b) Bare inherited call with a same-named decoy stays 0.5: C# base in another folder, Scala/Java grandparent (inh3.py).
     Fix: use the base_class tier for bare calls too (graph.py `_choose`, `receiver == "self"` condition), in implicit-this languages.
  
  ## R13GS-7 P2: other missing edges
  - Kotlin `import b.other as renamed; renamed()` and `import b.Thing as Th; Th()`: no edge (miss.py kt_alias).
  - Rust bare turbofish outside macros `gen::<i32>(1)`: no edge (`S::g::<u8>()`, `crate::gen::<u8>()` work) (miss.py rs_turbo).
  - Java anonymous class calling an outer method (`new Runnable(){ run(){ helper(); } }`) is 0.5 (jvm.py j_anon).
  
  # GD13
  # R13 graph-dyn (snapshot 26ecadfe)
  Matrices in graph-dyn/: c_py.py, c_js.py, c_php.py, c_rb.py (about 1800 cases, run.py; `RN=1 bash go.sh c_js`), probes t4..t13.py. Outputs *1.out (realistic names).
  Counts: P0 2, P1 5, P2 1. All reproduced by running. Not diffed against an older commit, so "new vs old" is unknown.
  Line numbers are repo2graph/graph.py.
  
  ## GD13-1 (P0) A type imported from, or qualified into, an external package binds to the repo's same-named class at 1.0
  Very common (Request, Client, Model, Controller, Base, Collection, Config).
  - PHP: `use Illuminate\Database\Eloquent\Model; class User extends Model {}` with repo App\Models\Model -> INHERITS 1.0; `$this->save()` -> App\Models\Model.save 1.0 base_class. Expected no repo edge.
    Failing: use X / use group / use namespace + Pkg\A / \Vendor\Pkg\A / \A / alias; forms new, A::s(), typed param, typed property, parent::, $this-> inherited, extends, new A() edge; `use function Vendor\f; f()` and `\Vendor\f()` -> repo f 1.0.
  - JS/TS: `import { Client } from 'pg'; new Client().send()` / `const c = new Client(); c.send()` / `Client.create()` / `require('pkg')` destructure / `class U extends Client` (import from external) / `extends React.X` / `c: Sentry.Client`, `new Sentry.Client()` / TS typed param. All 1.0 to the repo class (`import {EventEmitter} from 'events'` -> repo EventEmitter.on 1.0).
  - Ruby: `Ext::Client.new.send`, `Ext::Client.s`, `class U < Ext::Client`, `include Ext::M`, `self.m` under it, `::Ext::Client`, `Gem::Specification::Client` -> top-level repo Client / M 1.0.
  - Python: CLEAN (bindings handle it).
  Cause: _outside_receiver (2597) returns False when the repo defines the name, before looking at the file's import binding; _resolve_bases/match_bases (2397, 4981) and _receiver_types (2690) match the leaf name only.
  Fix: one predicate "this name, as written in this file, is bound outside the repo" (import from external module; PHP FQN/`use` namespace that no repo file declares; Ruby `X::` prefix that is no repo module), applied to bases, receiver types, static receivers and constructors before any name match.
  
  ## GD13-2 (P0) An imported name whose definition is not a symbol binds to an unrelated same-named function at 1.0
  Very common in JS (memo/forwardRef/debounce/styled/factory exports).
  `lib/mod.js: export const f = wrap(impl);` `zzz/other.js: export function f(){}` `main.js: import {f} from '../lib/mod'; f()` -> zzz/other.js::f 1.0.
  Variants (JS and TS): `export const f = wrap(x)`; `export const { f } = makeApi()`; `export default makeApi()` + default import. Python: `f = partial(g,1)`, `f = inst.run`, `f = lambda: 1`, `f = lru_cache(None)(g)`, `f, g = make()`, then `from m import f` -> z.py::f 1.0 (same_module / unique_global_name).
  Cause: _choose (4452-4485): tier3_imported finds no symbol, then same-dir / lone-global tiers take over.
  Fix: when the name is import-bound to a repo file that has no such symbol (and does not re-export it), stop: no edge (or <=0.5), never tiers 4/5.
  
  ## GD13-3 (P1) A parameter or local that shadows a module name gets a 1.0 edge to that module's function
  - JS/TS, even with NO import: `src/logger.js: export function flush(){}`; `src/u.js: export function run(logger){ logger.flush(); }` -> flush 1.0 (same_module; other dir: unique_global_name). Common names: logger, config, db, api, utils.
  - JS/TS with `import * as api` / default import: param `api`, `const api = get()`, `xs.map(api => api.f())`, destructured `({api})` -> 1.0.
  - Python with `from pkg import config`: unannotated param, `config = get()`, for target, comprehension var, method param -> config.py::load_all 1.0. (`config: dict` and no-import are correct.)
  - Python bare: `def run(A): A.s()` where A is an imported class -> 1.0.
  Cause: names_home (4014) / _typed_receiver (3331) treat the receiver text as the module/class without checking whether the enclosing function binds it.
  Fix: if the receiver root is bound locally (_declares / cd "local"), names_home is False, so it becomes 0.5 or nothing as other unknown receivers.
  
  ## GD13-4 (P1) PHP and Ruby: a known receiver type does not pick between same-named methods (0.5 each instead of 1.0)
  Very common: any second class with `find`/`save`/`handle`/`call`.
  `class Z { m() }` elsewhere; `use App\Lib\Client; $x = new Client(); $x->m();` -> Client.m 0.5 + Z.m 0.5 (0.1/0.1 for builtin-ish names like find).
  PHP: new, inline new, typed/nullable/union param, typed/promoted/assigned property, factory return, closure/arrow capture, instanceof, `Lib\A::s()`, `\App\Lib\A::s()`, `\App\Lib\f()` (two functions f). With alias (`use X as B`) or qualified type (`Lib\A`, `\App\Lib\A`) it is 0.5 even without a decoy.
  Ruby: `x = A.new; x.m`, `A.new.m`, `A.new().m()`, `@a = A.new`, `||=` memo, constant `X = A.new`, `self.class.s` inherited, `extend M`; nested-module constant `A.s` inside `module P` -> P::A and ::A 0.5 each. `Lib::A.new` typed: 0.5 without a decoy.
  Python/JS/TS: fine for the same matrix.
  Cause: _declared_target (3287) returns early when ANY chosen candidate is already the typed one (`any(c in typed ...)`), and tier3 (~4465) has just appended every other same-named method; also type names keep alias/qualifier.
  Fix: narrow `chosen` to `typed` whenever chosen has non-typed extras (all not subtypes) and the type is not borrowed; map alias/FQN to the leaf class first. Java/Go share _declared_target (not checked; graph-static's area).
  
  ## GD13-5 (P1) PHP: aliased base class or interface produces no INHERITS edge
  `use App\Lib\Client as BaseClient; class U extends BaseClient { run(){ parent::ping(); } }` -> no INHERITS; parent::ping -> external:ping CALLS_EXTERNAL 1.0. Same for `implements R` (`use ...\Renders as R`). Fails with and without psr-4 mapping. Common.
  Cause: _resolve_bases/match_bases (2397-2466, _php_base 3436) do not map the alias to the imported class.
  Fix: translate a base name through the file's `use ... as` table before match_bases.
  
  ## GD13-6 (P1) Ruby `super` is always recorded as external:super at confidence 1.0
  `class Special < Base; def total_price(x); super; end` (also `super(x)`, `super x`) -> CALLS_EXTERNAL external:super 1.0; no edge to Base#total_price. One of the commonest Ruby constructs. (Affected-tests still selected my spec via INHERITS/require, so no silent miss seen.)
  Cause: the parser emits a call named `super`; _super_choice (4509) only handles `super.m`-style (Python/JS/Java).
  Fix: for Ruby, rewrite `super`/`zsuper` to a super call of the enclosing method's name (mixins included).
  
  ## GD13-7 (P1) CommonJS export forms lose edges
  Express/Node style, very common. lib/mod.js + `require` in main.js:
  - no edge at all: `module.exports = f` / `= function name(){}` / `= () => {}` + `const x = require(..); x()` (same name or not); `exports.g = f`; `module.exports = { g: f }`; `require('./mod').f()`. With an unrelated f elsewhere, `module.exports = f; const g = require()` variant cjs4 gives that other function 1.0 (WRONG).
  - 0.5 only (so invisible to `rag`, min-conf 1.0): `exports.f = function(){}`, `module.exports.f = ...`, `api = module.exports = {}; api.f = ...` called as `m.f()`.
  - `module.exports = ClassName` imported under another name: `new B().m()` 0.2, `B.s()` 0.5, `class C extends B` this.m() 0.5.
  affected-tests did select the test for `module.exports = f` (flagged incomplete), so the loss is in graph/query.
  Fix: treat `module.exports`/`exports.x` as the file's default/named export bindings (same table as ESM), and resolve require() bindings through it.
  
  ## GD13-8 (P2) Bare calls bound at 1.0 to a def that is out of scope
  - Python `def run(): from json import dumps; dumps()` (also `import os as f`) in a file with top-level `def dumps` -> that def 1.0.
  - Python/JS/TS `def a(): def f(): ...` and `def run(): f()` -> a.f 1.0 (a nested function is not visible there).
  Fix: a function-local import or nested-elsewhere def is not a candidate (tier2 _drop_nested should apply to bare calls with no other match; local import wins over module def).
  
  ## Checked, clean
  Python import forms (absolute, relative, aliased, star, try/TYPE_CHECKING), __init__ re-export chains, inheritance/MRO/super/cls/self, typed params/fields/factories, external same-named types. JS/TS named/default/namespace/barrel re-exports, tsconfig paths/baseUrl/extends, package imports and workspaces, JSX, dynamic import, TS modifiers. Flask/starlette/httpx: ast oracle over 1.0 CALLS found no wrong edge after inspection of the sampled non-`ok` sites (most are attribute receivers the oracle cannot judge).
  
  ## Seen, not counted
  - Python: a module-level `f()` outside any def/class gives no CALLS edge (class-body calls do). Looks like the design (symbols only); not verified in docs.
  - Python `with Client() as c: c.m()` and TS `(o as T).m()`, `({x}: {x: T})`, `<T extends C>` stay 0.5.
  - Ruby inherited/mixin bare calls: covered by the KNOWN bare-call limit.
  - `$this->n()` through `use T { m as n; }`: no edge (uncommon).
  
  ## Not covered
  MCP/query surface of these edges, git-history edges, .jsx/.mjs/.cts extensions, Python namespace packages, PHP include-only projects, Rails autoload/concern-heavy code, decorators that replace a function with a class instance.
  

