# CLI / MCP contract sweep (/home/user/wt/main @ 534a00e, mcp SDK 2.4.1)

No repo file edited. All paths below are relative to /home/user/wt/main unless absolute. Setup: `. /home/user/wt/main/.venv/bin/activate`; scratch dir S=SCRATCH/climcp.

## 1. P1 - repo_read destroys its own `[cite: path:start-end]` header for files with secret-like names
Repro: a file `app/password.py` (also `token.go`, `auth_token.py`, `compass.py`, `passthrough.ts`, `OAuthToken.java`, `apikey.py`) with a function at line 120. Build, then MCP `repo_read {path:"app/password.py", start_line:120, end_line:124}`.
Actual: `### [cite: app/password.py:[REDACTED:CREDENTIAL_UNQUOTED]`
Expected: `### [cite: app/password.py:120-124]`
Affects any range with 4+ digits/dash characters after the colon (10-20 and up; 1-3 is spared). Seen live in zod (`packages/bench/compile-passthrough.ts`, 3 of 175 sampled reads). The truncation path (`_shrink_last_cite`, `_READ_CITE_RE`) also no longer matches such a header.
Cause: repo2graph/mcp/retrieval.py:1211-1213 runs `redact_content` over the assembled reply, headers included; the unquoted-credential rule reads `password.py:120-124]` as `key: value`.
Fix: redact each body before adding its header (redact `body` inside the join at 1203-1206). Add a test over secret-like file names.

## 2. P1 - MCP server is unusable on an index lacking nodes/edges (e.g. `--formats overview`): traceback / "Internal server error"
Repro: `repo2graph build repo -o repo/.r2g --formats overview; repo2graph-mcp repo` then `repo_search {query:"a"}`.
Actual: server dies at startup printing a Python traceback (`FileNotFoundError: .../agent/nodes.jsonl`), also with `--no-auto-build`; when startup survives (deleted nodes.jsonl/edges.jsonl under a repo-backed server) every tool and resource call returns JSON-RPC "Internal server error".
Expected (what the CLI prints): `index at repo/.r2g has no nodes.jsonl: rebuild with ... --formats jsonl`, as an isError reply.
Also the same for nodes.jsonl being a directory or holding a non-object line (`5`).
Cause: repo2graph/mcp/common.py:546 `_has_index` checks only chunks.jsonl; common.py:565 lets `Index()` raise FileNotFoundError/TypeError; server.py:213 catches only SystemExit/ValueError; server.py:453-456 only ValueError.
Fix: in `open_index`, apply the CLI's `_require_graph_index` and convert OSError/KeyError/TypeError from load into ValueError with the rebuild command.

## 3. P1 - unreadable or over-long paths give a raw traceback in every read command
Repro: `repo2graph stats /proc/1/root` (PermissionError); `repo2graph query "$(python3 -c 'print("x"*300)')" q` (OSError ENAMETOOLONG).
Affects stats, query, rag, embed, map, diff, doctor, bug-report, explain *, explain-path, build.
Expected: one line naming the path and the problem, exit 1.
Cause: `Path.exists()`/`is_file()` raise on these errnos (repo2graph/cli_common.py:385-389, 399; cli_query.py:317-318; cli.py:230) and `main()` (cli.py:1150-1164) has no OSError handler.
Fix: in `cli.main`, catch OSError -> `repo2graph: error: <strerror>: <path>`, exit 1 (re-raise under --debug).

## 4. P2 - paged repo_neighbours labels a neighbour differently from the unpaged answer and can hide a sure call behind a 0.33 guess
Repro (flask index): `repo_neighbours {node_id:"sym:src/flask/json/tag.py::TaggedJSONSerializer.loads"}` vs the same with `cursor:""`.
Actual: unpaged `CALLS out: loads (src/flask/json/__init__.py:77) at tag.py:327`; paged `CALLS in: loads ... AMBIGUOUS 0.333 of 5 candidates`, and no CALLS out row for it.
Expected: same edge per neighbour; docs/mcp.md says "surest links first" and pages "together list every neighbour".
Frequency: 27 of ~300 paged walks on flask/zod/gin had at least one differing label (also DEFINES shown instead of CALLS).
Cause: repo2graph/mcp/retrieval.py:658-667 uses `expand` (first edge in adjacency order); the unpaged path picks the best edge (retrieval.py:537-550, 563).
Fix: apply the same `best[dst]` relabelling to the paged walk (share the helper).

