"""Stdio MCP server lifecycle, command line interface, and protocol adapters."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import ipaddress
import os
import re
import sys
import time
from functools import partial
from pathlib import Path
from typing import Any, Protocol, cast

from .. import __version__
from ..audit import timer as audit_timer
from ..cache import DEFAULT_MAX_SIZE, DEFAULT_TTL, ResultCache
from ..events import diagnostic
from ..indexcheck import DAMAGE_ERRORS
from .common import INDEX_DIRNAME, _has_index, damaged_index, prepend_note, publishing
from .tools import (
    SERVER_INSTRUCTIONS,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    ToolError,
    _staleness_note,
    dispatch,
    open_index,
    open_index_or_task,
    tool_annotations,
    tool_build_status,
    tool_cache_stats,
    tool_repo_blast_radius,
    tool_repo_find_symbol,
    tool_repo_map,
    tool_repo_neighbours,
    tool_repo_path_between,
    tool_repo_read,
    tool_repo_search,
)

MISSING_SDK = 'the MCP server needs the optional `mcp` extra: pip install "repo2graph[mcp]"'
SDK_SPEC = "mcp>=2.3.0,<3.0"


class _ASGIResponse(Protocol):
    """Structural stand-in for `starlette.responses.Response`, typing-only.

    starlette is only ever loaded with `importlib`: there must be no static
    dependency on an HTTP framework (tests/test_http_surface_removed.py).
    """


def _sdk_version(module: Any) -> str:
    """Best-effort version of the installed SDK."""
    version = getattr(module, "__version__", None)
    if version:
        return str(version)
    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _dist_version

        return str(_dist_version("mcp"))
    except (PackageNotFoundError, OSError, ValueError):
        return "unknown"


def _sdk_major(version: str) -> int | None:
    """Extract leading integer of a version string."""
    match = re.match(r"\s*(\d+)", version or "")
    return int(match.group(1)) if match else None


def _unusable_sdk(version: str, detail: str) -> str:
    return (
        f"the installed mcp SDK ({version}) is not supported by "
        f"repo2graph-mcp: {detail}. Install a compatible SDK instead: "
        f'pip install "{SDK_SPEC}" '
        '(or `pip install "repo2graph[mcp]"` in a clean environment).'
    )


def _require_sdk() -> Any:
    """Validate that a compatible MCP SDK is installed and return the module."""
    try:
        import mcp
    except ImportError:
        raise SystemExit(MISSING_SDK) from None
    try:
        from mcp.server import Server as _Server  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            _unusable_sdk(_sdk_version(mcp), f"`from mcp.server import Server` failed ({exc})")
        ) from None
    installed = _sdk_version(mcp)
    major = _sdk_major(installed)
    if major is not None and major < 2:
        raise SystemExit(
            _unusable_sdk(
                installed,
                f"mcp {installed} is a 1.x release, and 1.x hangs on the first "
                f"tool call under repo2graph-mcp (#407) -- repo2graph-mcp requires {SDK_SPEC}",
            )
        )
    from ..events import emit

    emit(
        "mcp_sdk_version",
        level="info",
        installed=installed,
        required=SDK_SPEC,
    )
    return mcp


def get_tools(types_module: Any = None, auto_build: bool = False) -> list[Any]:
    """Construct Tool instances with descriptions, schemas, and annotations."""
    if types_module is None:
        try:
            import mcp.types as _types_module
        except ImportError:
            return []
        types_module = _types_module
    tool_cls = getattr(types_module, "Tool", None)
    if tool_cls is None:
        return []
    tool_ann_cls = getattr(types_module, "ToolAnnotations", None)
    tools = []
    for name, description in TOOL_DESCRIPTIONS.items():
        kwargs = {
            "name": name,
            "description": description,
            "inputSchema": TOOL_SCHEMAS[name],
        }
        tool_fields = getattr(tool_cls, "model_fields", None)
        if tool_fields is None:
            tool_fields = getattr(tool_cls, "__annotations__", {})
        if "annotations" in tool_fields or hasattr(tool_cls, "annotations"):
            ann = tool_annotations(name, auto_build)
            if tool_ann_cls is not None:
                try:
                    kwargs["annotations"] = tool_ann_cls(**ann)
                except (TypeError, ValueError):
                    kwargs["annotations"] = ann
            else:
                kwargs["annotations"] = ann
        tools.append(tool_cls(**kwargs))
    return tools


class ServerWrapper:
    """Lightweight tool registry wrapper for MCP."""

    def __init__(self, name: str, version: str | None = None):
        self.name = name
        self.version = version
        self.tools: dict[str, dict[str, Any]] = {}

    def add_tool(self, name: str, handler: Any, schema: Any = None) -> None:
        self.tools[name] = {"handler": handler, "schema": schema}


server = ServerWrapper("repo2graph", version=__version__)
server.add_tool("repo_map", tool_repo_map, TOOL_SCHEMAS["repo_map"])
server.add_tool("repo_search", tool_repo_search, TOOL_SCHEMAS["repo_search"])
server.add_tool("repo_neighbours", tool_repo_neighbours, TOOL_SCHEMAS["repo_neighbours"])
server.add_tool("repo_find_symbol", tool_repo_find_symbol, TOOL_SCHEMAS["repo_find_symbol"])
server.add_tool("repo_read", tool_repo_read, TOOL_SCHEMAS["repo_read"])
server.add_tool("repo_path_between", tool_repo_path_between, TOOL_SCHEMAS["repo_path_between"])
server.add_tool("repo_blast_radius", tool_repo_blast_radius, TOOL_SCHEMAS["repo_blast_radius"])
server.add_tool("repo_cache_stats", tool_cache_stats, TOOL_SCHEMAS["repo_cache_stats"])
server.add_tool("repo_build_status", tool_build_status, TOOL_SCHEMAS["repo_build_status"])


class ToolCallFailed(Exception):
    """Carries a ToolError message to the transport layer."""


def run_tool(
    index_dir: str | Path,
    repo: str | Path | None,
    name: str,
    arguments: dict[str, Any] | None,
    cache: Any = None,
    tasks: Any = None,
    audit: Any = None,
    *,
    allow_foreign_index: bool = False,
) -> str:
    """Execute a single stdio tool call: ensure index exists, then dispatch.

    Args:
        index_dir: Directory holding the index to answer from.
        repo: Repository to auto-build from, or None to require an existing index.
        name: Tool name the caller asked for.
        arguments: The caller's arguments, sanitized downstream before logging.
        cache: Optional result cache.
        tasks: Optional background build registry.
        audit: Optional `AuditLogger`; one record is written per call when given.
        allow_foreign_index: Whether to permit opening an index built elsewhere.

    Returns:
        The tool's rendered text, or a `ToolError` when the call failed.
    """
    name = name or ""
    args = arguments or {}
    with audit_timer() as elapsed:
        try:
            text = _dispatch_tool(
                index_dir, repo, name, args, cache, tasks, allow_foreign_index=allow_foreign_index
            )
        except (SystemExit, ValueError) as exc:
            # open_index() exits on a missing index and raises ValueError on a
            # foreign one; per request, that fails the call, not the server.
            text = ToolError(str(exc) or "the index is no longer available")
            _audit(audit, name, args, elapsed, text=text, error=exc)
            return text
        except Exception as exc:
            # A record of the wrong shape shows up only when a tool reads it.
            problem = damaged_index(Path(index_dir)) if isinstance(exc, DAMAGE_ERRORS) else None
            _audit(audit, name, args, elapsed, error=exc)  # the record survives a failing tool
            if problem:
                return ToolError(problem)
            raise
    # A refused call (bad path, unknown node) is an error to the audit log too.
    _audit(
        audit, name, args, elapsed, text=text, error=text if isinstance(text, ToolError) else None
    )
    return text


def _dispatch_tool(
    index_dir: str | Path,
    repo: str | Path | None,
    name: str,
    args: dict[str, Any],
    cache: Any,
    tasks: Any,
    *,
    allow_foreign_index: bool = False,
) -> str:
    if name in _INDEX_FREE_TOOLS or name not in TOOL_DESCRIPTIONS:
        return dispatch(None, name, args, cache=cache, tasks=tasks)
    index, pending = open_index_or_task(
        index_dir, repo, cache, tasks, allow_foreign_index=allow_foreign_index
    )
    if pending is not None:
        return pending
    reserve = stale = 0
    stale_note: str | None = None  # checked once: it re-scans the working tree
    if index is not None and name in _TOKEN_BUDGETED_TOOLS:
        # The notes added below come out of the tool's own budget: hold back
        # what is known to be coming, the incomplete note and a stale note (or
        # the refreshing note that replaces it, whichever is longer).
        # MOVED_NOTE (a refresh racing this call) is not reserved: that rare
        # reply is re-run below with room for it, so common replies lose nothing.
        # Freshness is a snapshot either way: checked here, before the tool runs,
        # an edit made during the call is caught by the next call, as an edit made
        # after the old post-call check was. Checking twice would double a scan of
        # the working tree on every search.
        stale_note = _staleness_note(index)
        stale = max(_ceil_tokens(stale_note), _ceil_tokens(REFRESHING_NOTE)) if stale_note else 0
        reserve = _ceil_tokens(_incomplete_note(index)) + stale
    text = dispatch(index, name, args, cache=cache, tasks=tasks, reserve_tokens=reserve)
    # repo_map already leads with this note; every tool citing lines or edges
    # is as wrong on a stale index, so it carries the same warning, a failure
    # included: a symbol the old index cannot find may be one the tree just gained.
    if index is None or name not in _STALENESS_NOTED_TOOLS or not isinstance(text, str):
        return text
    there = _has_index(Path(index_dir))
    # A publish renames the old directory away before the new one takes its name.
    if not there and not publishing(Path(index_dir)) and not _has_index(Path(index_dir)):
        note = GONE_NOTE  # answered from memory; a stale-check against nothing says nothing
    elif not there or _generation_moved(index, index_dir):
        note = MOVED_NOTE  # the answer came from an index a refresh has since replaced
        moved_room = _ceil_tokens(MOVED_NOTE) - stale
        if name in _TOKEN_BUDGETED_TOOLS and moved_room > 0 and not isinstance(text, ToolError):
            text = dispatch(
                index, name, args, cache=cache, tasks=tasks, reserve_tokens=reserve + moved_room
            )
    else:
        note = _staleness_note(index) if stale_note is None else stale_note
        if note and repo is not None:
            from ..tasks import refresh_in_background

            try:
                refreshing = refresh_in_background(Path(repo), Path(index_dir))
            except Exception:  # noqa: BLE001 - startup failure must not drop a completed reply
                refreshing = False
            if refreshing:
                note = REFRESHING_NOTE
    if isinstance(text, ToolError):
        # A symbol a stale or replaced index cannot find may be one the tree just gained.
        return ToolError(note + text) if note else text
    if name == "repo_map":
        # It leads with the stale note it was built with, possibly from the cache:
        # swap in the current one (or none), never stack them.
        head, sep, rest = text.partition("._\n\n")
        text = note + (rest if sep and head.startswith("_note: index may be stale") else text)
        note = ""
    note = _incomplete_note(index) + note
    return prepend_note(note, text) if note else text


def _ceil_tokens(note: str) -> int:
    """A note's token cost, rounded up: a prefix rounded down can push the sum over budget."""
    return (len(note) + 3) // 4


