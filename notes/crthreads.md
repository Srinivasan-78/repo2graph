# crthreads: triage of PR #640 bot findings at b07bc58

Fixer coverage was tested by running the repros with PYTHONPATH set to r13/graphstatic, r13/graphdyn (graph items), builds, affected, climcp, extdocs. r12/graph is contained in graphstatic. Worktrees were moving (builds committed 8c24e48 during the run).
Only three REAL items are covered: T22 (graphstatic), T44 (builds 8c24e48), T20 (extdocs, uncommitted; read, not run).

## Threads (50)

| thread | where | verdict | sev | note |
|---|---|---|---|---|
| 5024265424 | docs/cli.md:200 | REAL | P2 | T1 |
| 5024265434 | derived.py route ids | ACCEPTED | | KNOWN: "Two routes that differ only in a secret value merge into one node after redaction." |
| 5024265447 | events.py:34 | REAL | P2 | T3 |
| 5024265464 | Java A.A() | REAL | P2 | T4 |
| 5024265476 | Rust super/inline mods | REAL | P3 | T5 |
| 5024265483 | Lua nested function | REAL | P1 | T6 |
| 5024265487 | macro candidate_count | REAL | P3 | T7 |
| 5024265494 | Rust pub alias | REAL | P2 | T8 |
| 5024265497 | build lock counted | REAL | P3 | T9 |
| 5024265507 | include-rescued tests | REAL | P2 | T10 |
| 5024265516 | alias_method splat | REAL | P2 | T11 |
| 5024265527 | Ruby block params | REAL | P2 | T12 |
| 5024265535 | lua_table redaction | FIXED | | 8edfabd `_scrub_facts` empties literals in call_details; no leak in graph, parse facts, or at the 200-char cut |
| 5024265551 | fragment mark | REAL | P3 | T14 |
| 5024265559 | SCIP signature test | REAL | P2 | T15 |
| 5024265582 | doctor hint path | REAL | P2 | T16 |
| 5024265595 | test cache | REAL | P3 | T17 |
| 5024265607 | test mtime | REAL | P3 | T18 |
| 5024983265 | nested pytest_plugins | REAL | P1 | T19 |
| 5024983274 | VS Code exit 1 | REAL | P2 | T20, covered by extdocs |
| 5024983283 | C++ namespace Hash::Hash | REAL | P2 | T21 |
| 5024983291 | Kotlin ancestor extension | REAL | P1 | T22, covered by graphstatic |
| 5024983300 | route path literal removal | REAL | P2 | T23 |
| 5024983311 | pragma regex | REAL | P2 | T24 |
| 5024983351 | jest projects | REAL | P1 | T25 |
| 5024983358 | SQL unterminated | REAL | P2 | T26 |
| 5024983366 | backslash password | REAL | P0* | T27 |
| 5025690633 | C++ ctor vs same-named function | REAL | P3 | T28 |
| 5025690642 | method Foo.Foo as ctor | REAL | P2 | T29 |
| 5025690646 | quoted brace | REAL | P2 | T30 |
| 5025690663 | mocha require dir | REAL | P1 | T31 |
| 5025690667 | sk-ant- in path | REAL | P2 | T32 |
| 5025690676 | bare "key" | REAL | P3 | T33 |
| 5025690699 | PASSWORD=Winter2026{} | REAL | P0* | T34 |
| 5025690714 | context across statement | REAL | P3 | T35 |
| 5026237082 | docs builtin vs 0.5 | FIXED | | docs/architecture.md: the sentence before the 0.5 rule gives name-only guesses 0.2 |
| 5026237090 | Ruby lexical superclass | REAL | P1 | T37 |
| 5026237101 | Ruby bare new | REAL | P2 | T38 |
| 5026237108 | uncertain_base | REAL | P2 | T39 |
| 5026237113 | Kotlin delegate regex | REAL | P2 | T40 |
| 5026237122 | pack forms | REAL | P3 | T41 |
| 5026768043 | _linked recursion | REAL | P2 | T42 |
| 5026768048 | wrappers Option::take | REAL | P2 | T43 |
| 5026768054 | config.base | REAL | P1 | T44, covered by builds |
| 5026768060 | jest --rootDir | REAL | P1 | T45 |
| 5026768067 | testRegex ReDoS | REAL | P2 | T46 |
| 5026768070 | Gradle closed main block | FIXED | | 45e1014: `"test" in f"{owner} {prefix}"`; the thread's build file selects it/java. Residual P3 by reading: a declared suite not named *test*, on one line after `main {}`, still takes `main` as owner |
| 5026768078 | password: Winter2026Secret, | ACCEPTED | | KNOWN: "an unquoted capitalised identifier after a secret key followed by `,` `)` `|` `=` is a type annotation, kept." |
| 5026768087 | metadata subtree | REAL | P3 | T49 |
| 5026768091 | test asserts nothing | REAL | P3 | T50 |

