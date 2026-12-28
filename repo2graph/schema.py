"""Typed shapes for repo2graph's public records: nodes, edges, chunks, retrieval
results, and the two build-time reports (`manifest.json`, `IntegrityReport`).

This module documents a contract; it does not enforce one at runtime. The
functions that actually build these records (`graph.Graph.add_node`,
`graph.Graph.add_edge`, `chunks.iter_chunks`, `export.write_manifest`,
`query.Index.retrieve`/`pack_context`) keep returning plain `dict[str, Any]` —
see the `Record = dict[str, Any]` comment at the top of `query.py` for why that
stays deliberate: a node's dict grows type-specific keys (a `file` node carries
`lang`/`lines`; a `symbol` node carries `kind`/`qualname`/`reach`), and closing
that over a single `TypedDict` would either reject legitimate shapes or make
every field `NotRequired`, which is what `total=False` below already says
without an extra keyword only available on Python 3.11+.

Import from here when you want static checking of code that *consumes*
`nodes.jsonl`/`edges.jsonl`/`chunks.jsonl`/`manifest.json` or the return value
of `Index.retrieve()`/`Index.pack_context()` — annotate your own variables
with these types; nothing in repo2graph itself is retyped to produce them
structurally, so a mismatch here is a documentation bug, not a runtime one.
`tests/test_schema.py` is the drift detector: it builds a real index and
checks every field this module declares required actually appears on a real
record, so a field renamed in `chunks.py`/`export.py` without a matching edit
here fails CI.

Every name below is public API, imported as `from repo2graph.schema import
ChunkRecord, ...` (this module is not re-exported from the package root, so
`repo2graph.schema` is the one import path). Anything named with a leading
underscore anywhere else in the package (`query._compress`,
`query._is_secret_path`, `export._stats_extra`, ...) is internal: it may
change shape or disappear between releases without that counting as a
breaking change to the public API described here and in `docs/python-api.md`.
"""

from typing import Any, Literal, TypedDict

__all__ = [
    "ChunkRecord",
    "EdgeRecord",
    "EdgeType",
    "EntrypointRecord",
    "ManifestRecord",
    "NodeRecord",
    "NodeType",
    "PackResult",
    "RetrievalResult",
    "StatsRecord",
]

# `export.NODE_TYPES` / `export.EDGE_TYPES` are the runtime source of truth
# (and what `manifest.json`'s `node_types`/`edge_types` keys echo); these
# Literals exist purely so a type checker can flag a typo'd kind string in
# code written against this module. They are not re-derived from NODE_TYPES /
# EDGE_TYPES at import time on purpose — a Literal built from a dict's keys at
# runtime is not something mypy can narrow against.
NodeType = Literal[
    "repo",
    "dir",
    "file",
    "symbol",
    "module",
    "external",
    # `build --framework-edges` only
    "route",
]
EdgeType = Literal[
    "CONTAINS",
    "DEFINES",
    "IMPORTS",
    "CALLS",
    "CALLS_EXTERNAL",
    "INHERITS",
    "CO_CHANGE",
    "TESTS",
    # `build --reference-edges` only (#397)
    "READS",
    "WRITES",
    "REFERENCES",
    # `build --framework-edges` only
    "ROUTES_TO",
    "INJECTS",
    "MODELS",
    "USES_FIXTURE",
]


class NodeRecord(TypedDict, total=False):
    """One line of `nodes.jsonl`. Only `id` and `type` are on every node —
    see `export.FILE_NOTES["nodes.jsonl"]`, which says the same thing.
    """

    id: str
    type: NodeType
    path: str
    qualname: str
    name: str
    kind: str
    lang: str
    lines: int
    reach: int
    entrypoint: bool
    docstring: str
    file_type: str
    # Symbol span and signature; a route node's span is its declaring line.
    start_line: int
    end_line: int
    signature: str | None
    # File-node bookkeeping.
    size: int
    chunked: bool
    # file, with --git-authors: who changed it in the commits --git-history read,
    # most commits first, at most 5 -- [{"name": display name, "commits": n}].
    authors: list[dict[str, Any]]
    parse_errors: int
    # True on a node standing in for a symbol outside the indexed tree, which is
    # what a CALLS_EXTERNAL edge points at.
    external: bool
    # route nodes: `GET`, the joined URL path, and the decorator as written.
    method: str
    route_path: str
    framework_decorator: str
    # pytest fixtures: the flag and the name tests request it by.
    is_fixture: bool
    fixture_name: str


