"""The `repo2graph` commands that read an index: `query` and `rag`."""

from __future__ import annotations

import argparse
import functools
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import safeio
from .cli_common import (
    DefaultIndex,
    _effective_exclude,
    _emit,
    _require_graph_index,
    _require_index,
    _with_repo_config,
)
from .embed import EMBED_BACKENDS
from .events import diagnostic, shell_arg
from .export import make_path, register_written
from .export import path as artifact_path
from .export import rel as artifact_rel
from .store import open_graph_store

if TYPE_CHECKING:
    # Type-only: cli.main imports this module for every command, and `build`,
    # `doctor` and friends must not pay for the retrieval layer.
    from .query import Index


def _open_index(out: Path, args: argparse.Namespace) -> Index:
    """`Index` for `out`, honouring `--store`, with the two failures named.

    The store lookup sits inside the try: a missing or symlinked database is
    the same class of problem to the user as a corrupt JSONL.
    """
    # Function-local: `repo2graph build` must not pay for the retrieval layer.
    from .query import Index
    from .store import StoreUnusable

    try:
        store = open_graph_store(out, getattr(args, "store", None) or "auto")
        return Index(out, store=store)
    except StoreUnusable as exc:
        raise SystemExit(f"error: cannot use --store at {out}: {exc}") from None
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise _corrupt_index(out, exc) from None


def _corrupt_index(out: Path, exc: Exception) -> SystemExit:
    """The one error for a damaged index: what broke, and the command that fixes it."""
    return SystemExit(
        f"error: corrupt index at {out}: {exc}\n"
        f"       rebuild it with `repo2graph build <repo> -o {shell_arg(out)}`"
    )


def _retry_without_cache(
    command: Callable[[argparse.Namespace], int],
) -> Callable[[argparse.Namespace], int]:
    """Answer from the JSONL when the cache, used unasked, turns out to be damaged."""

    @functools.wraps(command)
    def run(args: argparse.Namespace) -> int:
        import sqlite3

        try:
            return command(args)
        except sqlite3.DatabaseError:
            if getattr(args, "store", None):
                raise
            args.store = "memory"
            return command(args)

    return run


def _resolve_vectors(
    idx: Index, args: argparse.Namespace, out: Path | None = None
) -> tuple[dict[int, Any] | None, Any]:
    """(vectors, embedder) for a query, honouring --vectors / --no-vectors.

    Dense fusion is opt-in: without `--vectors` no embedder is constructed,
    because building one may download model weights, and an index carrying
    vectors is not consent to a network fetch. With `--vectors`, anything
    missing or mismatched is an error rather than a silent lexical fallback.
    """
    if not getattr(args, "vectors", None):
        return None, None
    # `rag <dir> <query>` opens a different directory than -o; name the one opened.
    where = out if out is not None else getattr(args, "out", ".r2g")
    if idx.vectors is None:
        raise SystemExit(
            f"no vectors in the index at {where}: run `repo2graph embed -o {shell_arg(where)}` first"
        )
    from .embed import make_embedder

    try:
        embedder = make_embedder(
            getattr(args, "embed_model", None),
            getattr(args, "embed_backend", None),
            (idx.vector_meta or {}).get("model_id"),
        )
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    ok, reason = idx.fuse_ok(embedder)
    if not ok:
        raise SystemExit(reason)
    return idx.vectors, embedder


def _resolve_reranker(args: argparse.Namespace) -> Any:
    """The cross-encoder for `--rerank`, or None.

    A reranker that cannot load is not an error: the first-stage order is still
    a correct answer, so the reason goes to stderr as `rag_rerank_disabled`.
    """
    if not getattr(args, "rerank", False):
        return None
    from .embed import DEFAULT_RERANK_MODEL, default_reranker

    model = getattr(args, "rerank_model", None) or DEFAULT_RERANK_MODEL
    try:
        return default_reranker(model)
    except RuntimeError as exc:
        from .events import emit

        emit("rag_rerank_disabled", level="warning", reason=str(exc))
        return None


def _warn_exclude_secrets_deprecated(args: argparse.Namespace) -> None:
    """`--exclude-secrets` is accepted for compatibility; it is the default now."""
    if getattr(args, "exclude_secrets", False):
        diagnostic(
            "warning: --exclude-secrets is deprecated and has no effect; secret-looking "
            "files are excluded by default (pass --include-secrets to include them)"
        )


#: Retrieval flags retired after measuring worse than the default on held-out
#: questions (see docs/cli.md). Still parsed so old commands work, but each use
#: says it is ignored rather than going quiet.
_RETIRED_RETRIEVAL_FLAGS = {
    "neighbours": ("--neighbours", "full"),
    "conditional_expansion": ("--conditional-expansion", False),
    "precision_first": ("--precision-first", False),
}


def _warn_retired_retrieval_flags(args: argparse.Namespace) -> None:
    """Emit one event per retired retrieval flag the caller actually set."""
    from .events import emit

    for attr, (flag, default) in _RETIRED_RETRIEVAL_FLAGS.items():
        value = getattr(args, attr, default)
        if value != default:
            emit(
                "retired_flag_ignored",
                level="warning",
                flag=flag,
                value=value,
                reason=(
                    "retired after measuring worse than the default on the held-out "
                    "benchmark; see docs/cli.md"
                ),
            )


def _token_counter(spec: str | None) -> Callable[[str], int]:
    from .query import get_token_counter

    try:
        return get_token_counter(spec)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None


