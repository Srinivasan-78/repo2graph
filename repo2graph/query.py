"""Graph-aware retrieval over a built index: lexical seeds + k-hop expansion."""

from __future__ import annotations

import functools
import json
import math
import re
import sys
import time
import unicodedata
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from . import safeio
from .edgemeta import is_test_path
from .embed import CROSS_ENCODER_CANDIDATES, Reranker
from .embed import rerank as _rerank
from .events import shell_arg
from .export import atomic_write, md_name
from .export import path as artifact_path
from .export import paths as artifact_paths
from .integrity import MAX_JSONL_LINE_BYTES, _iter_raw_lines
from .security import (
    SECRET_CONFIG_EXTS,
    SECRET_DIR_NAMES,
    SECRET_EXACT_NAMES,
    SECRET_EXTS,
    SECRET_KEYWORDS,
    SECRET_WORD_RE,
    _is_secret_path,
    redact_content,
)
from .store import GraphStore, MemoryGraphStore, SqliteGraphStore

if TYPE_CHECKING:
    # Type-only: runtime uses of `embed` are lazy, so a query-only install never
    # needs the `rag` extra.
    from .embed import Embedder


__all__ = [
    "BM25_FORMAT",
    "CALLEE_EDGE_DIRS",
    "CALLER_EDGE_DIRS",
    "SECRET_CONFIG_EXTS",
    "SECRET_DIR_NAMES",
    "SECRET_EXACT_NAMES",
    "SECRET_EXTS",
    "SECRET_KEYWORDS",
    "SECRET_WORD_RE",
    "SUPPORTED_INDEX_FORMATS",
    "Index",
    "_is_secret_path",
    "asks_about_tests",
    "classify_query",
    "edge_dirs_for",
    "format_pack",
    "is_lexical_weak",
    "is_test_path",
    "read_jsonl",
    "rrf_weights_for",
    "tokenize",
    "write_bm25",
]

SUPPORTED_INDEX_FORMATS = frozenset({"repo2graph/1"})


def check_index_format(manifest: dict[str, Any]) -> None:
    """ValueError when this version cannot read the index `manifest` describes."""
    fmt = manifest.get("format")
    if fmt and fmt not in SUPPORTED_INDEX_FORMATS:
        raise ValueError(
            f"Unsupported index format: '{fmt}'. Expected one of: {sorted(SUPPORTED_INDEX_FORMATS)}"
        )


# A JSONL record as read off disk. The files are hand-editable, so values are
# whatever the file holds -- hence `.get(...) or <default>` throughout.
Record = dict[str, Any]
# A Sequence, so a numpy row satisfies it without conversion.
Vector = Sequence[float]
_T = TypeVar("_T")
# BM25 term -> [(chunk position, count in that chunk)].
Postings = dict[str, list[tuple[int, int]]]


def _redact_once(text: str, path: str) -> str | None:
    """`text` redacted, or None when it holds nothing to redact."""
    red, n = redact_content(text, path=path)
    return red if n else None


# Serve-time redaction re-ran on every packed chunk of every query (94% of query
# CPU). It is a pure function of the text, so a memo keyed on the exact text is
# safe. Bounded by count and size: 2048 chunks of up to 8 K chars, plus 32
# rejoined split symbols of up to 256 K, so at most 24 M chars of keys (an
# unredacted value is the key itself; a redacted one at most doubles that).
_SERVED_MEMO_MAX_CHARS = 8192
_SERVED_MEMO_MAX_LARGE_CHARS = 262_144
_redact_small = functools.lru_cache(maxsize=2048)(_redact_once)
_redact_large = functools.lru_cache(maxsize=32)(_redact_once)


def _redact_served(text: str, path: str = "") -> str | None:
    """`_redact_once`, memoised for texts within the size bounds above."""
    if len(text) <= _SERVED_MEMO_MAX_CHARS:
        return _redact_small(text, path)
    if len(text) <= _SERVED_MEMO_MAX_LARGE_CHARS:
        return _redact_large(text, path)
    return _redact_once(text, path)


# Unicode-aware (`[^\W\d]` is a letter or `_`): `数据处理`, `café_ouvert` are identifiers too.
# `\w` leaves out combining marks (Devanagari and Tamil vowel signs), so add them.
_MARKS = "".join(c for c in map(chr, range(0x300, 0x20000)) if unicodedata.category(c)[0] == "M")
TOKEN_RE = re.compile(rf"[^\W\d][\w{_MARKS}]+")
# IDENT_RE permits single-character identifiers (e.g. generic type params).
IDENT_RE = re.compile(rf"[^\W\d][\w{_MARKS}]*")
_QUALIFIED_RE = re.compile(r"(?<!\w)[A-Za-z_]\w*(?:(?:\.|::)[A-Za-z_]\w*)+")
# An HTTP route named in a question ("GET /users/{uid}"), matched against the
# `route:<METHOD> <path>` nodes `--framework-edges` writes (derived.py).
_ROUTE_RE = re.compile(r"(?:\b([A-Za-z]+)\s+)?(/[^\s?#'\"`]*)")
# bindings.HTTP_METHODS' values, plus Django's `ANY`; "" is a method-less route.
_ROUTE_METHODS = (*"GET POST PUT PATCH DELETE HEAD OPTIONS TRACE WS ANY".split(), "")
QUALNAME_SEP_RE = re.compile(r"::|\.")
SUBTOKEN_RE = re.compile(r"_|(?<=[a-z0-9])(?=[A-Z])")

# BM25 scoring constants: term frequency saturation (K1), length normalization (B).
BM25_K1 = 1.5
BM25_B = 0.75
BM25_AVG_LEN = 400.0

# Exact identifier match multiplier.
IDENT_BOOST = 2.5

# Reciprocal rank fusion: 1/(RRF_K + rank_bm25) + 1/(RRF_K + rank_vec).
RRF_K = 60
RRF_CANDIDATES = 50

# --- Answerability re-ranking of pack_context's seed candidates --------------
#
# A container chunk (a class, a file residual) matches much of any question
# about its contents yet holds no member body -- the chunker cuts those out --
# and on `benchmarks/real/` containers took 54% of pack tokens. A penalty, not
# exclusion: for "where is class X defined" the container is the answer.
CONTAINER_SEED_PENALTY = 0.15
# ...applied only to containers big enough to crowd bodies out of the budget; a
# cheap residual such as the demo's 91-token `app/store.py` stays (test_demo.py).
CONTAINER_PENALTY_MIN_TOKENS = 200

# Boost a chunk whose declared name shares content words with the question
# (subtoken overlap, unlike `_boost_identifiers`' exact match), capped at two
# matching terms so a long qualname cannot accumulate an unbounded bonus.
NAME_TERM_BOOST = 2.0
NAME_TERM_CAP = 2

# How deep the re-rank reaches: a tie-break among plausible candidates, not a
# way to haul a chunk up from rank 400 on a name match.
RERANK_CANDIDATES = 120

# Question words carry no evidence about which definition answers a question,
# and several ("get", "set") collide with common method names.
QUERY_STOPWORDS = frozenset(
    """a an and are as at be by can do does for from get has have how in into is it its
    make not of on or out set should that the their them then there these this to up
    use used uses using was what when where which who why will with would you your""".split()
)

# The frame a question opens with ("how does", "where is"), which names no code.
# Only the frame goes (#382): inside the body even "from" or "an" can be the
# evidence, and a general stopword list lost answers.
_QUESTION_FRAME_RE = re.compile(
    r"^\s*(?:how|what|where|which|why|when|who|whose)"
    r"(?:\s+(?:do|does|did|is|are|was|were|can|could|should|would|will|has|have|had))?\b",
    re.I,
)


def strip_question_frame(query: str) -> str:
    """`query` without its leading question frame, or unchanged if that is all it is."""
    rest = _QUESTION_FRAME_RE.sub("", query, count=1).rstrip(" ?")
    return rest if TOKEN_RE.search(rest) else query


# Query-side suffix rules: (suffix, replacements), e.g. "validation" ->
# "validate". Variants are added beside the original term, and only when the
# index vocabulary has them.
_STEM_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ation", ("ate",)),
    ("ied", ("y",)),
    ("ing", ("", "e")),
    ("ed", ("", "e")),
    ("es", ("", "e")),
    ("s", ("",)),
)
STEM_VARIANT_WEIGHT = 0.5


def stem_variants(term: str) -> list[str]:
    """Light, query-only stems of `term`. Never applied to the index side."""
    out: list[str] = []
    for suffix, repls in _STEM_RULES:
        if len(term) > len(suffix) + 3 and term.endswith(suffix) and not term.endswith("ss"):
            base = term[: -len(suffix)]
            out.extend(base + r for r in repls if base + r != term)
            if suffix in ("ing", "ed") and _doubled(base):
                out.append(base[:-1])  # "formatted" -> "format"
            break
    return out


# Files nobody wrote by hand: bundles, code generators' output, lock files.
_MACHINE_WRITTEN_RE = re.compile(
    r"(?:^|/)(?:__generated__|generated|node_modules|third_party|vendor|dist)/"
    r"|[._-]generated\.|\.min\.(?:js|css)$|_pb2(?:_grpc)?\.py$|\.pb\.go$"
    r"|\.lock$|(?:^|/)(?:package-lock|composer\.lock|npm-shrinkwrap)\.?\w*$",
    re.I,
)

# A question's "links" should find the code's `link`, and "dispatched" its
# `dispatch`. Other forms count for less than the word itself.
WORD_FORM_WEIGHT = 0.3
MAX_WORD_FORMS = 6
# "keep" should also find `set_keepalive`, as grep would.
INNER_WORD_WEIGHT = 0.5
MAX_INNER_WORDS = 64
# Query words given an inner-word pass: each one is a scan of the vocabulary.
MAX_INNER_TERMS = 12
# A chunk with more of the question's different words beats one repeating a few.
COVERAGE_WEIGHT = 0.5
# Chunks over this many terms are scaled down: one big one costs several small ones.
COMPACT_TERMS = 150
_ENDINGS = (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""))


def _doubled(base: str) -> bool:
    """`base` ends in a doubled consonant a suffix added ("formatt", "stopp")."""
    return len(base) >= 4 and base[-1] == base[-2] and base[-1] not in "aeioufslz"


def word_form(term: str) -> str:
    """What different forms of one word share."""
    for ending, instead in _ENDINGS:
        if term.endswith(ending) and len(term) - len(ending) >= 3:
            base = term[: -len(ending)]
            if ending in ("ing", "ed") and _doubled(base):
                base = base[:-1]
            return base + instead
    return term


# Which directions of an edge are useful when expanding from a node.
DEFAULT_EDGE_DIRS = {
    "CALLS": ("out", "in"),
    "DEFINES": ("in",),
    "INHERITS": ("out",),
    "IMPORTS": ("out",),
    # `--framework-edges` only. The route node is a ROUTES_TO edge's source, so
    # "in" from a handler names the endpoint that reaches it.
    "ROUTES_TO": ("in",),
    "INJECTS": ("out",),
    "MODELS": ("out", "in"),
    # USES_FIXTURE is left out on purpose, like TESTS below: it is test wiring.
    # Ask for it with `edge_types`.
}
DEFAULT_EDGE_TYPES = frozenset(DEFAULT_EDGE_DIRS)
# Edge types whose `confidence` can fall below 1.0 (an ambiguous name split
# across candidates). TESTS is deliberately absent from DEFAULT_EDGE_DIRS:
# following it by default would change every pack; pass it in `edge_types`.
CONFIDENCE_GATED_EDGE_TYPES = frozenset({"CALLS", "TESTS"})

# "Follow every direction of every type": expand() treats a missing entry as no
# filter. retrieve() passes it so DEFAULT_EDGE_DIRS can never narrow `query`.
ALL_EDGE_DIRS: dict[str, tuple[str, ...]] = {}

# Direction filters per question shape: with `per_hop` slots to fill, walking
# CALLS both ways let the wrong direction crowd out the asked-for one. DEFINES
# stays "in" (orientation to the enclosing file/class); IMPORTS flips with it.
CALLER_EDGE_DIRS: dict[str, tuple[str, ...]] = {
    "CALLS": ("in",),
    "DEFINES": ("in",),
    "INHERITS": ("in",),
    "IMPORTS": ("in",),
}
CALLEE_EDGE_DIRS: dict[str, tuple[str, ...]] = {
    "CALLS": ("out",),
    "DEFINES": ("in",),
    "INHERITS": ("out",),
    "IMPORTS": ("out",),
}

# Phrases that name a direction, matched against the lowered query.
_CALLEE_PATTERNS = (
    r"\bcallees?\s+of\b",
    r"\bdoes\s+\w+\s+(?:call|use|invoke|depend\s+on)\b",
    r"\bwhat\s+does\s+.+\s+(?:call|use|invoke|depend\s+on)\b",
    r"\b(?:call|use|invoke)s?\s+what\b",
)
_CALLER_PATTERNS = (
    r"\bcallers?\s+of\b",
    r"\b(?:what|who|which)\s+(?:\w+\s+){0,3}?(?:calls?|uses?|invokes?|imports?|references?)\b",
    r"\bwhere\s+is\s+.+\s+(?:used|called|invoked|referenced)\b",
    r"\bused\s+by\b",
    r"\bdepends?\s+on\s+\w+\b",
)
_TRACE_PATTERNS = (
    r"\btrace\b",
    r"\bflows?\s+(?:from|through|to)\b",
    r"\bfrom\s+.+\s+to\s+.+\b",
    r"\bend\s+to\s+end\b",
)
# Asking *about* the tests, which switches the test-seed demotion off.
_TEST_PATTERNS = (
    r"\btests?\b",
    r"\bspecs?\b",
    r"\btested\b",
    r"\btest\s+coverage\b",
    r"\bunit\s+test",
)

# Tests name behaviour in the question's own words and so tie with the source
# they exercise. A deliberately mild tie-breaker: a test loses a near-tie to
# real source but is never buried when it is the best answer by a distance.
TEST_SEED_PENALTY = 0.6
MACHINE_SEED_PENALTY = 0.15


def classify_query(query: str) -> str:
    """What shape of answer the question asks for.

    Returns one of `"callers"`, `"callees"`, `"tests"`, `"trace"` or `"concept"`
    (the default, which narrows nothing). Callee phrasings are tested first:
    "what are the callees of X" contains "call".
    """
    q = " ".join((query or "").lower().split())
    if not q:
        return "concept"
    for pat in _CALLEE_PATTERNS:
        if re.search(pat, q):
            return "callees"
    for pat in _CALLER_PATTERNS:
        if re.search(pat, q):
            return "callers"
    for pat in _TEST_PATTERNS:
        if re.search(pat, q):
            return "tests"
    for pat in _TRACE_PATTERNS:
        if re.search(pat, q):
            return "trace"
    return "concept"


