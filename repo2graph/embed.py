"""Chunk vectors: build them, persist them as a real .npy, read them back.

Nothing here imports numpy or sentence-transformers at module scope, and the
reader/writer is deliberately stdlib-only: a machine that merely *queries* a
shipped index must not need the `rag` extra, or the zero-dependency promise
breaks for exactly the case vectors were added for. The file written is a
plain NPY v1.0 array (C-order, '<f4', 2-D), so `numpy.load` opens it.

Vectors are keyed on disk by chunk `id`, never by row index: chunks.jsonl is
rebuilt independently of `embed`, and a row-keyed file would silently point at
the wrong text after any rebuild. `query.Index` translates id -> current list
index at load time and drops ids the current chunks.jsonl no longer holds.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import struct
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from . import safeio
from .export import atomic_write
from .integrity import hide_userinfo
from .security import redact_content

# Small (384-dim), CPU-friendly, and the de-facto default for this kind of
# retrieval; it is also what lands in vectors.meta.json, so the mismatch guard
# always compares two resolved names and never against None.
DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_VIEWS = ("full", "compact")
QUANTIZATIONS = ("float32", "int8")
ANN_THRESHOLD = 50_000

#: The static-embedding default for `--embed-backend static`. A model2vec
#: distillation: a token -> vector table plus mean pooling, with **no
#: transformer forward pass**, so inference is numpy and the install needs no
#: torch. Measured on this machine: the `rag-static` extra is ~60 MB of
#: packages and this model is ~31 MB, against the several GB `rag` pulls on
#: Linux once torch brings the NVIDIA CUDA wheels.
#:
#: 256-dim against MiniLM's 384. It is a *different* model, not a cheaper way
#: to run the same one, so it must be expected to retrieve differently --
#: `benchmarks/real/README.md` records the dense result for MiniLM and that
#: number does not transfer. Re-measure before quoting one.
DEFAULT_STATIC_MODEL = "minishlab/potion-base-8M"

#: The backends `--embed-backend` accepts. `sentence-transformers` is the
#: default and is what every published vector number was measured with.
EMBED_BACKENDS = ("sentence-transformers", "static")

#: Recorded model ids are prefixed per backend, so `vectors.meta.json` carries
#: which backend wrote it and the existing mismatch guard refuses a cross-
#: backend reuse on its own. Without the prefix, pointing both backends at one
#: repo id would produce two incompatible vector sets under one name, and the
#: guard compares names.
STATIC_ID_PREFIX = "static:"

# Embedding is dominated by model forward passes; batching amortises the call
# overhead without holding the whole corpus in memory.
DEFAULT_BATCH = 64

VECTORS_FORMAT = "repo2graph/vectors-1"

_NPY_MAGIC = b"\x93NUMPY"
# NPY v1.0 pads the header with spaces so the data starts on a 64-byte boundary.
_NPY_ALIGN = 64
_NPY_DESCR = "<f4"
_NPY_INT8_DESCR = "|i1"
_FLOAT_BYTES = 4
_INT8_BYTES = 1


class Embedder(Protocol):
    """Anything that turns texts into vectors. sentence-transformers satisfies it."""

    def encode(self, texts: list[str]) -> list[list[float]]: ...


# ---------------------------------------------------------------- .npy ----


def _npy_header(rows: int, cols: int, descr: str = _NPY_DESCR) -> bytes:
    body = "{'descr': '" + descr + f"', 'fortran_order': False, 'shape': ({rows}, {cols}), }}"
    prefix = len(_NPY_MAGIC) + 2 + 2  # magic + version + uint16 length
    pad = -(prefix + len(body) + 1) % _NPY_ALIGN
    body = body + " " * pad + "\n"
    return _NPY_MAGIC + bytes((1, 0)) + struct.pack("<H", len(body)) + body.encode("latin1")


def _npy_write(
    path: Path,
    rows: list[list[float]] | list[list[int]],
    cols: int,
    descr: str = _NPY_DESCR,
) -> None:
    """Write `rows` (a list of equal-length sequences) as NPY v1.0.

    Opened "wb" with no encoding: a text-mode write on Windows rewrites every
    0x0A inside the binary payload and corrupts the file silently.
    """
    fmt = f"<{cols}b" if descr == _NPY_INT8_DESCR else f"<{cols}f"
    with atomic_write(path, "wb") as fh:
        fh.write(_npy_header(len(rows), cols, descr=descr))
        for row in rows:
            fh.write(struct.pack(fmt, *row))


def _npy_read(path: Path) -> tuple[list[list[float]], int]:
    """Read a 2-D C-order '<f4' NPY file; returns (rows, cols).

    Anything else -- a different dtype, Fortran order, a truncated header or a
    short payload -- is a ValueError, which load_vectors turns into "no
    vectors" rather than an exception in the middle of a query.
    """
    from .integrity import MAX_VECTORS_BYTES, read_bounded

    # Bounded: the index may have been built elsewhere, so its size is untrusted.
    raw = read_bounded(path, MAX_VECTORS_BYTES, what="vectors.npy")
    if len(raw) < 10 or not raw.startswith(_NPY_MAGIC):
        raise ValueError(f"{path}: not an .npy file")
    major = raw[6]
    if major == 1:
        hlen, start = struct.unpack("<H", raw[8:10])[0], 10
    elif major == 2:
        if len(raw) < 12:
            raise ValueError(f"{path}: truncated .npy header")
        hlen, start = struct.unpack("<I", raw[8:12])[0], 12
    else:
        raise ValueError(f"{path}: unsupported .npy version {major}")
    header = raw[start : start + hlen]
    if len(header) != hlen:
        raise ValueError(f"{path}: truncated .npy header")
    try:
        info = ast.literal_eval(header.decode("latin1").strip())
    except (ValueError, SyntaxError) as exc:
        raise ValueError(f"{path}: unreadable .npy header: {exc}") from None
    if not isinstance(info, dict):
        raise ValueError(f"{path}: unreadable .npy header")
    descr = info.get("descr")
    if descr not in (_NPY_DESCR, _NPY_INT8_DESCR) or info.get("fortran_order"):
        raise ValueError(f"{path}: expected a C-order {_NPY_DESCR} or {_NPY_INT8_DESCR} array")
    shape = info.get("shape")
    if (
        not isinstance(shape, tuple)
        or len(shape) != 2
        or not all(isinstance(n, int) and n >= 0 for n in shape)
    ):
        raise ValueError(f"{path}: expected a 2-D shape, got {shape!r}")
    nrows, cols = shape
    # A zero-width row needs zero payload bytes, so the truncation check below
    # cannot bound `nrows` and a 128-byte header could demand a trillion rows.
    if nrows and not cols:
        raise ValueError(f"{path}: zero-width rows in shape {shape!r}")
    item_bytes = _INT8_BYTES if descr == _NPY_INT8_DESCR else _FLOAT_BYTES
    unpack_fmt = f"<{cols}b" if descr == _NPY_INT8_DESCR else f"<{cols}f"
    body_at = start + hlen
    if len(raw) - body_at < nrows * cols * item_bytes:
        raise ValueError(f"{path}: truncated .npy payload")
    out: list[list[float]] = []
    for r in range(nrows):
        off = body_at + r * cols * item_bytes
        out.append([float(x) for x in struct.unpack_from(unpack_fmt, raw, off)])
    return out, cols


# ------------------------------------------------------------ metadata ----


def meta_path(path: str | Path) -> Path:
    """'.../vectors.npy' -> '.../vectors.meta.json' (a sibling, same stem)."""
    p = Path(path)
    return p.with_name(p.stem + ".meta.json")


def embed_text(
    chunk: str | Mapping[str, Any],
    view: str = "full",
    compact_body_lines: int = 20,
) -> str:
    """Return the text to embed for `chunk` under `view` ('full' or 'compact')."""
    if isinstance(chunk, str):
        text = chunk
    else:
        text = chunk.get("text") or ""
    if view != "compact" or not text:
        return text
    lines = text.split("\n")
    header: list[str] = []
    body: list[str] = []
    in_header = True
    for ln in lines:
        if in_header and ln.startswith("# "):
            header.append(ln)
        else:
            in_header = False
            body.append(ln)
    if len(body) <= compact_body_lines:
        return text
    return "\n".join(header + body[:compact_body_lines])


def text_hash(chunk: str | Mapping[str, Any], view: str = "full") -> str:
    """sha256 of a chunk's embedded text. A chunk's vector depends on nothing else, so
    this is a sound reuse key even when the surrounding graph changed."""
    text = embed_text(chunk, view=view)
    return hashlib.sha256(text.encode("utf8", "surrogateescape")).hexdigest()


def model_id_of(embedder: Any) -> str:
    """A stable identity for whatever produced an index's vectors."""
    for attr in ("model_id", "name_or_path"):
        value = getattr(embedder, attr, None)
        if isinstance(value, str) and value:
            return value
    return f"{type(embedder).__module__}.{type(embedder).__qualname__}"