@_retry_without_cache
def cmd_query(args: argparse.Namespace) -> int:
    _warn_retired_retrieval_flags(args)
    from .query import format_pack

    as_json = getattr(args, "format", "text") == "json" or args.json
    if (indexes := _federated(args)) is not None:
        from . import explain as federated

        res = federated.retrieve(
            indexes,
            args.query,
            args.budget,
            k=args.k,
            hops=args.hops,
            min_confidence=getattr(args, "min_conf", None),
            exclude_secrets=not getattr(args, "include_secrets", False),
            rerank=_resolve_reranker(args),
        )
    else:
        out = _query_index_dir(args.target) if getattr(args, "target", None) else Path(args.out)
        _require_graph_index(out)
        _warn_if_stale(out)
        idx = _open_index(out, args)
        vectors, embedder = _resolve_vectors(idx, args, out)
        _warn_exclude_secrets_deprecated(args)
        res = idx.retrieve(
            args.query,
            k=args.k,
            hops=args.hops,
            budget_chars=args.budget,
            min_confidence=getattr(args, "min_conf", None),
            vectors=vectors,
            embedder=embedder,
            # Opt-in at query time only: an index built with --include-secrets
            # must not hand secret files to every later plain query.
            exclude_secrets=not getattr(args, "include_secrets", False),
            rerank=_resolve_reranker(args),
        )
    if any(r.get("over_budget") for r in res):
        diagnostic(
            f"note: the top match alone is larger than --budget {args.budget}; "
            "it is returned whole (marked over_budget in --format json)"
        )
    _emit(json.dumps(res, indent=2) if as_json else format_pack(res))
    return 0


RAG_TARGET_HELP = (
    "expected one of: a repo2graph index directory (one holding "
    "agent/manifest.json), a source repository directory to index first, "
    "or a GitHub spec such as owner/repo or https://github.com/owner/repo"
)


def _reusable_index(repo: Path, out: Path, args: argparse.Namespace | None = None) -> bool:
    """True when `out` already indexes `repo` and is not stale; exits rather than
    replace an index of some other repository."""
    from .export import AGENT_DIR, LOCAL_FILE
    from .status import _read_json, compute_freshness

    if not artifact_path(out, "manifest.json").is_file():
        return False
    root = _read_json(out / LOCAL_FILE).get("source_root")
    if not isinstance(root, str) or Path(root).resolve() != repo.resolve():
        raise SystemExit(
            f"error: {out} holds the index of {root or 'another repository'}, not {repo}; "
            f"pass -o to choose where {repo}'s index goes"
        )
    from .tasks import _is_auto_built

    if args is not None and _is_auto_built(out):
        # As auto_build applies them: the flags given, then the repo's config file.
        if not _same_secret_filters(out, _with_repo_config(args, repo)[0]):
            return False  # `--include-secrets` asked of an index built without it: rebuild
    fresh = compute_freshness(repo, out, out / AGENT_DIR)
    if fresh.status != "stale":
        return True

    if _is_auto_built(out):
        return False
    # Built by hand, as `setup` treats it: only its owner knows the flags a rebuild must keep.
    diagnostic(
        f"warning: {out} is stale ({', '.join(fresh.reasons)}) and was built by hand, so it "
        f"is used as it is; refresh it with `repo2graph build {shell_arg(repo)} -o {shell_arg(out)} --incremental` "
        "and your usual flags"
    )
    return True


def _same_secret_filters(out: Path, args: argparse.Namespace) -> bool:
    """Whether `out` was built with the secret filters `args` asks for."""
    from .export import AGENT_DIR
    from .status import _read_json

    built = _read_json(out / AGENT_DIR / "index.state.json").get("filters")
    if not isinstance(built, dict):
        return False
    want = {
        "include_secrets": bool(getattr(args, "include_secrets", False)),
        "extra_secret_keywords": sorted(getattr(args, "extra_secret_keywords", None) or []),
        "extra_secret_dirs": sorted(getattr(args, "extra_secret_dirs", None) or []),
    }
    have = {
        "include_secrets": bool(built.get("include_secrets")),
        "extra_secret_keywords": sorted(built.get("extra_secret_keywords") or []),
        "extra_secret_dirs": sorted(built.get("extra_secret_dirs") or []),
    }
    return want == have


def _warn_if_stale(out: Path) -> bool:
    """Warn when the source `out` was built from has changed: its cites may point at moved lines."""
    from .export import AGENT_DIR, LOCAL_FILE
    from .status import _read_json, indexed_files_changed

    root = _read_json(out / LOCAL_FILE).get("source_root")
    if not isinstance(root, str) or not Path(root).is_dir():
        return False  # an index without its source here (CI artifact, another machine)
    if changed := indexed_files_changed(Path(root), out / AGENT_DIR):
        diagnostic(
            f"warning: {out} is stale ({len(changed)} indexed file(s) changed, e.g. {changed[0]}): "
            "its line numbers may be off; "
            f"refresh it with `repo2graph build {shell_arg(root)} -o {shell_arg(out)} --incremental` and your usual flags"
        )
        return True
    return False


def _query_index_dir(target: str) -> Path:
    """`query`'s target: an index, or a repo holding its own `.r2g`. Never builds."""
    from .export import LOCAL_FILE
    from .status import _read_json

    tpath = Path(target)
    for cand in (tpath, tpath / ".r2g"):
        if artifact_path(cand, "manifest.json").is_file():
            return cand
    # `repo2graph build proj` with no -o writes `./.r2g`, recording `proj` as its source.
    here = Path(".r2g")
    root = _read_json(here / LOCAL_FILE).get("source_root")
    if isinstance(root, str) and Path(root).resolve() == tpath.resolve():
        return here
    if tpath.name == ".r2g" or not tpath.exists():
        # The target is where the index should go, not a repository to build.
        parent = tpath.parent
        repo = str(parent) if tpath.name == ".r2g" and parent.is_dir() else "."
        raise SystemExit(
            f"{target!r} holds no index: build one there with "
            f"`repo2graph build {shell_arg(repo)} -o {shell_arg(target)}`"
        )
    raise SystemExit(
        f"{target!r} holds no index: build it with `repo2graph build {shell_arg(target)}`, "
        f"or run `repo2graph rag {shell_arg(target)} <question>`, which builds one"
    )


