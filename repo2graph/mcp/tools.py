"""MCP tool dispatch, plus the cache and build-status tools.

`schemas` declares the tool surface, `indexes` opens the index, `retrieval` and
`traversal` implement the handlers, and `dispatch` routes a call to one of them.
The public names are re-exported here as the single import point.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import safeio
from ..cache import CACHEABLE_TOOLS, ResultCache, make_key
from ..events import shell_arg
from ..export import path as artifact_path
from ..query import Index
from .common import (
    BUDGET_DEFAULTED,
    EMPTY_RESULT,
    MCP_FIND_LIMIT,
    MCP_IMPACT_HOPS,
    MCP_IMPACT_LIMIT,
    MCP_MAX_TASK_ID_CHARS,
    MCP_NEIGHBOUR_LIMIT,
    MCP_PATH_HOPS,
    MCP_PATH_PATHS,
    MCP_READ_CONTEXT,
    _build_index,
    _has_index,
    _path_secret,
    _staleness_note,
    _str,
    build_snapshot,
    dumps,
    open_index,
    open_index_or_task,
    prepend_note,
    secret_path,
)
from .retrieval import (
    _bool_arg,
    tool_repo_blast_radius,
    tool_repo_find_symbol,
    tool_repo_map,
    tool_repo_neighbours,
    tool_repo_path_between,
    tool_repo_read,
    tool_repo_search,
)
from .schemas import (
    BUILD_CAPABLE_TOOLS,
    SERVER_INSTRUCTIONS,
    TOOL_ANNOTATIONS,
    TOOL_ANNOTATIONS_AUTO_BUILD,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    TOOL_TITLES,
    ToolError,
    tool_annotations,
)

# --- MCP resources and prompts, beside the tools rather than inside them (#388).

URI_PREFIX = "repo2graph://"

# uri name -> (artifact, MIME type, description). `map` is rendered, not read.
RESOURCES: dict[str, tuple[str | None, str, str]] = {
    "map": (
        None,
        "text/markdown",
        "The repository map: entry points, most-depended-on files and symbols. "
        "The same text repo_map returns, stable between builds.",
    ),
    "stats": (
        "stats.json",
        "application/json",
        "Graph shape and quality counters for the current index.",
    ),
    "manifest": (
        "manifest.json",
        "application/json",
        "Build provenance: schema version, build id, what each artifact holds.",
    ),
}


def list_resources(index_dir: str | Path) -> list[dict[str, str]]:
    """The resources this index can serve, as {uri, name, description, mime_type}."""
    out = []
    # Before the first build every resource is listed: the build writes them all.
    built = _has_index(Path(index_dir))
    for name, (artifact, mime, desc) in RESOURCES.items():
        if built and artifact is not None and not artifact_path(index_dir, artifact).is_file():
            continue
        out.append({"uri": URI_PREFIX + name, "name": name, "description": desc, "mime_type": mime})
    return out


def read_resource(index: Any, uri: str) -> tuple[str, str]:
    """(text, MIME type) for one resource URI.

    Raises:
        ValueError: A URI this server does not serve.
    """
    name = uri[len(URI_PREFIX) :] if uri.startswith(URI_PREFIX) else ""
    if name not in RESOURCES:
        known = ", ".join(URI_PREFIX + n for n in RESOURCES)
        raise ValueError(f"unknown resource {uri!r}; this server serves {known}")
    artifact, mime, _desc = RESOURCES[name]
    if artifact is None:
        return _staleness_note(index) + str(dispatch(index, "repo_map", {})), mime
    path = artifact_path(index.dir, artifact)

    def corrupt(why: str) -> ValueError:
        return ValueError(
            f"corrupt index at {index.dir}: {artifact} {why}\n"
            f"rebuild it with `repo2graph build <repo> -o {shell_arg(index.dir)}`"
        )

    if path.exists() and not path.is_file():
        raise corrupt("is not a regular file")
    if not path.is_file():
        raise ValueError(f"{uri}: this index has no {artifact}")
    text = path.read_text(encoding="utf8", errors="replace")
    if artifact in ("stats.json", "manifest.json"):
        try:
            text = _hide_secrets(index, text)
        except (ValueError, RecursionError) as exc:
            raise corrupt(f"cannot be read ({exc})") from None
    return text, mime


def _hide_secrets(index: Any, text: str) -> str:
    """stats.json / manifest.json without the hubs and entry points the server hides.

    Both were written at build time, before the server's --secret-dir/--secret-keyword."""
    doc = safeio.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("is not a JSON object")
    if isinstance(doc.get("top_hub_nodes"), list):
        doc["top_hub_nodes"] = [
            h
            for h in doc["top_hub_nodes"]
            # A node the held graph does not have (a rebuild in between) cannot be classified.
            if isinstance(h, dict)
            and index.store.has(str(h.get("node_id") or ""))
            and not _path_secret(index, str(h["node_id"]))
        ]
    if isinstance(doc.get("entrypoints"), list):
        doc["entrypoints"] = [
            e
            for e in doc["entrypoints"]
            if not (isinstance(e, dict) and secret_path(str(e.get("path") or "")))
        ]
    return json.dumps(doc, indent=2) + "\n"