def dim_of(embedder: Any, probe: str = "dimension probe") -> int:
    """The width of an embedder's output, without assuming an attribute."""
    value = getattr(embedder, "dim", None)
    if isinstance(value, int) and value > 0:
        return value
    encoded = list(embedder.encode([probe]))
    return len(encoded[0]) if encoded else 0


# ------------------------------------------------------------ building ----


def _truncate_and_norm(vec: Sequence[float], dim: int) -> list[float]:
    """Matryoshka-style prefix truncation + L2 normalization."""
    sub = [float(x) for x in vec[:dim]]
    norm = math.sqrt(sum(x * x for x in sub))
    if norm > 0.0:
        return [x / norm for x in sub]
    return sub


def build_vectors(
    chunks: Iterable[dict[str, Any]],
    embedder: Any,
    batch: int = DEFAULT_BATCH,
    reuse: dict[str, list[float]] | None = None,
    view: str = "full",
    dim_truncate: int = 0,
) -> dict[str, list[float]]:
    """{chunk id: vector} for every chunk, embedding in batches.

    `reuse` is an optional {chunk id: vector} of vectors already known to be
    current (see cli.cmd_embed); those chunks are never handed to the embedder.
    """
    reuse = reuse or {}
    out: dict[str, list[float]] = {}
    todo = []
    for c in chunks:
        cid = c.get("id")
        if not cid:
            continue
        known = reuse.get(cid)
        if known is not None:
            vec = [float(x) for x in known]
            if dim_truncate > 0 and len(vec) > dim_truncate:
                vec = _truncate_and_norm(vec, dim_truncate)
            out[cid] = vec
        else:
            todo.append(c)
    step = max(1, int(batch))
    for i in range(0, len(todo), step):
        part = todo[i : i + step]
        encoded = list(embedder.encode([embed_text(c, view=view) for c in part]))
        if len(encoded) != len(part):
            raise EmbeddingError(f"embedder returned {len(encoded)} vectors for {len(part)} texts")
        for c, raw_vec in zip(part, encoded, strict=True):
            vec = [float(x) for x in raw_vec]
            if dim_truncate > 0 and len(vec) > dim_truncate:
                vec = _truncate_and_norm(vec, dim_truncate)
            out[c["id"]] = vec
    return out