def _rag_index_dir(args: argparse.Namespace) -> Path:
    """Resolve the `rag` target to an index directory, building it if needed."""
    out = Path(args.out)
    target = args.target
    if not target:
        if artifact_path(out, "manifest.json").is_file():
            _warn_if_stale(out)
        return out
    tpath = Path(target)
    if artifact_path(tpath, "manifest.json").exists():
        _warn_if_stale(tpath)
        return tpath  # already an index: use it as it is, do not rebuild
    if tpath.is_dir():
        from .cli_build import auto_build

        if isinstance(args.out, DefaultIndex):
            # The target's own `.r2g`, never the one in the cwd: that belongs to another repo.
            out = tpath / ".r2g"
        if _reusable_index(tpath, out, args):
            return out
        auto_build(args, tpath, out)
        return out
    from .fetch import index_github, parse_spec

    try:
        parse_spec(target)
    except ValueError:
        missing = "" if "://" in target or tpath.exists() else " (path does not exist)"
        raise SystemExit(f"cannot resolve target {target!r}{missing}: {RAG_TARGET_HELP}") from None
    # `src/app` is a valid owner/repo spelling too. A target written as a path,
    # or whose first component exists here, is a mistyped local path: stop
    # rather than send a clone to github.com with the user's token.
    remote = "://" in target or target.startswith("git@")
    if not remote:
        head = target.split("/", 1)[0]
        if target.startswith((".", "/", "~", "\\")) or "\\" in target or Path(head).exists():
            raise SystemExit(
                f"{target!r} is not a directory or an index here"
                f"{'' if tpath.exists() else ' (path does not exist)'}; refusing to treat it "
                "as a GitHub repository. For a remote, use https://github.com/owner/repo."
            )
    from .cli_build import _build_lock, _validate_auto_build_out

    # The remote build ends in the same dump_all directory swap.
    _validate_auto_build_out(out, None)
    diagnostic(f"note: {target!r} is not a local path; fetching it from GitHub")
    with _build_lock(out, args):
        try:
            index_github(target, out, formats="jsonl,overview")
        except RuntimeError as exc:  # a failed clone: one line, not a traceback
            why = " ".join(str(exc).split())
            # `scr/core` is also a valid owner/repo, so a mistyped path only shows up here.
            missing = "" if remote else f"path {target!r} does not exist, and as a GitHub repo: "
            raise SystemExit(f"error: {missing}{why}") from None
    return out


def _federated(args: argparse.Namespace) -> list[tuple[str, Index]] | None:
    """The --index set, or None; refuses combinations that do not federate."""
    dirs = getattr(args, "indexes", None)
    if not dirs:
        return None
    if getattr(args, "vectors", None):
        raise SystemExit("error: --vectors searches one index's embeddings; drop it with --index")
    if getattr(args, "target", None):
        raise SystemExit("error: give either a target or --index, not both")
    from .explain import open_indexes

    for d in dirs:
        _warn_if_stale(Path(d))
    return open_indexes(dirs)


def _token_margin(args: argparse.Namespace) -> float:
    """`--token-margin`, or when it was not given, headroom for an estimated `--answer` pack."""
    margin: float | None = getattr(args, "token_margin", None)
    if margin is not None:
        return margin
    if (
        getattr(args, "answer", False)
        and getattr(args, "budget_tokens", None) is not None
        and getattr(args, "tokenizer", None) in (None, "heuristic")
    ):
        from .answer import TOKEN_ESTIMATE_MARGIN

        return TOKEN_ESTIMATE_MARGIN
    return 0.0


@_retry_without_cache
def cmd_rag(args: argparse.Namespace) -> int:
    """Pack an agent-ready, citation-carrying context for one question."""
    _warn_retired_retrieval_flags(args)

    if (indexes := _federated(args)) is not None:
        from . import explain as federated

        return _rag_output(
            args,
            federated.pack_context(
                indexes,
                args.query,
                k=args.k,
                hops=args.hops,
                budget_chars=args.budget,
                budget_tokens=getattr(args, "budget_tokens", None),
                count_tokens=_token_counter(getattr(args, "tokenizer", None)),
                token_margin=_token_margin(args),
                min_confidence=args.min_conf,
                expand_graph=not args.no_expand,
                exclude_secrets=not getattr(args, "include_secrets", False),
                extra_secret_keywords=getattr(args, "extra_secret_keywords", None) or None,
                extra_secret_dirs=getattr(args, "extra_secret_dirs", None) or None,
                rerank=_resolve_reranker(args),
                order="relevance" if getattr(args, "answer", False) else "reading",
                expansion=getattr(args, "expansion", None),
                edge_types=getattr(args, "edge_types", None) or None,
            ),
        )

    out = _rag_index_dir(args)
    _require_graph_index(out)
    idx = _open_index(out, args)
    vectors, embedder = _resolve_vectors(idx, args, out)
    _warn_exclude_secrets_deprecated(args)
    pack_vectors: dict[Any, Any] | None = vectors
    if getattr(args, "hyde", False) and getattr(args, "answer", False) and embedder is not None:
        from .answer import hyde_query

        hypo = hyde_query(args.query, model=args.model, provider=args.provider)
        if hypo and hypo != args.query:
            qvec = idx._encode_query(hypo, embedder)
            if qvec is not None:
                pack_vectors = dict(vectors) if vectors is not None else {}
                pack_vectors["query"] = qvec
    pack = idx.pack_context(
        args.query,
        k=args.k,
        hops=args.hops,
        budget_chars=args.budget,
        min_confidence=args.min_conf,
        expand_graph=not args.no_expand,
        # Opt-in at query time only, --answer or not (see cmd_query).
        exclude_secrets=not getattr(args, "include_secrets", False),
        vectors=pack_vectors,
        embedder=embedder,
        budget_tokens=getattr(args, "budget_tokens", None),
        extra_secret_keywords=getattr(args, "extra_secret_keywords", None) or None,
        extra_secret_dirs=getattr(args, "extra_secret_dirs", None) or None,
        expansion=getattr(args, "expansion", None),
        edge_types=getattr(args, "edge_types", None) or None,
        count_tokens=_token_counter(getattr(args, "tokenizer", None)),
        token_margin=_token_margin(args),
        rerank=_resolve_reranker(args),
        order="relevance" if getattr(args, "answer", False) else "reading",
    )
    return _rag_output(args, pack)


