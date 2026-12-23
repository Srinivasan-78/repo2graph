# extdocs review (/home/user/wt/main @ 534a00e)

No repo file edited. S=SCRATCH/extdocs. Action repros run each `run:` step of action.yml with its env (S/runaction.py); extension repros load the compiled out/extension.js with a mock `vscode` (S/h.js) against the real repo2graph-mcp (copy built in S/wt/editors/vscode).

## 1. P1 - Action: inputs at their default value are not passed, so the CLI default or the repo config file wins
Repro: `python3 S/a4.py` (venv python).
- `max-chunks: 1` with `limit-policy` default, or written as `limit-policy: fail`: exit 0, truncated index, manifest incomplete=true. Expected (action.yml:147, docs/cli.md input table: default `fail`): the step fails.
- repo `.repo2graph.toml` `secret-policy="off"` + input `secret-policy: redact-match`: a fake key is stored unredacted (and is uploaded by the artifact step). Expected: the explicit input beats the file (docs/cli.md precedence).
- config `max-call-candidates=1` + input `5`: manifest says 1. Same omission for `parse-policy: best-effort`.
- Reverse side: `--git-history "$R2G_HISTORY"` is always passed (default 0), so config `git-history=500` gives no CO_CHANGE edges, although docs/cli.md says config applies "in CI".
Cause: action.yml:264, 267, 270, 285 (omit when equal to the Action default; CLI `--limit-policy` defaults to warn), action.yml:255.
Fix: always pass a non-empty limit-policy, parse-policy, secret-policy, max-call-candidates (or make their input defaults blank and pass whenever set, keeping `fail` explicit for limit-policy); make git-history default blank and pass only when set.

## 2. P2 - Action: `incremental: true` with `repo:` fails the build
Repro: `python3 S/a3.py` -> exit 2, `repo2graph: error: unrecognized arguments: --incremental`.
Expected: a build (flag ignored with a notice), or an input error saying the two do not combine; neither input description says so.
Cause: action.yml:260-262 appends it to `github` too (docs/cli.md says `github` does not take it).
Fix: add it only in the `build` branch; `::notice::` otherwise.

## 3. P2 - VS Code: view and commands act on a different folder, or silently do nothing
Repro: `node S/s1.js` steps 2-4. Two folders A, B; view shows "No index at B/.r2g"; focus a webview/settings tab (no active editor) and press **Build index**: it runs `build A -o A/.r2g`. With focus on the Output channel (non-file editor) the button does nothing, no message.
Expected: build/rebuild/status act on the folder the view is showing.
Cause: editors/vscode/src/extension.ts:271-278 `activeSession()` (active editor, else workspaceFolders[0]), used by build (453-454) and indexStatus.
Fix: remember the session of the last rendered state (including noIndex) and prefer it; fall back to file-scheme editors only; say something when no session resolves.

## 4. P2 - VS Code: unsaved edits map the cursor to the wrong symbol with no warning
Repro: `node S/s2.js`: with lines inserted at the top and not saved, buffer line 5 (inside `helper`) shows `main`, no note at all. After saving, the same wrong symbol is shown but with the stale note.
Expected: a note that line numbers may not match (README "Limits" promises the stale note says when), or a mapped line.
Cause: extension.ts:203 sends `selection.active.line + 1` and never checks `document.isDirty`; the server compares disk only.
Fix: when `isDirty`, add a note to the rendered model (same style as the stale note).

## 5. P2 - VS Code: removing a workspace folder leaves its repo2graph-mcp running
Repro: `node S/s1.js` step 6: folder A removed, 1 server still alive, 0 `onDidChangeWorkspaceFolders` listeners.
Cause: extension.ts:527-535 only subscribes to configuration changes; `sessions` is cleared only by reset/dispose.
Fix: on workspace folder change dispose sessions of removed folders, drop `current` if it belonged to one, re-render.

