"""Edges and marks derived from the resolved graph: READS/WRITES/REFERENCES, entrypoints, TESTS (#315)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from .bindings import VALUE_KINDS
from .edgemeta import (
    METHOD_CALL_GRAPH,
    counts_as_call,
    is_test_path,
    same_name_constructor,
)
from .edgemeta import evidence as make_evidence
from .parse import ParsedFile, symbol_key, symbol_parent_key

if TYPE_CHECKING:
    from pathlib import Path

    from .graph import Graph
    from .imports import ReceiverResolver

REFERENCE_EDGES = {"read": "READS", "write": "WRITES", "type": "REFERENCES"}
TYPE_KINDS = frozenset({"class", "interface", "type", "enum", "struct", "protocol", "trait"})
METHOD_REFERENCE_RESOLVER = "reference-resolver"


def add_reference_edges(
    g: Graph,
    parsed: dict[str, ParsedFile],
    imported_files: dict[str, set[str]],
    import_aliases: dict[str, dict[str, tuple[str, str | None]]],
    named_in: Callable[[str, Iterable[str]], list[str]],
) -> None:
    """READS / WRITES / REFERENCES from each symbol's captured refs (#397).

    Precision over recall: a name binds only to a value/type symbol defined at
    the top level of the same file, or one the file imports by that name; a
    `self.x` / `this.x` binds only to a field declared in the enclosing class.
    There is no repository-wide name fallback, which is where CALLS gets its
    ambiguity, so an unresolved reference is counted and dropped, never guessed.
    """
    for key in ("reads", "writes", "references", "unresolved"):
        g.stats[f"reference_edges_{key}"] += 0
    for rel, pf in parsed.items():
        for sym in pf.symbols:
            if not sym.refs:
                continue
            sid = f"sym:{rel}::{symbol_key(sym)}"
            for r in sym.refs:
                etype = REFERENCE_EDGES[r["kind"]]
                wanted = TYPE_KINDS if r["kind"] == "type" else VALUE_KINDS
                name = r["name"]
                if r.get("field"):
                    how = "same_class"
                    pkey = symbol_parent_key(sym)
                    cands = [f"sym:{rel}::{pkey}.{name}"] if pkey else []
                else:
                    how = "same_file"
                    cands = [f"sym:{rel}::{name}"]
                cands = [c for c in cands if g.nodes.get(c, {}).get("kind") in wanted]
                if not cands and not r.get("field"):
                    alias = import_aliases.get(rel, {}).get(name)
                    target = (alias[1] or name) if alias else name
                    how = "import_alias" if alias else "imported_symbol"
                    cands = [
                        c
                        for c in named_in(target, imported_files.get(rel, ()))
                        if g.nodes[c].get("kind") in wanted and g.nodes[c].get("qualname") == target
                    ]
                if not cands:
                    g.stats["reference_edges_unresolved"] += 1
                    continue
                extra = {"ambiguous": True} if len(cands) > 1 else {}
                for c in cands:
                    g.add_edge(
                        sid,
                        c,
                        etype,
                        count=r.get("count", 1),
                        confidence=round(1.0 / len(cands), 3),
                        resolution_kind=how,
                        candidate_count=len(cands),
                        method=METHOD_REFERENCE_RESOLVER,
                        evidence=make_evidence(rel, r.get("line")),
                        **extra,
                    )
                g.stats[f"reference_edges_{etype.lower()}"] += 1


ENTRY_KINDS = ("function", "method")
SCORED_ENTRYPOINTS = 200  # exact reach is a BFS each, so only rank the busiest


def _built_constructors(g: Graph, called: set[str]) -> set[str]:
    """Constructors of a called class: `new X()` is an edge to `X`, never to `X.X`."""
    # shortcut: a C++ out-of-line `X::X` is matched to its header's class by name alone.
    cpp = {
        n.get("name")
        for c in called
        if (n := g.nodes.get(c, {})).get("lang") == "cpp" and n.get("kind") in ("class", "struct")
    }
    out = set()
    for nid, n in g.nodes.items():
        name = same_name_constructor(n)
        if name and (nid.rpartition(".")[0] in called or (n.get("lang") == "cpp" and name in cpp)):
            out.add(nid)
    return out


def mark_entrypoints(g: Graph) -> None:
    """Flag the call-graph roots: symbols nothing else in the repo calls.

    Those are the doors into a codebase — CLI commands, request handlers,
    public API — and they are where a reader tracing a flow has to start. A
    symbol nested inside a function is skipped: an uncalled closure is dead
    weight, not a door. Test code is skipped too: the runner calls every test
    and fixture, so all of them would be "roots" and drown the real doors. `reach` (how many symbols the root can reach
    through CALLS) is filled in for the busiest roots only, so ranking them
    stays cheap on a big repo.
    """
    called, out = set(), defaultdict(list)
    for e in g.edges:
        if e["type"] == "CALLS":
            # #342: a self-recursive function's own CALLS edge (src == dst)
            # must not disqualify it from being an entrypoint root -- nothing
            # *else* calls it. `out` still records the self-edge so `_reach`
            # sees it; it is just harmless there since `start` is already
            # in `seen` before the BFS looks at its own outgoing edges.
            #
            # A guess (edgemeta.counts_as_call -- an untyped-receiver builtin
            # or a repo-wide name split) does not make its target "called":
            # `d.get()` must not hide the `views.get` handler. An overload
            # fan-out (3 overloads -> 0.333 each) does.
            if e["src"] != e["dst"] and counts_as_call(e):
                called.add(e["dst"])
            out[e["src"]].append(e["dst"])
    called |= _built_constructors(g, called)
    nested = {
        e["dst"]
        for e in g.edges
        if e["type"] == "DEFINES" and g.nodes.get(e["src"], {}).get("kind") in ENTRY_KINDS
    }
    roots = [
        nid
        for nid, n in g.nodes.items()
        if n["type"] == "symbol"
        and n.get("kind") in ENTRY_KINDS
        and nid not in called
        and nid not in nested
        and not is_test_path(n.get("path", ""))
    ]
    for nid in roots:
        g.nodes[nid]["entrypoint"] = True
    roots.sort(key=lambda nid: (-len(out.get(nid, ())), nid))
    for nid in roots[:SCORED_ENTRYPOINTS]:
        g.nodes[nid]["reach"] = _reach(nid, out)
    g.stats["entrypoints"] = len(roots)


# How many CALLS hops a TESTS edge may span. Two reaches both `test -> helper
# -> target` and `test -> target -> its callee`; every further hop multiplies
# the fan-out of ambiguous names while saying less about what the test is for.
TESTS_MAX_HOPS = 2


def add_tests_edges(g: Graph) -> None:
    """TESTS edges: from each test symbol to every non-test symbol it reaches.

    A test symbol is any `symbol` node defined in a file `is_test_path` claims,
    helpers and fixtures included. From each one, CALLS edges are walked up to
    TESTS_MAX_HOPS deep -- through test helpers and production code alike --
    and a TESTS edge is added to every non-test symbol reached. So TESTS means
    "this test reaches that symbol through calls", never "this test asserts on
    it": nothing here reads an assertion.

    Confidence is the product of the CALLS confidences along the path, the
    best path winning when several reach the same symbol. Each CALLS
    confidence is P(dst is the right target), so the product is the chance
    every hop on the path resolved correctly -- taking the minimum instead
    would let a chain of two 0.5 guesses read as certain as one. Evidence is
    the call site in the test where that path starts, which is a line in the
    test that leads to the symbol; `hops` says how far away it is.

    CALLS edges that are not evidence of a call at all (a builtin method name on
    an untyped receiver, a bare call to a shadowed builtin -- see
    `edgemeta.counts_as_call`) are not walked: `d.get()` in a test does not
    exercise every `get` in the repository.
    """
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in g.edges:
        if e["type"] != "CALLS" or e["src"] == e["dst"]:
            continue
        if e.get("untyped_receiver") or e.get("shadowed_builtin"):
            continue
        out[e["src"]].append(e)

    test_syms: set[str] = set()
    testable: list[str] = []
    for nid, n in g.nodes.items():
        if n["type"] != "symbol":
            continue
        if is_test_path(n.get("path") or ""):
            test_syms.add(nid)
        elif n.get("kind") in ENTRY_KINDS:
            testable.append(nid)

    # Sorted, and frontiers walked in sorted order, so ties between equally
    # good paths break the same way on every run and under every hash seed.
    for test in sorted(test_syms):
        best: dict[str, tuple[float, int, Any]] = {}
        frontier: dict[str, tuple[float, Any]] = {test: (1.0, None)}
        for hop in range(1, TESTS_MAX_HOPS + 1):
            nxt: dict[str, tuple[float, Any]] = {}
            for u in sorted(frontier):
                conf_u, ev_u = frontier[u]
                for e in out.get(u, ()):
                    v = e["dst"]
                    if v == test:
                        continue
                    try:
                        conf = conf_u * float(e.get("confidence", 1.0))
                    except (TypeError, ValueError):
                        continue
                    ev = e.get("evidence") if hop == 1 else ev_u
                    if v not in nxt or conf > nxt[v][0]:
                        nxt[v] = (conf, ev)
                    if v in test_syms:
                        continue
                    prev = best.get(v)
                    if prev is None or conf > prev[0]:
                        best[v] = (conf, hop, ev)
            frontier = nxt
        for v in sorted(best):
            conf, hops, ev = best[v]
            g.add_edge(
                test,
                v,
                "TESTS",
                method=METHOD_CALL_GRAPH,
                confidence=round(conf, 3),
                evidence=ev,
                hops=hops,
            )

    tested = {e["dst"] for e in g.edges if e["type"] == "TESTS"}
    g.stats["testable_symbols"] = len(testable)
    g.stats["tested_symbols"] = sum(1 for nid in testable if nid in tested)


def _reach(start: str, out: dict[str, Any]) -> int:
    """How many distinct symbols `start` reaches through CALLS edges."""
    seen, stack = {start}, [start]
    while stack:
        for dst in out.get(stack.pop(), ()):
            if dst not in seen:
                seen.add(dst)
                stack.append(dst)
    return len(seen) - 1


# ---------- framework edges (`--framework-edges`) ----------

#: The method recorded on every framework edge. The route and DI facts are
#: syntactic -- the decorator *is* the declaration -- so unlike `CALLS` there is
#: no tier ladder behind them and no name to guess at. `MODELS` resolves a name
#: and so can be ambiguous, which is why it carries a confidence below 1.
METHOD_FRAMEWORK = "framework-resolver"

#: Kinds a `MODELS` edge may point at: an ORM relation names a class.
MODEL_KINDS = frozenset({"class", "interface", "type", "struct"})


def add_framework_edges(
    g: Graph,
    parsed: dict[str, ParsedFile],
    imported_files: dict[str, set[str]],
    import_aliases: dict[str, dict[str, tuple[str, str | None]]],
    named_in: Callable[[str, Iterable[str]], list[str]],
) -> None:
    """`ROUTES_TO` / `INJECTS` / `MODELS` from captured framework facts.

    Three different resolution problems, deliberately not forced into one shape:

    * **`ROUTES_TO`** from a decorator needs no name resolution at all. The handler
      is the decorated symbol, so the edge is exact and carries confidence 1.0. What
      it does need is a *node* for the route, because the thing an agent asks
      about ("what serves `POST /orders`?") is the endpoint, and no endpoint
      existed in the graph before. One `route` node per method-and-path,
      shared by every handler that declares it -- two handlers on one path is a
      real thing and the graph should show both rather than silently keeping
      whichever was parsed last.
    * **`INJECTS`** resolves a name the same careful way `--reference-edges`
      does: same-file top level, or imported by that name, never a
      repository-wide fallback. A dependency that does not bind is counted in
      `framework_edges_unresolved` and dropped.
    * **`MODELS`** resolves a class name, which genuinely can be ambiguous --
      two Django apps each with a `User` model is the ordinary case -- so an
      unqualified string target falls back to the repository-wide index and is
      priced at `1/n` and marked `ambiguous`, exactly as `CALLS` is, rather
      than being picked.

    A class's mount prefix is applied to the routes its methods declare, which
    is what makes a NestJS `@Controller('users')` plus `@Get(':id')` come out as
    `GET /users/:id` -- the path a client actually calls, and the only form
    worth citing back to someone.
    """
    from .bindings import join_path

    for key in ("routes", "injects", "models", "unresolved"):
        g.stats[f"framework_edges_{key}"] += 0

    # A class's mount prefix, so its methods' routes can be joined onto it.
    prefixes: dict[tuple[str, str], str] = {}
    for rel, pf in parsed.items():
        for sym in pf.symbols:
            for fact in sym.frameworks:
                if fact["kind"] == "mount":
                    prefixes[(rel, symbol_key(sym))] = fact["path"]

    for rel, pf in parsed.items():
        for sym in pf.symbols:
            if not sym.frameworks:
                continue
            sid = f"sym:{rel}::{symbol_key(sym)}"
            # The enclosing class's prefix, when this symbol is a method of a
            # mounted controller. `symbol_parent_key`, not `sym.parent`:
            # `prefixes` is keyed by `symbol_key`, which carries the `@L<line>`
            # suffix a second same-named class in one file is given, and the
            # parent *qualname* does not -- so a qualname lookup missed the
            # disambiguated class and hit its sibling, handing the second
            # controller's methods the first one's prefix. A mounted class
            # declaring routes of its own joins onto itself.
            pkey = symbol_parent_key(sym)
            prefix = prefixes.get((rel, pkey), "") if pkey else ""
            own = prefixes.get((rel, symbol_key(sym)))
            if own is not None:
                prefix = own

            # Model relations are grouped by target before they are emitted.
            # `Graph.add_edge` dedupes on `(src, dst, type)`, so a class with
            # two relations to the *same* model -- `author` and `editor` both
            # `ForeignKey(Author)`, which is ordinary -- produced one edge and
            # silently kept whichever field was parsed first. Grouping makes
            # the edge carry every declaring field and a `count`, the way a
            # `CALLS` edge already carries a count for repeated calls.
            by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for fact in sym.frameworks:
                kind = fact["kind"]
                if kind == "route":
                    mounted = join_path(prefix, fact.get("prefix", ""))
                    _add_route(g, rel, sid, fact, join_path(mounted, fact["path"]))
                elif kind == "inject":
                    _add_inject(g, rel, sid, fact, imported_files, import_aliases, named_in)
                elif kind == "model":
                    by_target[fact["name"]].append(fact)
            for group in by_target.values():
                _add_model(g, rel, sid, group, imported_files, import_aliases, named_in)


def _url_budget_exhausted(g: Graph) -> bool:
    if "build_duration_exceeded" in g.limits_hit or "memory_dropped" in g.limits_hit:
        return True
    if g.limit_policy == "fail":
        return False
    return "nodes_dropped" in g.limits_hit or "edges_dropped" in g.limits_hit


def add_url_pattern_edges(
    g: Graph,
    root: Path,
    parsed: dict[str, ParsedFile],
    receivers: ReceiverResolver,
    read: Callable[[Path], bytes],
) -> None:
    """`ROUTES_TO` from Django's `urlpatterns`, with `include()` prefixes joined on.

    Read from the source again rather than captured at parse time: the list is
    module-level, so no symbol owns it. The method is `ANY`: a URL pattern does
    not say which verbs its view answers.
    """
    from .bindings import extract_url_patterns, join_path

    if _url_budget_exhausted(g):
        return
    patterns: dict[str, list[dict[str, Any]]] = {}
    for rel, pf in parsed.items():
        # Only a file importing Django's own `path` declares one.
        if pf.lang == "python" and any(
            d.module in ("django.urls", "django.conf.urls") for d in pf.import_details
        ):
            try:
                patterns[rel] = extract_url_patterns(read(root / rel))
            except OSError:
                # A parent that cannot be read (or changed since it was parsed)
                # would leave its children's routes without their mount prefix;
                # nothing has been emitted yet, so the whole pass stops here.
                return
    included = {
        target
        for rel, facts in patterns.items()
        for f in facts
        if f["include"] and (target := receivers.module_file(rel, f["include"])) is not None
    }

    seen_states: set[tuple[str, str, tuple[str, ...]]] = set()

    def emit(rel: str, prefix: str, trail: tuple[str, ...]) -> None:
        if _url_budget_exhausted(g):
            return
        state = (rel, prefix, trail)
        if state in seen_states:
            return
        seen_states.add(state)
        for fact in patterns.get(rel, ()):
            if _url_budget_exhausted(g):
                return
            full = (prefix or "/") if fact["path"] == "" else join_path(prefix, fact["path"])
            # Django routes `items` and `items/` apart; join_path strips the slash.
            if fact["path"].endswith("/") and not full.endswith("/"):
                full += "/"
            if fact["include"]:
                target = receivers.module_file(rel, fact["include"])
                if target is not None and target not in trail and len(trail) < 8:
                    emit(target, full, (*trail, target))
                continue
            sid = receivers.symbol_named(rel, fact["handler"])
            if sid is None:
                g.stats["framework_edges_unresolved"] += 1
            else:
                _add_route(g, rel, sid, fact, full, "urlpattern")
                if _url_budget_exhausted(g):
                    return

    for rel in patterns:
        if _url_budget_exhausted(g):
            break
        if rel not in included:
            emit(rel, "", (rel,))


def _add_route(
    g: Graph, rel: str, sid: str, fact: dict[str, Any], full: str, how: str = "decorator"
) -> None:
    # A token in a URL path reaches every export through the id: redact it first.
    from .graph import _redact_metadata

    full = _redact_metadata(full, g)
    rid = f"route:{fact['method']} {full}"
    g.add_node(
        rid,
        type="route",
        name=f"{fact['method']} {full}",
        method=fact["method"],
        route_path=full,
        framework_decorator=fact["decorator"],
        path=rel,
        # The declaring line (decorator or urlpattern entry), so the route cites.
        start_line=fact.get("line"),
        end_line=fact.get("line"),
    )
    g.add_edge(
        rid,
        sid,
        "ROUTES_TO",
        confidence=1.0,
        resolution_kind=how,
        method=METHOD_FRAMEWORK,
        evidence=make_evidence(rel, fact.get("line")),
    )
    g.stats["framework_edges_routes"] += 1


def _bind_name(
    g: Graph,
    rel: str,
    name: str,
    wanted_kinds: frozenset[str] | None,
    imported_files: dict[str, set[str]],
    import_aliases: dict[str, dict[str, tuple[str, str | None]]],
    named_in: Callable[[str, Iterable[str]], list[str]],
) -> tuple[list[str], str]:
    """`(candidates, how)` for a name, same-file then imported -- never wider.

    The shared half of `INJECTS` and `MODELS` resolution, and the same policy
    `add_reference_edges` uses: precision over recall, so a name that does not
    bind here is reported unresolved rather than matched against the whole
    repository. `MODELS` adds a wider fallback of its own on top of this.
    """

    def ok(nid: str) -> bool:
        node = g.nodes.get(nid, {})
        if wanted_kinds is None:
            return node.get("type") == "symbol"
        return node.get("kind") in wanted_kinds

    cands = [c for c in (f"sym:{rel}::{name}",) if ok(c)]
    if cands:
        return cands, "same_file"
    alias = import_aliases.get(rel, {}).get(name)
    target = (alias[1] or name) if alias else name
    how = "import_alias" if alias else "imported_symbol"
    return [
        c
        for c in named_in(target, imported_files.get(rel, ()))
        if ok(c) and g.nodes[c].get("qualname") == target
    ], how


def _emit(
    g: Graph,
    rel: str,
    sid: str,
    cands: list[str],
    etype: str,
    how: str,
    fact: dict[str, Any],
    **extra: Any,
) -> None:
    for c in cands:
        g.add_edge(
            sid,
            c,
            etype,
            confidence=round(1.0 / len(cands), 3),
            resolution_kind=how,
            candidate_count=len(cands),
            method=METHOD_FRAMEWORK,
            evidence=make_evidence(rel, fact.get("line")),
            **extra,
            **({"ambiguous": True} if len(cands) > 1 else {}),
        )


def _add_inject(
    g: Graph,
    rel: str,
    sid: str,
    fact: dict[str, Any],
    imported_files: dict[str, set[str]],
    import_aliases: dict[str, dict[str, tuple[str, str | None]]],
    named_in: Callable[[str, Iterable[str]], list[str]],
) -> None:
    # `module.provider` binds on its last segment, like a receiver-stripped call.
    name = fact["name"].rsplit(".", 1)[-1]
    cands, how = _bind_name(g, rel, name, None, imported_files, import_aliases, named_in)
    if not cands:
        g.stats["framework_edges_unresolved"] += 1
        return
    _emit(g, rel, sid, cands, "INJECTS", how, fact)
    g.stats["framework_edges_injects"] += 1


def _add_model(
    g: Graph,
    rel: str,
    sid: str,
    group: list[dict[str, Any]],
    imported_files: dict[str, set[str]],
    import_aliases: dict[str, dict[str, tuple[str, str | None]]],
    named_in: Callable[[str, Iterable[str]], list[str]],
) -> None:
    """One `MODELS` edge for every relation this class declares to one target.

    `group` is every field naming the same model. The edge cites the first
    one's line, because that is the one a reader checking the claim will find,
    and `fields`/`count` say how many more there are -- the same choice a
    `CALLS` edge makes for repeated calls of one name.
    """
    fact = group[0]
    target = fact["name"]
    if target == "self":
        # Django's `"self"` is the model itself: an honest self-edge, rather
        # than dropping a relation that genuinely exists.
        cands, how = [sid], "self_reference"
    else:
        cands, how = _bind_name(
            g, rel, target, MODEL_KINDS, imported_files, import_aliases, named_in
        )
        if not cands:
            # A model named by string and defined in another app is the
            # ordinary Django case, and the whole point of the string form, so
            # this is the one framework edge with a repository-wide fallback.
            how = "repo_wide"
            cands = [
                nid
                for nid, n in g.nodes.items()
                if n.get("type") == "symbol"
                and n.get("kind") in MODEL_KINDS
                and n.get("name") == target
            ]
    if not cands:
        g.stats["framework_edges_unresolved"] += 1
        return
    _emit(
        g,
        rel,
        sid,
        cands,
        "MODELS",
        how,
        fact,
        relation=fact["relation"],
        field=fact["field"],
        count=len(group),
        **({"fields": sorted({f["field"] for f in group})} if len(group) > 1 else {}),
    )
    g.stats["framework_edges_models"] += 1