def _rag_output(args: argparse.Namespace, pack: dict[str, Any]) -> int:
    if not pack.get("chunks") and pack.get("omitted_chunk_count"):
        diagnostic(
            f"note: {pack['omitted_chunk_count']} matching block(s) did not fit the budget, so the "
            "pack holds none; raise --budget or --budget-tokens"
        )
    elif pack.get("omitted_chunk_count"):
        diagnostic(
            f"note: {pack['omitted_chunk_count']} more matching block(s) did not fit the "
            "budget; raise --budget or --budget-tokens to see them"
        )
    elif not pack.get("chunks"):
        diagnostic(
            "note: no indexed code matched this question; the pack holds only the repo map "
            "(rephrase with names from the code, or check `repo2graph stats` for an empty index)"
        )
    if args.answer and not pack.get("chunks"):
        # Nothing to ground an answer in: sending the map alone costs a call for a guess.
        diagnostic("note: --answer not sent: the pack holds no code to ground an answer in")
        return 1
    if args.answer:
        from .answer import stream_answer, verify_grounding

        text = stream_answer(pack, model=args.model, provider=args.provider)
        if getattr(args, "verify_answer", False) and text:
            audit = verify_grounding(text, pack, model=args.model, provider=args.provider)
            if audit:
                _emit(f"\n{audit}")
            else:
                diagnostic("warning: --verify-answer got no reply; the answer was not checked")
        # 3: an answer was printed but a size or time bound cut it short.
        return 0 if getattr(text, "complete", True) else 3
    if args.format == "json":
        _emit(json.dumps(pack, indent=2))
    else:
        _emit(pack["markdown"])
    return 0


# --- `repo2graph embed` and `--verify-rag`: vectors for an index, and a report on its dense path.

# A runtime import, and a cheap one: embed.py keeps its heavy imports function-local.


def cmd_embed(args: argparse.Namespace) -> int | None:
    """Embed an index's chunks, reusing every vector whose text is unchanged."""
    if getattr(args, "verify_rag", False):
        return cmd_verify_rag(args)
    from .embed import (
        build_vectors,
        make_embedder,
        model_id_of,
        text_hash,
        write_ann_index,
        write_vectors,
    )
    from .export import register_written
    from .query import read_jsonl

    out = Path(args.out)
    try:
        chunks = read_jsonl(_require_index(out, "chunks.jsonl"))
    except ValueError as exc:
        raise _corrupt_index(out, exc) from None
    view = getattr(args, "embed_view", "full") or "full"
    quantize = getattr(args, "quantize", "float32") or "float32"
    dim_truncate = int(getattr(args, "dim", 0) or 0)
    try:
        embedder = make_embedder(args.model, getattr(args, "embed_backend", None))
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    model_id = model_id_of(embedder)

    npy = make_path(out, "vectors.npy")
    chunk_ids = [c["id"] for c in chunks if c.get("id")]
    hashes = {c["id"]: text_hash(c, view=view) for c in chunks if c.get("id")}
    reuse = {}
    if not args.force:
        reuse = _reusable_vectors(npy, model_id, hashes, quantize, dim_truncate)
    vectors = build_vectors(
        chunks,
        embedder,
        batch=args.batch,
        reuse=reuse,
        view=view,
        dim_truncate=dim_truncate,
    )
    widths = {len(v) for v in vectors.values()}
    if len(widths) > 1:
        # Same model id, different width: the stored vectors cannot be trusted
        # alongside the new ones, so drop every one of them and re-embed.
        reuse = {}
        vectors = build_vectors(
            chunks,
            embedder,
            batch=args.batch,
            view=view,
            dim_truncate=dim_truncate,
        )
        widths = {len(v) for v in vectors.values()}
    dim = widths.pop() if widths else 0

    # vectors.meta.json records the build they belong to, for staleness checks.
    build_id: str | None = None
    try:
        manifest_path = artifact_path(out, "manifest.json")
        if manifest_path.exists():
            manifest = safeio.loads(safeio.read_regular(manifest_path).decode("utf8", "replace"))
            if isinstance(manifest, dict):
                build_id = manifest.get("build_id") or None
    except (OSError, ValueError):
        pass

    n = write_vectors(
        npy,
        vectors,
        model_id,
        dim,
        chunk_ids,
        [hashes[cid] for cid in chunk_ids],
        build_id=build_id,
        quantization=quantize,
        embed_view=view,
        dim_truncate=dim_truncate,
    )
    register_written(out, [artifact_rel("vectors.npy"), artifact_rel("vectors.meta.json")])
    # Not in the manifest: optional, and write_vectors drops it whenever the vectors change.
    write_ann_index(npy, vectors, chunk_ids, dim)
    reused = len(set(reuse) & set(vectors))
    _emit(
        json.dumps(
            {
                "out": str(out),
                "vectors": n,
                "reused": reused,
                "embedded": n - reused,
                "model": model_id,
                "dim": dim,
            },
            indent=2,
        )
    )
    return None


