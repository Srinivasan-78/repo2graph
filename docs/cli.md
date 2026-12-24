# CLI reference

Every flag `repo2graph` takes, and what it actually counts. See the
[README](../README.md) for the five-minute version, or
[docs/architecture.md](architecture.md) for the two-minute one.

```
repo2graph demo              index a bundled example repo and answer 5 questions
repo2graph setup   [path]    index a project and connect your coding agents
repo2graph build   <repo>    parse a folder into a graph + RAG chunks
repo2graph github  <repo>    clone a GitHub project, then build
repo2graph query   <question>  fast local search over a built index
repo2graph rag     [target] <question>  pack a cited context for an LLM
repo2graph embed             add meaning-based search to an index
repo2graph map               redraw graph.html from a built index
repo2graph stats             print the index counts
repo2graph index-status      provenance, contents, exclusions and freshness
repo2graph bug-report        privacy-preserving diagnostic bundle for an issue
repo2graph doctor    [path]  diagnose environment, permissions, and index
repo2graph explain-path <path> explain file inclusion/exclusion precedence
repo2graph explain <edge|node|retrieval> explain edges, nodes, or retrieval
repo2graph completion [shell] print shell completion setup script
repo2graph version           print the version (also -v / --version)
```

Run `repo2graph` with no arguments and it prints help and exits 0. Ctrl-C stops
with exit code 130 instead of a traceback, closing a pipe early (`| head`) is not
an error, and an index that is missing, half-written or corrupt gets a sentence
naming the rebuild command that fixes it. All numeric flags reject negatives.

## `demo` — the first command to run

```bash
repo2graph demo [-o DIR] [--keep] [--full]
```

Writes a small bundled repository (an orders service: routes → auth guard →
rules → SQL store, plus a test module and a JS client) to a scratch
directory, builds a real index over it with the same code path `build` uses,
and answers the five starter questions against it. Nothing is downloaded, no
LLM is called, and no repository of your own is needed.

| Flag | Default | Meaning |
|---|---|---|
| `-o`, `--out DIR` | a temp directory | write the demo repo here and keep it |
| `--keep` | off | keep the temp repo and its index instead of deleting them |
| `--full` | off | print every answer in full, not the first cited block |

The fixture is held as source strings inside `repo2graph/demo.py`, not as
package data, so it is present under `uvx`, `pip`, Docker and a git checkout
alike. With no `-o` the repository is materialised into a temp directory and
removed on the way out; `--out` and `--keep` both leave it in place so you
can run further commands against `<dir>/.r2g`.

