"""The `repo2graph` commands that write an index: `build`, `github`, and `rag`'s auto-build."""

import argparse
import json
import os
import shutil
import sys
import time
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import safeio
from .chunks import iter_chunks
from .cli_common import PARSE_TIMEOUT_S, _effective_exclude, _emit, _with_repo_config, parse_formats
from .events import diagnostic, shell_arg
from .export import atomic_write, dump_all, load_parse_cache_report, register_written
from .export import path as artifact_path
from .export import rel as artifact_rel
from .graph import Graph, build
from .parse import BuildConfig, ParseError
from .status import build_key, scan_clean
from .status import check as check_unchanged
from .status import record as record_build


def _scip_index(args: argparse.Namespace, from_config: bool, repo_path: Path) -> str | None:
    """`--scip` as typed, or the config key's path inside the repo (#380)."""
    from .scip import ScipError, index_path

    try:
        return index_path(getattr(args, "scip", None), repo_path, from_config)
    except ScipError as exc:
        raise SystemExit(f"error: {exc}") from None


def _require_history_for_authors(args: argparse.Namespace) -> None:
    if getattr(args, "git_authors", False) and not getattr(args, "git_history", 0):
        raise SystemExit(
            "error: --git-authors reads the commits --git-history walks; pass --git-history N too"
        )


def _validated_outdir(args: argparse.Namespace, repo_root: Path | None = None) -> Path:
    """`-o` hardened by `validate_outdir` before any work begins."""
    from .integrity import validate_outdir

    try:
        return validate_outdir(
            Path(args.out),
            repo_root=repo_root,
            allow_symlink=getattr(args, "allow_symlink_out", False),
            force=getattr(args, "force", False),
        )
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None


def _validate_auto_build_out(out: Path, repo_root: Path | None) -> None:
    """Harden an implicitly built index's `-o` the way `build` hardens its own.

    dump_all's directory swap deletes whatever was at `out`, so without this
    `repo2graph rag . -o .` deleted the working tree. No `force`: nobody typed
    an override for an implicit build.
    """
    from .integrity import validate_outdir

    try:
        validate_outdir(out, repo_root=repo_root)
    except ValueError as exc:
        raise SystemExit(
            f"error: {exc}\n"
            "       This directory would have been replaced by an automatically built "
            "index. Point -o at a dedicated index directory (e.g. -o .r2g), or run "
            "`repo2graph build` yourself if you really mean this path."
        ) from None


def auto_build(args: argparse.Namespace, repo: Path, out: Path) -> None:
    """Index `repo` into `out` because `rag <srcdir>` was asked about it."""
    from .config import build_options

    _validate_auto_build_out(out, repo)
    # rag's own secret flags win over the repo's config file, which fills
    # in the rest of what `repo2graph build` there would have used.
    bargs, applied = _with_repo_config(args, repo)
    config_kw, build_kw = build_options(applied.values)
    config_kw.update(
        include_secrets=getattr(bargs, "include_secrets", False),
        secret_policy=getattr(bargs, "secret_policy", "redact-match"),
        extra_secret_keywords=getattr(bargs, "extra_secret_keywords", None) or [],
        extra_secret_dirs=getattr(bargs, "extra_secret_dirs", None) or [],
    )
    cfg = BuildConfig(output_dir=str(out), **config_kw)
    with _build_lock(out, args):
        g = build(repo, config=cfg, **build_kw)
        # Marked like the MCP/setup auto-build: the next stale `rag` may rebuild it. Not
        # with `--secret-dir`/`--secret-keyword`: a refresh reads only the config file, so it
        # would index the paths those flags kept out.
        cli_only = bool(
            getattr(args, "extra_secret_dirs", None) or getattr(args, "extra_secret_keywords", None)
        )
        dump_all(g, iter_chunks(g), out, {"jsonl", "overview"}, auto_built=not cli_only)
        # Nobody chose to commit it either: ignore all of it, as the MCP auto-build does.
        from .export import LOCAL_GITIGNORES, atomic_write
        from .tasks import AUTO_BUILD_GITIGNORE

        ignore = out / ".gitignore"
        if not os.path.lexists(ignore) or safeio.read_text(ignore) in (LOCAL_GITIGNORES):
            with atomic_write(ignore, "w", encoding="utf8", newline="\n") as fh:
                fh.write(AUTO_BUILD_GITIGNORE)