def _reusable_vectors(
    npy: Path,
    model_id: str,
    hashes: dict[str, Any],
    quantize: str = "float32",
    dim_truncate: int = 0,
) -> dict[str, Any]:
    """Stored vectors whose chunk id *and* chunk text are both unchanged.

    Vectors stored with less precision or width than now asked for are not
    reused: what quantizing or truncating dropped cannot be restored.
    """
    from .embed import load_vectors

    if not npy.exists():
        return {}
    try:
        previous, meta = load_vectors(npy)
    except (OSError, ValueError, KeyError, ImportError):
        return {}
    if not previous or meta.get("model_id") != model_id:
        return {}
    if meta.get("quantization") == "int8" and quantize != "int8":
        return {}
    if meta.get("dim_truncate", 0) not in (0, dim_truncate):
        return {}
    # Parallel lists read off disk: a length mismatch means corrupt metadata, and
    # pairing them anyway would reuse a vector against another chunk's hash.
    ids = meta.get("chunk_ids") or []
    text_hashes = meta.get("text_hashes") or []
    if len(ids) != len(text_hashes):
        return {}
    stored = dict(zip(ids, text_hashes, strict=True))
    return {
        cid: vec
        for cid, vec in previous.items()
        if cid in hashes and stored.get(cid) == hashes[cid]
    }