## 5. P2 - unpaged repo_neighbours silently drops one direction of a mutual call
Repro: `def is_even(n): return is_odd(n-1)` / `def is_odd(n): return is_even(n-1)`; `repo_neighbours {node_id:"is_even"}`.
Actual: only `CALLS in: is_odd`; counts `{"CALLS in":1,"DEFINES in":1}`, truncated false. So "what does is_even call" answers "nothing".
Expected: also `CALLS out: is_odd`.
Mutual CALLS pairs: flask 4, gin 17, zod 34.
Cause: retrieval.py:533-550 keeps one row per neighbour id (the paged walk likewise, via `expand`'s `seen`).
Fix: key rows by (neighbour, direction) for CALLS.

## 6. P2 - MCP calls a damaged or interrupted index "foreign" and tells the user to disable the check
Repro: corrupt or delete `agent/manifest.json`, then `repo2graph-mcp repo -o idx` and call any tool.
Actual: `Refusing to serve foreign index ... not built on this machine ... or pass --allow-foreign-index.`
Expected: "index is corrupt / build was interrupted; rebuild" (the CLI says this).
Cause: repo2graph/integrity.py:823-847 returns True for a missing/unreadable manifest; mcp/common.py:593-598 words every True as foreign.
Fix: in open_index check the manifest exists and parses first, with its own message.

## 7. P2 - corrupt index files still escape as tracebacks in the CLI (the "corrupt index" message is bypassed)
Repro: `echo '[1]' > idx/agent/chunks.jsonl; repo2graph query a -o idx` -> `TypeError: list indices must be integers or slices, not str`. `echo 5 > idx/agent/nodes.jsonl` -> TypeError; `[1]` in edges.jsonl + `diff` -> AttributeError; any artifact replaced by a directory -> IsADirectoryError.
Also MCP resource `repo2graph://stats` returns a garbage stats.json as a successful application/json reply.
Cause: read_jsonl accepts non-object lines (repo2graph/query.py:521-560; store.py:91); cli_query.py:49 catches only KeyError/ValueError/FileNotFoundError; mcp/tools.py:127-130 returns unparseable text as is.
Fix: reject non-dict records in read_jsonl with ValueError, add OSError/TypeError to `_corrupt_index` handlers, raise for unparseable stats/manifest resources.

## Coverage
- Parser introspected: 21 subcommand parsers. 1,486 CLI invocations over build, query, rag, embed, map, stats, diff, explain-path, bug-report, index-status, doctor, completion, explain edge/node/retrieval with 0/negative/huge/empty/NaN/unicode/control-char/path/repeated/conflicting values (S/fuzz.py). Only traceback classes: #3 (plus RecursionError, below). Negative/NaN/non-numeric values were all rejected with exit 2.
- Corrupt-index matrix, 13 read commands: all 54 non-nodes/edges cases ran to completion (incl. per-record shape cases; tracebacks only as in #7); the nodes.jsonl/edges.jsonl file-level cases were cut by a 580 s timeout partway through edges.jsonl.
- MCP over real stdio: 838 bad-argument calls across all 9 tools plus an unknown tool: no protocol errors, no tracebacks, no invalid JSON, no absolute-path leak. 6 resource URIs incl. traversal and file://: refused correctly.
- Oracle from graph files, flask + gin + zod (175 nodes each): ~3,000 MCP calls (find_symbol by name and position, neighbours incl. counts/confidence/min_confidence/cochange, paging, blast_radius, path_between shortest length and every step, repo_read against source, repo_search budget/scope/cite bounds). Apart from #1, #4, #5 no mismatch (a few read "mismatches" were harness artefacts or the single-long-line SVG cut mid-line under the 20,000 char ceiling).
- CLI oracle: stats (json+text), map, index-status, 75 explain node, 75 explain edge, 60 query, 60 explain retrieval (chunk list equals query), 60 rag (token/char budgets, cite bounds): no mismatch. Two rag replies had truncated=true with no stderr note; not investigated.
- Docs: flag names in docs/cli.md, docs/mcp.md, README.md checked against the parser: nothing actionable.

## Not covered
- github (network), setup, demo, completion output correctness, --watch, --neo4j-uri, --scip, --answer/--provider/--hyde/--verify-answer, --vectors/--rerank with real models, sse transport, --async-build, diff --affected-tests / --base-commit correctness, line-by-line docs default tables.
- A RecursionError traceback from discovery.py:42 (`_is_index_dir` reading a nested `agent/manifest.json`) appeared when fuzzing `build /`, `rag /`, `index-status --repo /`; I could not reproduce it with a fixture of my own, so it is not reported as a finding.