def _build_config(args: argparse.Namespace, **extra: Any) -> BuildConfig:
    """The `BuildConfig` that `build` and `github` share, warning on `--include-secrets`."""
    include_secrets = getattr(args, "include_secrets", False)
    if include_secrets:
        from .events import emit

        emit("secrets_inclusion_enabled", level="warning")
        if sys.stderr.isatty():
            diagnostic(
                "warning: --include-secrets is enabled; sensitive credentials may be indexed into artifacts"
            )
    return BuildConfig(
        max_file_bytes=int(args.max_file_mb * 1_000_000),
        extra_exclude_dirs=args.extra_exclude_dirs or [],
        include_vendor=args.include_vendor,
        chunk_large_files=args.chunk_large_files,
        reference_edges=getattr(args, "reference_edges", False),
        framework_edges=getattr(args, "framework_edges", False),
        max_nodes=getattr(args, "max_nodes", 0),
        max_edges=getattr(args, "max_edges", 0),
        max_chunks=getattr(args, "max_chunks", 0),
        max_bytes=getattr(args, "max_bytes", 0),
        max_memory_mb=getattr(args, "max_memory_mb", 0.0),
        max_build_seconds=getattr(args, "max_build_seconds", 0.0),
        limit_policy=getattr(args, "limit_policy", None),
        include_secrets=include_secrets,
        secret_policy=getattr(args, "secret_policy", "redact-match"),
        extra_secret_keywords=getattr(args, "extra_secret_keywords", None) or [],
        extra_secret_dirs=getattr(args, "extra_secret_dirs", None) or [],
        parse_policy=getattr(args, "parse_policy", "best-effort"),
        parse_timeout=getattr(args, "parse_timeout", PARSE_TIMEOUT_S),
        **extra,
    )


def _limit_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    """The resource-limit keywords `graph.build` and `fetch.index_github` both take."""
    return {
        "cochange_min": getattr(args, "cochange_min", 3),
        "max_bytes": getattr(args, "max_bytes", 0),
        "max_edges": getattr(args, "max_edges", 0),
        "limit_policy": getattr(args, "limit_policy", None),
        "max_memory_mb": getattr(args, "max_memory_mb", 0.0),
        "max_build_seconds": getattr(args, "max_build_seconds", 0.0),
    }


@contextmanager
def _build_lock(outdir: Path, args: argparse.Namespace) -> Iterator[None]:
    """Hold the output directory's build lock; a lock timeout or parse failure exits."""
    from .lock import BuildLock, LockTimeoutError

    try:
        with BuildLock(outdir, timeout=getattr(args, "lock_timeout", 60.0)):
            yield
    except (LockTimeoutError, ParseError) as exc:
        raise SystemExit(f"error: {exc}") from None


