# prec-flags: why `diff --affected-tests` says "incomplete" (INTERIM 2)

Code: /home/user/wt/rev-prec @18c6a7c. Sample: the stored coverage-oracle samples. Scripts and raw results in this folder.
"silent" = a test that ran the edited code is not selected AND no flag. All patches are simulations (monkeypatch), no repo edit.

## Measured so far (JS/Go, 170 edits/repo, express 109)
| repo | flag now -> after | missed edits now -> after | silent now -> after | patch |
|---|---|---|---|---|
| viper | 92% -> 0.6% | 1 -> 0 | 0 -> 0 | 1+2+3 (gov3.py) |
| cobra | 69% -> 33% | 30 -> 8 | 0 -> 0 | 1+2+3 |
| gin | 55% -> 45% | 17 -> 3 | 1 -> 1 (same old one, errors.go Unwrap) | 1+2+3 |
| commander | 98% -> 0% | 54 -> 1 | 1 -> 1 (same) | 1+4+5+6 (simc.py, offline) |
| express | 44% -> ~0% | 9 -> 9 | 9 -> 9 (pre-existing) | 4 |

## Changes, by gain (general rules)
1. **Walk to a fixed point.** graphdiff.py:4129 `max_hops=4` (CLI default cli.py:841, cli_query.py:962). Cap is the most
   frequent reason and hides real misses (express-validator 8 -> 2, cobra 30 -> 13, gin 17 -> 6, viper no change).
   Risk: selection grows (size being reported below); CPU on zod to be checked.
2. **Go: `go_uncalled` flags only a function with a possible hidden user** (graphdiff.py `_uncalled_reasons`/`_uncalled_go_functions`):
   name mentioned somewhere as a non-call identifier, or a method whose name is in a repo interface or the stdlib interface set
   (see gov.py `STD`). An exported method merely nobody calls is not a hidden-user case. Keep `_go_tests_naming` on the full list.
   viper 155/170 -> 1 flagged, cobra 86 -> 56. NOT safe without 3.
3. **Missing edges for Go interface/value use** (gov2.py/gov3.py): when an edited method's name is in an interface (repo or
   stdlib), also walk from the functions that construct its type (`T{`, `&T{`, `pkg.T{`, `new(T)`, conversion `T(x)`); when an
   edited function has no caller, walk from the functions that mention it as a value, or that use a package const/var template
   holding `{{ .Name }}`. Fixes viper finder.Find, gin fs.FileSystem.Open, response WriteString, several cobra template methods.
4. **`module_holds` is a note, not an incompleteness** (graphdiff.py end of `_walk_held_values`: "every importer of them was
   walked"). Hit rate as sole reason: 0 in express/express-validator/commander/gin once 1+5+6 are in. Return it in a
   separate `notes` field (do not put it in `incomplete_reason`). Do 5 and 6 FIRST for commander, else 39-54 silent misses.
5. **A test file on disk that the index does not hold is always selected** (graphdiff.py `_framework_reasons`/walk.tests).
   Real defect found: `tests/options.env.test.js` is dropped as a dotenv secret (security.py:2051 `".env." in name`) with no
   flag: 40 commander edits are missed, masked only by `module_holds`/`max_hops`. Do not loosen the secret rule.
6. **A test that runs a script is linked to it**: a string literal in a test file that resolves to a repo script (or
   `path.join(dir,'./fixtures/pm')`, extensionless `#!/usr/bin/env node` files are CONTAINS-only, not parsed) whose imports
   reach the code. commander: with 5 alone 39 edits still miss; 5+6 leave 1. Simulation is coarse: +3 tests/edit (of ~107).
7. **Apply jest/vitest literal patterns instead of flagging** (graphdiff.py:1127 `_custom_js_matchers`, runner_config.py:1028).
   express-validator and zod flag 170/170 for `testRegex`/`include` that name no file `is_test_path` misses. NOTE: on
   express-validator 2 misses are covered ONLY by this flag (utils.ts `toString` imported `as toStringImpl` and held as a
   constructor-parameter default: no edge; context.ts `addError` called in an `it()` callback: no edge). Fix those edges first.
8. tanstack `jsconf_bare` (150/150): one unresolved bare import named `json` (import attribute?), being checked.

Python (fixture edges `--framework-edges`, registered, shadowed_builtin, protocol) is running now.