P0* = P0 by the rubric's wording (a secret reaches output), but only for a narrow value shape. Judge priority accordingly.

## Claims with no thread (summary.md, reviews.md)

| id | claim | verdict | sev |
|---|---|---|---|
| S1 | Merge risk: credentials pass redaction | REAL: T27, T34, T33 (T48 accepted) | see above |
| S2 | Merge risk: costly checkout-controlled regex | REAL: T46, T24, T26, T40 | P2 |
| S3 | Merge risk: tests silently missed | REAL: T19, T25, T31, T45 | P1 |
| A1 | MCP: a dir node's basename is not tested against server keywords | REAL | P2 |
| A2 | MCP stats read vs rebuild keeps an unclassified hub | REAL (function level; race not run) | P3 |
| A3 | manifest + chunks marker drops a source subtree silently | REAL | P2 |
| A4 | report-only build checks jsonl before the lock only | REAL (code reading, not run) | P3 |
| A5 | doctor/index-status intact when a declared jsonl has no checksum and is gone | REAL | P3 |
| A6 | SQLite format bump during mixed-version handoff | NOT VERIFIED (consequence of the format bump) | P3 |
| A7 | VS Code exit code | same as T20 | |
| C1 | CHANGELOG parse cache version wrong | FIXED (says 39) | |
| C2 | CHANGELOG "methods are kind method" omits signatures | REAL nit (line 42; line 133 does mention method_signature) | P3 |
| C3 | CHANGELOG Windows "never runs" over-claims | WRONG: `repo2graph.executable` is machine-scoped and untrusted workspaces are unsupported, so a workspace cannot set it | |
| C4 | CHANGELOG "every index path warns when stale" | ACCEPTED: "Same-size same-mtime edit missed by index-status" | |
| C5 | architecture.md "1.0 is a certainty" wording | REAL nit | P3 |
| C6 | wall-clock limits left in tests (test_cr_graph.py:83,136; test_cr4_regress.py:128; test_cr5_tw.py:27) | REAL (BRIEF forbids these) | P3 |
| C7 | core.test.ts uses Date.now() | WRONG: it only needs a different mtime, which +5 s always gives | |
| C8 | cmd_setup stale hand-built message untested | REAL nit (cli_build.py:~722) | P3 |
| C9 | PR title over 72 chars | PR metadata, not code | nit |

## REAL details