def cmd_build(args: argparse.Namespace) -> int:
    if getattr(args, "neo4j_uri", None) and "cypher" not in parse_formats(args.formats):
        raise SystemExit("error: --neo4j-uri pushes graph.cypher; add cypher to --formats")
    repo_path = Path(args.repo)
    if not repo_path.is_dir():
        raise SystemExit(
            f"error: repository directory does not exist or is not a directory: {repo_path}"
        )
    args, applied = _with_repo_config(args, repo_path)
    # After the config merge: both flags are also `[tool.repo2graph]` keys.
    _require_history_for_authors(args)
    scip_index = _scip_index(args, "scip" in applied.values, repo_path)
    formats = parse_formats(args.formats)
    # Before the lock: `--exclude-group help` exits without touching -o.
    exclude_globs = _effective_exclude(args)
    outdir = _validated_outdir(args, repo_root=repo_path)
    first_build = _check_previous_index(args, repo_path, outdir)
    _refuse_dropping_jsonl(args, outdir, formats)
    config = _build_config(args, output_dir=str(outdir), scip_index=scip_index)
    # Before the build, so an edit made while it runs is a change the watch sees.
    baseline = (
        _watch_snapshot(args, repo_path, outdir, config) if getattr(args, "watch", False) else None
    )
    started = time.monotonic()
    key = build_key(args, config, repo_path, outdir, exclude_globs)
    if getattr(args, "incremental", False):
        with _build_lock(outdir, args):
            report = check_unchanged(outdir, key, repo_path, args.include, exclude_globs, config)
        if report is not None:
            report["performance"].update(
                build_seconds=round(time.monotonic() - started, 3),
                write_seconds=0.0,
                peak_rss_mb=_peak_rss_mb(),
            )
            return _finish_build(args, report, repo_path, outdir, config, baseline=baseline)
    cache = None
    cache_invalidated = None
    if getattr(args, "incremental", False):
        cache, cache_invalidated = load_parse_cache_report(outdir, config)
        if cache_invalidated:
            diagnostic(
                f"note: --incremental is doing a full build; the parse cache was "
                f"discarded: {cache_invalidated}"
            )

    # CHANGELOG.md diffs against the previous build, so snapshot it before
    # dump_all overwrites it -- and only when a changelog will be written, since
    # previous_state holds a second copy of the graph in memory (#205).
    from concurrent.futures import ThreadPoolExecutor

    from .graphdiff import previous_state, resolve_shas, write_changelog

    write_human_changelog = "overview" in formats
    prev_state = None
    short_sha = prev_short_sha = None
    if write_human_changelog:
        # In the background: where a scanner checks new files, opening them is slow.
        pool = ThreadPoolExecutor(1)
        prev_state = pool.submit(previous_state, outdir)
        pool.shutdown(wait=False)
        short_sha, prev_short_sha = resolve_shas(repo_path, outdir)

    started = time.monotonic()  # the build alone, as before
    chunk_chars = [0]
    chunk_list: list[dict[str, Any]] = []
    with _build_lock(outdir, args):
        # Again under the lock: a build of another tree may have finished into
        # `outdir` since the check above, and would be silently replaced.
        _refuse_foreign_index(args, repo_path, outdir)
        _refuse_dropping_jsonl(args, outdir, formats)
        g = build(
            repo_path,
            include=args.include,
            exclude=exclude_globs,
            git_history=args.git_history,
            git_authors=args.git_authors,
            max_files=args.max_files,
            jobs=args.jobs,
            cache=cache,
            max_call_candidates=args.max_call_candidates,
            config=config,
            clean=(scan_clean(outdir, key) if cache else None) or (),
            **_limit_kwargs(args),
        )
        if cache_invalidated:
            g.stats["parse_cache_invalidated"] = cache_invalidated  # type: ignore[assignment]
        built = time.monotonic()
        chunks = (
            iter(())  # an empty chunk set, not none: query, rag and doctor read a graph-only index
            if args.no_chunks
            else _counting_text(
                iter_chunks(g, max_chunks=getattr(args, "max_chunks", 0)), chunk_chars, chunk_list
            )
        )
        prev = prev_state.result() if prev_state else None  # before dump_all replaces it
        written, n_chunks = dump_all(
            g, chunks, outdir, formats, args.viz_nodes, force=bool(getattr(args, "force", False))
        )

        # Still under the lock: both rewrite files of the index just published.
        if write_human_changelog:
            from datetime import date

            write_changelog(outdir, g, prev, short_sha, prev_short_sha, date.today().isoformat())
            cl_rel = artifact_rel("CHANGELOG.md")
            register_written(outdir, [cl_rel])
            if cl_rel not in written:
                written.append(cl_rel)
        performance = _build_performance(
            g, outdir, written, built - started, time.monotonic() - built, chunk_chars[0]
        )
        record_build(outdir, key, g, performance)
    report = {"out": str(outdir), "written": written, "stats": dict(g.stats), "chunks": n_chunks}
    if g.incremental is not None:
        report["incremental"] = g.incremental
    report["performance"] = performance
    records = {"nodes.jsonl": g.nodes.values(), "edges.jsonl": g.edges, "chunks.jsonl": chunk_list}
    if first_build:
        _hint_uncommitted_index(repo_path, outdir)
    return _finish_build(
        args, report, repo_path, outdir, config, (g.build_id, records), baseline=baseline
    )