def verify_rag(
    idx: Index,
    out: Path,
    embed_model: str | None = None,
    embed_backend: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Self-test the dense-retrieval path against one index.

    Are there vectors, which model and width built them, does the active
    embedder agree, and does every chunk have one.

    Args:
        idx: An open `Index`.
        out: The index directory, for error messages.
        embed_model: Model id to check against, or None for the built-in
            default. Never the index's own `model_id`: comparing a value with
            itself would make the mismatch guard unfalsifiable.
        embed_backend: The embedder backend, or None for the default.

    Returns:
        `(report, error)`. `error` is None when the path is sound, otherwise a
        sentence naming what is broken and how to fix it.
    """
    report = {
        "index": str(out),
        "vectors_present": bool(idx.vectors),
        "chunks": len(idx.chunks),
        "model_id": None,
        "dim": None,
        "vectorised_chunks": len(idx.vectors or {}),
        "unvectorised_chunks": len(idx.chunks) - len(idx.vectors or {}),
        "embedder_model_id": None,
        "embedder_dim": None,
        # Never null, so a script can branch on it without vectors. It means "is
        # the `rag` extra importable", not "can the chosen backend run".
        "rag_extra_installed": _rag_extra_installed(),
        "embed_backend": embed_backend or EMBED_BACKENDS[0],
        "backend_available": None,
    }
    report["vectors_unavailable"] = getattr(idx, "vectors_unavailable", None)
    if not idx.vectors:
        why = f" ({report['vectors_unavailable']})" if report["vectors_unavailable"] else ""
        return report, (
            f"no vectors in the index at {out}{why}: dense retrieval is not "
            f"available. Run `repo2graph embed -o {shell_arg(out)}` to build them."
        )
    meta = idx.vector_meta or {}
    report["model_id"] = meta.get("model_id")
    report["dim"] = meta.get("dim")
    from .embed import backend_for

    report["embed_backend"] = backend_for(embed_backend, meta.get("model_id"))

    # fuse_ok cannot see missing chunk vectors, which silently disable fusion.
    missing = cast(int, report["unvectorised_chunks"])

    from .embed import make_embedder

    try:
        embedder = make_embedder(embed_model, embed_backend, meta.get("model_id"))
        report["backend_available"] = True
    except (RuntimeError, ValueError) as exc:
        report["backend_available"] = False
        return report, str(exc)
    from .embed import dim_of, model_id_of

    report["embedder_model_id"] = model_id_of(embedder)
    try:
        report["embedder_dim"] = dim_of(embedder)
    except Exception:  # noqa: BLE001 - resilience boundary: external embedder inspection failure
        report["embedder_dim"] = None
    ok, reason = idx.fuse_ok(embedder)
    if not ok:
        return report, reason
    if missing > 0:
        return report, (
            f"{missing} of {report['chunks']} chunks have no vector: a query "
            f"whose BM25 shortlist touches one of them falls back to lexical "
            f"ranking. Re-run `repo2graph embed -o {shell_arg(out)}`."
        )
    return report, None


def _rag_extra_installed() -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec("sentence_transformers") is not None
    except (ImportError, ValueError):
        return False


def cmd_verify_rag(args: argparse.Namespace) -> int | None:
    """`--verify-rag`: report on the index's dense path, non-zero if broken."""
    from .query import Index

    out = Path(args.out)
    _require_index(out, "chunks.jsonl")
    try:
        idx = Index(out)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise _corrupt_index(out, exc) from None
    # The embedding model under either spelling, never rag's LLM `--model`.
    model = getattr(args, "embed_model", None) or getattr(args, "model", None)
    report, error = verify_rag(idx, out, model, getattr(args, "embed_backend", None))
    report["ok"] = error is None
    report["error"] = error
    _emit(json.dumps(report, indent=2))
    if error:
        raise SystemExit(1)
    return 0


# --- `repo2graph` commands that inspect an index or explain a result: map, stats, diff, explain-path, explain, index-status, bug-report, doctor, demo, completion.


def cmd_map(args: argparse.Namespace) -> int | None:
    """Redraw graph.html from an index that is already on disk."""
    from .viz import LoadedGraph, write_html

    out = Path(args.out)
    _require_index(out, "nodes.jsonl")
    _require_index(out, "edges.jsonl")
    html = make_path(out, "graph.html")
    try:
        data = write_html(LoadedGraph(out), html, args.viz_nodes)
    except (KeyError, ValueError) as exc:
        raise _corrupt_index(out, exc) from None
    register_written(out, [artifact_rel("graph.html")])
    _emit(
        json.dumps(
            {
                "html": str(html),
                "nodes": len(data["nodes"]),
                "edges": len(data["edges"]),
                "of": data["totals"],
            },
            indent=2,
        )
    )
    return None


def format_stats_summary(data: dict[str, Any]) -> str:
    lines = [
        "repo2graph Index Quality & Coverage Summary",
        "===========================================",
        f"Files Discovered:        {data.get('files', 0)}",
        f"Files Parsed:            {data.get('parsed', 0)}",
        f"Parse Errors:            {data.get('parse_errors', 0)} (in {data.get('files_with_parse_errors', 0)} files)",
        "",
        "Graph Structure:",
        f"  Nodes:                 {data.get('nodes', 0)}",
        f"  Edges:                 {data.get('edges', 0)}",
        "",
        "Call Resolution Quality:",
        f"  Scoped / Tiered:       {data.get('calls_scoped', 0)}",
        f"  Unique Global:         {data.get('calls_unique_global', 0)}",
        f"  Ambiguous:             {data.get('calls_ambiguous', data.get('ambiguous_calls', 0))}",
        f"  External / Unresolved: {data.get('calls_external', 0)}",
        f"  Untyped Receiver:      {data.get('calls_untyped_receiver', 0)}",
        "",
        "Imports & Bases:",
        f"  Imports Resolved:      {data.get('imports_resolved', 0)}",
        f"  Imports External:      {data.get('imports_unresolved', 0)}",
        f"  Unresolved Bases:      {data.get('unresolved_bases', 0)}",
        "",
        "Exclusions:",
        f"  Dotfiles/Dirs:         {data.get('skipped_dotfile', 0)}",
        f"  Vendor Dirs:           {data.get('skipped_vendor', 0)}",
        f"  Secret Files:          {data.get('skipped_secret', 0)}",
        f"  Secret Chunks:         {data.get('redacted_secret_chunks', 0)} redacted, "
        f"{data.get('skipped_secret_chunks', 0)} dropped",
        f"  Binary Files:          {data.get('skipped_binary', 0)}",
        f"  Too Large:             {data.get('skipped_too_large', 0)}",
        f"  Gitignored:            {data.get('skipped_gitignore', 0)}",
    ]
    return "\n".join(lines)


def cmd_stats(args: argparse.Namespace) -> int | None:
    out = Path(args.out)
    path = _require_index(out, "stats.json")
    try:
        raw = safeio.read_regular(path).decode("utf8")
        data = safeio.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("stats.json is not a JSON object")
    except (OSError, ValueError) as exc:
        raise _corrupt_index(out, exc) from None
    if getattr(args, "json", False) or getattr(args, "format", "json") == "json":
        _emit(raw)
    else:
        _emit(format_stats_summary(data))
    return None


def _explain_index_dir(repo: Path, rel: str, out: str | None) -> dict[str, Any] | None:
    """The rule discover() applies first, which `explain_path` does not model.

    A build never indexes its own `-o` directory, nor any directory holding a
    repo2graph `agent/manifest.json`, for the files an index holds; checked in discover()'s order.
    """
    from .discovery import _index_owned, _is_index_dir, _output_rel_prefix
    from .parse import BuildConfig

    root = repo.resolve()
    parts = tuple(Path(rel).parts)
    out_parts = _output_rel_prefix(root, BuildConfig(output_dir=out)) if out else None
    if out_parts is not None and parts[: len(out_parts)] == out_parts:
        return {
            "included": False,
            "rule": "output_dir",
            "reason": f"Path is inside the output directory -o {out}; a build never "
            "indexes its own artifacts",
            "precedence_step": 2,
        }
    for i in range(1, len(parts)):
        if _index_owned(parts[i:]) and _is_index_dir(root.joinpath(*parts[:i])):
            return {
                "included": False,
                "rule": "index_dir",
                "reason": f"Path is inside '{'/'.join(parts[:i])}', a repo2graph index "
                "(it holds agent/manifest.json); builds never index an index",
                "precedence_step": 2,
            }
    return None


def _diff_error(exc: ValueError, *index_dirs: Path | None) -> SystemExit:
    """`_corrupt_index` for the side whose file leads the message, else the error as it is."""
    for index_dir in index_dirs:
        if index_dir and str(exc).startswith(f"{index_dir}{os.sep}"):
            return _corrupt_index(index_dir, exc)
    return SystemExit(f"error: {exc}")


def cmd_diff(args: argparse.Namespace) -> int | None:
    """What changed structurally between two index directories or PR blast radius."""
    base_commit = getattr(args, "base_commit", None)
    pr_mode = getattr(args, "pr_mode", False)
    affected_tests = getattr(args, "affected_tests", False)

    if base_commit or pr_mode or affected_tests:
        from .graphdiff import (
            _reason_text,
            find_affected_tests,
            render_pr_summary_markdown,
            render_pr_summary_text,
        )

        repo_path = Path(getattr(args, "repo", "."))
        index_dir: Path | None = None
        if getattr(args, "to_dir", None):
            index_dir = Path(args.to_dir)
        elif getattr(args, "from_dir", None):
            index_dir = Path(args.from_dir)  # a lone index; a mistyped one is an error
        if index_dir is None and getattr(args, "out", None):
            index_dir = Path(args.out)
        if index_dir is None:
            index_dir = repo_path / ".r2g"

        _require_index(index_dir, "nodes.jsonl")
        _require_index(index_dir, "edges.jsonl")
        # Changed lines are matched to the index's symbols: an index older than the
        # edits puts an added function outside every symbol, flagging the whole file.
        stale = _warn_if_stale(index_dir)

        old_idx = (
            Path(args.from_dir)
            if (getattr(args, "from_dir", None) and getattr(args, "to_dir", None))
            else None
        )
        if old_idx is not None:  # a mistyped FROM must not read as an incomplete selection
            _require_index(old_idx, "nodes.jsonl")
            _require_index(old_idx, "edges.jsonl")

        try:
            pr_result = find_affected_tests(
                index_dir,
                base_commit=base_commit,
                repo_path=repo_path,
                old_index_dir=old_idx,
                max_hops=getattr(args, "affected_tests_max_hops", 100),
                min_confidence=getattr(args, "affected_tests_min_confidence", 0.0),
                follow_shadowed_builtins=getattr(
                    args, "affected_tests_follow_shadowed_builtins", False
                ),
            )
        except ValueError as exc:
            raise _diff_error(exc, index_dir, old_idx) from None
        if stale:  # a selection from an outdated index may miss tests: CI runs everything
            pr_result["truncated"] = True
            pr_result["incomplete_reason"] = "; ".join(
                r
                for r in (
                    pr_result.get("incomplete_reason"),
                    "the index is older than the working tree",
                )
                if r
            )

        if getattr(args, "github_step_summary", False):
            summary_md = render_pr_summary_markdown(pr_result)
            step_summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
            if step_summary_file:
                with open(step_summary_file, "a", encoding="utf-8") as f:
                    f.write(summary_md + "\n")
            elif affected_tests or args.format == "json":
                # stdout is the file list or JSON a CI step parses: keep the card off it.
                diagnostic(summary_md + "\n")
            else:
                _emit(summary_md)

        if affected_tests and args.format == "text" and not pr_mode:
            # CI pipes stdout straight into a test runner: keep it the bare
            # file list, and say an incomplete selection on stderr.
            if pr_result.get("truncated"):
                diagnostic(
                    "warning: this affected-test selection is incomplete "
                    f"({_reason_text(pr_result.get('incomplete_reason', ''))}); run the full suite "
                    "rather than only these files"
                )
            _emit(" ".join(pr_result["affected_tests"]))
        elif args.format == "json":
            _emit(json.dumps(pr_result, indent=2))
        else:
            _emit(render_pr_summary_text(pr_result))
        return 0

    if not getattr(args, "from_dir", None) or not getattr(args, "to_dir", None):
        raise SystemExit(
            "error: the following arguments are required: FROM, TO (or specify --base-commit / --pr-mode / --affected-tests)"
        )

    from .graphdiff import diff_indexes, render_text

    old, new = Path(args.from_dir), Path(args.to_dir)
    for index_dir in (old, new):
        _require_index(index_dir, "nodes.jsonl")
        _require_index(index_dir, "edges.jsonl")
    try:
        delta = diff_indexes(old, new)
    except ValueError as exc:
        raise _diff_error(exc, old, new) from None
    delta["confidence_changed_edges_count"] = len(delta["confidence_changed_edges"])
    if args.format == "json" and not args.include_confidence:
        delta["confidence_changed_edges"] = []
    if args.format == "json":
        _emit(json.dumps(delta, indent=2, default=str))
    else:
        _emit(
            f"graph diff: {old} -> {new}\n"
            + render_text(delta, limit=args.limit, show_confidence=args.include_confidence)
        )
    return 0


def cmd_explain_path(args: argparse.Namespace) -> int | None:
    from .discovery import explain_path
    from .parse import BuildConfig

    repo_path = Path(args.repo)
    if not repo_path.is_dir():
        raise SystemExit(f"error: repository directory does not exist: {repo_path}")

    args, applied = _with_repo_config(args, repo_path)
    config = BuildConfig(
        include_vendor=args.include_vendor,
        include_secrets=args.include_secrets,
        chunk_large_files=args.chunk_large_files,
        max_file_bytes=int(args.max_file_mb * 1_000_000),
        extra_exclude_dirs=args.extra_exclude_dirs or [],
        extra_secret_keywords=args.extra_secret_keywords or [],
        extra_secret_dirs=args.extra_secret_dirs or [],
    )
    res = explain_path(
        repo_path,
        args.path,
        config=config,
        include_globs=args.include or None,
        exclude_globs=_effective_exclude(args),
        repo_config=applied,
    )
    if res["rule"] not in ("outside_root", "not_found"):
        index_hit = _explain_index_dir(repo_path, res["relative_path"], getattr(args, "out", None))
        if index_hit is not None:
            res.update(index_hit)
    if getattr(args, "json", False):
        _emit(json.dumps(res, indent=2))
    else:
        status_str = "INCLUDED" if res["included"] else "EXCLUDED"
        if res.get("would_include"):
            status_str = "NOT ON DISK (would be INCLUDED)"
        elif res.get("directory"):
            status_str = "DIRECTORY (not excluded; its files are judged one by one)"
        elif res.get("exists") is False:
            status_str = "NOT ON DISK (would be EXCLUDED)"
        lines = [
            f"Path:            {res['path']}",
            f"Relative Path:   {res['relative_path']}",
            f"Decision:        {status_str}",
            f"Precedence Step: {res['precedence_step']}",
            f"Rule:            {res['rule']}",
            f"Reason:          {res['reason']}",
        ]
        _emit("\n".join(lines))
    return 0


def cmd_bug_report(args: argparse.Namespace) -> int:
    """Assemble a diagnostic bundle that is safe to paste into a public issue."""
    from .doctor import build_report, format_report

    report = build_report(
        Path(args.out),
        repo=getattr(args, "repo", None),
        category=getattr(args, "category", None),
        include_paths=getattr(args, "include_paths", False),
    )
    text = json.dumps(report, indent=2) if getattr(args, "json", False) else format_report(report)

    dest = getattr(args, "write", None)
    if dest:
        try:
            Path(dest).write_text(text + "\n", encoding="utf8", newline="\n")
        except OSError as exc:
            raise SystemExit(f"error: could not write {dest}: {exc}") from None
        _emit(f"wrote {dest}")
        _emit("Review it before posting -- it is yours to check, not ours to promise.")
    else:
        _emit(text)
    return 0


def cmd_index_status(args: argparse.Namespace) -> int:
    """Report what an index contains and whether it still matches the tree."""
    from .status import format_status, index_status

    try:
        report = index_status(Path(args.out), repo=getattr(args, "repo", None))
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise SystemExit(f"error: {exc}") from None
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"error: could not read the index at {args.out}: {exc}\n"
            f"       check it with `repo2graph doctor {shell_arg(args.out)}`"
        ) from None

    if getattr(args, "json", False):
        _emit(json.dumps(report, indent=2))
    else:
        _emit(format_status(report))

    if not report["index"]["intact"]:
        return 1
    # Only --check turns a stale index into a failure (a CI gate).
    if getattr(args, "check", False) and report["freshness"]["status"] != "current":
        return 1
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """Index the bundled demo repository and answer the five starter questions."""
    from .demo import run_demo

    try:
        run_demo(
            outdir=getattr(args, "out", None),
            keep=getattr(args, "keep", False),
            brief=not getattr(args, "full", False),
            emit=_emit,
        )
    except OSError as exc:
        # No writable temp directory, or a --out that cannot be used.
        raise SystemExit(
            f"error: the demo could not write its scratch repository: {exc}\n"
            "       pass a writable directory explicitly: repo2graph demo --out ./r2g-demo"
        ) from None
    return 0