Graph
- **T4 / T29** (P2). `class A { void A(){} void run(){ A(); } }` gives `run -> A` (class) 1.0; expected `A.A`. `class Foo { public void Foo(){} }` plus `new Foo()` hides the never-called `Foo.Foo` from entrypoints. Cause graph.py:513 `_never_called`, edgemeta.py `same_name_constructor` (name match only). Fix: record constructor_declaration at parse time and test that.
- **T21** (P2). `namespace Hash { int Hash(int x){return x;} } ... Hash::Hash(1)` gives `run -> Hash` (the namespace) 1.0. Same cause (graph.py:513, `function` in ctor_kinds for cpp). Same fix: only when the parent is a class.
- **T28** (P3). A called free `Foo()` in util.cpp removes `Foo::Foo` of an unrelated class from entrypoints. derived.py:~95 `_built_constructors` (marked as a shortcut). Fix with the same ctor identity.
- **T5** (P3). `mod child; use super::config;` on ONE line in user.rs imports `user/config.rs`; expected `models/config.rs`. graph.py:~1993 counts line overlap. Fix: count only modules with a body containing the import.
- **T6** (P1). `function outer() local function inner() end inner() end` gives `CALLS_EXTERNAL inner` 1.0; expected `outer.inner`. graph.py:4773 `_lua_reachable` treats the enclosing function as a table. Fix: skip the table rule when the qualname parent is a function.
- **T7** (P3). `m!()` edge has candidate_count 0. graph.py:~4805 returns `all_cands` (macros are not in by_name); return `chosen`.
- **T8** (P2). lib.rs: inline `mod calc { pub fn f }`, `pub use crate::calc::f as alias_f;`, plus legacy/calc.rs `f`: caller of alias_f binds legacy/calc.rs::f 1.0. graph.py `_rust_choice` / `_in_module` matches by file basename. Fix: resolve the module path from the re-exporting file, inline modules included.
- **T22** (P1, graphstatic). `extra()` in `Child : Parent()` for `fun Parent.extra()` in another file is external 1.0. Fixed on graphstatic.
- **T30** (P2). `export const helpers = { label: "}", wrap };` then `helpers.wrap()` gives an extra external 0.5 and no edge through the object ("ok" label gives a single 1.0 edge). graph.py:~670 `_object_literals` counts brackets in strings. Fix: blank strings first.
- **T37** (P1). `module Admin; class User < Base` with `Admin::Base` and `::Base` inherits `::Base` 1.0 (also in one file). graph.py:2477 `_ruby_classes` prefers the exact top-level name. Fix: try enclosing lexical scopes innermost first (not for compact `class Admin::User < Base`, nor `::Base`).
- **T38** (P2). `new()` in `A::Factory.make` splits 0.5 between A::Factory.new and B::Factory.new. graph.py:~3552 uses `_last_segment(sym.parent)`. Fix: full class identity.
- **T39** (P2). C#: `var pool = new Pool(); pool.Save()` with `Other.Save` beside the caller and `Pool.Save` elsewhere: correct target at 0.2 ambiguous. graph.py `_decide` keeps `uncertain_base` after `_declared_target` replaces the choice. Fix: clear it there.
- **T43** (P2). `m: Mutex<Option<Config>>`, `self.m.lock().unwrap().take()` binds `Config.take` 1.0; it is `Option::take`. graph.py:278 `_wrappers_owning` / `_prepare` unwraps all layers. Fix: unwrap only what the chain consumes.
- **T23** (P2). `@app.get("/files/o'brien")` with redact stores route path `/files/o''`. parse.py `_scrub_facts` applies literal removal to `s.frameworks`. Fix: only redact_content for normalised route values.
- **T11** (P2). `alias_method(*[:run2, :run])`: file indexed with no symbols ("parse crashed"). parse.py:~975 indexes `values[1]`. Guard the length.
- **T12** (P2). `helper; [1].each { |helper| helper }; helper` gives no call to A#helper. parse.py:1017 `_ruby_locals` is method-wide. Fix: scope block params to their block.