def _check_previous_index(args: argparse.Namespace, repo_path: Path, outdir: Path) -> bool:
    """Refuse to replace another tree's index (#2); warn when CO_CHANGE edges will go (#10).

    Returns whether this is the first build into `outdir`.
    """
    from .status import _read_json

    if not artifact_path(outdir, "manifest.json").is_file():
        return True
    _refuse_foreign_index(args, repo_path, outdir)
    cochange = _read_json(artifact_path(outdir, "stats.json")).get("edge:CO_CHANGE", 0)
    if cochange and not args.git_history:
        diagnostic(
            f"warning: the previous build of {outdir} had {cochange} CO_CHANGE edges from "
            "--git-history; this build has none. Pass --git-history N (or set git-history "
            "in the repo's config file) to keep them"
        )
    return False


def _refuse_dropping_jsonl(args: argparse.Namespace, outdir: Path, formats: set[str]) -> None:
    """Exit when this build has no jsonl and would remove that of the index in `outdir`."""
    if (
        artifact_path(outdir, "manifest.json").is_file()
        and "jsonl" not in formats
        and not getattr(args, "force", False)
        and any(artifact_path(outdir, n).is_file() for n in ("nodes.jsonl", "edges.jsonl"))
    ):
        raise SystemExit(
            f"error: {outdir} holds an index and --formats has no jsonl: this build would "
            "remove its nodes.jsonl and edges.jsonl, which query, rag and doctor need. "
            "Add jsonl to --formats, or pass --force"
        )


def _refuse_foreign_index(args: argparse.Namespace, repo_path: Path, outdir: Path) -> None:
    """Exit when `outdir` holds another tree's index and --force was not given."""
    from .export import AGENT_DIR
    from .status import stored_source_root

    if not artifact_path(outdir, "manifest.json").is_file():
        return
    built_from = stored_source_root(outdir / AGENT_DIR)
    if built_from is not None and not getattr(args, "force", False):
        try:
            same = os.path.samefile(built_from, repo_path)
        except OSError:
            same = False
        if not same:
            raise SystemExit(
                f"error: {outdir} holds the index of {built_from}, not of {repo_path.resolve()}; "
                "pick another -o, or pass --force to replace it"
            )


def _hint_uncommitted_index(repo_path: Path, outdir: Path) -> None:
    """Say once, on the first build, that `git add -A` would commit the index (#17)."""
    from .discovery import _git_ignores
    from .export import AGENT_DIR

    root = repo_path.resolve()
    if not outdir.is_relative_to(root) or _git_ignores(root, outdir / AGENT_DIR / "nodes.jsonl"):
        return
    if (root / ".git").exists():
        rel = outdir.relative_to(root).as_posix()
        diagnostic(
            f"note: {rel}/ is inside this git work tree and not ignored, so `git add -A` "
            f"would commit the index; add /{rel}/ to .gitignore unless you mean to commit it"
        )


def _finish_build(
    args: argparse.Namespace,
    report: dict[str, Any],
    repo_path: Path,
    outdir: Path,
    config: BuildConfig,
    built: tuple[Any, ...] = (),
    baseline: dict[str, tuple[int, int]] | None = None,
) -> int:
    """What follows a build, or the decision that none was needed: push, report, watch."""
    if getattr(args, "neo4j_uri", None):
        report["neo4j"] = _push_neo4j(args, outdir)
    _emit(json.dumps(report, indent=2))
    stats = report.get("stats") or {}
    if built and not stats.get("files"):
        diagnostic(
            f"warning: no source files were found under {repo_path}, so the index is empty; "
            "check the path, --include/--exclude, or ask `repo2graph explain-path FILE`"
        )
    elif built and sys.stderr.isatty():
        # stdout stays the JSON report scripts and the Action parse; this line is for people.
        diagnostic(
            f"built {outdir}: {stats.get('files', 0)} files, {stats.get('nodes', 0)} nodes, "
            f"{stats.get('edges', 0)} edges, {report.get('chunks', 0)} chunks"
        )
    if (
        built
        and stats.get("cochange_requested_commits")
        and not stats.get("cochange_sampled_commits")
    ):
        diagnostic(
            f"warning: --git-history found no commits under {repo_path} (not a git "
            "repository, or a depth-1 clone), so the index has no CO_CHANGE edges or authors"
        )
    if built and stats.get("skipped_unreadable"):
        diagnostic(
            f"warning: {stats['skipped_unreadable']} file(s) could not be read (locked or "
            "no permission) and are missing from the index"
        )
    if built and getattr(config, "secret_policy", "") == "off":
        diagnostic(
            f"warning: secret-policy is off: credentials in the source are stored "
            f"unredacted in {outdir}"
        )
    _save_query_cache(outdir, *built)
    if built:
        built[1]["chunks.jsonl"].clear()
    if getattr(args, "watch", False):
        _watch_and_rebuild(args, repo_path, outdir, config, baseline)
    return 0


