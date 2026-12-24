# MCP server

`repo2graph-mcp` is a stdio [MCP](https://modelcontextprotocol.io) server over an
existing `.r2g` index, so an agent can ask the map questions itself instead of you
pasting a pack into a chat window. This page is its full contract: the nine tools,
their argument bounds, the server's own flags, and a config block per client.

It is an *additional* surface, not a replacement: every tool is a thin call into
`repo2graph.query.Index`, the same object the CLI and the GitHub Action use, over
the same artifacts.

> **Note**: Stdio mode is the primary transport for local AI developer tooling.
> Stdio mode has no listening socket.

> **Note**: `repo2graph-mcp` needs the `mcp` SDK (`mcp>=2.3.0,<3.0`), which ships as
> an optional extra: `pip install "repo2graph[mcp]"`. The CLI, the Action and the
> Python API never import it. **1.x is not supported** (#407): it hangs on the
> server's first tool call. `repo2graph-mcp` checks the installed version at
> startup and refuses to run under 1.x, naming the installed version and what
> to install instead, rather than hanging silently.

## Install

Nothing, if you have [uv](https://docs.astral.sh/uv/getting-started/installation/) — its `uvx` fetches and runs the server on demand,
which is what the config blocks below do:

```bash
uvx --from "repo2graph[mcp]" repo2graph-mcp /path/to/project
```

Otherwise install it once:

```bash
pip install "repo2graph[mcp]"
```

Or from a checkout, if you want to change it: `pip install -e ".[mcp]"`.

If your client expects `npx`, `npx -y repo2graph-mcp /path/to/project` starts the same server. The
[npm package](https://www.npmjs.com/package/repo2graph-mcp) is only a launcher: it still needs `uvx`,
`pipx` or a pip-installed `repo2graph[mcp]` ([how it picks one](../npm/README.md#resolution-order)).

With Docker and no Python at all, run the published image on your project:

```bash
docker run -i --rm --user "$(id -u):$(id -g)" -v /path/to/project:/repo \
  -v repo2graph-home:/home/repo2graph ghcr.io/srinivasan-78/repo2graph repo2graph-mcp /repo
```

`--user` lets it write the index to your project's `.r2g` on Linux; leave it out on Windows. In a
client config, which runs no shell, write your numeric ids, for example `--user 1000:1000`.

Keep the `repo2graph-home` volume, and the same `--user`: it holds the key that proves an index was
built here, which only that user can read, and without it the next container refuses the index. For the
same reason an index built outside Docker is refused inside it, and the reverse: delete `.r2g` when
you switch.

The extra pins `mcp>=2.3.0,<3.0`. `serve()` speaks only the 2.x `Server`
registration API (`on_list_tools=`/`on_call_tool=`) -- the earlier 1.x
decorator API (`@server.list_tools()`/`@server.call_tool()`) is not supported:
under mcp 1.30.0 the server hung on the very first `tools/call` (#407), and
that path was never exercised by CI, which always resolved 2.x fresh from
PyPI. If what is installed is not `mcp>=2.3.0,<3.0`, `repo2graph-mcp` names the
installed version and what to install instead at startup, rather than hanging
or raising a bare traceback.

## The index builds itself

Point the server at a repository and it serves it. If no index exists yet, the
first tool call builds one into `<repo>/.r2g` and answers from it; every call
after that reads the index already on disk.

```bash
repo2graph-mcp /path/to/project      # no prior `repo2graph build` needed
```

The build happens on that first call rather than at startup on purpose. A client
spawns the server and waits for the `initialize` response, so blocking the
handshake for the minute a large repo takes to parse makes the server look dead.
Doing it on first call keeps the handshake from waiting on a build, and the index
is written to disk either way — so even if that one slow call times out in your
client, the work is not lost and retrying is fast. The handshake itself is not
free: importing the `mcp` SDK takes about a second on its own (1.0-1.4 s
measured on Windows with mcp 2.4, warm disk cache; a cold first start is slower),
before the server can answer `initialize`.

Build ahead of time if you would rather the first question be fast:

```bash
repo2graph build /path/to/project -o /path/to/project/.r2g
```

For vector-enhanced retrieval (hybrid BM25 + dense semantic search), which
auto-build does not do for you:

```bash
pip install "repo2graph[rag]"
repo2graph embed -o /path/to/project/.r2g
```

Auto-build writes only what the tools read — under `.r2g/agent/`, `chunks.jsonl`,
`nodes.jsonl`, `edges.jsonl`, `overview.md`, `stats.json` and `manifest.json`
(plus the BM25 index and build state beside them). It skips `graph.html`, `graph.graphml` and
`graph.cypher`, which cost real time and which no tool reads. Run
`repo2graph build` yourself if you want the picture too.

### Turning it off

`--no-auto-build` restores the old strict behaviour: the index must already
exist, and the server exits at startup naming the command that creates one.

```
error: no repo2graph index found at '/path/to/project/.r2g'. Build one first with: repo2graph build "/path/to/project" -o "/path/to/project/.r2g"
```

### Which directory gets indexed

Only one convention is trusted, so the server never parses a tree you did not
point it at:

| You pass | Index | Built from |
|---|---|---|
| `repo2graph-mcp /path/to/project` | `/path/to/project/.r2g` | `/path/to/project` |
| `repo2graph-mcp --out /path/to/project/.r2g` | as given | `/path/to/project` (the parent of a dir named `.r2g`) |
| `repo2graph-mcp --out /var/cache/idx/proj` | as given | nothing — auto-build is off, because that path is not a repo hint |
| `repo2graph-mcp /path/to/project --out /var/cache/idx/proj` | as given | `/path/to/project` |

## Client configuration

**The quick way:** `uvx repo2graph setup`, run in your project, indexes it and writes the Claude
Code, Cursor and VS Code configuration ([details](cli.md#setup--connect-your-coding-agents)).

Every block below uses `uvx`, so there is nothing to install first and the server
stays current. If you would rather install it once, drop the `uvx --from
"repo2graph[mcp]"` prefix and use `repo2graph-mcp` as the command directly.

### Claude Code

```bash
claude mcp add repo2graph -- uvx --from "repo2graph[mcp]" repo2graph-mcp /path/to/project
```

### Claude Desktop (`claude_desktop_config.json`)

Config file location:

- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **Linux:** `~/.config/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "repo2graph": {
      "command": "uvx",
      "args": ["--from", "repo2graph[mcp]", "repo2graph-mcp", "/path/to/project"]
    }
  }
}
```

On Windows use a forward-slash path: `"C:/path/to/project"`.

### Cursor (`.cursor/mcp.json`)

Same block, in your workspace or global `.cursor/mcp.json`.

### OpenAI Codex CLI

Add this table to `~/.codex/config.toml` or, for one trusted project, to
`.codex/config.toml` in that project. Replace `/path/to/project` with the
absolute path to the repository you want to query. See the
[Codex MCP guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)
for configuration scope and [stdio options](https://learn.chatgpt.com/docs/config-file/config-reference).

```toml
[mcp_servers.repo2graph]
command = "uvx"
args = ["--from", "repo2graph[mcp]", "repo2graph-mcp", "/path/to/project"]
```

Run `codex mcp get repo2graph` to check the command and path. Start a new
Codex session and ask, for example, “Use repo2graph's `repo_search` to find
where the CLI parses its arguments.” The [first tool call](#the-index-builds-itself)
can take longer while the index builds.

### Generic MCP clients

Any stdio client can reference it directly:

- **Command:** `uvx`
- **Args:** `["--from", "repo2graph[mcp]", "repo2graph-mcp", "/path/to/project"]`

The registry entry declares exactly this, as `runtimeHint: uvx` plus a `--from`
runtime argument — see [`server.json`](../server.json).

> **Tip:** installed rather than `uvx`-ed, the command is `repo2graph-mcp` and
> the args are just `["/path/to/project"]`. Inside a virtualenv, give the full
> path as `command` — `.venv/bin/repo2graph-mcp`, or
> `.venv\Scripts\repo2graph-mcp.exe` on Windows.

### Remote / SSE clients

For cloud agents, remote devboxes, or centralized index servers, connect over HTTP Server-Sent Events (SSE):

```json
{
  "mcpServers": {
    "repo2graph-remote": {
      "url": "http://127.0.0.1:8080/sse",
      "headers": {
        "Authorization": "Bearer your-secret-token"
      }
    }
  }
}
```

## Server options

`repo2graph-mcp --help` is the full list, and `repo2graph-mcp --version` prints
the installed version. Grouped by what they change:

**Index and cache**

| Flag | Default | What it does |
| --- | --- | --- |
| `-o`, `--out` | `<repo>/.r2g` | Index directory to serve. |
| `--no-auto-build` | off | Never build. Exit at startup unless the index already exists. |
| `--allow-foreign-index` | off | Serve an index that was not built on this machine, such as a downloaded artifact. Refused otherwise: see [the index trust model](../.github/SECURITY.md#index-trust-model). Its freshness is not checked, and replies say so. |
| `--async-build` | off | Build a missing index on a background thread and return a `task_id` immediately instead of blocking the first tool call. Poll it with `repo_build_status`. |
| `--cache-size` | `256` | Cached tool results before the least recently used is evicted. `0` disables the cache; a negative number is refused. |
| `--cache-ttl` | `60` | Seconds a cached result is served before it is recomputed. A negative number is refused. |
| `--staleness-ttl` | `0` | Seconds the working-tree check behind the stale-index note is reused, instead of re-scanning the tree on every tool call (max 300). That scan costs tens of milliseconds per call on a mid-sized repository, and over 100 ms on one of ~1,000 files; an editor that calls on every cursor move (#400) sets this. `0` checks every call. A rebuilt index is checked afresh regardless. |
| `--secret-keyword` | none | Extra keyword marking a file or path as secret, as `repo2graph build --secret-keyword` takes it. Applied to auto-builds and, at answer time, to every tool and the repo map, so an index built without it is filtered too. Repeatable. |
| `--secret-dir` | none | Extra directory name treated as secret, applied the same way. Repeatable. |

**Audit logging**

| Flag | Default | What it does |
| --- | --- | --- |
| `--audit-log` | stderr only | Append audit records to this file as well as stderr. |
| `--audit-log-level` | `errors` | `none`, `errors` or `all` — which tool calls produce a record. `errors` records every call that failed or was refused (an `isError` reply, such as a rejected path or an unknown node, as well as an exception), with its arguments. `all` also records every successful query's text. |
| `--audit-log-fsync` | off | Sync each record to disk before returning. Slower; stderr already carries every record, so this only hardens the file copy against a crash. |

**Transport and network**

| Flag | Default | What it does |
| --- | --- | --- |
| `--transport` | `stdio` | Transport protocol: `stdio` (default) or `sse` (HTTP Server-Sent Events). |
| `--host` | `127.0.0.1` | Host address to bind the SSE HTTP server to (e.g. `0.0.0.0` in containers). A non-loopback host is refused unless `--auth-token` is set. |
| `--port` | `8080` | Port for the SSE HTTP server, 1-65535. |
| `--auth-token` | none | Bearer token required to access SSE endpoints. Also read from `REPO2GRAPH_MCP_AUTH_TOKEN`. Requests without a valid bearer token are rejected with HTTP 401. Health probes `/healthz` and `/readyz` remain unauthenticated for container orchestrators. |

## Tools

| Tool | Arguments | What comes back |
|---|---|---|
| `repo_map` | none | Languages, hub files and top entry points, prefixed with a staleness note (#383) if the working tree has changed since the index was built. Stable across calls, so it caches. |
| `repo_search` | `query`, optional `k`, `hops`, `budget_tokens`, `cursor`, `repo_map`, `detail`, `path_prefix`, `lang` | Seed chunks plus their graph neighbours, each block headed `[cite: path:start-end]`. `detail: "outline"` instead lists up to 20 matches, best first, one `path:start-end name: first line` each: a few hundred tokens, for an agent that will read selectively. `path_prefix` (`src/auth/`) and `lang` (`python`) keep out code from elsewhere, linked code included. Pass `cursor` to page through further seeds ([Pagination](#pagination-389)). An unpaged reply cut to fit `budget_tokens` opens with `_note: results were cut to fit budget_tokens=N (max 12000); raise it or page with cursor="" to see the rest._` (at the maximum it names paging only). A page trimmed to fit opens with `_note: this page was cut to fit budget_tokens=N; ..._`. |
| `repo_neighbours` | `node_id`, optional `hops`, `limit`, `min_confidence`, `cursor`, `format` | A node's callers, callees, base classes, imports, tests (`TESTS`) and definitions (and, where the index has them, reference and fixture edges), with edge direction, the surest links first. A neighbour has one row, under its surest link; when the two call each other it has both a `CALLS in` and a `CALLS out` row. `min_confidence` drops `CALLS`/`TESTS` edges below it; `1.0` keeps only unambiguous ones. Pass `cursor` to page past `limit` ([Pagination](#pagination-389)). `format: "json"` returns the same rows as JSON ([below](#repo_neighbours-json-output-400)). |
| `repo_find_symbol` | `name`, or `path` and `line`; optional `kind`, `path_prefix`, `limit` | Name -> `node_id`(s), or the symbols enclosing a file position: JSON array of `{node_id, name, qualname, kind, path, start_line, end_line, lang}`. `name` may be qualified (`Index.pack_context`), a node id or a file path, as `repo_neighbours` takes it. |
| `repo_read` | `path`, optional `start_line`, `end_line`, `context` | A widened `[cite: path:start-end]` citation window, read from the index rather than the filesystem. Any span another tool cites can be widened, a file's module-level lines (imports, constants) included, unless they total under 40 characters (one `import click`): those are not indexed, and the refusal says so. |
| `repo_path_between` | `from_id`, `to_id`, optional `max_hops`, `edge_types`, `max_paths` | Bounded, bidirectional path(s) between two node_ids, with per-edge and minimum confidence. |
| `repo_blast_radius` | `node_id`, optional `max_hops`, `include_cochange`, `limit` | Reverse reachability from a node_id: callers, subclasses, importers, tests, fixture users, other dependents and co-changed files, by hop distance. |
| `repo_cache_stats` | none | JSON object with cache metrics (hits, misses, size, etc.). |
| `repo_build_status` | `task_id` | JSON object with build task status, progress, and error details ([below](#repo_build_status)). |

Wherever a `node_id` is asked for, a plain symbol name (`pack_context`,
`Index.pack_context`) or file path works too. A name that fits several symbols, or none, is an
`isError` reply naming the candidates or the closest spellings.

JSON replies carry no indentation, since the reader pays for it by the token.

The first seven answer questions about the code and exclude secrets
unconditionally. The last two report on the server itself, never read a chunk,
and are never served from the cache — a cached cache-stats or progress reading is
the one answer guaranteed to be out of date.

> **Naming note:** an earlier design for `repo_blast_radius` called it
> `repo_impact`, which at the time was taken by the PR/diff-impact tool. That
> tool has since been removed, but `repo_blast_radius` keeps its name: it
> answers a graph question ("what depends on this symbol") rather than a diff
> question, and renaming it now would break every client that already calls it.

### Notes lead a reply, in every format

Four kinds of `_note: ..._` paragraph can come before a reply's body: one for
an argument the server coerced, defaulted or ignored ([Argument bounds](#argument-bounds)),
one saying a result was cut by a limit (unpaged `repo_search` cut to fit
`budget_tokens`; `repo_find_symbol` stopping at `limit` with more matches left),
one warning that the index is stale relative to the working tree (or that
its directory was deleted under the running server, which then answers from
the copy it loaded, or that freshness was not checked because the index was not
built on this machine), and one warning that it is incomplete. The
stale-index note is added to `repo_map`, `repo_search`, `repo_neighbours`,
`repo_find_symbol`, `repo_read`, `repo_path_between`, `repo_blast_radius` and
the `repo2graph://map` resource. The seven tools lead with
`_note: this index is incomplete: ..._` when the build hit a node, edge or file
limit or kept files without symbols because their parse timed out or crashed:
an empty answer from such an index may be a gap rather than absence.

Notes count against the reply's budget: `repo_search` and paged
`repo_neighbours` hold back room for the incomplete-index and stale-index
notes, so a reply carrying them still fits `budget_tokens` (or a page's
ceiling). When the index is refreshed while the call runs, the call is run
again with room for the note saying so. A budget too small for any result
gets the "no content fit" message instead, which fits too: the minimum
leaves room for it.

They precede the body in the JSON formats exactly as they do in markdown, so a
client that calls `JSON.parse` on a whole reply fails the first time any
note appears. Parse the JSON that follows the last `_note:` paragraph instead.
The bundled VS Code extension does this in `toolText.splitNotes`.

Because that convention holds for every tool, the server states it once in the
`instructions` field of the `initialize` result rather than in each tool's
description — tool descriptions ship on every session and are kept under 800
characters each. A client that reads `instructions` has what it needs to parse
replies without reading this page. `SERVER_INSTRUCTIONS` in
`repo2graph/mcp/schemas.py` is the text; an SDK that does not accept the
keyword simply goes without it, as with `_meta`.

### Tool annotations are honest about auto-build (#292)

MCP's `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint` are
answered once, in `tools/list`, for the server's whole lifetime — there is no
per-call variant. So they can only be as honest as *this server instance*
allows:

- **An index you built, or `--no-auto-build`.** No tool
  call builds anything. Every tool is read-only, and the stdio
  server (`get_tools(auto_build=False)`, the default) says so.
- **stdio with a repo to build from and no index yet.** The first
  call to any tool but `repo_build_status` and `repo_cache_stats` runs
  `graph.build()` — parse every file, run git, write `.r2g/**` to disk —
  before it answers (`run_tool` routes those tools through
  `open_index_or_task`, which builds when nothing exists yet). Until the index
  exists, `tools/list` reports `readOnlyHint: false` for them. The same holds
  while the index is one the server built itself: a source edit makes the next
  call refresh it on disk in the background. An index built with
  `repo2graph build` is never rewritten, so it is read-only.

### Argument bounds

Every numeric argument is coerced and clamped **in the handler**, so `dispatch()`,
a direct Python caller and the stdio server all inherit the same bounds. Nothing
here raises on a bad value; a value below the minimum is raised to it, one above
the maximum is lowered to it, and a non-number (`"abc"`, `null` excepted,
non-finite) takes the default **and the reply starts with a one-line
`_note: k='abc' is not an integer; used the default 8._`** so the substitution is
visible. `budget_tokens` also treats zero or
negative as "not a budget anyone means": it takes the **default** with a note.
A positive budget below the floor is raised to it, also with a note. The floor is 256,
or more when the reply carries notes of its own (such as the stale-index note): those
are reserved on top, so e.g. `budget_tokens=100` on a stale index was raised to 323.
The same kind of note names an argument the tool does not take (and so
ignored), a string argument sent as another type, a value outside an `enum`
(`detail: "bogus"`), and a `number`, `boolean` or `array` argument of the wrong
type, each with the value that was used instead. A `query` over 4 000
characters is cut, with a note. A `lang` no indexed file has gets a note listing
the languages the index holds; common short names (`py`, `ts`, `js`, `rs`) and
any capitalisation mean the indexed language.

Token counts here are estimated at 4 characters a token, which under-counts
code against real tokenizers (a 12 000-token pack measured about 12 600 with
`cl100k`). So `repo_search` and paged `repo_neighbours` fill to a fifth below
the budget (`MCP_TOKEN_MARGIN`): a 12 000-token reply measured 10 000-10 600
`cl100k` tokens on this repository's own code. Text far denser than code (long
runs of non-Latin script) can still exceed it.

| Argument | Tool | Default | Minimum | Maximum |
| --- | --- | ---: | ---: | ---: |
| `k` | `repo_search` | 8 | 1 | 50 |
| `hops` | `repo_search`, `repo_neighbours` | 1 | 0 | 4 |
| `budget_tokens` | `repo_search` | 6 000 | 256, higher when the reply carries notes (≤ 0 → default) | 12 000 |
| `limit` | `repo_neighbours` | 20 | 1 | 50 |
| `limit` | `repo_find_symbol` | 20 | 1 | 50 |
| `line` | `repo_find_symbol` | — | 1 (below is an error) | — |
| `limit` | `repo_blast_radius` | 40 | 1 | 50 |
| `context` | `repo_read` | 0 | 0 | 500 lines |
| output (chars) | `repo_read` | — | — | 20 000 |
| `max_hops` | `repo_path_between` | 6 | 1 | 8 |
| `max_paths` | `repo_path_between` | 3 | 1 | 10 |
| nodes visited | `repo_path_between` | — | — | 4 000 (both frontiers combined) |
| `max_hops` | `repo_blast_radius` | 3 | 1 | 6 |
| nodes visited | `repo_blast_radius` | — | — | 4 000 per section |
| `query` (length) | `repo_search` | — | — | 4 000 chars |
| `node_id` (length) | `repo_neighbours`, `repo_path_between`, `repo_blast_radius` | — | — | 2 000 chars |
| `path` (length) | `repo_read` | — | — | 2 000 chars |
| `task_id` (length) | `repo_build_status` | — | — | 200 chars |
| rows reachable by paging | `repo_neighbours` | — | — | 1 000 |
| seed candidates reachable by paging | `repo_search` | — | — | 600 ranked chunks |

`repo_neighbours`, `repo_find_symbol`'s results, `repo_path_between` and
`repo_blast_radius` all take/return ids in the same shape the rest of the
project uses: `file:<path>`, `sym:<path>::<qualname>`, `dir:<path>`. Hand any
of them something else and it says so instead of returning nothing.

`repo_path_between`'s hop and visited-node ceilings are deliberately their own
constants, not a reuse of `repo_search`/`repo_neighbours`'s
`MCP_MAX_HOPS` (4) — a bidirectional path search does roughly `max_hops / 2`
layers of real work on each side, not `max_hops` deep on one, so the same
number does not mean the same cost.

### Errors are flagged, not just worded

A call the server cannot answer — a missing `query` or `node_id`, a `node_id`
that is not in the graph, an unknown tool name, a `repo_build_status` with no or an
unknown `task_id` (or on a server without `--async-build`, whose error body is
still the JSON object below) — still comes back with a sentence saying what went wrong and how to fix
it, but the result carries **`isError: true`** so a client can tell it from a
real (possibly short) answer. This holds on the stdio server and on the HTTP
transport. An empty result is never
used to mean "error".

### Pagination (#389)

`repo_search` and `repo_neighbours` take an optional string `cursor`. Paging is
**opt-in**: a call without `cursor` (or with `cursor: null`) returns the
unpaged answer and never a continuation. An unpaged `repo_search` cut to fit
its budget leads with a note saying so, and that note names paging as the way
to see the rest.

- **Start** with `cursor: ""`. That is the first page.
- **Continue** while the reply's last line is `next_cursor: <token>` — a blank
  line, then that literal prefix and an opaque token with no spaces. Call the
  same tool again with `cursor: "<token>"` and the same `query`/`node_id` and
  `hops`. The token is also returned as `_meta.nextCursor` on the
  `CallToolResult`, for clients that read structured metadata.
- **Stop** when a page has no `next_cursor:` line: that was the last page.

What a page is:

| Tool | One page | Free to change between pages |
| --- | --- | --- |
| `repo_neighbours` | The next `limit` rows (max 50) of one deterministic walk. Pages are disjoint and together list every neighbour, up to 1 000. The header says which rows it holds: `neighbours of X (rows 51-60):`. | `limit` |
| `repo_search` | The next `k` seeds (max 50) of a fixed 600-candidate ranking, with their graph neighbours, cut at the first seed that does not fit the budget — that seed opens the next page rather than being dropped. A seed too large for a whole page's budget can never fit, so it is stepped over with a note saying to raise `budget_tokens`. When paging, the repo map is only on the first page; unpaged, it is added only when the code leaves room. A later page never repeats an earlier page's seeds. | `k`, `budget_tokens` |

Every page is held to the same ceilings as an unpaged reply: `limit` ≤ 50
rows, `k` ≤ 50, and at most `budget_tokens` (itself ≤ 12 000) tokens with the
`next_cursor:` line included. Paging adds pages; it never makes one bigger.

Two deliberate differences from the unpaged answer: an unpaged
`repo_neighbours` shows up to `limit` direct neighbours, sharing the rows between callers,
callees, base classes, imports and tests, and ends by counting what it left out, while paging
walks every edge in one fixed order; and an unpaged `repo_search` may pack a later, smaller
seed after skipping one that did not fit, while a page stops at that seed.

The token is self-contained and signed (HMAC under a key drawn when the server
starts), so the server keeps no paging state at all. It is refused, with a
`isError: true` reply saying what to do, when it:

- comes from an earlier build of the index — `index was rebuilt; re-run the
  query without cursor`;
- was altered, is not a cursor at all, or came from another server process
  (cursors do not survive a restart);
- belongs to a different tool, `query`/`node_id` or `hops`;
- is older than 10 minutes.

Re-run the call with `cursor: ""` to start over. Paged replies are not served
from the result cache, since each carries a freshly issued token.

### `repo_find_symbol`

**Purpose:** Look up a symbol or file's `node_id` by name -- the lookup an agent
that already knows a name (from a traceback, a grep, a review comment) needs
before it can call `repo_neighbours`, `repo_read`, `repo_path_between` or
`repo_blast_radius`, with no `repo_search` round trip.

**Input parameters:**

| Parameter | Type | Meaning |
|---|---|---|
| `name` | string | Symbol or file name to look up (e.g. `"validate_token"`), a qualified name (`"Index.pack_context"`), a node id or a repo-relative file path. Required unless `path` and `line` are given. |
| `kind` | string (optional) | Node `kind` filter (e.g. `"function"`, `"class"`, `"method"`), case-insensitive. Methods are `method` in every language but Lua; `"function"` also admits methods, and `"method"` also admits a `function` whose qualname is dotted (`User.login`). |
| `path_prefix` | string (optional) | Only node ids whose path starts with this prefix (a leading `./` and `\` separators are normalised). |
| `path` | string (optional) | Only nodes in exactly this repo-relative file (a leading `./` and `\` separators are normalised). |
| `line` | integer (optional) | With `path`: only the nodes whose span contains this 1-based line. |
| `limit` | integer (optional) | Maximum candidates returned (default 20, clamped 1-50). |

**Lookup by position (#400).** `path` + `line` answers "which symbol is the
cursor in": every symbol in that file whose `start_line`-`end_line` span
contains the line, **innermost first** (a method before its class), then the
file node itself, which contains every line -- so a line outside every symbol
returns just the file. `name` may then be omitted; given, it narrows the
enclosing set. A `line` below 1 or not a number, or a `line` without `path`,
is an `isError` result; a file that is not indexed (or is secret-excluded)
returns `[]`. This is what the [VS Code extension](../editors/vscode/README.md)
calls on every cursor move.

**Matching order** (the same precedence `_boost_identifiers` uses for BM25
identifier boosting): an exact name match first; if none, a case-insensitive
match; if still none, a match on the last `::`/`.`-separated segment of a
symbol's qualname; if still none, and the name holds a `.`, `/` or `::`, it is
resolved as `repo_neighbours` resolves a `node_id` (a qualified name, a node id
or a file path). Whichever tier produces a hit is the tier returned -- an
ambiguous name returns *every* candidate in that tier, with its path, so the
caller disambiguates rather than the server guessing. A name matching nothing
returns `[]`, not an error, led by a `_note:` with the closest names when there are any.
Secret-excluded paths never appear.

**Output:** JSON array of `{node_id, name, qualname, kind, path, start_line, end_line, lang}`.
When more matches exist than `limit` returned, the array is led by
`_note: more matches exist than the N shown. Raise limit (max 50) or narrow with
kind, path_prefix or path._`; the array itself keeps the same shape.

### `repo_neighbours` JSON output (#400)

`format: "json"` (default `"markdown"`) returns the rows the markdown lists, in
the same order, as one object -- for a program, such as an editor, that has to
jump to each neighbour rather than read about it:

| Field | Meaning |
|---|---|
| `node` | The node asked about: `{node_id, type, name, qualname, kind, path, start_line, end_line, lang}`. |
| `neighbours` | One object per row: `edge` (`CALLS`, `DEFINES`, ...), `direction` (`in`/`out`), the neighbour's own fields as in `node`, `via` (the node the edge was followed from), `at` (where the edge is written, `path:line`, or `null`), `confidence`, `candidate_count` and `count` (each `null` when the edge has none). |
| `cochange` | Files historically edited with the node's file, `{node_id, path, count}`, most frequent first, at most `limit`. A symbol has no `CO_CHANGE` edge of its own -- history is per file -- so this is how a symbol's caller gets it in the same call. Paged calls repeat the same list on every page. |
| `cochange_truncated` | `true` when the node's file has more co-changed files than `cochange` lists (more than `limit`). Paging does not reach them; raise `limit` (max 50). |
| `truncated` | Unpaged: `true` when there are more neighbours than rows. Paged: `true` on every page when the walk was cut at the 1 000-row paging ceiling, so a client knows from the first page that paging will not reach every neighbour. Rows on later pages are reached through `next_cursor`, not this flag. It never covers `cochange`, which has its own flag. |
| `hops` | The hop count the walk used, after clamping: `hops=99` reports `4`. |
| `counts` | Unpaged calls only: how many direct neighbours there are of each kind, e.g. `{"CALLS in": 146}`. |
| `next_cursor` | Paged calls only: the token for the next page, or `null` on the last. It is a field rather than the trailing `next_cursor:` line, which would stop the reply parsing as JSON; `_meta.nextCursor` carries it too. |

Notes the server adds (an argument it defaulted, the stale-index warning)
still lead the reply as `_note: ..._` paragraphs before the JSON, as they do
for every JSON tool — see [Notes lead a reply](#notes-lead-a-reply-in-every-format).
Secret-excluded nodes never appear.

### `repo_read`

**Purpose:** Widen a `[cite: path:start-end]` citation -- the anchor every
other tool's output is built around -- with no filesystem access. Read from
`chunks.jsonl`, not disk: those chunks have passed secret-path exclusion, the
filesystem has not, and a served index may have no source tree beside it at all
(the `graph` branch / GitHub Action artifact case). This is what makes the tool
correct when the index is all you have.

Content redaction is applied **at serve time**, to the lines actually returned,
exactly as `repo_search` gets it from `Index._served`. Build-time redaction
cannot be relied on here: `--secret-policy off` and `warn-only` deliberately
store the text unredacted, and this tool previously handed that straight back
while `repo_search` over the same bytes redacted it. If the index manifest
cannot be read, the tool redacts rather than guessing.

**Input parameters:**

| Parameter | Type | Meaning |
|---|---|---|
| `path` | string (required) | Repo-relative path, as it appears in a `[cite: path:start-end]` header (a leading `./` and `\` separators are normalised). Absolute paths and any `..` segment are refused outright, not normalised. |
| `start_line` | integer (optional) | First line to read (default 1). |
| `end_line` | integer (optional) | Last line to read (default: `start_line`). |
| `context` | integer (optional) | Extra lines of context on each side of `[start_line, end_line]` (default 0, clamped 0-500). |

**Output:** a `### [cite: path:start-end]` header (matching the rest of the
surface) plus the text, bounded to 20 000 characters, notes included, and cut
at a line boundary if it would exceed that.

A span only partly covered returns each covered stretch under its own citation, with a
`_note:` saying the rest is missing. One not covered at all is an error rather than
a fall-back to disk: a path the index does not hold says so, and lines of an indexed
file that hold no indexed source (blank lines, or the under-40-character residual
case of [the invariants](../.github/CONTRIBUTING.md#architecture--os-compatibility-invariants))
list the line ranges the file does have.

`file_residual` chunks, a file's module-level lines (imports, constants) left
after every symbol was carved out, are served too, so their citations can be
widened like any other. Such a chunk concatenates *non-contiguous* lines, so
each line is placed by the rule that built it: the residual's k-th line is the
k-th line of its span that no symbol of the file covers. When the counts do not
agree, that chunk's lines are not served at all rather than risk a wrong line.

### `repo_path_between`

**Purpose:** Answer "how does X reach Y" -- the one question a graph is
uniquely better at than grep, and the gap the project's own README comparison
table used to concede to other tools. Runs a bounded, **bidirectional** BFS
over the same `index.adj` structure `repo_neighbours` reads, so the real work
is roughly `max_hops / 2` layers deep on each side rather than `max_hops` deep
on one.

**Input parameters:**

| Parameter | Type | Meaning |
|---|---|---|
| `from_id` | string (required) | Starting graph node id. |
| `to_id` | string (required) | Target graph node id. |
| `max_hops` | integer (optional) | Maximum path length in hops (default 6, clamped 1-8). |
| `edge_types` | array of string (optional) | Edge types to traverse (default `["CALLS", "DEFINES", "IMPORTS"]`). A single string is one type; a name that is not an edge type is dropped with a note. `CO_CHANGE` is a statistical correlation, not a call or definition path, and is only followed when named here explicitly. |
| `max_paths` | integer (optional) | Maximum distinct paths returned (default 3, clamped 1-10). |

**Output:** JSON with `from`, `to`, `max_hops`, `edge_types`, `truncated`, and
`paths` -- an array of paths, each an ordered array of
`{node_id, path, start_line, end_line, via_edge, confidence}` (the first step
of every path carries `via_edge: null, confidence: null`; every step after it
names the edge that reached it, e.g. `"CALLS out"`, and that edge's
`confidence`). A top-level `min_confidence` array gives the minimum confidence
along each returned path, in the same order -- a chain resting on a
1-of-3 ambiguous call reads visibly weaker than an exact one.

Two ids that exist but share no path within `max_hops` return `paths: []` and
a `message` explaining that, distinctly from an id that is not in the graph at
all (an `isError` result naming which one). `truncated: true` means the
answer is incomplete; the flag alone does not say why:

- **`paths` is empty:** the bidirectional search gave up after visiting 4 000
  nodes across both frontiers before finding a meeting point -- distinct from
  simply running out of hops, which is the ordinary "no path" case.
- **`paths` is not empty:** the paths returned are usable, but there may be
  more of the same length. Either more existed than `max_paths` kept (raise it,
  up to 10), or the 4 000-node limit was reached in the same step that found
  them, so that step was only partly explored (raising `max_paths` won't help).

### `repo_blast_radius`

**Purpose:** Reverse reachability from a `node_id` -- what would break if it
changed. This is the tool the shipped Kubernetes example flow *"What is the
impact radius of changing the scheduler?"* deserved and did not have: the
reverse of `repo_neighbours`' one hop in both directions, specifically the
reverse *closure*, by hop distance.

> Named `repo_blast_radius` rather than `repo_impact` because that name
> belonged to the PR/diff-impact tool, since removed -- see the naming note
> near the top of this page.

**Input parameters:**

| Parameter | Type | Meaning |
|---|---|---|
| `node_id` | string (required) | Graph node id to analyze (e.g. from `repo_find_symbol` or a `repo_search` citation). |
| `max_hops` | integer (optional) | Reverse-closure depth (default 3, clamped 1-6). |
| `include_cochange` | boolean (optional) | Include historically co-edited files (default `true`). The strings `"true"` and `"false"` (any case) are read as booleans; anything else uses the default and says so in a leading `_note:`. |
| `limit` | integer (optional) | Maximum rows per section (default 40, clamped 1-50). |

**Output fields:**

| Field | Meaning |
|---|---|
| `callers` | Reverse `CALLS` closure -- callers, callers of callers, etc. -- each `{node_id, path, start_line, end_line, hop, confidence}`. `confidence` is that of the weakest edge on the way: below 1.0 the row is a guess. |
| `subclasses` | Reverse `INHERITS` closure: subclasses, and their subclasses. |
| `importers` | Reverse `IMPORTS` closure on the node's *containing file*: files that import it, directly or transitively. |
| `tests` | Tests with a `TESTS` edge to the node: they reach it through at most 2 calls. Reachability, not assertion. |
| `fixture_users` | pytest tests and fixtures that receive or name the node (`USES_FIXTURE`, `--framework-edges`), or a fixture among its callers and subclasses; followed through fixtures that use fixtures. |
| `injected_by` | Symbols that declare the node, or one of its callers or subclasses, as a dependency (`INJECTS`), transitively. |
| `routes` | Routes served by the node or by one of its callers (`ROUTES_TO`). |
| `readers`, `writers` | Symbols that read, or assign, the node itself (`READS`/`WRITES`, `--reference-edges`). Their own callers are not followed. |
| `referenced_by` | Symbols naming the node in a type annotation (`REFERENCES`); direct only. |
| `models` | Model classes with a relation to the node (`MODELS`); direct only. |
| `cochange` | Files historically edited alongside this one, `{path, count}`, sorted by count. Omitted (`[]`) when `include_cochange` is `false`. Kept visually separate from the sections above because it is correlation the AST cannot see, never a call/definition/import edge. |
| `summary` | `{files_affected, symbols_affected, max_hop_reached, truncated}`. |

The sections from `tests` to `models` are present only when they hold a row, and
each of their rows also has `via`, the node it depends through. `symbols_affected`
and `files_affected` count every section.

Every section is its own bounded reverse walk (up
to 4 000 visited nodes and `limit` rows), so a hub symbol that would reach
most of the graph reports `summary.truncated: true` rather than a partial set
presented as complete. `exclude_secrets` is unconditional, as everywhere else.

### `repo_cache_stats`

**Purpose:** Retrieve runtime diagnostic counters for the tool result cache. An agent calls this to inspect cache efficiency or debug server performance.

**Input parameters:** none (empty object).

**Output fields:**

| Field | Type | Meaning |
|---|---|---|
| `enabled` | boolean | Whether the cache is active (`max_size > 0` and `ttl > 0`). |
| `hits` | integer | Number of successful cache lookups. |
| `misses` | integer | Number of lookups for items not in the cache or expired. |
| `size` | integer | Current number of entries in the cache. |
| `max_size` | integer | Maximum number of entries before eviction. |
| `ttl_s` | integer | Time-to-live for a cached entry, in seconds. |
| `evictions` | integer | Number of entries removed to make room for new ones. |
| `hit_rate` | float | Ratio of hits to total lookups (e.g. `0.75`). |

**Example:**

Call: `repo_cache_stats()`

Result:
```json
{
  "hits": 12,
  "misses": 4,
  "size": 4,
  "max_size": 256,
  "ttl_s": 60,
  "evictions": 0,
  "hit_rate": 0.75,
  "enabled": true
}
```

### `repo_build_status`

**Purpose:** Query progress and status of an asynchronous background index build started with the `--async-build` flag.

**Input parameters:**

| Parameter | Type | Meaning |
|---|---|---|
| `task_id` | string (required) | The opaque handle returned by a previous tool call that initiated the background build. |

**Output fields:**

| Field | Type | Meaning |
|---|---|---|
| `task_id` | string | The requested task ID. |
| `status` | string | Current state: `"building"`, `"ready"`, `"failed"`, or `"unknown"`. |
| `progress_pct` | integer | Estimated completion percentage (1-100); held at 99 until the build finishes. |
| `eta_s` | integer \| null | Estimated seconds remaining; `null` once the build has run past its estimate. |
| `overrun_s` | integer \| null | Seconds the build has run past its estimate, or `null` while within it. A late build (the last phase writes the index and can take tens of seconds on a large repository) is still running, not stuck. |
| `error` | string \| null | Human-readable failure message if status is `"failed"`. |
| `progress_is_estimated` | boolean | Always `true`, indicating progress is an estimate based on file count. |

A missing or unknown `task_id`, or a server started without `--async-build`,
returns the same JSON shape (`status: "unknown"` and an `error` sentence) with
`isError: true` -- there is no build to report, which is not a status.

**Example sequence:**

1. Call `repo_map()` while the server is running with `--async-build` and no index exists.
2. The server responds with a message indicating a build started:
   ```text
   the index for this repository is still being built. Call repo_build_status with task_id '8d7f3e2a-...' to check; roughly 12s remaining (15% done, estimated).
   ```
3. Call `repo_build_status(task_id="8d7f3e2a-...")`.
4. Result:
   ```json
   {
     "task_id": "8d7f3e2a-...",
     "status": "building",
     "progress_pct": 45,
     "eta_s": 8,
     "error": null,
     "overrun_s": null,
     "progress_is_estimated": true
   }
   ```

## Resources and prompts

Besides tools, the server offers the index's stable documents as **resources**,
so a client can attach them once instead of paying for them in every tool result:

| URI | Type | What it is |
| --- | --- | --- |
| `repo2graph://map` | `text/markdown` | The repository map, the same text `repo_map` returns |
| `repo2graph://stats` | `application/json` | `stats.json`: graph shape and quality counters |
| `repo2graph://manifest` | `application/json` | `manifest.json`: schema version, build id, what each artifact holds |

None of them carries source text. A resource read is written to the audit log
like a tool call (`resources/read`). All three are listed before an auto-built
index exists; reading one then is an error that says so, and a tool call starts
the build. An unknown URI, or a prompt that is unknown or missing an argument, is
a JSON-RPC `-32602` (invalid params) error carrying the reason.

**Prompts** name the tools for four common questions, for clients that offer
prompts to the user: `explain-symbol` (`symbol`), `trace-flow` (`source`,
`target`), `what-breaks` (`symbol`) and `orient`.

## Three promises the server keeps that the CLI leaves to you

- **Secrets are excluded, always.** A tool an agent calls unattended never returns
  a chunk from a path that looks like a credential store. On the CLI, `query` and
  `rag` exclude them by default too, but `--include-secrets` turns that off; the
  MCP server has no such switch.
- **Output is hard-bounded.** `repo_search` clamps whatever budget it is given to
  at most 12 000 tokens and re-measures the rendered result before returning it
  (counted at 4 characters a token and filled a fifth short of the budget, so a
  real tokenizer's count stays under it on code; see [Argument bounds](#argument-bounds)),
  and `repo_neighbours` lists at most 50 rows however large a `limit` it is
  handed — appending `... (truncated at <limit> neighbours)` when it cuts. No
  single call can eat a context window.
- **Work is hard-bounded.** `k` is capped at 50 and `hops` at 4. One call sits on
  the server's only event loop, so an argument that costs minutes would freeze
  every client, not just the one that sent it.

No LLM call is made by the server itself, and the `mcp` package is an optional
extra: without it the CLI, the Action and the Python API are all unaffected.

### Freshness

An index the server built itself (or `repo2graph setup` did) keeps itself current: a tool call
that finds changed files answers from the index it has, says so in a `_note:`, and rebuilds on a
background thread, at most once every 10 seconds. If that rebuild fails, the reply carries the
stale-index warning instead until one succeeds. An index you built with `repo2graph build` is
never rebuilt for you, because that would drop the formats you chose; that includes one `setup`
made that you have since built again yourself.

Beyond that, the server does not watch the filesystem. It compares the index
against the working tree (per-file sha256 from `index.state.json`, same signal
`repo2graph index-status` uses) and prepends a `_note:` line when they
have diverged -- `repo_map` and the six tools listed under
[Notes lead a reply](#notes-lead-a-reply-in-every-format) -- but that check
only *runs* when one of them is called, and `--staleness-ttl` can reuse its
answer for up to 300 seconds. Answers from a stale graph are still served in
the meantime: a
`[cite: path:start-end]` citation from a stale index names real lines that
may hold different code. Treat a staleness note as "rebuild before trusting
citations," and `repo2graph index-status -o <out>` for the full diff of what
changed.

## Per-client setup

### Claude Code setup

The first-supported client. Everything here is verified against Claude Code's
`claude mcp` command and the stdio server in `repo2graph/mcp/`.

- [Install](#install-in-claude-code)
- [Verify it worked](#verify-it-worked-in-claude-code)
- [The nine tools](#the-nine-tools)
- [First questions worth asking](#first-questions-worth-asking)
- [Telling the agent how to use it](#telling-the-agent-how-to-use-it)
- [Troubleshooting](#troubleshooting-claude-code)
- [What not to rely on](#what-not-to-rely-on)

---

#### Install in Claude Code

One command. `--` separates Claude Code's flags from the server's.

```bash
claude mcp add repo2graph -- uvx --from "repo2graph[mcp]" repo2graph-mcp /absolute/path/to/project
```

Three details account for most failed setups. `repo2graph doctor` checks the SDK
and launcher half (the `[mcp]` extra); it does not read your client's config, so the
path and JSON are yours to check:

| Detail | Why it matters |
|---|---|
| `--from "repo2graph[mcp]"` | Without the `[mcp]` extra the server has no SDK to start against. `uvx --from repo2graph repo2graph-mcp` installs and then exits telling the client to install an SDK, which the client reports only as "server failed to start". |
| An **absolute** path | MCP clients launch servers from an unspecified working directory. A relative path resolves somewhere you did not mean (`repo2graph setup` nonetheless writes `.` for Claude Code, a project-scoped `.mcp.json`, and `${workspaceFolder}` for Cursor and VS Code). |
| Valid JSON, if editing a config file by hand | A trailing comma also surfaces as "server failed to start", with no mention of JSON. |

### Scope

`claude mcp add` defaults to local (this project only). To make it available
across projects:

```bash
claude mcp add --scope user repo2graph -- uvx --from "repo2graph[mcp]" repo2graph-mcp /absolute/path/to/project
```

A user-scope server is pinned to **one** repository path. If you work across
several repositories, add one server per repo with distinct names
(`repo2graph-api`, `repo2graph-web`) rather than trying to make one serve all
of them — the server indexes the path it was given.

### If you installed with pip instead of uv

```bash
pip install "repo2graph[mcp]"
claude mcp add repo2graph -- repo2graph-mcp /absolute/path/to/project
```

### No pre-build needed

The server builds its own index on the first tool call if one does not exist.
On a large repository that first call takes as long as a build would
(see [benchmarks](architecture.md): 34s for Django's 5,629 files), and the
client may time it out. Two ways to avoid that:

```bash
### Build ahead of time
repo2graph build /absolute/path/to/project -o /absolute/path/to/project/.r2g

### Or let the server build in the background and poll
claude mcp add repo2graph -- uvx --from "repo2graph[mcp]" repo2graph-mcp /path --async-build
```

With `--async-build` the first call returns a task id; `repo_build_status`
reports progress. Use `--no-auto-build` if you would rather the server refuse
than build unasked.

#### Verify it worked in Claude Code

```bash
claude mcp list
```

Then, in Claude Code:

> Use repo_map to summarise this repository.

If that returns languages and hub files, the wiring is good. If anything is
off, one command tells you which of the three failure modes you hit:

```bash
repo2graph doctor .
```

Its **MCP Server** check runs the same SDK preflight the server runs at startup
and reports whether `repo2graph-mcp` is on `PATH`, so a missing `[mcp]` extra is
legible. It does not read your client's config file: a relative path or invalid
JSON there is not reported.

#### The nine tools

| Tool | Use it for | Bounds |
|---|---|---|
| `repo_map` | orientation: languages, hub files, entry points | — |
| `repo_search` | "where is X handled?" — BM25 seeds expanded one hop through the graph | `k` ≤ 50, `hops` ≤ 4, budget ≤ 12,000 tokens (default 6,000) |
| `repo_neighbours` | "what calls this?" — from a symbol name or `node_id` | `hops` ≤ 4, `limit` ≤ 50 |
| `repo_find_symbol` | name → `node_id`, when you already know what you're looking for | `limit` ≤ 50 |
| `repo_read` | widen a `[cite: path:start-end]` citation into more source lines | `context` ≤ 500 lines each side |
| `repo_path_between` | "how does X reach Y" — a bounded, bidirectional path search | `max_hops` ≤ 8, `max_paths` ≤ 10 |
| `repo_blast_radius` | reverse reachability from a `node_id` — what depends on it | `max_hops` ≤ 6, `limit` ≤ 50 |
| `repo_cache_stats` | diagnostics: cache hits/misses | — |
| `repo_build_status` | progress of an `--async-build` index | — |

Every numeric argument is clamped **in the handler**, so a model that asks for
`hops: 99` gets 4 rather than an error or a 200,000-character reply. Every tool
that reads repository content passes `exclude_secrets=True` unconditionally: a
human running the CLI can choose to see a `.env`, an agent tool returning one
is a different class of problem.

`repo_find_symbol`, `repo_read`, `repo_path_between` and `repo_blast_radius`
were added after the first five (`repo_map`, `repo_search`, `repo_neighbours`,
`repo_cache_stats`, `repo_build_status`) to close round-trips the first set left an
agent doing by hand: looking up a `node_id` by name instead of a `repo_search`
detour, widening a citation without touching the filesystem, tracing a call
chain between two known symbols, and reverse-closure "what breaks if I change
this" in one call instead of walking `repo_neighbours` repeatedly.

### The output is markdown, not JSON

Every tool returns a string. There is no per-result `path` field to parse — the
citation is in the text, in a stable form:

```
- CALLS in: `check_git` (repo2graph/doctor.py:202) [sym:repo2graph/doctor.py::check_git]  -- at repo2graph/doctor.py:206
```

Three things in that line, and the distinction matters:

- `(repo2graph/doctor.py:202)` — where the **neighbour** is defined.
- `[sym:...]` — the node id, which is the argument for the next
  `repo_neighbours` call.
- `-- at repo2graph/doctor.py:206` — where the **call is written**. For "what
  calls this", this is the line you actually want to open.

An edge repo2graph is unsure of says so:

```
- CALLS out: `ResultCache.get` (repo2graph/cache.py:146) [sym:...]  -- at .github/scripts/summary.py:114, AMBIGUOUS 0.067 of 3 candidates
```

That is a `.get()` on a dictionary that matched three methods named `get`.
Treat an `AMBIGUOUS` edge as a lead, not a fact.

#### First questions worth asking

Paste any of these into Claude Code once the server is connected. They are the
same five the bundled `repo2graph demo` answers, so you can see each one
working on a fixture before trying it on your own code.

| Ask | What the graph adds over a text search |
|---|---|
| `Where is authentication enforced?` | the guard itself, plus the routes that call it |
| `What calls <function>?` | CALLS edges into it, each with a confidence score |
| `What tests cover <module>?` | IMPORTS edges from the test module back to the code under test |
| `What would be affected by changing <api>?` | the definition, then its direct callers from the CALLS edges into it (`repo_neighbours`) |
| `Trace <a request> from route to persistence.` | a path across modules, each block cited to file and line |

```bash
uvx repo2graph demo    # watch all five answered, no repo needed
```

#### Telling the agent how to use it

Adding the server makes the tools available; it does not tell the agent when to
prefer them. A short `CLAUDE.md` block does, and it is the difference between
an agent that uses the graph and one that keeps grepping:

```markdown
#### Code navigation

Use the repo2graph MCP tools before grep:

- `repo_search` for any question about the code; add `detail: "outline"` just to locate it.
- `repo_neighbours` for "what calls this", `repo_blast_radius` for "what would this break" — pass
  the symbol's name, or the `[sym:...]` id from a previous result.
- Cite the `path:line` from the tool output in your answer. If a tool marks an
  edge `AMBIGUOUS`, say so rather than asserting the target.
- An absent edge is not proof of an absent call: dynamic dispatch, reflection
  and DI containers produce no edges. Fall back to grep for those.
```

That last line matters more than it looks. Without it, an agent that trusts the
graph completely will confidently report "nothing calls this" about a function
reached through a plugin registry.

#### Troubleshooting Claude Code

| Symptom | Likely cause | Check |
|---|---|---|
| "server failed to start" | missing `[mcp]` extra, or invalid JSON in the config | `repo2graph doctor .` → MCP Server |
| Tools listed but return nothing | the server's path argument does not exist, or is relative | `repo2graph index-status -o .r2g` names the index the server would open |
| First call times out | auto-build on a large repo | pre-build, or add `--async-build` |
| Answers cite code you deleted | stale index | `repo2graph index-status -o .r2g` |
| Answers are vague and repetitive | generated code dominating retrieval | rebuild with `--exclude-group generated,vendor`; `--exclude-group help` lists them, and `repo2graph explain-path <path>` says why one file is in or out |
| A whole language returns no symbols | grammar not loading | `repo2graph doctor .` → Tree-sitter Grammars |

Still stuck? `repo2graph bug-report --category answer-unhelpful` assembles a
bundle that is safe to paste into a public issue: no file content, no
environment variable values, no absolute paths, and no file paths at all unless
you pass `--include-paths`.

#### What not to rely on

- **Completeness of callers.** Call resolution is name-based. Across the fourteen
  gallery repositories in [`examples/`](../examples/README.md), 10%–25% of `CALLS`
  edges are ambiguous ([limitations](architecture.md)). No edge does not prove no call.
- **Freshness.** The index is a snapshot and nothing watches the filesystem.
  The server rebuilds when the index is missing, or stale if it
  [built it itself](#freshness).
- **Generated code being marked.** It is indexed exactly like hand-written
  code.
- **The graph as a substitute for running the code.** An edge says a name
  resolves; it does not say the line executes.

Full list: [architecture.md](architecture.md).

#### See also (Claude Code)

- [Cursor](#cursor-setup) — the same server, different config file
- [docs/architecture.md](architecture.md) — what `confidence` and `evidence` mean

### Cursor setup

The second-supported client. Same server, same nine tools, same output — the
differences are the config file, the scope model, and how Cursor decides to call
a tool.

Read [Claude Code](#claude-code-setup) first if you have not: the tool reference,
the five starter questions and the "what not to rely on" list are there and are
not repeated here.

- [Install](#install-in-cursor)
- [Verify it worked](#verify-it-worked-in-cursor)
- [What differs from Claude Code](#what-differs-from-claude-code)
- [Telling Cursor when to use it](#telling-cursor-when-to-use-it)
- [Troubleshooting](#troubleshooting-cursor)

---

#### Install in Cursor

Cursor reads MCP servers from a JSON file. Project scope:

**`.cursor/mcp.json`** in the repository root

```json
{
  "mcpServers": {
    "repo2graph": {
      "command": "uvx",
      "args": ["--from", "repo2graph[mcp]", "repo2graph-mcp", "/absolute/path/to/project"]
    }
  }
}
```

For every project, use `~/.cursor/mcp.json` with the same block — but note that
the path argument pins the server to one repository, so a global entry is only
useful if you mostly work in one codebase. Otherwise prefer project scope, one
entry per repo.

The same three failure modes as any MCP client apply, and are worth repeating
because Cursor surfaces all of them as the same red dot:

- `--from "repo2graph[mcp]"`, not `--from repo2graph` — without the extra the
  server exits asking for an SDK.
- An **absolute** path, or `${workspaceFolder}`. Cursor launches servers from an
  unspecified working directory, so a bare relative path is unreliable.
- Valid JSON. A trailing comma in `.cursor/mcp.json` is the single most common
  cause of "server failed to start".

`repo2graph doctor .` checks only the first (the SDK); it does not read
`.cursor/mcp.json`.

### If you committed `.cursor/mcp.json`

An absolute path in a committed config is wrong for every other contributor —
and on a public repo it leaks your directory layout. Either:

- add `.cursor/mcp.json` to `.gitignore` and let each contributor point it at
  their own checkout, or
- commit it with a placeholder path and a line in `CONTRIBUTING.md` telling
  people to substitute theirs.

Cursor and VS Code expand `${workspaceFolder}` to the opened folder, so the
repo-relative form `"${workspaceFolder}"` is safe to commit; it is what
`repo2graph setup --client cursor` writes.

#### Verify it worked in Cursor

Cursor Settings → MCP should list `repo2graph` with its tools. Then in the chat
panel, with Agent mode on:

> Use repo_map to summarise this repository.

If the tool list is empty, the server did not start. If the tools are listed but
calls return nothing, the path argument is the usual cause — check it against the
folder you opened; `repo2graph doctor .` does not validate it.

#### What differs from Claude Code

| | Claude Code | Cursor |
|---|---|---|
| Config | `claude mcp add` (CLI) | `.cursor/mcp.json` (hand-edited) |
| Scope | `--scope local` / `user` / `project` | project file, or `~/.cursor/mcp.json` |
| Tool invocation | reliably calls tools described in `CLAUDE.md` | needs Agent mode; a plain chat turn may not call tools at all |
| Steering file | `CLAUDE.md` | `.cursor/rules/*.mdc` |
| Visible failure | names the server and error | a red dot in Settings → MCP |

The practical consequence: **Cursor needs more explicit steering.** Claude Code
will follow a prose instruction in `CLAUDE.md` to prefer a tool; Cursor's
built-in codebase search is good enough that, without a rule, it will often
answer from its own index and never call repo2graph at all. That is not a
defect in either tool — but it means the rules file below is load-bearing here
in a way the `CLAUDE.md` block is not.

#### Telling Cursor when to use it

**`.cursor/rules/repo2graph.mdc`**

```markdown
---
description: Prefer repo2graph's graph tools for call-relationship questions
alwaysApply: true
---

Cursor's own codebase search is good at "find text like X". It does not model
call relationships. For those, use the repo2graph MCP tools:

- "what calls this" / "what would break if I change this" -> `repo_neighbours`,
  passing the symbol's name.
- "where is X handled" -> `repo_search`. It returns cited source, not file paths.
- Blast radius of a symbol -> `repo_blast_radius`, which walks the reverse
  closure of a node. There is no diff-level tool: that surface was removed.

Quote the `path:line` from the tool output. If the output marks an edge
`AMBIGUOUS`, report it as uncertain rather than asserting the target.

An absent edge is not proof of an absent call: dynamic dispatch, reflection and
DI containers produce no edges. Use Cursor's own search for those.
```

The division of labour that works: **Cursor's semantic search for "find me
something like this", repo2graph for "what is connected to this".** Framing the
rule as a split rather than a replacement gets it followed more often, and it is
also the honest description — `repo_search` runs BM25 as its first step and does
not claim to beat an embedding index at fuzzy recall.

#### Troubleshooting Cursor

Everything in the [Claude Code troubleshooting table](#troubleshooting-claude-code)
applies. Cursor-specific:

| Symptom | Cause | Fix |
|---|---|---|
| Tools listed, never called | no rules file, or Agent mode off | add `.cursor/rules/repo2graph.mdc`; enable Agent mode |
| Works for you, broken for a teammate | absolute path in a committed `.cursor/mcp.json` | gitignore it, or use a documented placeholder |
| Red dot, no detail | Cursor does not surface the server's stderr | run the command by hand: `uvx --from "repo2graph[mcp]" repo2graph-mcp /path` — the error appears there |
| Server starts, first call hangs | auto-build on a large repo | pre-build, or add `--async-build` to `args` |

Running the server by hand is the fastest diagnostic Cursor gives you, because
it shows the stderr the UI hides. A healthy server starts and waits silently on
stdin; press Ctrl-C.

#### See also (Cursor)

- [Claude Code](#claude-code-setup) — the tool reference and the starter questions
- [docs/architecture.md](architecture.md) — what the citations and confidence values mean

## Remote container and Kubernetes deployment (SSE transport)

In addition to the standard stdio transport, `repo2graph-mcp` provides an HTTP Server-Sent Events (SSE) network transport for remote container environments, Kubernetes clusters, and centralized index services.

### Starting the SSE server

```bash
repo2graph-mcp /path/to/repo --transport sse --host 0.0.0.0 --port 8080 --auth-token "$SECRET_TOKEN"
```

Or configure the token via environment variable:

```bash
export REPO2GRAPH_MCP_AUTH_TOKEN="your-secure-token"
repo2graph-mcp /path/to/repo --transport sse --host 0.0.0.0 --port 8080
```

If the index is on a volume that outlives the container, keep the server's home directory on one too.
Otherwise a restarted container [refuses the index](../.github/SECURITY.md#container-deployment).

### Endpoints and Health Probes

- **`GET /sse`**: Establishes a Server-Sent Events stream for an MCP session.
- **`POST /messages?session_id=<id>`**: Submits client JSON-RPC messages for the active session.
- **`GET /healthz` and `GET /readyz`**: Standard Kubernetes liveness and readiness probes returning `200 OK`. These endpoints are exempt from Bearer authentication so orchestrator probes succeed without credential exposure.
