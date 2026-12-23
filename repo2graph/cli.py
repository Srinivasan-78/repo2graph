# PYTHON_ARGCOMPLETE_OK
"""repo2graph CLI: build a code graph, query it, export for RAG."""

import argparse
import importlib
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, TypeAlias

from . import __version__
from .cli_common import (
    DEFAULT_INDEX,
    EMBED_DEFAULT_MODEL,
    MAX_NODES,
    PARSE_TIMEOUT_S,
    DefaultIndex,
    _add_embed_backend_flag,
    _add_exclude_secrets_flag,
    _add_index_flag,
    _add_index_positional,
    _add_min_conf_flags,
    _add_no_chunks_and_candidates_flags,
    _add_out_flag,
    _add_rerank_flags,
    _add_retired_flags,
    _add_secret_path_flags,
    _add_secret_policy_flag,
    _add_store_flag,
    _add_vector_flags,
    _emit,
    _max_file_mb,
    _nonneg,
    _nonneg_float,
    _posint,
    _unit_float,
    _viz_nodes,
)
from .events import diagnostic

_Subparsers: TypeAlias = "argparse._SubParsersAction[argparse.ArgumentParser]"

# Where each name this module used to define or import lives now. A command's
# module (and tree-sitter behind it) is imported only when that command runs.
_HOMES: dict[str, tuple[str, ...]] = {
    "cli_common": (
        "EMBED_BACKENDS",
        "FORMATS",
        "RERANK_DEFAULT_MODEL",
        "STORE_KINDS",
        "_effective_exclude",
        "_float",
        "_int_at_least",
        "_require_graph_index",
        "_require_index",
        "_with_repo_config",
        "parse_formats",
    ),
    "cli_build": (
        "_build_config",
        "_build_lock",
        "_build_performance",
        "_counting_text",
        "_limit_kwargs",
        "_peak_rss_mb",
        "_push_neo4j",
        "_require_history_for_authors",
        "_scip_index",
        "_validate_auto_build_out",
        "_validated_outdir",
        "_watch_and_rebuild",
        "cmd_build",
        "cmd_github",
        "cmd_setup",
        # The library calls the build commands make, patched here by callers.
        "BuildConfig",
        "Graph",
        "ParseError",
        "build",
        "dump_all",
        "iter_chunks",
        "load_parse_cache_report",
        "register_written",
        "artifact_rel",
    ),
    "cli_query": (
        "RAG_TARGET_HELP",
        "_RETIRED_RETRIEVAL_FLAGS",
        "_federated",
        "_open_index",
        "_rag_index_dir",
        "_rag_output",
        "_resolve_reranker",
        "_resolve_vectors",
        "_token_counter",
        "_warn_exclude_secrets_deprecated",
        "_warn_retired_retrieval_flags",
        "artifact_path",
        "cmd_query",
        "cmd_rag",
        "open_graph_store",
        "cmd_embed",
        "cmd_verify_rag",
        "verify_rag",
        "cmd_bug_report",
        "cmd_completion",
        "cmd_demo",
        "cmd_diff",
        "cmd_doctor",
        "cmd_explain",
        "cmd_explain_path",
        "cmd_index_status",
        "cmd_map",
        "cmd_stats",
        "format_stats_summary",
    ),
    "export": ("AGENT_DIR",),
}
_HOME_OF = {name: module for module, names in _HOMES.items() for name in names}


def __getattr__(name: str) -> Any:
    home = _HOME_OF.get(name)
    if home is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__package__}.{home}"), name)


def __dir__() -> list[str]:
    return sorted({*globals(), *_HOME_OF})