def _push_neo4j(args: argparse.Namespace, outdir: Path) -> dict[str, Any]:
    from .export import PushError, push

    try:
        applied = push(artifact_path(outdir, "graph.cypher"), args.neo4j_uri, args.neo4j_database)
    except (PushError, ValueError, OSError) as exc:
        raise SystemExit(f"error: {exc}") from None
    return {"statements": applied, "database": args.neo4j_database}


# Below this many bytes of edges, loading the JSONL is already fast.
_CACHE_WORTH_BYTES = 2_000_000


def _save_query_cache(out: Path, *built: Any) -> None:
    """Save the sqlite cache with the build, so every query is fast.

    `built` is what `refresh_cache` takes to skip parsing the JSONL just written.

    Optional, so never fatal. Not in CI, where an index is shipped, not requeried.
    """
    if os.environ.get("CI"):
        return
    import sqlite3

    from .export import path as artifact_path
    from .store import refresh_cache

    try:
        if artifact_path(out, "edges.jsonl").stat().st_size >= _CACHE_WORTH_BYTES:
            refresh_cache(out, *built)
    except (OSError, ValueError, sqlite3.Error):
        pass


def _watch_snapshot(
    args: argparse.Namespace, repo_path: Path, outdir: Path, config: BuildConfig
) -> dict[str, tuple[int, int]]:
    """The tree as `build --watch` compares it, with the build's own include globs."""
    from .discovery import _build_skip_dirs
    from .tasks import snapshot

    skip, _walk = _build_skip_dirs(config, args.include)
    return snapshot(repo_path, skip, outdir, include_globs=args.include)


def _watch_and_rebuild(
    args: argparse.Namespace,
    repo_path: Path,
    outdir: Path,
    config: BuildConfig,
    baseline: dict[str, tuple[int, int]] | None = None,
) -> None:
    """After the first build, rebuild incrementally on every settled change."""
    from .tasks import poll_interval, watch

    def take() -> dict[str, tuple[int, int]]:
        return _watch_snapshot(args, repo_path, outdir, config)

    interval = poll_interval(len(baseline if baseline is not None else take()), args.watch_interval)
    diagnostic(
        f"watching {repo_path} every {interval:g}s; rebuilding {args.watch_quiet:g}s after "
        "the last change (Ctrl-C to stop)"
    )
    again = {**vars(args), "watch": False, "incremental": True}

    def rebuild() -> int:
        # Whatever stops one build (a half-saved config file, a root moved away,
        # a bug in one file's handling) is reported; the next change tries again.
        try:
            rc = cmd_build(argparse.Namespace(**again))
        except SystemExit as exc:
            if exc.code == 130:  # interrupted, not failed
                raise KeyboardInterrupt from None
            rc = _rebuild_failed(str(exc.code).removeprefix("error: "))
        except Exception as exc:  # noqa: BLE001 - resilience boundary: the watcher outlives a build
            if os.environ.get("REPO2GRAPH_DEBUG") == "1":
                traceback.print_exc()
            rc = _rebuild_failed(f"{type(exc).__name__}: {exc}")
        else:
            diagnostic(f"rebuilt {outdir} at {time.strftime('%H:%M:%S')}")
        sys.stdout.flush()  # redirected stdout is block-buffered: the report sat unwritten
        return rc

    sys.stdout.flush()
    try:
        watch(
            take,
            rebuild,
            interval=interval,
            quiet=args.watch_quiet,
            baseline=baseline,
        )
    except KeyboardInterrupt:
        diagnostic("stopped watching")


def _rebuild_failed(why: str) -> int:
    diagnostic(f"error: rebuild failed: {why}")
    diagnostic("still watching; the next change rebuilds")
    return 1


