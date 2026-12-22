"""Helpers shared by the `repo2graph` commands: output, config merging, index checks."""

from __future__ import annotations

import argparse
import errno
import math
import sys
from pathlib import Path
from typing import Any

from .events import encodable, shell_arg, write_safe

# --- Defaults the command line states in `--help`, importable without what they configure.

#: Default wall-clock budget for reading and parsing one file, in seconds.
PARSE_TIMEOUT_S = 10.0
#: Best-connected nodes drawn in graph.html by default.
MAX_NODES = 300

# Copies: `store`, `embed` and `rerank` own these.
STORE_KINDS = ("memory", "sqlite")
EMBED_DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_BACKENDS = ("sentence-transformers", "static")
RERANK_DEFAULT_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


# --- argparse types, and the flags that more than one `repo2graph` command takes.


def _int_at_least(value: str, low: int) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from None
    if n < low:
        raise argparse.ArgumentTypeError(f"must be >= {low}, got {n}")
    return n


def _nonneg(value: str) -> int:
    """argparse type: an int >= 0; a negative silently mis-slices or breaks a subprocess."""
    return _int_at_least(value, 0)


def _posint(value: str) -> int:
    return _int_at_least(value, 1)


def _viz_nodes(value: str) -> int | None:
    """argparse type for --viz-nodes: a non-negative int, or "all" (None) for no cap."""
    if str(value).strip().lower() == "all":
        return None
    return _nonneg(value)


def _float(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from None


def _unit_float(value: str) -> float:
    """argparse type: a finite float in [0.0, 1.0].

    nan must be refused: `confidence < nan` is False for every edge, so the
    filter would silently stop filtering.
    """
    f = _float(value)
    if not math.isfinite(f):
        raise argparse.ArgumentTypeError(f"expected a finite number in [0.0, 1.0], got {value!r}")
    if not 0.0 <= f <= 1.0:
        raise argparse.ArgumentTypeError(f"must be between 0.0 and 1.0, got {f}")
    return f


def _nonneg_float(value: str) -> float:
    """argparse type: a finite float >= 0 (`elapsed > nan` would disable a budget)."""
    f = _float(value)
    if not math.isfinite(f) or f < 0:
        raise argparse.ArgumentTypeError(f"expected a finite number >= 0, got {value!r}")
    return f


def _max_file_mb(value: str) -> float:
    f = _float(value)
    if not math.isfinite(f) or f < 0.1:  # nan passes `< 0.1`, then breaks int()
        raise argparse.ArgumentTypeError(
            f"--max-file-mb must be a finite number >= 0.1, got {value!r}"
        )
    return f


def _add_store_flag(parser: argparse.ArgumentParser) -> None:
    """`--store`: which graph backend reads `nodes.jsonl` / `edges.jsonl`."""
    parser.add_argument(
        "--store",
        choices=list(STORE_KINDS),
        default=None,
        help="graph backend: sqlite reads only what a query needs from <index>/graph.sqlite "
        "(built on first use); memory loads the whole index. Same answers either way. "
        "Default: sqlite when its cache is current, else memory",
    )


_EMBED_BACKEND_HELP = "which embedder to use: sentence-transformers (default, needs the `rag` extra and torch) or static, a model2vec table with no transformer forward pass and no torch (needs the `rag-static` extra, ~91 MB all in). The two write different vectors under different recorded model ids, so an index embedded with one is refused by the other rather than silently fused"


#: Retired no-ops, deprecated flags and spelling aliases: still parsed so old command
#: lines run, kept out of --help so it lists what a new user should type (docs/cli.md has them).
_HIDDEN = argparse.SUPPRESS


def _add_embed_backend_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--embed-backend",
        dest="embed_backend",
        choices=list(EMBED_BACKENDS),
        default=None,
        help=_EMBED_BACKEND_HELP,
    )


