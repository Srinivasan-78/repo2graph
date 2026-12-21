# Python API

Everything the CLI does is available as a library.

## The stable surface

These six calls are the public, versioned API — the CLI, the GitHub Action and the MCP server are
all thin wrappers over exactly these. Anything else in `repo2graph/` (a leading-underscore name, or
a module not listed here) is internal and can change shape between releases without that counting
as a breaking change.

| Task | Call | Module |
|---|---|---|
| Build | `build(root, ...)` | `repo2graph.graph` (also `repo2graph.build`) |
| Load an index | `Index(outdir)` | `repo2graph.query` |
| Retrieve | `Index.retrieve(query, ...)` | `repo2graph.query` |
| Pack context | `Index.pack_context(query, ...)` | `repo2graph.query` |
| Export | `dump_all(g, chunks=..., outdir=..., ...)` | `repo2graph.export` |
| Validate artifacts | `verify_artifacts(outdir)` | `repo2graph.integrity` |

`repo2graph.schema` carries `TypedDict` definitions for the shapes these calls read and return —
`NodeRecord`, `EdgeRecord`, `ChunkRecord`, `RetrievalResult`, `PackResult`, `ManifestRecord` and
friends — for annotating your own code against a `nodes.jsonl`/`edges.jsonl`/`chunks.jsonl`/
`manifest.json` line or a `retrieve()`/`pack_context()` result. They document a contract; the
functions above keep returning plain `dict`s at runtime, so import the types for your own
annotations rather than expecting an isinstance check:

```python
from repo2graph.schema import ChunkRecord, RetrievalResult, PackResult
from repo2graph.query import Index

idx = Index(".r2g")
results: list[RetrievalResult] = idx.retrieve("how does session auth work?")
pack: PackResult = idx.pack_context("how does session auth work?")


def cite(chunk: ChunkRecord) -> str:
    return f"{chunk['path']}:{chunk['start_line']}-{chunk['end_line']}"
```

`tests/test_schema.py` builds a real index and checks that every field a `TypedDict` here declares
required actually shows up on a real record — so a field renamed in `chunks.py`/`export.py` without
a matching edit to `repo2graph/schema.py` fails CI rather than silently drifting.

## Validating a received index

`repo2graph doctor` on a directory calls this internally; use it directly when you have an index
you did not build yourself (an artifact download, a `graph` branch checkout) and want a status
before trusting it:

```python
from repo2graph.integrity import verify_artifacts

report = verify_artifacts(".r2g")
print(report.status)  # "valid" | "corrupt" | "stale" | "incompatible" | "partial"
if not report.is_valid:
    print(report.errors, report.warnings)
```

## Build, export, fetch, draw

Run it as a script under `if __name__ == "__main__":`, as below: `build` parses
in worker processes, and on Windows and macOS each worker re-imports the main
script, so a build at module top level is refused there and falls back to one
process.

```python
from pathlib import Path
from repo2graph import build, iter_chunks, write_html
from repo2graph.export import dump_all
from repo2graph.fetch import index_github
from repo2graph.viz import LoadedGraph


def main() -> None:
    # 1. Build the repository graph in memory
    g = build(Path("."), git_history=200, jobs=0)
    print(f"Graph ready: {len(g.nodes)} nodes, {len(g.edges)} edges")

    # 2. Stream retrieval chunks to disk and dump artifacts.
    #    Chunks are yielded one at a time, keeping memory bounded.
    written, count = dump_all(
        g,
        chunks=iter_chunks(g),
        outdir=Path(".r2g"),
        formats={"jsonl", "graphml", "cypher", "overview", "html"},
        viz_nodes=300,
    )
    print(f"Wrote {len(written)} artifacts ({count} chunks) to .r2g")

    # 3. Or clone and index a remote GitHub repository in one call
    meta = index_github("psf/requests", outdir=Path("out/requests"), git_history=200)
    print(
        f"Indexed {meta['repo']} @ {meta['commit']}: {meta['nodes']} nodes, {meta['chunks']} chunks"
    )

    # 4. Redraw the interactive HTML map from an existing index with a custom node cap.
    #    The parameter is `max_nodes` here; the CLI spells the same thing `--viz-nodes`.
    write_html(LoadedGraph(Path(".r2g")), Path(".r2g/human/graph.html"), max_nodes=80)


if __name__ == "__main__":
    main()
```

## Graph-aware retrieval

`repo2graph.query.Index` combines BM25 lexical search with graph traversal and
budget-bounded packing out of the box. It is the same object the CLI, the Action
and the [MCP server](mcp.md) all call.