# name -> (description, [(argument, description, required)], message template)
PROMPTS: dict[str, tuple[str, list[tuple[str, str, bool]], str]] = {
    "explain-symbol": (
        "Explain what a function or class does and who uses it.",
        [("symbol", "the function, method or class name", True)],
        "Explain `{symbol}` in this repository. Find it with repo_find_symbol, read it "
        "with repo_read, list its callers, callees and tests with repo_neighbours, and "
        "answer only from what those tools return, citing [cite: path:start-end].",
    ),
    "trace-flow": (
        "Trace how execution gets from one symbol to another.",
        [("source", "where the flow starts", True), ("target", "where it should end", True)],
        "Trace how `{source}` reaches `{target}`. Resolve both with repo_find_symbol, "
        "then use repo_path_between, and read each hop with repo_read. Say so plainly "
        "if no path exists in the graph.",
    ),
    "what-breaks": (
        "List what depends on a symbol before changing it.",
        [("symbol", "the symbol about to change", True)],
        "Before `{symbol}` changes: resolve it with repo_find_symbol, then list what "
        "depends on it with repo_blast_radius and the tests that reach it with "
        "repo_neighbours (TESTS in). Group the result by file.",
    ),
    "orient": (
        "Get oriented in an unfamiliar repository.",
        [],
        "Give me a tour of this repository: start from the repo2graph://map resource "
        "or repo_map, then use repo_search on the two or three most central areas and "
        "summarise what each does, citing [cite: path:start-end].",
    ),
}


def list_prompts() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": desc,
            "arguments": [{"name": a, "description": d, "required": r} for a, d, r in args],
        }
        for name, (desc, args, _template) in PROMPTS.items()
    ]


def get_prompt(name: str, arguments: dict[str, Any] | None) -> tuple[str, str]:
    """(description, user message) for one prompt.

    Raises:
        ValueError: An unknown prompt or a missing required argument.
    """
    if name not in PROMPTS:
        raise ValueError(f"unknown prompt {name!r}; this server has {', '.join(PROMPTS)}")
    desc, args, template = PROMPTS[name]
    given = {k: str(v)[:500] for k, v in (arguments or {}).items()}
    missing = [a for a, _d, required in args if required and not given.get(a, "").strip()]
    if missing:
        raise ValueError(f"prompt {name!r} needs {', '.join(missing)}")
    return desc, template.format(**{a: given.get(a, "") for a, _d, _r in args})


__all__ = [
    "BUDGET_DEFAULTED",
    "BUILD_CAPABLE_TOOLS",
    "EMPTY_RESULT",
    "SERVER_INSTRUCTIONS",
    "TOOL_ANNOTATIONS",
    "TOOL_ANNOTATIONS_AUTO_BUILD",
    "TOOL_DESCRIPTIONS",
    "TOOL_SCHEMAS",
    "TOOL_TITLES",
    "ToolError",
    "_build_index",
    "_staleness_note",
    "dispatch",
    "open_index",
    "open_index_or_task",
    "tool_annotations",
    "tool_build_status",
    "tool_cache_stats",
    "tool_repo_blast_radius",
    "tool_repo_find_symbol",
    "tool_repo_map",
    "tool_repo_neighbours",
    "tool_repo_path_between",
    "tool_repo_read",
    "tool_repo_search",
]


def tool_cache_stats(cache: ResultCache | None) -> str:
    """Return cache metrics as JSON."""
    if cache is None:
        return dumps(
            {"enabled": False, "hits": 0, "misses": 0, "size": 0, "max_size": 0, "ttl_s": 0}
        )
    return dumps(cache.stats())