Each answer prints its citation table — `path:start-end`, the symbol, and
*why* the block is in the pack (`seed`, or the edge that reached it) —
followed by the head of the first cited block. The five questions themselves
are listed in [the README](../README.md#five-questions-to-start-with).

Expected output, abridged (the temp path differs):

```
1/3  Writing the bundled demo repository to /tmp/repo2graph-demo-lzycmr54
     9 files: README.md, app/__init__.py, app/auth.py, ... tests/test_orders.py, web/client.js

2/3  Building the graph (no network, no API key, no config file)
     8 files parsed -> 64 nodes, 129 edges, 43 chunks

3/3  Five questions you can copy onto your own repository

  --- 1/5  Where is authentication enforced?
      8 cited blocks, 4130 chars:
        app/auth.py:27-37            require_token                  seed
        app/routes.py:22-27          create_order                   CALLS in of require_token
        ...
```

## `setup` — connect your coding agents

```bash
repo2graph setup [path] [--client claude|cursor|vscode]
```

Indexes the project into `.r2g` and adds repo2graph to the
agents' own config files, keeping whatever else is in them:

| Client | File | Added by default |
|---|---|---|
| Claude Code | `.mcp.json` | always |
| Cursor | `.cursor/mcp.json` | when the project has a `.cursor` folder |
| VS Code | `.vscode/mcp.json` | when the project has a `.vscode` folder |

`--client` picks clients explicitly and can be repeated. Running it again changes nothing. A
config file that is a symlink, or not plain JSON, is left alone and reported (an empty one is
filled); when that leaves no agent connected, `setup` exits 1. The added entries
start the server with `uvx`, or `pipx` without it, or this Python when the `mcp` extra is installed
(`pip install "repo2graph[mcp]"`). `uvx` and `pipx` are pinned to the running version
(`repo2graph[mcp]==X.Y.Z`), so the server an agent starts is the one `setup` ran; an editable,
local-directory or git install uses this Python instead, since PyPI's copy is different code.
With none of them, `setup` stops and says what to install.

An index already in `.r2g` is checked for freshness: one `setup` built is rebuilt when stale,
and one you built by hand is left alone with the `build --incremental` command that refreshes it
(only you know the flags it was built with). A new index gets a `.gitignore` of `*`, so
`git add -A` never commits its full source text.

## `build` — make the map

```bash
repo2graph build /path/to/project -o .r2g --git-history 200
```

| Flag | Default | What it does |
| --- | --- | --- |
| `-o`, `--out` | `.r2g` | Where the map is written. |
| `--formats` | `jsonl,overview,html` | Which artifacts to write. Add `graphml` (Gephi, yEd, NetworkX) or `cypher` (Neo4j, Memgraph) to export the graph; they are the largest files, often half of the index. Building into an existing index without `jsonl` is refused (it would delete `nodes.jsonl` and `edges.jsonl`) unless `--force`. |
| `--include` | none | Glob(s) to keep, e.g. `'**/*.py'`. |
| `--exclude` | none | Glob(s) to skip, e.g. `'**/test/**'`. Patterns are globs, not gitignore rules: a trailing slash is stripped and a pattern with no `/` left matches a *file name* at any depth, so `--exclude tests/` matches only a file literally named `tests` and still indexes the directory. Spell a directory as `dir/**` (or use `--exclude-dir NAME`). |
| `--parse-policy` | `best-effort` | AST error handling policy: `best-effort` (log and continue), `warn` (emit stderr warnings), `strict` (fail build on syntax error). |
| `--parse-timeout` | `10` | CPU-time budget, in seconds, for one file's parse, so that a loaded machine drops no more files than an idle one; a parse stuck without using the CPU is stopped after 30 times the budget on the clock (at least 60 s). A file over it keeps its file node but gets no symbols, is counted as `skipped_parse_timeout` in `stats.json`, and is named in a stderr warning (`--parse-policy strict` fails the build instead). Enforced by killing the parse worker, so it holds even though tree-sitter cannot be interrupted; Linux workers also have their address space capped, and a file that exhausts it or crashes the parser is counted as `skipped_parse_crash`. `0` turns the budget off, and with it a serial build's worker: every file then parses in-process. Deliberately not a `.repo2graph.toml` key: the repository being indexed must not be able to lift it. |
| `--git-history` | `0` | Commits to read for `CO_CHANGE` arrows. Capped at 5000. Not remembered between builds: rebuilding an index that had `CO_CHANGE` edges without it (`--incremental` included) drops them, and says so on stderr. Set `git-history` in the [config file](#config-file) to make it stick. The MCP server's auto-built index reads 200 commits unless the config file says otherwise. |
| `--git-authors` | off | With `--git-history`, record on each file node who changed it in those commits: `authors: [{"name", "commits"}]`, at most five, most commits first. Display names after `.mailmap`, never email addresses. Off by default because the index is often committed or uploaded, and names are personal data. |
| `--reference-edges` | off | Also record `READS`/`WRITES` of module-level variables and class fields and `REFERENCES` to types named in annotations, for Python and JS/TS. Module- and class-level assignments become `variable`/`constant`/`field` symbols. Precision limits: docs/architecture.md, *Reference edges*. Also `reference-edges = true` in `.repo2graph.toml`. |
| `--framework-edges` | off | Also record `ROUTES_TO` from each decorator-declared HTTP route and Django `urlpatterns` entry to its handler, `INJECTS` for FastAPI `Depends`/`Security`, and `MODELS` between ORM models, for Python and JS/TS, and `USES_FIXTURE` from a pytest test or fixture to the fixtures it receives. Adds a `route` node per endpoint, named `<METHOD> <path>` with the controller's mount prefix joined on. Read from decorators (FastAPI, Flask, Starlette, Sanic, NestJS) and from Django `urlpatterns` (method `ANY`); a route registered by a call, like Express `app.get("/x", handler)`, gets no edge. Limits: docs/architecture.md, *Framework edges*. Also `framework-edges = true` in `.repo2graph.toml`. |
| `--scip` | unset | Path to a [SCIP](https://github.com/sourcegraph/scip) index (e.g. from `scip-python index` run at the repository root). For the files it covers, each call site and base class it names gets an exact `CALLS`/`INHERITS` edge (`method`/`resolution_kind` `scip`, confidence 1.0) or a `CALLS_EXTERNAL` edge; call sites it does not name, and files it does not cover, keep their name-resolved edges. `stats.json` then reports coverage (`scip_documents`, `scip_files_covered`, `scip_call_sites_resolved`, `scip_call_sites_heuristic`, `scip_calls_ambiguous`, ...). A missing, oversized (over 256 MiB) or malformed index is a warning plus a `scip_index_rejected` event on stderr and `scip_error` in `stats.json`, never a failed build. Never auto-detected: an `index.scip` shipped in a repository is ignored unless asked for. Also `scip = "index.scip"` in the config file (relative to, and confined to, the repository; `build` only — `rag <source-dir>` and the MCP auto-build never read an index). Regenerate the index when the code changes: a stale one only falls back to name resolution where a name no longer sits on the line it recorded. Details: docs/architecture.md, *Exact resolution from SCIP*. |
| `--cochange-min` | `3` | Minimum co-edits across git history required to emit a `CO_CHANGE` edge. |
| `--max-files` | `0` (all) | Stop after N files, for very large projects. Source files are kept before docs and config, each in path order. |
| `--max-bytes` | `0` (no limit) | Stop once discovered files exceed N bytes in total. Keeps a *prefix* of discovery order, so the selection is reproducible; a file that would cross the budget stops the build rather than being skipped over. |
| `--max-total-bytes` | `0` (no limit) | Alias for `--max-bytes`: stop once discovered files exceed N bytes in total. |
| `--max-edges` | `0` (no limit) | Keep at most N edges. Edges grow with how interconnected the code is, not with file count, so this is the bound that matters on a dense repository. |
| `--max-nodes` | `0` (unbounded) | Bound on graph node count before triggering the limit policy (0 = unbounded). |
| `--max-chunks` | `0` (no limit) | Keep at most N retrieval chunks; further chunks are dropped. |
| `--max-memory-mb` | `0` (no limit) | Stop or truncate when estimated memory consumption exceeds N MB. |
| `--max-build-seconds` | `0` (no limit) | Stop or truncate when wall-clock build duration exceeds N seconds. |
| `--limit-policy` | `warn` | What a reached limit does. `warn` (default) says so on stderr once per limit; `truncate` cuts quietly; `fail` aborts immediately with `GraphLimitExceeded`. With no policy given, `--max-nodes` alone fails rather than warns. All record the cut under `limits_hit` in `stats.json` and mark the index as incomplete in `manifest.json`. |
| `--jobs` | `0` (auto) | Parallel workers. Auto means one per core, up to 8. |
| `--viz-nodes` | `300` | Node cap in `graph.html`'s detail view. `0` draws an empty graph; `all` draws every node, up to the page's 12 MB limit. Above the cap the page opens on a directory summary of every node (see `map`). |
| `--no-chunks` | off | Graph only: write an empty chunk set, so `query` and `rag` find no code text. |
| `--max-call-candidates` | `5` | When a call's name matches several symbols and none can be picked by scope, it fans out to at most this many `CALLS` edges, each at confidence 1/n (n = the edges kept); further candidates get no edge. Minimum 1. Recorded as `max_call_candidates` in `manifest.json`. |
| `--max-file-mb` | `1.5` | Files larger than this are skipped (or chunked). Minimum is 0.1 MB. |
| `--include-vendor` | off | Index files inside `vendor/` directories (skipped by default). |
| `--exclude-dir` | none | Additional directory name to skip. Repeatable (e.g. `--exclude-dir generated --exclude-dir tmp`). |
| `--exclude-group` | none | Exclude a named group of paths: `generated`, `vendor`, `build`, `dependencies`, `sensitive`, or `all`. Repeatable, composable with `--exclude`. `--exclude-group help` prints what each covers and builds nothing. See **[docs/architecture.md](architecture.md#what-gets-excluded-and-by-which-layer)**. |
| `--chunk-large-files` | off | Instead of skipping, split files larger than `--max-file-mb` into parseable chunks. |
| `--incremental` | off | Reuse parse and secret-scan results for unchanged content. |
| `--watch` | off | After building, keep watching and rebuild incrementally when the tree changes. `--watch-interval` (default 1 s, raised on large trees) and `--watch-quiet` (default 1 s of stillness before rebuilding). |
| `--neo4j-uri` | unset | After building, push `graph.cypher` to this Neo4j HTTP endpoint, e.g. `http://localhost:7474` (Memgraph serves the same API). Needs `cypher` in `--formats`. Credentials come from `NEO4J_USER` (default `neo4j`) and `NEO4J_PASSWORD`, never a flag. Statements go in batches of 500; every one is a `MERGE` behind a uniqueness constraint, so pushing again is safe, and a failure says how many were applied. |
| `--neo4j-database` | `neo4j` | Database to push into. |
| `--include-secrets` | off | Explicitly opt in to indexing secret/credential files (excluded by default). |
| `--secret-policy` | `redact-match` | Inline content secret handling: `redact-match` (default, line-preserving), `exclude-file`, `warn-only`, `off`. |
| `--secret-keyword` | none | Custom substring keyword for secret file matching (repeatable). |
| `--secret-dir` | none | Custom directory name for secret directory matching (repeatable). |
| `--allow-symlink-out` | off | Allow `-o` to point through a symbolic link. Off by default to prevent accidental writes outside the repo tree. |
| `--force` | off | Allow replacing an existing directory that was not created by repo2graph, or an index built from a different source tree. The directory is replaced whole: every file in it is deleted, not only repo2graph's. Without this flag, build refuses to write into any non-empty directory that does not contain a recognised index, and refuses `-o` pointing at another project's index (its recorded source root still exists and is not this one). Your home directory, a parent of it, and a directory containing a `.git` are refused too. A `.git` directory, or anything inside one (a linked worktree's `.git/worktrees/<name>` too), is refused even with `--force`. |
| `--lock-timeout` | `60` | Seconds to wait for the per-output-directory build lock before failing. Increase this when several CI jobs share the same network-mounted output path. A lock file that cannot be created at all fails immediately instead of waiting out the timeout — a read-only mount, a full disk or a missing parent directory does not clear by itself. The exception is Windows, where a permission error is also what a transient sharing violation raises while OneDrive, an antivirus scanner or the search indexer holds a new index's files open; there it keeps retrying for the full timeout and reports the permission error only once that is spent. |
| `--debug` | off | Enable debug mode: re-raise unexpected internal errors instead of swallowing them (also controlled via `REPO2GRAPH_DEBUG=1`). |

`build` prints its JSON report on stdout (the Action and scripts parse it); people get a one-line
summary on stderr when it is a terminal. An empty result is a warning, not silence. The first
build into a directory inside a git work tree that `.gitignore` does not cover says so once:
`.r2g/.gitignore` keeps only machine-local files out, so `git add -A` would commit the rest.
Add `/.r2g/` to `.gitignore` unless you mean to commit the index. A file git lists under a
`build/` directory is still skipped as build output, with a note naming how many.

**Examples:**
```bash
# Include vendor directories and parse huge files in chunks (useful for monorepos)
repo2graph build /path/to/project --include-vendor --chunk-large-files

# Skip 'generated' and 'tmp' directories, and adjust file limit to 5 MB
repo2graph build /path/to/project --exclude-dir generated --exclude-dir tmp --max-file-mb 5.0
```

Artifacts are staged in a sibling temp directory and atomically swapped into
`--out` on success, so a crash or a full disk never leaves a half-written index
behind. The previous build is restored on failure. Files written by subsequent
commands (`embed`, `github`) are preserved across rebuilds.

### Large repositories and memory

The whole graph is held in memory while it is built and exported, and the
GraphML and Cypher writers each hold their own rendering of it. On a repository
with hundreds of thousands of symbols that reaches gigabytes. If an agent or
`rag` is the only consumer, skip the two export formats:

```bash
repo2graph build . --formats jsonl,overview,html
```

`--max-memory-mb` and `--max-build-seconds` stop a build that grows past a
ceiling, and `--max-files`, `--max-nodes` and `--max-edges` cap its size; with the
default `--limit-policy warn`, every cut is recorded in `stats.json`.

### `--incremental`

Every build writes `agent/parse.cache.json`: each file's sha256 alongside the
symbols and imports parsed out of it. With `--incremental`, the next build into
the same `--out` re-reads every file but only *re-parses* the ones whose hash or
language changed. An incremental build with nothing changed, including the first one after a
full build with the same flags, keeps the index as it is and reports `"unchanged": true`.
Some builds are always redone, because their result can differ with nothing changed: those with
`--git-history`, `--max-build-seconds`, `--max-memory-mb`, `--include-secrets`,
`--parse-policy warn`, or a secret policy other than redacting or excluding.

The result is byte-for-byte identical to a full rebuild, and that is a property
of the design rather than a hope. A file's symbol table depends on its own bytes
and its language and nothing else, so reusing one is exact. Everything that is
*not* per-file — the repo-global name index, `CALLS` confidences, `INHERITS`
edges, entrypoint flags and reach counts — is recomputed from the complete symbol
set on every build, incremental or not. Nothing is spliced, so nothing goes
stale. `tests/test_incremental.py` asserts the byte equality directly across an
added file, a modified file, a deleted file and a no-op.

The build report gains an `incremental` block when the flag is on:

```json
{ "incremental": { "cached": 812, "reparsed": 3 } }
```

Every build report also carries a `performance` block, for tracking build cost
over time. It lives in the report rather than `stats.json`, which stays
byte-identical between a full and an incremental build:

```json
{ "performance": { "build_seconds": 1.09, "write_seconds": 4.55, "peak_rss_mb": 170.0,
                   "source_bytes": 7316338, "output_bytes": 40010607, "chunk_text_ratio": 1.43 } }
```

`peak_rss_mb` covers the parse workers too and is `null` on Windows.
`chunk_text_ratio` is chunk text over source size: chunk overlap and part
headers repeat some lines, and on this repository that costs 43%.

**When a full rebuild is still required.** The cache is keyed on file content, so
it cannot see every change in how content is *interpreted*. Rerun without the flag
after upgrading repo2graph, or if you ever suspect the cache. Doing so costs only time —
a full build overwrites the cache and puts you back on a known-good footing.
A cache written by a different cache format, by other grammar versions or under
other parse options is ignored automatically, as is one that is missing,
unreadable, corrupt or from another machine; each of those degrades to a
full build rather than to a wrong one.

### `--watch`

`repo2graph build . --watch` builds once, then polls the tree and rebuilds with
`--incremental` whenever it changes, printing each build's report as it goes.
A change starts a quiet period that every further change restarts, so a save,
a `git checkout` or a formatter run touching fifty files is one rebuild. Polling
lists the tree the way discovery does (the output directory, `.git`,
`node_modules` and the other skipped directories left out, dotfiles and `~`
backups ignored) and compares sizes and modification times: standard library
only, a stat per file. Trees over 50,000 files are polled less often, one second
per 50,000 files. Ctrl-C stops it; a rebuild that is interrupted leaves the
previous index in place and no lock behind, because it runs under the same build
lock and atomic swap as any build.

### Config file

Options a project always builds with can live in the repository instead of on
every command line, in CI and for the MCP server alike:

```toml
# pyproject.toml
[tool.repo2graph]
git-history = 500
viz-nodes = 600
exclude = ["vendor/**", "**/generated/**"]
secret-keywords = ["corp-token", "internal-key"]
secret-dirs = ["deploy/secrets"]
```

The same keys can go at the top level of a `.repo2graph.toml` in the repository
root. Precedence, most specific first:

1. a flag on the command line;
2. `[tool.repo2graph]` in the repo's `pyproject.toml`;
3. `.repo2graph.toml` in the repo root;
4. the built-in defaults above.

Keys are spelled like the flags they stand in for: `include`, `exclude`,
`exclude-dir`, `secret-keywords` and `secret-dirs` take lists of strings;
`git-history` and `max-call-candidates` integers; `viz-nodes` an integer or
`"all"`; `max-file-mb` a number; `secret-policy` one of the `--secret-policy`
choices; `chunk-large-files`, `include-vendor`, `git-authors`, `reference-edges` and
`framework-edges` `true`/`false`;
`scip` a path relative to the repository root that must stay inside it (read by `build` only). A list given
on the command line replaces the file's list rather than adding to it, and a
flag typed at its default value (`--git-history 0`) still beats the file. An
unknown key or a mistyped value stops the build with an error naming the file
and the key.

Cross-flag checks run against the merged settings, not against the command
line alone, so either half of a pair can come from the file: `git-authors`
needs a non-zero `git-history`, and a `git-history` the file supplies
satisfies `--git-authors` typed on the command line. `git-authors = true` with
no history from either source is an error rather than a build that records no
authors.

`build`, the auto-build `rag <source-dir>` runs, and the MCP server's auto-build
all read it; `explain-path` does too, and names the file when one of its rules
decided a path (`Path matches exclude glob 'gen/**' from pyproject.toml
[tool.repo2graph] exclude`). `github` does not read the cloned repository's
file. Reading TOML uses the stdlib `tomllib`, so no extra dependency is involved. With
no config file, nothing changes. Embedding options (`--embed-backend`, `--embed-model`) are
per-invocation retrieval choices for `embed`/`query`/`rag` rather than repository build
configuration, as dense embedding is an optional post-build step requiring specific
environment extras (`rag` or `rag-static`).

## `github` — map a project you do not have locally

```bash
repo2graph github psf/requests -o out/requests --git-history 200
```

Downloads to a temp directory, builds the map, tidies up, and writes an extra
`agent/index.json` recording exactly which project and which commit it read. `gh`
is an alias, and full web URLs work. Takes every `build` flag except `--scip`,
`--incremental`, `--watch*` and `--neo4j-*` (each fetch is a fresh checkout), plus:

| Flag | Default | What it does |
| --- | --- | --- |
| `--ref` | default branch | Branch or tag to read. |
| `--depth` | `0` (full) | Shallow-clone depth. |
| `--keep-clone` | temp dir | Clone here and keep it instead. |
| `--token` | `$GH_TOKEN` / `$GITHUB_TOKEN` | Token for a private project. |

## `query` — fast local search

```bash
repo2graph query "how does routing match a path" -o .r2g -k 8 --hops 1
repo2graph query "auth middleware" -o .r2g --format json | jq '.[].path'
```

Finds the best matching pieces, then follows the arrows one step out so the
functions around each answer come along too.

| Flag | Default | What it does |
| --- | --- | --- |
| `-o`, `--out` | `.r2g` | Index folder to read. |
| `--index` | unset | Search this index; repeat it to search several repositories at once (replaces `-o`). Results are merged by rank, held to one budget, and each names its repository: `billing:invoice.py`, `[cite: billing:invoice.py:1-2]`. A missing index is skipped with a warning. Not with `--vectors`. |
| `-k` | `8` | Pieces the text search starts with. At the default, spare budget adds more; any other value is exact. |
| `--hops` | `1` | Steps to walk along the arrows. |
| `--budget` | `24000` | Character budget for the **chunk text only**. `0` means no budget. The top match is always returned, even when it alone is larger; it then carries `"over_budget": true` in `--format json` and a note goes to stderr. With several `--index`, the merged set holds the budget strictly instead: a repository's best match that does not fit is left out, and a note on stderr names the repository. |
| `--retrieve-budget-chars` | — | Alias of `--budget` whose name says what it caps: retrieved chunk text, in characters. |
| `--min-conf`, `--min-confidence` | off | Drop `CALLS` arrows below this confidence. |
| `--format` | `text` | `text` or `json`. `--json` is the old spelling of `--format json`. |
| `--include-secrets` | off | Include secret-looking files (`.env`, keys, credentials) in the results. Off by default **even if the index was built with `--include-secrets`** — see [Secrets at query time](#secrets-at-query-time). |
| `--exclude-secrets` | — | Deprecated no-op kept for old scripts; exclusion is the default. |
| `--neighbours`, `--neighbors` | `full` | **Retired no-op.** Measured worse than the default on 40 held-out lexical and 40 held-out structural questions; still parses so existing commands do not break, and emits a `retired_flag_ignored` warning when set. See [benchmarks/real/README.md](../benchmarks/real/README.md). |
| `--conditional-expansion` | off | **Retired no-op.** Measured worse than the default on 40 held-out lexical and 40 held-out structural questions; still parses so existing commands do not break, and emits a `retired_flag_ignored` warning when set. See [benchmarks/real/README.md](../benchmarks/real/README.md). |
| `--vectors` / `--no-vectors` | off | `--vectors` fuses the index's dense vectors into the ranking (an error if they are missing or the model does not match); `--no-vectors` forces word matching only. Same meaning as on `rag`. |
| `--embed-model` | the `embed` default | Model used to embed the query for `--vectors`; must match the index. |
| `--embed-backend` | the index's backend | Which embedder embeds your question for `--vectors`. Left out, the one the index was embedded with; given, it must match it. `static` is a model2vec table — no transformer forward pass, no torch — and needs the `rag-static` extra. The recorded model id is prefixed per backend, so an index embedded with one backend is refused by the other rather than silently fused. |
| `--rerank` / `--rerank-model` | off / `cross-encoder/ms-marco-MiniLM-L-6-v2` | Re-order the top 50 candidates with a local cross-encoder before they are picked. Same meaning as on `rag`. |
| `--store` | automatic | How the index is read. By default `query` and `rag` use `<index>/graph.sqlite` when it is current, reading only what the question needs, and otherwise load the whole index. `build` and `github` save that cache for larger indexes (not in CI). `sqlite` always uses it, building it on first use; `memory` never does. All three give byte-identical output. The database is a local cache: never published with the index, rebuilt when the artifacts change, and safe to delete. |

## `rag` — pack cited context for an LLM

```bash
repo2graph rag "how does the context pack stay inside its budget" -o .r2g
```

Picks the best matching pieces, follows the arrows out to their neighbours, and
stamps every block with an exact citation header:

```
### [cite: repo2graph/cli_common.py:289-296] `parse_formats` (CALLS out of cmd_build)
def parse_formats(spec: str) -> set[str]:
...
```

Budget left over goes to further matches, then to the repo map.

The `(CALLS out of cmd_build)` part is the *reason* the block is in the pack:
either `seed` (the search found it) or the arrow that dragged it in.

The first argument is optional. Give it an index folder, a source folder to index
on the spot, or a GitHub project, and it works out which you meant:

```bash
repo2graph rag . "where does the CLI parse arguments"       # index this folder first
repo2graph rag psf/requests "how are redirects followed"    # download, index, ask
```

| Flag | Default | What it does |
| --- | --- | --- |
| `-o`, `--out` | `.r2g`; `<target>/.r2g` for a source-folder target | Index folder to read, or to write when a target has to be indexed first. A source-folder target reuses its index while it is current; when stale, one `rag` built is rebuilt and one built by hand is used with a warning naming the refresh command. An `-o` holding another repository's index is refused. With no target, `rag` (and `query`) still warns on stderr when the index is stale, since its line numbers may have moved. |
| `--index` | unset | Search this index; repeat it to search several repositories at once (replaces `-o`). Results are merged by rank, held to one budget, and each names its repository: `billing:invoice.py`, `[cite: billing:invoice.py:1-2]`. A missing index is skipped with a warning. Not with `--vectors`. |
| `-k` | `8` | Pieces the text search starts with. |
| `--hops` | `1` | Steps to walk along the arrows. |
| `--budget` | `24000` | Character budget for the **whole** pack. `0` means no budget. |
| `--budget-tokens` | unset | Token budget for the **whole** pack. When given it replaces `--budget` as the unit. |
| `--tokenizer` | `heuristic` | How `--budget-tokens` counts: `heuristic` (4 characters per token), `conservative` (3 per token, over-counts most text) or `tiktoken[:ENCODING]` (exact for that BPE encoding, default `o200k_base`; needs `pip install tiktoken`, which downloads the encoding on first use). The pack's `token_count_method` names the one used. |
| `--token-margin` | `0`, or `0.25` with `--answer` and the heuristic counter | Fill the pack to `--budget-tokens / (1 + FRACTION)`, headroom for a counter that under-counts a model's real tokenizer. Reported as `token_safety_margin`. |
| `--context-budget-chars` | — | Alias of `--budget`: rendered context, in characters. |
| `--context-budget-tokens` | — | Alias of `--budget-tokens`: rendered context, in estimated tokens. |
| `--min-conf`, `--min-confidence` | `1.0` | Drop `CALLS` arrows the parser was less than this sure about. |
| `--vectors` / `--no-vectors` | off | `--vectors` adds meaning-based search on top of the word matching. An error if the index has no vectors, the `rag` extra is missing, or the model does not match. Off unless you ask: turning it on loads a model and downloads ~90 MB the first time. An index that happens to carry vectors is not permission to go and fetch one. |
| `--embed-model` | the `embed` default | Which sentence-transformers model embeds your question for `--vectors`. Must match the one the index was built with. Not `--model`. |
| `--embed-backend` | the index's backend | Which embedder embeds your question for `--vectors`. Left out, the one the index was embedded with; given, it must match it. `static` is a model2vec table — no transformer forward pass, no torch — and needs the `rag-static` extra. The recorded model id is prefixed per backend, so an index embedded with one backend is refused by the other rather than silently fused. |
| `--rerank` | off | Re-order the top 50 candidates with a cross-encoder that reads your question and each chunk together, before the budget is spent; it breaks the near-ties word matching leaves. Runs locally and needs the `rag` extra (the model, ~90 MB, downloads on first use). If it cannot load or fails, you get the answer you would have got without it, plus one `rag_rerank_disabled` line on stderr saying why. |
| `--rerank-model` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | Which sentence-transformers CrossEncoder `--rerank` uses. Append `@<commit>` to pin the revision. |
| `--store` | automatic | How the index is read. By default `query` and `rag` use `<index>/graph.sqlite` when it is current, reading only what the question needs, and otherwise load the whole index. `build` and `github` save that cache for larger indexes (not in CI). `sqlite` always uses it, building it on first use; `memory` never does. All three give byte-identical output. The database is a local cache: never published with the index, rebuilt when the artifacts change, and safe to delete. |
| `--no-expand` | off | Text search only, no arrow walking. |
| `--expansion` | `rag-default` | Which arrows to walk. `navigation`: calls and imports, both ways. `impact-analysis`: callers, importers, subclasses and co-changed files (co-change links files, so use `--hops 2` or more from a function). `strict`: only edges the resolver was certain of, never git history. `rag-default` is the behaviour with no flag. |
| `--edge-type` | preset's | Walk only this edge type: `CALLS`, `CALLS_EXTERNAL`, `CONTAINS`, `DEFINES`, `IMPORTS`, `INHERITS`, `CO_CHANGE`, `TESTS`, or, on an index built with them, `READS`, `WRITES`, `REFERENCES`, `ROUTES_TO`, `INJECTS`, `MODELS`, `USES_FIXTURE`. Repeatable; overrides the preset's types. Each neighbour's `why` says which edge admitted it. |
| `--format` | `markdown` | `markdown` for the pack, `json` for the pack plus its parts. |
| `--answer` | off | Send the pack to an LLM and stream the answer. [See the warning](#answer-sends-your-code-elsewhere). |
| `--model` | provider default | Override the best-effort default model, only with `--answer`. |
| `--provider` | auto | `gemini`, `openai`, `anthropic` or `ollama`, only with `--answer`. |
| `--hyde` | off | With `--answer` and vectors, have the model write a hypothetical snippet first and use it for dense retrieval. One extra request, carrying your question only. |
| `--verify-answer` | off | With `--answer`, have the model check its answer against the retrieved code. One extra request, carrying the question, the answer and the retrieved code. |
| `--include-secrets` | off | Include secret-looking files in the pack (and, for a source-folder target, index them). See below. |
| `--exclude-secrets` | — | Deprecated no-op kept for old scripts; exclusion is the default. |
| `--neighbours`, `--neighbors` | `full` | **Retired no-op.** Measured worse than the default on 40 held-out lexical and 40 held-out structural questions; still parses so existing commands do not break, and emits a `retired_flag_ignored` warning when set. See [benchmarks/real/README.md](../benchmarks/real/README.md). |
| `--conditional-expansion` | off | **Retired no-op.** Measured worse than the default on 40 held-out lexical and 40 held-out structural questions; still parses so existing commands do not break, and emits a `retired_flag_ignored` warning when set. See [benchmarks/real/README.md](../benchmarks/real/README.md). |
| `--precision-first` | off | **Retired no-op.** Measured worse than the default on 40 held-out lexical and 40 held-out structural questions; still parses so existing commands do not break, and emits a `retired_flag_ignored` warning when set. See [benchmarks/real/README.md](../benchmarks/real/README.md). |
| `--secret-policy` | `redact-match` | Inline content secret handling: `redact-match` (default, line-preserving), `exclude-file`, `warn-only`, `off`. |
| `--secret-keyword` | none | Custom substring keyword for secret file matching (repeatable). |
| `--secret-dir` | none | Custom directory name for secret directory matching (repeatable). |

`--format json` gives you `markdown` plus `chunks`, `seeds`, `neighbors`,
`truncated`, `budget_chars`, `used_chars`, `tokens_budget`, `tokens_used`,
`budget_unit` and `query`, so a program can see what got left out (a compressed neighbour is
described under the examples below):

```bash
repo2graph rag "how does export write the manifest" -o .r2g --format json \
  | jq '{used: .used_chars, budget: .budget_chars, cut: .truncated}'
```

A neighbour that did not fit whole is **compressed** to its first
line. Its cite then names the lines it shows, not the whole symbol or file —
``### [cite: pkg/mod.py:12-12] `Foo.bar` [excerpt of 12-40] (CALLS out of run)``
— and its `chunks` record carries `excerpt_of: [12, 40]` with `start_line` /
`end_line` narrowed to match. Where the shown line cannot be mapped back to a
source line (a file's residual, or a later part of a split chunk) the range is
kept and marked `[header and first line only, of 1-648]` instead.

### Secrets at query time

`query` and `rag` leave secret-looking files — dotenv files, `.pem`/`.key`,
keystores, credential stores — out of what they return unless you pass
`--include-secrets` **on that command**. The build-time flag decides what goes
*into* the index; it does not decide what every later reader gets back, so an
index built with `build --include-secrets` still answers a plain `rag` or
`query` without them. (Previously a plain `rag` only excluded them with
`--answer`; `--exclude-secrets` is now a deprecated no-op that prints a warning.)

## `embed` — meaning-based search on top of the words

Word matching misses a piece of code that says the same thing in different words.
`embed` turns every chunk into a vector once, writes it next to the index, and
`query`/`rag` blend the two rankings from then on.

```bash
pip install "repo2graph[rag]"         # sentence-transformers + numpy
pip install "repo2graph[rag-static]"  # model2vec, no torch
pip install "repo2graph[rag-ann]"     # optional, beside either: faster search over 50,000 chunks
repo2graph embed -o .r2g          # writes agent/vectors.npy + vectors.meta.json
repo2graph rag "how is a request routed" -o .r2g --vectors
```

| Flag | Default | What it does |
| --- | --- | --- |
| `-o`, `--out` | `.r2g` | Index folder to embed. |
| `--model`, `--embed-model` | `sentence-transformers/all-MiniLM-L6-v2` | Which model to use. Two spellings for one flag; the Action uses the long one. Append `@<commit>` to pin the Hugging Face revision; the pin is part of the model id stored with the vectors, so the query side names it the same way. |
| `--embed-backend` | `sentence-transformers` | Which embedder to use. `static` is a model2vec distillation — a token → vector table plus mean pooling — needing `repo2graph[rag-static]` instead of `[rag]`: no torch, ~91 MB all in against several GB on Linux. It is a *different model* (256-dim against MiniLM's 384), not a cheaper way to run the same one, so retrieval quality must be re-measured rather than assumed; the dense result in [benchmarks/real/README.md](../benchmarks/real/README.md) is MiniLM's and does not transfer. |
| `--embed-view` | `full` | Text view to embed: `full` (entire chunk) or `compact` (header + opening 20 body lines). |
| `--quantize` | `float32` | Vector storage precision in `vectors.npy` (`float32` or `int8`). |
| `--dim` | `0` | Truncate Matryoshka vectors to this width and L2-normalize (`0` = keep model width). |
| `--batch` | `64` | Texts handed to the model per call. |
| `--force` | off | Re-embed everything instead of reusing unchanged chunks' vectors. |
| `--verify-rag` | off | Check the index's vectors, model, dimensions, and chunk coverage to verify that dense retrieval can engage. Reports failures and exits non-zero if the dense path is broken. `rag_extra_installed` is always `true`/`false`, even for an index with no vectors. |

Three things worth knowing:

- **Re-running it is cheap.** A chunk's vector is reused unless the chunk's own
  text changed, so a rebuild after editing one file re-embeds one file's chunks.
  The report says how many: `{"vectors": 412, "reused": 408, "embedded": 4, ...}`.
- **Reading the vectors needs the embedder that made them.** `vectors.npy` is
  read with the standard library alone, but `--vectors` embeds your *question*
  with the same model, so a machine that only queries a shipped index still needs
  the extra that built it: `rag` for the default backend, `rag-static` for
  `--embed-backend static`.
- **A model mismatch is refused, not papered over.** The model name and vector
  width are stored beside the vectors. `--vectors` stops with an error naming both
  sides rather than fusing two models' geometry into a plausible-looking wrong
  ranking. If you embedded with something else, say so on the query side too:
  `repo2graph rag "..." --vectors --embed-model BAAI/bge-small-en`.

## `map` and `stats`

```bash
repo2graph map -o .r2g --viz-nodes 80    # redraw graph.html with fewer dots
repo2graph stats -o .r2g                 # raw stats.json, verbatim (default)
repo2graph stats -o .r2g --format text   # human-readable quality summary
```

**When the graph is bigger than `--viz-nodes`**, `graph.html` says so in a banner
on the page itself (how many of how many nodes it draws, and by what rule), and
opens on a **Directories** view instead: every node in the graph counted in one of
at most 60 directory groups, with the `CALLS`, `IMPORTS`, `INHERITS` and other
relationships between two groups drawn as one link whose width is how many there
are. The groups are cut by carving out the biggest directory, wherever it is,
until there are 60; a name ending `/…` is the rest of a directory whose biggest
parts are shown separately. Click a group to see its size and best-connected
members, then **Show its nodes** to switch to the detail view filtered to it. The
legend filters by node type, relationship and language in either view.

The embedded data is capped at 12 MB: past that (`--viz-nodes all` on a large
repository) the detail view is halved until the page fits, and the banner says it
was cut for size. The page is still deterministic: the same graph writes the same
bytes.

`stats` prints `agent/stats.json` verbatim by default — that has always been the
default, and `--json` is just an explicit way to ask for it (same as `--format json`). Pass `--format text`
for a formatted summary of the same counts, covering:
- **Calls resolution breakdown**: `calls_scoped` (resolved within class/file/imports), `calls_unique_global`, `calls_ambiguous`, `calls_untyped_receiver` (the subset of ambiguous calls that are builtin method names on an untyped receiver), and `calls_external`.
- **Inheritance metrics**: `unresolved_bases` counting base classes that could not be mapped to an indexed class node.
- **Import resolution**: `imports_resolved` vs `imports_unresolved`.
- **Parsing health**: total files, symbols, chunks, and any `parse_errors` encountered.

## The two `--budget` flags count different things

This surprises people, so it is worth saying plainly. Both commands take
`--budget`, and each means what its own job needs:

- **`query --budget`** bounds the code itself: the sum of the `text` of the pieces
  it hands back. Headers and formatting are not charged. One exception: the top
  match is always returned, so a budget smaller than it gets that one piece,
  marked `"over_budget": true`, with a note on stderr.
- **`rag --budget`** bounds the finished markdown: the map on top, the `---`
  separator, every `### [cite: ...]` header and the blank lines between blocks all
  come out of the same budget.

So the same number gives you less code from `rag` than from `query`. That is on
purpose: `query`'s accounting is what it has always done and programs depend on
it, while `rag` has to promise an LLM that the thing it is handed fits.

The longer names say which stage and which unit each one caps:
`query --retrieve-budget-chars`, `rag --context-budget-chars` and
`rag --context-budget-tokens`. The short names keep working.

```
retrieve ──► expand ──► pack ──────────────► clamp (MCP only)
   │                     │                       │
   query --budget        rag --budget /          12k-token ceiling,
   (chunk text, chars)   --budget-tokens         re-measured after
                         (rendered markdown)     rendering
```

`rag --format json` and `Index.pack_context()` report both sides so nothing has to
be inferred from flag names:

| Field | Meaning |
|---|---|
| `source_text_chars` | Characters of chunk text selected. |
| `rendered_context_chars` | Characters actually rendered (`len(markdown)`); larger, because headers and the map count. |
| `tokens_used` | Tokens of the rendered markdown, by `token_count_method`. |
| `token_count_method` | `heuristic` (4 characters per token) unless you passed your own `count_tokens`. An estimate: dense code and CJK run higher. |
| `truncated` | A seed, a graph neighbour or a map you asked for was cut or compressed to fit. Lower-ranked filler left out does not set it. |
| `budget_exhausted` | Something was cut to fit: `truncated`, or any candidate left out (`omitted_chunk_count > 0`). |
| `omitted_chunk_count` | Candidate chunks left out entirely, filler included. With several `--index`, also what each repository left out on its own, and what a dropped chunk was showing for its repository. A candidate already shown, as a copy of packed code or inside a packed class, is not counted. |
| `budget_unit` | `tokens` when a token budget governed the pack (`budget_tokens`; 0 is unlimited), otherwise `characters`. |

## Conventions

Every command follows these, so a flag you have not used yet behaves the way the
others do:

- **`0` means unlimited** for every numeric ceiling (`--max-files`, `--max-nodes`,
  `--max-edges`, `--max-bytes`, `--max-chunks`, `--max-memory-mb`,
  `--max-build-seconds`, `--parse-timeout`, the budgets). Three flags give `0` a different job, and
  their help says so: `--jobs 0` is one worker per CPU, `github --depth 0` is full
  history, and `--viz-nodes 0` draws an empty map (`--viz-nodes all` is the
  unlimited spelling).
- **Units are part of the meaning.** Budgets are characters unless the flag says
  tokens; `--max-file-mb` is megabytes; `--max-bytes` is bytes; `--lock-timeout`,
  `--max-build-seconds` and `--parse-timeout` are seconds. Numbers must be finite and `>= 0`.
- **Lists are repeatable flags** (`--secret-keyword a --secret-keyword b`), except
  `--formats`, which takes one comma-separated value.
- **A renamed flag keeps its old name** as an alias, so scripts do not break.
- **The index is found like `.git`.** A command that only reads an index (`query`, `rag`,
  `embed`, `map`, `stats`, `index-status`, `explain`) run from a subdirectory uses the nearest
  `.r2g` above it when `-o` is not given. `index-status`, `stats`, `map` and `embed` also take
  the index as a positional: `repo2graph index-status .r2g`. `build` writes where it is told.

## Environment variables

Every variable the tool reads, beyond the provider API keys `rag --answer` uses.
With the flags above and the repository's own [config file](#config-file), this
is the whole configuration surface.

| Variable | Default | What it does |
| --- | --- | --- |
| `REPO2GRAPH_DEBUG` | unset | `1` re-raises unexpected internal errors instead of swallowing them. Same as `--debug`. |
| `REPO2GRAPH_CACHE_DIR` | alongside the index | Moves the SQLite query cache out of the index directory. Set it when the index lives on a read-only or network volume. The path must be a usable directory — a file standing where a directory must go is a hard error naming the variable, not a silent fallback. |
| `NEO4J_USER` / `NEO4J_PASSWORD` | `neo4j` / unset | Credentials for `build --neo4j-uri`. |
| `REPO2GRAPH_MCP_AUTH_TOKEN` | unset | Bearer token for the MCP SSE transport, equivalent to `--auth-token`. See [docs/mcp.md](mcp.md). |
| `REPO2GRAPH_ALLOW_INSECURE_OLLAMA` | unset | **A security control, not a convenience.** The guard on `OLLAMA_HOST` refuses cloud instance-metadata, link-local, multicast, unspecified and reserved addresses; loopback and private-range (LAN) hosts are allowed without it. `1` lifts the refusal, allowing `rag --answer` to post your code pack to one of those blocked addresses. Set it only when such a host is genuinely your own Ollama server. Leaving it unset is what keeps a crafted `OLLAMA_HOST` from turning `--answer` into a request against your internal network. |
| `GITHUB_STEP_SUMMARY` | unset | File `diff --github-step-summary` appends its card to; set by GitHub Actions. |
| `CI` | unset | When set, `build` and `github` do not save the `graph.sqlite` query cache. |
| `OLLAMA_HOST` | unset | Where `rag --answer --provider ollama` sends the pack; it is that provider's required credential slot, so there is no default. Must be an `http(s)` URL or `host:port` (a schemeless `127.0.0.1:11434` is accepted and gets `http://`). Plain HTTP to a non-loopback host warns: the code and the answer cross the network unencrypted. |
| `GITHUB_SERVER_URL` | `https://github.com` | The GitHub host `repo2graph github` and GitHub-spec targets clone from, for GitHub Enterprise. Also scopes which host the token header is attached to, so a token is not sent to github.com when you are pointed at an Enterprise server. |
| `GITHUB_TOKEN` / `GH_TOKEN` | unset | Credentials for cloning a private repository. Passed to git through `GIT_CONFIG_*` for the configured server only, never written to disk. |

`PYTHONIOENCODING` is read but not a setting of ours — it is consulted when
re-encoding stdout on Windows.

## How retrieval works

1. **Text search first.** BM25, the standard word-matching score, with one twist:
   if a word in your question is exactly the name of a function or class, that
   piece's score is multiplied. Asking about `parse_formats` finds
   `parse_formats`, not the prose that happens to mention it. `rag` and the MCP
   server's `repo_search` also count other forms of a word, at a lower weight, so
   a question about "links" finds `link`.
2. **Optional fusion.** Run `repo2graph embed` (or bring your own vectors) and
   `Index.score_rrf()` blends the two rankings with reciprocal rank fusion. No
   extra library is needed to *read* the vectors, and with no vectors it is
   exactly plain BM25.
3. **Then the arrows, by direction.** Expansion is not "everything one step
   away". It follows `CALLS` both ways (what this calls, and what calls it),
   `DEFINES` inwards (the file or function that holds this one), `INHERITS`
   outwards (the base classes) and `IMPORTS` outwards (the modules it borrows
   from).
4. **Then the budget.** The best matches go in first, then their neighbours, then
   further matches, and the repo map only if room is left.

Results are cleaned and re-ranked on the way: tests and machine-written files (minified bundles,
generated code) lose near-ties to real source unless the question is about them, a copy of code
already shown is skipped, and definitions that answer the question's shape are preferred.
`--rerank` adds an optional AI re-ranker on top.

<a id="answer-sends-your-code-elsewhere"></a>

## ⚠️ `--answer` sends your code to someone else's computer

`repo2graph rag --answer` is the one command in this project that touches the
network with your source in it. Read this before you use it.

```bash
repo2graph rag "how does session auth work?" -o .r2g --answer --provider openai
```

It POSTs the assembled pack — **real file content from your repository** — to an
LLM provider over HTTPS, and streams the grounded answer back to stdout.

- **It is opt-in and nothing else does it.** The provider code is only imported
  when `--answer` is present. A plain `rag`, a `query` or a `build` makes no DNS
  lookup and opens no socket.
- **It tells you before it sends.** Before the first byte leaves, it prints the
  provider name, the hostname and how many characters are going, to stderr:

  ```
  repo2graph: sending 18423 chars of repository context to provider openai at api.openai.com (selected by OPENAI_API_KEY)
  ```

- **Secret-ish files are dropped from the pack** (with or without `--answer`, unless you pass `--include-secrets`). Dotfiles,
  `.env`, `.pem`, `.key`, keystores and friends are excluded. This is a guard, not
  a guarantee: a secret pasted into an ordinary `.py` file is still ordinary
  source and still goes.
- **Pick the provider deliberately.** With no `--provider`, the one of
  `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
  `OLLAMA_HOST` that is set is used. If several are set it stops and asks for
  `--provider` rather than guess where your code goes. `--provider ollama` with
  `OLLAMA_HOST` pointed at your own machine keeps everything local; a plain-HTTP
  `OLLAMA_HOST` on another host gets a warning.
- **Every request is bounded.** 30 s to connect, 300 s between bytes, 600 s and
  8 MiB for the whole stream, 200,000 characters of answer text. A bound that cuts
  an answer short says so on stderr and makes `rag` exit with status 3, so a
  script cannot mistake a partial answer for a whole one. The same holds when the
  provider stops at its own length limit or a filter, sends an error part-way,
  or the stream ends without saying the answer is finished. Provider error bodies
  are echoed with the key and anything secret-shaped redacted.
- **Zero SDKs.** All four providers are spoken to with the standard library's
  `urllib`. Nothing extra to install, and nothing extra with an opinion about your
  credentials.

Default models are best-effort cheap/fast ids (`gemini-3.6-flash`, `gpt-4o-mini`,
`claude-haiku-5-5` and `llama3.1`); pass `--model` to override. On
`claude-haiku-5-5` thinking is turned off, since thinking tokens would come out
of the 2,048-token answer. `--answer` also refuses a pack that leaves no room for
that answer in a default model's context window.

## `diff` — what changed between two builds or PR blast radius

```bash
repo2graph diff OLD_INDEX NEW_INDEX [--format text|json] [--include-confidence] [--limit N]
repo2graph diff --base-commit COMMIT [--pr-mode] [--affected-tests] [--github-step-summary] [--format text|json]
```

### Comparing two index directories

Compares two index directories, for example `.r2g` built on `main` and on a
branch. It reports symbols added and removed, symbols renamed or moved, edges
added and removed, and every symbol whose callers changed:

```
symbols: +1 -1, 1 renamed, 1 possible renames; 1 files moved
edges: +3 -2 (0 confidence-only changes not counted)

callers changed:
  sym:pkg/auth.py::validate_token: +sym:pkg/auth.py::audit
```

- **A move is a rename, not a delete and an add.** A symbol id contains its
  path, so moving a file renames every symbol in it. A removed and an added
  symbol of the same kind with an identical body are reported as renamed, and
  their edges are compared as one symbol's. The same name with a changed body
  is a *possible* rename, listed separately and never used to hide an edge
  change. A file whose renamed symbols all went to one new file is a moved file.
- **Confidence-only edge changes are not changes.** One new `get` anywhere
  shifts the `1/n` confidence of every ambiguous `get` call. Those moves are
  counted, and listed with `--include-confidence`.
- **It reads indexes, not git refs.** Build the older revision into its own
  directory first; `build --incremental` on a copy of the newer index makes
  that cheap.

The per-build `human/CHANGELOG.md` and the GitHub Action's job summary come
from the same comparison, without the rename pairing.

### Semantic PR diffing and CI test selection (#508)

For automated pull request validation in CI pipelines, running every test across the entire codebase is often slow and expensive. `repo2graph diff` provides a semantic PR mode that maps git diff line spans to code symbols and traverses reverse graph dependencies (`CALLS`, `INHERITS`, `ROUTES_TO`, `TESTS`, `IMPORTS`) to compute the blast radius and select the minimal covering set of test files:

```bash
# Minimal covering set of test files to pass directly to pytest (portable, space-safe):
python3 -c "import json, subprocess, sys; r = subprocess.run(['repo2graph', 'diff', '--base-commit', 'origin/main', '--affected-tests', '--format', 'json'], stdout=subprocess.PIPE, text=True); sys.exit(r.returncode) if r.returncode else None; data = json.loads(r.stdout); files = data['affected_tests']; cmd = ['pytest'] if data.get('truncated') else (['pytest', *files] if files else None); sys.exit(subprocess.call(cmd) if cmd else 0)"

# Structured JSON blast radius analysis:
repo2graph diff --base-commit origin/main --pr-mode --format json
```

Example JSON output:

```json
{
  "modified_symbols": [
    "auth/jwt.py::verify_token"
  ],
  "impacted_callers": [
    "api/routes.py::get_current_user",
    "api/endpoints/billing.py::charge_invoice"
  ],
  "affected_tests": [
    "tests/test_auth.py",
    "tests/test_billing.py"
  ],
  "blast_radius_nodes": 14,
  "risk_score": 0.44,
  "high_risk": false
}
```

#### Diff flags

| Flag | Default | Meaning |
|---|---|---|
| `FROM` | none | Older index directory (optional when `--base-commit` is used) |
| `TO` | none | Newer index directory (optional when `--base-commit` is used) |
| `--base-commit COMMIT` | none | Git base commit or ref (e.g. `origin/main`, `HEAD~1`) to diff against |
| `--pr-mode` | off | Enable PR blast-radius and affected-test analysis mode |
| `--affected-tests` | off | Output the minimal covering set of test files for the diff |
| `--affected-tests-max-hops N` | `100` | Reverse-call hops to walk. If the walk is still expanding at the limit the result is marked incomplete rather than returned as if it were whole |
| `--affected-tests-min-confidence F` | `0.0` | Drop `CALLS` edges below this confidence. `0.0` keeps every edge, which is the safe default; raising it narrows the run but can miss a test reached only through an ambiguous call |
| `--affected-tests-follow-shadowed-builtins` | off | Keep `CALLS` edges into a symbol that shadows a builtin, in Python, JavaScript/TypeScript and Go (in other languages they are always followed). Off because the call almost always went to the builtin, and following them selects every test that calls e.g. `len()`; turn it on if your code really does define and call its own. Skipped edges are counted in `shadowed_builtin_skipped` and mark the result incomplete, so you can tell when this would have mattered |
| `--github-step-summary` | off | Append an executive blast-radius card to `$GITHUB_STEP_SUMMARY` |
| `--format` | `text` | `text` or `json` |
| `--include-confidence` | off | Also list edges whose only change is confidence |
| `--limit N` | `50` | Lines per section in text output |
| `-r`, `--repo PATH` | `.` | Repository root |
| `-o`, `--out DIR` | `.r2g` | Index directory |

### Before you gate CI on `--affected-tests`

The two error directions are not symmetric. Running a test that did not need to
run costs seconds; *missing* one means a green run over code nothing exercised,
which is the failure this is meant to prevent. So the reverse walk keeps
ambiguous `CALLS` edges — a call to a symbol with `n` definitions in scope is
recorded at `confidence = 1/n`, and pruning those severs the walk and silently
drops every test reachable only through them.

The walk is still bounded by `--affected-tests-max-hops`, so the answer can be
incomplete. **It tells you when it is:** `truncated` is `true` in the JSON,
`incomplete_reason` says why, the text and step-summary output carry a warning,
and `--affected-tests` warns on stderr while leaving stdout the bare file list
you are parsing. Treat `truncated` as "run the full suite" — the subset is a
speed-up, not a correctness boundary.

Besides the hop limit, `truncated` is set (with a reason in `incomplete_reason`,
reasons joined by `; `) in cases such as these (the list is not exhaustive; custom jest/vitest
test patterns, module-level values holding an edited function, Rust in-source tests and
deleted definitions carry their own reasons too):

- **The index is older than the working tree** (`--base-commit`): changed lines are matched to
  the index's symbols, so an added function lies outside every one of them. A warning on stderr
  names the refresh command; build the index on the code under test first.
- **No diff source was given** — no `--base-commit` and no `FROM`/`TO` pair. An
  empty list then means "nothing was compared", not "no test is affected".
- **A changed file is not indexed code** — a doc, data or config file (also one
  under `tests/`), or one the build excluded. Nothing in the graph links it to
  the tests that read it.
  Files that are indexed but have no tests do not set it, nor do deleted files
  (they carry their own reason).
- **The index's own build was cut** — the manifest records `limits_hit` or
  `incomplete` (for example `files_dropped_over_max_files` from `--max-files`),
  or `stats.json` counts `skipped_parse_timeout` / `skipped_parse_crash`. Code the
  build left out has no callers or tests to walk.
- **Two indexes are compared and either lacks `index.state.json`.** With
  `FROM`/`TO`, a body-only edit (`x + 1` to `x + 2`) changes no node or edge;
  it is found by comparing the per-file sha256 each build records there.
- **Runner config the graph cannot follow.** A `pytest_plugins` value that is not a literal,
  a jest/vitest setup file that cannot be read, or a jest `modulePaths` / `moduleDirectories` /
  `roots` or vite `resolve.alias` with an import left unresolved. Where the config says which
  tests are affected they are selected: all tests in scope of a changed `pytest_plugins` / `-p`
  module or setup file (never the setup file itself), and `--doctest-glob` documents importing
  a changed module.
  Any other repo file a runner config references (jest/vitest/vite, Playwright, Cypress, mocha,
  karma, `angular.json` test options, `package.json` test scripts, PHPUnit `bootstrap`,
  `DJANGO_SETTINGS_MODULE`, CRA `src/setupTests.*`, Angular `src/test.ts`) selects every test under
  that config's folder when it changes or imports a change. PHPUnit `suffix`, mocha `spec` and
  Playwright `testMatch` patterns are applied (flagged when one cannot be), and a unittest
  `load_tests` that reaches the change is flagged.
- **A build left files out.** With `FROM`/`TO`, neither index hashed a skipped file (binary,
  vendor, secret, dotfile, over the size limit, or cut by `--include`/`--exclude`), so an edit
  to one cannot be seen. In both modes, test files cut by those filters are reported.

A change outside every symbol (a constant, an import) is a change to the whole
module: every symbol in the file is treated as changed, and so is every symbol of
the non-test files that import it (through re-exporting `__init__.py` / `index.js`
files). JS/TS tests that load code with CommonJS `require('./x')` are linked to
it like an `import`, and so is an import through a `paths` alias (`@/lib/x`) of the importing
package's `tsconfig.json` or `jsconfig.json`, or the repository's root one, read through its
`extends` and `references` chain and an Nx `tsconfig.base.json`. An alias still left unresolved is
matched by path suffix, and the selection is flagged incomplete. An index of a subdirectory of the
git repository reads the diff relative to that subdirectory. A reached `conftest.py` hook or helper (not a
fixture) sets `truncated`: it can apply to every test under its directory.

A call with more candidates than `--max-call-candidates` keeps edges to only
some of them. When a changed method shares the name of such a capped call, the
call's callers (and their tests) are selected too, rather than lost with the
dropped edge.

**The fixture-injection gap.** A pytest test that reaches your code only through
*fixture injection* — it declares a `conftest.py` fixture as a parameter and
never calls it by name — has no call edge to follow, because nothing in the
source text is a call. The graph cannot record an edge that was never written,
so such a test cannot be detected. A test that calls a helper in `conftest.py`
explicitly *is* found (helpers under `tests/` are expanded, not treated as
leaves); a test that only injects a fixture is not.

What the walk can tell is that it is standing on the mechanism: if it reaches a
`conftest.py` at all, `truncated` is set and `incomplete_reason` names fixture
injection, so this failure is loud rather than silent. It is conditioned on
actually reaching one rather than on the repository containing fixtures, so it
stays meaningful. The conftest itself is listed in `conftests_reached` and kept
**out** of `affected_tests` — pytest collects no test from a conftest, so
handing one to a runner selects nothing, and `affected_tests` stays a list you
can pipe straight to `pytest`. Under `--framework-edges`, repo2graph resolves
fixture injection, `@pytest.mark.usefixtures`, and `autouse=True` via `USES_FIXTURE`
edges (#513); if fixture edges are not built or unconsumed fixtures remain,
treat a non-empty `conftests_reached` with `truncated: true` as "run the full suite".

## `index-status` — is this index current, and what is in it?

```bash
repo2graph index-status [INDEX | -o DIR] [-r REPO] [--json] [--check]
```

Joins `manifest.json`, `stats.json` and the working tree into one report:
the indexed commit and branch, when the index was built, file/symbol/edge
counts, detected languages, what discovery skipped and why, parse failures,
the index's size on disk, and whether the tree has moved since the build.

| Flag | Default | Meaning |
|---|---|---|
| `-o`, `--out DIR` | `.r2g` | The index directory |
| `-r`, `--repo PATH` | the index's parent | The source tree, when the index lives elsewhere |
| `--json` | off | The full report as JSON; every key is public |
| `--check` | off | Exit `1` when freshness is not `current` |

`--check` turns "the committed index matches this commit" into a CI gate:

```yaml
- run: repo2graph index-status -o .r2g --check
```

Freshness is `current`, `stale`, or `unknown` — the last meaning nothing
could be checked (no `index.state.json`, not a git checkout, or past the
50,000-file scan bound), which is deliberately not reported as staleness.

A file counts as modified when it changed after the build started reading
sources (recorded in the index's `local.json`) and its sha256 no longer matches,
so a later `map` or `embed` rewriting the manifest hides nothing. A HEAD that
moved counts only when a changed path inside the indexed directory no longer
matches what was indexed: committing edits the index already holds, or changing
a sibling directory of a subdirectory index, is not staleness. A build capped by
`--max-files` / `--max-bytes` records its caps, and the check applies them
again, so the files it cut are not "added". The refresh hint is a template:
re-run the original build command, every filter and limit flag kept, with
`--incremental` added.

A build that hit a limit (`--max-nodes`, `--max-edges`, `--max-files` and the
like) is marked `[INCOMPLETE]` in the header, with the limits on a `complete`
line; `--json` has them as `index.incomplete` and `index.limits_hit`. Files
whose parse timed out or crashed keep their file node but no symbols; they are
counted under Parsing (`parsing.files_parse_timeout`,
`parsing.files_parse_crash`). Neither changes `--check`, which gates freshness
only.

Related: `stats` reports retrieval *quality* (call-resolution tiers,
unresolved imports); `doctor` reports whether anything is *broken*. Full
detail, including the determinism guarantees: **[docs/architecture.md](architecture.md)**.

## `bug-report` — a bundle that is safe to paste into a public issue

```bash
repo2graph bug-report [-o DIR] [-r REPO] [--category CAT] [--include-paths] [--json] [--write FILE]
```

Assembles environment and versions, the non-passing `doctor` checks, the
index's shape and freshness, and an edge-quality histogram (counts by type, by
extraction method, and by confidence bucket) — which is often what explains a
bad answer, since a graph dominated by ambiguous name matches behaves
differently from one that resolves cleanly.

| Flag | Meaning |
|---|---|
| `--category CAT` | One of `incorrect-relationship`, `missing-relationship`, `stale-index`, `parser-failure`, `answer-unhelpful`. Adds a checklist of the extra evidence that category needs. |
| `--include-paths` | Include repo-relative file paths (off by default) |
| `--json` | The raw bundle instead of the markdown |
| `--write FILE` | Write to a file instead of stdout |

**No file content is included, at any setting** — not a chunk body, not a line
of source. Nor are environment variable values, the git remote URL, the
repository or branch name, or absolute paths. File paths are off by default
(a path like `billing/stripe_migration_v2.py` says a lot about a private
repository); changed files appear as 8-character fingerprints so a maintainer
can tell two entries apart without learning what they are.

The commit sha *is* included: it makes a wrong edge reproducible against a
public repo and reveals nothing a private repo's own history does not.

## `doctor` — diagnose the environment and artifacts

```bash
repo2graph doctor [path] [--json]
```

Inspects the runtime environment and, if one is present, the index's artifacts.
`[path]` may be either a repository or an index directory.

**Environment**

- **Python Version**: checks that Python is >= 3.11.
- **Platform Support**: checks operating system, CPU architecture, and C runtime (glibc >= 2.34 on Linux) compatibility.
- **Platform Encoding**: reports the default, preferred and stdout encodings,
  which is what distinguishes a genuine parse failure from a cp1252 console
  mangling the output.
- **Git CLI**: verifies `git` is on `PATH` and reports its version. Absent git
  is a warning, not a failure — discovery falls back to a directory walk, but
  `CO_CHANGE` edges and `--git-history` need it.
- **Tree-sitter Grammars**: loads the language table and reports how many
  grammars are configured.
- **MCP Server**: runs the same SDK preflight `repo2graph-mcp` runs at startup —
  is the `mcp` SDK installed, importable, and on a supported major — and reports
  whether the `repo2graph-mcp` launcher is on `PATH`. A client shows these
  failures only as "server failed to start" or an empty tool list, so this is the
  one place they are legible. A missing SDK is a warning, not a failure: the CLI
  and the Action never import it. It does **not** read your client's
  configuration files; those belong to other tools.
- **Permissions**: verifies the target directory can be created and written to,
  cleaning up anything it had to create to find out.

**The index**

- **Artifact Integrity**: when an index is present, validates `manifest.json`
  and verifies the artifact checksums. Reports `corrupt` or incomplete
  artifacts with the rebuild command, and only warns about an intact index
  whose build hit a limit or whose vectors are out of date.

Freshness is deliberately not a `doctor` check — `repo2graph index-status`
owns that answer, so the two cannot drift into disagreeing. See
[`index-status`](#index-status--is-this-index-current-and-what-is-in-it).

Pass `--json` for machine-readable output suitable for CI or automation.
Exits `0` when every check passes or only warns, `1` when a check fails
outright, so it is safe to gate a pipeline on. Its output holds absolute
paths (your user name among them): for a public issue, attach
[`bug-report`](#bug-report--a-bundle-that-is-safe-to-paste-into-a-public-issue)
instead, which strips them.

## `explain-path` — explain file inclusion or exclusion

```bash
repo2graph explain-path <path> [-r REPO] [-o OUT] [--include GLOB] [--exclude GLOB]
                         [--exclude-group NAME] [--exclude-dir NAME] [--include-vendor]
                         [--include-secrets] [--secret-keyword KEYWORD] [--secret-dir DIR]
                         [--max-file-mb MB] [--chunk-large-files] [--json]
```

Evaluates one path against the same rules `build`'s discovery uses, and reports
the single rule that decided it — not a trace of every rule that was checked.
`<path>` is relative to `-r`/`--repo` (default: the current directory) or
absolute; `--include`/`--exclude` are each repeatable, one glob per occurrence.
`-o`/`--out` (default `.r2g`, resolved exactly as `build`'s) names the output
directory a build would write to: discovery never indexes it, nor the files a build
writes into any directory holding a repo2graph `agent/manifest.json` next to its
`nodes.jsonl` or `chunks.jsonl` (an earlier build's index; other files there are
indexed), and
`explain-path` reports those as `output_dir` / `index_dir` at step 2 — so
`explain-path .r2g/agent/nodes.jsonl` says EXCLUDED, as the build behaves. It
never opens the index, so it does not know the flags the build was run with:
pass the same `--max-file-mb` and `--chunk-large-files` (default 1.5 MB, off)
for the size check below to match that build, unless the repo's
[config file](#config-file) sets them. A decision made by a config-file
setting names that file in `reason` and in an extra `source` field.

```bash
$ repo2graph explain-path repo2graph/cli.py
Path:            E:\Github\repo2graph\repo2graph\cli.py
Relative Path:   repo2graph/cli.py
Decision:        INCLUDED
Precedence Step: 10
Rule:            included
Reason:          Path passed all exclusion checks and is eligible for indexing

$ repo2graph explain-path .git/config
Path:            E:\Github\repo2graph\.git\config
Relative Path:   .git/config
Decision:        EXCLUDED
Precedence Step: 2
Rule:            skip_dir
Reason:          Path component '.git' is in excluded dot-directory filter (DEFAULT_SKIP_DIRS/--exclude-dir)
```

`--json` returns the same facts as data: `path`, `relative_path`, `included`,
`rule`, `reason`, `precedence_step`.

A path that does not exist yet is still judged by every rule that reads only its
name — skip directories, `.gitignore`, secrets, `--include`/`--exclude` — so
"would `.env` be excluded?" has an answer: the rule that would exclude it, with
`exists: false`, or `not_found` with `would_include: true` when none would. A
directory is reported as `non_regular_file` with `directory: true` once no
skip-directory or `.gitignore` rule excludes it; its files are judged one by one.

### Precedence order

`explain_path` (`repo2graph/discovery.py`, still importable from
`repo2graph.parse`) checks rules in this order and stops at the first match:

| Step | Rule | What it means |
| --- | --- | --- |
| 0 | `outside_root` | The path resolves outside `-r`/`--repo`. |
| 1 | `not_found` | The path does not exist on disk, and no name-based rule below would exclude it. |
| 1 | `undecodable_path` | The relative path is not encodable as UTF-8, so no JSONL, overview or HTML writer downstream can emit it. |
| 1 | `unsafe_path` | The relative path holds a control, line-separator or hidden character, which would forge structure wherever the path is printed — a newline starts a fake `[cite: ...]` header in a pack. |
| 2 | `skip_dir` | A path component is a dot-directory, or is in `DEFAULT_SKIP_DIRS` / `--exclude-dir` (`vendor/` only counts here when `--include-vendor` is off). |
| 3 | `internal_lock` | The path is a sibling `.*.r2glock` build-lock file. |
| 4 | `gitignore` | `.gitignore` excludes it, checked with `git check-ignore` — only when `-r` is a git checkout. |
| 5 | `non_regular_file` (or `stat_error`) | Not a regular file — a directory, symlink, device or FIFO — or `lstat` itself failed. |
| 6 | `too_large` | Bigger than `--max-file-mb` (default 1.5 MB) and `--chunk-large-files` is off. |
| 7 | `secret_file` | Matches a secret/credential path pattern and `--include-secrets` is off. |
| 8 | `not_included` | `--include` globs were given and the path matches none of them. |
| 9 | `exclude_glob` | The path matches an `--exclude` glob. |
| 10 | `lfs_pointer`, `binary` or `included` | A Git LFS pointer stands in for content that was not pulled; a null byte in the first 4 KB marks a binary; otherwise every check passed. |

A step number can carry more than one rule: `rule` is what distinguishes them,
`precedence_step` only says how far down the order the decision was reached.
Step 1 holds the three checks that are properties of the path itself, and step
10 covers every outcome of the last check: `lfs_pointer`, `binary` or `included`.

Two of the step-1 rules are the checks `discover` counts during a build:
a path `explain-path` reports as `undecodable_path` is counted as
`skipped_undecodable_path` in `stats.json`, and `unsafe_path` as
`skipped_unsafe_path`. `not_found` has no counter — a path that does not exist
is never walked in the first place. A `non_regular_file` that discovery lists
(a tracked symlink, or a submodule's entry) is counted as `skipped_not_regular`,
and in a directory walk outside git each directory that cannot be listed is
counted as `skipped_unreadable_dir`, and each vendor or build directory pruned by
name (`node_modules`, `build`, `dist`, ...) as `skipped_vendor_dir` (directories,
not the files inside them). A tracked file deleted from the working tree is not
a candidate, so it is not counted as unreadable.


## `explain` — graph and retrieval inspection

Explain connections, node properties, and retrieval decisions:

```bash
# Explain relationship between two nodes
repo2graph explain edge "file:src/main.py" "file:src/util.py" -o .r2g

# Inspect node metadata and incoming/outgoing edges
repo2graph explain node "sym:src/main.py::Runner.run" -o .r2g

# Trace retrieval ranking, candidate seeds, and graph expansion
repo2graph explain retrieval "how does authentication work" -o .r2g -k 8 --hops 1
```

All explain subcommands support `--json` for machine-readable output. `explain
node` and `explain edge` take an id, or a name as `query` prints it (`Runner.run`,
`src/main.py::Runner.run`); a name that means several nodes lists them. `explain
retrieval` defaults to `-k 8`, the same as `query`, and traces the retrieval
`query` runs. `rag` re-ranks its seeds after that (tests and large containers
are demoted, answerable blocks raised), so for a `rag` pack read the `seeds` list of
`rag --format json` instead; `--min-conf` is accepted as an alias of
`--min-confidence`. Like `rag` and `query`, `explain retrieval` leaves
secret-looking paths (`.env`, keys, credentials) out of the trace -- they are
neither listed as candidates, walked to, nor retrieved, and the text report
counts how many were hidden. `--include-secrets` opts back in;
`--secret-keyword KEYWORD` and `--secret-dir DIR` (repeatable) extend the rule.


## `completion` — shell tab completion

Prints shell completion configuration for `bash`, `zsh`, `fish` or `powershell`
(PowerShell needs argcomplete 3.3 or newer). It warns on stderr when `argcomplete`
is not installed, since the script then does nothing.
Tab completion relies on `argcomplete`, available via the `completion` extra:

```bash
pip install "repo2graph[completion]"
```

### Setup

**Bash:**
```bash
eval "$(repo2graph completion bash)"
# or: eval "$(register-python-argcomplete repo2graph)"
```

**Zsh:**
```zsh
autoload -U bashcompinit && bashcompinit
eval "$(repo2graph completion zsh)"
```

**Fish:**
```fish
repo2graph completion fish | source
```

**PowerShell** (add the line to `$PROFILE` to keep it):
```powershell
repo2graph completion powershell | Out-String | Invoke-Expression
```

## In CI: the GitHub Action

repo2graph is published on the GitHub Marketplace, so it is one step in any
workflow.

```yaml
- uses: actions/checkout@v7
  with: { fetch-depth: 0 }   # full history, so CO_CHANGE edges are meaningful
- uses: Srinivasan-78/repo2graph@v5
  with:
    path: .              # or: repo: some-org/other-repo
    git-history: "500"
    artifact-name: repo-graph
```

`@v5` follows every 5.x release. Pin an exact version (`@v5.3.0`) if you would
rather upgrade by hand.

The action never calls an LLM: `--answer` is deliberately not exposed. It packs
the context and leaves the answering to whatever reads the pack afterwards.

It also writes a structured summary into the job summary page, so the shape of
the map shows up in the run without downloading anything. The summary is built
by a small stdlib-only script (`.github/scripts/summary.py`) straight from the
build's own artifacts — it never truncates a large repo the way printing the
first N lines of a file would. It has:

- an at-a-glance table: files indexed, functions, classes, total edges,
  languages found, chunks, and the short commit SHA the build ran at (omitted
  if the checkout isn't a git repo);
- a "Top 5 hub files" table, ranked by in-degree across every edge type;
- a "CO_CHANGE hotspots" table of the most frequently co-changed file pairs
  (omitted when `git-history` is `0` or no pair crosses the co-change
  threshold);
- a "Graph delta" section condensed from `human/CHANGELOG.md` when a previous
  build's CHANGELOG is present next to this one — just the new/removed node
  and edge counts and the new-hotspot lines, not the full item lists;
- on a `pull_request` run, a pull request section from `repo2graph diff
  --pr-mode`: the symbols the change touches, their callers, and the test files
  that reach them. It needs the base commit in the checkout (`fetch-depth: 2` or
  `0`), needs `path` to be the top of the checkout, adds no permission and posts
  no comment. Turn it off with `pr-summary: false`.

Any piece it can't compute (a missing field, a non-git checkout, no
CHANGELOG.md) degrades to "N/A" or an omitted row/section rather than failing
the step.

### Inputs

| Input | Default | What it does |
| --- | --- | --- |
| `repo` | `""` | Map a different project: `owner/repo` or a GitHub URL. Leave blank to map the checked-out one. |
| `path` | `.` | Folder in the workspace to map, used when `repo` is blank. |
| `ref` | `""` | Branch or tag to map, used with `repo`. Blank means the default branch. |
| `out` | `.r2g` | Where the map is written. |
| `formats` | `jsonl,overview,html` | Which files to write. Add `graphml` or `cypher` to export the graph to Gephi or Neo4j. |
| `git-history` | `""` | Commits to read for `CO_CHANGE` arrows. `0` skips it. Blank takes `git-history` from the [config file](#config-file), else `0`. Needs `fetch-depth: 0`. |
| `include` | `""` | Space-separated globs to keep, e.g. `"src/**"`. |
| `exclude` | `""` | Space-separated globs to skip, e.g. `"**/test/** vendor/**"`. |
| `query` | `""` | Also pack a cited GraphRAG context for this question. Blank skips it. |
| `query-k` | `8` | Pieces the text search starts with. |
| `query-hops` | `1` | Steps to walk along the arrows. |
| `query-budget` | `24000` | Character budget for the whole pack, map and cite headers included. |
| `query-budget-tokens` | `""` | Token budget for the whole pack. Set it and it replaces `query-budget` as the unit. Blank keeps the character budget. |
| `query-min-conf` | `1.0` | Drop `CALLS` arrows below this confidence. |
| `query-format` | `markdown` | `markdown` or `json`. |
| `query-out` | `""` | File to write the pack to. Blank means `<out>/agent/pack.md` (or `pack.json`). |
| `embed` | `false` | Also embed the chunks for meaning-based search. Installs the `rag` extra and downloads a model, so it is off by default. When `true` the pack is packed with `--vectors`. |
| `embed-model` | `""` | sentence-transformers model for `embed`. Blank uses the built-in default. Both the embed step and the pack step get this model, so the two always agree. |
| `embed-backend` | `""` | Dense backend: blank/`sentence-transformers` (the default) or `static`. `static` installs `model2vec` instead of torch — numpy-only inference, ~60 MB of packages and a ~31 MB model rather than several GB — which is usually what you want on a runner. It is a *different* model (256-dim, not 384), so retrieval differs; the embed step and the pack step both receive it, so the backend-prefixed model id always matches rather than being refused. |
| `artifact-name` | `repo-graph` | Upload the map under this name. Blank uploads nothing. |
| `commit-branch` | `""` | Push the map to this orphan branch. Blank pushes nothing. |
| `commit-force` | `false` | Whether to force-push when pushing to `commit-branch`. Force-push is only permitted for dedicated graph branches (branches containing 'graph'). |
| `token` | `""` | Token that can read `repo` when the target is private. Note: cross-repo indexing stores the target repository's graph and chunk excerpts in the caller's workflow artifacts. |
| `version` | `""` | pip spec to install repo2graph from, e.g. `repo2graph==5.3.0`. Blank installs the action checkout you pinned with `uses:`, which is what every run did before. |
| `include-secrets` | `false` | Set to `true` to index secret/credential files. By default, sensitive files (.env, keys, certs) are excluded. |
| `secret-policy` | `""` | Policy for inline content secrets: `redact-match`, `exclude-file`, `warn-only`, `off`. Blank means `redact-match`: a [config file](#config-file) cannot weaken it, only tighten it to `exclude-file`. With `repo`, blank is always `redact-match`. |
| `incremental` | `false` | Set to `true` to enable incremental graph builds using the parse cache. Ignored, with a notice, when `repo` is set. |
| `parse-policy` | `best-effort` | Policy for AST parse errors: `best-effort`, `warn`, `strict`. |
| `max-call-candidates` | `""` | Maximum call edge candidates to retain per ambiguous call site. Blank takes `max-call-candidates` from the [config file](#config-file), else `5`. |
| `max-chunks` | `""` | Maximum chunks to build (`0` or blank = no limit). |
| `max-nodes` | `""` | Maximum graph nodes to retain (`0` or blank = no limit). |
| `max-total-bytes` | `""` | Maximum total source bytes to index (`0` or blank = no limit). |
| `max-build-seconds` | `""` | Maximum build duration in seconds before limit policy triggers (`0` or blank = no limit). |
| `limit-policy` | `fail` | Policy when graph limits are reached: `fail`, `truncate`, `warn`. |
| `secret-keywords` | `""` | Additional keywords to exclude as secret file/path (space- or newline-separated). |
| `secret-dirs` | `""` | Additional directory names to exclude as secret path (space- or newline-separated). |
| `pr-summary` | `true` | On a `pull_request` run, add the changed symbols, their callers and the tests that reach them to the job summary. |
| `smoke-check` | `true` | Fail build if discovery is not `git` or symbol count is 0 (`true` or `false`). |

An input you set is passed to the CLI even when it is the default, so it beats the
[config file](#config-file). A blank one leaves the config file, then the CLI default, in
charge, except `secret-policy` (above). `limit-policy` and `parse-policy` have no config-file
key and are always passed.

### Pinning the package instead of the checkout

By default the action installs itself — the source that came with the `uses:`
ref — so the action and the package can never disagree. Set `version` to install
from PyPI instead, which is the artifact `publish.yml` builds under Trusted
Publishing with attested provenance:

```yaml
- uses: Srinivasan-78/repo2graph@v5
  with:
    version: repo2graph==5.3.0
```

Any pip spec works (`repo2graph>=1.4,<2`, a `git+https://…@<ref>` URL, a local
wheel path). It is passed to `pip install` verbatim, so a bad spec fails the step
loudly rather than falling back to the checkout.

This input used to be accepted and ignored: the install always gated on a
`pyproject.toml` that a composite action always has, so the editable install of
the checkout won every time. If you were already setting `version`, you were
getting the checkout — you now get what you asked for.

### Outputs

| Output | What it holds |
| --- | --- |
| `out` | The output folder: `human/` (`overview.md`, `graph.html`, …) and `agent/` (`chunks.jsonl`, …). |
| `nodes` | How many dots the map has. |
| `edges` | How many arrows. |
| `chunks` | How many code pieces were cut. |
| `pack-file` | Path to the GraphRAG pack written for `query`. Empty when `query` is blank. |
| `pack-chars` | How long that pack is, in characters. `0` when `query` is blank. |

### Permissions & Least Privilege

Follow the principle of least privilege:
- **Default usage (read-only):** When building and uploading artifacts, the action requires only read access to repository contents:
  ```yaml
  permissions:
    contents: read
  ```
- **Branch publishing:** Write permissions are **only** needed if you configure `commit-branch`:
  ```yaml
  permissions:
    contents: write
  ```

### Security Guardrails & Best Practices

### 1. Never use `commit-branch` or `contents: write` on untrusted Pull Requests

Granting `contents: write` to workflows triggered by `pull_request` (or worse, `pull_request_target`) exposes your repository to unauthorized branch updates or token extraction:
- The action automatically **refuses to push** if it detects execution inside a pull request originating from a fork repository (`github.event.pull_request.head.repo.fork == true`).
- For pull requests, always prefer `artifact-name: repo-graph` to inspect artifacts via GitHub Actions summary and artifact downloads without write permissions.

#### Insecure Example (DO NOT USE)
```yaml
# INSECURE: Grants write token on untrusted pull requests and force-pushes
name: Unsafe PR Graph
on: pull_request_target  # DANGEROUS with write permissions!
permissions:
  contents: write
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: Srinivasan-78/repo2graph@v5
        with:
          commit-branch: graph  # DANGEROUS: untrusted code can trigger branch push
```

#### Secure Recommended Example
```yaml
# SECURE: Read-only on PRs; uploads artifacts for inspection
name: Pull Request Graph
on:
  pull_request:
    branches: [main]
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: Srinivasan-78/repo2graph@v5
        with:
          artifact-name: pr-graph
          # commit-branch omitted! No write access required
```

### 2. Use a dedicated orphan branch, never a protected branch

Never point `commit-branch` at a primary or protected branch (e.g. `main`, `develop`, `master`):
- Point it at a dedicated orphan branch (e.g. `graph`, `repo-graph`, or `docs/graph`).
- Configure branch protection rules on your repository to prevent accidental pushes to protected branches.

### 3. Safe Force-Pushes with `commit-force`

By default (`commit-force: false`) the push is a plain fast-forward: the action
fetches the current tip of `commit-branch` and commits the new graph on top of
it, so the branch accumulates one commit per run and no history is ever
rewritten. The branch is created as an orphan root commit on the first run only.

Set `commit-force: true` to replace the branch outright with a single fresh root
commit each run, keeping it one commit deep so the artifacts never accumulate in
the repository's history:
```yaml
- uses: Srinivasan-78/repo2graph@v5
  with:
    commit-branch: graph
    commit-force: "true"
```
Force-push is only permitted when the branch name contains `graph`, so it cannot
be pointed at a working branch.

### 4. Handling Private Repositories

When indexing private remote repositories via `repo`:
- Never commit personal access tokens in workflow files or CLI arguments.
- Pass repository secrets via the `token` input:
  ```yaml
  - uses: Srinivasan-78/repo2graph@v5
    with:
      repo: my-org/private-repo
      token: ${{ secrets.READ_ONLY_REPO_PAT }}
  ```
- Use fine-grained Personal Access Tokens (PATs) scoped to **read-only contents** on the specific target repository.

### Keep a fresh map next to your own code

`.github/workflows/self-index.yml` is the copy this project runs on itself, on
every push to `main` and once a week:

```yaml
name: Index this repository
on:
  push:
    branches: [main]
  schedule:
    - cron: "0 4 * * 1"
  workflow_dispatch:

permissions:
  contents: write # Note for copiers: only needed if pushing to commit-branch; use contents: read if only uploading artifacts

jobs:
  index:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: Srinivasan-78/repo2graph@v5
        with:
          path: .
          git-history: "500"
          artifact-name: repo-graph
          commit-branch: graph   # drop this line to only publish an artifact
```

With `commit-branch: graph`, an AI pipeline can always grab an up-to-date copy of
the code pieces with one request:

```bash
curl -sL https://raw.githubusercontent.com/Srinivasan-78/repo2graph/graph/agent/chunks.jsonl -o chunks.jsonl
```

### Map any project from the Actions tab

`.github/workflows/index-repo.yml` is a button you press. Type a project name, get
a map back. It downloads the project, builds the map, prints the summary into the
job page, and uploads `graph-<owner>__<repo>` as a file you can download. Set
`publish_release: true` and it also attaches a zip to a GitHub Release.

The download includes `graph.html`, so opening that one file gives you the picture
with nothing installed.

Inputs: `repo`, `ref`, `git_history`, `formats`, `exclude`, `publish_release`. For
a private project, add a `TARGET_REPO_TOKEN` secret that can read it. Otherwise
the job's own token is used.

Cross-repo use stores the *target's* source, not just the caller's: the graph
(and, with `--include-secrets` off, redacted source excerpts) ends up in
*this* repository's workflow artifacts or release, not the target's. Only
grant `TARGET_REPO_TOKEN` read access to repositories you are allowed to
re-host copies of in this way, and treat this repo's artifacts/releases
accordingly.

All from the terminal:

```bash
gh workflow run index-repo.yml -f repo=psf/requests
gh run watch
gh run download --name graph-psf__requests --dir ./graph
```