def _quantize_int8(rows: list[list[float]]) -> tuple[list[list[int]], list[float]]:
    """Quantize float32 rows to symmetric int8 [-127, 127] with per-row scale."""
    qrows: list[list[int]] = []
    scales: list[float] = []
    for row in rows:
        peak = max((abs(x) for x in row), default=0.0)
        scale = (peak / 127.0) if peak > 0.0 else 1.0
        qrows.append([max(-127, min(127, round(x / scale))) for x in row])
        scales.append(scale)
    return qrows, scales


def write_vectors(
    path: str | Path,
    vectors: dict[str, list[float]],
    model_id: str,
    dim: int,
    chunk_ids: Iterable[str],
    text_hashes: Iterable[str] | None = None,
    build_id: str | None = None,
    quantization: str = "float32",
    embed_view: str = "full",
    dim_truncate: int = 0,
) -> int:
    """Write vectors.npy plus its sibling vectors.meta.json; return the count.

    Row order is `chunk_ids` order, which is chunks.jsonl order, so re-running
    `embed` over an unchanged index reproduces the file byte for byte.

    `build_id` is the manifest build_id for the index these vectors were built
    against; stored so `verify_artifacts` and `doctor` can detect when a rebuild
    has produced a new manifest build_id but `embed` has not been re-run.
    """
    if quantization not in QUANTIZATIONS:
        raise ValueError(f"unknown quantization {quantization!r}; choose from {QUANTIZATIONS}")
    p = Path(path)
    # An ANN sidecar belongs to the vectors being replaced.
    p.with_suffix(".usearch").unlink(missing_ok=True)
    ids = list(chunk_ids)
    hashes = list(text_hashes) if text_hashes is not None else [""] * len(ids)
    if len(hashes) != len(ids):
        raise ValueError("text_hashes must line up with chunk_ids")
    keep = [(cid, h) for cid, h in zip(ids, hashes, strict=True) if cid in vectors]
    rows = []
    for cid, _h in keep:
        vec = [float(x) for x in vectors[cid]]
        if len(vec) != dim:
            raise EmbeddingError(f"chunk {cid} has width {len(vec)}, expected {dim}")
        rows.append(vec)
    meta: dict[str, Any] = {
        "format": VECTORS_FORMAT,
        "model_id": model_id,
        "dim": int(dim),
        "count": len(rows),
        "chunk_ids": [cid for cid, _h in keep],
        "text_hashes": [h for _cid, h in keep],
    }
    if quantization == "int8":
        qrows, scales = _quantize_int8(rows)
        _npy_write(p, qrows, dim, descr=_NPY_INT8_DESCR)
        meta["quantization"] = "int8"
        meta["scales"] = scales
    else:
        _npy_write(p, rows, dim, descr=_NPY_DESCR)
    if dim_truncate:
        meta["dim_truncate"] = dim_truncate
    if embed_view != "full":
        meta["embed_view"] = embed_view
    if build_id:
        meta["build_id"] = build_id
    with atomic_write(meta_path(path), "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(meta, indent=2) + "\n")
    return len(rows)


def load_vectors(path: str | Path) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Inverse of write_vectors: ({chunk id: vector}, meta).

    Raises ValueError/OSError on anything malformed; callers that must not fail
    (query.Index) catch both and fall back to BM25.
    """
    from .integrity import MAX_METADATA_BYTES, read_bounded

    path = Path(path)
    if path.is_symlink() or meta_path(path).is_symlink():
        raise ValueError(f"Refusing to load symlinked vectors artifact: {path}")

    # Bounded: the sidecar is read before the (also bounded) array.
    meta = safeio.loads(
        read_bounded(meta_path(path), MAX_METADATA_BYTES, what="vectors.meta.json").decode(
            "utf8", "replace"
        )
    )
    if not isinstance(meta, dict):
        raise ValueError(f"{meta_path(path)}: expected a JSON object")
    # An absent or unknown format marker is refused: a pair we do not understand
    # would yield plausible, wrong rankings rather than an error. BM25 is the floor.
    fmt = meta.get("format")
    if fmt != VECTORS_FORMAT:
        raise ValueError(f"{meta_path(path)}: format is {fmt!r}, expected {VECTORS_FORMAT!r}")
    dim = meta.get("dim")
    if not isinstance(dim, int) or dim <= 0:
        raise ValueError(f"{meta_path(path)}: invalid dim: {dim}")
    ids = meta.get("chunk_ids")
    if not isinstance(ids, list):
        raise ValueError(f"{meta_path(path)}: chunk_ids is missing")
    count = meta.get("count")
    if isinstance(count, int) and count != len(ids):
        raise ValueError(f"{meta_path(path)}: count {count} does not match {len(ids)} chunk ids")
    rows, cols = _npy_read(path)
    if len(rows) != len(ids):
        raise ValueError(f"{path}: {len(rows)} rows for {len(ids)} chunk ids")
    if rows and dim != cols:
        raise ValueError(f"{path}: rows are {cols} wide, meta says {dim}")
    if meta.get("quantization") == "int8":
        scales = meta.get("scales")
        if not isinstance(scales, list) or len(scales) != len(rows):
            raise ValueError(f"{meta_path(path)}: int8 quantization missing matching scales")
        if not all(type(s) in (int, float) and 0 < s < math.inf for s in scales):
            raise ValueError(f"{meta_path(path)}: scales must be positive numbers")
        rows = [[x * float(s) for x in row] for row, s in zip(rows, scales, strict=True)]
    return dict(zip(ids, rows, strict=True)), meta


def write_ann_index(
    npy_path: str | Path,
    vectors: dict[str, list[float]],
    chunk_ids: Iterable[str],
    dim: int,
    *,
    force: bool = False,
) -> Path | None:
    """Optionally build a usearch HNSW sidecar (`vectors.usearch`) when `rag-ann` is installed.

    Key `i` is the vector of `chunk_ids[i]` in vectors.meta.json.
    """
    ids = [cid for cid in chunk_ids if cid in vectors]
    if not force and len(ids) <= ANN_THRESHOLD:
        return None
    try:
        import numpy as np
        from usearch.index import Index as UsearchIndex
    except ImportError:
        return None
    out_path = Path(npy_path).with_suffix(".usearch")
    index = UsearchIndex(ndim=dim, metric="cos", dtype="f32")
    keys = np.arange(len(ids), dtype=np.uint64)
    mat = np.asarray([vectors[cid] for cid in ids], dtype=np.float32)
    index.add(keys, mat)
    with atomic_write(out_path, "wb") as fh:
        fh.write(index.save())
    return out_path


# ----------------------------------------------------------- embedders ----


class EmbeddingError(RuntimeError, ValueError):
    """A model that would not load or encode, or whose vectors do not fit."""


def _model_error(what: str, exc: Exception) -> EmbeddingError:
    """A third-party loading or encoding failure as one line, without credentials."""
    detail = redact_content(hide_userinfo(f"{type(exc).__name__}: {exc}"))[0]
    return EmbeddingError(f"{what}: {' '.join(detail.split())[:400]}")


class _SentenceTransformerEmbedder:
    """Adapter: sentence-transformers' ndarray output -> plain float lists."""

    def __init__(self, model: Any, model_id: str) -> None:
        self._model = model
        self.model_id = model_id

    def encode(self, texts: Iterable[str]) -> list[list[float]]:
        try:
            encoded = self._model.encode(list(texts))
            return [[float(x) for x in vec] for vec in encoded]
        except Exception as exc:  # third-party model: anything can fail
            raise _model_error(f"could not embed with {self.model_id}", exc) from exc


def default_embedder(name: str | None = None) -> _SentenceTransformerEmbedder:
    """Load `name` (default DEFAULT_MODEL) through sentence-transformers.

    The import is deliberately here and not at module scope: `repo2graph.embed`
    must import on a bare install, and only this function needs the extra.
    """
    model_id = name or DEFAULT_MODEL
    repo_id, revision = split_model_spec(model_id)
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise RuntimeError(
            'embedding needs the optional `rag` extra: pip install "repo2graph[rag]"'
        ) from None
    try:
        st = (
            SentenceTransformer(repo_id, revision=revision)
            if revision
            else SentenceTransformer(repo_id)
        )
    except Exception as exc:  # offline, misspelled name, corrupt download
        raise _model_error(f"could not load embedding model {model_id}", exc) from exc
    return _SentenceTransformerEmbedder(st, model_id)


def split_model_spec(spec: str) -> tuple[str, str | None]:
    """`"org/model@<commit>"` -> `("org/model", "<commit>")`; no `@` -> no revision.

    A revision pins the download to one Hugging Face commit (#452). It stays
    part of the model id recorded in `vectors.meta.json`, so the query side's
    model check refuses any other revision of the same model.
    """
    repo_id, sep, revision = spec.rpartition("@")
    if not sep or not repo_id or not revision or "/" in revision:
        return spec, None
    return repo_id, revision


class _StaticEmbedder(_SentenceTransformerEmbedder):
    """Adapter: model2vec's `StaticModel` -> plain float lists (same `encode` shape)."""


def static_embedder(name: str | None = None) -> _StaticEmbedder:
    """Load a model2vec static model: dense retrieval without torch.

    The import is function-local for the same reason `default_embedder`'s is:
    `repo2graph.embed` has to import on a bare install, and only this function
    needs the extra.
    """
    spec = name or DEFAULT_STATIC_MODEL
    repo_id, revision = split_model_spec(spec)
    try:
        from model2vec import StaticModel
    except ImportError:
        raise RuntimeError(
            "static embedding needs the optional `rag-static` extra: "
            'pip install "repo2graph[rag-static]"'
        ) from None
    try:
        if revision:
            # `from_pretrained` takes no `revision`, so the pin is honoured by
            # loading a local snapshot of that commit (huggingface_hub ships with
            # model2vec).
            from huggingface_hub import snapshot_download

            local = snapshot_download(repo_id=repo_id, revision=revision)
            model = StaticModel.from_pretrained(local)
        else:
            model = StaticModel.from_pretrained(repo_id)
    except Exception as exc:  # offline, misspelled name, corrupt download
        raise _model_error(f"could not load embedding model {spec}", exc) from exc
    return _StaticEmbedder(model, f"{STATIC_ID_PREFIX}{spec}")


def backend_for(backend: str | None, recorded: object = None) -> str:
    """The backend `make_embedder` uses: the one asked for, else static when the
    index's recorded model id says so (a non-string id is ignored), else the default."""
    if backend is None and isinstance(recorded, str) and recorded.startswith(STATIC_ID_PREFIX):
        return "static"
    return backend or EMBED_BACKENDS[0]


def make_embedder(
    name: str | None = None, backend: str | None = None, recorded: object = None
) -> Embedder:
    """The embedder for `backend`, defaulting to sentence-transformers.

    One entry point so the four call sites do not each grow a branch, and so
    adding a backend is a case here rather than an edit at every caller.

    `recorded` is the `model_id` an index's `vectors.meta.json` carries. With
    no `backend` given it picks the backend only: vectors written by
    `--embed-backend static` are queried with the static backend, not refused
    for want of the `rag` extra. Never the model: an index is untrusted input,
    and the model it names is checked against (fuse_ok), not downloaded.

    Raises:
        ValueError: `backend` is not one of `EMBED_BACKENDS`.
        RuntimeError: the chosen backend's extra is not installed.
    """
    backend = backend_for(backend, recorded)
    if backend not in EMBED_BACKENDS:
        raise ValueError(
            f"unknown embed backend {backend!r}; choose from {', '.join(EMBED_BACKENDS)}"
        )
    if backend == "static":
        return static_embedder(name)
    return default_embedder(name)


# --- Opt-in cross-encoder reranking of first-stage candidates (#381).

#: A small MS MARCO cross-encoder (~90 MB). Pin a commit with `name@<sha>`.
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
#: How many first-stage candidates the cross-encoder re-orders.
CROSS_ENCODER_CANDIDATES = 50
#: Characters of each chunk it reads; the model's 512-token window truncates the rest.
RERANK_TEXT_CHARS = 2_000


class Reranker(Protocol):
    """Scores (query, text) pairs jointly; higher means more relevant."""

    model_id: str

    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]: ...


