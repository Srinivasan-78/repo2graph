# AFNetworking graph example

## Repository

[https://github.com/AFNetworking/AFNetworking](https://github.com/AFNetworking/AFNetworking)

## Revision

Commit `d9f589cc2c1fe9d55eb5eea00558010afea7a41e` on `master`, analyzed 2026-12-25T10:13:57Z
by repo2graph 5.3.0.

Both halves of that line matter. The upstream commit says which *source* produced these
numbers; the repo2graph version says which *analyser* did. Call resolution has changed
across minor versions before — `b98fc46b` stopped binding builtin method calls on untyped
receivers to in-repo methods, which moved `CALLS`, ambiguous-call counts and the
most-called-symbols ranking below — so a figure here is only comparable to a run from the
same version.

## Why this repository?

The gallery's Objective-C entry: the widely used networking library for iOS, macOS, watchOS, and tvOS (archived upstream, so the tree is fixed). Organized around `AFURLSessionManager` and its subclass `AFHTTPSessionManager`, request/response serializers, TLS pinning in `AFSecurityPolicy`, reachability monitoring, and `UIKit+AFNetworking` categories — exercising repo2graph's Objective-C grammar and `.h`/`.m` language sniffing. Small enough to index whole with git history.

## Why this scope

The full repository at the recorded commit was indexed — no `--include`/`--exclude` narrowing.

## Repository statistics

| Metric | Value |
|---|---:|
| Files indexed | 161 |
| Files parsed (code) | 84 |
| Parse errors | 981 |
| Files with parse errors | 20 |

## Graph statistics

| Metric | Value |
|---|---:|
| Nodes | 1,590 |
| Edges | 7,097 |
| Symbols (all kinds) | 894 |
| Symbols (functions) | 75 |
| Symbols (methods) | 651 |
| Symbols (classes) | 162 |
| CALLS edges | 1,424 |
| CALLS_EXTERNAL edges | 2,179 |
| IMPORTS edges | 213 |
| INHERITS edges | 38 |
| DEFINES edges | 894 |
| Ambiguous calls (name matched >1 candidate) | 371 |
| Entrypoints | 196 |

## Supported languages

- objc

## Example queries

These are real `repo2graph query` runs against this index, not invented text — the generator
records each one under `flows/`, which it writes locally and does not commit (see below):

- How does AFHTTPSessionManager create and execute HTTP requests?
- Where does AFURLSessionManager handle session delegate callbacks?
- How does AFSecurityPolicy evaluate server trust for TLS pinning?
- How do request and response serializers encode and validate data?

Those files hold each query's real results as citations (node id, path, line range, why it
matched) with the source text stripped out. To run these queries yourself against a live,
queryable index —
i.e. one that still has `chunks.jsonl` and can return actual source text — clone the repository at
the commit above and build it directly:

```bash
git clone --filter=blob:none https://github.com/AFNetworking/AFNetworking /tmp/afnetworking
cd /tmp/afnetworking && git checkout d9f589cc2c1fe9d55eb5eea00558010afea7a41e
repo2graph build . -o .r2g
repo2graph query "How does AFHTTPSessionManager create and execute HTTP requests?" -o .r2g
```

## Generated graph

**Only this page and `overview.md` are committed.** `4e96b628` dropped the rest — about 28 MB of
generated binary and boilerplate that every clone of this repository had to carry — and
`.gitignore` keeps them out, so a regeneration cannot quietly put them back. Everything below is
what the generator writes into this directory when you run it yourself.

- `overview.md` — the prose repo map: languages, most depended-on files, most called symbols
- `nodes.jsonl.gz` / `edges.jsonl.gz` — the graph structure (identifiers, paths, line ranges; no
  source text), gzipped — JSON lines compress 4-9x and there is no reason to commit that redundancy
  raw; `gunzip -k nodes.jsonl.gz` to read it
- `graph.html` — the interactive map (self-contained, opens in any browser, no network needed), capped
  to the 300 best-connected nodes
- `manifest.json` — what every field in the other files means
- `stats.json` — the raw counters above
- `flows/` — citation-only results of the example queries above

`chunks.jsonl` (the retrieval index, which embeds source text per symbol) is discarded by the
generator rather than merely left uncommitted —
see [ATTRIBUTIONS.md](../ATTRIBUTIONS.md#why-chunksjsonl-is-not-committed).

## Limitations

Call edges are matched by name, not by type — see
[docs/architecture.md](../../docs/architecture.md). Unresolved / ambiguous calls for this example:
371 out of 1,424 total CALLS edges.

## Reproduce

```bash
python scripts/generate_examples.py --repo afnetworking
```

This clones `https://github.com/AFNetworking/AFNetworking` at `master` (pinned to the commit above only via
`examples/repositories.yaml`; re-running against a moving ref will get a newer commit and
different numbers — see [docs/architecture.md](../../docs/architecture.md#3-indexing-behaviour)).