class _CliModule(ModuleType):
    """Carries an assignment on this module to every `cli_*` module using the name.

    So `monkeypatch.setattr(cli, "build", fake)` still reaches `cmd_build`,
    wherever either of them is defined. Deleting the name, which is how a patch
    of a lazily resolved name is undone, puts the originals back.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _HOME_OF:
            importlib.import_module(f"{__package__}.{_HOME_OF[name]}")
        for module in _loaded_cli_modules():
            if name in vars(module):
                _PATCHED.setdefault((module.__name__, name), vars(module)[name])
                setattr(module, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        for module in _loaded_cli_modules():
            if (module.__name__, name) in _PATCHED:
                setattr(module, name, _PATCHED.pop((module.__name__, name)))


#: {(module, name): the value a patch on this module replaced there}.
_PATCHED: dict[tuple[str, str], Any] = {}


def _loaded_cli_modules() -> list[ModuleType]:
    names = (f"{__package__}.{m}" for m in _HOMES if m.startswith("cli_"))
    return [sys.modules[n] for n in names if n in sys.modules]


sys.modules[__name__].__class__ = _CliModule


def _command(name: str) -> Callable[[argparse.Namespace], int | None]:
    """The command `name`, looked up (and its module imported) only when it runs."""

    def run(args: argparse.Namespace) -> int | None:
        command: Callable[[argparse.Namespace], int | None] = getattr(sys.modules[__name__], name)
        return command(args)

    return run


def _explicit_dests(
    root: argparse.ArgumentParser,
    sub: argparse.ArgumentParser,
    argv: Sequence[str] | None,
) -> set[str]:
    """The dests the user actually typed on `sub`'s command line.

    A config file fills in flags that were not given, and a parsed namespace
    cannot tell `--git-history 0` typed on purpose from the default 0. Parse
    once more with every default suppressed: only typed flags land in it.
    """
    saved = [(a, a.default) for a in sub._actions]
    try:
        for a, _ in saved:
            a.default = argparse.SUPPRESS
        ns, _ = root.parse_known_args(argv)
    finally:
        for a, d in saved:
            a.default = d
    return set(vars(ns))


# Commands that only read an index: run from a subdirectory, they find the
# repo's `.r2g` the way git finds `.git`. `build` still writes where it is told.
# Every edge type a graph can hold (viz.EDGE_TYPES + REFERENCE_ + FRAMEWORK_);
# kept inline so the parser stays import-light. test_rag_edge_type_choices guards drift.
RAG_EDGE_TYPES = (
    "CALLS",
    "CALLS_EXTERNAL",
    "CO_CHANGE",
    "CONTAINS",
    "DEFINES",
    "IMPORTS",
    "INHERITS",
    "INJECTS",
    "MODELS",
    "READS",
    "REFERENCES",
    "ROUTES_TO",
    "TESTS",
    "USES_FIXTURE",
    "WRITES",
)
_READS_INDEX = frozenset({"query", "rag", "embed", "map", "stats", "index-status", "explain"})


#: The commands that read an index, so a failure in one may be the index's fault.
_DAMAGE_CHECKED = _READS_INDEX | {"diff", "doctor", "bug-report"}


def _nearest_index(start: Path) -> str | None:
    """The closest `.r2g` holding an index, from `start` up; None when none does."""
    for d in (start, *start.parents):
        if (d / ".r2g" / "agent" / "manifest.json").is_file():
            return str(d / ".r2g")
    return None


def _utf8_stdio() -> None:
    """Make a redirected or piped stdout/stderr UTF-8.

    A Windows pipe gets cp1252, so non-ASCII output became `?????`. A console
    is left alone (Python writes it as UTF-16), and so is an explicit
    PYTHONIOENCODING: the "Windows CP1252" CI job relies on it to exercise
    `_emit`'s fallback.
    """
    if os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is None or stream.isatty():
                continue
            enc = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
            if enc != "utf8" and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError, AttributeError):
            continue


def _common_flags() -> argparse.ArgumentParser:
    """Flags `build` and `github` share."""
    from .config import GROUP_NAMES as EXCLUSION_GROUP_NAMES

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-o", "--out", default=".r2g")
    common.add_argument(
        "--formats",
        default="jsonl,overview,html",
        help="comma list of jsonl,graphml,cypher,overview,html (default: jsonl,overview,html; "
        "graphml and cypher are exports for Gephi/yEd and Neo4j, and the largest files)",
    )
    common.add_argument(
        "--viz-nodes",
        type=_viz_nodes,
        default=MAX_NODES,
        metavar="N|all",
        help=f"best-connected nodes to draw in graph.html "
        f"(default: {MAX_NODES}; 0 draws an empty graph; "
        f"'all' draws every node)",
    )
    common.add_argument(
        "--include", nargs="*", action="extend", default=None, help="glob(s) to include"
    )
    common.add_argument(
        "--exclude", nargs="*", action="extend", default=None, help="glob(s) to exclude"
    )
    common.add_argument(
        "--exclude-group",
        action="append",
        default=[],
        choices=[*EXCLUSION_GROUP_NAMES, "all", "help"],
        metavar="NAME",
        help=(
            "exclude a named group of paths (repeatable, composable with --exclude): "
            + ", ".join(EXCLUSION_GROUP_NAMES)
            + ", all. Use `--exclude-group help` to print what each one covers."
        ),
    )
    common.add_argument(
        "--git-history", type=_nonneg, default=0, help="add CO_CHANGE edges from the last N commits"
    )
    common.add_argument(
        "--git-authors",
        action="store_true",
        help="with --git-history, record on each file node who changed it in those commits "
        "(author display names, never emails; default: off)",
    )
    common.add_argument(
        "--reference-edges",
        action="store_true",
        help="also record READS/WRITES of module-level variables and class fields, and "
        "REFERENCES to types named in annotations (Python, JS/TS; default: off)",
    )
    common.add_argument(
        "--framework-edges",
        action="store_true",
        help="also record ROUTES_TO from decorator-declared HTTP routes and Django urlpatterns "
        "to their handlers, "
        "INJECTS for FastAPI Depends/Security, MODELS between ORM models, and the tests "
        "that take a pytest fixture (Python, JS/TS; default: off)",
    )
    common.add_argument(
        "--cochange-min",
        type=_nonneg,
        default=3,
        help="minimum co-edits across git history required to emit a CO_CHANGE edge (default: 3)",
    )
    common.add_argument(
        "--max-files",
        type=_nonneg,
        default=0,
        help="index at most N discovered files (0 = no limit)",
    )
    common.add_argument(
        "--max-bytes",
        "--max-total-bytes",
        type=_nonneg,
        default=0,
        dest="max_bytes",
        help="stop indexing once discovered files exceed N bytes in total (0 = no limit)",
    )
    common.add_argument(
        "--max-edges",
        type=_nonneg,
        default=0,
        help="keep at most N edges; later ones are dropped (0 = no limit)",
    )
    common.add_argument(
        "--max-nodes",
        type=_nonneg,
        default=0,
        help="cap the graph at N nodes; with no --limit-policy the build fails past it "
        "(0 = no limit)",
    )
    common.add_argument(
        "--max-chunks",
        type=_nonneg,
        default=0,
        help="keep at most N retrieval chunks (0 = no limit)",
    )
    common.add_argument(
        "--max-memory-mb",
        type=_nonneg_float,
        default=0.0,
        help="maximum estimated RAM usage in MB before triggering limit policy (0 = no limit)",
    )
    common.add_argument(
        "--max-build-seconds",
        type=_nonneg_float,
        default=0.0,
        help="maximum wall-clock build time in seconds before triggering limit policy (0 = no limit)",
    )
    common.add_argument(
        "--limit-policy",
        choices=("warn", "truncate", "fail"),
        default=None,
        help=(
            "what a reached limit does: 'warn' says so on stderr, "
            "'truncate' cuts quietly, 'fail' aborts immediately with GraphLimitExceeded"
        ),
    )
    common.add_argument(
        "--debug",
        action="store_true",
        default=False,
        help="enable debug mode: re-raise unexpected internal errors instead of swallowing them",
    )
    common.add_argument(
        "--jobs",
        type=_nonneg,
        default=0,
        help="parser processes; 0 = one per core (capped at 8), 1 = serial",
    )
    common.add_argument(
        "--include-secrets",
        action="store_true",
        default=False,
        help="index sensitive secret/credential files (default: off)",
    )
    _add_secret_policy_flag(common)
    return common


def _path_rule_flags() -> argparse.ArgumentParser:
    # Flags that decide which paths get indexed. Shared with `explain-path`, so
    # it answers from the same rule set `build` applies.
    path_rules = argparse.ArgumentParser(add_help=False)
    _add_secret_path_flags(path_rules)
    path_rules.add_argument(
        "--max-file-mb",
        type=_max_file_mb,
        default=1.5,
        help="max file size in MB before skipping or chunking (default: 1.5, min: 0.1)",
    )
    path_rules.add_argument(
        "--include-vendor",
        action="store_true",
        default=False,
        help="index files in vendor directories (default: off)",
    )
    path_rules.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        dest="extra_exclude_dirs",
        metavar="NAME",
        help="additional directory name to exclude (repeatable)",
    )
    path_rules.add_argument(
        "--chunk-large-files",
        action="store_true",
        default=False,
        help="chunk and parse files exceeding max-file-mb instead of skipping them (default: off)",
    )
    return path_rules


def _build_out_flags(path_rules: argparse.ArgumentParser) -> argparse.ArgumentParser:
    # Flags for the two commands that write an index from source (#47).
    build_out = argparse.ArgumentParser(add_help=False, parents=[path_rules])
    build_out.add_argument(
        "--allow-symlink-out",
        action="store_true",
        default=False,
        dest="allow_symlink_out",
        help="allow -o to point through a symlink (default: off)",
    )
    build_out.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="allow overwriting a non-repo2graph output directory (default: off)",
    )
    build_out.add_argument(
        "--lock-timeout",
        type=_nonneg_float,
        default=60.0,
        dest="lock_timeout",
        metavar="SECONDS",
        help="seconds to wait for the build lock before failing (default: 60)",
    )
    build_out.add_argument(
        "--parse-policy",
        choices=("best-effort", "warn", "strict"),
        default="best-effort",
        help="how to handle tree-sitter parser failures: best-effort (default), warn, strict",
    )
    build_out.add_argument(
        "--parse-timeout",
        type=_nonneg_float,
        default=PARSE_TIMEOUT_S,
        metavar="SECONDS",
        help=(
            f"CPU-time budget per file's parse (default: {PARSE_TIMEOUT_S:g}); a file over it "
            "keeps its file node, gets no symbols and is counted as skipped_parse_timeout "
            "(0 = no budget)"
        ),
    )
    return build_out


def _add_build_commands(
    sub: _Subparsers, path_rules: argparse.ArgumentParser
) -> argparse.ArgumentParser:
    common, build_out = _common_flags(), _build_out_flags(path_rules)
    b = sub.add_parser(
        "build", parents=[common, build_out], help="parse a repo into a graph + RAG chunks"
    )
    b.add_argument("repo")
    _add_no_chunks_and_candidates_flags(b)
    b.add_argument(
        "--neo4j-uri",
        default=None,
        metavar="URL",
        help="after building, push graph.cypher to this Neo4j HTTP endpoint "
        "(e.g. http://localhost:7474); credentials from NEO4J_USER / NEO4J_PASSWORD",
    )
    b.add_argument(
        "--neo4j-database",
        default="neo4j",
        metavar="NAME",
        help="database to push into with --neo4j-uri (default: neo4j)",
    )
    b.add_argument(
        "--watch",
        action="store_true",
        help="after building, keep watching the tree and rebuild incrementally on each change",
    )
    b.add_argument(
        "--watch-interval",
        type=_nonneg_float,
        default=1.0,
        metavar="SECONDS",
        help="seconds between polls (default: 1; raised automatically on large trees)",
    )
    b.add_argument(
        "--watch-quiet",
        type=_nonneg_float,
        default=1.0,
        metavar="SECONDS",
        help="seconds the tree must be still before a rebuild, so a burst of saves "
        "costs one rebuild (default: 1)",
    )
    b.add_argument(
        "--scip",
        default=None,
        metavar="INDEX",
        help="read this SCIP index (e.g. from scip-python) for exact CALLS and INHERITS "
        "targets in the files it covers; other files stay name-resolved (default: off)",
    )
    b.add_argument(
        "--incremental",
        action="store_true",
        help="reuse parse results for files whose content hash is "
        "unchanged since the last build in --out (default: off, "
        "full rebuild). Safe for edits, adds, deletes and "
        "renames; rerun without it after upgrading repo2graph "
        "or changing a language grammar",
    )
    b.set_defaults(func=_command("cmd_build"))

    gh = sub.add_parser(
        "github",
        aliases=["gh"],
        parents=[common, build_out],
        help="clone a GitHub repo (owner/repo or URL) and index it",
    )
    gh.add_argument("repo", help="owner/repo, https://github.com/owner/repo or git@... remote")
    gh.add_argument("--ref", default=None, help="branch or tag (default: default branch)")
    gh.add_argument(
        "--depth",
        type=_nonneg,
        default=0,
        help="shallow clone depth; 0 = full history (needed for --git-history)",
    )
    gh.add_argument("--keep-clone", default=None, help="clone here instead of a temp dir")
    gh.add_argument(
        "--token",
        default=None,
        help="GitHub token for private repos (else $GH_TOKEN/$GITHUB_TOKEN)",
    )
    _add_no_chunks_and_candidates_flags(gh)
    gh.set_defaults(func=_command("cmd_github"))
    return b


def _add_query_commands(sub: _Subparsers) -> argparse.ArgumentParser:
    q = sub.add_parser("query", help="graph-aware retrieval over a built index")
    q.add_argument(
        "target", nargs="?", default=None, help="index dir or indexed repo dir; omit to use -o"
    )
    q.add_argument("query")
    _add_out_flag(q)
    _add_index_flag(q)
    q.add_argument("-k", type=_nonneg, default=8)
    q.add_argument("--hops", type=_nonneg, default=1)
    q.add_argument(
        "--budget",
        type=_nonneg,
        default=24000,
        help="characters of chunk text to retrieve (0 = unlimited). Caps source "
        "text only, not rendered output",
    )
    q.add_argument(
        "--retrieve-budget-chars",
        dest="budget",
        type=_nonneg,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    _add_min_conf_flags(q, None)
    q.add_argument("--format", choices=("text", "json"), default="text")
    q.add_argument("--json", action="store_true")
    q.add_argument(
        "--include-secrets",
        action="store_true",
        default=False,
        help="include secret-looking files (.env, keys, credentials) in results "
        "(default: excluded, even if the index was built with --include-secrets)",
    )
    _add_exclude_secrets_flag(q)
    _add_retired_flags(q, precision_first=False)
    _add_vector_flags(q)
    _add_rerank_flags(q)
    _add_store_flag(q)
    q.set_defaults(func=_command("cmd_query"))

    r = sub.add_parser("rag", help="pack a cited, graph-expanded context for a question")
    r.add_argument(
        "target",
        nargs="?",
        default=None,
        help="index dir, source repo dir or GitHub spec; omit to use -o",
    )
    r.add_argument("query")
    _add_out_flag(r)
    r.add_argument("-k", type=_nonneg, default=8, help="lexical seed chunks")
    r.add_argument("--hops", type=_nonneg, default=1, help="graph expansion hops")
    r.add_argument(
        "--budget",
        type=_nonneg,
        default=24000,
        help="character budget for the whole pack, map and headers included (0 = unlimited)",
    )
    r.add_argument(
        "--context-budget-chars",
        dest="budget",
        type=_nonneg,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    r.add_argument(
        "--budget-tokens",
        type=_nonneg,
        default=None,
        help="estimated token budget for the whole pack; replaces --budget when given",
    )
    r.add_argument(
        "--tokenizer",
        default=None,
        metavar="NAME",
        help="how --budget-tokens counts: heuristic (default, 4 chars/token), conservative "
        "(3 chars/token) or tiktoken[:ENCODING] (exact for that encoding; needs tiktoken)",
    )
    r.add_argument(
        "--token-margin",
        type=_unit_float,
        default=None,
        metavar="FRACTION",
        help="fill the pack to --budget-tokens / (1 + FRACTION), headroom for a counter "
        "that under-counts (default: 0, or 0.25 with --answer and the heuristic counter)",
    )
    r.add_argument(
        "--context-budget-tokens",
        dest="budget_tokens",
        type=_nonneg,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    _add_min_conf_flags(r, 1.0)
    _add_index_flag(r)
    r.add_argument("--no-expand", action="store_true", help="lexical seeds only")
    r.add_argument(
        "--expansion",
        choices=("rag-default", "navigation", "impact-analysis", "strict"),
        default=None,
        help="which edges graph expansion follows (default: rag-default)",
    )
    r.add_argument(
        "--edge-type",
        action="append",
        default=[],
        dest="edge_types",
        metavar="TYPE",
        type=str.upper,
        choices=RAG_EDGE_TYPES,
        help="follow only this edge type (CALLS, IMPORTS, INHERITS, DEFINES, CO_CHANGE, TESTS; "
        "with framework edges built: ROUTES_TO, INJECTS, MODELS, USES_FIXTURE); repeatable, "
        "overrides the preset's types",
    )
    r.add_argument("--format", choices=("markdown", "json"), default="markdown")
    r.add_argument(
        "--answer",
        action="store_true",
        help="stream a grounded answer from an LLM (needs a provider env var)",
    )
    r.add_argument("--model", default=None, help="model name for --answer")
    r.add_argument(
        "--provider",
        choices=("gemini", "openai", "anthropic", "ollama"),
        default=None,
        help="force a specific LLM provider for --answer",
    )
    r.add_argument(
        "--hyde",
        action="store_true",
        default=False,
        help="with --answer and vectors, generate a hypothetical snippet for dense retrieval",
    )
    r.add_argument(
        "--verify-answer",
        action="store_true",
        default=False,
        help="with --answer, run a second pass to verify claims against retrieved chunks",
    )
    r.add_argument(
        "--include-secrets",
        action="store_true",
        default=False,
        help="include secret-looking files (.env, keys, credentials) in the pack "
        "(default: excluded, even if the index was built with --include-secrets); "
        "with a source-directory target, also index them",
    )
    _add_secret_policy_flag(r)
    _add_exclude_secrets_flag(r)
    _add_secret_path_flags(r)
    _add_retired_flags(r, precision_first=True)
    _add_vector_flags(r)
    _add_rerank_flags(r)
    _add_store_flag(r)
    r.set_defaults(func=_command("cmd_rag"))
    return r


def _add_index_commands(sub: _Subparsers) -> None:
    e = sub.add_parser("embed", help="embed an index's chunks for dense retrieval")
    _add_out_flag(e)
    _add_index_positional(e)
    # action.yml spells it --embed-model: there `--model` would read as rag's LLM.
    e.add_argument(
        "--model",
        "--embed-model",
        dest="model",
        default=None,
        help=f"sentence-transformers model (default: {EMBED_DEFAULT_MODEL}); "
        "append @<commit> to pin a Hugging Face revision, e.g. MODEL@1a2b3c",
    )
    _add_embed_backend_flag(e)
    e.add_argument(
        "--embed-view",
        choices=("full", "compact"),
        default="full",
        help="text view to embed: 'full' (entire chunk) or 'compact' (header + opening 20 body lines)",
    )
    e.add_argument(
        "--quantize",
        choices=("float32", "int8"),
        default="float32",
        help="vector storage precision in vectors.npy (default: float32)",
    )
    e.add_argument(
        "--dim",
        type=_nonneg,
        default=0,
        help="truncate Matryoshka vectors to this width and L2-normalize (0 = keep model width)",
    )
    e.add_argument("--batch", type=_nonneg, default=64, help="texts per encode() call")
    e.add_argument(
        "--force",
        action="store_true",
        help="re-embed every chunk instead of reusing unchanged vectors",
    )
    e.add_argument(
        "--verify-rag",
        action="store_true",
        help="self-test this index's dense-retrieval path instead of "
        "embedding: reports whether vectors are present, the "
        "model and dimension they were built with, and whether "
        "the active embedder matches. Exits 1 if the rag path "
        "is broken or misconfigured (default: off)",
    )
    e.set_defaults(func=_command("cmd_embed"))

    m = sub.add_parser("map", help="redraw the HTML graph map from a built index")
    _add_out_flag(m)
    _add_index_positional(m)
    m.add_argument(
        "--viz-nodes",
        type=_viz_nodes,
        default=MAX_NODES,
        metavar="N|all",
        help=f"how many of the best-connected nodes to draw "
        f"(default: {MAX_NODES}; 0 draws an empty graph; "
        f"'all' draws every node)",
    )
    m.set_defaults(func=_command("cmd_map"))

    s = sub.add_parser("stats", help="print index stats and quality summary")
    s.add_argument("-o", "--out", default=DEFAULT_INDEX)
    _add_index_positional(s)
    s.add_argument("--json", action="store_true", help="same as --format json, the default")
    s.add_argument(
        "--format",
        choices=("text", "json"),
        default="json",
        help="output format: json (default) or text (human-readable quality summary)",
    )
    s.set_defaults(func=_command("cmd_stats"))


def _add_diff_command(sub: _Subparsers) -> None:
    df = sub.add_parser(
        "diff", help="what changed structurally between two builds or PR blast radius"
    )
    df.add_argument(
        "from_dir",
        nargs="?",
        default=None,
        metavar="FROM",
        help="the older index directory",
    )
    df.add_argument(
        "to_dir",
        nargs="?",
        default=None,
        metavar="TO",
        help="the newer index directory",
    )
    df.add_argument("--format", choices=("text", "json"), default="text")
    df.add_argument(
        "--include-confidence",
        action="store_true",
        help="also list edges whose only change is confidence (counted either way)",
    )
    df.add_argument(
        "--limit", type=_posint, default=50, help="lines per section in text output (default: 50)"
    )
    df.add_argument(
        "--base-commit",
        default=None,
        metavar="COMMIT",
        help="git base commit or ref (e.g. origin/main) to compute semantic PR diff against",
    )
    df.add_argument(
        "--pr-mode",
        action="store_true",
        help="enable PR blast-radius and affected-test analysis mode",
    )
    df.add_argument(
        "--affected-tests",
        action="store_true",
        help="output minimal covering set of test files for the diff",
    )
    df.add_argument(
        "--affected-tests-max-hops",
        type=_posint,
        default=4,
        metavar="N",
        help="reverse-call hops to walk for --affected-tests (default: 4); "
        "the selection is marked incomplete if the walk is still expanding at the limit",
    )
    df.add_argument(
        "--affected-tests-min-confidence",
        type=_unit_float,
        default=0.0,
        metavar="F",
        help="drop CALLS edges below this confidence when selecting tests (default: 0.0, "
        "keep all); raising it narrows the run but can miss tests reached only "
        "through an ambiguous call",
    )
    df.add_argument(
        "--affected-tests-follow-shadowed-builtins",
        action="store_true",
        help="keep CALLS edges to a symbol that shadows a builtin when selecting tests. "
        "Off by default because the call almost always went to the builtin, and following "
        "them selects every test that calls e.g. len(); turn it on if your code really does "
        "define and call its own",
    )
    df.add_argument(
        "--github-step-summary",
        action="store_true",
        help="append an executive blast-radius summary to $GITHUB_STEP_SUMMARY",
    )
    df.add_argument(
        "-r", "--repo", default=".", help="repository root (default: current directory)"
    )
    df.add_argument("-o", "--out", default=None, help="index directory (default: <repo>/.r2g)")
    df.set_defaults(func=_command("cmd_diff"))


def _add_explain_path_command(
    sub: _Subparsers, path_rules: argparse.ArgumentParser
) -> argparse.ArgumentParser:
    from .config import GROUP_NAMES as EXCLUSION_GROUP_NAMES

    ep = sub.add_parser(
        "explain-path", parents=[path_rules], help="explain why a file is included or excluded"
    )
    ep.add_argument("path", help="file path to evaluate")
    ep.add_argument(
        "-r", "--repo", default=".", help="repository root (default: current directory)"
    )
    ep.add_argument("--include", action="append", default=[], help="glob to include")
    ep.add_argument("--exclude", action="append", default=[], help="glob to exclude")
    ep.add_argument(
        "--exclude-group",
        action="append",
        default=[],
        choices=[*EXCLUSION_GROUP_NAMES, "all", "help"],
        metavar="NAME",
        help="exclude a named group, exactly as `build` would (repeatable)",
    )
    ep.add_argument(
        "-o",
        "--out",
        default=".r2g",
        help="the build's output directory, never indexed (default: .r2g, as build)",
    )
    ep.add_argument("--include-secrets", action="store_true", default=False)
    ep.add_argument("--json", action="store_true", help="output explanation as JSON")
    ep.set_defaults(func=_command("cmd_explain_path"))
    return ep


def _add_diagnostic_commands(sub: _Subparsers) -> None:
    from .doctor import CATEGORIES as _BUG_CATEGORIES

    br = sub.add_parser(
        "bug-report",
        help="assemble a privacy-preserving diagnostic bundle to attach to an issue",
    )
    _add_out_flag(br, help="index directory (default: .r2g)")
    br.add_argument("-r", "--repo", default=None, help="source tree the index describes")
    br.add_argument(
        "--category",
        choices=sorted(_BUG_CATEGORIES),
        default=None,
        help="what went wrong; adds the extra evidence that category needs",
    )
    br.add_argument(
        "--include-paths",
        action="store_true",
        help="include repo-relative file paths (off by default; a path can leak a roadmap)",
    )
    br.add_argument("--json", action="store_true", help="emit the raw bundle as JSON")
    br.add_argument("--write", metavar="FILE", default=None, help="write to FILE instead of stdout")
    br.set_defaults(func=_command("cmd_bug_report"))

    ist = sub.add_parser(
        "index-status",
        help="report index provenance, contents, exclusions and freshness",
    )
    _add_out_flag(ist, help="index directory (default: .r2g)")
    _add_index_positional(ist)
    ist.add_argument(
        "-r",
        "--repo",
        default=None,
        help="source tree the index describes (default: the root the build recorded, "
        "else the index directory's parent)",
    )
    ist.add_argument("--json", action="store_true", help="output the report as JSON")
    ist.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when the index is not current, for use as a CI gate",
    )
    ist.set_defaults(func=_command("cmd_index_status"))

    dm = sub.add_parser(
        "demo",
        help="index a bundled example repo and answer the five starter questions",
    )
    dm.add_argument(
        "-o",
        "--out",
        default=None,
        metavar="DIR",
        help="write the demo repo here and keep it (default: a temp dir, removed on exit)",
    )
    dm.add_argument(
        "--keep",
        action="store_true",
        help="keep the temp demo repo and its index instead of deleting them",
    )
    dm.add_argument(
        "--full",
        action="store_true",
        help="print each answer in full instead of the first few lines",
    )
    dm.set_defaults(func=_command("cmd_demo"))

    st = sub.add_parser("setup", help="index a project and connect the coding agents used in it")
    st.add_argument(
        "path", nargs="?", default=".", help="project to set up (default: current directory)"
    )
    st.add_argument(
        "--client",
        action="append",
        choices=("claude", "cursor", "vscode"),
        help="agent to connect; repeatable (default: Claude Code, plus Cursor and VS Code "
        "when the project has a .cursor or .vscode folder)",
    )
    st.set_defaults(func=_command("cmd_setup"))

    d = sub.add_parser(
        "doctor",
        help="diagnose environment, dependencies, permissions, and index integrity",
    )
    d.add_argument(
        "path",
        nargs="?",
        default=".",
        help="repository or index path to diagnose (default: current directory)",
    )
    d.add_argument("--json", action="store_true", help="output report as JSON")
    d.set_defaults(func=_command("cmd_doctor"))

    comp = sub.add_parser(
        "completion",
        help="print shell completion setup script (bash, zsh, fish, powershell)",
    )
    comp.add_argument(
        "shell",
        nargs="?",
        default="bash",
        choices=["bash", "zsh", "fish", "powershell"],
        help="target shell (default: bash)",
    )
    comp.set_defaults(func=_command("cmd_completion"))


def _add_explain_commands(sub: _Subparsers) -> None:
    exp = sub.add_parser(
        "explain",
        help="explain graph edges, nodes, and retrieval results",
    )
    explain_sp = exp.add_subparsers(dest="explain_cmd", required=True)
    explain_out_help = "path to index directory (default: .r2g)"

    exp_edge = explain_sp.add_parser("edge", help="explain connection between two nodes")
    exp_edge.add_argument("src", help="source node ID")
    exp_edge.add_argument("dst", help="destination node ID")
    _add_out_flag(exp_edge, help=explain_out_help)
    exp_edge.add_argument("--json", action="store_true", help="output explanation as JSON")
    exp_edge.set_defaults(func=_command("cmd_explain"))

    exp_node = explain_sp.add_parser("node", help="explain a node and its connections")
    exp_node.add_argument("node_id", help="node ID to inspect")
    _add_out_flag(exp_node, help=explain_out_help)
    exp_node.add_argument("--json", action="store_true", help="output explanation as JSON")
    exp_node.set_defaults(func=_command("cmd_explain"))

    exp_ret = explain_sp.add_parser(
        "retrieval",
        help="explain `query`'s seed ranking and graph expansion "
        "(rag re-ranks further: see `rag --format json` seeds)",
    )
    exp_ret.add_argument("query", help="query to trace")
    _add_out_flag(exp_ret, help=explain_out_help)
    exp_ret.add_argument(
        "-k", type=_nonneg, default=8, help="number of seed chunks (default: 8, as rag/query)"
    )
    exp_ret.add_argument(
        "--hops", type=_nonneg, default=1, help="graph traversal hops (default: 1)"
    )
    exp_ret.add_argument(
        "--min-confidence",
        type=_unit_float,
        default=None,
        help="confidence threshold for CALLS edges (0.0-1.0)",
    )
    exp_ret.add_argument(
        "--min-conf",
        dest="min_confidence",
        type=_unit_float,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    exp_ret.add_argument(
        "--include-secrets",
        action="store_true",
        default=False,
        help="trace secret-looking paths (.env, keys, credentials) too "
        "(default: excluded, as rag/query do)",
    )
    _add_secret_path_flags(
        exp_ret,
        keyword_help="additional keyword to treat as a secret path (repeatable)",
        dir_help="additional directory name to treat as a secret path (repeatable)",
    )
    exp_ret.add_argument("--json", action="store_true", help="output explanation as JSON")
    exp_ret.set_defaults(func=_command("cmd_explain"))


def _build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    """The root parser, and the subparsers of the commands that read a repo config file."""
    p = argparse.ArgumentParser(
        prog="repo2graph",
        description=__doc__,
        epilog="first time here? run `repo2graph demo` -- it indexes a bundled example "
        "repo and answers five questions about it. Then `repo2graph build . -o .r2g`. "
        "If something looks wrong, `repo2graph doctor .` says what and how to fix it.",
    )
    p.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd")

    v = sub.add_parser("version", help="show repo2graph version")
    v.set_defaults(func=lambda _args: _emit(f"repo2graph {__version__}"))

    path_rules = _path_rule_flags()
    build_p = _add_build_commands(sub, path_rules)
    rag_p = _add_query_commands(sub)
    _add_index_commands(sub)
    _add_diff_command(sub)
    explain_path_p = _add_explain_path_command(sub, path_rules)
    _add_diagnostic_commands(sub)
    _add_explain_commands(sub)
    return p, {"build": build_p, "rag": rag_p, "explain-path": explain_path_p}


def _run_reporting_damage(args: argparse.Namespace) -> int:
    """`args.func`, naming a damaged index instead of showing where it broke a reader."""
    from .indexcheck import DAMAGE_ERRORS, index_damage

    try:
        return args.func(args) or 0
    except BrokenPipeError:  # an OSError, but about stdout
        raise
    except DAMAGE_ERRORS as exc:
        if getattr(args, "cmd", None) in _DAMAGE_CHECKED and not os.environ.get("REPO2GRAPH_DEBUG"):
            for name in ("out", "from_dir", "to_dir", "target"):
                where = getattr(args, name, None)
                if where and (problem := index_damage(where)):
                    from .cli_query import _corrupt_index

                    raise _corrupt_index(Path(where), ValueError(problem)) from exc
        raise


def main(argv: Sequence[str] | None = None) -> int:
    if argv is None:
        # Only as the real entry point: in-process callers own their streams.
        _utf8_stdio()
    if list(sys.argv[1:] if argv is None else argv) in (["--version"], ["-v"]):
        # What argparse's version action does, without building the parser.
        _emit(f"repo2graph {__version__}")
        raise SystemExit(0)
    p, config_aware = _build_parser()
    if argv is None:
        try:
            import argcomplete

            argcomplete.autocomplete(p)
        except Exception:  # noqa: BLE001 - resilience boundary: optional shell autocomplete failure
            pass

    try:
        args = p.parse_args(argv)
        out_pos = getattr(args, "out_pos", None)
        out_typed = not isinstance(getattr(args, "out", None), DefaultIndex)
        if out_pos is not None:
            if out_typed and args.out != out_pos:
                p.error(f"the index is given twice: {out_pos} and -o {args.out}")
            args.out = out_pos
        elif (
            getattr(args, "cmd", None) in _READS_INDEX
            and not out_typed
            # `rag <target>` builds into -o: it must never pick an ancestor's index.
            and not getattr(args, "target", None)
            and not Path(".r2g").exists()
        ):
            args.out = _nearest_index(Path.cwd().parent) or args.out
        # Commands that read the repo's config file need to know which flags
        # were typed, so a file value never overrides one (#391).
        if getattr(args, "cmd", None) in config_aware:
            args.explicit_flags = _explicit_dests(p, config_aware[args.cmd], argv)
        if getattr(args, "debug", False):
            os.environ["REPO2GRAPH_DEBUG"] = "1"
        if not hasattr(args, "func"):
            p.print_help()
            return 0
        return _run_reporting_damage(args)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    except RuntimeError as exc:
        # Looked up, not imported: a command that never loaded `graph` cannot raise it.
        expected = (("graph", "GraphLimitExceeded"), ("embed", "EmbeddingError"))
        if not any(
            (module := sys.modules.get(f"{__package__}.{name}")) is not None
            and isinstance(exc, getattr(module, cls))
            for name, cls in expected
        ):
            raise
        diagnostic(f"repo2graph: error: {exc}")
        return 1
    except OSError as exc:  # a path that cannot be read or written: report it, no traceback
        if os.environ.get("REPO2GRAPH_DEBUG"):
            raise
        diagnostic(f"repo2graph: error: {exc}")
        return 1
    except OSError as exc:  # a path that cannot be read or written: report it, no traceback
        if os.environ.get("REPO2GRAPH_DEBUG"):
            raise
        diagnostic(f"repo2graph: error: {exc}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    sys.exit(main())