def _incomplete_note(index: Any) -> str:
    """The warning for an index whose build left part of the repo out, or ""."""
    from ..status import build_gaps

    try:
        manifest = index.manifest
    except (OSError, ValueError, AttributeError):
        return ""
    if not isinstance(manifest, dict):
        return ""
    counts = manifest.get("counts")
    gaps = build_gaps(manifest, counts if isinstance(counts, dict) else {})
    bits = []
    if gaps["incomplete"]:
        limits = ", ".join(sorted(gaps["limits_hit"])) or "unrecorded"
        bits.append(f"the build hit a limit ({limits}), so files, nodes or edges are missing")
    bare = gaps["files_parse_timeout"] + gaps["files_parse_crash"]
    if bare:
        bits.append(f"{bare} file(s) have no symbols because their parse timed out or crashed")
    if not bits:
        return ""
    return (
        f"_note: this index is incomplete: {'; '.join(bits)}. An empty or short answer may "
        "be a gap, not absence; see `repo2graph index-status`._\n\n"
    )


def _generation_moved(index: Any, index_dir: str | Path) -> bool:
    """Whether a refresh published a new index while `index` answered."""
    from ..export import path as artifact_path
    from ..status import _read_json

    on_disk = _read_json(artifact_path(Path(index_dir), "manifest.json")).get("build_id")
    # What it was opened on, not `index.manifest`: an instance opened while the
    # manifest was mid-publish reads it lazily, i.e. the new generation's, and
    # then a reply from the old data looked current.
    held = getattr(index, "opened_build_id", None)
    return bool(on_disk) and on_disk != held