class EdgeRecord(TypedDict, total=False):
    """One line of `edges.jsonl`.

    `src`/`dst`/`type` are on every edge, and so are `method`, `confidence` and
    `evidence` — `Graph.add_edge` runs every edge through `edgemeta.normalize`,
    which is the chokepoint that makes those three unconditional (see the
    .github/CONTRIBUTING.md rule on edge evidence). `evidence: None` is a real answer for
    `CONTAINS` and `CO_CHANGE` rather than a missing value.

    Everything below that is edge-type-specific — see `export.EDGE_TYPES` for
    which type carries what: `IMPORTS` carries `target`/`internal`, `CALLS` and
    `CALLS_EXTERNAL` carry the resolution fields, `INHERITS` carries
    `raw_base`/`subtype`, `CO_CHANGE` carries the sampling fields, and `TESTS`
    carries `hops`.
    """

    src: str
    dst: str
    type: EdgeType
    method: str
    confidence: float
    evidence: dict[str, Any] | None
    count: int
    internal: bool
    target: str
    # CALLS / CALLS_EXTERNAL resolution provenance. `confidence` says how likely
    # `dst` is the right target; these say how that target was picked.
    # `call_kind` — never `confidence` — is what encodes dynamic dispatch.
    call_kind: str
    resolution_kind: str
    candidate_count: int
    ambiguous: bool
    scope_distance: int
    # INHERITS: the base as written at the source (before resolution), and
    # whether this is a class/interface/mixin relationship.
    raw_base: str
    subtype: str
    # CO_CHANGE: how often the pair moved together, and the sampling parameters
    # that produced the edge, so a threshold change is visible in the artifact.
    cochange_count: int
    sampled_commits: int
    min_pairs: int
    # TESTS: length of the best CALLS path from the test to `dst`.
    hops: int
    # MODELS: the ORM relation ("ForeignKey", "relationship", ...) and its field.
    relation: str
    field: str


class ChunkSplit(TypedDict):
    """Where a part sits when one symbol was too large for one chunk."""

    part: int  # 1-based
    of: int
    by: str  # "size": cut at the character ceiling, preferring a blank line


class _ChunkOptional(TypedDict, total=False):
    #: Present only on the parts of a split symbol; absent on a whole one.
    split: ChunkSplit
    #: On a part ending in a line that fills it: True when that is a piece of a line.
    cut_line: bool


class ChunkRecord(_ChunkOptional):
    """One line of `chunks.jsonl` — exactly the field list `manifest.json`
    publishes as `chunk_fields` (`export.write_manifest`), which is the
    authoritative list this TypedDict mirrors. The optional fields are
    published as `chunk_optional_fields`.
    """

    id: str
    node_id: str
    type: str  # "symbol" | "file" | "file_residual"
    kind: str
    path: str
    lang: str | None
    name: str
    qualname: str
    start_line: int | None
    end_line: int | None
    entrypoint: bool
    text: str


class _RetrievalOptional(TypedDict, total=False):
    #: Set by `Index.retrieve` on a top match returned whole although it alone
    #: exceeds the budget.
    over_budget: bool
    #: Set on a packed chunk that was shortened: its `[start_line, end_line]` before.
    excerpt_of: list[int | None]
    #: True when that cut chunk cites exactly the lines it shows.
    excerpt_exact: bool
    #: Set on a part of one very long line.
    fragment: str
    #: Set on a seed that handles a route the query names.
    route: str


class RetrievalResult(ChunkRecord, _RetrievalOptional):
    """A `ChunkRecord` as returned by `Index.retrieve()` or found in
    `pack_context()`'s `chunks`/`seeds`/`neighbors` lists: the chunk plus why
    it was picked. `score` is 0.0 for a graph neighbour, never meaningful to
    compare across `why` values — see `Index.retrieve`'s docstring.
    """

    score: float
    why: str  # "lexical" | "seed" | "<EDGE_TYPE> <direction> of <name>"


