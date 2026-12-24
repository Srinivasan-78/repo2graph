"""MCP retrieval tools: repo map, search, neighbours, symbol lookup, and read."""

from __future__ import annotations

import difflib
import re
import weakref
from collections import defaultdict
from collections.abc import Callable, Container, Iterable
from typing import Any

from ..edgemeta import cite as edge_cite
from ..edgemeta import constructor_class, is_test_path
from ..query import (
    ALL_EDGE_DIRS,
    CONFIDENCE_GATED_EDGE_TYPES,
    QUALNAME_SEP_RE,
    Index,
    _fit_lines,
    _header_len,
    count_tokens,
    disarm_cites,
)
from .common import (
    BUDGET_DEFAULTED,
    BUDGET_RAISED,
    CURSOR_RESERVE_TOKENS,
    DEFAULT_PATH_EDGE_TYPES,
    EMPTY_RESULT,
    MCP_BUDGET_TOKENS,
    MCP_FIND_LIMIT,
    MCP_IMPACT_HOPS,
    MCP_IMPACT_LIMIT,
    MCP_MAX_BUDGET_TOKENS,
    MCP_MAX_FIND_LIMIT,
    MCP_MAX_HOPS,
    MCP_MAX_IMPACT_HOPS,
    MCP_MAX_IMPACT_VISITED,
    MCP_MAX_K,
    MCP_MAX_NEIGHBOURS,
    MCP_MAX_NODE_ID_CHARS,
    MCP_MAX_PAGED_NEIGHBOURS,
    MCP_MAX_PATH_HOPS,
    MCP_MAX_PATH_VISITED,
    MCP_MAX_PATHS,
    MCP_MAX_QUERY_CHARS,
    MCP_MAX_READ_CHARS,
    MCP_MAX_READ_CONTEXT,
    MCP_MAX_SEARCH_NEIGHBOURS,
    MCP_MIN_BUDGET_TOKENS,
    MCP_NEIGHBOUR_LIMIT,
    MCP_PATH_HOPS,
    MCP_PATH_PATHS,
    MCP_READ_CONTEXT,
    MCP_TOKEN_MARGIN,
    PATH_EDGE_TYPES,
    SECRET_RULES,
    CursorError,
    PagedText,
    _clamp,
    _cochange_pairs,
    _containing_file,
    _defaulted_notes,
    _edge_note,
    _edge_record,
    _int,
    _label,
    _node_fields,
    _path_secret,
    _staleness_note,
    _str,
    args_digest,
    decode_cursor,
    dumps,
    encode_cursor,
    index_identity,
    rel_path,
    secret_path,
    with_next_cursor,
)
from .schemas import ToolError

#: Leads an unpaged repo_search reply whose results were cut to fit the budget.
SEARCH_SEED_SKIPPED = (
    "_note: a result larger than this page's budget was skipped; "
    "raise budget_tokens to see it._\n\n"
)


def _tokens_up(text: str) -> int:
    return (len(text) + 3) // 4


def _worst_tail_tokens() -> int:
    """What a reply can add after its budget is set: the longest of each later note,
    the "no content fit" message and a page's cursor line."""
    big = {"budget": MCP_MAX_BUDGET_TOKENS, "ceiling": MCP_MAX_BUDGET_TOKENS}
    cut = max(_tokens_up(SEARCH_CUT.format(**big)), _tokens_up(SEARCH_CUT_AT_CEILING.format(**big)))
    page = _tokens_up(SEARCH_PAGE_CUT.format(**big)) + _tokens_up(SEARCH_SEED_SKIPPED)
    raised = _tokens_up(
        BUDGET_RAISED.format(given=-(10**9), floor=big["budget"], ceiling=big["budget"])
    )
    return _tokens_up(EMPTY_RESULT.format(**big)) + max(cut, page + CURSOR_RESERVE_TOKENS) + raised


def _search_budget(budget_tokens: Any, note: str, reserve_tokens: int) -> tuple[int, str]:
    """(budget, note) for repo_search: the default for a non-budget, and never below
    what this reply's own notes and the "no content fit" message need."""
    budget = MCP_BUDGET_TOKENS if budget_tokens is None else _int(budget_tokens, MCP_BUDGET_TOKENS)
    if budget <= 0:
        defaulted = BUDGET_DEFAULTED.format(
            given=budget, default=MCP_BUDGET_TOKENS, ceiling=MCP_MAX_BUDGET_TOKENS
        )
        return MCP_BUDGET_TOKENS, defaulted
    floor = max(MCP_MIN_BUDGET_TOKENS, _tokens_up(note) + reserve_tokens + _worst_tail_tokens())
    if budget < floor:
        raised = BUDGET_RAISED.format(given=budget, floor=floor, ceiling=MCP_MAX_BUDGET_TOKENS)
        return floor, raised
    return min(budget, MCP_MAX_BUDGET_TOKENS), ""


SEARCH_CUT = (
    "_note: results were cut to fit budget_tokens={budget} (max {ceiling}); raise it "
    'or page with cursor="" to see the rest._\n\n'
)
#: The same cut at the ceiling, where raising the budget is no longer an option.
SEARCH_CUT_AT_CEILING = (
    '_note: results were cut to fit budget_tokens={budget}, the maximum; page with cursor="" '
    "to see the rest._\n\n"
)
#: A page whose rendered text was trimmed to fit: paging does not bring that part back.
SEARCH_PAGE_CUT = (
    "_note: this page was cut to fit budget_tokens={budget}; raise it (max {ceiling}) "
    "to see the whole page._\n\n"
)


def tool_repo_map(index: Index) -> str:
    """The repo map, plus a staleness note when the working tree has moved."""
    return _staleness_note(index) + index.map_prepend(secret_path)


def _say_when_empty(text: str, pack: dict[str, Any], paged: bool, budget: int) -> str:
    """`text`, saying why when it holds no code: no match, a page whose seed was
    too large, or a budget too small for one line."""
    no_match = "No matches. Try other words, or a symbol name."
    if not text.strip() and paged and pack.get("skipped_seeds"):
        # SEARCH_SEED_SKIPPED already says why this page is empty.
        if pack.get("next_seed_offset") is not None:
            return "Nothing else fit on this page; continue with next_cursor."
        # The last seed was the one too large: no later page holds it.
        return EMPTY_RESULT.format(budget=budget, ceiling=MCP_MAX_BUDGET_TOKENS)
    if not text.strip():
        return (
            EMPTY_RESULT.format(budget=budget, ceiling=MCP_MAX_BUDGET_TOKENS)
            if pack.get("chunks") or pack.get("truncated")
            else no_match
        )
    if not pack.get("chunks") and not pack.get("truncated"):
        # The repo map alone: say so, or an agent reads the map as the answer.
        return text.rstrip().removesuffix("---").rstrip() + "\n\n" + no_match
    return text