# Need no index: answering them must not start a build.
_INDEX_FREE_TOOLS = frozenset({"repo_build_status", "repo_cache_stats"})

GONE_NOTE = (
    "_note: the index directory is gone from disk; this answer comes from the copy "
    "this server loaded earlier. Rebuild with `repo2graph build` and restart the server._\n\n"
)

MOVED_NOTE = (
    "_note: the index was refreshed while this call ran, so these line numbers come from "
    "the previous build; repeat the call for current citations._\n\n"
)


REFRESHING_NOTE = (
    "_note: files changed since this index was built; it is being refreshed now, so line "
    "numbers here may be a little off._\n\n"
)

#: Tools that fit their reply to a token budget, and so must pay for its notes.
_TOKEN_BUDGETED_TOOLS = frozenset({"repo_search", "repo_neighbours", "repo_read"})

_STALENESS_NOTED_TOOLS = frozenset(
    {
        "repo_map",
        "repo_search",
        "repo_neighbours",
        "repo_find_symbol",
        "repo_read",
        "repo_path_between",
        "repo_blast_radius",
    }
)


def run_resource_read(
    index_dir: str | Path,
    uri: str,
    audit: Any = None,
    *,
    cache: ResultCache | None = None,
    allow_foreign_index: bool = False,
) -> tuple[str, str]:
    """Read one MCP resource from an existing index, audited like a tool call (#388).

    Raises:
        ValueError: An unknown URI, or no index to read it from yet.
    """
    from .tools import read_resource

    args = {"uri": uri}
    with audit_timer() as elapsed:
        try:
            try:
                index = open_index(index_dir, cache=cache, allow_foreign_index=allow_foreign_index)
            except SystemExit as exc:
                raise ValueError(
                    f"no index to read yet ({exc}); a tool call builds one when the server "
                    "was given a repository"
                ) from None
            text, mime = read_resource(index, uri)
        except ValueError as exc:
            _audit(audit, "resources/read", args, elapsed, error=exc)
            raise
        except DAMAGE_ERRORS as exc:
            _audit(audit, "resources/read", args, elapsed, error=exc)
            if problem := damaged_index(Path(index_dir)):
                raise ValueError(problem) from exc
            raise
    _audit(audit, "resources/read", args, elapsed, text=text)
    return text, mime