def tool_build_status(tasks: Any, task_id: str) -> str:
    """Return status of a background build task as JSON."""
    task_id = _str(task_id, MCP_MAX_TASK_ID_CHARS)
    # Echoed back in full only when short: a long id is the caller's own text.
    shown = task_id if len(task_id) <= 64 else task_id[:61] + "..."
    if tasks is None:
        return ToolError(
            dumps(
                {
                    "task_id": shown,
                    "status": "unknown",
                    "error": "this server builds synchronously; there are no build "
                    "tasks to report. Start it with --async-build to use "
                    "repo_build_status.",
                }
            )
        )
    if not task_id.strip():
        return ToolError(
            dumps(
                {
                    "task_id": "",
                    "status": "unknown",
                    "error": "repo_build_status needs a `task_id`: the id a tool call "
                    "returned when it started a background build.",
                }
            )
        )
    task = tasks.get(task_id)
    if task is None:
        return ToolError(
            dumps(
                {
                    "task_id": shown,
                    "status": "unknown",
                    "error": "no build task with that id. Ids are issued by the "
                    "tool call that starts a build and do not survive a "
                    "server restart.",
                }
            )
        )
    return dumps(build_snapshot(task))


# Arguments whose handler already notes a bad value, or refuses it outright.
# Arguments whose handler writes its own note (or accepts the shape) instead.
_SELF_CHECKED = frozenset(
    {
        ("repo_neighbours", "format"),
        ("repo_blast_radius", "include_cochange"),  # notes the default it used
        ("repo_path_between", "edge_types"),  # one string is a one-type list
    }
)
# String arguments a handler drops, rather than coerces, when given another type.
_DROPPED_IF_NOT_STR = frozenset({("repo_search", "path_prefix"), ("repo_search", "lang")})


def _arg_notes(name: str, args: dict[str, Any]) -> str:
    """`_note:` lines for arguments the tool ignored or could not use as sent.

    Integers are left to the handlers (`_defaulted_notes`), as is `cursor`,
    which a handler refuses with an error instead.
    """
    schema: dict[str, Any] = TOOL_SCHEMAS.get(name, {})
    props: dict[str, Any] = schema.get("properties", {})
    notes = []
    unknown = [str(k) for k in args if k not in props]
    if unknown:
        takes = ", ".join(props) or "no arguments"
        notes.append(
            f"ignored unknown argument(s) {', '.join(unknown[:5])[:200]}; {name} takes {takes}"
        )
    for key, spec in props.items():
        value = args.get(key)
        if value is None or key == "cursor" or (name, key) in _SELF_CHECKED:
            continue
        shown = repr(value)[:40]
        kind = spec.get("type")
        if kind == "string" and not isinstance(value, str):
            if (name, key) in _DROPPED_IF_NOT_STR:
                notes.append(f"{key}={shown} is not a string; ignored it")
            else:
                notes.append(f"{key}={shown} is not a string; read it as {str(value)[:40]!r}")
        elif kind == "string" and "enum" in spec and value not in spec["enum"]:
            choices = ", ".join(spec["enum"])
            notes.append(f"{key}={shown} is not one of {choices}; used {spec['enum'][0]}")
        elif kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
            notes.append(f"{key}={shown} is not a number; used the default")
        elif kind == "boolean" and _bool_arg(value) is None:  # "false" is read as False
            notes.append(f"{key}={shown} is not true or false; used the default")
        elif kind == "array" and not isinstance(value, list):
            notes.append(f"{key}={shown} is not a list; used the default")
    return "".join(f"_note: {n}._\n\n" for n in notes)


def dispatch(
    index: Index | None,
    name: str,
    arguments: dict[str, Any] | None,
    cache: ResultCache | None = None,
    tasks: Any = None,
    reserve_tokens: int = 0,
) -> str:
    """Route tool call by name to its corresponding handler.

    `reserve_tokens` is held back by the token-budgeted tools (`repo_search`,
    paged `repo_neighbours`) for notes the caller will prepend.
    """
    args = arguments if isinstance(arguments, dict) else {}
    note = _arg_notes(name, args) if name in TOOL_SCHEMAS else ""
    # The argument notes lead the reply too, so they come out of its budget.
    reserve = reserve_tokens + (len(note) + 3) // 4
    result = _dispatch(index, name, args, cache, tasks, reserve)
    return prepend_note(note, result) if note else result


