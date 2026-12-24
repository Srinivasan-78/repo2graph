"""Explain graph edges, nodes, and retrieval results (Issue #309).

Also the whole-graph questions: import cycles, and symbols nothing seems to
use. Both are heuristics; the `*_NOTE` beside each says how it can be wrong.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .edgemeta import cite as edge_cite
from .edgemeta import describe as describe_edge
from .events import diagnostic
from .query import (
    ALL_EDGE_DIRS,
    RETRIEVE_BUDGET_CHARS,
    RRF_K,
    Index,
    Record,
    _cite_block,
    count_tokens,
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


# --- One question over several indexes (#396).


def open_indexes(dirs: list[str | Path]) -> list[tuple[str, Index]]:
    """(repo name, Index) per readable directory; the rest are skipped, loudly."""
    opened: list[tuple[str, Index]] = []
    seen: dict[str, int] = {}
    for d in dirs:
        try:
            idx = Index(Path(d))
        except (OSError, ValueError) as exc:
            diagnostic(f"warning: skipping index {d}: {exc}")
            continue
        name = str(idx.manifest.get("repo") or Path(d).resolve().parent.name or d)
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = f"{name}#{seen[name]}"
        opened.append((name, idx))
    if not opened:
        raise SystemExit("error: none of the --index directories could be read")
    return opened


_STANDS_FOR = "\x00stands_for"  # internal to the merge; never in a returned chunk


def merge_by_rank(per_index: list[tuple[str, list[Record]]]) -> list[Record]:
    """Interleave each index's ranked list by reciprocal rank, tagging the repo."""
    scored = []
    for order, (repo, records) in enumerate(per_index):
        for rank, r in enumerate(records, 1):
            scored.append((1.0 / (RRF_K + rank), order, rank, {**r, "repo": repo}))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    return [r for *_rest, r in scored]


def _fit(records: list[Record], cost: Callable[[Record], int], budget: int | None) -> list[Record]:
    """The records that fit, in rank order; `None` is the only unbounded value.

    0 here is what is *left* of a budget the header spent, not "no ceiling"
    (#482): callers map a caller's own 0 to None.
    """
    if budget is None:
        return records
    kept, used = [], 0
    for r in records:
        c = cost(r)
        if used + c <= budget:
            kept.append(r)
            used += c
    return kept


def retrieve(
    indexes: list[tuple[str, Index]], query: str, budget_chars: int, **kw: Any
) -> list[Record]:
    """`Index.retrieve` on each index, merged, under one character budget."""
    per = [(repo, idx.retrieve(query, budget_chars=budget_chars, **kw)) for repo, idx in indexes]
    room = None if budget_chars <= 0 else budget_chars
    merged = merge_by_rank(per)
    kept = _fit(merged, lambda r: len(r.get("text") or ""), room)
    # The merged set holds the budget strictly, unlike one index alone, which
    # returns its top match whole: say when a repository's best match is left out.
    tops: dict[str, Record] = {}
    for r in merged:  # rank order, so each repository's first record is its best
        tops.setdefault(str(r.get("repo") or "?"), r)
    left_out = [repo for repo, r in tops.items() if not any(k is r for k in kept)]
    if left_out:
        what = "the best match" if len(left_out) == 1 else "the best matches"
        diagnostic(
            f"note: {what} from {', '.join(left_out)} did not fit --budget "
            f"{budget_chars} and {'was' if len(left_out) == 1 else 'were'} left out; "
            "raise --budget to see them"
        )
    return kept


def _head(names: list[str], measure: Callable[[str], int], budget: int | None) -> str:
    """`# Context from N repositories: ...`, listing as many names as fit (#482).

    The full list whenever it fits; past that names are cut, the count last.
    """
    lead = f"# Context from {len(names)} repositories"
    full = f"{lead}: {', '.join(names)}\n\n"
    if budget is None or measure(full) <= budget:
        return full
    for k in range(len(names) - 1, 0, -1):
        cut = f"{lead}: {', '.join(names[:k])} and {len(names) - k} more\n\n"
        if measure(cut) <= budget:
            return cut
    return f"{lead}\n\n" if measure(f"{lead}\n\n") <= budget else ""