def _audit(
    audit: Any,
    name: str,
    args: dict[str, Any],
    elapsed: Any,
    text: Any = None,
    error: Any = None,
) -> None:
    """Write one audit record, never letting the logger break the tool call."""
    if audit is None:
        return
    try:
        audit.record(
            name,
            args,
            outcome="error" if error is not None else "success",
            duration_ms=elapsed.ms,
            result_tokens=len(text) // 4 if isinstance(text, str) else 0,
            error=f"{type(error).__name__}: {error}" if error is not None else None,
        )
    except Exception:  # noqa: BLE001 - resilience boundary: audit sink failure must not abort tool execution
        from ..events import reraise_if_debug

        reraise_if_debug()
        # An unwritable sink must not turn a working tool call into a failure.


def build_mcp_server(
    out: str | Path,
    repo: str | Path | None = None,
    cache: ResultCache | None = None,
    tasks: Any = None,
    audit: Any = None,
    *,
    allow_foreign_index: bool = False,
) -> Any:
    """Build and configure the MCP Server instance."""
    mcp = _require_sdk()
    index_dir = Path(out)
    if repo is None:
        try:
            open_index(index_dir, allow_foreign_index=allow_foreign_index)
        except ValueError as exc:
            raise SystemExit(f"error: {exc}") from None

    import anyio
    from mcp.server import Server
    from mcp.types import TextContent

    server_cls: Any = Server
    one_call = anyio.CapacityLimiter(1)

    async def _list_tools_2x(ctx: Any, params: Any) -> Any:
        # A call writes when there is no index yet, or when the index is one this
        # server may refresh in the background (it built it); a user's index never.
        from ..tasks import _is_auto_built

        building = repo is not None and (not _has_index(index_dir) or _is_auto_built(index_dir))
        return mcp.types.ListToolsResult(tools=get_tools(mcp.types, auto_build=building))

    async def _call_tool_2x(ctx: Any, params: Any) -> Any:
        # Off the event loop, so a long build does not stall health probes; one at a time.
        text = await anyio.to_thread.run_sync(
            partial(
                run_tool,
                index_dir,
                repo,
                params.name,
                params.arguments,
                cache=cache,
                tasks=tasks,
                audit=audit,
                allow_foreign_index=allow_foreign_index,
            ),
            limiter=one_call,
        )
        content = [TextContent(type="text", text=text)]
        is_error = isinstance(text, ToolError)
        next_cursor = getattr(text, "next_cursor", None)
        if next_cursor:
            # The cursor is also the text's last line, so a client that drops
            # `_meta` loses nothing; an SDK without `_meta` just goes without it.
            try:
                return mcp.types.CallToolResult(
                    content=content, isError=is_error, _meta={"nextCursor": next_cursor}
                )
            except TypeError:
                pass
        return mcp.types.CallToolResult(content=content, isError=is_error)

    from .tools import get_prompt, list_prompts, list_resources

    async def _list_resources(ctx: Any, params: Any) -> Any:
        return mcp.types.ListResourcesResult(
            resources=[mcp.types.Resource(**r) for r in list_resources(index_dir)]
        )

    async def _read_resource(ctx: Any, params: Any) -> Any:
        uri = str(params.uri)
        try:
            text, mime = await anyio.to_thread.run_sync(
                partial(
                    run_resource_read,
                    index_dir,
                    uri,
                    audit=audit,
                    cache=cache,
                    allow_foreign_index=allow_foreign_index,
                ),
                limiter=one_call,
            )
        except ValueError as exc:
            raise _invalid_params(mcp, exc) from None
        return mcp.types.ReadResourceResult(
            contents=[mcp.types.TextResourceContents(uri=uri, mime_type=mime, text=text)]
        )

    async def _list_prompts(ctx: Any, params: Any) -> Any:
        return mcp.types.ListPromptsResult(
            prompts=[
                mcp.types.Prompt(
                    name=p["name"],
                    description=p["description"],
                    arguments=[mcp.types.PromptArgument(**a) for a in p["arguments"]],
                )
                for p in list_prompts()
            ]
        )

    async def _get_prompt(ctx: Any, params: Any) -> Any:
        try:
            description, message = get_prompt(params.name, params.arguments)
        except ValueError as exc:
            raise _invalid_params(mcp, exc) from None
        return mcp.types.GetPromptResult(
            description=description,
            messages=[
                mcp.types.PromptMessage(role="user", content=TextContent(type="text", text=message))
            ],
        )

    tool_handlers = {"on_list_tools": _list_tools_2x, "on_call_tool": _call_tool_2x}
    extra_handlers = {
        "on_list_resources": _list_resources,
        "on_read_resource": _read_resource,
        "on_list_prompts": _list_prompts,
        "on_get_prompt": _get_prompt,
    }
    # Newest registration first: with `instructions`, then without; with the
    # resource and prompt hooks, then tools only; a bare server last.
    mcp_server: Any = None
    attempts: list[dict[str, Any]] = []
    for handlers in ({**tool_handlers, **extra_handlers}, tool_handlers):
        attempts.append({**handlers, "instructions": SERVER_INSTRUCTIONS})
        attempts.append(dict(handlers))
    for kwargs in attempts:
        try:
            mcp_server = server_cls(server.name, version=server.version, **kwargs)
            break
        except TypeError:
            continue
    else:
        mcp_server = server_cls(server.name, version=server.version)
    return mcp_server