def asks_about_tests(query: str) -> bool:
    """Whether the question is asking *about* the tests.

    Independent of `classify_query`: "which tests use the parser" is both a
    caller question and a tests question, and needs the caller filter *and* the
    test seeds left alone.
    """
    q = " ".join((query or "").lower().split())
    return bool(q) and any(re.search(pat, q) for pat in _TEST_PATTERNS)


# Named expansion policies for pack_context (#289): (edge types, per-type
# directions, CALLS confidence floor); None means "the default". CO_CHANGE is
# only followed when a preset or caller names it.
EXPANSION_PRESETS: dict[
    str, tuple[frozenset[str] | None, dict[str, tuple[str, ...]] | None, float | None]
] = {
    "rag-default": (None, None, None),
    # Where does this go and what does it use: calls and imports both ways.
    "navigation": (
        frozenset({"CALLS", "IMPORTS"}),
        {"CALLS": ("out", "in"), "IMPORTS": ("out", "in")},
        1.0,
    ),
    # What depends on this. DEFINES-in climbs from a symbol to its file, where
    # CO_CHANGE edges live, so hops >= 2 reaches them.
    "impact-analysis": (
        frozenset({"CALLS", "IMPORTS", "INHERITS", "DEFINES", "CO_CHANGE"}),
        {
            "CALLS": ("in",),
            "IMPORTS": ("in",),
            "INHERITS": ("in",),
            "DEFINES": ("in",),
            "CO_CHANGE": ("out", "in"),
        },
        None,
    ),
    # Only edges the resolver was certain of; never history-derived ones.
    "strict": (frozenset(DEFAULT_EDGE_DIRS), dict(DEFAULT_EDGE_DIRS), 1.0),
}


def edge_dirs_for(shape: str) -> dict[str, tuple[str, ...]] | None:
    """The traversal filter a question shape implies, or None to keep the default."""
    if shape == "callers":
        return CALLER_EDGE_DIRS
    # A trace follows a request forward: callers would crowd out the next hop.
    if shape in ("callees", "trace"):
        return CALLEE_EDGE_DIRS
    return None


def rrf_weights_for(shape: str) -> tuple[float, float]:
    """RRF weights ``(w_bm25, w_vec)`` steered by question shape.

    Structural questions name a symbol and are hurt by equal-weight dense
    dilution; concept/prose questions benefit from balanced hybrid fusion.
    """
    if shape in ("callers", "callees", "tests", "trace"):
        return (2.0, 0.5)
    return (1.0, 1.0)


# retrieve()'s default budget, shared with explain.explain_retrieval. Not shared
# with pack_context's equal default: the two budget models mean different things
# (.github/CONTRIBUTING.md, "Two budget models coexist").
OUTLINE_LINES = 20
MIN_COPY_CHARS = 80

# A path-like token in rendered markdown: `dir/file.ext`, maybe `::symbol` after it.
_PATH_TOKEN_RE = re.compile(r"[\w.\-/]+/[\w.\-]+|[\w\-]+\.[A-Za-z]\w{0,9}")


def _drop_secret_lines(text: str, secret: Callable[[str], bool]) -> str:
    """`text` without the lines that name a path `secret` matches."""
    return "\n".join(
        line
        for line in text.split("\n")
        if not any(secret(t) for t in _PATH_TOKEN_RE.findall(line))
    )


def _shown_by(
    c: Record,
    forms: Callable[[Record], list[Record]],
    picked: list[tuple[Record, str]],
    admitted: dict[str, int],
) -> int | None:
    """Which packed chunk shows candidate *c*, or None when none does.

    Itself, a whole symbol holding it, a packed class of its file holding it,
    a method of it that was packed instead (`_fit_pack` then leaves the class
    out at every budget), or a copy of its code (`admitted` maps packed code to
    its chunk).
    """
    start, end = c.get("start_line") or 0, c.get("end_line") or 0
    for i, (p, _text) in enumerate(picked):
        if p.get("id") == c.get("id") or (  # a compressed excerpt of it included
            p.get("node_id") == c.get("node_id")
            and (p.get("start_line") or 0) <= start
            and end <= (p.get("end_line") or 0)
        ):
            return i
    if c.get("type") == "symbol":
        for i, (p, _text) in enumerate(picked):
            if (
                p.get("type") == "symbol"
                and not p.get("citation_only")  # a cited class shows its signature, not its methods
                and p.get("path") == c.get("path")
                and (p.get("start_line") or 0) <= start
                and end <= (p.get("end_line") or 0)
            ):
                return i
    for f in forms(c):
        code = " ".join((f.get("text") or "").split())
        if len(code) >= MIN_COPY_CHARS and code in admitted:
            return admitted[code]
        if held := _held_by(f, picked):
            return min(held)
    return None


def _omission_tally(
    candidates: Iterable[Record],
    forms: Callable[[Record], list[Record]],
    picked: list[tuple[Record, str]],
) -> tuple[int, list[int]]:
    """(candidates no packed chunk shows, per packed chunk the others it shows).

    The second is what dropping that chunk later would leave unshown, so a
    merge that drops it can count them (`explain.pack_context`).
    """
    admitted: dict[str, int] = {}
    for n, (_c, text) in enumerate(picked):
        admitted.setdefault(" ".join(text.split()), n)
    missing, stands_for = 0, [0] * len(picked)
    itself: set[int] = set()  # chunks already matched to the candidate they render
    for c in candidates:
        i = _shown_by(c, forms, picked, admitted)
        if i is None:
            missing += 1
        # A split part joined whole is cited by its node id, not its own.
        elif i not in itself and picked[i][0].get("id") in (c.get("id"), c.get("node_id")):
            itself.add(i)
        else:
            stands_for[i] += 1
    return missing, stands_for


MAX_CONTAINER_CHARS = 1200  # of a class or file shown only because it holds a match
RETRIEVE_BUDGET_CHARS = 24000

# The default token estimate; it under-counts dense code and CJK, hence
# pack_context's `count_tokens=` hook.
CHARS_PER_TOKEN = 4

# pack_context layout constants.
MAP_BUDGET_FRAC = 0.2  # at most this share of the budget goes to the map
MAP_ENTRYPOINTS = 10  # entry points listed in the map prepend
PACK_SEPARATOR = "\n\n---\n\n"  # between the map prepend and the first citation
# Ranked candidates a paged pack_context draws seeds from. A fixed window, so
# page boundaries cannot shift as the offset grows.
PAGED_SEED_WINDOW = 600
# pack_context's default `k`: that many seeds and their neighbours first, then
# whatever budget is left goes to the next-ranked definitions.
DEFAULT_SEEDS = 8
FILL_NEIGHBOURS = 10  # neighbours packed before the fill; the rest come after it
FILL_WINDOW = 200  # ranked candidates the fill draws from
FILL_SEEDS = 52


def read_jsonl(path: Path) -> list[Record]:
    """Load and parse JSONL records from a file with per-line byte ceilings.

    Args:
        path: Path to the JSONL file.

    Returns:
        List of parsed JSON record dictionaries.

    Raises:
        ValueError: If path is a symlink, or if any line exceeds MAX_JSONL_LINE_BYTES,
            or contains invalid JSON.
    """
    p = Path(path)
    if p.is_symlink():
        raise ValueError(f"Refusing to read symlinked artifact: {p}")
    rows: list[Record] = []
    with open(p, "rb", opener=safeio.regular_opener) as fh:
        for lineno, raw in enumerate(_iter_raw_lines(fh, MAX_JSONL_LINE_BYTES, str(path)), 1):
            if len(raw) > MAX_JSONL_LINE_BYTES:
                raise ValueError(
                    f"{path}: line {lineno} is {len(raw)} bytes, over the "
                    f"{MAX_JSONL_LINE_BYTES}-byte per-line limit"
                )
            line = raw.decode("utf8", "surrogateescape")
            if not line.strip():
                continue
            try:
                row = safeio.loads(line)
            except ValueError as e:
                raise ValueError(f"{path}: line {lineno} is not valid JSON: {e}") from None
            if not isinstance(row, dict):
                raise ValueError(f"{path}: line {lineno} is not a JSON object")
            rows.append(row)
    return rows


# A one-letter `a`/`I` followed by another word is the article or pronoun, not
# an identifier (#382).
_ARTICLE_RE = re.compile(r"(?<![A-Za-z0-9_`])[aAI](?=\s+[A-Za-z])")


def _single_char_idents(query: str) -> list[str]:
    """The one-character identifiers a query names, skipping `a`/`I` used as words.

    `T`, `f` and `x` always count; `a` counts when it reads as code -- last in
    the query, before `(` or `.`, or in backticks -- but not in "reach a view".
    """
    articles = {m.start() for m in _ARTICLE_RE.finditer(query)}
    return [
        m.group()
        for m in IDENT_RE.finditer(query)
        if len(m.group()) == 1 and m.start() not in articles
    ]