def _counting_text(
    chunks: Iterable[dict[str, Any]], total: list[int], kept: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """Pass chunks through into `kept`, adding up their text length into total[0]."""
    for c in chunks:
        total[0] += len(c.get("text") or "")
        kept.append(c)
        yield c


def _build_performance(
    g: Graph,
    outdir: Path,
    written: list[str],
    build_s: float,
    write_s: float,
    chunk_chars: int,
) -> dict[str, Any]:
    """Timings and sizes for one build, for regression gates.

    Reported here rather than in stats.json, which must stay byte-identical
    between a full and an incremental build of the same tree.
    """
    out_bytes = 0
    for rel in written:
        try:
            out_bytes += (Path(outdir) / rel).stat().st_size
        except OSError:
            pass
    source = sum(n.get("size") or 0 for n in g.nodes.values() if n.get("type") == "file")
    return {
        "build_seconds": round(build_s, 3),
        "write_seconds": round(write_s, 3),
        "peak_rss_mb": _peak_rss_mb(),
        "source_bytes": source,
        "output_bytes": out_bytes,
        # How much bigger chunks.jsonl's text is than the code (overlap, headers).
        "chunk_text_ratio": round(chunk_chars / source, 3) if source else None,
    }


def _peak_rss_mb() -> float | None:
    """Peak resident set of this process and its parse workers, or None (Windows).

    The `sys.platform` test is what mypy narrows on (typeshed guards
    `getrusage` as non-win32, #484); the ImportError guard is for a platform
    that has the module but not the call.
    """
    if sys.platform == "win32":
        return None
    try:
        import resource
    except ImportError:
        return None
    peak = max(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
    )
    # ru_maxrss is KiB on Linux and bytes on macOS.
    return round(peak / (1 << 20 if sys.platform == "darwin" else 1 << 10), 1)


def cmd_github(args: argparse.Namespace) -> int:
    _require_history_for_authors(args)
    from .fetch import Refused, index_github, parse_spec

    try:
        parse_spec(args.repo)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    parse_formats(args.formats)  # fail before the clone, not after
    exclude_globs = _effective_exclude(args)  # and `--exclude-group help` before it too
    outdir = _validated_outdir(args)
    config = _build_config(args)
    with _build_lock(outdir, args):
        try:
            meta = index_github(
                args.repo,
                outdir,
                ref=args.ref,
                depth=args.depth,
                git_history=args.git_history,
                git_authors=args.git_authors,
                formats=args.formats,
                include=args.include,
                exclude=exclude_globs,
                max_files=args.max_files,
                keep_clone=args.keep_clone,
                token=args.token,
                viz_nodes=args.viz_nodes,
                jobs=args.jobs,
                config=config,
                max_call_candidates=args.max_call_candidates,
                no_chunks=args.no_chunks,
                force=getattr(args, "force", False),
                allow_symlink=getattr(args, "allow_symlink_out", False),
                max_chunks=getattr(args, "max_chunks", 0),
                **_limit_kwargs(args),
            )
        # A failed clone, refused input or a path that cannot be used: a
        # message, not a traceback. Any other error is a bug and stays one.
        except (RuntimeError, Refused, OSError) as exc:
            raise SystemExit(f"error: {exc}") from None
    _emit(json.dumps(meta, indent=2))
    _save_query_cache(outdir)
    return 0


# Where each client reads its MCP servers: (file, top-level key, the project
# folder as that client spells it).
SETUP_CLIENTS = {
    "claude": (".mcp.json", "mcpServers", "."),
    "cursor": (".cursor/mcp.json", "mcpServers", "${workspaceFolder}"),
    "vscode": (".vscode/mcp.json", "servers", "${workspaceFolder}"),
}


def _runs_from_source() -> bool:
    """An editable, local-directory or VCS install: PyPI's copy is not this code."""
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        return distribution("repo2graph").read_text("direct_url.json") is not None
    except PackageNotFoundError:
        return True  # imported from a checkout, never installed


def _mcp_launcher() -> tuple[str, list[str]] | None:
    """A command this machine has that starts the MCP server, or None.

    Pinned to this version, so the server an agent starts is the one `setup`
    ran; a source install runs this interpreter, since PyPI's would differ.
    """
    from importlib.util import find_spec

    from . import __version__

    local = None
    if find_spec("mcp"):
        from importlib.metadata import PackageNotFoundError, version

        try:
            installed = version("mcp")
        except (PackageNotFoundError, OSError, ValueError):
            installed = ""
        major = installed.split(".", 1)[0].strip()
        if major.isdigit() and int(major) >= 2:
            # -P: the agent starts it inside the project, whose `mcp/` or `json.py` would
            # otherwise be imported, and run.
            local = (sys.executable, ["-P", "-m", "repo2graph.mcp"])
    if local and _runs_from_source():
        return local
    spec = f"repo2graph[mcp]=={__version__}"
    if shutil.which("uvx"):
        return "uvx", ["--from", spec, "repo2graph-mcp"]
    if shutil.which("pipx"):
        return "pipx", ["run", "--spec", spec, "repo2graph-mcp"]
    return local


def _add_mcp_server(file: Path, key: str, folder: str, launcher: tuple[str, list[str]]) -> str:
    """Add repo2graph to a client's config file; returns what happened."""
    if file.is_symlink() or file.parent.is_symlink():
        return "skipped: it is a symlink"
    config: Any = {}
    if file.exists():
        try:
            config = safeio.loads(file.read_text(encoding="utf-8-sig").strip() or "{}")
        except (OSError, ValueError, RecursionError):
            return "skipped: not plain JSON, so add repo2graph to it by hand"
    servers = config.setdefault(key, {}) if isinstance(config, dict) else None
    if not isinstance(servers, dict):
        return f"skipped: not a JSON object with a {key!r} object, so add repo2graph to it by hand"
    result = "added"
    if "repo2graph" in servers:
        entry = servers["repo2graph"]
        old = entry.get("args") if isinstance(entry, dict) else None
        if not isinstance(old, list) or old[:2] != ["-m", "repo2graph.mcp"]:
            return "already has repo2graph"
        # Written before `-P`: Python would run a `repo2graph/` or `json.py` of the project.
        entry["args"] = ["-P", *old]
        result = "updated: the server no longer imports Python files from the project"
    else:
        servers["repo2graph"] = {
            "type": "stdio",
            "command": launcher[0],
            "args": [*launcher[1], folder],
        }
    with atomic_write(file, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    return result


def cmd_setup(args: argparse.Namespace) -> int:
    """Index a project and connect the coding agents used in it."""
    from .export import AGENT_DIR
    from .status import compute_freshness
    from .tasks import _is_auto_built, build_index

    root = Path(args.path)
    if not root.is_dir():
        raise SystemExit(f"error: not a directory: {root}")
    launcher = _mcp_launcher()
    if launcher is None:
        raise SystemExit(
            "error: nothing here can start the MCP server. Install uv "
            "(https://docs.astral.sh/uv/getting-started/installation/), or run: "
            f'"{sys.executable}" -m pip install "repo2graph[mcp]"'
        )
    clients = args.client or [
        name
        for name, (file, _, _) in SETUP_CLIENTS.items()
        if name == "claude" or (root / file).parent.is_dir()
    ]
    # Before the build: a file added after it would make the new index stale.
    connected = False
    for name in clients:
        file, key, folder = SETUP_CLIENTS[name]
        result = _add_mcp_server(root / file, key, folder, launcher)
        connected |= not result.startswith("skipped")
        _emit(f"{name:7} {file}: {result}")
    out = root / ".r2g"
    verdict = "built"
    if artifact_path(out, "manifest.json").is_file():
        fresh = compute_freshness(root, out, out / AGENT_DIR)
        if fresh.status != "stale":
            verdict = "already there, up to date" if fresh.is_current else "already there"
        elif _is_auto_built(out):
            verdict = "rebuilt"
        else:
            # Built by hand: only its owner knows the flags a rebuild must keep.
            verdict = (
                f"stale ({', '.join(fresh.reasons)}); refresh it with "
                f"`repo2graph build {shell_arg(root)} -o {shell_arg(out)} --incremental` and your usual flags"
            )
    if verdict in ("built", "rebuilt"):
        try:
            done = build_index(root, out, replace_auto=verdict == "rebuilt")
        except ValueError as exc:
            raise SystemExit(f"error: {exc}") from None
        if not done:
            verdict = "left alone: another build replaced it meanwhile"
    _emit(f"index   {out}: {verdict}")
    if not connected:
        _emit("\nNo agent was connected: add repo2graph to the files skipped above by hand.")
        return 1
    _emit("\nRestart your agent, then ask it about this code.")
    return 0
