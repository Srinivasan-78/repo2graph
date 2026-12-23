# r14-uncovered review (/home/user/wt/rev-base, frozen 534a00e)

No repo file edited. S=SCRATCH/r14-uncovered. All repros: `. /home/user/wt/rev-base/.venv/bin/activate`.

## 1. P1 - `--git-history` on a subdirectory of a checkout makes wrong CO_CHANGE edges and authors
Repro: git repo where root `a.py`+`b.py` change together 4 times, `sub/a.py`, `sub/b.py` exist and never do, `sub/c.py` changes alone. `repo2graph build sub --git-history 100`.
Actual: `CO_CHANGE file:a.py - file:b.py count 4` (these are sub/a.py, sub/b.py). Real co-changes inside a subdirectory are lost, since no printed path matches an indexed path. `--git-authors` is wrong too (sub/a.py and sub/b.py get 4 commits each; `git log -- sub` has 1 for them).
Expected (`git log --relative` in sub): no a/b edge.
Related, same parse: a name containing `"` (`q"x.py`) is printed quoted by git and silently gets no edge or author (co-changed 3 times, no edge).
Cause: repo2graph/cochange.py:88-104 runs `git log --name-only` without `--relative` or `-z`; line 186 matches toplevel-relative names against index-relative ones. status.py already uses `--relative -z`.
Fix: add `--relative -z` and split on NUL.

## 2. P1 - `--scip` silently ignores annotated or multi-line declarations
Repro: `python S/sc.py` (builds a SCIP index with the real scip.proto). Java `class X { @Deprecated \n public void area() {} }`, class Y with `area()`, and a SCIP reference at `s.area()` naming X#area.
Actual: two 0.5 name-resolver edges to X.area and Y.area (`scip_call_sites_resolved` 0 for it). The same shape in Python with a decorator resolves to 1.0.
Expected: one 1.0 `scip` edge to X.area.
Scope: `start_line` is the annotation or modifier line, not the name line, in Java (`@Override`, return type on its own line), C# `[Test]`, Kotlin, PHP `#[...]`, Swift `@available`, Scala, C/C++ (`static int\nsplit()`). Checked via nodes.jsonl for each; end to end for Java. An annotated class is unmapped too, so its bases fall back as well.
Cause: repo2graph/scip.py:660 looks up definitions only at `sym.start_line`.
Fix: have the parser record each symbol's name line (or match a same-named definition between start_line and that line).

## 3. P2 - LLM and Neo4j HTTP errors escape as tracebacks
Repro: `python S/ans.py`, `python S/ans2.py` (fake Ollama on loopback). A reply of `garbage\r\n\r\n` gives `http.client.BadStatusLine` traceback; a chunked stream cut mid-way (server restart) gives `http.client.IncompleteRead` traceback. `build --neo4j-uri` against the same server: both tracebacks too.
Expected: `ollama request failed: ...` / `neo4j push stopped after N of M`.
Cause: `HTTPException` is neither OSError nor ValueError: repo2graph/answer.py:771 and 837, export.py:167.
Fix: add `http.client.HTTPException` to those three handlers.

## 4. P2 - a cut-off or length-limited answer is reported as complete (exit 0)
Repro: `python S/ans3.py` (stubbed opener). All give `complete=True`: Anthropic `stop_reason: max_tokens`; Anthropic mid-stream `{"type":"error"}` (overloaded) after some text; OpenAI `finish_reason: length`; OpenAI stream ending with no `[DONE]`. Also a real socket close short of Content-Length (ans2.py `cut-length`): rc 0.
Expected (docs/cli.md:666-668, "a script cannot mistake a partial answer for a whole one"): stderr note and exit 3. Also applies to --hyde/--verify-answer, which accept the partial text.
Cause: answer.py:369-391 `_delta` reads only text deltas; no end marker or stop reason is checked.
Fix: per provider, require the normal finish (done:true / [DONE]+stop / message_stop+end_turn / finishReason STOP); otherwise mark incomplete.

## 5. P2 - `github` raises tracebacks for expected input errors
Repro (local dumb-HTTP server, S/gh.py, S/gh2.py): `repo2graph github o/r --ref HEAD~1` (or any rejected ref) -> `ValueError: not a valid git ref` traceback. `github o/r -o d --keep-clone d` -> traceback for the "contains the repository root" refusal.
Expected: one `error:` line.
Cause: repo2graph/cli_build.py:600 catches only RuntimeError; fetch.parse_ref and validate_outdir raise ValueError.
Fix: catch ValueError there too.

