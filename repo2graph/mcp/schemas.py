"""Static MCP tool metadata: annotations, titles, descriptions, and JSON schemas.

Declaration only -- no handler logic and no index access, so the tool surface
can be read (and diffed) without walking the implementations.
"""

from __future__ import annotations

from .common import (
    DEFAULT_PATH_EDGE_TYPES,
    MCP_BUDGET_TOKENS,
    MCP_FIND_LIMIT,
    MCP_IMPACT_HOPS,
    MCP_IMPACT_LIMIT,
    MCP_MAX_BUDGET_TOKENS,
    MCP_MAX_FIND_LIMIT,
    MCP_MAX_HOPS,
    MCP_MAX_IMPACT_HOPS,
    MCP_MAX_K,
    MCP_MAX_NEIGHBOURS,
    MCP_MAX_PATH_HOPS,
    MCP_MAX_PATHS,
    MCP_MAX_READ_CONTEXT,
    MCP_MIN_BUDGET_TOKENS,
    MCP_NEIGHBOUR_LIMIT,
    MCP_PATH_HOPS,
    MCP_PATH_PATHS,
    MCP_READ_CONTEXT,
    PATH_EDGE_TYPES,
)


class ToolError(str):
    """A tool result that reports a failure rather than an answer.

    Behaves as a plain string, but transports inspect it to set `isError: true`.
    """

    __slots__ = ()


TOOL_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOL_ANNOTATIONS_AUTO_BUILD = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

TOOL_TITLES = {
    "repo_map": "Repository Map",
    "repo_search": "Search Codebase",
    "repo_neighbours": "Traverse Graph Neighbors",
    "repo_find_symbol": "Find Symbol by Name",
    "repo_read": "Read Cited Source Window",
    "repo_path_between": "Find Path Between Nodes",
    "repo_blast_radius": "Analyze Blast Radius",
    "repo_cache_stats": "Cache Statistics",
    "repo_build_status": "Build Task Status",
}

# Sent once at initialize: what holds for every tool, kept out of the descriptions
# (capped at 800 chars each). The `_note:` sentence is load-bearing -- a model never
# reads docs/mcp.md, and a bare JSON.parse of a noted reply fails.
SERVER_INSTRUCTIONS = (
    "repo2graph searches one indexed repository and follows its calls and imports. "
    "Ask repo_search a question; wherever a node_id is asked for, a plain symbol name or "
    "file path works too. Everything is read-only and secret files are excluded. "
    "A reply may start with `_note: ..._` paragraphs (an argument was defaulted, or the index "
    "is stale so cited lines may have moved): parse JSON only after the last one, and tell "
    "the user about a staleness note."
)

# Paid for by every agent in every session, so each says only what it returns
# and when to pick it over its siblings.
TOOL_DESCRIPTIONS = {
    "repo_map": (
        "Repository overview: languages, hub files and entry points. Read-only. Use when you "
        "need the layout; for a question use repo_search, for one symbol repo_neighbours."
    ),
    "repo_search": (
        "Answers a question about the code with cited source, `[cite: path:start-end]`, plus "
        "related callers and callees. Read-only. Use when you don't know where something is. "
        'detail="outline" lists the matches for about a tenth of the tokens. For one symbol\'s '
        "callers use repo_neighbours; for the layout, repo_map."
    ),
    "repo_neighbours": (
        "Callers, callees, base classes, definitions and tests of one symbol or file. "
        "Read-only. Use when you know its name; otherwise repo_search, or repo_map for layout."
    ),
    "repo_find_symbol": (
        "Where a symbol is defined, as JSON: node_id, path and lines. Looks up a name, or "
        "`path` + `line`. Read-only. Use when you know the name; for a question use "
        "repo_search, for the layout repo_map."
    ),
    "repo_read": (
        "Source lines from the index, with secrets redacted. Read-only. Use when you want "
        "more of what repo_search or repo_neighbours cited."
    ),
    "repo_path_between": (
        "How one symbol reaches another: the call and import paths, as JSON. Read-only. Use "
        "when asking how X gets to Y; for one hop use repo_neighbours, otherwise repo_search."
    ),
    "repo_blast_radius": (
        "What depends on a symbol, as JSON: callers, subclasses, importers, tests, fixture "
        "users and more, plus co-edited files. Read-only. Use when about to change it. "
        "repo_read shows its code; repo_search finds it."
    ),
    "repo_cache_stats": (
        "Result-cache counters, as JSON. Read-only. Use when debugging this server; to look "
        "at code use repo_search or repo_map."
    ),
    "repo_build_status": (
        "Progress of a background index build, as JSON. Read-only. Use when a reply gave you "
        "a task_id; once it is done, use repo_search or repo_map."
    ),
}

# The two that never open an index (server._INDEX_FREE_TOOLS), so never build one.
BUILD_CAPABLE_TOOLS = frozenset(TOOL_DESCRIPTIONS) - {"repo_build_status", "repo_cache_stats"}

# Paging is opt-in (#389): omitting `cursor` returns exactly the unpaged answer.
_CURSOR_DESCRIPTION = (
    'Pages through {page}: "" for the first page. Continue with the `next_cursor` '
    "field in JSON or the `next_cursor:` line in Markdown."
)