def _add_vector_flags(parser: argparse.ArgumentParser) -> None:
    """--vectors / --no-vectors / --embed-model / --embed-backend, for `query` and `rag`.

    `dest="embed_model"`, never `"model"`: on `rag`, `--model` is the LLM for
    `--answer`, and sharing a dest would load an LLM name as an embedder.
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--vectors",
        dest="vectors",
        action="store_true",
        default=None,
        help="fuse the index's dense vectors into the ranking "
        "(error if they are missing or do not match)",
    )
    group.add_argument(
        "--no-vectors",
        dest="vectors",
        action="store_false",
        default=None,
        help="lexical ranking only, even when the index has vectors",
    )
    parser.add_argument(
        "--embed-model",
        dest="embed_model",
        default=None,
        help="sentence-transformers model used to embed the query for "
        f"--vectors; must match the index, @<commit> pin included (default: {EMBED_DEFAULT_MODEL})",
    )
    _add_embed_backend_flag(parser)


def _add_rerank_flags(parser: argparse.ArgumentParser) -> None:
    """--rerank / --rerank-model, for `query` and `rag`."""
    parser.add_argument(
        "--rerank",
        action="store_true",
        help="re-order the top candidates with a local cross-encoder before the budget is "
        "spent (needs the `rag` extra; if it cannot load, the query runs unchanged and says so)",
    )
    parser.add_argument(
        "--rerank-model",
        dest="rerank_model",
        default=None,
        help=f"sentence-transformers CrossEncoder for --rerank, @<commit> to pin "
        f"(default: {RERANK_DEFAULT_MODEL})",
    )


class DefaultIndex(str):
    """The `-o` default, told apart from a typed `-o .r2g` in any spelling."""

    __slots__ = ()


DEFAULT_INDEX = DefaultIndex(".r2g")


def _add_out_flag(parser: argparse.ArgumentParser, **kw: Any) -> None:
    parser.add_argument("-o", "--out", default=DEFAULT_INDEX, **kw)


def _add_index_positional(parser: argparse.ArgumentParser) -> None:
    """`INDEX`, the same as -o: `index-status .r2g` is what people type (`doctor PATH` takes one)."""
    parser.add_argument("out_pos", nargs="?", metavar="INDEX", help="same as -o")


def _add_index_flag(parser: argparse.ArgumentParser) -> None:
    """`--index DIR`, repeatable: federated search for `query` and `rag`."""
    parser.add_argument(
        "--index",
        action="append",
        default=[],
        dest="indexes",
        metavar="DIR",
        help="search this index too; repeat to search several at once, each result naming "
        "its repository (replaces -o)",
    )


def _add_min_conf_flags(parser: argparse.ArgumentParser, default: float | None) -> None:
    parser.add_argument(
        "--min-conf",
        type=_unit_float,
        default=default,
        help="drop CALLS edges below this confidence (0.0-1.0)",
    )
    parser.add_argument(
        "--min-confidence",
        dest="min_conf",
        type=_unit_float,
        default=argparse.SUPPRESS,
        help=_HIDDEN,
    )


def _add_exclude_secrets_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--exclude-secrets",
        action="store_true",
        default=False,
        help=_HIDDEN,
    )


def _add_secret_path_flags(
    parser: argparse.ArgumentParser,
    keyword_help: str = "additional keyword to exclude as secret file/path (repeatable)",
    dir_help: str = "additional directory name to exclude as secret path (repeatable)",
) -> None:
    parser.add_argument(
        "--secret-keyword",
        action="append",
        default=[],
        dest="extra_secret_keywords",
        metavar="KEYWORD",
        help=keyword_help,
    )
    parser.add_argument(
        "--secret-dir",
        action="append",
        default=[],
        dest="extra_secret_dirs",
        metavar="DIR",
        help=dir_help,
    )


def _add_secret_policy_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--secret-policy",
        choices=("redact-match", "exclude-file", "warn-only", "off"),
        default="redact-match",
        help="content-aware secret scanning policy for chunks (default: redact-match)",
    )


def _add_retired_flags(parser: argparse.ArgumentParser, *, precision_first: bool) -> None:
    """The flags in `_RETIRED_RETRIEVAL_FLAGS`, parsed so old commands still run."""
    parser.add_argument(
        "--neighbours",
        "--neighbors",
        dest="neighbours",
        choices=("full", "cite"),
        default="full",
        help=_HIDDEN,
    )
    parser.add_argument("--conditional-expansion", action="store_true", default=False, help=_HIDDEN)
    if precision_first:
        parser.add_argument("--precision-first", action="store_true", default=False, help=_HIDDEN)


def _add_no_chunks_and_candidates_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-chunks",
        action="store_true",
        help="graph only: write no retrieval chunks, so query and rag find no code text",
    )
    parser.add_argument(
        "--max-call-candidates",
        type=_posint,
        default=5,
        help="maximum number of candidates to keep for ambiguous calls",
    )


FORMATS = ("jsonl", "graphml", "cypher", "overview", "html")


def parse_formats(spec: str) -> set[str]:
    wanted = {f.strip() for f in spec.split(",") if f.strip()}
    unknown = sorted(wanted - set(FORMATS))
    if unknown:
        raise SystemExit(
            f"unknown format(s): {', '.join(unknown)}; choose from {', '.join(FORMATS)}"
        )
    if not wanted:  # `--formats ''` would publish an index with no artifacts over a good one
        raise SystemExit(f"--formats is empty; choose from {', '.join(FORMATS)}")
    return wanted


def _emit(text: str) -> None:
    """The single stdout write for the whole CLI. Cannot raise on encoding.

    A piped Windows stdout is strict cp1252 (or surrogateescape under Git Bash),
    so `events.encodable` probes the stream's actual encoding at call time --
    not at import, since tests and callers replace `sys.stdout` afterwards.
    """
    stream = sys.stdout
    try:
        # flush here, so a closed pipe surfaces now and not at interpreter exit
        print(encodable(text, stream), flush=True)
    except OSError as exc:
        # `repo2graph rag ... | head` closing the pipe early is success, not an error.
        # Windows reports that as EINVAL, not BrokenPipeError.
        if not isinstance(exc, BrokenPipeError) and exc.errno not in (errno.EPIPE, errno.EINVAL):
            raise
        try:
            stream.close()
        except OSError:
            pass
        sys.exit(0)
    except UnicodeEncodeError:
        # A stream that misreports its own encoding still must not crash the command.
        write_safe(stream, text)


def _effective_exclude(args: argparse.Namespace) -> list[str] | None:
    """`--exclude` globs plus whatever `--exclude-group` expands to.

    `build`, `github` and `explain-path` all use this, so `explain-path`
    answers from the same rule set as the build. `--exclude-group help`
    prints the table and exits 0.
    """
    from .config import describe, globs_for

    groups = list(getattr(args, "exclude_group", None) or [])
    if "help" in groups:
        _emit(describe())
        raise SystemExit(0)

    explicit = list(getattr(args, "exclude", None) or [])
    if not groups:
        # None, not [], keeps discovery on its "no exclude globs" fast path.
        return explicit or None
    return explicit + globs_for(groups)


def _with_repo_config(args: argparse.Namespace, repo: Path) -> tuple[argparse.Namespace, Any]:
    """`args` with the repo's config file filling every flag not typed (#391).

    Returns `(merged, applied)`: a copy of `args`, and a `RepoConfig` holding
    only the settings that took effect, for attribution. With no config file
    the original `args` comes back untouched.
    """
    from .config import ConfigError, RepoConfig, load

    try:
        cfg = load(repo)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from None
    applied = RepoConfig()
    if not cfg:
        return args, applied
    # Set by main(); a hand-built namespace counts every attribute as given.
    explicit = getattr(args, "explicit_flags", None)
    merged = argparse.Namespace(**vars(args))
    for dest, value in cfg.values.items():
        given = dest in explicit if explicit is not None else hasattr(args, dest)
        if not given:
            setattr(merged, dest, value)
            applied.values[dest] = value
            applied.sources[dest] = cfg.sources[dest]
    return merged, applied


def _require_index(out: Path, name: str) -> Path:
    from .export import AGENT_DIR
    from .export import path as artifact_path

    path = artifact_path(out, name)
    if not path.exists():
        # Some artifacts but not this one: the build ran without the jsonl format.
        # Only where artifacts live: an rglob of a mistyped `-o /` walks the disk.
        partial = any(out.glob("*.jsonl")) or any((out / AGENT_DIR).glob("*.jsonl"))
        if partial:
            raise SystemExit(
                f"index at {out} has no {name}: rebuild with "
                f"`repo2graph build <repo> -o {shell_arg(out)} --formats jsonl`"
            )
        raise SystemExit(
            f"no index at {out}: run `repo2graph build <repo> -o {shell_arg(out)}` first"
        )
    # dump_all writes manifest.json last; without it the build was interrupted.
    if name != "manifest.json" and not artifact_path(out, "manifest.json").exists():
        raise SystemExit(
            f"index at {out} has no manifest.json — the last build was interrupted "
            f"and the index may be incomplete; rebuild it"
        )
    return path


def _require_graph_index(out: Path) -> None:
    """The three files `Index` reads; `build --formats overview` writes only chunks."""
    for name in ("chunks.jsonl", "nodes.jsonl", "edges.jsonl"):
        _require_index(out, name)