> **Secret-path filtering is off by default here, and on everywhere else.**
> `Index.retrieve()` and `Index.pack_context()` default to
> `exclude_secrets=False` for backwards compatibility, while `repo2graph query`,
> `repo2graph rag` and every MCP tool pass `exclude_secrets=True`. Code that
> hands a pack to a model or a person should pass `exclude_secrets=True`
> explicitly, or `.env`, `*.pem` and other credential-shaped paths that made it
> into the index can be returned.

```python
from repo2graph.query import Index, format_pack, read_jsonl

# Read chunks safely across operating systems (lossless newline & encoding handling)
chunks = read_jsonl(".r2g/agent/chunks.jsonl")

# 1. GraphRAG pack: bounded total markdown, citations, and repo map prepend
idx = Index(".r2g")
pack = idx.pack_context(
    "how does session auth work?",
    k=8,
    hops=1,
    budget_chars=24000,  # bounds the WHOLE markdown; 0 means unbounded
    min_confidence=1.0,  # drop ambiguous CALLS edges (CALLS only)
    expand_graph=True,  # False = lexical seeds only
    exclude_secrets=True,  # default False; True drops .env/.pem/... as the CLI does
)
print(pack["markdown"], pack["used_chars"], pack["truncated"])

# 2. Best matching chunks + their 1-hop graph neighbours (what they call/inherit/import).
#    budget_chars here bounds the chunk text only — see "The two --budget flags"
#    in docs/cli.md. 0 means unlimited; the top chunk is always returned, marked
#    r["over_budget"] = True when it alone exceeds the budget.
results = idx.retrieve("how does authentication verify tokens", k=8, hops=1, budget_chars=24000)

for r in results:
    print(f"[{r['why']}] {r['path']}::{r['qualname']} (score: {r['score']})")

# Format retrieved chunks into a clean prompt context for an LLM
prompt_context = format_pack(results)

# 3. Or expand existing vector search hits across the code graph
hits = ["sym:app/auth.py::login"]
for node_id, edge_type, direction, src in idx.expand(hits, hops=1):
    for extra in idx.by_node.get(node_id, [])[:1]:
        print(edge_type, direction, extra["path"], extra["qualname"])
```

That third pattern is the one to reach for if you already have a vector database.
Keep each chunk's `node_id` when you store it; that is the handle that lets you
jump back onto the map after a search, and turn a flat list of hits into hits plus
the code around them.

### Graph storage

`Index` reads the graph through `idx.store`, a `repo2graph.store.GraphStore`: `node(id)`,
`has(id)`, `neighbours(id)` (`(other, edge_type, "out"|"in", edge)` tuples), `iter_nodes()`,
`iter_edges()`. The default keeps it in memory. For a graph you would rather not hold
resident, `SqliteGraphStore` (standard-library `sqlite3`, opened read-only) answers the same
calls in the same order from disk:

```python
from repo2graph.query import Index
from repo2graph.store import SqliteGraphStore

store = SqliteGraphStore.from_index(".r2g", "graph.sqlite")  # streams the JSONL in once
idx = Index(".r2g", store=store)
```

It is a prototype: the chunks and the BM25 index still load into memory, and the older
`idx.nodes` / `idx.edges` / `idx.adj` attributes load the whole graph back if you touch them.

### Reranking with a cross-encoder

`retrieve()` and `pack_context()` take `rerank=`: anything with a `model_id` and a
`score(query, texts) -> list[float]` method. It re-orders the top 50 first-stage
candidates before any budget is spent, and in `pack_context` it replaces the built-in
answerability heuristic. The score values stay on the first-stage scale, so the budget
and `is_lexical_weak` behave exactly as without it. A reranker that raises, or returns
the wrong number of scores or a non-finite one, leaves the order unchanged and emits
one `rag_rerank_disabled` line on stderr.

```python
from repo2graph.embed import default_reranker

reranker = default_reranker()  # cross-encoder/ms-marco-MiniLM-L-6-v2; needs the `rag` extra
pack = idx.pack_context("how does session auth work?", exclude_secrets=True, rerank=reranker)
```

`default_reranker("org/model@<commit>")` pins a Hugging Face revision, as `embed` does.

## Loading it into Neo4j

```bash
repo2graph build /path/to/project -o .r2g --formats jsonl,cypher
cypher-shell -u neo4j -p password -f .r2g/agent/graph.cypher
```

The script is idempotent — running it twice is safe. It works against Memgraph
too.

`human/graph.graphml` (written with `--formats jsonl,graphml`; not in the default set)
opens in yEd and Gephi already laid out (so it does not look like a hairball), and reads
fine in NetworkX and igraph.
