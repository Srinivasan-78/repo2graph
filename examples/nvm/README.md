# nvm graph example

## Repository

[https://github.com/nvm-sh/nvm](https://github.com/nvm-sh/nvm)

## Revision

Commit `2c3c81460220c3164d991cfcd68f130dc85e25e2` on `master`, analyzed 2026-12-21T15:37:00Z
by repo2graph 5.3.0.

Both halves of that line matter. The upstream commit says which *source* produced these
numbers; the repo2graph version says which *analyser* did. Call resolution has changed
across minor versions before — `b98fc46b` stopped binding builtin method calls on untyped
receivers to in-repo methods, which moved `CALLS`, ambiguous-call counts and the
most-called-symbols ranking below — so a figure here is only comparable to a run from the
same version.

## Why this repository?

A Bash project of moderate size: nvm is a single sourced shell script plus install and test helpers, with no compiled code. It is the repository in the set that repo2graph parses as Bash, so the examples show the Bash extractor on a real codebase rather than only in the unit tests. The whole repository is small enough to index at once, so it uses full scope.

## Why this scope

The full repository at the pinned commit was indexed — no `--include`/`--exclude` narrowing.

## Repository statistics

| Metric | Value |
|---|---:|
| Files indexed | 675 |
| Files parsed (code) | 9 |
| Parse errors | 26 |
| Files with parse errors | 1 |

## Graph statistics

| Metric | Value |
|---|---:|
| Nodes | 1,029 |
| Edges | 1,949 |
| Symbols (all kinds) | 212 |
| Symbols (functions) | 212 |
| Symbols (methods) | 0 |
| Symbols (classes) | 0 |
| CALLS edges | 495 |
| CALLS_EXTERNAL edges | 489 |
| IMPORTS edges | 1 |
| INHERITS edges | 0 |
| DEFINES edges | 212 |
| Ambiguous calls (name matched >1 candidate) | 3 |
| Entrypoints | 58 |

## Supported languages

- bash

## Example queries

These are real `repo2graph query` runs against this index, not invented text — the generator
records each one under `flows/`, which it writes locally and does not commit (see below):

- How does nvm switch the active Node.js version in the current shell?
- Which functions does nvm install call to download and unpack a release?
- Where does nvm read and resolve aliases and .nvmrc files?
- What calls nvm_ls_remote to list available versions?

Those files hold each query's real results as citations (node id, path, line range, why it
matched) with the source text stripped out. To run these queries yourself against a live,
queryable index —
i.e. one that still has `chunks.jsonl` and can return actual source text — clone the repository at
the commit above and build it directly:

```bash
git clone --filter=blob:none https://github.com/nvm-sh/nvm /tmp/nvm
cd /tmp/nvm && git checkout 2c3c81460220c3164d991cfcd68f130dc85e25e2
repo2graph build . -o .r2g
repo2graph query "How does nvm switch the active Node.js version in the current shell?" -o .r2g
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
3 out of 495 total CALLS edges.

## Reproduce

```bash
python scripts/generate_examples.py --repo nvm
```

This clones `https://github.com/nvm-sh/nvm` at `master` (pinned to the commit above only via
`examples/repositories.yaml`; re-running against a moving ref will get a newer commit and
different numbers — see [docs/architecture.md](../../docs/architecture.md#3-indexing-behaviour)).
