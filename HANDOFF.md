# repo2graph PR #640: state on 23 Dec 2026, about 13:00 UTC

Notes branch only. Never merge it. `SCRATCH` in the notes and scripts means your own scratch folder outside the repo.

## Contents
- `notes/KNOWN.md`: severity rubric (P0-P3) and accepted items. Reviewers read it first.
- `notes/BRIEF.md`: rules used for every subagent. Its paths, "4 cores" and "max 2 workers" lines were for the old VM.
- `notes/*.md`: findings. `crthreads.md` holds the PR review items (T, A, C numbers).
- `tools/`: review matrices and measuring scripts, by topic. They have the old VM's paths and need adjusting. `tools/union.py CHANGELOG.md` keeps both sides of a changelog conflict; `tools/scorecard.py` regenerates the language scorecard in docs/architecture.md (run it from the repo root).
- `tools/corpus.txt`: real repos and the exact commits used.
- `data/`: gzipped coverage data. Python: `oracle-<repo>.json`. JS and Go: `units-*` and `hits-*`. See `tools/covoracle-js/README.txt` and `tools/precision/bench.py`.

## Branches
| branch | head | in r14/next | state |
|---|---|---|---|
| fix/coderabbit-pass | c18af78 | yes | PR #640 head. CI is red: Code Quality (mypy on win32, fixed in r14/next) and CodeQL (`--!>` pattern in security.py, fixed in r13/secsrc). Other test jobs had not finished. |
| r14/next | eb1a0a2 | - | c18af78 + r13/graphstatic at b6a7b06 + r14/misc + the win32 fix + CPU-time tests. ruff, format, mypy (linux, win32, darwin) clean. FULL SUITE AND BENCHMARK NOT RUN on it. |
| r13/graphstatic | 11ea708 | 2 fixes missing | PHP trait and nested base-name fixes. Full suite stopped at 49% with 3 unnamed failures. Added-edge review and before/after test-selection comparison not finished. |
| r13/graphdyn | 6bb2976 | no | Contains graphstatic, not its last 2 fixes. Full suite stopped at about 65% with 3 unnamed failures. Conflicts with r14/next in CHANGELOG, architecture.md, graph.py, parse.py. Check its list against GRAPH_FINDINGS.md (GD13) and r14-graphdyn.md; finding 2 there was left out of its scope. |
| r13/secsrc | 98ade85 | no | All config, thread and source findings fixed; just merged with fix/coderabbit-pass. Full suite before that merge: 6669 passed, 4 failed (1 fixed, 1 regenerated scorecard, 2 timing). Not rerun after. Open work below. |
| r13/builds | c0f7275 | 1 test commit missing | Its code is in r14/next. Interrupted-build test (SIGINT, SIGTERM, SIGKILL) was running, no bad result in 5 tries. Hostile inputs, concurrent builds, 6-repo byte comparison and the Laravel timing were not finished. |
| r14/runner | 4bd022e | no | WIP commit. T19, T25, T31, T45, A3, T10, T46, T9. Last full run: 9 failures, 3 of them timing; the other 6 were being fixed and are not re-verified (test_cr5_tw2 unapplied_pattern, test_cr7_tw vitest positional path, test_firstuser_diag committed_index, test_sweep_affected_tests tsconfig x3). |
| r14/precision | 0fdcbdf | no | WIP commit. See the table. It adds ONE SILENT MISS on express-validator that must be fixed before merging. |
| r12/graph, r13/affected, r13/climcp, r13/extdocs2, r13/secconf, r14/commands, r14/misc | | yes | Finished. |

No speed work was committed.

Hidden-conflict warning: r14/misc edited regexes that r13/graphstatic replaced with parse-tree code (bindings.py `LocalNames`). When merging graph branches, check that no slow pattern or removed helper comes back.

## Open work on r13/secsrc
1. Parsing TypeScript is up to 2x slower because each file is scanned whole and its fragments are redacted again (`_scrub_parsed` and `_found_secrets` in parse.py). Scan once and reuse the spans. Target: build CPU no worse than commit 534a00e, with identical redaction output.
2. `_scrub_parsed` replaces a found secret's text everywhere in the file. Prove that a secret equal to an ordinary identifier or module path cannot rename symbols or drop edges.
3. P2 leaks left: nginx `map`, `secure_link_md5`, `useradd -p`; 6 random base64url values.
4. Not verified: MCP server output, UTF-16 files, Vue, Svelte.

## Affected tests against real coverage
prec = selected tests that were needed; flag = edits marked incomplete; silent = missed a test with no flag.

| repo | edits | recall | prec | flag | silent | r14/precision |
|---|---|---|---|---|---|---|
| flask | 338 | 92.5% | 31.3% | 90% | 0 | not measured |
| httpx | 434 | 83.4% | 37.1% | 88% | 0 | same |
| starlette | 496 | 100% | 23.9% | 82% | 0 | prec 25.5%, flag 78% |
| click | 439 | 95.9% | 23.8% | 92% | 0 | not measured |
| express | 105 | 86.8% | 19.7% | 42% | 9 | same |
| express-validator | 170 | 94.4% | 27.1% | 100% | 0 | flag 99%, SILENT 1 |
| commander | 168 | 96.4% | 19.7% | 99% | 0 | recall 97.4%, prec 19.8% |
| zod | 154 | 100% | 5.3% | 100% | 0 | not measured |
| gin | 162 | 94.6% | 30.2% | 58% | 0 | same |
| cobra | 149 | 85.3% | 33.7% | 64% | 0 | same |
| viper | 87 | 99.3% | 55.9% | 89% | 0 | same |

Measured on code from before the graph branches. The causes and simulated gains are in `notes/prec-fp.md` and `notes/prec-flags.md`; follow the order given there (its items 5 and 6 come before 4). The 9 silent misses on express need their own fix.

## Graph items to do after both graph branches are merged (notes/crthreads.md)
T4/T29, T21, T28, T6 (P1), T7, T8, T30, T37 (P1), T38, T39, T43, T23, T11, T12, T5. Verify T22 and T44, which should already be fixed.