def cmd_doctor(args: argparse.Namespace) -> int | None:
    from .doctor import run_doctor

    report = run_doctor(args.path)
    if getattr(args, "json", False):
        _emit(json.dumps(report.to_dict(), indent=2))
    else:
        _emit(report.format_text())
    return 0 if report.ok else 1


_COMPLETION_SETUP = {
    "bash": 'eval "$(register-python-argcomplete repo2graph)"\n',
    "zsh": 'autoload -U bashcompinit && bashcompinit\neval "$(register-python-argcomplete repo2graph)"\n',
    "fish": "register-python-argcomplete --shell fish repo2graph | source\n",
    # argcomplete 3.3+ writes PowerShell; add the line to $PROFILE to keep it.
    "powershell": "register-python-argcomplete --shell powershell repo2graph | Out-String | Invoke-Expression\n",
}


def cmd_completion(args: argparse.Namespace) -> int:
    """Print shell completion script or setup instructions."""
    import importlib.util

    shell = getattr(args, "shell", "bash")
    if importlib.util.find_spec("argcomplete") is None:
        diagnostic(
            'warning: argcomplete is not installed, so this script will not work yet; run: pip install "repo2graph[completion]"'
        )
    if shell in _COMPLETION_SETUP:
        _emit(
            f"# {'PowerShell' if shell == 'powershell' else shell.capitalize()} completion for repo2graph\n"
            '# Prerequisite: pip install "repo2graph[completion]"\n' + _COMPLETION_SETUP[shell]
        )
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    """Explain edges, nodes, or retrieval results."""
    outdir = Path(getattr(args, "out", ".r2g"))
    _require_index(outdir, "nodes.jsonl")
    try:
        return _explain(args, outdir)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise _corrupt_index(outdir, exc) from None