def _dispatch(
    index: Index | None,
    name: str,
    args: dict[str, Any],
    cache: ResultCache | None,
    tasks: Any,
    reserve_tokens: int,
) -> str:
    if name == "repo_build_status":
        return tool_build_status(tasks, str(args.get("task_id") or ""))
    if name == "repo_cache_stats":
        return tool_cache_stats(cache)
    if name not in TOOL_DESCRIPTIONS:
        return ToolError(f"unknown tool: {name!r}. Available: {', '.join(TOOL_DESCRIPTIONS)}.")

    # `cursor` is passed only when sent (#389). Pages are never cached: each
    # carries a freshly issued, expiring cursor.
    paging = {"cursor": args["cursor"]} if args.get("cursor") is not None else {}

    key = None
    if cache is not None and name in CACHEABLE_TOOLS and not paging:
        # A reply sized under one reserve must not be served under another.
        key = make_key(name, {**args, "\x00reserve": reserve_tokens} if reserve_tokens else args)
        hit = cache.get(key)
        if hit is not None:
            return str(hit)

    if index is None:
        return ToolError(
            "no index is open, so this tool cannot answer. Use "
            "repo_build_status to check whether one is still being built."
        )

    # These handlers are looked up on the `repo2graph.mcp` package at call time,
    # so a caller (and the test suite) can patch them there.
    pkg = sys.modules.get("repo2graph.mcp")

    def patchable(name: str, fn: Callable[..., str]) -> Callable[..., str]:
        found: Callable[..., str] = getattr(pkg, name, fn)
        return found

    _map = patchable("tool_repo_map", tool_repo_map)
    _search = patchable("tool_repo_search", tool_repo_search)
    _neighbours = patchable("tool_repo_neighbours", tool_repo_neighbours)
    _find = patchable("tool_repo_find_symbol", tool_repo_find_symbol)

    if name == "repo_map":
        result = _map(index)
    elif name == "repo_search":
        result = _search(
            index,
            str(args.get("query") or ""),
            k=args.get("k", 8),
            hops=args.get("hops", 1),
            budget_tokens=args.get("budget_tokens"),
            **paging,
            # Passed only when the server has notes to pay for (an incomplete or
            # stale index), so a patched handler is called as before otherwise.
            **({"reserve_tokens": reserve_tokens} if reserve_tokens else {}),
            **{k: args[k] for k in ("repo_map", "detail", "path_prefix", "lang") if k in args},
            # `neighbours` / `max_neighbours` are deliberately not forwarded nor
            # advertised: citation mode measured worse than the default.
        )
    elif name == "repo_neighbours":
        # `format` (#400) is passed only when sent, like `cursor`.
        fmt = {"format": args["format"]} if args.get("format") is not None else {}
        result = _neighbours(
            index,
            str(args.get("node_id") or ""),
            hops=args.get("hops", 1),
            limit=args.get("limit", MCP_NEIGHBOUR_LIMIT),
            min_confidence=args.get("min_confidence", 0.0),
            **paging,
            **fmt,
            **({"reserve_tokens": reserve_tokens} if reserve_tokens else {}),
        )
    elif name == "repo_find_symbol":
        # Likewise `path` and `line` (#400).
        position = {k: args[k] for k in ("path", "line") if args.get(k) is not None}
        result = _find(
            index,
            str(args.get("name") or ""),
            kind=str(args.get("kind") or ""),
            path_prefix=str(args.get("path_prefix") or ""),
            limit=args.get("limit", MCP_FIND_LIMIT),
            **position,
        )
    elif name == "repo_read":
        result = tool_repo_read(
            index,
            str(args.get("path") or ""),
            start_line=args.get("start_line", 1),
            end_line=args.get("end_line"),
            context=args.get("context", MCP_READ_CONTEXT),
            reserve_chars=reserve_tokens * 4,
        )
    elif name == "repo_path_between":
        result = tool_repo_path_between(
            index,
            str(args.get("from_id") or ""),
            str(args.get("to_id") or ""),
            max_hops=args.get("max_hops", MCP_PATH_HOPS),
            edge_types=args.get("edge_types"),
            max_paths=args.get("max_paths", MCP_PATH_PATHS),
        )
    elif name == "repo_blast_radius":
        result = tool_repo_blast_radius(
            index,
            str(args.get("node_id") or ""),
            max_hops=args.get("max_hops", MCP_IMPACT_HOPS),
            include_cochange=args.get("include_cochange", True),
            limit=args.get("limit", MCP_IMPACT_LIMIT),
        )
    else:
        return ToolError(f"unknown tool: {name!r}. Available: {', '.join(TOOL_DESCRIPTIONS)}.")

    if key is not None and cache is not None and not isinstance(result, ToolError):
        cache.put(key, result)
    return result
