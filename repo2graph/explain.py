"""Explain graph edges, nodes, and retrieval results (Issue #309).

Also the whole-graph questions: import cycles, and symbols nothing seems to
use. Both are heuristics; the `*_NOTE` beside each says how it can be wrong.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .edgemeta import cite as edge_cite
from .edgemeta import describe as describe_edge
from .events import diagnostic
from .query import (
    ALL_EDGE_DIRS,
    RETRIEVE_BUDGET_CHARS,
    Index,
    strip_question_frame,
    tokenize,
)


def _resolve(idx: Index, given: str) -> str | None:
    """The node id `given` names (an id, `path::qualname`, a name or a path), as the
    MCP tools resolve it; None when it names nothing or several things."""
    from .mcp.retrieval import _first_of_note, resolve_node
    from .mcp.schemas import ToolError

    found = resolve_node(idx, given)
    if isinstance(found, ToolError):
        return None
    if note := _first_of_note(idx, given, found):
        diagnostic(note.strip().strip("_"))
    return found


def _unresolved(idx: Index, given: str) -> str:
    from .mcp.retrieval import resolve_node

    msg = str(resolve_node(idx, given)).replace(
        "Try repo_search.", "Try `repo2graph query <words>`."
    )
    if msg.startswith("ambiguous node: "):
        return msg
    # "node not found: '<given>'. Ids look like ..." -- keep the hint after the name.
    hint = msg.removeprefix("node not found: ").removeprefix(f"{given!r}.")
    return f"node '{given}' does not exist in graph.{hint}"


def explain_edge(outdir: Path, src: str, dst: str) -> dict[str, Any]:
    """Explain edges between two nodes in the code graph."""
    idx = Index(outdir)
    src = _resolve(idx, src) or src
    dst = _resolve(idx, dst) or dst
    src_node = idx.store.node(src)
    dst_node = idx.store.node(dst)

    matching_edges = []
    for e in idx.store.iter_edges():
        if (e.get("src") == src and e.get("dst") == dst) or (
            e.get("src") == dst and e.get("dst") == src
        ):
            matching_edges.append(e)

    found = len(matching_edges) > 0
    res: dict[str, Any] = {
        "found": found,
        "src": src,
        "dst": dst,
        "src_exists": src_node is not None,
        "dst_exists": dst_node is not None,
        "src_node": src_node,
        "dst_node": dst_node,
        "edges": matching_edges,
    }
    if not found:
        if src_node is None and dst_node is None:
            res["reason"] = f"neither node '{src}' nor '{dst}' exists in graph"
        elif src_node is None:
            res["reason"] = f"source: {_unresolved(idx, src)}"
        elif dst_node is None:
            res["reason"] = f"destination: {_unresolved(idx, dst)}"
        else:
            res["reason"] = f"both nodes exist, but no direct edge connects '{src}' and '{dst}'"
    return res


def explain_node(outdir: Path, node_id: str) -> dict[str, Any]:
    """Explain a node, its metadata, incoming/outgoing edges, and chunks."""
    idx = Index(outdir)
    resolved = _resolve(idx, node_id)
    node = idx.store.node(resolved) if resolved else None
    if resolved is None or node is None:
        return {"found": False, "node_id": node_id, "reason": _unresolved(idx, node_id)}
    node_id = resolved

    in_edges = []
    out_edges = []
    for _other, _etype, direction, edge in idx.store.neighbours(node_id):
        if direction == "in":
            in_edges.append(edge)
        else:
            out_edges.append(edge)

    chunks = [
        {
            "id": c.get("id"),
            "kind": c.get("kind"),
            "start_line": c.get("start_line"),
            "end_line": c.get("end_line"),
            "char_len": len(c.get("text") or ""),
        }
        for c in idx.by_node.get(node_id, [])
    ]

    return {
        "found": True,
        "node_id": node_id,
        "node": node,
        "in_degree": len(in_edges),
        "out_degree": len(out_edges),
        "in_edges": in_edges,
        "out_edges": out_edges,
        "chunks": chunks,
    }


def explain_retrieval(
    outdir: Path,
    query: str,
    k: int = 5,
    hops: int = 1,
    min_confidence: float | None = None,
    budget_chars: int = RETRIEVE_BUDGET_CHARS,
    *,
    exclude_secrets: bool = True,
    extra_secret_keywords: list[str] | None = None,
    extra_secret_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Trace query tokenization, seed ranking, graph expansion, and final chunk selection.

    Every step must reproduce `Index.retrieve`'s, whose chunks it explains: the
    seed loop stops on `budget_chars` (measured on the served, redacted text) as
    well as on `k`, seeds stay in score order (a reordered frontier is a
    different walk), and expansion passes `ALL_EDGE_DIRS`.

    `exclude_secrets` defaults to True, as at query time, so the trace never
    names a secret-looking path the answer would not show.
    """
    idx = Index(outdir)
    # The terms score() ranks by: the question's frame ("where is") is not one.
    query_terms = tokenize(strip_question_frame(query))

    def _secret_path(path: str) -> bool:
        return exclude_secrets and idx._is_secret_path(
            path, extra_keywords=extra_secret_keywords, extra_dirs=extra_secret_dirs
        )

    hidden = 0
    scored = idx.score(query)
    seed_chunks = scored[: k * 3]

    seeds_info = []
    seen_seed_nodes: set[str] = set()
    primary_seeds: list[str] = []
    used = 0
    seeding = True
    for rank, (score, chunk_idx) in enumerate(seed_chunks, 1):
        c = idx.chunks[chunk_idx]
        nid = c["node_id"]
        if _secret_path(c.get("path") or (idx.store.node(nid) or {}).get("path") or ""):
            hidden += 1
            continue
        text = (c.get("text") or "").lower()
        qual = (c.get("qualname") or "").lower()
        matched = [t for t in query_terms if t in text or t in qual]
        # retrieve() measures the served text, which redaction can lengthen.
        chunk_len = len((idx._served(c) if exclude_secrets else c).get("text") or "")
        is_primary = False
        if seeding and nid not in seen_seed_nodes:
            if primary_seeds and used + chunk_len > budget_chars:
                seeding = False
            else:
                is_primary = True
                seen_seed_nodes.add(nid)
                primary_seeds.append(nid)
                used += chunk_len
                if len(primary_seeds) >= k or used >= budget_chars:
                    seeding = False

        seeds_info.append(
            {
                "rank": rank,
                "score": round(score, 4),
                "chunk_id": c.get("id"),
                "node_id": nid,
                "node_name": c.get("name"),
                "qualname": c.get("qualname"),
                "matched_terms": sorted(set(matched)),
                "selected_as_seed": is_primary,
            }
        )

    expansion_order = idx.expand(
        primary_seeds,
        hops=hops,
        min_confidence=0.0 if min_confidence is None else min_confidence,
        edge_dirs=ALL_EDGE_DIRS,
    )

    expansion_steps = []
    for dst, etype, direction, src in expansion_order:
        dst_node = idx.store.node(dst) or {}
        if _secret_path(dst_node.get("path") or ""):
            hidden += 1
            continue
        expansion_steps.append(
            {
                "from_node": src,
                "to_node": dst,
                "edge_type": etype,
                "direction": direction,
                "destination_name": dst_node.get("name", dst),
                "destination_kind": dst_node.get("kind"),
            }
        )

    retrieved_chunks = idx.retrieve(
        query,
        k=k,
        hops=hops,
        budget_chars=budget_chars,
        min_confidence=min_confidence,
        exclude_secrets=exclude_secrets,
        extra_secret_keywords=extra_secret_keywords,
        extra_secret_dirs=extra_secret_dirs,
    )

    final_chunks = []
    for rank, c in enumerate(retrieved_chunks, 1):
        nid = c["node_id"]
        is_seed = nid in seen_seed_nodes
        final_chunks.append(
            {
                "rank": rank,
                "chunk_id": c.get("id"),
                "node_id": nid,
                "name": c.get("name"),
                "qualname": c.get("qualname"),
                "path": c.get("path"),
                "provenance": "seed" if is_seed else "expanded_neighbor",
                "char_len": len(c.get("text") or ""),
            }
        )

    return {
        "query": query,
        "query_tokens": query_terms,
        "k": k,
        "hops": hops,
        "has_vectors": idx.vectors is not None,
        "vector_model": (idx.vector_meta or {}).get("model_id"),
        "vectors_unavailable": idx.vectors_unavailable,
        "seeds": seeds_info,
        "primary_seeds": primary_seeds,
        "expansion_steps": expansion_steps,
        "retrieved_chunks": final_chunks,
        "exclude_secrets": exclude_secrets,
        "secrets_hidden": hidden,
    }