def pack_context(
    indexes: list[tuple[str, Index]],
    query: str,
    *,
    budget_chars: int = 24000,
    budget_tokens: int | None = None,
    count_tokens: Callable[[str], int] = count_tokens,
    token_margin: float = 0.0,
    **kw: Any,
) -> dict[str, Any]:
    """A cited pack drawn from every index, under one budget.

    Each index packs as it would alone (maps do not merge), and the chunks are
    interleaved by rank and re-cut to fit. The budget is accounted for exactly
    as `Index.pack_context` does, with the same `ContextPack` keys (#482).
    """
    per = []
    member_cut, member_omitted = False, 0
    for repo, idx in indexes:
        credit: list[int] = []
        pack = idx.pack_context(
            query,
            budget_chars=budget_chars,
            budget_tokens=budget_tokens,
            count_tokens=count_tokens,
            token_margin=token_margin,
            # Merged by rank below: filler from one index must not outrank
            # another's seeds.
            **{"fill": False, **kw},
            credit=credit,
        )
        # Each chunk carries what it shows besides itself, for the merge to count if it drops it.
        per.append(
            (repo, [{**c, _STANDS_FOR: n} for c, n in zip(pack["chunks"], credit, strict=True)])
        )
        # What a repository cut on its own never reaches `merged`: count it here.
        member_cut = member_cut or pack["truncated"]
        member_omitted += pack["omitted_chunk_count"]
    merged = merge_by_rank(per)

    def block(r: Record) -> str:
        return _cite_block({**r, "path": f"{r['repo']}:{r.get('path') or ''}"}, r.get("text") or "")

    use_tokens = budget_tokens is not None
    measure: Callable[[str], int] = count_tokens if use_tokens else len
    budget = budget_tokens if budget_tokens is not None else budget_chars
    if use_tokens and token_margin > 0 and budget > 0:
        budget = max(1, int(budget / (1 + token_margin)))
    bounded = budget > 0
    head = _head([n for n, _ in indexes], measure, budget if bounded else None)
    if not bounded:
        picked = merged
    elif use_tokens:
        picked, body = [], ""
        for r in merged:
            blk = block(r)
            if measure(head + body + blk) <= budget:
                picked.append(r)
                body += blk
    else:
        # The header is paid for out of the budget; what is left may be 0.
        room = max(0, budget - len(head))
        picked = _fit(merged, lambda r: len(block(r)), room)
    kept = {id(r) for r in picked}
    omitted = member_omitted + sum(1 + r[_STANDS_FOR] for r in merged if id(r) not in kept)
    truncated = member_cut or len(picked) < len(merged)
    picked = [{k: v for k, v in r.items() if k != _STANDS_FOR} for r in picked]
    markdown = head + "".join(block(r) for r in picked)
    return {
        "markdown": markdown,
        "chunks": picked,
        "seeds": [c for c in picked if c.get("why") == "seed"],
        "neighbors": [c for c in picked if c.get("why") != "seed"],
        "truncated": truncated,
        "repos": [n for n, _ in indexes],
        "query": query,
        "used_chars": len(markdown),
        "tokens_used": count_tokens(markdown),
        "budget_chars": budget_chars,
        "tokens_budget": budget_tokens or 0,
        "budget_unit": "tokens" if use_tokens else "characters",
        "source_text_chars": sum(len(c.get("text") or "") for c in picked),
        "rendered_context_chars": len(markdown),
        "budget_exhausted": truncated or omitted > 0,
        "omitted_chunk_count": omitted,
        "token_count_method": getattr(count_tokens, "token_count_method", "caller-supplied"),
        "token_safety_margin": token_margin if use_tokens else 0.0,
    }