class _PackOptional(TypedDict, total=False):
    #: Only when paging with `seed_offset`.
    next_seed_offset: int | None
    skipped_seeds: int
    #: Only with `include_timings`.
    timings: dict[str, float]


class PackResult(_PackOptional):
    """The return value of `Index.pack_context()`. `budget_chars` is 0 when
    `budget_tokens` was used instead — see `pack_context`'s docstring for the
    accounting rules; this type only documents the shape, not the budget
    semantics.
    """

    markdown: str
    chunks: list[RetrievalResult]
    seeds: list[RetrievalResult]
    neighbors: list[RetrievalResult]
    truncated: bool
    budget_chars: int
    used_chars: int
    tokens_used: int
    tokens_budget: int
    #: "tokens" when `budget_tokens` governed the pack (0 = unlimited), else "characters".
    budget_unit: str
    query: str
    #: Characters of chunk text selected, before citation headers and the map.
    source_text_chars: int
    #: Characters actually rendered into `markdown` (always `len(markdown)`).
    rendered_context_chars: int
    #: True when anything (a chunk, part of the map) was cut to fit the budget,
    #: or a candidate chunk was left out (`omitted_chunk_count` > 0).
    budget_exhausted: bool
    #: Candidate seeds and neighbours left out of the pack entirely.
    omitted_chunk_count: int
    #: "heuristic" (len // 4) unless the caller passed its own `count_tokens`,
    #: which may set a `token_count_method` attribute to say what it is.
    token_count_method: str
    #: The `token_margin` the pack was filled under: it used budget / (1 + margin).
    token_safety_margin: float


class EntrypointRecord(TypedDict):
    """One entry of `manifest.json`'s `entrypoints` list."""

    id: str
    path: str
    qualname: str
    kind: str
    reach: int | None


class ManifestRecord(TypedDict, total=False):
    """`manifest.json`'s shape — see `export.write_manifest`, the single
    place that writes it. Every key here is written unconditionally by that
    function today; `total=False` is precautionary rather than a claim that
    any of them are actually optional in a current build.
    """

    format: str
    build_id: str
    tool_version: str
    schema_version: int
    created_at: str
    source_revision: dict[str, Any]
    complete: bool
    incomplete: bool
    limits_hit: dict[str, Any]
    checksums: dict[str, str]
    repo: str
    written: list[str]
    secret_filter_policy: str
    sections: dict[str, str]
    files: dict[str, str]
    node_types: dict[str, str]
    edge_types: dict[str, str]
    id_grammar: dict[str, str]
    source_remote: str | None
    edge_fields: dict[str, str]
    edge_schema_version: str
    chunk_fields: list[str]
    chunk_optional_fields: list[str]
    counts: dict[str, int]
    quality_metrics: dict[str, int]
    entrypoints: list[EntrypointRecord]
    entrypoint_rule: str
    max_call_candidates: int
    how_to_read: list[str]
    approximations: list[str]
    usage_hints: dict[str, Any]


# `stats.json` is `{**dict(g.stats), **export._stats_extra(g)}` — a Counter
# with open-ended keys (`"files"`, `"parsed"`, `"edge:CALLS"`, one per edge
# type actually emitted, ...) merged with a handful of fixed keys. The
# Counter half has no closed key set to declare, so unlike ManifestRecord this
# is a plain alias rather than a TypedDict — the same honesty `query.Record`
# already documents for the same reason.
StatsRecord = dict[str, Any]
"""`stats.json`'s shape: dynamic `Counter` keys plus `export._stats_extra`'s
fixed keys (`top_hub_nodes`, `languages`, `has_vectors`, `index_schema_version`,
`limits_hit`, `tested_symbol_fraction`, optionally `built_at_commit`,
`co_change_hotspots`).

`limits_hit` is always present and is `{}` when no resource ceiling bound the
build. A consumer deciding whether an index is complete reads it rather than
inferring from counts -- see `graph.LIMIT_POLICIES`."""