def _invalid_params(mcp: Any, exc: Exception) -> Exception:
    """A caller's bad URI or prompt as JSON-RPC -32602 with its message, not a bare -32603."""
    error_cls = getattr(mcp, "MCPError", None) or getattr(mcp, "McpError", None)
    if error_cls is None:  # pragma: no cover - every supported SDK has one
        return exc
    try:
        return cast(Exception, error_cls(code=-32602, message=str(exc)))
    except TypeError:  # pragma: no cover - an SDK taking ErrorData instead
        return exc


def _binds_beyond_loopback(host: str) -> bool:
    """Whether `--host` exposes the index past this machine.

    "" and `*` mean every interface; a name other than localhost is treated as
    exposed, the safe direction for a check whose only effect is to demand a token.
    """
    if host in ("", "*"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.lower() != "localhost"
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return not ip.is_loopback


def require_sse_auth(host: str, auth_token: str | None) -> None:
    """Refuse to serve the index to a network without a bearer token.

    Loopback stays open with no token: the documented container-local and
    port-forward case, where the socket is as private as stdin.
    """
    if auth_token or not _binds_beyond_loopback(host):
        return
    raise SystemExit(
        f"error: --transport sse with --host {host or '(all interfaces)'} would serve the "
        "index, including cited file content, to anyone who can reach the port, with no "
        "authentication.\n"
        "Pass --auth-token (or set REPO2GRAPH_MCP_AUTH_TOKEN), or bind --host 127.0.0.1 "
        "and reach it through a port-forward."
    )


# Wrong tokens one address may send before further ones get a 429, and for how long.
AUTH_MAX_FAILURES = 5
AUTH_LOCKOUT_S = 60.0
AUTH_MAX_CLIENTS = 1024  # addresses remembered


def create_sse_app(
    mcp_server: Any, auth_token: str | None = None, bind_host: str | None = None
) -> Any:
    """Create a Starlette ASGI application serving MCP over Server-Sent Events (SSE).

    Without an `auth_token`, a loopback `bind_host` limits requests to local
    hostnames, and any other (or unknown) one warns.
    """
    import importlib

    sse_mod = importlib.import_module("mcp.server.sse")
    starlette_apps = importlib.import_module("starlette.applications")
    starlette_resp = importlib.import_module("starlette.responses")
    starlette_routing = importlib.import_module("starlette.routing")

    SseServerTransport = sse_mod.SseServerTransport
    Starlette = starlette_apps.Starlette
    PlainTextResponse = starlette_resp.PlainTextResponse
    Response = starlette_resp.Response
    Mount = starlette_routing.Mount
    Route = starlette_routing.Route

    security = None
    if bind_host is not None and not auth_token and not _binds_beyond_loopback(bind_host):
        # A web page can point its own hostname at 127.0.0.1 (DNS rebinding); its
        # requests still carry that name. With a token it could not get in anyway.
        names = ["127.0.0.1", "localhost", "[::1]", bind_host]
        if ":" in bind_host:
            names += [f"[{bind_host}]", f"[{ipaddress.ip_address(bind_host).compressed}]"]
        security = importlib.import_module(
            "mcp.server.transport_security"
        ).TransportSecuritySettings(
            allowed_hosts=[h for n in names for h in (n, f"{n}:*")],
            allowed_origins=[o for n in names for o in (f"http://{n}", f"http://{n}:*")],
        )
    sse = SseServerTransport("/messages", security_settings=security)

    async def handle_sse(request: Any) -> _ASGIResponse:
        async with sse.connect_sse(request.scope, request.receive, request._send) as streams:
            await mcp_server.run(streams[0], streams[1], mcp_server.create_initialization_options())
        return cast(_ASGIResponse, Response())

    routes = [
        Route("/sse", endpoint=handle_sse, methods=["GET"]),
        Mount("/messages", app=sse.handle_post_message),
        Route("/healthz", endpoint=lambda r: PlainTextResponse("OK"), methods=["GET"]),
        Route("/readyz", endpoint=lambda r: PlainTextResponse("OK"), methods=["GET"]),
    ]
    app = Starlette(routes=routes)
    if not auth_token and (bind_host is None or _binds_beyond_loopback(bind_host)):
        # Exported, so reachable without `serve()`'s `require_sse_auth` refusal.
        diagnostic(
            "warning: the SSE app was built with no auth token; every caller that can reach "
            "its port may read the index, including cited file content. Bind it to loopback "
            "only, or pass auth_token."
        )
    if auth_token:

        class AuthMiddleware:
            def __init__(self, inner: Any, token: str) -> None:
                self.inner = inner
                self.token = token
                # client address -> (wrong tokens, when the last one came)
                self.failures: dict[str, tuple[int, float]] = {}

            async def __call__(self, scope: Any, receive: Any, send: Any) -> Any:
                if scope["type"] != "http":
                    return await self.inner(scope, receive, send)
                path = scope.get("path", "")
                if path in ("/healthz", "/readyz"):
                    return await self.inner(scope, receive, send)
                headers = dict(scope.get("headers", []))
                raw = headers.get(b"authorization", b"")
                # Bytes, never str: `compare_digest` raises TypeError on a
                # non-ASCII str, which crashed outside any error middleware.
                # `compare_digest`, not `==`, so timing cannot leak the token.
                # The scheme is case-insensitive (RFC 7235); the token is not.
                scheme, _, token = raw.partition(b" ")
                presented = token.strip() if scheme.lower() == b"bearer" else b""
                # Compared before any throttling: an address can be a whole NAT or
                # ingress, so one guesser must not lock the others out. Success
                # leaves the count alone, or it would refill a guesser's attempts.
                if hmac.compare_digest(presented, self.token.encode("utf-8")):
                    return await self.inner(scope, receive, send)
                # Only a token that was sent counts: clients probe without one first.
                client = str((scope.get("client") or ("unknown",))[0])
                count, last = self.failures.get(client, (0, 0.0))
                waited = time.monotonic() - last
                if waited >= AUTH_LOCKOUT_S:
                    count = 0
                if presented and count >= AUTH_MAX_FAILURES:
                    resp = Response(
                        "Too Many Requests",
                        status_code=429,
                        headers={"Retry-After": str(int(AUTH_LOCKOUT_S - waited) + 1)},
                    )
                    return await resp(scope, receive, send)
                if presented:
                    self.failures.pop(client, None)
                    while len(self.failures) >= AUTH_MAX_CLIENTS:
                        del self.failures[next(iter(self.failures))]
                    self.failures[client] = (count + 1, time.monotonic())
                    if count + 1 == AUTH_MAX_FAILURES:
                        diagnostic(
                            f"warning: {client} sent {AUTH_MAX_FAILURES} wrong auth tokens; "
                            f"throttling its wrong tokens for {AUTH_LOCKOUT_S:.0f} s"
                        )
                resp = Response(
                    "Unauthorized",
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                return await resp(scope, receive, send)

        return AuthMiddleware(app, token=auth_token)
    return app


def serve(
    out: str | Path,
    repo: str | Path | None = None,
    cache: ResultCache | None = None,
    tasks: Any = None,
    audit: Any = None,
    *,
    allow_foreign_index: bool = False,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8080,
    auth_token: str | None = None,
) -> None:
    """Run MCP server over stdio or SSE.

    Args:
        out: Index directory to answer from.
        repo: Repository to auto-build from, or None to require an existing index.
        cache: Optional result cache.
        tasks: Optional background build registry.
        audit: Optional `AuditLogger`; one record per tool call when given.
        allow_foreign_index: Whether to permit opening an index built elsewhere.
        transport: Transport protocol ('stdio' or 'sse').
        host: Host to bind to when transport='sse'.
        port: Port to bind to when transport='sse'.
        auth_token: Optional bearer token for SSE endpoints.
    """
    mcp_server = build_mcp_server(
        out,
        repo,
        cache=cache,
        tasks=tasks,
        audit=audit,
        allow_foreign_index=allow_foreign_index,
    )

    if transport == "stdio":
        from mcp.server.stdio import stdio_server

        async def _run() -> None:
            async with stdio_server() as (read_stream, write_stream):
                await mcp_server.run(
                    read_stream, write_stream, mcp_server.create_initialization_options()
                )

        asyncio.run(_run())
    elif transport == "sse":
        import importlib

        require_sse_auth(host, auth_token)
        uvicorn = importlib.import_module("uvicorn")

        app = create_sse_app(mcp_server, auth_token=auth_token, bind_host=host)
        uvicorn.run(app, host=host, port=port)
    else:
        raise ValueError(f"unsupported transport: {transport!r}")


def resolve_paths(repo: str | None = None, out: str | None = None) -> tuple[Path, Path | None]:
    """Determine (index_dir, repo_to_build_from) from CLI arguments."""
    if repo is not None:
        repo_path = Path(repo)
        if not repo_path.is_dir():
            raise SystemExit(
                f"error: repository directory does not exist or is not a directory: {repo_path}"
            )
        return (Path(out) if out else repo_path / INDEX_DIRNAME), repo_path
    out_path = Path(out) if out else Path(INDEX_DIRNAME)
    if out_path.name == INDEX_DIRNAME and out_path.parent.is_dir():
        inferred = out_path.parent
        if out is None:
            # Inferred from the working directory alone, which MCP clients often
            # set to a home folder or drive root: check it is a project root.
            _assert_inferable_repo_root(inferred)
        return out_path, inferred
    return out_path, None


#: Files that mark a directory as the root of a project, as opposed to a home
#: folder or a drive that merely contains projects.
_PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "setup.py",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "composer.json",
    "Gemfile",
    "CMakeLists.txt",
    "mix.exs",
    ".hg",
    ".svn",
)


def _assert_inferable_repo_root(path: Path) -> None:
    """Refuse to infer a repository from a directory that is not a project root."""
    try:
        resolved = path.resolve()
    except OSError:  # pragma: no cover - unresolvable cwd cannot be served
        resolved = path

    hint = (
        "Pass the repository as an absolute path instead:\n"
        '       repo2graph-mcp /abs/path/to/repo   (or "args": ["/abs/path/to/repo"] '
        "in your MCP client config)"
    )
    if resolved.parent == resolved:
        raise SystemExit(
            f"error: refusing to index the filesystem root ({resolved}), inferred from "
            f"the working directory.\n       {hint}"
        )
    if resolved == Path.home().resolve():
        raise SystemExit(
            f"error: refusing to index your home directory ({resolved}), inferred from "
            f"the working directory.\n       {hint}"
        )
    if not any((resolved / marker).exists() for marker in _PROJECT_MARKERS):
        raise SystemExit(
            f"error: {resolved} does not look like a project root (no .git, pyproject.toml, "
            f"package.json, go.mod, Cargo.toml or similar), and was only inferred from the "
            f"working directory -- indexing it could walk an entire home folder or drive.\n"
            f"       {hint}"
        )


#: Longest `--staleness-ttl` accepted. A stale-index warning held for longer
#: than this stops being a warning about the tree as it is now.
MAX_STALENESS_TTL = 300.0


def _staleness_ttl(text: str) -> float:
    """argparse type for `--staleness-ttl`: finite seconds in [0, MAX_STALENESS_TTL]."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {text!r}") from None
    if not (0.0 <= value <= MAX_STALENESS_TTL):
        raise argparse.ArgumentTypeError(
            f"must be between 0 and {MAX_STALENESS_TTL:g} seconds, got {text!r}"
        )
    return value


def _bounded(kind: Any, low: float, high: float | None = None) -> Any:
    """argparse type: a `kind` number in [low, high]."""

    def parse(text: str) -> Any:
        try:
            value = kind(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
        if not (low <= value <= (high if high is not None else value)):
            limit = f"between {low:g} and {high:g}" if high is not None else f"at least {low:g}"
            raise argparse.ArgumentTypeError(f"must be {limit}, got {text!r}")
        return value

    return parse


def main(argv: list[str] | None = None) -> int:
    """Main CLI entrypoint for repo2graph-mcp."""
    p = argparse.ArgumentParser(
        prog="repo2graph-mcp",
        description="Serve a repo2graph index over MCP (stdio by default; --transport sse)",
    )
    p.add_argument(
        "repo",
        nargs="?",
        default=None,
        help="repository to serve; its index is built on the first "
        "tool call if one does not exist yet "
        "(default: the directory holding --out)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-o", "--out", default=None, help="index directory (default: <repo>/.r2g)")
    p.add_argument(
        "--no-auto-build",
        action="store_true",
        help="never build: exit unless the index already exists",
    )
    p.add_argument(
        "--allow-foreign-index",
        action="store_true",
        help="permit opening an index not built on this machine (e.g. from an artifact or PR)",
    )
    p.add_argument(
        "--async-build",
        action="store_true",
        help="build a missing index on a background thread and "
        "return a task_id immediately, instead of blocking the "
        "first tool call until it finishes. Poll it with "
        "repo_build_status (default: off, build synchronously)",
    )
    p.add_argument(
        "--cache-size",
        type=_bounded(int, 0),
        default=DEFAULT_MAX_SIZE,
        metavar="N",
        help=f"cached tool results before the least recently used "
        f"is evicted; 0 disables the cache "
        f"(default: {DEFAULT_MAX_SIZE})",
    )
    p.add_argument(
        "--cache-ttl",
        type=_bounded(float, 0),
        default=DEFAULT_TTL,
        metavar="SECONDS",
        help=f"seconds a cached result is served before it is "
        f"recomputed (default: {DEFAULT_TTL:g})",
    )
    p.add_argument(
        "--staleness-ttl",
        type=_staleness_ttl,
        default=0.0,
        metavar="SECONDS",
        help="reuse the working-tree staleness check behind each result's "
        "stale-index note for this long, instead of re-scanning the tree on "
        "every tool call; for clients such as editors that call on every "
        f"cursor move (default: 0, check every call; max {MAX_STALENESS_TTL:g})",
    )
    p.add_argument(
        "--secret-keyword",
        action="append",
        default=[],
        dest="extra_secret_keywords",
        help="additional keyword marking a file/path as secret, as `repo2graph build` "
        "takes it; applied to auto-builds and to every pack (repeatable)",
    )
    p.add_argument(
        "--secret-dir",
        action="append",
        default=[],
        dest="extra_secret_dirs",
        help="additional directory name to treat as secret (repeatable)",
    )
    log = p.add_argument_group("audit logging")
    log.add_argument(
        "--audit-log",
        default=None,
        metavar="PATH",
        help="append audit records to this file as well as stderr (default: stderr only)",
    )
    log.add_argument(
        "--audit-log-level",
        choices=("none", "errors", "all"),
        # `all` records every query's text, on stderr clients often keep: opt-in.
        default="errors",
        help="which tool calls produce an audit record (default: errors)",
    )
    log.add_argument(
        "--audit-log-fsync",
        action="store_true",
        help="sync each audit record to disk before returning",
    )
    net = p.add_argument_group("transport & network")
    net.add_argument(
        "--transport",
        choices=("stdio", "sse"),
        default="stdio",
        help="transport protocol: stdio (default) or sse (HTTP Server-Sent Events)",
    )
    net.add_argument(
        "--host",
        default="127.0.0.1",
        help="host to bind the SSE HTTP server to (default: 127.0.0.1)",
    )
    net.add_argument(
        "--port",
        type=_bounded(int, 1, 65535),
        default=8080,
        help="port to bind the SSE HTTP server to (default: 8080)",
    )
    net.add_argument(
        "--auth-token",
        default=None,
        help="bearer token required to access SSE endpoints (or set REPO2GRAPH_MCP_AUTH_TOKEN)",
    )
    args = p.parse_args(argv)
    index_dir, repo = resolve_paths(args.repo, args.out)
    from .common import SECRET_RULES, STALENESS_TTL

    SECRET_RULES["keywords"] = list(args.extra_secret_keywords)
    SECRET_RULES["dirs"] = list(args.extra_secret_dirs)
    STALENESS_TTL["seconds"] = args.staleness_ttl
    cache = ResultCache(max_size=args.cache_size, ttl=args.cache_ttl)
    build_from = None if args.no_auto_build else repo
    auth_token = args.auth_token or os.environ.get("REPO2GRAPH_MCP_AUTH_TOKEN")

    from ..audit import AuditConfig, AuditLogger

    audit = AuditLogger(
        AuditConfig(
            level=args.audit_log_level,
            path=args.audit_log,
            fsync=args.audit_log_fsync,
        )
    )

    tasks = None
    if args.async_build:
        from ..tasks import TaskManager

        tasks = TaskManager()

    try:
        serve_fn = getattr(sys.modules.get("repo2graph.mcp"), "serve", serve)
        serve_fn(
            index_dir,
            build_from,
            cache=cache,
            tasks=tasks,
            audit=audit,
            allow_foreign_index=args.allow_foreign_index,
            transport=args.transport,
            host=args.host,
            port=args.port,
            auth_token=auth_token,
        )
    finally:
        audit.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