## 6. P2 - a model that cannot load is a traceback
Repro (fake `sentence_transformers` in S/fake, `FAKE_LOADFAIL=1`): `repo2graph embed -o idx` and `query ... --vectors` print a full traceback for `OSError` (what HF raises when offline or the model name is misspelled). An encode error during `embed` (RuntimeError, width or count mismatch) is also a traceback.
Cause: embed.py:461-475 wraps only ImportError; cli_query.py `_resolve_vectors`/`cmd_embed` catch RuntimeError/ValueError only. The pending OSError handler in cli.main (climcp #3) would cover the load case only.
Fix: turn any load/encode failure into RuntimeError in embed.py (as `default_reranker` already does) and catch it around build_vectors.

## 7. P2 - `build --watch` exits on the first failed rebuild
Repro (S/watch.sh): while watching, save `.repo2graph.toml` with an unclosed array and touch a source file -> watcher exits rc 1. Same when the root is briefly moved.
Expected: print the error, keep watching, rebuild on the next change.
Cause: cli_build.py:482-486 lets SystemExit/exceptions from cmd_build propagate through tasks.watch (tasks.py:125).
Fix: catch SystemExit and Exception in `rebuild`, report, continue.

## 8. P2 - shallow clones: the boundary commit counts as having changed every file
Repro: `git clone --depth 1` of any repo, `build . --git-history 100 --git-authors`.
Actual: every file records the last committer as author (1 commit), with no warning (sampled=1, so the "depth-1 clone" warning does not fire). With `--cochange-min 1`, every file pair gets a CO_CHANGE edge at confidence 1.0. Deeper shallow clones add +1 per boundary commit.
Expected: `git log` facts: no authorship or co-change for a graft commit; the depth-1 warning.
Cause: cochange.py:88-97 does not exclude grafted commits (listed in `.git/shallow`).
Fix: skip those hashes (and do not count them as sampled).

## 9. P2 - human/overview.md puts raw file names into Markdown
Repro: build flask, render `human/overview.md`: `| src/flask/__init__.py |` shows as `src/flask/<strong>init</strong>.py` (verified with markdown-it CommonMark). A `|` in a name splits the row.
Expected: the file name as written.
Cause: export.py:889, 907 (every table and list row that takes a path).
Fix: one helper that wraps paths in a code span and escapes `|`.

## 10. P2 - OLLAMA_HOST credentials printed to stderr
Repro: `_ollama_base("http://bob:<pw>@10.0.0.5:11434")` warns with the password in full (`OLLAMA_HOST={value!r}`). Userinfo does not work with urllib anyway (request fails "Name or service not known").
Expected: refuse userinfo without echoing it, as `export.endpoint` does for neo4j.
Cause: answer.py:272, 284.

## Covered
- git-history: root, subdir, rename, merge, detached HEAD, linked worktree, submodule (superproject and inside), depth-1 and depth-3 clones, no commits, non-UTF8 author, incremental after commit; compared with `git log`. Only 1 and 8 differ. Pre-rename history is not followed (not claimed by docs).
- watch: add, 15-edit burst, delete, git checkout both ways, config edit, held build lock (waits), root moved; SIGINT at 5 points of a build left a queryable index and no leftovers. Only 7.
- Formats: graphml (read with networkx: node ids and edge multiset equal nodes/edges), cypher (statement counts equal) on flask, gin, zod, ripgrep and a hostile-name repo; graph.html of the hostile repo passes `node --check`, `</script>`/`<!--` escaped; sqlite vs memory packs equal. jsonl/html/graphml/cypher decode as UTF-8 with a non-UTF8 author.
- SCIP: official scip.proto compiled; 12,341 occurrences across 1,500 random indexes decoded identically; 100,000 mutated inputs gave only ScipError or success; 100,000 random symbol strings no exception. There is no SCIP export.
- github with a local server: token not in stdout, stderr or any artifact; auth header delivered; symlinks to /etc not read; hostile specs and refs refused; 401/404/missing ref messages clean.
- Vectors (fake model): top-20 equals brute-force cosine on 1,200 results each for float32, int8, --dim, compact view; stored vectors equal fresh ones; vectors from another build refused; NaN/short/raising reranker falls back with an event.
- Retrieval: 600 rag packs, 5,231 citations checked against source (4,832 exact, 245 outlines, 68 header-only, 73 marked long-line fragments, 13 redacted; 0 wrong ranges); 0 over char or token budget; 0 nondeterminism in-process, and 24 queries identical across hash seeds and both stores. `query --budget` overshoot only for the single top match, as documented.
- SSE: tokenless non-loopback refused (0.0.0.0, "", ::, LAN); bad Host 421, bad Origin 403; bearer auth; token not logged; 4 sessions x 40 concurrent calls matched the sequential answers; a cancelled call left the session usable; busy port and unresolvable host exit 3.

## Not covered / below the bar
- Real LLM providers, real HF models, real Neo4j, real GitHub; HTTPS. Shallow `github --depth` (dumb HTTP cannot serve it). Windows/macOS. IPv6 loopback (cannot bind in this sandbox). usearch ANN.
- Not verified: Neo4j pre-parses `\uXXXX`, so a source string holding a literal `\u0022` might need a check against a real server.
- Seen, not reported: a rejected SSE Host/Origin logs an SDK traceback (request is still refused); Ctrl-C while the parse pool starts prints forkserver child tracebacks; `--keep-clone` without `--ref` reuses the old checkout (commit is reported); the stale-vectors error on `query --vectors` omits the reason `--verify-rag` gives.
- Plain `build` of the Laravel framework clone took 833 s wall under load 17-23 with 3 test files hitting the parse timeout and over 500k edges. Not analysed or re-timed on an idle machine.