def tool_repo_search(
    index: Index,
    query: str,
    k: Any = 8,
    hops: Any = 1,
    budget_tokens: Any = None,
    neighbours: Any = "full",
    max_neighbours: Any = None,
    cursor: Any = None,
    repo_map: Any = None,
    detail: Any = None,
    path_prefix: Any = None,
    lang: Any = None,
    reserve_tokens: int = 0,
) -> str:
    """Cited markdown for `query`, bounded by budget_tokens.

    `reserve_tokens` is held back for notes the server prepends afterwards, so
    the whole reply still fits `budget_tokens`.

    `repo_map` true opens with the repository overview, false never does, and
    by default it is added out of budget the code did not need.
    A `cursor` (even "") opts into paging: each page holds the next `k` seeds
    and, while more remain, ends with a `next_cursor:` line. None is unpaged.
    """
    long_query = len(_str(query, MCP_MAX_QUERY_CHARS + 1)) > MCP_MAX_QUERY_CHARS
    query = _str(query, MCP_MAX_QUERY_CHARS)
    if not query.strip():
        return ToolError(
            "repo_search needs a non-empty `query`: a question, search terms or a "
            "symbol name (e.g. 'pack_context' or 'how does export work')."
        )
    scope: dict[str, Any] = {}
    lead = (
        f"_note: query is longer than {MCP_MAX_QUERY_CHARS} characters; searched the "
        f"first {MCP_MAX_QUERY_CHARS}._\n\n"
        if long_query
        else ""
    )
    if isinstance(path_prefix, str) and path_prefix.strip():
        if len(path_prefix) > 1024:  # cutting it would widen the search
            return ToolError("`path_prefix` is longer than 1024 characters.")
        scope["path_prefix"] = rel_path(path_prefix)
    if isinstance(lang, str) and lang.strip():
        scope["lang"], lang_note = _resolve_lang(index, _str(lang, 32))
        lead += lang_note
    if detail == "outline":
        if cursor is not None or budget_tokens is not None:
            return ToolError(
                "detail='outline' is one unpaged list of up to 20 locations: it takes no "
                "`cursor` or `budget_tokens`. Drop them, or use the default detail."
            )
        lines = index.outline(
            query,
            extra_secret_keywords=SECRET_RULES["keywords"] or None,
            extra_secret_dirs=SECRET_RULES["dirs"] or None,
            **scope,
        )
        return lead + ("\n".join(lines) or "No matches. Try other words.")
    paged = cursor is not None
    offset = 0
    digest = identity = ""
    if paged:
        digest = args_digest(
            "repo_search", {"query": query, "hops": _clamp(hops, 1, 0, MCP_MAX_HOPS), **scope}
        )
        identity = index_identity(index)
        try:
            offset = decode_cursor(cursor, "repo_search", digest, identity)
        except CursorError as exc:
            return ToolError(str(exc))
    note = lead + _defaulted_notes(
        k=(k, 8), hops=(hops, 1), budget_tokens=(budget_tokens, MCP_BUDGET_TOKENS)
    )
    budget, budget_note = _search_budget(budget_tokens, note, reserve_tokens)
    note += budget_note
    room = max(1, budget - (len(note) + 3) // 4 - reserve_tokens)
    if paged:
        # The continuation line is paid for out of the page's own budget.
        room = max(1, room - CURSOR_RESERVE_TOKENS)
    room = max(1, int(room / (1 + MCP_TOKEN_MARGIN)))
    nbr_mode = _str(neighbours, 10).lower()
    if nbr_mode not in ("full", "cite"):
        nbr_mode = "full"
    max_nbrs = (
        _clamp(max_neighbours, 10, 0, MCP_MAX_SEARCH_NEIGHBOURS)
        if max_neighbours is not None
        else None
    )
    # Passed only when asked for, so the plain call stays exactly as it was.
    asked: dict[str, Any] = {"seed_offset": offset, **scope} if paged else {**scope}
    if isinstance(repo_map, bool):
        asked["repo_map"] = repo_map
    pack = index.pack_context(
        query,
        k=_clamp(k, 8, 1, MCP_MAX_K),
        hops=_clamp(hops, 1, 0, MCP_MAX_HOPS),
        budget_tokens=room,
        exclude_secrets=True,
        extra_secret_keywords=SECRET_RULES["keywords"] or None,
        extra_secret_dirs=SECRET_RULES["dirs"] or None,
        neighbours=nbr_mode,
        max_neighbours=max_nbrs,
        **asked,
    )
    text: str = str(pack.get("markdown") or "")
    cut = bool(pack.get("truncated"))
    lines_cut = False
    if count_tokens(text) > room:
        text = _fit_cited(text, room, count_tokens)
        cut = lines_cut = True
    if cut and not paged:
        template = SEARCH_CUT if budget < MCP_MAX_BUDGET_TOKENS else SEARCH_CUT_AT_CEILING
        cut_note = template.format(budget=budget, ceiling=MCP_MAX_BUDGET_TOKENS)
        note += cut_note
        # The note is paid for out of the same budget as the text it warns about.
        fit = max(1, room - (len(cut_note) + 3) // 4)
        if count_tokens(text) > fit:
            text = _fit_cited(text, fit, count_tokens)
    text = _say_when_empty(text, pack, paged, budget)
    if not paged:
        return note + text
    if lines_cut:
        note += SEARCH_PAGE_CUT.format(budget=budget, ceiling=MCP_MAX_BUDGET_TOKENS)
    if pack.get("skipped_seeds"):
        note += SEARCH_SEED_SKIPPED
    next_offset = pack.get("next_seed_offset")
    next_cursor = (
        encode_cursor("repo_search", digest, next_offset, identity)
        if next_offset is not None
        else None
    )
    return with_next_cursor(note + text, next_cursor)


#: Language names besides an extension (`py`, `ts`) that mean an indexed one.
_LANG_ALIASES = {"golang": "go", "c#": "csharp", "c++": "cpp", "js": "javascript"}


def _resolve_lang(index: Index, lang: str) -> tuple[str, str]:
    """(language to filter by, note) for a client's `lang`: `py` means python.

    The note names the indexed languages when `lang` matches none of them.
    """
    want = lang.strip().lower()
    known = _aux(index)["langs"]
    if want in known or not known:
        return want, ""
    from ..parse import EXT_LANG

    alias = _LANG_ALIASES.get(want) or EXT_LANG.get("." + want.lstrip("."), "")
    if alias in known:
        return alias, ""
    return want, (
        f"_note: nothing in this index is in lang={lang.strip()!r}; it holds "
        f"{', '.join(sorted(known))}._\n\n"
    )


def _min_confidence(value: Any) -> float:
    """A 0..1 confidence floor from a client argument; anything else means 0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    conf = float(value)
    return min(max(conf, 0.0), 1.0) if conf == conf else 0.0


#: Candidates named when a plain name fits several symbols.
MAX_CANDIDATES = 5

#: `repo_neighbours` output formats. Markdown is the agent-facing default; JSON
#: is the same rows with their fields, for a program such as an editor (#400).
NEIGHBOUR_FORMATS = ("markdown", "json")


def _neighbour_format(value: Any) -> tuple[bool, str]:
    """(as_json, note) for a client's `format`; anything unknown means markdown, said so."""
    if value is None:
        return False, ""
    fmt = _str(value, 40).strip().lower()
    if fmt in NEIGHBOUR_FORMATS:
        return fmt == "json", ""
    return False, (
        f"_note: format={repr(value)[:40]} is not one of {', '.join(NEIGHBOUR_FORMATS)}; "
        f"used markdown._\n\n"
    )


def _neighbour_line(index: Index, row: tuple[str, str, str, str]) -> str:
    dst, etype, direction, src = row
    return f"- {etype} {direction}: {_label(index, dst)}{_edge_note(index, src, dst, etype, direction)}"


def _neighbour_record(index: Index, row: tuple[str, str, str, str]) -> dict[str, Any]:
    """One `repo_neighbours` row as JSON: the edge, then the node it reaches."""
    dst, etype, direction, src = row
    edge = _edge_record(index, src, dst, etype, direction) or {}
    conf = edge.get("confidence")
    candidates = edge.get("candidate_count")
    count = edge.get("count")
    return {
        "edge": etype,
        "direction": direction,
        **_node_fields(index, dst),
        "via": src,
        "at": edge_cite(edge),
        "confidence": float(conf)
        if isinstance(conf, (int, float)) and not isinstance(conf, bool)
        else None,
        "candidate_count": candidates if isinstance(candidates, int) else None,
        "count": count if isinstance(count, int) and not isinstance(count, bool) else None,
    }


def _cochange_records(index: Index, node_id: str, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Files co-edited with `node_id`'s file (history is recorded per file), and
    whether more than `limit` of them exist."""
    file_id = _containing_file(index, node_id)
    if file_id is None:
        return [], False
    pairs = _cochange_pairs(index, file_id)
    return [
        {
            "node_id": dst,
            "path": (index.store.node(dst) or {}).get("path") or dst,
            "count": edge.get("count") or 0,
        }
        for dst, edge in pairs[:limit]
    ], len(pairs) > limit


def _neighbours_json(
    index: Index,
    node_id: str,
    rows: list[tuple[str, str, str, str]],
    limit: int,
    truncated: bool,
    hops: int,
    **extra: Any,
) -> str:
    cochange, cochange_truncated = _cochange_records(index, node_id, limit)
    return dumps(
        {
            "node": _node_fields(index, node_id),
            "hops": hops,
            "neighbours": [_neighbour_record(index, row) for row in rows],
            "cochange": cochange,
            "truncated": truncated,
            "cochange_truncated": cochange_truncated,
            **extra,
        },
    )


def tool_repo_neighbours(
    index: Index,
    node_id: str,
    hops: Any = 1,
    limit: Any = MCP_NEIGHBOUR_LIMIT,
    min_confidence: Any = 0.0,
    cursor: Any = None,
    format: Any = None,
    reserve_tokens: int = 0,
) -> str:
    """Graph traversal from `node_id`, then the TESTS edges on `node_id` itself.

    A `cursor` (even "") opts into paging: `limit` rows per page, with a
    `next_cursor:` line while more remain. None is the unpaged answer.
    `format="json"` returns the same rows as a JSON object instead of markdown.
    """
    node_id = _str(node_id, MCP_MAX_NODE_ID_CHARS)
    if not node_id.strip():
        return ToolError(
            "repo_neighbours needs a `node_id`: a symbol name, a file path, or an id "
            "(file:<path>, sym:<path>::<qualname>, dir:<path>) from repo_find_symbol."
        )
    given, node_id = node_id, resolve_node(index, node_id)
    if isinstance(node_id, ToolError):
        return node_id
    if _path_secret(index, node_id):
        return ToolError("repo_neighbours refuses a secret-excluded node id.")
    note = _defaulted_notes(hops=(hops, 1), limit=(limit, MCP_NEIGHBOUR_LIMIT))
    note += _first_of_note(index, given, node_id)
    as_json, format_note = _neighbour_format(format)
    note += format_note
    limit = _clamp(limit, MCP_NEIGHBOUR_LIMIT, 1, MCP_MAX_NEIGHBOURS)
    floor = _min_confidence(min_confidence)
    if cursor is not None:
        return _paged_neighbours(
            index,
            node_id,
            _clamp(hops, 1, 0, MCP_MAX_HOPS),
            limit,
            floor,
            cursor,
            note,
            as_json,
            reserve_tokens,
        )
    depth = _clamp(hops, 1, 0, MCP_MAX_HOPS)
    # `hops=0` expands no edge, and the node's own TESTS links are not a hop.
    groups, totals, counted = _first_hop(index, node_id, min(depth, 1), floor)
    total = sum(totals.values())
    rows = _fair_share(groups, limit)
    further: list[tuple[str, str, str, str]] = []
    if depth > 1:
        # Every direct neighbour, sampled or not: none is "further".
        by_dst: dict[str, list[tuple[str, str, str, str]]] = {}
        for row in _walk_rows(index, node_id, depth, floor):
            if row[3] != node_id and row[0] != node_id and row[0] not in counted:
                by_dst.setdefault(row[0], []).append(row)
        # A few edges per node first, for spread; then the rest, so the total is right.
        spread = index.expand(
            [node_id],
            hops=depth,
            edge_types=_NEIGHBOUR_EDGES,
            per_hop=6,
            edge_dirs=ALL_EDGE_DIRS,
            min_confidence=floor,
            max_results=MCP_MAX_PAGED_NEIGHBOURS + 1,
            skip=lambda nid: _path_secret(index, nid),
        )
        for dst in dict.fromkeys([*(row[0] for row in spread), *by_dst]):
            further += by_dst.pop(dst, [])
        total += len(further)
        rows += further[: max(0, limit - len(rows))]
    if as_json:
        return note + _neighbours_json(
            index, node_id, rows, limit, len(rows) < total, depth, counts=totals
        )
    lines = [f"neighbours of {_label(index, node_id)}:"]
    lines += [_neighbour_line(index, row) for row in rows]
    if len(rows) < total:
        counts_text = ", ".join(f"{name} {n}" for name, n in totals.items())
        if further:
            counts_text += f", further {len(further)}"
        lines.append(f"... (truncated at {limit} neighbours) In all: {counts_text}.")
    if len(lines) == 1:
        lines.append("- (none)")
    return note + "\n".join(lines)


# Everything but TESTS, which `_tests_of` lists, and CALLS_EXTERNAL, whose
# stdlib calls would crowd out the repository's own rows.
_NEIGHBOUR_EDGES = PATH_EDGE_TYPES - {"TESTS", "CALLS_EXTERNAL"}
# What a reader asks about first. A function's own nested helpers come last.
_NEIGHBOUR_ORDER = (
    "CALLS in",
    "CALLS out",
    "INHERITS in",
    "INHERITS out",
    "IMPORTS in",
    "IMPORTS out",
    "TESTS in",
    "TESTS out",
)


def _links(index: Index, src: str, floor: float) -> dict[str, list[tuple[str, str]]]:
    """The (edge type, direction) rows each neighbour of `src` gets.

    Its surest link, the reading order only between equals: a 0.2 guess that
    `_auth` calls `send` must not hide that `send` surely calls `_auth`, and a
    nested helper that is also called is a callee. Calls both ways get both rows,
    so "what does it call" is answered for a mutual pair too.
    """
    rank = {name: i for i, name in enumerate(_NEIGHBOUR_ORDER)}
    held: dict[str, dict[tuple[str, str], tuple[float, int]]] = defaultdict(dict)
    for dst, etype, way, edge in index.store.neighbours(src):
        conf = _min_confidence(edge.get("confidence", 1.0))
        if etype in _NEIGHBOUR_EDGES and (
            conf >= floor or etype not in CONFIDENCE_GATED_EDGE_TYPES
        ):
            score = (-conf, rank.get(f"{etype} {way}", 99))
            keys = held[dst]
            keys[(etype, way)] = min(score, keys.get((etype, way), score))
    out: dict[str, list[tuple[str, str]]] = {}
    both = (("CALLS", "in"), ("CALLS", "out"))
    for dst, keys in held.items():
        shown = {min(keys, key=keys.__getitem__)}
        if all(k in keys for k in both):
            shown.update(both)
        out[dst] = sorted(shown, key=keys.__getitem__)
    return out


def _walk_rows(
    index: Index, node_id: str, hops: int, floor: float
) -> list[tuple[str, str, str, str]]:
    """Every row within `hops` of `node_id`, in one deterministic order. Paged and
    unpaged answers both label their rows from this."""
    walk = index.expand(
        [node_id],
        hops=hops,
        edge_types=_NEIGHBOUR_EDGES,
        per_hop=MCP_MAX_PAGED_NEIGHBOURS,
        edge_dirs=ALL_EDGE_DIRS,
        min_confidence=floor,
        max_results=MCP_MAX_PAGED_NEIGHBOURS + 1,
        skip=lambda nid: _path_secret(index, nid),
    )
    links: dict[str, dict[str, list[tuple[str, str]]]] = {}
    rows = []
    for dst, found, side, src in walk:
        if src not in links:
            links[src] = _links(index, src, floor)
        rows += [(dst, etype, way, src) for etype, way in links[src].get(dst, [(found, side)])]
    return rows


def _first_hop(
    index: Index, node_id: str, hops: int, floor: float
) -> tuple[dict[str, list[tuple[str, str, str, str]]], dict[str, int], set[str]]:
    """Every direct neighbour that may be shown, by "EDGE direction", the surest
    first; how many each group holds before `expand` samples them; and the ids
    counted, so a deeper walk does not report one of them again as "further"."""
    groups: dict[str, list[tuple[str, str, str, str]]] = {name: [] for name in _NEIGHBOUR_ORDER}
    links = _links(index, node_id, floor)
    # The edge records already read, so ranking below never re-reads the adjacency.
    direct: dict[tuple[str, str, str], dict[str, Any]] = {}
    for dst, etype, way, edge in index.store.neighbours(node_id):
        direct.setdefault((dst, etype, way), edge)
    totals: dict[str, int] = {}
    counted: set[str] = set()
    sampled: set[str] = set()
    for dst, found, side, _ in index.expand(
        [node_id],
        hops=hops,
        edge_types=_NEIGHBOUR_EDGES,
        per_hop=MCP_MAX_PAGED_NEIGHBOURS,
        edge_dirs=ALL_EDGE_DIRS,
        min_confidence=floor,
        skip=lambda nid: _path_secret(index, nid),
    ):
        sampled.add(dst)
        for etype, way in links.get(dst, [(found, side)]):
            groups.setdefault(f"{etype} {way}", []).append((dst, etype, way, node_id))
    if hops:
        for dst, ways in links.items():
            # The seed itself is not its own neighbour (`expand` leaves it out too).
            if dst != node_id and not _path_secret(index, dst):
                for etype, way in ways:
                    key = f"{etype} {way}"
                    if dst not in sampled:
                        groups.setdefault(key, []).append((dst, etype, way, node_id))
                    totals[key] = totals.get(key, 0) + 1
                counted.add(dst)
    for dst, way, _ in _tests_of(index, node_id, floor):
        if not _path_secret(index, dst):
            groups.setdefault(f"TESTS {way}", []).append((dst, "TESTS", way, node_id))
            totals[f"TESTS {way}"] = totals.get(f"TESTS {way}", 0) + 1

    def unsure(row: tuple[str, str, str, str]) -> tuple[float, bool]:
        edge = direct.get((row[0], row[1], row[2])) or {}
        path = (index.store.node(row[0]) or {}).get("path") or ""
        confidence = edge.get("confidence", 1.0)
        sure = confidence if isinstance(confidence, (int, float)) else 0.0
        return -float(sure), row[1] != "TESTS" and is_test_path(path)

    groups = {name: sorted(rows, key=unsure) for name, rows in groups.items() if rows}
    rank_all = {name: i for i, name in enumerate(_NEIGHBOUR_ORDER)}
    return (
        groups,
        {
            name: max(totals.get(name, 0), len(groups.get(name, ())))
            for name in sorted(set(totals) | set(groups), key=lambda n: rank_all.get(n, 99))
        },
        counted,
    )


def _fair_share(
    groups: dict[str, list[tuple[str, str, str, str]]], limit: int
) -> list[tuple[str, str, str, str]]:
    """Up to `limit` rows, taking turns between groups so none crowds the rest out."""
    share = dict.fromkeys(groups, 0)
    left = limit
    while left:
        open_ = [name for name, rows in groups.items() if share[name] < len(rows)]
        if not open_:
            break
        for name in open_[:left]:
            share[name] += 1
        left -= min(left, len(open_))
    return [row for name, rows in groups.items() for row in rows[: share[name]]]


def _tests_of(index: Index, node_id: str, floor: float) -> list[tuple[str, str, float]]:
    """`node_id`'s TESTS edges at or above `floor`, most confident first."""
    rows = []
    for dst, etype, direction, edge in index.store.neighbours(node_id):
        if etype != "TESTS":
            continue
        try:
            conf = float(edge.get("confidence", 1.0))
        except (TypeError, ValueError):
            conf = 0.0
        if conf >= floor:
            rows.append((dst, direction, conf))
    rows.sort(key=lambda r: (-r[2], r[0]))
    return rows


def _paged_neighbours(
    index: Index,
    node_id: str,
    hops: int,
    limit: int,
    floor: float,
    cursor: Any,
    note: str,
    as_json: bool = False,
    reserve_tokens: int = 0,
) -> str:
    """One page of `repo_neighbours`: rows [offset, offset + limit) of the full walk.

    Unlike the unpaged answer (a few edges per node per hop), a page is a window
    on one complete, deterministic walk of every edge, bounded in total. The
    node's own TESTS edges follow the walk.
    """
    digest = args_digest(
        "repo_neighbours", {"node_id": node_id, "hops": hops, "min_confidence": floor}
    )
    identity = index_identity(index)
    try:
        offset = decode_cursor(cursor, "repo_neighbours", digest, identity)
    except CursorError as exc:
        return ToolError(str(exc))
    walk = _walk_rows(index, node_id, hops, floor)
    walk += [
        (dst, "TESTS", direction, node_id) for dst, direction, _ in _tests_of(index, node_id, floor)
    ]
    capped = len(walk) > MCP_MAX_PAGED_NEIGHBOURS
    rows = [
        row
        for row in walk[:MCP_MAX_PAGED_NEIGHBOURS]
        if not secret_path((index.store.node(row[0]) or {}).get("path") or "")
    ]
    # Rows stop at `limit` or the token ceiling; the header, cap note and cursor
    # line are paid for up front.
    label = _label(index, node_id)
    room = int(MCP_MAX_BUDGET_TOKENS / (1 + MCP_TOKEN_MARGIN))
    room -= CURSOR_RESERVE_TOKENS + count_tokens(note) + 2 + reserve_tokens
    room -= count_tokens(f"neighbours of {label} (rows {offset + 1}-{offset + limit}):")
    room -= count_tokens(f"... (paging stops at {MCP_MAX_PAGED_NEIGHBOURS} neighbours)")
    if as_json:
        # The object's own envelope (node, cochange) is paid for up front too.
        room -= count_tokens(_neighbours_json(index, node_id, [], limit, False, hops))
    body: list[str] = []
    end = offset
    for row in rows[offset:]:
        if len(body) >= limit:
            break
        line = dumps(_neighbour_record(index, row)) if as_json else _neighbour_line(index, row)
        if body and count_tokens("\n".join([*body, line])) > room:
            break
        body.append(line)
        end += 1
    next_cursor = (
        encode_cursor("repo_neighbours", digest, end, identity) if end < len(rows) else None
    )
    if as_json:
        page = PagedText(
            note
            + _neighbours_json(
                index,
                node_id,
                rows[offset:end],
                limit,
                capped,  # every page, so a client can stop paging before the ceiling
                hops,
                next_cursor=next_cursor,
            )
        )
        # A field of the object, not a trailing line, so the reply stays JSON.
        page.next_cursor = next_cursor
        return page
    header = (
        f"neighbours of {label} (rows {offset + 1}-{end}):" if body else f"neighbours of {label}:"
    )
    lines = [header, *body] if body else [header, "- (none)"]
    if capped and end >= len(rows):
        lines.append(f"... (paging stops at {MCP_MAX_PAGED_NEIGHBOURS} neighbours)")
    return with_next_cursor(note + "\n".join(lines), next_cursor)


_AUX_CACHE: weakref.WeakKeyDictionary[Index, dict[str, Any]] = weakref.WeakKeyDictionary()
_BY_PATH_CACHE: weakref.WeakKeyDictionary[Index, dict[str, list[dict[str, Any]]]] = (
    weakref.WeakKeyDictionary()
)


def _chunk_body_lines(c: dict[str, Any]) -> list[str] | None:
    """Extract physical source lines covering [start_line, end_line]."""
    if c.get("type") == "file_residual":
        return None
    start, end = c.get("start_line"), c.get("end_line")
    if not isinstance(start, int) or not isinstance(end, int) or end < start:
        return None
    lines = (c.get("text") or "").split("\n")
    # The header is counted by its own shape, never derived from the citation
    # range: split parts, cut over-long lines and redaction all break that.
    header_len = _header_len(lines)
    body = lines[header_len:]
    if body and body[-1] == "":
        body.pop()
    if not body:
        return None
    return body


def _aux(index: Index) -> dict[str, Any]:
    """Build and cache symbol name lookups and path chunks for `index`."""
    cached = _AUX_CACHE.get(index)
    if cached is not None:
        return cached
    exact: dict[str, list[str]] = defaultdict(list)
    ci: dict[str, list[str]] = defaultdict(list)
    last_seg: dict[str, list[str]] = defaultdict(list)
    # Symbol and file nodes by their file, for `repo_find_symbol(path, line)`.
    in_file: dict[str, list[str]] = defaultdict(list)
    langs: set[str] = set()
    for node in index.store.iter_nodes():
        node_id = node["id"]
        name = node.get("name") or ""
        qual = node.get("qualname") or ""
        if name:
            exact[name].append(node_id)
            ci[name.lower()].append(node_id)
        if qual:
            seg = QUALNAME_SEP_RE.split(qual)[-1]
            if seg and seg != name:
                last_seg[seg].append(node_id)
        if node.get("type") in ("symbol", "file") and node.get("path"):
            in_file[node["path"]].append(node_id)
            if node.get("lang"):
                langs.add(str(node["lang"]).lower())
    built = {
        "exact": dict(exact),
        "ci": dict(ci),
        "last_seg": dict(last_seg),
        "in_file": dict(in_file),
        "langs": langs,
    }
    _AUX_CACHE[index] = built
    return built


def _chunks_by_path(index: Index) -> dict[str, list[dict[str, Any]]]:
    """Lazily index chunk bodies by path so symbol lookups avoid loading SQLite chunks."""
    cached = _BY_PATH_CACHE.get(index)
    if cached is not None:
        return cached
    by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    residuals: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in index.chunks:
        p = c.get("path")
        if not p:
            continue
        if c.get("type") == "file_residual":
            residuals[p].append(c)
            continue
        body_lines = _chunk_body_lines(c)
        if body_lines is None:
            continue
        by_path[p].append(
            {"start_line": c["start_line"], "end_line": c["end_line"], "lines": body_lines}
        )
    for p, parts in residuals.items():
        runs = [r for c in parts for r in _residual_runs(index, c, whole=len(parts) == 1)]
        # One over-long line is split across chunks under the same number: each
        # piece is a fragment, not the line, so that line is not served at all.
        # Parts also overlap by a few lines; those agree and are served.
        texts: dict[int, set[str]] = defaultdict(set)
        for r in runs:
            for n, line in enumerate(r["lines"], r["start_line"]):
                texts[n].add(line)
        # Identical pieces (a run of `#`) agree too: a line as long as a split piece
        # may itself be a piece, so it is not served as the whole line.
        from ..chunks import MAX_CHARS

        by_path[p].extend(
            r
            for r in runs
            if all(
                len(texts[n]) == 1 and len(next(iter(texts[n]))) < MAX_CHARS - 1
                for n in range(r["start_line"], r["end_line"] + 1)
            )
        )
    for entries in by_path.values():
        entries.sort(key=lambda e: (e["start_line"], e["end_line"]))
    built = dict(by_path)
    _BY_PATH_CACHE[index] = built
    return built


def _residual_runs(index: Index, c: dict[str, Any], whole: bool) -> list[dict[str, Any]]:
    """A file-residual chunk as contiguous runs of source lines.

    The residual is the file with every symbol's span cut out (chunks.py), so
    its k-th body line is the k-th line of [start, end] no symbol covers. If
    the counts disagree the lines cannot be placed, and none are served. A
    residual `whole` (one chunk, not split) was only stripped of blank lines at
    its ends, so the file's other uncovered lines are served blank.
    """
    start, end = c.get("start_line"), c.get("end_line")
    if not isinstance(start, int) or not isinstance(end, int) or end < start:
        return []
    path = c.get("path") or ""
    from ..security import redact_content

    # Before slicing: a line range could cut a PEM body from the markers that
    # identify it, and the index may have been built with redaction off.
    text = redact_content(c.get("text") or "", path=path)[0]
    # A part before the last keeps its final newline: not one more line.
    lines = text.removesuffix("\n").split("\n")
    from ..chunks import CUT_MARKER_RE

    # The markers stand for symbol lines, which `covered` below leaves out.
    body = [ln for ln in lines[_header_len(lines) :] if not CUT_MARKER_RE.fullmatch(ln)]
    total = (index.store.node(f"file:{path}") or {}).get("lines")
    last = total if whole and isinstance(total, int) and total >= end else end
    first = 1 if whole else start
    covered: set[int] = set()
    for node_id in _aux(index)["in_file"].get(path, ()):
        node = index.store.node(node_id) or {}
        s_start, s_end = node.get("start_line"), node.get("end_line")
        if node.get("type") == "symbol" and isinstance(s_start, int) and isinstance(s_end, int):
            covered.update(range(s_start, s_end + 1))
    free = [n for n in range(first, last + 1) if n not in covered]
    inside = [n for n in free if start <= n <= end]
    if len(inside) != len(body):
        return []
    placed = dict(zip(inside, body, strict=True))
    if free and free[-1] == total and total not in placed:
        free.pop()  # `lines` is newline count + 1: after a final newline that is no line
    runs: list[dict[str, Any]] = []
    for n in free:
        text = placed.get(n, "")
        if runs and runs[-1]["end_line"] == n - 1:
            runs[-1]["end_line"] = n
            runs[-1]["lines"].append(text)
        else:
            runs.append({"start_line": n, "end_line": n, "lines": [text]})
    return runs


def _encloses(node: dict[str, Any], line: int) -> bool:
    """Whether `node` covers `line`: a file covers all of itself, a symbol its span."""
    if node.get("type") == "file":
        return True
    start, end = node.get("start_line"), node.get("end_line")
    return isinstance(start, int) and isinstance(end, int) and start <= line <= end


def _innermost_first(node: dict[str, Any]) -> tuple[int, int, int]:
    """Sort key: the smallest enclosing span first, the file itself last."""
    if node.get("type") == "file":
        return (1, 0, 0)
    start, end = node.get("start_line") or 0, node.get("end_line") or 0
    return (0, end - start, -start)


def _visible(index: Index, ids: Iterable[str]) -> list[str]:
    """The symbols and files among `ids` that may be shown."""
    nodes = ((i, index.store.node(i) or {}) for i in ids)
    return [
        i
        for i, n in nodes
        if n.get("type") in ("symbol", "file") and not secret_path(n.get("path") or "")
    ]


def _similar(index: Index, name: str) -> list[str]:
    """Indexed names close to a misspelt one."""
    names = _aux(index)["exact"]
    close = difflib.get_close_matches(name, names, n=8, cutoff=0.75)
    return [n for n in close if _visible(index, names[n])][:3]


def _split_name(given: str, files: Container[str]) -> tuple[str, str]:
    """The file `given` names ("" when none) and the dotted qualname after it."""
    rest = given.removeprefix("sym:")
    path, sep, qual = rest.partition("::")
    path = path.replace("\\", "/").removeprefix("./")
    # `Class::method` has no path. Nor has a file that is gone: no qualname fits it.
    if sep and path in files:
        return path, qual.replace("::", ".")
    return "", rest.replace("::", ".")


#: `parse.disambiguate_key`'s suffix on every definition of a name after its first.
_REDEFINED_RE = re.compile(r"@L\d+(?:~\d+)?")


def _fits(
    node: dict[str, Any], node_id: str, path: str, qual: str, redefined: bool = False
) -> bool:
    """Whether a node whose name matched is also in `path` and the class `qual` names."""
    if path and node.get("path") != path:
        return False
    if "." not in qual:
        return True
    # The id's own key, so `@L<line>` still tells redefinitions apart.
    key = node_id.removeprefix(f"sym:{node.get('path')}::").replace("::", ".")
    if redefined and "@L" not in qual:  # a listing: overloads and redefinitions all fit
        key = _REDEFINED_RE.sub("", key)
    return f".{key}".endswith(f".{qual}")


def _first_of_note(index: Index, given: str, node_id: str) -> str:
    """Says so when a name taken to mean `node_id` has later definitions too."""
    if given in (node_id, node_id.partition(":")[2]):
        return ""  # an id, or `path::qualname`: it names that one definition
    name = (index.store.node(node_id) or {}).get("name") or ""
    later = [i for i in _aux(index)["exact"].get(name, ()) if i.startswith(f"{node_id}@L")]
    if not later:
        return ""
    return (
        f"_note: {given[:200]!r} is defined {len(later) + 1} times; this answers for the first, "
        f"{node_id}. For another, pass its id: {', '.join(later[:3])}._\n\n"
    )


def resolve_node(index: Index, given: str) -> str:
    """The node id `given` means: an id, a symbol name, or a file path.

    A `ToolError` saying what to pass instead when it means none, or several.
    """
    for node_id in (given, f"sym:{given}", f"file:{given}"):
        if index.store.has(node_id):
            return node_id
    path_candidate = given.replace("\\", "/")
    while path_candidate.startswith("./"):
        path_candidate = path_candidate[2:]
    if path_candidate != given:
        file_id = f"file:{path_candidate}"
        if index.store.has(file_id):
            return file_id
    lookup = _aux(index)
    path, qual = _split_name(given, lookup["in_file"])
    name = qual.rpartition(".")[2]
    # Each tier is filtered by the file and qualifier before the next is tried:
    # `a.py::save` must reach `a.py`'s `Save` past an exact `save` elsewhere.
    found: list[str] = []
    named: list[str] = []  # the first tier that names anything: what "did you mean" offers
    for tier in (
        lookup["exact"].get(name, ()),
        lookup["ci"].get(name.lower(), ()),
        lookup["last_seg"].get(name, ()),
    ):
        visible = _visible(index, tier)
        named = named or visible
        found = [i for i in visible if _fits(index.store.node(i) or {}, i, path, qual)]
        if found:
            break
    code = [i for i in found if not is_test_path((index.store.node(i) or {}).get("path") or "")]
    found = code or found
    if len(found) == 1:
        return found[0]
    if found:
        shown = ", ".join(found[:MAX_CANDIDATES])
        more = f" and {len(found) - MAX_CANDIDATES} more" if len(found) > MAX_CANDIDATES else ""
        return ToolError(f"ambiguous node: {given!r} is several things; pass one of {shown}{more}.")
    close = named[:MAX_CANDIDATES] or _similar(index, name)
    hint = f" Did you mean {', '.join(close)}?" if close else " Try repo_search."
    return ToolError(
        f"node not found: {given!r}. Ids look like file:<path>, "
        f"sym:<path>::<qualname> or dir:<path>.{hint}"
    )


def _qualified(index: Index, given: str) -> list[str]:
    """Nodes a qualified name (`Class.method`), node id or file path names, as
    repo_neighbours resolves them; [] for anything else."""
    if not any(sep in given for sep in "./:\\"):
        return []
    lookup = _aux(index)
    for node_id in (given, f"file:{rel_path(given)}"):
        if index.store.has(node_id):
            return [node_id]
    path, qual = _split_name(given, lookup["in_file"])
    name = qual.rpartition(".")[2]
    for tier in (lookup["exact"], lookup["ci"], lookup["last_seg"]):
        ids = tier.get(name.lower() if tier is lookup["ci"] else name, ())
        found = [i for i in ids if _fits(index.store.node(i) or {}, i, path, qual, redefined=True)]
        if found:
            return found
    return []


def _kind_fits(node: dict[str, Any], kind: str) -> bool:
    """Whether `node` is of `kind`, case-insensitively.

    Parsers differ on methods: some say `method`, some `function` for a def in
    a class. So `function` admits methods, and `method` admits a function whose
    qualname has a class in front of it.
    """
    have = (node.get("kind") or "").lower()
    if have == kind:
        return True
    if kind == "function":
        return have == "method"
    if kind == "method":
        return have == "function" and "." in (node.get("qualname") or "")
    return False


def tool_repo_find_symbol(
    index: Index,
    name: str,
    kind: str = "",
    path_prefix: str = "",
    limit: Any = MCP_FIND_LIMIT,
    path: Any = None,
    line: Any = None,
) -> str:
    """Look up a symbol's node_id candidates by name, or by the position they enclose.

    `path` keeps only nodes in that exact file. With `line` as well, only the
    symbols whose span contains that line are kept -- innermost first, then the
    file node -- and `name` may be omitted: that is the editor's question, "what
    is the symbol under the cursor" (#400).
    """
    name = _str(name, MCP_MAX_QUERY_CHARS)
    exact_path = rel_path(path, MCP_MAX_NODE_ID_CHARS)
    at_line: int | None = None
    if line is not None:
        at_line = _int(line, 0) if not isinstance(line, bool) else 0
        if at_line < 1:
            return ToolError(
                f"repo_find_symbol's `line` must be a 1-based line number; got {repr(line)[:40]}."
            )
        if not exact_path:
            return ToolError(
                "repo_find_symbol's `line` needs `path`: the repo-relative file the line "
                "is in (e.g. path='pkg/mod.py', line=12)."
            )
    if not name.strip() and at_line is None:
        return ToolError(
            "repo_find_symbol needs a non-empty `name`: a function, class or "
            "method name to look up (e.g. 'validate_token') -- or a `path` and "
            "`line` to find the symbols enclosing that position."
        )
    kind_filter = _str(kind, 100).strip().lower()
    prefix_filter = rel_path(path_prefix, MCP_MAX_NODE_ID_CHARS)
    note = _defaulted_notes(limit=(limit, MCP_FIND_LIMIT))
    lim = _clamp(limit, MCP_FIND_LIMIT, 1, MCP_MAX_FIND_LIMIT)

    lookup = _aux(index)
    if name.strip():
        candidates = (
            lookup["exact"].get(name)
            or lookup["ci"].get(name.lower())
            or lookup["last_seg"].get(name)
            or _qualified(index, name.strip())
        )
    else:
        candidates = lookup["in_file"].get(exact_path) or []

    matched: list[tuple[str, dict[str, Any]]] = []
    for node_id in candidates:
        node = index.store.node(node_id) or {}
        node_path = node.get("path") or ""
        if _path_secret(index, node_id):
            continue
        if kind_filter and not _kind_fits(node, kind_filter):
            continue
        if prefix_filter and not node_path.replace("\\", "/").startswith(prefix_filter):
            continue
        if exact_path and node_path.replace("\\", "/") != exact_path:
            continue
        if at_line is not None and not _encloses(node, at_line):
            continue
        matched.append((node_id, node))
        # A position lookup is sorted before it is cut, so it cannot stop early.
        # One past `lim` is enough to say that more exist.
        if at_line is None and len(matched) > lim:
            break
    if at_line is not None:
        matched.sort(key=lambda m: _innermost_first(m[1]))

    results = [
        {
            "node_id": node_id,
            "name": node.get("name") or "",
            "qualname": node.get("qualname") or "",
            "kind": node.get("kind") or "",
            "path": node.get("path") or "",
            "start_line": node.get("start_line"),
            "end_line": node.get("end_line"),
            "lang": node.get("lang") or "",
        }
        for node_id, node in matched[:lim]
    ]
    if len(matched) > lim:
        # Offer only what can still help: no "raise" at the ceiling, no filter already set.
        ways = [f"raise limit (max {MCP_MAX_FIND_LIMIT})"] if lim < MCP_MAX_FIND_LIMIT else []
        unset = [
            f for f, v in (("kind", kind), ("path_prefix", path_prefix), ("path", path)) if not v
        ]
        if unset:
            ways.append(f"narrow with {', '.join(unset)}")
        advice = f" {' or '.join(ways).capitalize()}." if ways else ""
        note += f"_note: more matches exist than the {lim} shown.{advice}_\n\n"
    if not candidates and name.strip() and (close := _similar(index, name.strip())):
        note += (
            f"_note: nothing is called {name.strip()[:80]!r}; close names: {', '.join(close)}._\n\n"
        )
    return note + dumps(results)


def tool_repo_read(
    index: Index,
    path: str,
    start_line: Any = 1,
    end_line: Any = None,
    context: Any = 0,
    reserve_chars: int = 0,
) -> str:
    """Read indexed source window around a citation from chunks.

    `reserve_chars` is room kept for notes the caller prepends, inside the ceiling.
    """
    raw_path = _str(path, MCP_MAX_NODE_ID_CHARS)
    if not raw_path.strip():
        return ToolError("repo_read needs a non-empty `path`.")
    norm = rel_path(raw_path, MCP_MAX_NODE_ID_CHARS)
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or norm.startswith("//"):
        return ToolError(
            f"repo_read refuses an absolute path: {raw_path!r}. Use a path "
            f"relative to the repo root, exactly as it appears in a "
            f"[cite: path:start-end] header."
        )
    if ".." in norm.split("/"):
        return ToolError(f"repo_read refuses a path with a '..' segment: {raw_path!r}.")
    if secret_path(norm):
        return ToolError(f"not indexed: {raw_path!r} is excluded (secret-looking path).")

    note = _defaulted_notes(start_line=(start_line, 1), context=(context, MCP_READ_CONTEXT))
    if end_line is not None:
        note += _defaulted_notes(end_line=(end_line, 0))
    start = max(1, _int(start_line, 1))
    ctx = _clamp(context, MCP_READ_CONTEXT, 0, MCP_MAX_READ_CONTEXT)
    end = start if end_line is None else max(start, _int(end_line, start))
    want_start = max(1, start - ctx)
    want_end = end + ctx

    chunks = _chunks_by_path(index).get(norm) or []
    # (first line, last line, lines) of each indexed stretch of the range; the
    # lines are joined once per stretch, not re-copied per adjacent chunk.
    stretches: list[tuple[int, int, list[str]]] = []
    cursor = want_start
    for c in chunks:
        c_start, c_end = c.get("start_line"), c.get("end_line")
        if not isinstance(c_start, int) or not isinstance(c_end, int) or c_end < cursor:
            continue
        lo, hi = max(cursor, c_start), min(want_end, c_end)
        if lo > want_end:
            break
        lines = c["lines"][lo - c_start : hi - c_start + 1]
        if stretches and stretches[-1][1] == lo - 1:
            first, _, held = stretches[-1]
            held.extend(lines)
            stretches[-1] = (first, hi, held)
        else:
            stretches.append((lo, hi, list(lines)))
        cursor = hi + 1
    parts = [(lo, hi, "\n".join(held)) for lo, hi, held in stretches]

    if not parts:
        if not chunks:
            return ToolError(
                f"not indexed: {norm!r} is not a file in this index. Pass the path exactly "
                f"as a [cite: path:start-end] header gives it; repo_find_symbol finds a file."
            )
        return ToolError(
            f"lines {want_start}-{want_end} of {norm} hold no indexed source (past its end, blank, or "
            f"too short to index). It has lines {_spans_text(chunks)}."
        )
    if sum(hi - lo + 1 for lo, hi, _ in parts) < want_end - want_start + 1:
        note += (
            "_note: the index holds only the lines shown; read the file itself for the rest._\n\n"
        )
    text = _cited_text(norm, parts)

    ceiling = MCP_MAX_READ_CHARS - max(0, reserve_chars)
    if len(note) + len(text) > ceiling:
        note += (
            f"_note: result exceeded the {MCP_MAX_READ_CHARS}-character tool "
            f"ceiling; truncated at a line boundary. Narrow the range._\n\n"
        )
        # The notes count against the ceiling too.
        text = _fit_cited(text, ceiling - len(note), len)

    return note + text


def _cited_text(path: str, parts: list[tuple[int, int, str]]) -> str:
    """The `repo_read` reply for `parts` of `path`: a cite header over each body.

    Serve-time redaction, as `Index._served` does for search, and always: the
    manifest's policy may describe another generation than the chunks read (a
    build can publish between the two reads), so it is not trusted to say the
    text is already clean. A redacting build's text is unchanged.

    Headers are added afterwards: beside one, a path like `password.py:120-124`
    reads as a `key: value` credential. The path is redacted on its own, and the
    bodies as one text, so a rule spanning lines or stretches sees all of them.
    """
    from ..security import redact_content

    # A body line posing as a cite header is disarmed as `query._cite_block` does,
    # so neither a client nor `_fit_cited` takes it for a real header.
    bodies = [disarm_cites(body) for _, _, body in parts]
    # Redaction keeps every newline, so each body is cut back out by its line count.
    lines = redact_content("\n\n".join(bodies), path=path)[0].split("\n")
    shown = redact_content(path)[0]
    blocks: list[str] = []
    at = 0
    for (lo, hi, _), body in zip(parts, bodies, strict=True):
        n = body.count("\n") + 1
        blocks.append(f"### [cite: {shown}:{lo}-{hi}]\n\n" + "\n".join(lines[at : at + n]))
        at += n + 1
    return "\n\n".join(blocks)


_CITE_HEAD_RE = re.compile(
    r"^### \[cite: (?P<path>.+):(?P<lo>\d+)-(?P<hi>\d+)\](?P<rest>[^\n]*)$", re.M
)
#: Heads that cite a whole symbol while showing only its signature: nothing to shrink.
_SIGNATURE_HEAD_RE = re.compile(r"\[(?:sym|file):|\[header and first line only")
#: `chunks.CUT_MARKER`: one shown line standing for the lines up to the number in it.
_ELIDED_RE = re.compile(r"\.\.\. \(lines \d+-(\d+) cited separately\)")


def _fit_cited(text: str, limit: int, measure: Callable[[str], int]) -> str:
    """`_fit_lines`, with the citation the cut lands in claiming only the lines still shown."""
    kept = _fit_lines(text, limit, measure)
    cut_off = text[len(kept) :].lstrip("\n")
    found = list(_CITE_HEAD_RE.finditer(kept))
    if not found or not cut_off or cut_off.startswith("### [cite: "):
        return kept
    last = found[-1]
    if _SIGNATURE_HEAD_RE.search(last["rest"]):
        return kept
    # A `repo_read` head is bare and has a blank line under it; a search head does not.
    body = kept[last.end() + (1 if last["rest"] else 2) :].rstrip("\n")
    if not body:
        return kept[: last.start()].rstrip("\n")
    lo, hi = int(last["lo"]), int(last["hi"])
    end = lo - 1
    for line in body.split("\n"):
        elided = _ELIDED_RE.fullmatch(line.strip())
        end = int(elided[1]) if elided else end + 1
    head = f"### [cite: {last['path']}:{lo}-{min(hi, end)}]{last['rest']}"
    return kept[: last.start()] + head + kept[last.end() :]


def _spans_text(chunks: list[dict[str, Any]], most: int = 20) -> str:
    """The line ranges `chunks` cover, merged: `1-4, 5-6, 13-19`."""
    spans: list[list[int]] = []
    for c in chunks:
        if spans and c["start_line"] <= spans[-1][1] + 1:
            spans[-1][1] = max(spans[-1][1], c["end_line"])
        else:
            spans.append([c["start_line"], c["end_line"]])
    shown = ", ".join(f"{lo}-{hi}" for lo, hi in spans[:most])
    return shown + (f" and {len(spans) - most} more ranges" if len(spans) > most else "")


# --- MCP graph-traversal tools: paths between symbols and reverse closures.


def _clean_edge_types(
    value: Any, default: Iterable[str] = DEFAULT_PATH_EDGE_TYPES
) -> tuple[frozenset[str], str]:
    if isinstance(value, str):
        value = [value]  # one type sent bare, as clients often do, still narrows the walk
    if value is None:
        return frozenset(default), ""
    if not isinstance(value, (list, tuple, set)):
        return frozenset(default), (
            f"_note: edge_types is not a list; used the default {list(default)}._\n\n"
        )
    cleaned = {str(v) for v in value if isinstance(v, str) and v in PATH_EDGE_TYPES}
    if not cleaned:
        return frozenset(default), (
            f"_note: edge_types matched none of {sorted(PATH_EDGE_TYPES)}; "
            f"used the default {list(default)}._\n\n"
        )
    dropped = sorted({str(v) for v in value} - cleaned)
    if dropped:
        return frozenset(cleaned), (
            f"_note: edge_types {dropped} are not edge types; used {sorted(cleaned)}._\n\n"
        )
    return frozenset(cleaned), ""


def _reconstruct(
    parents: dict[str, list[Any]], node: str, root: str, cap: int
) -> list[tuple[list[str], list[Any]]]:
    if node == root:
        return [([root], [])]
    out: list[tuple[list[str], list[Any]]] = []
    for parent, etype, direction, edge in parents.get(node, [])[:cap]:
        for nodes, edges in _reconstruct(parents, parent, root, cap):
            out.append(([*nodes, node], [*edges, (etype, direction, edge)]))
            if len(out) >= cap:
                return out
    return out


def _bidirectional_bfs(
    index: Index,
    from_id: str,
    to_id: str,
    wanted: frozenset[str],
    max_hops: int,
    visited_cap: int,
) -> tuple[
    dict[str, int], dict[str, list[Any]], dict[str, int], dict[str, list[Any]], list[str], bool
]:
    """Returns the two searches' distances and parents, every node the two met
    at in the first meeting layer (so no shortest path is lost to the order
    neighbours were visited in), and whether the visit cap cut the search."""
    if from_id == to_id:
        return {from_id: 0}, {}, {to_id: 0}, {}, [from_id], False

    dist_f: dict[str, int] = {from_id: 0}
    parents_f: dict[str, list[Any]] = defaultdict(list)
    frontier_f = [from_id]
    dist_b: dict[str, int] = {to_id: 0}
    parents_b: dict[str, list[Any]] = defaultdict(list)
    frontier_b = [to_id]
    visited = 2
    meets: list[str] = []
    hop_f = hop_b = 0
    truncated = False

    while frontier_f and frontier_b and not meets and hop_f + hop_b < max_hops:
        forward_turn = len(frontier_f) <= len(frontier_b)
        if forward_turn:
            hop_f += 1
            frontier, dist, parents, other = frontier_f, dist_f, parents_f, dist_b
            this_hop = hop_f
        else:
            hop_b += 1
            frontier, dist, parents, other = frontier_b, dist_b, parents_b, dist_f
            this_hop = hop_b
        nxt: list[str] = []
        for nid in frontier:
            for dst, etype, direction, edge in index.store.neighbours(nid):
                if etype not in wanted or _path_secret(index, dst):
                    continue
                d = dist.get(dst)
                if d is None:
                    dist[dst] = this_hop
                    parents[dst].append((nid, etype, direction, edge))
                    nxt.append(dst)
                    visited += 1
                    if dst in other:
                        meets.append(dst)
                    if visited > visited_cap:
                        truncated = True
                        nxt = []
                        break
                elif d == this_hop:
                    parents[dst].append((nid, etype, direction, edge))
            if truncated:
                break
        if forward_turn:
            frontier_f = nxt
        else:
            frontier_b = nxt

    return dist_f, parents_f, dist_b, parents_b, meets, truncated


def tool_repo_path_between(
    index: Index,
    from_id: str,
    to_id: str,
    max_hops: Any = MCP_PATH_HOPS,
    edge_types: Any = None,
    max_paths: Any = MCP_PATH_PATHS,
) -> str:
    """Bounded, bidirectional path search between `from_id` and `to_id`."""
    from_id = _str(from_id, MCP_MAX_NODE_ID_CHARS)
    to_id = _str(to_id, MCP_MAX_NODE_ID_CHARS)
    if not from_id.strip() or not to_id.strip():
        return ToolError("repo_path_between needs a non-empty `from_id` and `to_id`.")
    given = (from_id, to_id)
    from_id, to_id = resolve_node(index, from_id), resolve_node(index, to_id)
    for node_id in (from_id, to_id):
        if isinstance(node_id, ToolError):
            return node_id
    if _path_secret(index, from_id) or _path_secret(index, to_id):
        return ToolError("repo_path_between refuses a secret-excluded node id.")

    note = _defaulted_notes(
        max_hops=(max_hops, MCP_PATH_HOPS), max_paths=(max_paths, MCP_PATH_PATHS)
    )
    hops = _clamp(max_hops, MCP_PATH_HOPS, 1, MCP_MAX_PATH_HOPS)
    paths_limit = _clamp(max_paths, MCP_PATH_PATHS, 1, MCP_MAX_PATHS)
    wanted, type_note = _clean_edge_types(edge_types)
    note += type_note
    note += "".join(
        _first_of_note(index, g, i) for g, i in zip(given, (from_id, to_id), strict=True)
    )

    _dist_f, parents_f, _dist_b, parents_b, meets, truncated = _bidirectional_bfs(
        index, from_id, to_id, wanted, hops, MCP_MAX_PATH_VISITED
    )

    if not meets:
        return note + dumps(
            {
                "from": from_id,
                "to": to_id,
                "max_hops": hops,
                "edge_types": sorted(wanted),
                "paths": [],
                "truncated": truncated,
                "message": f"no path found within {hops} hops"
                + (" (search truncated before exhausting the graph)" if truncated else ""),
            },
        )

    def _min_conf(edges: list[Any]) -> float:
        vals = [
            float(e.get("confidence"))
            for _t, _d, e in edges
            if isinstance(e.get("confidence"), (int, float))
        ]
        return min(vals) if vals else 1.0

    combined: list[tuple[list[str], list[Any]]] = []
    dropped = False  # more paths met than `max_paths` keeps
    seen_seqs: set[tuple[str, ...]] = set()
    # Every node of the meeting layer: `A -> B -> D` and `A -> C -> D` are two
    # shortest paths, and `max_paths` picks among all of them, not the last met.
    for meet in dict.fromkeys(meets):
        fwd = _reconstruct(parents_f, meet, from_id, paths_limit * 4)
        back = _reconstruct(parents_b, meet, to_id, paths_limit * 4)
        for fnodes, fedges in fwd:
            for bnodes, bedges in back:
                nodes = fnodes + list(reversed(bnodes))[1:]
                key = tuple(nodes)
                if key in seen_seqs:
                    continue
                seen_seqs.add(key)
                edges = list(fedges) + [
                    (etype, ("in" if direction == "out" else "out"), edge)
                    for etype, direction, edge in reversed(bedges)
                ]
                combined.append((nodes, edges))
        # Keep only the best so far: with many meeting nodes the candidates
        # would otherwise multiply, and `max_paths` is the bound a caller asked for.
        combined.sort(key=lambda pe: (len(pe[0]), -_min_conf(pe[1])))
        dropped = dropped or len(combined) > paths_limit
        del combined[paths_limit:]
        seen_seqs = {tuple(nodes) for nodes, _ in combined}

    combined.sort(key=lambda pe: (len(pe[0]), -_min_conf(pe[1])))
    combined = combined[:paths_limit]

    rendered_paths = []
    for nodes, edges in combined:
        steps = []
        for idx, nid in enumerate(nodes):
            node = index.store.node(nid) or {}
            step: dict[str, Any] = {
                "node_id": nid,
                "path": node.get("path") or "",
                "start_line": node.get("start_line"),
                "end_line": node.get("end_line"),
                "via_edge": None,
                "confidence": None,
            }
            if idx > 0:
                etype, direction, edge = edges[idx - 1]
                step["via_edge"] = f"{etype} {direction}"
                conf = edge.get("confidence")
                step["confidence"] = float(conf) if isinstance(conf, (int, float)) else None
            steps.append(step)
        rendered_paths.append(steps)

    return note + dumps(
        {
            "from": from_id,
            "to": to_id,
            "max_hops": hops,
            "edge_types": sorted(wanted),
            "paths": rendered_paths,
            "truncated": truncated or dropped,
            "min_confidence": [round(_min_conf(e), 3) for _n, e in combined],
        },
    )


#: The sections of `repo_blast_radius`: name -> (edge type, followed transitively,
#: the sections whose nodes it also starts from). Every edge points from the
#: dependent to what it depends on, so each is walked backwards. DEFINES and
#: CONTAINS are structure, not dependence; CO_CHANGE has a section of its own.
_IMPACT_SECTIONS: dict[str, tuple[str, bool, tuple[str, ...]]] = {
    "callers": ("CALLS", True, ()),
    "subclasses": ("INHERITS", True, ()),
    "tests": ("TESTS", False, ()),
    "fixture_users": ("USES_FIXTURE", True, ("callers", "subclasses")),
    "injected_by": ("INJECTS", True, ("callers", "subclasses")),
    "routes": ("ROUTES_TO", False, ("callers",)),
    "readers": ("READS", False, ()),
    "writers": ("WRITES", False, ()),
    "referenced_by": ("REFERENCES", False, ()),
    "models": ("MODELS", False, ()),
}
#: Always in the reply; the others only when they hold something.
_ALWAYS_SHOWN = ("callers", "subclasses")

#: node id -> (hops from the root, confidence of the weakest edge on the way, the
#: node it depends through)
_Reached = dict[str, tuple[int, float, str]]


def _reverse_closure(
    index: Index,
    root: str,
    etype: str,
    max_hops: int,
    visited_cap: int,
    starts: _Reached | None = None,
    transitive: bool = True,
) -> tuple[_Reached, bool]:
    """What depends, through `etype` edges, on `root` or on any node in `starts`."""
    reached: _Reached = {}
    levels: dict[int, dict[str, float]] = defaultdict(dict)
    levels[0][root] = 1.0
    for nid, (hop, conf, _via) in (starts or {}).items():
        levels[hop][nid] = conf
    truncated = False
    for hop in range(max_hops):
        found: _Reached = {}
        for nid, so_far in levels.get(hop, {}).items():
            cls = constructor_class(nid, index.store.node) if etype == "CALLS" else None
            # `Client()` is a call edge to `Client`: its callers are the constructor's callers.
            edges = [e for s in ([nid, cls] if cls else [nid]) for e in index.store.neighbours(s)]
            for dst, et, direction, edge in edges:
                if et != etype or direction != "in" or dst == root or dst in reached:
                    continue
                if _path_secret(index, dst):
                    continue
                conf = min(so_far, _min_confidence(edge.get("confidence", 1.0)))
                if dst not in found or conf > found[dst][1]:
                    found[dst] = (hop + 1, conf, nid)
        for dst, row in found.items():
            if len(reached) >= visited_cap:
                truncated = True
                break
            reached[dst] = row
            if transitive:
                levels[hop + 1][dst] = max(row[1], levels[hop + 1].get(dst, 0.0))
        if truncated:
            break
    return reached, truncated


def _bool_arg(value: Any) -> bool | None:
    """A real boolean, or "true"/"false" in any case; None for anything else."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def tool_repo_blast_radius(
    index: Index,
    node_id: str,
    max_hops: Any = MCP_IMPACT_HOPS,
    include_cochange: Any = True,
    limit: Any = MCP_IMPACT_LIMIT,
) -> str:
    """Reverse reachability analysis: callers, subclasses, importers, and co-changes."""
    node_id = _str(node_id, MCP_MAX_NODE_ID_CHARS)
    if not node_id.strip():
        return ToolError("repo_blast_radius needs a non-empty `node_id`.")
    given, node_id = node_id, resolve_node(index, node_id)
    if isinstance(node_id, ToolError):
        return node_id
    if _path_secret(index, node_id):
        return ToolError("repo_blast_radius refuses a secret-excluded node id.")

    note = _defaulted_notes(max_hops=(max_hops, MCP_IMPACT_HOPS), limit=(limit, MCP_IMPACT_LIMIT))
    note += _first_of_note(index, given, node_id)
    hops = _clamp(max_hops, MCP_IMPACT_HOPS, 1, MCP_MAX_IMPACT_HOPS)
    lim = _clamp(limit, MCP_IMPACT_LIMIT, 1, MCP_MAX_NEIGHBOURS)
    want_cochange = True if include_cochange is None else _bool_arg(include_cochange)
    if want_cochange is None:
        note += (
            f"_note: include_cochange={repr(include_cochange)[:40]} is not a boolean; "
            f"used the default true._\n\n"
        )
        want_cochange = True

    def _rows(reached: _Reached, via: bool = False) -> list[dict[str, Any]]:
        rows = []
        order = sorted(reached.items(), key=lambda kv: (kv[1][0], -kv[1][1], kv[0]))
        for nid, (hop, conf, parent) in order[:lim]:
            node = index.store.node(nid) or {}
            row = {
                "node_id": nid,
                "path": node.get("path") or "",
                "start_line": node.get("start_line"),
                "end_line": node.get("end_line"),
                "hop": hop,
                "confidence": conf,
            }
            if via:
                row["via"] = parent
            rows.append(row)
        return rows

    sections: dict[str, _Reached] = {}
    section_trunc = False
    for name, (etype, transitive, also) in _IMPACT_SECTIONS.items():
        starts: _Reached = {}
        for other in also:
            starts.update(sections[other])
        sections[name], cut = _reverse_closure(
            index, node_id, etype, hops, MCP_MAX_IMPACT_VISITED, starts, transitive
        )
        section_trunc = section_trunc or cut

    file_id = _containing_file(index, node_id)
    sections["importers"] = {}
    if file_id is not None:
        sections["importers"], cut = _reverse_closure(
            index, file_id, "IMPORTS", hops, MCP_MAX_IMPACT_VISITED
        )
        section_trunc = section_trunc or cut

    cochange_rows: list[dict[str, Any]] = []
    cochange_paths: set[str] = set()  # every co-edited file, not only the displayed rows
    cochange_trunc = False
    if want_cochange and file_id is not None:
        pairs = _cochange_pairs(index, file_id)
        cochange_paths = {(index.store.node(d) or {}).get("path") or d for d, _ in pairs}
        cochange_trunc = len(pairs) > lim  # the displayed rows are still a cut
        for dst, edge in pairs[:lim]:
            cochange_rows.append(
                {
                    "path": (index.store.node(dst) or {}).get("path") or dst,
                    "count": edge.get("count") or 0,
                }
            )

    affected_nodes = {nid for reached in sections.values() for nid in reached}
    affected_files = {(index.store.node(nid) or {}).get("path") for nid in affected_nodes}
    affected_files |= cochange_paths
    affected_files.discard(None)
    affected_files.discard("")

    truncated = (
        section_trunc or cochange_trunc or any(len(reached) > lim for reached in sections.values())
    )
    max_hop_reached = max([0, *(row[0] for r in sections.values() for row in r.values())])

    shown = (*_ALWAYS_SHOWN, "importers")
    extra = {
        name: _rows(sections[name], via=True)
        for name in _IMPACT_SECTIONS
        if name not in _ALWAYS_SHOWN and sections[name]
    }
    return note + dumps(
        {
            "node_id": node_id,
            **{name: _rows(sections[name]) for name in shown},
            **extra,
            "cochange": cochange_rows,
            "summary": {
                "files_affected": len(affected_files),
                "symbols_affected": len(affected_nodes),
                "max_hop_reached": max_hop_reached,
                "truncated": truncated,
            },
        },
    )