class _CrossEncoderReranker:
    def __init__(self, model: Any, model_id: str) -> None:
        self.model = model
        self.model_id = model_id

    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        return [float(x) for x in self.model.predict([(query, t) for t in texts])]


def default_reranker(name: str | None = None) -> Reranker:
    """Load a sentence-transformers CrossEncoder, or raise RuntimeError saying why."""

    spec = name or DEFAULT_RERANK_MODEL
    repo_id, revision = split_model_spec(spec)
    try:
        from sentence_transformers import CrossEncoder
    except ImportError as exc:
        raise RuntimeError(
            "reranking needs the `rag` extra: pip install 'repo2graph[rag]'"
        ) from exc
    kwargs = {"revision": revision} if revision else {}
    try:
        model = CrossEncoder(repo_id, **kwargs)
    except Exception as exc:  # any load failure (network, disk, format) is reported, never fatal
        raise RuntimeError(f"could not load reranker {spec}: {type(exc).__name__}: {exc}") from exc
    return _CrossEncoderReranker(model, spec)


def rerank(
    query: str,
    ranked: list[tuple[float, int]],
    text_of: Callable[[int], str],
    reranker: Reranker,
    limit: int = CROSS_ENCODER_CANDIDATES,
) -> tuple[list[tuple[float, int]], str]:
    """Re-order the top `limit` of `ranked` by `reranker`; `(ranked, reason)`.

    `ranked` is `(score, chunk_index)` in descending score order. On success
    `reason` is empty; on any failure the input comes back unchanged with the
    reason, for the caller to report.
    """
    head = ranked[:limit]
    if len(head) < 2:
        return ranked, ""
    try:
        scores = list(reranker.score(query, [text_of(i)[:RERANK_TEXT_CHARS] for _, i in head]))
    except Exception as exc:  # noqa: BLE001 - a failing reranker degrades to the first-stage order, loudly
        return ranked, f"{type(exc).__name__}: {exc}"
    if len(scores) != len(head):
        return ranked, f"reranker returned {len(scores)} scores for {len(head)} candidates"
    if not all(isinstance(s, (int, float)) and math.isfinite(s) for s in scores):
        return ranked, "reranker returned a non-finite score"
    order = sorted(range(len(head)), key=lambda p: (-scores[p], p))
    values = [s for s, _ in head]
    return [(values[r], head[p][1]) for r, p in enumerate(order)] + ranked[limit:], ""