def format_explain_edge(data: dict[str, Any]) -> str:
    """Format edge explanation as human-readable text."""
    if not data.get("found"):
        return f"No edge found between '{data['src']}' and '{data['dst']}': {data.get('reason', 'none')}\n"

    lines = [
        f"Edge explanation: {data['src']} <-> {data['dst']}",
        f"Matching edges ({len(data['edges'])}):",
    ]
    for i, e in enumerate(data["edges"], 1):
        direction = f"{e['src']} -> {e['dst']}"
        etype = e.get("type", "UNKNOWN")
        lines.append(f"  {i}. [{etype}] {direction}")
        # Shared with the MCP tools and the rag limitations block.
        lines.append(f"       {describe_edge(e)}")
        where = edge_cite(e)
        if where:
            lines.append(f"       open: {where}")
        for k, v in sorted(e.items()):
            if k not in ("src", "dst", "type", "confidence", "method", "evidence"):
                lines.append(f"       {k}: {v}")

    src_node = data.get("src_node")
    if src_node:
        lines.append(f"Source location:      {_location(src_node, 'unknown')}")
    dst_node = data.get("dst_node")
    if dst_node:
        lines.append(f"Destination location: {_location(dst_node, 'unknown')}")
    return "\n".join(lines) + "\n"


def _location(node: dict[str, Any], missing: str) -> str:
    """`path:start-end`, or the path alone for a node with no lines (a file)."""
    path = str(node.get("path", missing))
    if node.get("start_line") is None:
        return path
    return f"{path}:{node['start_line']}-{node.get('end_line', '?')}"


