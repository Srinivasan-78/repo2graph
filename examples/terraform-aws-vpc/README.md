# Terraform AWS VPC graph example

## Repository

[https://github.com/terraform-aws-modules/terraform-aws-vpc](https://github.com/terraform-aws-modules/terraform-aws-vpc)

## Revision

Commit `de96717ffa9ef9315ea14687055c0d53f85db5c6` on `master`, analyzed 2026-12-21T08:52:23Z
by repo2graph 5.3.0.

Both halves of that line matter. The upstream commit says which *source* produced these
numbers; the repo2graph version says which *analyser* did. Call resolution has changed
across minor versions before — `b98fc46b` stopped binding builtin method calls on untyped
receivers to in-repo methods, which moved `CALLS`, ambiguous-call counts and the
most-called-symbols ranking below — so a figure here is only comparable to a run from the
same version.

## Why this repository?

The gallery's first Terraform (HCL) entry, and the first infrastructure-as-code repository — HCL blocks are named by their Terraform address, and local `module` sources become import edges, so the graph shows how a VPC, its subnets, NAT gateways, route tables and VPC endpoints are wired together from declarations rather than calls.

## Why this scope

The full repository at the recorded commit was indexed — no `--include`/`--exclude` narrowing.

## Repository statistics

| Metric | Value |
|---|---:|
| Files indexed | 111 |
| Files parsed (code) | 77 |
| Parse errors | 0 |
| Files with parse errors | 0 |

## Graph statistics

| Metric | Value |
|---|---:|
| Nodes | 2,076 |
| Edges | 4,857 |
| Symbols (all kinds) | 1,893 |
| Symbols (functions) | 0 |
| Symbols (methods) | 0 |
| Symbols (classes) | 0 |
| CALLS edges | 2,416 |
| CALLS_EXTERNAL edges | 392 |
| IMPORTS edges | 22 |
| INHERITS edges | 0 |
| DEFINES edges | 1,893 |
| Ambiguous calls (name matched >1 candidate) | 0 |
| Entrypoints | 0 |

## Supported languages

- hcl

## Example queries

These are real `repo2graph query` runs against this index, not invented text — the generator
records each one under `flows/`, which it writes locally and does not commit (see below):

- How is the VPC CIDR block defined and used?
- How do NAT gateways connect private subnets to the internet?
- How are route tables associated with subnets?
- How are VPC endpoints wired into the VPC?

Those files hold each query's real results as citations (node id, path, line range, why it
matched) with the source text stripped out. To run these queries yourself against a live,
queryable index —
i.e. one that still has `chunks.jsonl` and can return actual source text — clone the repository at
the commit above and build it directly:

```bash
git clone --filter=blob:none https://github.com/terraform-aws-modules/terraform-aws-vpc /tmp/terraform-aws-vpc
cd /tmp/terraform-aws-vpc && git checkout de96717ffa9ef9315ea14687055c0d53f85db5c6
repo2graph build . -o .r2g
repo2graph query "How is the VPC CIDR block defined and used?" -o .r2g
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
0 out of 2,416 total CALLS edges.

## Reproduce

```bash
python scripts/generate_examples.py --repo terraform-aws-vpc
```

This clones `https://github.com/terraform-aws-modules/terraform-aws-vpc` at `master` (pinned to the commit above only via
`examples/repositories.yaml`; re-running against a moving ref will get a newer commit and
different numbers — see [docs/architecture.md](../../docs/architecture.md#3-indexing-behaviour)).
