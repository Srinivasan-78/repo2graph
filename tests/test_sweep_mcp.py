"""Silent-truncation sweep: every cut an MCP reply makes is said in the reply.

Each test fails on the code before the sweep: the cut happened, but nothing in
the reply (no JSON flag, no leading `_note:` paragraph) told the client.
"""

import importlib
import json

from conftest import MINI_QUERY, SYM_AUDIT, SYM_ROUTE

from repo2graph import mcp
from repo2graph.mcp.common import MCP_MAX_PAGED_NEIGHBOURS
from repo2graph.query import Index, count_tokens

FILE_AUDIT = "file:pkg/audit.py"
FILE_GATEWAY = "file:pkg/gateway.py"
FILE_NOTES = "file:docs/notes.md"
FILE_ENV = "file:.env"


def _wire_cochange(idx: Index, a: str, b: str, count: int) -> None:
    edge = {"src": a, "dst": b, "type": "CO_CHANGE", "count": count}
    idx.adj[a].append((b, "CO_CHANGE", "out", edge))
    idx.adj[b].append((a, "CO_CHANGE", "in", edge))


def _json_body(text: str) -> tuple[str, object]:
    """(leading notes, parsed JSON) of a reply."""
    notes = ""
    while text.startswith("_note:"):
        note, _, text = text.partition("\n\n")
        notes += note + "\n"
    return notes, json.loads(text)


# --- repo_search (unpaged) -------------------------------------------------


def test_unpaged_search_says_when_results_were_cut(big_index):
    idx = Index(big_index)
    out = mcp.tool_repo_search(idx, MINI_QUERY, k=20, budget_tokens=400)
    assert out.startswith("_note: results were cut to fit budget_tokens=400 (max 12000)")
    assert 'cursor=""' in out.split("\n\n")[0]
    # The note is paid for out of the budget, not on top of it.
    assert count_tokens(out) <= 400


def test_search_cut_at_the_ceiling_does_not_say_raise_it(big_index, monkeypatch):
    import repo2graph.mcp.retrieval as retrieval

    monkeypatch.setattr(retrieval, "MCP_MAX_BUDGET_TOKENS", 400)
    out = mcp.tool_repo_search(Index(big_index), MINI_QUERY, k=20, budget_tokens=400)
    first = out.split("\n\n")[0]
    assert first.startswith("_note: results were cut to fit budget_tokens=400, the maximum")
    assert "raise" not in first and 'cursor=""' in first


def test_paged_search_says_when_its_page_was_trimmed(mini_index):
    idx = Index(mini_index)
    big = "".join(f"- line {i} of an oversized page\n" for i in range(4000))
    idx.pack_context = lambda *a, **k: {  # type: ignore[method-assign]
        "markdown": big,
        "truncated": False,
        "next_seed_offset": None,
    }
    out = mcp.tool_repo_search(idx, MINI_QUERY, budget_tokens=300, cursor="")
    assert "_note: this page was cut to fit budget_tokens=300" in out
    whole = mcp.tool_repo_search(idx, MINI_QUERY, budget_tokens=12000, cursor="")
    assert "this page was cut" in whole  # 4000 lines overflow even the maximum


def test_unpaged_search_that_fits_has_no_cut_note(mini_index):
    out = mcp.tool_repo_search(Index(mini_index), MINI_QUERY, budget_tokens=12000)
    assert "results were cut" not in out


# --- repo_find_symbol ------------------------------------------------------


def _flood_symbols(idx: Index, n: int) -> None:
    for i in range(n):
        nid = f"sym:pkg/flood.py::dup{i}"
        idx.nodes[nid] = {
            "id": nid,
            "name": "dup",
            "qualname": "dup",
            "kind": "function",
            "path": "pkg/flood.py",
            "lang": "python",
            "start_line": 1,
            "end_line": 2,
        }
    importlib.import_module("repo2graph.mcp.retrieval")._AUX_CACHE.pop(idx, None)


def test_find_symbol_says_more_matches_exist_past_limit(mini_index):
    idx = Index(mini_index)
    _flood_symbols(idx, 7)
    notes, rows = _json_body(mcp.tool_repo_find_symbol(idx, "dup", limit=5))
    assert isinstance(rows, list) and len(rows) == 5
    assert "more matches exist than the 5 shown" in notes
    assert f"max {mcp.MCP_MAX_FIND_LIMIT}" in notes