Affected tests / CLI (each returned an empty selection with no warning, with a passing control)
- **T19** (P1). conftest loads `testing.first`, which has a non-literal `pytest_plugins` leading to a hook using lib.py: nothing selected (literal control selects tests/test_x.py). runner_config.py:~180 drops the nested unsure flag. Keep it for every scanned plugin module.
- **T25** (P1). Two jest `projects`, each `setupFiles: <rootDir>/setup.js`; change b's: nothing (single-project control selects). runner_config.py:312 `roots[0]`. One context per project, or flag incomplete.
- **T31** (P1). `.mocharc.json {"require":["./hooks"]}` with hooks/index.js: nothing (explicit `./hooks/index` selects). runner_config.py `_resolve` refuses every directory index. Refuse only for search-root keys (`roots`, `modulePaths`, alias).
- **T45** (P1). script `jest --rootDir packages/a --testMatch '<rootDir>/checks/*.js'`: nothing. runner_config.py `--rootDir` is a skipped value (_VALUE_FLAGS). Use it as base, or flag.
- **T44** (P1, builds). `.mocharc.json` with a `//` comment: AttributeError `_JsConfig.base`. Fixed on builds (test/a.test.js selected).
- **A3** (P2). `pkg/agent/manifest.json` `{"format":"repo2graph/1"}` + empty `pkg/agent/chunks.jsonl` beside pkg/m.py: changing m.py selects nothing (control selects test_m.py). discovery.py:~36. Fix: exclude only the index files, or report the exclusion as incomplete.
- **T10** (P2). `--include '**/*.py' --include 'generated/**' --exclude-dir generated`: generated/test_x.py is indexed and selected, yet reported "built without 1 test file", forcing the full suite. graphdiff.py:~3755 `_excluded_tests`. Skip files that are in the index.
- **T9** (P3). `-o .r2g` in a repo: the lock `..r2g.r2glock` counts as skipped_dotfile, so two-dir diff says incomplete. discovery.py:353. Separate counter.
- **T46** (P2). `--testRegex '(a+)+$'` on a 24-char name: 1.4 s, x4 per 2 chars. runner_config.py `_jest_pattern`. Reject nested quantifiers and flag.
- **T42** (P2). git repo 1100 dirs deep: `build` dies with RecursionError. discovery.py:486 `_linked`. Iterate.
- **T3** (P2). `shell_arg('a\\b')` returns it unquoted on POSIX. events.py:~34. Allow `\` in the fast path on nt only.
- **T16** (P2). index-status corrupt hint is `run repo2graph doctor` without the -o path. status.py:751.
- **T20** (P2, extdocs). extension.ts:~434 throws on exit 1 before parsing the report.
- **T1** (P2). docs/cli.md:199: with `--git-history 200`, a second incremental build does not report unchanged (run; status.py:884 `_ineligible`). Qualify the sentence.
- **A5** (P3). Delete nodes.jsonl and its checksum entry: doctor "intact", index-status CURRENT, query refuses. integrity.py:~736. Use the manifest's `written` list for presence.
- **A4** (P3). cli_build.py:~194 jsonl check is not repeated under the lock at :250.

Security (redact_content / path rules; no listed branch changes these)
- **T27** (P0*). `echo 'A7qz\m9x' | docker login --password-stdin` unchanged; without the backslash it is redacted. security.py:~961 and the capture above it exclude `\`.
- **T34** (P0*). `PASSWORD=Winter2026{}` unchanged in .env, .sh, .properties, compose, txt. security.py:2796/2809 `_GO_CODE_VALUE_RE` applies to any file. Apply to Go only (or require no digit).
- **T33** (P3). `{"name":"key","value":"Zq7mXw9KpL2vTs"}` unchanged (`api_key` redacted). security.py:2408 needs a character before `key`.
- **T32** (P2). `_is_secret_path('docs/sk-ant-api03-A7mZ_2qV9_...txt')` is False. security.py:429 / the `sk-` branch of the vendor shape. Allow `_` in the body.
- **T35** (P3). `token = read_token(); emit("PaymentReady42")` redacts the event name; on two lines it does not. security.py:3237 region. Stop at `;`.
- **T49** (P3). Under `password:`, a `description: |` block or nested flow map is redacted as a secret (a single-line description is kept). Track metadata ancestry.
- **T24** (P2). `FMT_PRAGMA(` + 16000 quotes: 1.6 s, x4 per doubling. parse.py:~2399. `[^"\r\n]*"` for the first wildcard.
- **T26** (P2). unterminated SQL string with 8000 `\'`: 1.15 s, x4 per doubling (closed: 0.04 s). security.py:646. Add an unterminated-string alternative.
- **T40** (P2). `// object : K ` + 8000 `by ` : 3.6 s, x4 per doubling. parse.py:~2416. Scan each header once.
- **A1** (P2). with `--secret-keyword zephyr`, `secret_path("src/zephyr")` is True but the dir node is tested as `src/zephyr/_`: False. mcp/common.py `_path_secret`. Test both.
- **A2** (P3). `_hide_secrets` keeps a hub the held graph does not know. mcp/tools.py. Drop unclassifiable hubs. climcp edits this function but still keeps them.

Retrieval, docs, tests
- **T14** (P3). a complete 4000-char one-line README is marked "cut inside a long line". query.py:2600 infers from length. Carry a flag from the chunker.
- **T41** (P3). split caller, budget-tokens 3000: joined form over half the budget, part 1 would fit, yet only `def caller():` is shown. query.py:2743 checks forms[0] only.
- **T15** (P2). no test for scip.py:658 `method_signature`.
- **T17** (P3). test_cr_graphdiff.py gd9 second case is served from the lru_cache of pytest_options (graphdiff.py:1720).
- **T18** (P3). test_cr2_retrieval.py:74 relies on the rewrite's mtime moving (coarse filesystems; not run).
- **T50** (P3). test_cr6_typed.py `test_every_config_reader_takes_any_json_shape` asserts nothing.
- **C2, C5, C6, C8** as in the table.

## Not verified
No full pytest (review only). VS Code items were read, not run. A4, A6, T18 not reproduced. No repo file edited; nothing posted.