def format_explain_node(data: dict[str, Any]) -> str:
    """Format node explanation as human-readable text."""
    if not data.get("found"):
        reason = str(data.get("reason") or "unknown")
        if reason.startswith("ambiguous node: "):
            return f"Ambiguous node: {reason.removeprefix('ambiguous node: ')}\n"
        return f"Node not found: {reason}\n"

    n = data["node"]
    lines = [
        f"Node: {data['node_id']}",
        f"  Type:       {n.get('type')}",
        f"  Name:       {n.get('name')}",
        f"  Qualname:   {n.get('qualname', n.get('name'))}",
        f"  Kind:       {n.get('kind', 'n/a')}",
        f"  Location:   {_location(n, 'n/a')}",
        f"  Language:   {n.get('lang', 'n/a')}",
    ]
    if n.get("signature"):
        lines.append(f"  Signature:  {n['signature']}")
    if n.get("docstring"):
        lines.append(f"  Docstring:  {n['docstring'][:80]}...")

    lines.append(f"Incoming edges ({data['in_degree']}):")
    for e in data["in_edges"][:10]:
        lines.append(f"  <- [{e.get('type')}] {e.get('src')}")
    if data["in_degree"] > 10:
        lines.append(f"  ... and {data['in_degree'] - 10} more")

    lines.append(f"Outgoing edges ({data['out_degree']}):")
    for e in data["out_edges"][:10]:
        lines.append(f"  -> [{e.get('type')}] {e.get('dst')}")
    if data["out_degree"] > 10:
        lines.append(f"  ... and {data['out_degree'] - 10} more")

    lines.append(f"Chunks ({len(data['chunks'])}):")
    for c in data["chunks"]:
        lines.append(f"  - [{c['kind']}] {c['id']} ({c['char_len']} chars)")

    return "\n".join(lines) + "\n"


def format_explain_retrieval(data: dict[str, Any]) -> str:
    """Format retrieval explanation as human-readable text."""
    lines = [
        f"Retrieval Explanation for query: {data['query']!r}",
        f"Tokens: {data['query_tokens']}",
        "Dense vectors: "
        + (
            f"not used here (index has {data['vector_model']})"
            if data["has_vectors"]
            else data["vectors_unavailable"] or "none"
        ),
        "",
        f"Candidate seeds ({len(data['seeds'])} short-listed):",
    ]
    # The whole (k * 3) short list, not `[:k]`: a selected seed can sit below
    # rank k, since each must be the first chunk of a distinct node.
    for s in data["seeds"]:
        selected = "*" if s["selected_as_seed"] else " "
        lines.append(
            f" {selected} Rank {s['rank']:2d} | Score: {s['score']:.4f} | {s['node_id']} | matches: {s['matched_terms']}"
        )

    lines.append("")
    lines.append(f"Graph expansion ({len(data['expansion_steps'])} steps, hops={data['hops']}):")
    if not data["expansion_steps"]:
        lines.append("  (no graph neighbours expanded)")
    else:
        for step in data["expansion_steps"]:
            lines.append(
                f"  {step['from_node']} --[{step['edge_type']} ({step['direction']})]-> {step['to_node']}"
            )

    lines.append("")
    lines.append(f"Retrieved chunks returned ({len(data['retrieved_chunks'])}):")
    for c in data["retrieved_chunks"]:
        lines.append(
            f"  {c['rank']:2d}. [{c['provenance']}] {c['chunk_id']} ({c['name']}) in {c['path']} ({c['char_len']} chars)"
        )
    if data.get("secrets_hidden"):
        lines.append("")
        lines.append(
            f"{data['secrets_hidden']} secret-looking candidate(s) hidden "
            "(pass --include-secrets to show them)"
        )

    return "\n".join(lines) + "\n"