def test_find_symbol_with_every_match_shown_has_no_note(mini_index):
    idx = Index(mini_index)
    _flood_symbols(idx, 5)
    out = mcp.tool_repo_find_symbol(idx, "dup", limit=5)
    assert not out.startswith("_note:")
    assert len(json.loads(out)) == 5


# --- repo_neighbours JSON --------------------------------------------------


def test_neighbours_json_flags_a_cut_cochange_list(mini_index):
    idx = Index(mini_index)
    _wire_cochange(idx, FILE_AUDIT, FILE_NOTES, 5)
    _wire_cochange(idx, FILE_AUDIT, FILE_GATEWAY, 8)
    cut = json.loads(mcp.tool_repo_neighbours(idx, SYM_AUDIT, format="json", limit=1))
    assert len(cut["cochange"]) == 1 and cut["cochange_truncated"] is True
    whole = json.loads(mcp.tool_repo_neighbours(idx, SYM_AUDIT, format="json", limit=50))
    assert len(whole["cochange"]) == 2 and whole["cochange_truncated"] is False
    page = json.loads(mcp.tool_repo_neighbours(idx, SYM_AUDIT, format="json", limit=1, cursor=""))
    assert page["cochange_truncated"] is True


def test_paged_neighbours_json_reports_the_ceiling_on_the_first_page(mini_index):
    idx = Index(mini_index)
    # More rows than the paging ceiling, so the walk is capped from page one.
    idx.expand = lambda seeds, **kw: [
        (f"sym:pkg/flood.py::n{i}", "CALLS", "out", seeds[0])
        for i in range(MCP_MAX_PAGED_NEIGHBOURS + 5)
    ]
    page = json.loads(mcp.tool_repo_neighbours(idx, SYM_ROUTE, format="json", limit=5, cursor=""))
    assert page["next_cursor"]
    assert page["truncated"] is True


# --- repo_blast_radius -----------------------------------------------------


def test_blast_radius_refuses_a_secret_node_in_its_own_name(mini_index, monkeypatch):
    retrieval = importlib.import_module("repo2graph.mcp.retrieval")
    monkeypatch.setattr(retrieval, "_path_secret", lambda index, node_id: True)
    out = mcp.tool_repo_blast_radius(Index(mini_index), SYM_AUDIT)
    assert "repo_blast_radius refuses a secret-excluded node id" in out
    assert "repo_neighbours" not in out


def _blast(idx: Index, include_cochange: object) -> tuple[str, dict]:
    notes, body = _json_body(
        mcp.tool_repo_blast_radius(idx, SYM_AUDIT, include_cochange=include_cochange)
    )
    assert isinstance(body, dict)
    return notes, body


def test_blast_radius_reads_include_cochange_strings(mini_index):
    idx = Index(mini_index)
    _wire_cochange(idx, FILE_AUDIT, FILE_GATEWAY, 8)
    for off in ("false", "FALSE", " False ", False):
        notes, body = _blast(idx, off)
        assert body["cochange"] == [] and not notes, off
    for on in ("true", "True", True, None):
        notes, body = _blast(idx, on)
        assert body["cochange"] and not notes, on


def test_blast_radius_says_when_include_cochange_is_not_a_boolean(mini_index):
    idx = Index(mini_index)
    _wire_cochange(idx, FILE_AUDIT, FILE_GATEWAY, 8)
    for junk in ("no", 0, 1, [], "yes"):
        notes, body = _blast(idx, junk)
        assert body["cochange"], junk  # the default, true
        assert "include_cochange=" in notes and "used the default true" in notes, junk


def test_find_symbol_at_the_limit_ceiling_does_not_say_raise_it(mini_index):
    idx = Index(mini_index)
    _flood_symbols(idx, mcp.MCP_MAX_FIND_LIMIT + 5)
    notes, rows = _json_body(mcp.tool_repo_find_symbol(idx, "dup", limit=10**9))
    assert len(rows) == mcp.MCP_MAX_FIND_LIMIT
    assert "more matches exist" in notes and "raise limit" not in notes.lower()
    assert "narrow with kind, path_prefix, path" in notes.lower()


def test_find_symbol_does_not_suggest_a_filter_already_set(mini_index):
    idx = Index(mini_index)
    _flood_symbols(idx, 7)
    notes, _ = _json_body(mcp.tool_repo_find_symbol(idx, "dup", limit=5, path="pkg/flood.py"))
    assert "more matches exist" in notes
    assert "narrow with kind, path_prefix." in notes.lower()