def _explain(args: argparse.Namespace, outdir: Path) -> int:
    from .explain import (
        explain_edge,
        explain_node,
        explain_retrieval,
        format_explain_edge,
        format_explain_node,
        format_explain_retrieval,
    )

    subcmd = getattr(args, "explain_cmd", None)
    is_json = getattr(args, "json", False)

    if subcmd == "edge":
        res = explain_edge(outdir, args.src, args.dst)
        _emit(json.dumps(res, indent=2) if is_json else format_explain_edge(res))
        return 0 if res.get("found") else 1
    if subcmd == "node":
        res = explain_node(outdir, args.node_id)
        _emit(json.dumps(res, indent=2) if is_json else format_explain_node(res))
        return 0 if res.get("found") else 1
    # `retrieval`: the explain subparsers are required, so nothing else reaches here.
    res = explain_retrieval(
        outdir,
        args.query,
        k=args.k,
        hops=args.hops,
        min_confidence=args.min_confidence,
        # Same query-time default as rag/query: never trace a `.env` they would not return.
        exclude_secrets=not args.include_secrets,
        extra_secret_keywords=args.extra_secret_keywords or None,
        extra_secret_dirs=args.extra_secret_dirs or None,
    )
    _emit(json.dumps(res, indent=2) if is_json else format_explain_retrieval(res))
    return 0