TOOL_SCHEMAS = {
    "repo_map": {"type": "object", "properties": {}},
    "repo_search": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "A question, search terms or a symbol name.",
            },
            "k": {
                "type": "integer",
                "description": f"Matches to start from (default 8, max {MCP_MAX_K}).",
            },
            "hops": {
                "type": "integer",
                "description": f"Call/import steps to follow (default 1, max {MCP_MAX_HOPS}).",
            },
            "budget_tokens": {
                "type": "integer",
                "description": f"Size of the answer (default {MCP_BUDGET_TOKENS}, min {MCP_MIN_BUDGET_TOKENS}, max {MCP_MAX_BUDGET_TOKENS}).",
            },
            "cursor": {
                "type": "string",
                "description": _CURSOR_DESCRIPTION.format(page="matches"),
            },
            "repo_map": {
                "type": "boolean",
                "description": "true starts with the overview, false omits it.",
            },
            "detail": {
                "type": "string",
                "enum": ["code", "outline"],
                "description": (
                    "code (default), or outline: one line per match, up to 20. "
                    "With outline, omit cursor and budget_tokens."
                ),
            },
            "path_prefix": {
                "type": "string",
                "description": "Only return code whose path starts with this (e.g. 'src/auth/').",
            },
            "lang": {
                "type": "string",
                "description": "Only return code in this language (e.g. 'python', 'typescript').",
            },
            # `neighbours` / `max_neighbours` are not advertised: citation mode measured
            # worse than the default, and an agent picks its arguments from here.
        },
        "required": ["query"],
    },
    "repo_neighbours": {
        "type": "object",
        "properties": {
            "node_id": {
                "type": "string",
                "description": "A symbol name, file path or node_id.",
            },
            "hops": {
                "type": "integer",
                "description": f"Steps to follow (default 1, max {MCP_MAX_HOPS}).",
            },
            "limit": {
                "type": "integer",
                "description": f"Rows to return (default {MCP_NEIGHBOUR_LIMIT}, max {MCP_MAX_NEIGHBOURS}).",
            },
            "min_confidence": {
                "type": "number",
                "description": "0 to 1 (default 0): drops less certain links; 1 keeps only sure ones.",
            },
            "cursor": {
                "type": "string",
                "description": _CURSOR_DESCRIPTION.format(page="rows"),
            },
            "format": {
                "type": "string",
                "enum": ["markdown", "json"],
                "description": "markdown (default), or json for programs.",
            },
        },
        "required": ["node_id"],
    },
    "repo_find_symbol": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Symbol or file name, unless `path` and `line` are given.",
            },
            "path": {
                "type": "string",
                "description": "Only in this file, e.g. 'pkg/mod.py'.",
            },
            "line": {
                "type": "integer",
                "description": "Only what encloses this line of `path`, innermost first.",
            },
            "kind": {
                "type": "string",
                "description": "Only this kind: function, class or method.",
            },
            "path_prefix": {
                "type": "string",
                "description": "Only under this path, e.g. 'pkg/'.",
            },
            "limit": {
                "type": "integer",
                "description": f"Matches to return (default {MCP_FIND_LIMIT}, max {MCP_MAX_FIND_LIMIT}).",
            },
        },
        # `name` or `path` + `line` (#400): either one is a complete question, so
        # neither is required by the schema; the handler refuses a call with neither.
        "required": [],
    },
    "repo_read": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path as it appears in a citation.",
            },
            "start_line": {
                "type": "integer",
                "description": "First line to read (default 1).",
            },
            "end_line": {
                "type": "integer",
                "description": "Last line to read (default: start_line).",
            },
            "context": {
                "type": "integer",
                "description": f"Extra lines each side (default {MCP_READ_CONTEXT}, max {MCP_MAX_READ_CONTEXT}).",
            },
        },
        "required": ["path"],
    },
    "repo_path_between": {
        "type": "object",
        "properties": {
            "from_id": {
                "type": "string",
                "description": "Start: a symbol name, path or node_id.",
            },
            "to_id": {
                "type": "string",
                "description": "End: a symbol name, path or node_id.",
            },
            "max_hops": {
                "type": "integer",
                "description": f"Longest path (default {MCP_PATH_HOPS}, max {MCP_MAX_PATH_HOPS}).",
            },
            "edge_types": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(PATH_EDGE_TYPES)},
                "description": f"Links to follow (default {list(DEFAULT_PATH_EDGE_TYPES)}).",
            },
            "max_paths": {
                "type": "integer",
                "description": f"Paths to return (default {MCP_PATH_PATHS}, max {MCP_MAX_PATHS}).",
            },
        },
        "required": ["from_id", "to_id"],
    },
    "repo_blast_radius": {
        "type": "object",
        "properties": {
            "node_id": {
                "type": "string",
                "description": "A symbol name, file path or node_id.",
            },
            "max_hops": {
                "type": "integer",
                "description": f"Steps to follow back (default {MCP_IMPACT_HOPS}, max {MCP_MAX_IMPACT_HOPS}).",
            },
            "include_cochange": {
                "type": "boolean",
                "description": "Include co-edited files (default true).",
            },
            "limit": {
                "type": "integer",
                "description": f"Rows per section (default {MCP_IMPACT_LIMIT}, max {MCP_MAX_NEIGHBOURS}).",
            },
        },
        "required": ["node_id"],
    },
    "repo_cache_stats": {"type": "object", "properties": {}},
    "repo_build_status": {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "The task_id an earlier reply gave.",
            },
        },
        "required": ["task_id"],
    },
}


def tool_annotations(name: str, auto_build: bool) -> dict[str, object]:
    """Return annotations dictionary for the specified tool name."""
    base = (
        TOOL_ANNOTATIONS_AUTO_BUILD
        if (auto_build and name in BUILD_CAPABLE_TOOLS)
        else TOOL_ANNOTATIONS
    )
    ann: dict[str, object] = dict(base)
    if name in TOOL_TITLES:
        ann["title"] = TOOL_TITLES[name]
    return ann