def count_tokens(text: str) -> int:
    """The default token estimate: len(text) // CHARS_PER_TOKEN, never 0 for a
    non-empty string (a block that costs nothing would defeat any budget)."""
    return max(1, len(text) // CHARS_PER_TOKEN) if text else 0


#: Reported as `token_count_method` in every pack (#290).
count_tokens.token_count_method = "heuristic"  # type: ignore[attr-defined]  # noqa: S105


# pack_context's `count_tokens=` parameter shadows the name inside the method.
_DEFAULT_MEASURE = count_tokens


@functools.lru_cache(maxsize=1 << 16)
def _token_terms(token: str) -> tuple[str, ...]:
    """A token lower-cased, then its snake/camel parts longer than two characters."""
    low = token.lower()
    parts = (p.lower() for p in SUBTOKEN_RE.split(token) if len(p) > 2)
    return (low, *(p for p in parts if p != low))


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for t in TOKEN_RE.findall(text):
        out += _token_terms(t)  # source repeats its identifiers; expand each once
    return out


def _chunk_term_counts(c: Record) -> Counter[str]:
    """BM25 term counts of one chunk: its text, its qualname weighted 3x, and a
    single-character declared name (e.g. a generic type param) weighted 3x."""
    text, qualname = c.get("text") or "", c.get("qualname") or ""
    # Count first, then expand each distinct token once.
    counts: Counter[str] = Counter()
    words = Counter(TOKEN_RE.findall(text))
    for t in TOKEN_RE.findall(qualname):
        words[t] += 3
    for t, n in words.items():
        for term in _token_terms(t):
            counts[term] += n
    name = c.get("name") or ""
    if len(name) == 1 and IDENT_RE.fullmatch(name):
        counts[name.lower()] += 3
    return counts


def _first_body_line(lines: list[str]) -> tuple[int, int]:
    """(leading `#` header line count, index of the first non-blank line after it)."""
    i = 0
    while i < len(lines) and lines[i].startswith("#"):
        i += 1
    hdr = i
    while i < len(lines) and not lines[i].strip():
        i += 1
    return hdr, i


def _chunk_signature(text: str) -> str:
    """Extract the first non-header, non-blank declaration line from a chunk's text."""
    lines = text.split("\n")
    i = _first_body_line(lines)[1]
    return lines[i].strip() if i < len(lines) else ""


def is_lexical_weak(
    ranked_scores: Sequence[tuple[float, int]],
    k: int = 8,
    min_top_score: float = 18.0,
    flat_ratio: float = 1.35,
    num_chunks: int | None = None,
) -> bool:
    """Determine whether lexical evidence for a query is weak or ambiguous.

    A query has weak lexical evidence if:
    1. No candidates were found at all.
    2. The top-ranked BM25 score is below `min_top_score` (no strong keyword matches).
    3. The score distribution across the top-k is flat (`top_score / s_k < flat_ratio`),
       indicating ambiguity among candidates rather than a clear winner.

    `min_top_score` is an absolute BM25 magnitude, so `ranked_scores` must be a
    *lexical* ranking, never fused RRF scores (see `Index._lexical_for_weakness`).

    Args:
        ranked_scores: Ranked (score, index) pairs from BM25/lexical scoring.
        k: Number of candidates to evaluate for flatness.
        min_top_score: Absolute score floor below which lexical match is considered weak.
        flat_ratio: Ratio of top-1 score to top-k score below which distribution is flat.
        num_chunks: Total chunks in index to scale floor for tiny test fixtures.

    Returns:
        True if lexical evidence is weak and graph expansion is recommended; False otherwise.
    """
    if not ranked_scores:
        return True
    top_score = ranked_scores[0][0]
    floor = min_top_score
    if num_chunks is not None and num_chunks < 100:
        floor = min(min_top_score, 1.0)
    if top_score < floor:
        return True
    if len(ranked_scores) >= k:
        s_k = ranked_scores[k - 1][0]
        if s_k > 0 and (top_score / s_k) < flat_ratio:
            return True
    return False


BM25_FORMAT = "repo2graph/bm25-2"


def write_bm25(
    chunks: Sequence[Record],
    bm25_path: Path,
    meta_path: Path,
    build_id: str | None = None,
) -> None:
    """Serialize the BM25 inverted index and metadata for fast startup.

    Args:
        chunks: Sequence of chunk dictionaries.
        bm25_path: Target path for bm25.jsonl.
        meta_path: Target path for bm25.meta.json.
        build_id: Build UUID binding this lexical index to manifest.json.
    """
    chunk_ids = [str(c.get("id") or "") for c in chunks]
    lengths: list[int] = []
    postings: dict[str, list[str]] = defaultdict(list)  # each pair as its JSON
    for i, c in enumerate(chunks):
        counts = _chunk_term_counts(c)
        lengths.append(sum(counts.values()) or 1)
        for term, n in counts.items():
            postings[term].append(f"[{i}, {n}]")

    n = len(chunks)
    avgdl = (sum(lengths) / n) if n else BM25_AVG_LEN

    meta: dict[str, Any] = {
        "format": BM25_FORMAT,
        "count": n,
        "avgdl": avgdl,
        "chunk_ids": chunk_ids,
        "lengths": lengths,
    }
    if build_id is not None:
        meta["build_id"] = build_id
    with atomic_write(meta_path, "w", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(meta, indent=2) + "\n")

    with atomic_write(bm25_path, "w", encoding="utf8", newline="\n") as fh:
        for term in sorted(postings):
            # A term is [a-z0-9_], so it needs no escaping.
            fh.write(f'{{"t": "{term}", "p": [{", ".join(postings[term])}]}}\n')


def _contained_in(p: Path, directory: Path) -> bool:
    """`p` is not a symlink and resolves inside `directory`."""
    if p.is_symlink():
        return False
    try:
        return p.resolve().is_relative_to(directory.resolve())
    except OSError:
        return False


def read_bm25(
    index_dir: Path, chunk_ids: Sequence[Any], build_id: str | None = None
) -> tuple[Postings, list[int], float] | None:
    """(postings, chunk lengths, average length) from `bm25.jsonl`, or None.

    None when the file is absent, malformed, or not about exactly these chunks
    and this build: the caller computes its own.
    """
    meta_p = artifact_path(index_dir, "bm25.meta.json")
    bm25_p = artifact_path(index_dir, "bm25.jsonl")
    if not meta_p.is_file() or not bm25_p.is_file():
        return None
    if not _contained_in(meta_p, index_dir) or not _contained_in(bm25_p, index_dir):
        return None
    try:
        from .integrity import MAX_METADATA_BYTES, iter_jsonl_bounded, read_bounded

        meta = safeio.loads(
            read_bounded(meta_p, MAX_METADATA_BYTES, what="bm25.meta.json").decode(
                "utf8", "replace"
            )
        )
        if not isinstance(meta, dict) or meta.get("format") != BM25_FORMAT:
            return None
        v_build_id = meta.get("build_id")
        if build_id and v_build_id and build_id != v_build_id:
            return None
        # Checked apart: a truncated `chunk_ids` beside an intact `count` must
        # not pass. A corrupt artifact falls back.
        if meta.get("count") != len(chunk_ids) or meta.get("chunk_ids") != list(chunk_ids):
            return None
        lengths = meta.get("lengths")
        n = len(chunk_ids)
        # Validated here, for both readers: a posting past the last chunk or a
        # null length would otherwise surface as IndexError/TypeError in scoring
        # (or abort the SQLite cache); invalid data means "rebuild from the chunks".
        if not isinstance(lengths, list) or len(lengths) != n:
            return None
        if not all(type(x) is int and x >= 0 for x in lengths):
            return None
        avgdl = meta.get("avgdl", BM25_AVG_LEN)
        if type(avgdl) not in (int, float) or not avgdl > 0:
            return None

        postings: Postings = defaultdict(list)
        seen = [0] * n  # terms per chunk, checked against `lengths` below
        for _lineno, rec in iter_jsonl_bounded(bm25_p):
            if not isinstance(rec, dict):
                continue
            term = rec.get("t")
            raw_p = rec.get("p")
            if not isinstance(term, str) or not isinstance(raw_p, list):
                continue
            pairs: list[tuple[int, int]] = []
            for pair in raw_p:
                if not (isinstance(pair, list) and len(pair) == 2):
                    return None
                idx, cnt = pair
                if type(idx) is not int or type(cnt) is not int or not 0 <= idx < n or cnt <= 0:
                    return None
                pairs.append((idx, cnt))
                seen[idx] += cnt
            postings[term] = pairs
        # A file cut at a line boundary, or one whose lines are not postings, parses
        # cleanly and would answer "no matches". A chunk with no terms has length 1.
        if any(
            got != want and (got, want) != (0, 1) for got, want in zip(seen, lengths, strict=True)
        ):
            return None
        return postings, list(lengths), float(avgdl)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _is_named(query: str, chunk: Mapping[str, Any]) -> bool:
    """Does `query` name, exactly, what this container chunk declares?

    A class by its name; a file residual by a `NAME = ...` line in it. Plain
    lowercase words are not naming anything.
    """
    split = chunk.get("split")
    if isinstance(split, dict) and split.get("part") != 1:
        return False  # only the first part of a class declares it
    idents = {
        t
        for t in IDENT_RE.findall(query)
        if t.lower() not in QUERY_STOPWORDS and not (t.isalpha() and t.islower())
    }
    if not idents:
        return False
    if not idents.isdisjoint(declared_names(chunk)):
        return True
    if not str(chunk.get("node_id", "")).startswith("file:"):
        return False
    # shortcut: assignment-style constants only, not `#define X` or `const X T =`.
    decl = r"^(?:(?:export|pub|const|static|final|let|var)\s+)*"
    names = "|".join(map(re.escape, sorted(idents)))
    pattern = rf"{decl}(?:{names})\s*(?::[^=\n]+)?=(?!=)"
    return re.search(pattern, chunk.get("text") or "", re.M) is not None


def declared_names(chunk: Mapping[str, Any]) -> set[str]:
    """The names a query identifier is matched against: the chunk's own, as written."""
    qual = chunk.get("qualname") or ""
    names = {chunk.get("name") or "", QUALNAME_SEP_RE.split(qual)[-1] if qual else ""}
    names.discard("")
    return names


class SqliteChunkList(Sequence[Record]):
    """Lightweight sequence of chunks backed by SqliteGraphStore without resident chunk text."""

    def __init__(self, store: SqliteGraphStore):
        self.store = store
        self._len = store.chunk_count()  # the database never changes once opened

    def __len__(self) -> int:
        return self._len

    def __getitem__(self, idx: Any) -> Any:
        n = len(self)
        if isinstance(idx, slice):
            return [self[i] for i in range(*idx.indices(n))]
        if idx < 0:
            idx += n
        if idx < 0 or idx >= n:
            raise IndexError("chunk index out of range")
        c = self.store.get_chunk_by_seq(idx)
        if c is None:
            raise IndexError("chunk index out of range")
        return c

    def __iter__(self) -> Iterator[Record]:
        return self.store.iter_chunks()


class SqlitePostings(Mapping[str, list[tuple[int, int]]]):
    """BM25 postings read from the store a term at a time."""

    #: Terms kept decoded, so a long-lived index cannot accumulate every posting.
    _KEEP = 256

    def __init__(self, store: SqliteGraphStore):
        self._store = store
        self._seen: dict[str, list[tuple[int, int]] | None] = {}

    def __getitem__(self, term: str) -> list[tuple[int, int]]:
        seen = self._seen
        if term in seen:
            found = seen[term]
        else:
            found = self._store.posting(term)
            if len(seen) >= self._KEEP:
                seen = self._seen = {}
            seen[term] = found
        if found is None:
            raise KeyError(term)
        return found

    def __iter__(self) -> Iterator[str]:
        return iter(self._store.terms())

    def __len__(self) -> int:
        return len(self._store.terms())


class _DocFreq(Mapping[str, int]):
    """Document frequency per term, derived from its postings; 0 for an unknown term."""

    def __init__(self, postings: Mapping[str, list[tuple[int, int]]]):
        self._postings = postings

    def __getitem__(self, term: str) -> int:
        return len(self._postings.get(term) or ())

    def __iter__(self) -> Iterator[str]:
        return iter(self._postings)

    def __len__(self) -> int:
        return len(self._postings)


class SqliteByNode(dict[str, list[Record]]):
    """Mapping of node_id -> list[chunk] backed on demand by SqliteGraphStore."""

    def __init__(self, store: SqliteGraphStore):
        self._store = store
        super().__init__()

    def get(self, key: str, default: Any = None) -> Any:
        res = self._store.get_chunks_by_node(key)
        return res if res else (default if default is not None else [])

    def __getitem__(self, key: str) -> list[Record]:
        return self._store.get_chunks_by_node(key)

    def __contains__(self, key: Any) -> bool:
        return bool(self._store.get_chunks_by_node(str(key)))


class Index:
    # (fused, candidates) for the most recent score_rrf call, or None.
    fusion_coverage: tuple[int, int] | None = None
    last_timings: dict[str, float] | None = None
    postings: Mapping[str, list[tuple[int, int]]]
    df: Mapping[str, int]
    lengths: list[int]
    N: int
    avgdl: float
    # The source tree this index describes, when the caller knows it (the MCP
    # server sets it from its --repo).
    repo_root: Path | None = None

    def __init__(self, outdir: Path, store: GraphStore | None = None):
        self.dir = Path(outdir).resolve()
        self._overview: str | None = None
        self._query_vec_cache: OrderedDict[tuple[str, str], Vector] = OrderedDict()
        self._ann_index: Any = None
        # ANN key -> chunk position; None for a vector whose chunk is gone.
        self._ann_rows: list[int | None] = []
        # Read at open: an unsupported format fails here, and the held graph is
        # tied to this build (a refresh must not change what `manifest` says it
        # answered from). `or None` keeps an unreadable manifest lazy.
        self._manifest: dict[str, Any] | None = self._load_manifest() or None
        # The generation this instance was opened on, None if its manifest was
        # unreadable then (mid-publish): `manifest`, read later, may name a newer one.
        self.opened_build_id: str | None = (self._manifest or {}).get("build_id")
        # Every graph read goes through `self.store` (store.py, #306).
        self.store: GraphStore = store or MemoryGraphStore(
            read_jsonl(artifact_path(self.dir, "nodes.jsonl")),
            read_jsonl(artifact_path(self.dir, "edges.jsonl")),
        )
        if isinstance(self.store, SqliteGraphStore) and self.store.has_chunks():
            self.chunks: Sequence[Record] = SqliteChunkList(self.store)
            self.by_node: dict[str, list[Record]] = SqliteByNode(self.store)
        else:
            self.chunks = read_jsonl(artifact_path(self.dir, "chunks.jsonl"))
            self.by_node = defaultdict(list)
            for c in self.chunks:
                self.by_node[c["node_id"]].append(c)
        if not self._load_bm25():
            self._build_bm25()
        self.vectors: dict[int, Vector] | None = None
        self.vector_meta: dict[str, Any] | None = None
        # Why an existing vectors.npy was not used, so it is reportable.
        self.vectors_unavailable: str | None = None
        self._load_vectors()

    # The in-memory store's own (mutable) containers; another backend is
    # materialised once, at full memory cost.
    @property
    def nodes(self) -> dict[str, Record]:
        return self._memory().nodes

    @property
    def edges(self) -> list[Record]:
        return self._memory().edges

    @property
    def adj(self) -> dict[str, list[tuple[str, str, str, Record]]]:
        return self._memory().adj

    def _memory(self) -> MemoryGraphStore:
        if not isinstance(self.store, MemoryGraphStore):
            from .events import diagnostic

            diagnostic(
                "repo2graph: warning: materialising sqlite-backed graph into memory "
                "(Index.nodes/.edges/.adj accessed)"
            )
            self.store = MemoryGraphStore(self.store.iter_nodes(), self.store.iter_edges())
        return self.store

    def _build_bm25(self) -> None:
        """Compute the BM25 inverted index dynamically across all chunks."""
        df: Counter[str] = Counter()
        postings: Postings = defaultdict(list)
        lengths: list[int] = []

        for i, c in enumerate(self.chunks):
            counts = _chunk_term_counts(c)
            lengths.append(sum(counts.values()) or 1)
            for term, n in counts.items():
                postings[term].append((i, n))
            df.update(counts.keys())
        self.df, self.postings, self.lengths = df, postings, lengths
        self.N = len(self.chunks)
        self.avgdl = (sum(self.lengths) / self.N) if self.N else BM25_AVG_LEN

    def _contained(self, p: Path) -> bool:
        return _contained_in(p, self.dir)

    def _load_bm25(self) -> bool:
        """Load precomputed BM25 inverted index from disk if present and matching.

        Returns:
            True if BM25 data was loaded successfully from disk, False otherwise.
        """
        if isinstance(self.chunks, SqliteChunkList):
            store = self.chunks.store
            cached = store.bm25_lengths()
            if cached is not None:
                self.lengths, self.avgdl = cached
                self.N = len(self.chunks)
                self.postings = SqlitePostings(store)
                self.df = _DocFreq(self.postings)
                return True
            ids: list[Any] = list(store.chunk_positions())
        else:
            ids = [c.get("id") for c in self.chunks]
        if not artifact_path(self.dir, "bm25.meta.json").is_file():
            return False
        loaded = read_bm25(self.dir, ids, self.manifest.get("build_id"))
        if loaded is None:
            return False
        self.postings, self.lengths, self.avgdl = loaded
        self.df = Counter({term: len(plist) for term, plist in self.postings.items()})
        self.N = len(self.chunks)
        return True

    def _load_vectors(self) -> None:
        """Load dense chunk vectors and metadata from vectors.npy if present."""
        npy = artifact_path(self.dir, "vectors.npy")
        if not npy.exists():
            return
        try:
            from .embed import load_vectors

            by_id, meta = load_vectors(npy)
        except (OSError, ValueError, KeyError, ImportError) as exc:
            self.vectors_unavailable = f"vectors.npy could not be loaded: {exc}"
            return
        pos: dict[Any, int]
        if isinstance(self.chunks, SqliteChunkList):
            pos = self.chunks.store.chunk_positions()
        else:
            pos = {c.get("id"): i for i, c in enumerate(self.chunks)}
        vectors: dict[int, Vector] = {pos[cid]: vec for cid, vec in by_id.items() if cid in pos}
        if not vectors:
            self.vectors_unavailable = "vectors.npy matches none of this index's chunks"
            return
        m_build_id = self.manifest.get("build_id")
        v_build_id = meta.get("build_id")
        if m_build_id and v_build_id and m_build_id != v_build_id:
            self.vectors_unavailable = "vectors.npy was embedded for a different build"
            return
        self.vectors, self.vector_meta = vectors, meta
        usearch_path = npy.with_suffix(".usearch")
        if usearch_path.exists():
            try:
                from usearch.index import Index as UsearchIndex

                # Loaded, not memory-mapped: a map would block re-embedding on Windows.
                ann = UsearchIndex.restore(str(usearch_path))
            except (ImportError, OSError, RuntimeError, ValueError):
                ann = None
            rows = [pos.get(cid) for cid in meta.get("chunk_ids") or []]
            if ann is not None and len(ann) == len(rows) and ann.ndim == meta.get("dim"):
                self._ann_index, self._ann_rows = ann, rows

    def fuse_ok(self, embedder: Embedder) -> tuple[bool, str]:
        """Verify embedder compatibility with index vector dimensions and model.

        Args:
            embedder: Embedder instance to validate.

        Returns:
            Tuple of (is_compatible, error_message).
        """
        if not self.vectors or not self.vector_meta:
            why = f" ({self.vectors_unavailable})" if self.vectors_unavailable else ""
            return False, (
                f"no vectors in the index at {self.dir}{why}: "
                f"run `repo2graph embed -o {shell_arg(self.dir)}` first"
            )
        from .embed import dim_of, model_id_of

        index_model = self.vector_meta.get("model_id")
        query_model = model_id_of(embedder)
        if index_model != query_model:
            return False, (
                f"embedding model mismatch: the index was built with "
                f"{index_model!r} but the active embedder is {query_model!r}; "
                f"re-run `repo2graph embed -o {shell_arg(self.dir)} --model {index_model}` "
                f"or query with --no-vectors"
            )
        index_dim = self.vector_meta.get("dim")
        try:
            query_dim = dim_of(embedder)
        except Exception as exc:  # noqa: BLE001 - resilience boundary: external embedder model inference failure
            return False, f"the active embedder could not be measured: {exc}"
        query_dim = min(query_dim, self.vector_meta.get("dim_truncate") or query_dim)
        if index_dim != query_dim:
            return False, (
                f"embedding width mismatch: the index vectors are {index_dim} "
                f"wide but the active embedder returns {query_dim}"
            )
        return True, ""

    def _load_text(self, name: str) -> str:
        """Read an optional artifact, trying every section it is written to.

        newline="\n": universal-newline mode would rewrite U+2028/U+2029/U+0085.
        overview.md differs per section; the agent copy (terse prose the repo map
        is built around) is preferred over the human table view.
        """
        paths = artifact_paths(self.dir, name)
        if name == "overview.md" and len(paths) > 1:
            paths = list(reversed(paths))
        for p in paths:
            if not self._contained(p):
                continue
            try:
                return safeio.read_regular(p).decode("utf8")
            except (OSError, UnicodeDecodeError):
                continue
        return ""

    def _load_manifest(self) -> dict[str, Any]:
        p = artifact_path(self.dir, "manifest.json")
        if not self._contained(p):
            return {}
        try:
            data = safeio.loads(safeio.read_regular(p).decode("utf8"))
        except (OSError, ValueError):
            return {}
        if isinstance(data, dict):
            check_index_format(data)
            return data
        return {}

    @property
    def overview(self) -> str:
        if self._overview is None:
            self._overview = self._load_text("overview.md")
        return self._overview

    @overview.setter
    def overview(self, value: str) -> None:
        self._overview = value

    @property
    def manifest(self) -> dict[str, Any]:
        if self._manifest is None:
            self._manifest = self._load_manifest()
        return self._manifest

    @manifest.setter
    def manifest(self, value: dict[str, Any]) -> None:
        self._manifest = value

    _is_secret_path = staticmethod(_is_secret_path)

    def _served(self, c: Record) -> Record:
        """The chunk with its text redacted.

        Always, whatever the manifest's policy says: the manifest and the chunks
        are read separately, and another process can publish a new generation
        between the two reads, so the policy held may not be the chunks' own.
        Text a redacting build wrote is unchanged by a second pass.
        """
        text = c.get("text")
        if not isinstance(text, str) or not text:
            return c
        red = _redact_served(text, str(c.get("path") or ""))
        return c if red is None else {**c, "text": red}

    def score(self, query: str) -> list[tuple[float, int]]:
        """Rank indexed chunks against query using BM25 with identifier boosting.

        Args:
            query: Search terms or question string.

        Returns:
            Sorted list of (bm25_score, chunk_index) tuples.
        """
        # Only the question's frame is dropped; body words stay (#382, test_demo.py).
        body = strip_question_frame(query)
        terms = tokenize(body) + [t.lower() for t in _single_char_idents(body)]
        q: Counter[str] = Counter(terms)
        weights: dict[str, float] = dict.fromkeys(q, 1.0)
        for term in list(q):
            for variant in stem_variants(term):
                if variant not in q and variant in self.postings:
                    q[variant] = q[term]
                    weights[variant] = STEM_VARIANT_WEIGHT
        acc: dict[int, float] = defaultdict(float)
        for term, count in q.items():
            qn = count * weights[term]
            posting = self.postings.get(term)
            if not posting:
                continue
            idf = math.log(1 + self.N / (1 + self.df[term]))
            for i, cnt in posting:
                length = self.lengths[i]
                acc[i] += (
                    qn
                    * idf
                    * (cnt / (cnt + BM25_K1 * ((1.0 - BM25_B) + BM25_B * length / self.avgdl)))
                )
        self._boost_identifiers(query, acc)
        handlers = self.route_handlers(query)
        if handlers:
            # A route has no text of its own: its handler is the answer, ranked first.
            top = max(acc.values(), default=0.0) or 1.0
            ids = {c.get("id") for nid in handlers for c in self.by_node.get(nid, [])[:1]}
            for i in self._positions(ids):
                acc[i] = top * IDENT_BOOST
        scored = [(s, i) for i, s in acc.items() if s]
        scored.sort(reverse=True)
        return scored

    def route_handlers(self, query: str) -> dict[str, str]:
        """{handler node id: route name} for each indexed HTTP route the query names.

        Empty unless the index was built with `--framework-edges`. A path with
        no method ("/users/{uid}") matches the route under every method.
        """
        out: dict[str, str] = {}
        if "/" not in query:
            return out
        for method, path in _ROUTE_RE.findall(query):
            path = path.rstrip(".,;:)!") or "/"
            m = method.upper()
            # "" is a method-less route, never a named one: no method given means all.
            for verb in (m,) if m and m in _ROUTE_METHODS else _ROUTE_METHODS:
                rid = f"route:{verb} {path}"
                if not self.store.has(rid):
                    continue
                for dst, etype, direction, _edge in self.store.neighbours(rid):
                    if etype == "ROUTES_TO" and direction == "out":
                        out.setdefault(dst, rid[len("route:") :])
        return out

    def _mark_routes(self, query: str, seeds: list[Record]) -> None:
        """Name, on each seed that handles a route the query names, that route."""
        routes = self.route_handlers(query)
        for s in seeds:
            if s["node_id"] in routes:
                s["route"] = routes[s["node_id"]]

    def _positions(self, ids: set[Any]) -> list[int]:
        """Chunk positions of the chunks with these ids."""
        if isinstance(self.chunks, SqliteChunkList):
            pos = self.chunks.store.chunk_positions()
            return [pos[i] for i in ids if i in pos]
        return [i for i, c in enumerate(self.chunks) if c.get("id") in ids]

    def _without_tests(self, ranked: list[tuple[float, int]]) -> list[tuple[float, int]]:
        """`ranked` without its test-file chunks."""
        return [si for si in ranked if not is_test_path(self.chunks[si[1]].get("path") or "")]

    def _demote_test_seeds(self, ranked: list[tuple[float, int]]) -> list[tuple[float, int]]:
        """Re-rank a seed window so test and machine-written files lose near-ties to real source.

        pack_context only, and only when the question is not about tests;
        `retrieve()` never sees it. A stable sort, so chunks the penalty does not
        separate keep their order.
        """
        if not ranked:
            return ranked
        rescored = [
            (
                s * MACHINE_SEED_PENALTY
                if _MACHINE_WRITTEN_RE.search(path)
                else (s * TEST_SEED_PENALTY if is_test_path(path) else s),
                i,
            )
            for s, i in ranked
            for path in (self.chunks[i].get("path") or "",)
        ]
        rescored.sort(key=lambda si: si[0], reverse=True)
        return rescored

    @staticmethod
    def is_container_chunk(chunk: Mapping[str, Any]) -> bool:
        """Is this a chunk that structurally cannot hold a nested definition?

        A `class` chunk or a `file:` residual: the chunker cuts their members out
        into chunks of their own, leaving a header, a docstring and metadata.
        """
        return chunk.get("kind") == "class" or str(chunk.get("node_id", "")).startswith("file:")

    def _holds_code(self, chunk: Mapping[str, Any]) -> bool:
        """Is this a file chunk that is most of its file, so not a mere remainder?

        Where the parser names few of a file's functions as symbols, the
        "residual" is the code itself.
        """
        total = _FILE_LINES_RE.match(chunk.get("text") or "")
        if total is None or not str(chunk.get("node_id", "")).startswith("file:"):
            return False
        parts = self.by_node.get(chunk["node_id"], [])
        spans = [
            (a, b)
            for p in parts
            if isinstance(a := p.get("start_line"), int) and isinstance(b := p.get("end_line"), int)
        ]
        # Whole-file parts only: a residual's endpoints span the definitions
        # the chunker cut out of it, so its range is not its line count.
        if spans and len(spans) == len(parts) and all(p.get("type") == "file" for p in parts):
            # Unique lines, by interval arithmetic: the chunker overlaps adjacent
            # parts by a few lines, and a hostile record's endpoints could span a
            # billion lines, so no per-line object is ever allocated.
            held, last_end = 0, min(a for a, _ in spans) - 1
            for a, b in sorted(spans):
                held += max(0, b - max(a, last_end + 1) + 1)
                last_end = max(last_end, b)
        else:
            held = sum(_without_header(p.get("text") or "").count("\n") + 1 for p in parts)
        return held * 2 > int(total.group(1))

    @staticmethod
    def query_content_terms(query: str) -> frozenset[str]:
        """The question's content words, for `_answerability`."""
        return frozenset(t for t in tokenize(query) if len(t) > 2 and t not in QUERY_STOPWORDS)

    def _answerability(
        self,
        query_terms: frozenset[str],
        chunk: Mapping[str, Any],
        *,
        query: str = "",
        boost_tests: bool = False,
        holds_code_cache: dict[str, bool] | None = None,
    ) -> float:
        """Multiplier on a chunk's fused score, from how answer-shaped it is.

        A re-rank over `score_rrf`'s output, not a change to BM25, so the lexical
        scoring `repo2graph query` and the golden tests depend on is untouched.
        `boost_tests` must be asked for: a question is usually not about tests.
        """
        # One size test governs both halves of the container rule: a bulky
        # container is penalised *and* denied the name boost; a cheap residual
        # is neither (denying it the boost alone lost demo answers).
        is_container = self.is_container_chunk(chunk)
        holds_code = False
        if is_container:
            nid = str(chunk.get("node_id", ""))
            if holds_code_cache is not None and nid in holds_code_cache:
                holds_code = holds_code_cache[nid]
            else:
                holds_code = self._holds_code(chunk)
                if holds_code_cache is not None:
                    holds_code_cache[nid] = holds_code
        # The definition the question names exactly is the answer, however bulky.
        named = is_container and _is_named(query, chunk)
        bulky_container = (
            is_container
            and not holds_code
            and not named
            and count_tokens(chunk.get("text") or "") > CONTAINER_PENALTY_MIN_TOKENS
        )
        score = NAME_TERM_BOOST if named else 1.0
        if bulky_container:
            score *= CONTAINER_SEED_PENALTY
        # The name boost is for finding an implementation, so it is withheld from
        # bulky containers (a name collision, not an answer), export aliases
        # (nothing but a name; boosting one can push a real candidate out of the
        # seed window) and tests unless asked for (a test names the behaviour in
        # the question's words, and 2.0 * TEST_SEED_PENALTY still beats 1.0).
        if (
            query_terms
            and not named
            and not bulky_container
            and chunk.get("kind") != "alias"
            and (boost_tests or not is_test_path(chunk.get("path") or ""))
        ):
            names = tokenize(chunk.get("qualname") or chunk.get("name") or "")
            overlap = len(query_terms & set(names))
            if overlap:
                scale = min(overlap, NAME_TERM_CAP) / NAME_TERM_CAP
                score *= 1.0 + (NAME_TERM_BOOST - 1.0) * scale
        return score

    def _boost_identifiers(self, query: str, acc: dict[int, float]) -> None:
        """Apply multiplier to BM25 scores for chunks matching query identifier names."""
        idents = {t for t in IDENT_RE.findall(query) if len(t) > 1}
        idents |= set(_single_char_idents(query))
        if not idents:
            return
        lowered = {t.lower() for t in idents}
        # A plain English word ("built") naming a test fixture is not the
        # question naming it; `snake_case`, `camelCase` and the like still are.
        plain = {t for t in idents if t.isalpha() and t.islower()}
        code = self._chunks_named(lowered - plain, acc)
        tests_ok = asks_about_tests(query)
        for i in code | self._chunks_named(plain, acc):
            if i in code or tests_ok or not is_test_path(self.chunks[i].get("path") or ""):
                acc[i] *= IDENT_BOOST
        # `Index.pack_context` names one definition, not every `pack_context`: boost it again.
        quals = {q.replace("::", ".").lower() for q in _QUALIFIED_RE.findall(query)}
        for i in self._chunks_named({q.rpartition(".")[2] for q in quals}, acc):
            own = (self.chunks[i].get("qualname") or "").replace("::", ".").lower()
            if any(own == q or own.endswith("." + q) for q in quals):
                acc[i] *= IDENT_BOOST

    def _chunks_named(self, names: set[str], acc: dict[int, float]) -> set[int]:
        """Positions in `acc` of chunks declaring one of `names` (lowercase)."""
        if not names:
            return set()
        if isinstance(self.chunks, SqliteChunkList):
            return self.chunks.store.chunks_named(names) & acc.keys()
        return {
            i
            for i in acc
            if not names.isdisjoint(n.lower() for n in declared_names(self.chunks[i]))
        }

    def _lexical_for_weakness(
        self,
        query: str,
        ranked: list[tuple[float, int]],
        vectors: Mapping[Any, Vector] | None,
        embedder: Embedder | None,
    ) -> list[tuple[float, int]]:
        """The BM25 ranking `is_lexical_weak` has to see, given a possibly fused one.

        Its floors are absolute BM25 magnitudes; RRF scores (~0.016 at rank 1)
        would read as always weak. With nothing to fuse, `ranked` is already
        lexical and is reused.
        """
        if vectors is None and embedder is None:
            return ranked
        return self.score(query)

    @functools.cached_property
    def _vocabulary(self) -> list[str]:
        return sorted(self.postings)

    @functools.cached_property
    def _word_forms(self) -> dict[str, list[str]]:
        """word_form -> the index's words that share it, the commonest first."""
        forms: dict[str, list[str]] = defaultdict(list)
        for term in self.postings:
            if len(term) > 3 and term.isalpha():
                forms[word_form(term)].append(term)
        return forms

    def _score_word_forms(self, query: str) -> list[tuple[float, int]]:
        """`score`, plus a lighter score for other forms of the query's words."""
        ranked = self.score(query)
        asked = {t for t in tokenize(query) if len(t) > 3 and t not in QUERY_STOPWORDS}
        others: list[str] = []
        for term in sorted(asked):
            forms = [t for t in self._word_forms.get(word_form(term), ()) if t not in asked]
            others += sorted(forms, key=lambda t: (-self.df[t], t))[:MAX_WORD_FORMS]
        total = {i: s for s, i in ranked}
        for s, i in self.score(" ".join(others)) if others else ():
            total[i] = total.get(i, 0.0) + WORD_FORM_WEIGHT * s
        terms = sorted(self.query_content_terms(query))
        # Each inner-word pass scans the whole vocabulary, so a 4,000-character
        # query gets it for its most specific (longest) words only; exact and
        # word-form matches above are not bounded by this.
        for term in sorted(terms, key=lambda t: (-len(t), t))[:MAX_INNER_TERMS]:
            self._add_inner_words(term, asked, total)
        covered = self._coverage(terms)
        scaled = (
            (
                s
                * (1 + COVERAGE_WEIGHT * covered.get(i, 0.0))
                / math.sqrt(max(1.0, self.lengths[i] / COMPACT_TERMS)),
                i,
            )
            for i, s in total.items()
        )
        return sorted(scaled, key=lambda si: (-si[0], si[1]))

    def _add_inner_words(self, term: str, asked: set[str], total: dict[int, float]) -> None:
        """Add to `total` the score of words that contain `term`, taken as one word."""
        if len(term) < 4:
            return
        words = [t for t in self._vocabulary if term in t and t not in asked and t != term]
        if len(words) > MAX_INNER_WORDS:
            words = sorted(words, key=lambda t: (-self.df[t], t))[:MAX_INNER_WORDS]
        counts: Counter[int] = Counter()
        for word in words:
            for i, n in self.postings[word]:
                counts[i] += n
        idf = math.log(1 + self.N / (1 + len(counts)))
        for i, n in counts.items():
            length = (1.0 - BM25_B) + BM25_B * self.lengths[i] / self.avgdl
            total[i] = total.get(i, 0.0) + INNER_WORD_WEIGHT * idf * n / (n + BM25_K1 * length)

    def _coverage(self, terms: list[str]) -> dict[int, float]:
        """chunk -> the share of `terms`, by rarity, that it holds."""
        idf = {t: math.log(1 + self.N / (1 + self.df[t])) for t in terms if t in self.postings}
        whole = sum(idf.values())
        out: dict[int, float] = defaultdict(float)
        for term, weight in idf.items():
            for i, _n in self.postings[term]:
                out[i] += weight / whole
        return out

    def score_rrf(
        self,
        query: str,
        vectors: Mapping[Any, Vector] | None = None,
        embedder: Embedder | None = None,
        weights: tuple[float, float] = (1.0, 1.0),
        word_forms: bool = False,
    ) -> list[tuple[float, int]]:
        """Score chunks combining lexical BM25 and dense vector rankings via RRF.

        Args:
            query: Query string.
            vectors: Optional mapping of chunk indices to precomputed vectors.
            embedder: Optional active embedder instance.
            weights: Optional tuple of (w_bm25, w_vec) multipliers for reciprocal ranks.
            word_forms: Match other forms of the question's words too.

        Returns:
            Sorted list of (rrf_score, chunk_index) tuples.
        """
        base = self._score_word_forms(query) if word_forms else self.score(query)
        if vectors is None and embedder is None:
            return base
        candidates = [i for _s, i in base[:RRF_CANDIDATES]]
        if not candidates and vectors is None:
            return base
        qvec, cvecs, why = self._vectors_for(query, candidates, vectors, embedder)
        if qvec is None or (candidates and not cvecs):
            # Fusion turned itself off (e.g. a chunk rebuilt without re-`embed`
            # has no vector): say so rather than silently answer lexically.
            from .events import emit

            emit(
                "rag_fusion_disabled",
                level="warning",
                reason=why,
                candidates=len(candidates),
                fused=0,
                action="re-run `repo2graph embed` to vectorise every chunk",
            )
            self.fusion_coverage = (0, len(candidates))
            return base
        self.fusion_coverage = (len(cvecs), len(candidates))
        if vectors is not None:
            vec_ranked = self._dense_top_k(qvec, vectors, limit=RRF_CANDIDATES)
            vec_rank = {idx: r for r, (_sim, idx) in enumerate(vec_ranked, 1)}
        else:
            by_sim = sorted(
                range(len(candidates)), key=lambda p: (-_cosine(qvec, cvecs[p]), candidates[p])
            )
            vec_rank = {candidates[p]: r for r, p in enumerate(by_sim, 1)}
        w_bm25, w_vec = weights
        bm25_rank = {i: r for r, (_s, i) in enumerate(base, 1)}
        all_ids = set(bm25_rank) | set(vec_rank)
        fused: list[tuple[float, int]] = []
        for i in all_ids:
            score = 0.0
            if i in bm25_rank:
                score += w_bm25 / (RRF_K + bm25_rank[i])
            if i in vec_rank:
                score += w_vec / (RRF_K + vec_rank[i])
            fused.append((score, i))
        fused.sort(reverse=True)
        return fused

    def _dense_top_k(
        self,
        qvec: Vector,
        vectors: Mapping[Any, Vector],
        limit: int = RRF_CANDIDATES,
    ) -> list[tuple[float, int]]:
        """Top-k chunks by cosine similarity across all precomputed vectors.

        Uses numpy for vectorized scoring when installed, falling back to
        stdlib `_cosine` so query-only installs stay dependency-free.
        """
        n_chunks = len(self.chunks)
        if self._ann_index is not None and vectors is self.vectors:
            try:
                import numpy as np

                matches = self._ann_index.search(np.asarray(qvec, dtype=np.float32), limit)
                out: list[tuple[float, int]] = []
                for key, dist in zip(matches.keys, matches.distances, strict=True):
                    idx = self._ann_rows[int(key)]
                    if idx is not None:
                        out.append((1.0 - float(dist), idx))
                if out:
                    return out[:limit]
            except (ImportError, IndexError, RuntimeError, ValueError):
                pass
        qdim = len(qvec)
        ids: list[int] = []
        vecs: list[Vector] = []
        items: Iterable[tuple[Any, Vector]] = (
            vectors.items() if isinstance(vectors, Mapping) else enumerate(vectors)
        )
        for k, v in items:
            if isinstance(k, int) and 0 <= k < n_chunks and v is not None and len(v) == qdim:
                ids.append(k)
                vecs.append(v)
        if not ids:
            return []
        try:
            import numpy as np

            mat = np.asarray(vecs, dtype=np.float32)
            qv = np.asarray(qvec, dtype=np.float32)
            qnorm = float(np.linalg.norm(qv))
            if qnorm <= 0.0:
                return []
            norms = np.linalg.norm(mat, axis=1)
            denom = norms * qnorm
            sims = np.where(denom > 0.0, (mat @ qv) / np.where(denom > 0.0, denom, 1.0), 0.0)
            scored = [(float(sims[p]), ids[p]) for p in range(len(ids))]
        except ImportError:
            scored = [(_cosine(qvec, vecs[p]), ids[p]) for p in range(len(ids))]
        scored.sort(key=lambda x: (-x[0], x[1]))
        return scored[:limit]

    def rerank(
        self, query: str, ranked: list[tuple[float, int]], reranker: Reranker
    ) -> list[tuple[float, int]]:
        """`ranked` with its top candidates re-ordered by `reranker` (#381).

        A reranker that fails leaves the order as it was and says so, once, as
        a `rag_rerank_disabled` event -- never silently.
        """
        return self._apply_rerank(query, ranked, reranker)[0]

    def _apply_rerank(
        self, query: str, ranked: list[tuple[float, int]], reranker: Reranker
    ) -> tuple[list[tuple[float, int]], bool]:
        out, why = _rerank(query, ranked, lambda i: self.chunks[i].get("text") or "", reranker)
        if why:
            from .events import emit

            emit(
                "rag_rerank_disabled",
                level="warning",
                reason=why,
                candidates=min(len(ranked), CROSS_ENCODER_CANDIDATES),
            )
        return out, not why

    def _vectors_for(
        self,
        query: str,
        candidates: list[int],
        vectors: Mapping[Any, Vector] | None,
        embedder: Embedder | None,
    ) -> tuple[Vector | None, list[Vector], str]:
        """Query vector plus one vector per candidate, or a reason there is none.

        Args:
            query: The raw query string.
            candidates: Chunk list-indices BM25 shortlisted, in rank order.
            vectors: Index-keyed vector mapping, or None to embed on the fly.
            embedder: An object with `.encode(list[str])`, or None.

        Returns:
            `(query_vector, candidate_vectors, reason)`. On success `reason` is
            the empty string; on failure the first two are `None`/`[]` and
            `reason` names *why*, so the caller can report a fusion that
            switched itself off instead of degrading in silence.
        """
        if vectors is not None:
            try:
                cvecs = [vectors[i] for i in candidates]
                qvec = vectors.get("query") if hasattr(vectors, "get") else None
            except (KeyError, IndexError, TypeError):
                # All-or-nothing: a subset would be ranked on a different scale.
                missing = sum(1 for i in candidates if not _has_vector(vectors, i))
                return (
                    None,
                    [],
                    (
                        f"{missing} of {len(candidates)} BM25 candidates have no "
                        f"vector; chunks.jsonl was likely rebuilt without re-running "
                        f"`repo2graph embed`"
                    ),
                )
            if qvec is None and embedder is not None:
                qvec = self._encode_query(query, embedder)
            if qvec is None:
                return (
                    None,
                    [],
                    ("no query vector: neither the vectors mapping nor an embedder supplied one"),
                )
            reason = _dim_mismatch_reason(qvec, cvecs)
            if reason:
                return None, [], reason
            return qvec, cvecs, ""
        if embedder is None:  # unreachable from score_rrf
            return None, [], "no vectors mapping and no embedder to build one with"
        texts = [self.chunks[i].get("text") or "" for i in candidates]
        encoded: list[Vector] = list(embedder.encode([query, *texts]))
        if len(encoded) != len(texts) + 1:
            return (
                None,
                [],
                (f"embedder returned {len(encoded)} vectors for {len(texts) + 1} texts"),
            )
        qvec, cvecs = encoded[0], encoded[1:]
        reason = _dim_mismatch_reason(qvec, cvecs)
        if reason:
            return None, [], reason
        return qvec, cvecs, ""

    def _encode_query(self, query: str, embedder: Embedder) -> Vector | None:
        """Encode `query` with a bounded 256-entry LRU cache keyed by (model_id, query).

        Cut to the index's `embed --dim` width, so it compares with the stored vectors.
        """
        from .embed import _truncate_and_norm, model_id_of

        key = (model_id_of(embedder), query)
        cached = self._query_vec_cache.get(key)
        if cached is not None:
            self._query_vec_cache.move_to_end(key)
            return cached
        qvec = _first(embedder.encode([query]))
        width = (self.vector_meta or {}).get("dim_truncate") or 0
        if qvec is not None and width and len(qvec) > width:
            qvec = _truncate_and_norm(qvec, width)
        if qvec is not None:
            self._query_vec_cache[key] = qvec
            if len(self._query_vec_cache) > 256:
                self._query_vec_cache.popitem(last=False)
        return qvec

    def expand(
        self,
        seed_nodes: Iterable[str],
        hops: int = 1,
        edge_types: Iterable[str] | None = None,
        per_hop: int = 6,
        min_confidence: float = 1.0,
        edge_dirs: Mapping[str, tuple[str, ...]] | None = None,
        max_results: int | None = None,
        skip: Callable[[str], bool] | None = None,
    ) -> list[tuple[str, str, str, str]]:
        """Traverse graph outward from seed nodes.

        Args:
            seed_nodes: Starting node IDs.
            hops: Traversal depth in hops.
            edge_types: Allowed edge type names.
            per_hop: Max neighbors admitted per hop.
            min_confidence: Minimum confidence threshold for CALLS and TESTS edges.
            edge_dirs: Direction filter mapping per edge type.
            max_results: Stop once this many neighbours are found (None: no cap).
            skip: Nodes it accepts are neither returned nor walked through.

        Returns:
            List of (dst_node_id, edge_type, direction, src_node_id) tuples.
        """
        wanted = frozenset(edge_types) if edge_types else DEFAULT_EDGE_TYPES
        dirs: Mapping[str, tuple[str, ...]] = DEFAULT_EDGE_DIRS if edge_dirs is None else edge_dirs
        seed_list = list(seed_nodes)
        seen: set[str] = set(seed_list)
        frontier: list[str] = seed_list
        order: list[tuple[str, str, str, str]] = []
        for _ in range(hops):
            if not frontier:
                break
            nxt: list[str] = []
            cap = per_hop * len(frontier)
            for nid in frontier:
                if len(nxt) >= cap:
                    break
                added_for_nid = 0
                for dst, etype, direction, edge in self.store.neighbours(nid):
                    if etype not in wanted or dst in seen or (skip and skip(dst)):
                        continue
                    allowed = dirs.get(etype)
                    if allowed is not None and direction not in allowed:
                        continue
                    if etype in CONFIDENCE_GATED_EDGE_TYPES:
                        try:
                            conf = float(edge.get("confidence", 1.0))
                        except (ValueError, TypeError):
                            conf = 0.0
                        if conf < min_confidence:
                            continue
                    seen.add(dst)
                    nxt.append(dst)
                    order.append((dst, etype, direction, nid))
                    if max_results is not None and len(order) >= max_results:
                        return order
                    added_for_nid += 1
                    if added_for_nid >= per_hop or len(nxt) >= cap:
                        break
            frontier = nxt
        return order

    def retrieve(
        self,
        query: str,
        k: int = 8,
        hops: int = 1,
        budget_chars: int = RETRIEVE_BUDGET_CHARS,
        *,
        min_confidence: float | None = None,
        vectors: Mapping[Any, Vector] | None = None,
        embedder: Embedder | None = None,
        exclude_secrets: bool = False,
        extra_secret_keywords: list[str] | None = None,
        extra_secret_dirs: list[str] | None = None,
        neighbours: str = "full",
        conditional_expansion: bool = False,
        rerank: Reranker | None = None,
    ) -> list[Record]:
        """Retrieve ranked seed chunks and graph neighbors within character budget.

        Args:
            query: Search terms or question string.
            k: Number of initial seed chunks.
            hops: Traversal depth around seeds.
            budget_chars: Maximum character budget across returned chunk bodies;
                0 means unlimited. The first chunk is always returned, and is
                marked `over_budget: True` when it alone exceeds the budget.
            min_confidence: Minimum confidence threshold for CALLS traversal.
            vectors: Optional precomputed vector mapping.
            embedder: Optional Embedder for hybrid search.
            exclude_secrets: Whether to filter secret-matching paths.
            extra_secret_keywords: Additional sensitive keywords to filter.
            extra_secret_dirs: Additional sensitive directory names to filter.
            neighbours: Neighbour rendering mode: 'full' emits complete chunk text;
                'cite' emits one-line signature citations without chunk body.
            conditional_expansion: If True, only expands graph neighbours when lexical
                evidence is weak or ambiguous.
            rerank: Optional cross-encoder that re-orders the top candidates
                before any are picked (embed.py); None keeps today's order.

        Returns:
            List of matching chunk dictionaries.
        """
        conf = 0.0 if min_confidence is None else min_confidence
        secret = _secret_filter(exclude_secrets, extra_secret_keywords, extra_secret_dirs)

        def _secret(c: Record, nid: str) -> bool:
            if secret is None:
                return False
            return secret(c.get("path") or (self.store.node(nid) or {}).get("path") or "")

        ranked = (
            self.score(query)
            if vectors is None and embedder is None
            else self.score_rrf(query, vectors=vectors, embedder=embedder)
        )
        lexical = ranked
        if rerank is not None:
            ranked = self.rerank(query, ranked, rerank)
        scored = ranked[: k * 3]
        # 0 means unlimited, as for every other budget (docs/cli.md Conventions).
        budget_chars = budget_chars if budget_chars > 0 else sys.maxsize
        picked: list[Record] = []
        seen_nodes_list: list[str] = []
        seen_nodes_set: set[str] = set()
        used = 0
        for s, i in scored:
            c = self.chunks[i]
            nid = c["node_id"]
            if nid in seen_nodes_set or _secret(c, nid):
                continue
            # Redact first, then measure: redaction can lengthen the text.
            if exclude_secrets:
                c = self._served(c)
            chunk_len = len(c.get("text") or "")
            if picked and used + chunk_len > budget_chars:
                break
            seen_nodes_set.add(nid)
            seen_nodes_list.append(nid)
            rec = {**c, "score": round(s, 3), "why": "lexical"}
            if chunk_len > budget_chars:
                # The first chunk is always returned, so say when it alone overruns.
                rec["over_budget"] = True
            picked.append(rec)
            used += chunk_len
            if len(picked) >= k or used >= budget_chars:
                break
        if conditional_expansion and not is_lexical_weak(
            self._lexical_for_weakness(query, lexical, vectors, embedder),
            k=k,
            num_chunks=len(self.chunks),
        ):
            return picked
        max_total = k * 2
        for nid, etype, direction, src in self.expand(
            seen_nodes_list, hops=hops, min_confidence=conf, edge_dirs=ALL_EDGE_DIRS
        ):
            if len(picked) >= max_total or used >= budget_chars:
                break
            for c in self.by_node.get(nid, [])[:1]:
                if _secret(c, nid):
                    break
                if exclude_secrets:
                    c = self._served(c)
                chunk_text = c.get("text") or ""
                rec = c
                if neighbours == "cite":
                    chunk_text = _chunk_signature(chunk_text)
                    rec = {**c, "text": chunk_text, "citation_only": True}
                chunk_len = len(chunk_text)
                if used + chunk_len > budget_chars:
                    break
                picked.append({**rec, "score": 0.0, "why": self._why(etype, direction, src)})
                used += chunk_len
                if len(picked) >= max_total or used >= budget_chars:
                    break
        return picked

    # ---- context packing -------------------------------------------------

    def map_prepend(self, secret: Callable[[str], bool] | None = None) -> str:
        """Render repository overview and top entry points as markdown.

        `secret` drops every line naming a path it matches: the overview was
        written at build time, before rules a reader adds were known.
        """
        parts = []
        if self.overview.strip():
            overview = self.overview.strip("\n")
            parts.append(_drop_secret_lines(overview, secret) if secret else overview)
        entry = self.manifest.get("entrypoints")
        if isinstance(entry, list):
            lines = ["## Top entry points"]
            for e in entry:
                if len(lines) > MAP_ENTRYPOINTS:
                    break
                if not isinstance(e, dict) or is_test_path(e.get("path") or ""):
                    continue
                qual = e.get("qualname") or e.get("id") or ""
                where = e.get("path") or ""
                if secret and secret(where):
                    continue
                reach = e.get("reach")
                tail = f" (reach {reach})" if isinstance(reach, int) else ""
                lines.append(f"- `{qual}` - {md_name(where)}{tail}")
            if len(lines) > 1:
                parts.append("\n".join(lines))
        return "\n\n".join(parts)

    def _why(self, etype: str, direction: str, src: str) -> str:
        """A neighbour's provenance: the edge that admitted it and its source's name."""
        return f"{etype} {direction} of {(self.store.node(src) or {}).get('name') or src}"

    def _demote_containers(
        self,
        ranked: list[tuple[float, int]],
        query: str = "",
    ) -> list[tuple[float, int]]:
        """Apply container seed penalty to top candidates without disturbing other ranks."""
        head = ranked[:RERANK_CANDIDATES]
        tail = ranked[RERANK_CANDIDATES:]
        rescored: list[tuple[float, int]] = []
        for s, i in head:
            c = self.chunks[i]
            if (
                self.is_container_chunk(c)
                and count_tokens(c.get("text") or "") >= CONTAINER_PENALTY_MIN_TOKENS
                and not _is_named(query, c)
            ):
                s = s * CONTAINER_SEED_PENALTY
            rescored.append((s, i))
        rescored.sort(key=lambda si: si[0], reverse=True)
        return rescored + tail

    def _rerank_by_answerability(
        self, query: str, ranked: list[tuple[float, int]], boost_tests: bool
    ) -> list[tuple[float, int]]:
        """`ranked` with its top RERANK_CANDIDATES scaled by `_answerability`."""
        terms = self.query_content_terms(query)
        holds_code_cache: dict[str, bool] = {}
        head = sorted(
            (
                (
                    s
                    * self._answerability(
                        terms,
                        self.chunks[i],
                        query=query,
                        boost_tests=boost_tests,
                        holds_code_cache=holds_code_cache,
                    ),
                    i,
                )
                for s, i in ranked[:RERANK_CANDIDATES]
            ),
            key=lambda si: (-si[0], si[1]),
        )
        return head + ranked[RERANK_CANDIDATES:]

    def _in_scope(
        self, ranked: list[tuple[float, int]], path_prefix: str | None, lang: str | None
    ) -> list[tuple[float, int]]:
        """`ranked` without chunks outside `path_prefix` or in another language."""
        if not path_prefix and not lang:
            return ranked
        return [(s, i) for s, i in ranked if _scoped(self.chunks[i], path_prefix, lang)]

    def outline(
        self,
        query: str,
        limit: int = OUTLINE_LINES,
        *,
        extra_secret_keywords: tuple[str, ...] | list[str] | None = None,
        extra_secret_dirs: tuple[str, ...] | list[str] | None = None,
        path_prefix: str | None = None,
        lang: str | None = None,
    ) -> list[str]:
        """`path:start-end name: first line` for the best matches, best first."""
        asks_tests = asks_about_tests(query)
        ranked = self._in_scope(self.score_rrf(query, word_forms=True), path_prefix, lang)
        ranked = self._rerank_by_answerability(query, ranked, asks_tests)
        window = ranked[: limit * 3]
        if not asks_tests:
            window = self._demote_test_seeds(window)
        secret = _secret_filter(True, extra_secret_keywords, extra_secret_dirs)
        out = []
        for c in self._pick_seeds(window, limit, None, secret)[0]:
            lines = _without_header(c.get("text") or "").split("\n")
            first = next((ln.strip() for ln in lines if ln.strip()), "")
            name = c.get("qualname") or c.get("kind") or ""
            out.append(f"{c['path']}:{c['start_line']}-{c['end_line']} {name}: {first[:100]}")
        return out

    def _pick_seeds(
        self,
        window: list[tuple[float, int]],
        k: int,
        skip: int | None,
        secret: Callable[[str], bool] | None,
        taken: set[str] | None = None,
        *,
        by_part: bool = False,
    ) -> tuple[list[Record], set[str], bool]:
        """(seeds, nodes already taken, more seeds remain) from a ranked window.

        One seed per node. `skip` is None unpaged; paged, that many eligible
        seeds (an earlier page's) are passed over first, and their nodes are
        still marked taken so expansion does not hand them back. `taken` starts
        the set of nodes to pass over. `by_part` lets one file give several
        seeds: a file whose code the parser named no symbols in is one node,
        however many chunks it fills.
        """
        paged = skip is not None
        seeds: list[Record] = []
        seen: set[str] = set(taken or ())
        for s, i in window:
            c = self.chunks[i]
            nid = c["node_id"]
            part = f"part of {c.get('id')}" if by_part and nid.startswith("file:") else nid
            if part in seen:
                continue
            # An export alias is a rename: worth citing when expansion reaches
            # it, never a place to start reading. Not marked seen, so it still can.
            if c.get("kind") == "alias":
                continue
            if secret is not None:
                if secret(c.get("path") or (self.store.node(nid) or {}).get("path") or ""):
                    seen.add(nid)
                    continue
            if skip:
                seen.add(nid)
                skip -= 1
                continue
            if paged and len(seeds) >= k:
                return seeds, seen, True
            seen.update((nid, part))
            if secret is not None:
                c = self._served(c)
            seeds.append({**c, "score": round(s, 3), "why": "seed"})
            if not paged and len(seeds) >= k:
                break
        return seeds, seen, False

    def _pack_forms(self, c: Record, *, redact: bool) -> list[Record]:
        """How a chunk may appear in a pack, preferred first.

        Without its generated header: the citation names the file and symbol, and
        on real code the rest (callers, callees, doc) took 31% of a pack. And
        whole, when the chunker split the symbol by size: a part without the
        declaration does not say what it belongs to.
        """
        bare = {**c, "text": _without_header(c.get("text") or "")}
        split = c.get("split")
        parts = self.by_node.get(c.get("node_id", ""), [])
        if _cut_mid_line(c, parts):
            of = f"part {split['part']} of {split['of']}, " if isinstance(split, dict) else ""
            bare["fragment"] = f"{of}cut inside a long line"
        if not isinstance(split, dict) or c.get("type") != "symbol":
            return [bare]
        whole = _join_parts(parts)
        if whole is None or len(parts) != split.get("of"):
            return [bare]
        joined = {k: v for k, v in c.items() if k != "split"}
        joined.update(id=c["node_id"], text=whole, start_line=parts[0]["start_line"])
        joined["end_line"] = parts[-1]["end_line"]
        return [self._served(joined) if redact else joined, bare]

    def _pack_neighbours(
        self,
        seeds: list[Record],
        seen: set[str],
        *,
        per_seed: bool,
        hops: int,
        edge_types: frozenset[str] | None,
        edge_dirs: Mapping[str, tuple[str, ...]] | None,
        min_confidence: float,
        max_neighbours: int | None,
        secret: Callable[[str], bool] | None,
        roots: dict[Any, Any] | None = None,
    ) -> list[Record]:
        """Graph neighbours of the seeds, first chunk per node, at most `max_neighbours`.

        `per_seed` (precision-first) expands each seed on its own, in seed order;
        otherwise all seeds share one walk. Mutates `seen`, and fills `roots`
        with the seed node each neighbour was reached from.
        """
        out: list[Record] = []
        seed_ids = [c["node_id"] for c in seeds]
        groups = [[nid] for nid in seed_ids] if per_seed else [seed_ids]
        for group in groups:
            if max_neighbours is not None and len(out) >= max_neighbours:
                break
            for nid, etype, direction, src in self.expand(
                group,
                hops=hops,
                edge_types=edge_types,
                min_confidence=min_confidence,
                edge_dirs=edge_dirs,
            ):
                if nid in seen:
                    continue
                if roots is not None:
                    roots[nid] = roots.get(src, src)
                node_chunks = self.by_node.get(nid, [])
                if not node_chunks:
                    continue
                c = node_chunks[0]
                seen.add(nid)
                if secret is not None:
                    if secret(c.get("path") or (self.store.node(nid) or {}).get("path") or ""):
                        continue
                    c = self._served(c)
                out.append({**c, "score": 0.0, "why": self._why(etype, direction, src)})
                if max_neighbours is not None and len(out) >= max_neighbours:
                    break
        return out

    def _seeds_on_page(
        self,
        head: str,
        seeds: list[Record],
        budget: int,
        measure: Callable[[str], int],
        secret: Callable[[str], bool] | None,
    ) -> list[Record]:
        """The seeds a page fits, fitted as `_fit_pack` fits them: first, before anything else."""
        forms = [self._pack_forms(c, redact=secret is not None) for c in seeds]
        fitted = _fit_pack(head, forms, [], [], False, budget, measure, True)[1]
        return seeds[:fitted]

    def pack_context(
        self,
        query: str,
        k: int = DEFAULT_SEEDS,
        hops: int = 1,
        budget_chars: int = 24000,
        min_confidence: float = 1.0,
        expand_graph: bool = True,
        vectors: Mapping[Any, Vector] | None = None,
        embedder: Embedder | None = None,
        exclude_secrets: bool = False,
        budget_tokens: int | None = None,
        count_tokens: Callable[[str], int] | None = None,
        extra_secret_keywords: tuple[str, ...] | list[str] | None = None,
        extra_secret_dirs: tuple[str, ...] | list[str] | None = None,
        neighbours: str = "full",
        max_neighbours: int | None = None,
        conditional_expansion: bool = False,
        precision_first: bool = False,
        rerank_answerability: bool = True,
        edge_types: Iterable[str] | None = None,
        edge_dirs: Mapping[str, tuple[str, ...]] | None = None,
        expansion: str | None = None,
        seed_offset: int | None = None,
        token_margin: float = 0.0,
        rerank: Reranker | None = None,
        repo_map: bool | None = None,
        fill: bool | None = None,
        order: str = "reading",
        path_prefix: str | None = None,
        lang: str | None = None,
        include_timings: bool = False,
        credit: list[int] | None = None,
    ) -> dict[str, Any]:
        """Assemble an agent-ready markdown context pack within budget.

        Graph expansion follows DEFAULT_EDGE_DIRS (CO_CHANGE excluded), steered
        by the question's shape. `expansion` names an EXPANSION_PRESETS policy;
        `edge_types` and `edge_dirs` override its types and directions, and an
        explicit `min_confidence` below 1.0 overrides its floor. Each neighbour's
        `why` names the edge type and direction that admitted it.

        Args:
            query: Question or symbol query string.
            k: Number of seed chunks (see `fill`).
            hops: Graph expansion depth.
            budget_chars: Overall character ceiling for assembled markdown.
            min_confidence: Minimum confidence filter for CALLS edges.
            expand_graph: Whether to expand seeds using graph neighbors.
            vectors: Optional precomputed vectors.
            embedder: Optional Embedder instance.
            exclude_secrets: Whether to omit sensitive files.
            budget_tokens: Optional token ceiling (replaces budget_chars).
            count_tokens: Token counting function (defaults to len // 4).
            extra_secret_keywords: Additional keywords for secret filtering.
            extra_secret_dirs: Additional directory names for secret filtering.
            neighbours: Neighbour rendering mode: 'full' emits complete chunk text;
                'cite' emits one-line signature citations without chunk body.
            max_neighbours: Maximum neighbour chunks to admit into context.
            conditional_expansion: If True, only expands graph neighbours when lexical
                evidence is weak or ambiguous.
            precision_first: If True, prioritizes direct lexical hits in score order and
                only admits neighbours cited by an already-admitted chunk.
            rerank_answerability: Re-rank seed candidates by how answer-shaped
                they are before taking the top `k` -- see `_answerability`.
                Pass False for the pre-2.3 ordering.
            edge_types: Edge types graph expansion may follow. None means
                DEFAULT_EDGE_TYPES; name `TESTS` here to pull in the tests that
                reach a seed (it is never followed by default).
            token_margin: Safety margin on `budget_tokens` for a counter that
                may under-count: the pack is filled to budget / (1 + margin),
                so 0.25 leaves a quarter of the budget spare (#290).
            seed_offset: Page through seeds instead of packing the top `k`: skip
                the first `seed_offset` eligible seeds of a fixed
                `PAGED_SEED_WINDOW`, take the next `k`, and cut the page at the
                first seed that does not fit (the map is only packed on the
                first page). None (the default) is the unpaged behaviour.
            rerank: Optional cross-encoder that re-orders the top first-stage
                candidates before seeds are taken (embed.py, #381), in place of
                the answerability re-rank. It changes which chunks are spent
                first, never how the budget is counted. If it fails, the pack is
                exactly the one without it.
            repo_map: Open the pack with the repository overview, capped at a
                fifth of the budget. None (the default) adds it only out of
                budget the code did not need; True reserves room for it first.
            fill: Spend budget left after the seeds and their neighbours on
                further ranked definitions. None (the default) does so when `k`
                is the default, so an explicit `k` stays exact.
            credit: When given, filled with one count per returned chunk: the
                other candidates that chunk shows, which a caller dropping it
                must count as omitted.

        Returns:
            Dictionary containing 'markdown', 'chunks', 'used_chars', 'budget_chars',
            'tokens_used', 'tokens_budget', and 'truncated'; when paging, also
            'next_seed_offset' (None on the last page) and 'skipped_seeds'.
        """
        t_total = time.perf_counter()
        paged = seed_offset is not None
        measure_tokens = count_tokens if callable(count_tokens) else _DEFAULT_MEASURE
        use_tokens = budget_tokens is not None
        # `len` is additive, so cumulative measuring reduces to plain character
        # arithmetic when no token budget is given (byte-identical output).
        measure: Callable[[str], int] = measure_tokens if use_tokens else len
        budget = budget_tokens if budget_tokens is not None else budget_chars
        if use_tokens and token_margin > 0 and budget > 0:
            budget = max(1, int(budget / (1 + token_margin)))
        secret = _secret_filter(exclude_secrets, extra_secret_keywords, extra_secret_dirs)

        shape = classify_query(query)
        t_score = time.perf_counter()
        ranked = self.score_rrf(
            query,
            vectors=vectors,
            embedder=embedder,
            weights=rrf_weights_for(shape),
            word_forms=True,
        )
        score_ms = (time.perf_counter() - t_score) * 1000.0
        ranked = self._in_scope(ranked, path_prefix, lang)
        # Before any re-rank: weakness is read off the lexical distribution.
        if conditional_expansion and not is_lexical_weak(
            self._lexical_for_weakness(query, ranked, vectors, embedder),
            k=k,
            num_chunks=len(self.chunks),
        ):
            expand_graph = False
        reranked = False
        t_rerank = time.perf_counter()
        if rerank is not None:
            ranked, reranked = self._apply_rerank(query, ranked, rerank)
        # Asked apart from the shape: a caller pattern claims "which tests use X".
        asks_tests = asks_about_tests(query)
        # A cross-encoder that ran has already judged answer-shape, but still
        # needs container demotion so large class/file headers do not crowd bodies.
        if reranked:
            ranked = self._demote_containers(ranked, query)
        elif rerank_answerability:
            ranked = self._rerank_by_answerability(query, ranked, asks_tests)
        rerank_ms = (time.perf_counter() - t_rerank) * 1000.0

        if fill is None:
            fill = k == DEFAULT_SEEDS
        fill = fill and not (paged or precision_first or neighbours == "cite")
        seed_window = ranked[: PAGED_SEED_WINDOW if paged else (k if precision_first else k * 3)]
        if not asks_tests:
            seed_window = self._demote_test_seeds(seed_window)
        seeds, seen_nodes, more_seeds = self._pick_seeds(
            seed_window,
            k,
            max(0, seed_offset or 0) if paged else None,
            secret,
            by_part=fill,
        )
        self._mark_routes(query, seeds)

        # Validated even when nothing is expanded, so a bad preset always raises.
        expand_types, shape_dirs, min_confidence = _expansion_policy(
            shape, expansion, edge_types, edge_dirs, min_confidence
        )
        # A later page leaves the map out: page one already paid for it.
        full_map = "" if (paged and seed_offset) or repo_map is False else self.map_prepend(secret)
        shown_map = full_map
        if budget > 0:
            shown_map = _fit_lines(
                full_map, int(budget * MAP_BUDGET_FRAC) - measure(PACK_SEPARATOR), measure
            )
        head = shown_map.rstrip("\n") + PACK_SEPARATOR if shown_map.strip() else ""

        t_expand = time.perf_counter()
        graph_neighbours: list[Record] = []
        roots: dict[Any, Any] = {}
        # A page is a prefix of the seed order: only the seeds that fit it bring
        # neighbours, or the page pays for context of seeds a later page shows.
        on_page = (
            self._seeds_on_page(head if repo_map else "", seeds, budget, measure, secret)
            if paged
            else seeds
        )
        if expand_graph and on_page:
            graph_neighbours = self._pack_neighbours(
                on_page,
                seen_nodes,
                per_seed=precision_first,
                hops=hops,
                edge_types=expand_types,
                edge_dirs=shape_dirs,
                min_confidence=min_confidence,
                max_neighbours=max_neighbours,
                secret=secret,
                roots=roots,
            )
            graph_neighbours = [c for c in graph_neighbours if _scoped(c, path_prefix, lang)]
        expand_ms = (time.perf_counter() - t_expand) * 1000.0
        t_pack = time.perf_counter()

        more: list[Record] = []
        kept_before = len(graph_neighbours)
        if fill and budget > 0:
            # A whole class, shown for one method, would cost several answers;
            # with no budget nothing is spent, so nothing is traded away.
            graph_neighbours = [
                c
                for c in graph_neighbours
                if not c["why"].startswith("DEFINES")
                or len(c.get("text") or "") <= MAX_CONTAINER_CHARS
            ]
        # Left out, not shown: counted with what the budget cut.
        containers_dropped = kept_before - len(graph_neighbours)
        if fill:
            window = ranked[:FILL_WINDOW]
            if not asks_tests:
                # The fill is a bonus spent on further source; tests crowded it
                # out (half of "how are secrets redacted" was test bodies).
                window = self._without_tests(window)
            more = self._pick_seeds(window, FILL_SEEDS, None, secret, seen_nodes, by_part=True)[0]

        def forms(c: Record) -> list[Record]:
            return self._pack_forms(c, redact=secret is not None)

        picked, fitted_seeds, cut = _fit_pack(
            head if repo_map else "",
            [forms(c) for c in seeds],
            [forms(c) for c in graph_neighbours],
            [forms(c) for c in more],
            neighbours == "cite",
            budget,
            measure,
            paged,
            roots,
        )
        if head and budget > 0 and not repo_map:
            ordered = picked if order == "relevance" else _pack_order(picked)
            body = "".join(_cite_block(c, text) for c, text in ordered)
            if measure(head + body) > budget:
                head = shown_map = ""
        # A map nobody asked for is a bonus: leaving it out cuts nothing.
        truncated = cut or (bool(repo_map) and shown_map != full_map)

        picked = picked if order == "relevance" else _pack_order(picked)
        markdown = head + "".join(_cite_block(c, text) for c, text in picked)
        chunks = [{**c, "text": text} for c, text in picked]
        paging: dict[str, Any] = {}
        if paged:
            # A seed too large for the whole page budget can never fit, so it is
            # stepped over (and reported) rather than handed back forever.
            skipped = 1 if seeds and fitted_seeds == 0 else 0
            consumed = fitted_seeds + skipped
            remaining = more_seeds or consumed < len(seeds)
            paging = {
                "next_seed_offset": (seed_offset or 0) + consumed if remaining else None,
                "skipped_seeds": skipped,
            }
        pack_ms = (time.perf_counter() - t_pack) * 1000.0
        total_ms = (time.perf_counter() - t_total) * 1000.0
        timings = {
            "score_ms": round(score_ms, 3),
            "rerank_ms": round(rerank_ms, 3),
            "expand_ms": round(expand_ms, 3),
            "pack_ms": round(pack_ms, 3),
            "total_ms": round(total_ms, 3),
        }
        self.last_timings = timings
        # Per selected part, not per node: two parts of one file are two
        # candidates, and a whole symbol rendered covers each of its parts.
        # A candidate skipped as a copy of admitted code is shown, not omitted:
        # no budget would bring it back (`_fit_pack`'s `shown`).
        # A deferred seed opens the next page: it is not left out.
        shown_seeds = seeds[: fitted_seeds + paging["skipped_seeds"]] if paged else seeds
        # Fillers too: one the budget cut is missing, and one skipped as a copy
        # of an admitted filler is credited to it, for a merge that drops it.
        tallied = (*shown_seeds, *graph_neighbours, *more)
        missing, stands_for = _omission_tally(tallied, forms, picked)
        omitted = missing + containers_dropped
        if credit is not None:
            credit[:] = stands_for
        result: dict[str, Any] = {
            **paging,
            "markdown": markdown,
            "chunks": chunks,
            "seeds": [c for c in chunks if c["why"] == "seed"],
            "neighbors": [c for c in chunks if c["why"] != "seed"],
            "truncated": truncated,  # a long-line fragment is marked in its cite; more budget would not help
            "budget_chars": budget_chars,
            "used_chars": len(markdown),
            "tokens_used": measure_tokens(markdown),
            "tokens_budget": budget_tokens if use_tokens else 0,
            # Which budget governed; a 0 token budget is unlimited, not absent.
            "budget_unit": "tokens" if use_tokens else "characters",
            "query": query,
            # What retrieval selected versus what was rendered (#282).
            "source_text_chars": sum(len(text) for _, text in picked),
            "rendered_context_chars": len(markdown),
            # Unlike `truncated`, which a dropped optional filler leaves False.
            "budget_exhausted": truncated or omitted > 0,
            "omitted_chunk_count": omitted,
            "token_count_method": getattr(measure_tokens, "token_count_method", "caller-supplied"),
            "token_safety_margin": token_margin if use_tokens else 0.0,
        }
        if include_timings:
            result["timings"] = timings
        return result


def _scoped(chunk: Record, path_prefix: str | None, lang: str | None) -> bool:
    """Whether `chunk` is under `path_prefix` and in `lang`; an empty filter admits all."""
    prefix = (path_prefix or "").replace("\\", "/").removeprefix("./").lstrip("/")
    return (chunk.get("path") or "").startswith(prefix) and (
        not lang or (chunk.get("lang") or "").lower() == lang.lower()
    )


def _secret_filter(
    exclude: bool,
    keywords: tuple[str, ...] | list[str] | None,
    dirs: tuple[str, ...] | list[str] | None,
) -> Callable[[str], bool] | None:
    """A secret-path predicate with the caller's extra rules, or None when not excluding."""
    if not exclude:
        return None
    return lambda path: _is_secret_path(path, extra_keywords=keywords, extra_dirs=dirs)


def _expansion_policy(
    shape: str,
    expansion: str | None,
    edge_types: Iterable[str] | None,
    edge_dirs: Mapping[str, tuple[str, ...]] | None,
    min_confidence: float,
) -> tuple[frozenset[str] | None, Mapping[str, tuple[str, ...]] | None, float]:
    """(edge types, direction filter, confidence floor) for pack_context's expansion.

    The question's shape picks the directions; a preset overrides them, and
    explicit `edge_types` / `edge_dirs` override the preset.
    """
    dirs: Mapping[str, tuple[str, ...]] | None = edge_dirs_for(shape)
    types: frozenset[str] | None = None
    if expansion is not None:
        if expansion not in EXPANSION_PRESETS:
            raise ValueError(
                f"unknown expansion preset {expansion!r}; "
                f"expected one of {', '.join(EXPANSION_PRESETS)}"
            )
        p_types, p_dirs, p_conf = EXPANSION_PRESETS[expansion]
        types = p_types
        if p_dirs is not None:
            dirs = p_dirs
        if p_conf is not None and min_confidence >= 1.0:
            min_confidence = p_conf
    if edge_types is not None:
        types = frozenset(edge_types)
    if edge_dirs is not None:
        dirs = dict(edge_dirs)
    elif types is not None and dirs is not None:
        # A named type with no direction rule here is followed both ways.
        dirs = {t: dirs.get(t, ("out", "in")) for t in types}
    return types, dirs, min_confidence


def _pack_order(picked: list[tuple[Record, str]]) -> list[tuple[Record, str]]:
    """A pack's chunks grouped by file, files in the order their best chunk was
    picked (seeds first), lines in reading order within a file.

    Not plain path order: that led answers with whichever file sorted first,
    a CHANGELOG or an unrelated module header, ahead of the top seed.
    """
    rank: dict[str, int] = {}
    for c, _text in picked:
        rank.setdefault(c.get("path") or "", len(rank))
    return sorted(
        picked,
        key=lambda p: (
            rank[p[0].get("path") or ""],
            p[0].get("start_line") or 0,
            p[0].get("id") or "",
        ),
    )


def _without_header(text: str) -> str:
    """A chunk's source lines alone, or `text` when there are none."""
    lines = text.split("\n")
    return "\n".join(lines[_header_len(lines) :]) or text


def _join_parts(parts: Sequence[Record]) -> str | None:
    """The whole body of a symbol split by size, or None if the parts do not line up."""
    from .chunks import MAX_CHARS

    lines: list[str] = []
    for c in parts:
        start, end = c.get("start_line"), c.get("end_line")
        body = _without_header(c.get("text") or "").removesuffix("\n").split("\n")
        # Parts overlap by a few lines.
        if not isinstance(start, int) or not isinstance(end, int) or len(body) != end - start + 1:
            return None
        # A line over MAX_CHARS is cut into parts that all claim its number.
        if any(len(line) >= MAX_CHARS for line in body):
            return None
        at = start - parts[0]["start_line"]
        if at > len(lines):
            return None
        lines[at:] = body
    return "\n".join(lines) if lines else None


def _cut_mid_line(chunk: Mapping[str, Any], parts: Sequence[Record]) -> bool:
    """Does `chunk` show only a piece of a source line the chunker cut in several?"""
    from .chunks import MAX_CHARS

    # A cut piece fills its part to the ceiling, so it is that part's last line.
    cut = {
        p.get("end_line")
        for p in parts
        # The chunker records it; an older index leaves it to be read off the length.
        if p.get("cut_line", True)
        and len(text := p.get("text") or "") >= MAX_CHARS
        and len(_without_header(text).removesuffix("\n").rpartition("\n")[2]) >= MAX_CHARS
    }
    start, end = chunk.get("start_line"), chunk.get("end_line")
    if not isinstance(start, int) or not isinstance(end, int):
        return False
    return any(isinstance(n, int) and start <= n <= end for n in cut)


def _held_by(rec: Record, picked: list[tuple[Record, str]]) -> set[int]:
    """Indexes of picked symbols whose lines a whole symbol `rec` contains."""
    if rec.get("type") != "symbol" or rec.get("citation_only") or rec.get("excerpt_of"):
        return set()
    path, lo, hi = rec.get("path"), rec.get("start_line") or 0, rec.get("end_line") or 0
    return {
        i
        for i, (p, _t) in enumerate(picked)
        if p.get("type") == "symbol"
        and p.get("path") == path
        and lo <= (p.get("start_line") or 0)
        and (p.get("end_line") or 0) <= hi
        and p.get("id") != rec.get("id")
    }


def _fit_pack(  # noqa: C901 - one pass over seeds, neighbours and fill, in budget order
    head: str,
    seeds: list[list[Record]],
    graph_neighbours: list[list[Record]],
    more: list[list[Record]],
    cite_neighbours: bool,
    budget: int,
    measure: Callable[[str], int],
    paged: bool,
    roots: Mapping[Any, Any] | None = None,
) -> tuple[list[tuple[Record, str]], int, bool]:
    """(picked (record, text) pairs, seeds fitted, truncated) under `budget`.

    Each candidate is a list of forms, the first that fits being taken. Seeds
    are spent first, then their neighbours, then `more`. A budget <= 0 is
    unbounded. Measured cumulatively (`head + body + block`), since a token
    counter need not be additive. A candidate whose code an *admitted* form
    already shows is a copy and is skipped; a rejected seed suppresses nothing.
    """
    bounded = budget > 0
    picked: list[tuple[Record, str]] = []
    bodies: set[str] = set()  # the code admitted so far, for copy suppression
    body = ""
    truncated = False

    picked_ids: set[Any] = set()
    picked_symbols_by_path: dict[str, list[tuple[int, int]]] = {}

    def take(rec: Record, text: str) -> bool:
        nonlocal body
        if bounded:
            block = _cite_block(rec, text)
            if measure(head + body + block) > budget:
                return False
            body += block
        picked.append((rec, text))
        rid = rec.get("id")
        if rid is not None:
            picked_ids.add(rid)
        if rec.get("type") == "symbol":
            path_key = str(rec.get("path") or "")
            picked_symbols_by_path.setdefault(path_key, []).append(
                (rec.get("start_line") or 0, rec.get("end_line") or 0)
            )
        bodies.add(" ".join(text.split()))  # whitespace-insensitive: a reindented copy is a copy
        return True

    def take_any(forms: list[Record]) -> bool:
        return any(take(c, c.get("text") or "") for c in forms)

    def shown(c: Record) -> bool:
        """Already picked, inside a symbol that is (a packed class's method), or a copy of one."""
        code = " ".join((c.get("text") or "").split())
        if len(code) >= MIN_COPY_CHARS and code in bodies:
            return True
        cid = c.get("id")
        if cid is not None and cid in picked_ids:
            return True
        if bounded and _held_by(c, picked):
            # The class of a method already packed: the method was the answer, and
            # the class would print its lines twice.
            return True
        if c.get("type") == "symbol":
            c_start = c.get("start_line") or 0
            c_end = c.get("end_line") or 0
            for p_start, p_end in picked_symbols_by_path.get(str(c.get("path") or ""), ()):
                if p_start <= c_start and c_end <= p_end:
                    return True
        return False

    fitted_seeds = 0
    fitted_nodes: set[Any] = set()
    for forms in seeds:
        if bounded and any(shown(c) for c in forms):
            fitted_seeds += 1  # a method of a class already packed, or a copy: shown
            fitted_nodes.add(forms[0].get("node_id"))  # its neighbours stay context
            continue
        if take_any(forms):
            fitted_seeds += 1
            fitted_nodes.add(forms[0].get("node_id"))
            continue
        truncated = True
        if paged:
            # A page is a prefix of the seed order: the seed that did not fit
            # opens the next page instead of being lost.
            break
    if graph_neighbours and not picked:
        # A neighbour without a seed is context without a question; the
        # lexical fill below stands on its own and is still tried.
        graph_neighbours = []
        truncated = True
    if roots:
        # A neighbour of a seed the budget cut is context for code not shown.
        kept = [f for f in graph_neighbours if roots.get(f[-1].get("node_id")) in fitted_nodes]
        truncated = truncated or len(kept) < len(graph_neighbours)
        graph_neighbours = kept
    if cite_neighbours:
        for forms in graph_neighbours:
            c = forms[-1]
            if shown(c):
                continue
            if take({**c, "citation_only": True}, _chunk_signature(c.get("text") or "")):
                # The citation shows this body: an identical neighbour is a copy of it.
                bodies.add(" ".join((c.get("text") or "").split()))
            else:
                truncated = True
        return picked, fitted_seeds, truncated
    ahead = FILL_NEIGHBOURS if more else len(graph_neighbours)
    missed: list[Record] = []

    def oversized(c: Record) -> bool:
        # A neighbour is context: one caller bigger than half the budget would
        # crowd out the answer and every other neighbour, so it is shown compressed.
        return bounded and measure(_cite_block(c, c.get("text") or "")) > budget // 2

    def neighbour(forms: list[Record]) -> None:
        if any(shown(c) for c in forms):
            return
        # Each form on its own size: the joined body of a split caller may be too
        # big while its declaring part still fits.
        if not take_any([c for c in forms if not oversized(c)]):
            missed.append(forms[-1])

    for forms in graph_neighbours[:ahead]:
        neighbour(forms)
    for forms in more:
        if not any(shown(c) for c in forms):
            take_any(forms)  # cut by the budget: `_omission_tally` counts it omitted
    for forms in graph_neighbours[ahead:]:
        neighbour(forms)
    for c in missed:
        # The compressed view shows one line, so its cite must not claim the
        # whole chunk.
        truncated = True
        text = c.get("text") or ""
        short = _compress(text)
        rec = {**_excerpt_record(c, text, short), "text": short}
        if not shown(rec):  # two identical neighbours compress to one block, not two
            take(rec, short)
    return picked, fitted_seeds, truncated


def _first(seq: Iterable[_T]) -> _T | None:
    for item in seq:
        return item
    return None


def _has_vector(vectors: Any, i: int) -> bool:
    """True when `vectors` holds a vector for chunk index `i` (for a diagnostic count)."""
    try:
        return vectors[i] is not None
    except (KeyError, IndexError, TypeError):
        return False


def _dim_mismatch_reason(qvec: Vector, cvecs: Sequence[Vector]) -> str:
    """Empty when every candidate vector matches `qvec`'s width, else a reason.

    Checked here so a width mismatch turns fusion off instead of raising out of
    `_cosine` to the caller.
    """
    qdim = len(qvec)
    bad = sum(1 for v in cvecs if len(v) != qdim)
    if not bad:
        return ""
    return (
        f"{bad} of {len(cvecs)} candidate vectors do not match the query "
        f"vector's dimension ({qdim}); vectors.npy likely mixes more than one "
        f"embedding model -- re-run `repo2graph embed` to rebuild it"
    )


def _cosine(a: Vector, b: Vector) -> float:
    """Cosine similarity over any two sequences of floats (no numpy needed).

    Raises `ValueError` on mismatched lengths rather than scoring a truncation.
    """
    if len(a) != len(b):
        raise ValueError(f"cosine similarity: mismatched vector lengths {len(a)} vs {len(b)}")
    num = na = nb = 0.0
    for x, y in zip(a, b, strict=True):
        num += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return num / math.sqrt(na * nb)


def _fit_lines(text: str, limit: int, measure: Callable[[str], int] = len) -> str:
    """Return the longest whole-line prefix of text that fits within limit units.

    Args:
        text: Input string to truncate at line boundary.
        limit: Maximum allowed budget (characters or tokens).
        measure: Measurement function (defaults to len).

    Returns:
        Truncated string with no broken lines.
    """
    if limit <= 0:
        return ""
    lines = text.split("\n")
    if measure is len:
        total = 0
        n_kept = 0
        for line in lines:
            add = len(line) if n_kept == 0 else len(line) + 1
            if total + add > limit:
                break
            total += add
            n_kept += 1
        return "\n".join(lines[:n_kept])
    kept: list[str] = []
    for line in lines:
        candidate = "\n".join([*kept, line]) if kept else line
        if measure(candidate) > limit:
            break
        kept.append(line)
    return "\n".join(kept)


def _compress(text: str) -> str:
    """Compress a chunk to its metadata header lines plus declaration signature."""
    lines = text.split("\n")
    hdr, i = _first_body_line(lines)
    kept = lines[:hdr]
    if i < len(lines):
        kept.append(lines[i])
    return "\n".join(kept)


_HEADER_PREFIXES = (
    "# imports: ",
    "# defines: ",
    "# section: ",
    "# entry point:",
    "# inherits: ",
    "# called by: ",
    "# decorated by: ",
    "# calls: ",
    "# calls (outside the repo): ",
    "# doc: ",
    "# notebook cell ",
)
_KIND_LINE_RE = re.compile(r"^# [\w-]+: .*\(lines \d+-\d+, [^)]*\)$")
_FILE_LINES_RE = re.compile(r"# file: .*\((?:[^,()]*), (\d+) lines\)\n")
_PART_SUFFIX_RE = re.compile(r"#\d+$")


def _header_len(lines: list[str]) -> int:
    """Count leading generated header lines in chunk text."""
    if not lines or not lines[0].startswith("# file: "):
        return 0
    i = 1
    if i < len(lines) and _KIND_LINE_RE.match(lines[i]):
        i += 1
    while i < len(lines) and lines[i].startswith(_HEADER_PREFIXES):
        i += 1
    return i


def _excerpt_record(chunk: Record, full: str, short: str) -> Record:
    """Update chunk citation range to match lines kept by compression."""
    start = chunk.get("start_line")
    end = chunk.get("end_line")
    rec = {**chunk, "excerpt_of": [start, end]}
    if (
        not isinstance(start, int)
        or chunk.get("type") not in ("symbol", "file")
        or _PART_SUFFIX_RE.search(str(chunk.get("id") or ""))
    ):
        return rec
    lines = full.split("\n")
    hdr = _header_len(lines)
    n_hash, i = _first_body_line(lines)
    shown = list(range(n_hash))
    if i < len(lines):
        shown.append(i)
    body = [x - hdr for x in shown if x >= hdr]
    if body and short.split("\n")[-1] == lines[shown[-1]]:
        rec["start_line"] = start + min(body)
        rec["end_line"] = start + max(body)
        rec["excerpt_exact"] = True
    return rec


# A line start for any client: every break `str.splitlines` or a JS `^`/m regex honours.
_BREAKS = "\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029"
_CITE_LINE_RE = re.compile(f"(^|[{_BREAKS}])([^\\S{_BREAKS}]*### \\[cite:)")


def disarm_cites(text: str) -> str:
    """Prefix a backslash to lines of `text` that start like a cite header, so no
    client takes one for a real header."""
    return _CITE_LINE_RE.sub(r"\1\\\2", text)


def _cite_block(chunk: Record, text: str) -> str:
    """Format markdown citation block header and disarm nested citations."""
    qual = chunk.get("qualname") or chunk.get("name") or ""
    start = chunk.get("start_line") or 1
    end = chunk.get("end_line") or start
    of = chunk.get("excerpt_of")
    mark = ""
    if isinstance(of, (list, tuple)) and len(of) == 2:
        span = f"{of[0] or 1}-{of[1] or of[0] or 1}"
        mark = (
            f" [excerpt of {span}]"
            if chunk.get("excerpt_exact")
            else f" [header and first line only, of {span}]"
        )
    if chunk.get("fragment"):
        mark += f" [fragment: {chunk['fragment']}]"
    nid = chunk.get("node_id") or chunk.get("id") or ""
    nid_tag = f" [{nid}]" if chunk.get("citation_only") and nid else ""
    if chunk.get("route"):
        nid_tag += f" [handles {chunk['route']}]"
    head = (
        f"### [cite: {chunk.get('path') or ''}:{start}-{end}] `{qual}`{nid_tag}{mark} "
        # "DEFINES in of X" reads as "DEFINES X": the neighbour defines (calls) X.
        f"({(chunk.get('why') or '').replace(' in of ', ' ', 1)})"
    )
    disarmed = disarm_cites(text)
    return f"{head}\n{disarmed}\n\n" if disarmed else f"{head}\n\n"


def format_pack(results: Iterable[Record]) -> str:
    """Format retrieval records as delimited text sections."""
    out: list[str] = []
    for r in results:
        path = r.get("path") or ""
        if r.get("repo"):
            path = f"{r['repo']}:{path}"
        qual = r.get("qualname") or r.get("name") or ""
        why = r.get("why") or ""
        text = r.get("text") or ""
        out.append(f"--- {path}::{qual} [{why}]\n{text}")
    return "\n\n".join(out)


# --- Token counters for pack budgets, each saying how exact it is (#290).

heuristic = count_tokens

DEFAULT_TIKTOKEN_ENCODING = "o200k_base"
TOKENIZERS = ("heuristic", "conservative", "tiktoken")


def conservative(text: str) -> int:
    """3 characters per token, rounded up; never 0 for a non-empty string."""
    return -(-len(text) // 3) if text else 0


conservative.token_count_method = "estimate:conservative-3cpt"  # type: ignore[attr-defined]  # noqa: S105


def _tiktoken(encoding: str) -> Callable[[str], int]:
    try:
        import tiktoken
    except ImportError:
        raise ValueError(
            "--tokenizer tiktoken needs the tiktoken package: pip install tiktoken"
        ) from None
    try:
        enc: Any = tiktoken.get_encoding(encoding)
    except (KeyError, ValueError) as exc:
        raise ValueError(f"unknown tiktoken encoding {encoding!r}: {exc}") from None

    def count(text: str) -> int:
        return len(enc.encode(text, disallowed_special=())) if text else 0

    count.token_count_method = f"exact:tiktoken/{encoding}"  # type: ignore[attr-defined]
    return count


def get_token_counter(spec: str | None) -> Callable[[str], int]:
    """`heuristic` (or None), `conservative`, `tiktoken` or `tiktoken:<encoding>`.

    Raises:
        ValueError: An unknown name, or tiktoken asked for and unavailable.
    """
    name, _, arg = (spec or "heuristic").partition(":")
    if name == "heuristic" and not arg:
        return heuristic
    if name == "conservative" and not arg:
        return conservative
    if name == "tiktoken":
        return _tiktoken(arg or DEFAULT_TIKTOKEN_ENCODING)
    raise ValueError(f"unknown tokenizer {spec!r}; expected one of {', '.join(TOKENIZERS)}")