## 6. P2 - VS Code: Index Status hides an incomplete index and hides why it failed
Repro: `node S/s2.js`: build with `--max-nodes 3 --limit-policy truncate` -> notification "repo2graph index is current: built 1s ago, ..." while the CLI prints `[CURRENT] [INCOMPLETE]`. Truncate agent/nodes.jsonl -> "index-status failed: exit code 1".
Cause: core/status.ts:57-83 ignores `index.incomplete`/`limits_hit` (and `intact`); extension.ts:434-436 reads only stderr, though the JSON report for a damaged index is on stdout with exit 1.
Fix: parse stdout whenever it is JSON; headline and warning level say incomplete/damaged.

## 7. P2 - USES_FIXTURE edges are missing from the edge-type registries (slightly outside this slice; found through the extension's "Uses fixtures" section)
Repro: tests/test_a.py with a fixture `db` and `test_a(db)`; `repo2graph build . --framework-edges`; edges.jsonl has USES_FIXTURE and `explain edge` shows it, but manifest.json `edge_types` omits it; MCP `repo_path_between edge_types=["USES_FIXTURE"]` notes "matched none of [...]" and returns a DEFINES detour; `repo_neighbours` on `test_a` lists only DEFINES, so the extension's "Uses fixtures"/"Used by tests" sections never appear.
Cause: repo2graph/viz.py:111 FRAMEWORK_EDGE_TYPES lacks it (hence manifest and generated.ts); mcp/common.py:85 PATH_EDGE_TYPES; query.py:260-265 edge dirs; `rag --edge-type` help omits it (cli.py:205 list has it).
Fix: one registry including USES_FIXTURE, used by manifest, MCP neighbours/path, help and generated.ts; decide explicitly whether default retrieval follows it.

## 8. P2 - npm/README.md says the launcher has no version pin; it pins
Repro: with a fake `uvx` on PATH, `node npm/bin/repo2graph-mcp.js x` passes `--from repo2graph[mcp]==5.3.0`.
Cause: npm/bin/repo2graph-mcp.js:22 vs npm/README.md:71-75, 80-82 (and the unpinned command forms in "Resolution order"). CHANGELOG [Unreleased] says it is pinned.
Fix: rewrite those paragraphs.

## Covered
- Extension: all 9 src modules + package.json/README read; `npm ci`, compile, 35/35 tests pass (Node 22); 8 settings declared = 8 read; 8 contributed commands = 8 handlers; 5 mock harness scripts (spaces/unicode, symlinked folder, two folders, rebuild, stale, paging after rebuild, killed server, deleted index, missing binary, incomplete/damaged index, released 5.3.0 server from PyPI works); win32 path helpers called directly; untrusted workspaces are declared unsupported and the executable settings are machine-scoped.
- npm wrapper: argv with spaces/metacharacters/empty/unicode passed verbatim, exit code and signal propagated, no-Python message.
- action.yml: 38 inputs' defaults match docs/cli.md; build/summary/rag steps run for 8 input sets (newline and `$(...)` in include/query: no execution); commit-branch push run against a local bare repo for 7 branch/force combinations (protected main never overwritten).
- Docs: 47 md files, 293 internal links/anchors, 0 broken; ~35 README/cli.md commands run; python-api.md blocks run (GitHub fetch stubbed; reranker needs the rag extra); `repo2graph` command lines in fenced blocks parse; mcp.md server flags and startup errors spot-checked.
## Not covered
- Real VS Code host, Windows/macOS execution (win32 .cmd spawn paths untested), Docker (Dockerfile read only, no findings), `actions/upload-artifact` and PR-summary steps.
- Not run (network/publish/model): `github`, `rag <owner/repo>`, `rag --answer`, `embed`/`--vectors`/`--rerank`, `--neo4j-uri`, `--watch`, `--scip`, `claude mcp add`, `codex mcp get`, docker commands, `generate_examples.py`, `gh workflow run`, curl of the graph branch.
- Example pages' statistics not re-measured; architecture.md and comparison.md only skimmed for claims; mcp.md tool behaviour left to the climcp sweep.
