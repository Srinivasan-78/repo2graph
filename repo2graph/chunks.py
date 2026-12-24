"""Turn graph nodes into retrieval chunks: code text + graph context header."""

import functools
import hashlib
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from typing import Any

MAX_CHARS = 4000
OVERLAP_LINES = 8

# Context caps for headers
MAX_CALLERS = 12
MAX_CALLEES = 12
MAX_EXT_CALLS = 12
MAX_BASES = 6
MAX_IMPORTS = 20
MAX_DEFINES = 40


@functools.lru_cache(maxsize=8)
def _redact(text: str, policy: str, path: str) -> tuple[str, int]:
    # Cached: every symbol on a minified file's one long line has that line as its body,
    # and rescanning it per symbol took minutes.
    from .security import redact_content

    return redact_content(text, policy=policy, path=path)


def _process_chunk_content(
    text: str, nid: str, path: str, policy: str, g: Any
) -> tuple[str | None, int]:
    """Apply secret scanning and redaction policy to chunk text."""
    from .security import _file_kind, count_hidden_unicode

    clean = getattr(g, "clean_texts", None)
    # Clean is per format: a `.py` line that scans clean may not in a `.yml`, nor a
    # `.csv` one in a `.http`, which read as one kind but have rules of their own.
    cache = f"chunk:{_file_kind(path)}:{path.rpartition('.')[2].lower()}"
    if clean is not None and clean.knows(cache, text):
        return text, 0
    hidden = count_hidden_unicode(text)
    if hidden and hasattr(g, "stats"):
        g.stats["hidden_unicode_chars"] += hidden
    if policy == "exclude-file":
        from .security import scan_content_secrets

        if scan_content_secrets(text, path):
            if hasattr(g, "stats"):
                g.stats["skipped_secret_chunks"] += 1
            return None, 0
        if clean is not None and not hidden:
            clean.add(cache, text)
        return text, 0
    elif policy == "redact-match":
        redacted, r_count = _redact(text, policy, path)
        if r_count > 0 and hasattr(g, "stats"):
            g.stats["redacted_secret_chunks"] += r_count
        if clean is not None and not hidden and not r_count:
            clean.add(cache, text)
        return redacted, r_count
    elif policy == "warn-only":
        from .events import emit
        from .security import scan_content_secrets

        findings = scan_content_secrets(text, path)
        if findings:
            emit(
                "secret_detected_in_chunk",
                level="warning",
                node_id=nid,
                path=path,
                findings=[f[0] for f in findings],
            )
        return text, 0
    return text, 0


def _scrub_chunk(text: str | None, path: str, policy: str, sources: "_Sources") -> str | None:
    """`text` without what the file's redaction found elsewhere in it: cut from the file,
    a literal holding the secret may have nothing left that marks it."""
    lang = getattr(sources._g, "secret_files", {}).get(path)
    if text is None or lang is None or policy not in ("redact-match", "exclude-file"):
        return text
    scrubbed = sources.scrubber(path, lang)(text)
    return None if policy == "exclude-file" and scrubbed != text else scrubbed


def _lines(src: str) -> list[str]:
    """Split source the way tree-sitter counts rows: on "\\n" only.

    str.splitlines() also breaks on U+2028/U+2029/U+0085/\\x0b/\\x0c, which
    tree-sitter does not. A trailing "\\r" per line is dropped for CRLF files.
    """
    return [ln[:-1] if ln.endswith("\r") else ln for ln in src.split("\n")]


def _keepends_lf(text: str) -> list[str]:
    """Split on "\\n" only, keeping the newline, so "".join(result) == text.

    The same "\\n"-only rule as `_lines`, but lossless.
    """
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _long_lines(body: str) -> list[int]:
    """Offsets of the lines of `body` too long for one part, which the splitter cuts."""
    if len(body) <= MAX_CHARS:
        return []
    return [i for i, ln in enumerate(body.split("\n")) if len(ln.rstrip("\r")) > MAX_CHARS]


def _cut_mark(part: str, lo: int, hi: int, long_lines: list[int]) -> dict[str, bool]:
    """`cut_line` for a part ending in a line that fills it: whether that is only a piece
    of a source line. A line of exactly `MAX_CHARS` fills a part and is whole."""
    if len(part.removesuffix("\n").rpartition("\n")[2]) < MAX_CHARS:
        return {}
    at = bisect_left(long_lines, lo)
    return {"cut_line": at < len(long_lines) and long_lines[at] <= hi}


def _split(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """The parts of `_split_spans`, without their line offsets."""
    return [part for part, _lo, _hi in _split_spans(text, max_chars)]


def _split_spans(text: str, max_chars: int = MAX_CHARS) -> list[tuple[str, int, int]]:
    """Split on line boundaries, each part with the lines it covers.

    Returns `(part, first, last)` per part: inclusive 0-based offsets into the
    *body's* lines, so each part's citation describes the text beside it. Parts
    overlap by `OVERLAP_LINES`, and a line longer than `max_chars` is cut into
    several parts that all sit on that one source line.
    """
    if len(text) <= max_chars:
        lines = _keepends_lf(text)
        return [(text, 0, max(0, len(lines) - 1))]
    lines = _keepends_lf(text)
    # Cut any line longer than max_chars (minified code, base64) into pieces
    # first, losslessly, so every entry the packer sees is within budget.
    # `owner[k]` is the body line that piece `k` belongs to.
    owner: list[int] = list(range(len(lines)))
    if any(len(ln) > max_chars for ln in lines):
        bounded: list[str] = []
        owner = []
        for idx, ln in enumerate(lines):
            if len(ln) > max_chars:
                for j in range(0, len(ln), max_chars):
                    bounded.append(ln[j : j + max_chars])
                    owner.append(idx)
            else:
                bounded.append(ln)
                owner.append(idx)
        lines = bounded
    out: list[tuple[str, int, int]] = []
    buf: list[str] = []
    size = 0
    i = 0
    while i < len(lines):
        buf, size = [], 0
        start = i
        while i < len(lines) and size < max_chars:
            buf.append(lines[i])
            size += len(lines[i])
            i += 1
        if i < len(lines):
            # Prefer to end at the last blank line in the window's final
            # quarter over cutting wherever the ceiling fell (#287).
            floor = start + max(1, (i - start) * 3 // 4)
            for j in range(i - 1, floor - 1, -1):
                if not lines[j].strip():
                    i = j + 1
                    buf = lines[start:i]
                    break
        out.append(("".join(buf), owner[start], owner[i - 1]))
        if i < len(lines):
            i = max(start + 1, i - OVERLAP_LINES)
    return out


def _conf(text: str, edge: dict[str, Any]) -> str:
    """Label a CALLS edge with its confidence when the call was ambiguous."""
    c = edge.get("confidence", 1.0)
    return text if c >= 1.0 else f"{text} (confidence {c})"


def _neighbour_edge(target: str, edge: dict[str, Any], direction: str) -> dict[str, Any]:
    """Structured form of a callers/callees/bases entry: the target, edge type,
    direction and, only when below 1.0, confidence."""
    d = {"target": target, "edge_type": edge["type"], "edge_direction": direction}
    c = edge.get("confidence", 1.0)
    if c < 1.0:
        d["confidence"] = c
    return d


def build_chunks(g: Any, include_files: bool = True) -> list[dict[str, Any]]:
    """All retrieval chunks as a list (stable public API)."""
    return list(iter_chunks(g, include_files))


_UTF8_PAIR_RE = re.compile(rb"[\xc2-\xf4][\x80-\xbf]")


def _decode_source(raw: bytes) -> str:
    """Decode source bytes into string, respecting UTF BOMs (UTF-8, UTF-16, UTF-32)."""
    if raw.startswith(
        (b"\xef\xbb\xbf", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")
    ):
        for enc in ("utf-8-sig", "utf-16", "utf-32"):
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if _UTF8_PAIR_RE.search(raw):
        return raw.decode("utf-8", "replace")  # UTF-8 with a stray byte: keep its text
    try:
        # Legacy Windows/Latin text: decoded as UTF-8 it quoted `naïve €` as
        # `na�ve �`. One byte per character, so line numbers are unchanged.
        return raw.decode("cp1252")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def _decode_raw(path: str, raw: bytes) -> str:
    if path.lower().endswith(".ipynb"):
        # The code cells at their own lines, not the JSON around them (#398).
        from .parse import notebook_code

        code = notebook_code(raw)
        # A minified notebook yields no cells: keep its text searchable rather than drop it.
        raw = code if code.strip() else raw
    return _decode_source(raw)


# Decoded source the symbol pass may leave cached for the file pass, in
# characters. Within it each file is read once; past it the file pass re-reads.
_RETAIN_CHARS = 32 * 1024 * 1024


class _Sources:
    """Decoded source text per path."""

    def __init__(self, g: Any) -> None:
        self._g = g
        self._cache: dict[str, str] = {}
        self._retained: dict[str, int] = {}
        self._retained_chars = 0
        self._split: tuple[str, list[str]] | None = None
        self._scrubbers: dict[str, Callable[[str], str]] = {}

    def scrubber(self, path: str, lang: str) -> Callable[[str], str]:
        if path not in self._scrubbers:
            from .parse import file_scrubber

            self._scrubbers[path] = file_scrubber(self.get(path), lang)
        return self._scrubbers[path]

    def get(self, path: str) -> str:
        if path in self._cache:
            return self._cache[path]
        from .graph import _safe_read_bytes

        try:
            raw = _safe_read_bytes(self._g.root / path)
            self._cache[path] = _decode_raw(path, self._as_parsed(path, raw))
        except OSError:
            self._unreadable(path)
            self._cache[path] = ""
        return self._cache[path]

    def _unreadable(self, path: str) -> None:
        """A file the build hashed but the chunker could not read: its empty
        chunk text must not be reused by a later incremental build."""
        if path in (getattr(self._g, "file_hashes", None) or {}):
            self._g.stats["files_changed_during_build"] += 1

    def _as_parsed(self, path: str, raw: bytes) -> bytes:
        """`raw`, after noting when it is no longer what the build hashed.

        The chunks are still written (they are what is on disk now), but the
        build's reuse record is withheld, so the next build reads the file again
        instead of trusting a hash that describes other bytes.
        """
        hashes = getattr(self._g, "file_hashes", None)
        known = hashes.get(path) if hashes else None
        if known is not None and hashlib.sha256(raw).hexdigest() != known:
            self._g.stats["files_changed_during_build"] += 1
        return raw

    def lines(self, path: str) -> list[str]:
        """`get(path)` as lines. Symbols arrive grouped by file, so one entry is enough."""
        if self._split is None or self._split[0] != path:
            self._split = (path, _lines(self.get(path)))
        return self._split[1]

    def retain(self, path: str) -> None:
        """Keep `path` cached for a later pass if the budget allows, else drop it."""
        text = self._cache.get(path)
        if not text:
            self.drop(path)
            return
        if path in self._retained:
            return
        if self._retained_chars + len(text) > _RETAIN_CHARS:
            del self._cache[path]
            return
        self._retained[path] = len(text)
        self._retained_chars += len(text)

    def drop(self, path: str) -> None:
        self._cache.pop(path, None)
        self._retained_chars -= self._retained.pop(path, 0)


def _chunk_limit_reached(g: Any, yielded: int, max_chunks: int) -> bool:
    """True once `max_chunks` chunks have been yielded (raising under `fail`)."""
    if max_chunks <= 0 or yielded < max_chunks:
        return False
    if getattr(g, "limit_policy", "warn") == "fail":
        from .graph import GraphLimitExceeded

        raise GraphLimitExceeded(
            f"Chunk limit exceeded: reached {yielded} chunks (max_chunks={max_chunks}). "
            "Use --max-chunks to increase the limit."
        )
    if hasattr(g, "limits_hit"):
        g.limits_hit["chunks_dropped"] = g.limits_hit.get("chunks_dropped", 0) + 1
        if hasattr(g, "_note_limit"):
            g._note_limit(
                "chunks",
                f"repo2graph: warning: chunk ceiling reached at {max_chunks} chunks; "
                f"further chunks are dropped and the graph is partial",
            )
    return True


def _node_label(g: Any, nid: str) -> str:
    n = g.nodes.get(nid)
    if not n:
        return nid
    if n["type"] == "symbol":
        # `path::qualname`, or `path::qualname@L<line>` for a later duplicate, so
        # a label always round-trips to exactly one node.
        return nid.removeprefix("sym:")
    return n.get("path") or n.get("name") or nid


def _symbol_chunks(
    g: Any,
    nid: str,
    n: dict[str, Any],
    lines: list[str],
    out_edges: dict[str, list[dict[str, Any]]],
    in_edges: dict[str, list[dict[str, Any]]],
    policy: str,
    sources: _Sources,
) -> Iterator[dict[str, Any]]:
    """The chunks of one symbol: its body, split by size, under a graph-context header."""
    from .security import clean_identifier

    body = "\n".join(lines[n["start_line"] - 1 : n["end_line"]])
    call_out = [e for e in out_edges[nid] if e["type"] == "CALLS"][:MAX_CALLEES]
    call_in = [e for e in in_edges[nid] if e["type"] == "CALLS"][:MAX_CALLERS]
    callees = [_node_label(g, e["dst"]) for e in call_out]
    callers = [_node_label(g, e["src"]) for e in call_in]
    ext_out = [e for e in out_edges[nid] if e["type"] == "CALLS_EXTERNAL"][:MAX_EXT_CALLS]
    # Header labels are one line each: a stray newline would read as body text.
    ext = [clean_identifier(g.nodes.get(e["dst"], {}).get("name", e["dst"])) for e in ext_out]
    base_out = [e for e in out_edges[nid] if e["type"] == "INHERITS"][:MAX_BASES]
    bases = [_node_label(g, e["dst"]) for e in base_out]
    # An overloaded name fans out to every candidate at 1/n confidence; say so,
    # or a reader follows the wrong edge believing it is the only one.
    out_conf = [_conf(t, e) for t, e in zip(callees, call_out, strict=True)]
    in_conf = [_conf(t, e) for t, e in zip(callers, call_in, strict=True)]
    callee_edges = [
        _neighbour_edge(t, e, "outbound") for t, e in zip(callees, call_out, strict=True)
    ]
    caller_edges = [_neighbour_edge(t, e, "inbound") for t, e in zip(callers, call_in, strict=True)]
    base_edges = [_neighbour_edge(t, e, "outbound") for t, e in zip(bases, base_out, strict=True)]
    header = [f"# file: {n['path']}", ""]  # [1] is the per-part kind line
    if n["path"].lower().endswith(".ipynb"):
        # A notebook is read by cell, not by line of JSON (#398).
        cell = next(
            (
                ln
                for ln in reversed(lines[: n["start_line"]])
                if ln.startswith("# cell ") and ln[7:].isdigit()
            ),
            None,
        )
        if cell:
            header.append(f"# notebook {cell[2:]}")
    if n.get("entrypoint"):
        header.append("# entry point: nothing in this repo calls it — a flow starts here")
    if bases:
        header.append(f"# inherits: {', '.join(bases)}")
    if in_conf:
        header.append(f"# called by: {', '.join(in_conf)}")
    # A decorator is applied to the symbol, not called by its body: own line.
    labelled = [*zip(out_conf, call_out, strict=True), *zip(ext, ext_out, strict=True)]
    decorated = [t for t, e in labelled if e.get("call_kind") == "decorator"]
    body_calls = [t for t, e in labelled[: len(call_out)] if e.get("call_kind") != "decorator"]
    body_ext = [t for t, e in labelled[len(call_out) :] if e.get("call_kind") != "decorator"]
    if decorated:
        header.append(f"# decorated by: {', '.join(decorated)}")
    if body_calls:
        header.append(f"# calls: {', '.join(body_calls)}")
    if body_ext:
        header.append(f"# calls (outside the repo): {', '.join(body_ext)}")
    if n.get("docstring"):
        # Already redacted at graph-build time (`graph._redact_metadata`).
        header.append("# doc: " + " ".join(n["docstring"].splitlines())[:300])
    # Scan and redact the whole body *before* splitting: a secret straddling a
    # split boundary (e.g. a PEM key) escapes per-slice scanning. Redaction is
    # line-preserving, so citations stay intact.
    proc_body, _ = _process_chunk_content(body, nid, n["path"], policy, g)
    proc_body = _scrub_chunk(proc_body, n["path"], policy, sources)
    body_spans = _split_spans(proc_body) if proc_body is not None else []
    if len(body_spans) > 1 and all(hi == 0 for _, _, hi in body_spans):
        # One huge line (minified code): a one-line function on it became
        # hundreds of 4 KB chunks of its neighbours. Keep the parts from its name
        # through the brace that closes its body.
        named = re.compile(rf"(?<![\w$]){re.escape(n['name'])}(?![\w$])")  # `f1`, not `f10`
        body_spans = _own_parts(proc_body or "", body_spans, named) or body_spans[:1]
    long_lines = _long_lines(proc_body or "")
    for i, (part, lo, hi) in enumerate(body_spans):
        # Clamped to the symbol's own end, in case redaction changed the count.
        p_start = min(n["end_line"], n["start_line"] + lo)
        p_end = min(n["end_line"], n["start_line"] + hi)
        header[1] = f"# {n['kind']}: {n['qualname']}  (lines {p_start}-{p_end}, {n['lang']})"
        yield {
            "id": f"{nid}#{i}" if i else nid,
            "node_id": nid,
            "type": "symbol",
            "kind": n["kind"],
            "path": n["path"],
            "lang": n["lang"],
            "name": n["name"],
            "qualname": n["qualname"],
            "start_line": p_start,
            "end_line": p_end,
            "entrypoint": bool(n.get("entrypoint")),
            "callers": callers,
            "callees": callees,
            "callees_external": ext,
            "caller_edges": caller_edges,
            "callee_edges": callee_edges,
            "base_edges": base_edges,
            "text": "\n".join(header) + "\n" + part,
            **_cut_mark(part, lo, hi, long_lines),
            # Only on a symbol too large for one chunk (#287).
            **(
                {"split": {"part": i + 1, "of": len(body_spans), "by": "size"}}
                if len(body_spans) > 1
                else {}
            ),
        }


def _own_parts(
    body: str, parts: list[tuple[str, int, int]], named: re.Pattern[str]
) -> list[tuple[str, int, int]]:
    """The parts of a one-line `body` from the symbol's name to the `}` closing it.

    shortcut: braces inside strings count too, so a `"}"` literal can end the span early;
    upgrade with a JS tokenizer if a real minified bundle splits that way."""
    m = named.search(body)
    if m is None:
        return []
    depth, end, opened = 0, len(body), False
    for i in range(m.end(), len(body)):
        c = body[i]
        if c == "{":
            depth, opened = depth + 1, True
        elif c == "}" and opened:
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    kept, pos = [], 0
    for part in parts:
        a = body.find(part[0], pos)
        a = pos if a < 0 else a
        if a + len(part[0]) > m.start() and a < end:
            kept.append(part)
        pos = a + 1
    return kept


#: Stands in a file's leftover text for a symbol cut out of it (`_residual`).
CUT_MARKER = "... (lines {}-{} cited separately)"
CUT_MARKER_RE = re.compile(r"\.\.\. \(lines \d+-\d+ cited separately\)")


def _residual(lines: list[str], spans: list[tuple[int, int]]) -> tuple[str, list[int]] | None:
    """(body, source line of each body line) of a file with its symbol spans cut
    out, or None when under 40 characters remain. A cut between kept lines leaves
    a marker line: without it the residual read as contiguous lines under a cite
    that spans the cuts."""
    rows: list[tuple[str, int, bool]] = []  # (text, source line, is a marker)
    cur = 1
    for s, e in spans:
        # Bounded by the source as read now: a file shortened during the build.
        rows += [(lines[i - 1], i, False) for i in range(cur, min(s, len(lines) + 1))]
        if e >= cur:
            rows.append((CUT_MARKER.format(max(s, cur), e), max(s, cur), True))
        cur = max(cur, e + 1)
    rows += [(lines[i - 1], i, False) for i in range(cur, len(lines) + 1)]
    real = [i for i, (text, _, marker) in enumerate(rows) if text.strip() and not marker]
    if not real:
        return None
    rows = rows[real[0] : real[-1] + 1]
    if len("\n".join(text for text, _, marker in rows if not marker).strip()) < 40:
        return None
    body = "\n".join(text for text, _, _ in rows)
    return body, [line for _, line, _ in rows]


_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
_MD_FENCE_RE = re.compile(r"^\s*(`{3,}(?!.*`)|~{3,})(.*)")
_MD_TITLE_CHARS = 80  # a title is repeated in the header of every section below it
_MD_DOC_EXTS = (".md", ".mdx")


def _markdown_sections(lines: list[str]) -> list[tuple[str, int, int, str]]:
    """Split markdown lines into (section_path, 1-based start, end, body) spans."""
    sections: list[tuple[str, int, int, str]] = []
    stack: list[tuple[int, str]] = []
    cur_start = 1
    cur_lines: list[str] = []
    cur_path = ""
    fence = ""  # the run of backticks or tildes that opened the current code block

    for idx, ln in enumerate(lines, 1):
        if f := _MD_FENCE_RE.match(ln):
            if not fence:
                fence = f.group(1)
            elif f.group(1).startswith(fence) and not f.group(2).strip():
                fence = ""
            cur_lines.append(ln)
            continue
        m = None if fence else _MD_HEADING_RE.match(ln)
        if m:
            if cur_lines and any(line.strip() for line in cur_lines):
                sections.append((cur_path, cur_start, idx - 1, "\n".join(cur_lines)))
            level = len(m.group(1))
            title = m.group(2).rstrip()
            bare = title.rstrip("#")
            if bare != title and bare[-1:].isspace():  # `## Title ##`, not `# C#`
                title = bare.rstrip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title[:_MD_TITLE_CHARS]))
            cur_path = " > ".join(t for _lvl, t in stack)
            cur_start = idx
            cur_lines = [ln]
        else:
            cur_lines.append(ln)

    if cur_lines and any(line.strip() for line in cur_lines):
        sections.append((cur_path, cur_start, len(lines), "\n".join(cur_lines)))
    return sections


def _file_chunks(
    g: Any,
    nid: str,
    n: dict[str, Any],
    src: str,
    spans: list[tuple[int, int]],
    out_edges: dict[str, list[dict[str, Any]]],
    policy: str,
    sources: _Sources,
) -> Iterator[dict[str, Any]]:
    """The chunks of one file: the whole file, or its residual once symbols are cut out."""
    if not src.strip():
        return
    lines = _lines(src)
    span_start: int | None
    span_end: int | None
    if spans:
        residual = _residual(lines, sorted(spans))
        if residual is None:
            return
        body, line_map = residual
        label_kind = "file_residual"
        span_start = line_map[0] if line_map else None
        span_end = line_map[-1] if line_map else None
    else:
        body, label_kind = "\n".join(_lines(src)), "file"  # CRLF: no stray `\r` per line
        span_start, span_end = 1, n.get("lines", 0)
        line_map = list(range(1, body.count("\n") + 2))
    imports = [e.get("target", "") for e in out_edges[nid] if e["type"] == "IMPORTS"][:MAX_IMPORTS]
    defines = [
        g.nodes.get(e["dst"], {}).get("qualname", e["dst"])
        for e in out_edges[nid]
        if e["type"] == "DEFINES"
    ][:MAX_DEFINES]
    header = [f"# file: {n['path']} ({n.get('lang')}, {n.get('lines')} lines)"]
    if imports:
        header.append(f"# imports: {', '.join(i for i in imports if i)}")
    if defines:
        header.append(f"# defines: {', '.join(defines)}")
    # Whole-body scan before any split, as for symbols: a heading is repeated in the
    # headers of its sections, so those must be cut from the redacted text.
    proc_body, _ = _process_chunk_content(body, nid, n["path"], policy, g)
    proc_body = _scrub_chunk(proc_body, n["path"], policy, sources)
    # Only split Markdown by headings when the file exceeds MAX_CHARS so small
    # docs remain a single chunk (preserving golden/compat baselines).
    if (
        proc_body is not None
        and not spans
        and len(body) > MAX_CHARS
        and n["path"].lower().endswith(_MD_DOC_EXTS)
    ):
        sections = _markdown_sections(_lines(proc_body))
        if len(sections) > 1:
            chunk_idx = 0
            for sec_path, sec_start, sec_end, sec_body in sections:
                sec_header = list(header)
                if sec_path:
                    sec_header.append(f"# section: {sec_path}")
                long_lines = _long_lines(sec_body)
                for part, lo, hi in _split_spans(sec_body):
                    md_start = min(sec_end, sec_start + lo)
                    md_end = min(sec_end, sec_start + hi)
                    yield {
                        "id": f"{nid}#{chunk_idx}" if chunk_idx else nid,
                        "node_id": nid,
                        "type": label_kind,
                        "kind": n.get("file_type", "other"),
                        "path": n["path"],
                        "lang": n.get("lang"),
                        "name": n["name"],
                        "qualname": n["path"],
                        "start_line": md_start,
                        "end_line": md_end,
                        "entrypoint": False,
                        "callers": [],
                        "callees": [],
                        "callees_external": [],
                        "caller_edges": [],
                        "callee_edges": [],
                        "base_edges": [],
                        "text": "\n".join(sec_header) + "\n" + part,
                        **_cut_mark(part, lo, hi, long_lines),
                    }
                    chunk_idx += 1
            return

    body_spans = _split_spans(proc_body) if proc_body is not None else []
    long_lines = _long_lines(proc_body or "")
    for i, (part, lo, hi) in enumerate(body_spans):
        p_start: int | None
        p_end: int | None
        if line_map:
            p_start = line_map[min(lo, len(line_map) - 1)]
            p_end = line_map[min(hi, len(line_map) - 1)]
        else:
            p_start, p_end = span_start, span_end
        yield {
            "id": f"{nid}#{i}" if i else nid,
            "node_id": nid,
            "type": label_kind,
            "kind": n.get("file_type", "other"),
            "path": n["path"],
            "lang": n.get("lang"),
            "name": n["name"],
            "qualname": n["path"],
            "start_line": p_start,
            "end_line": p_end,
            "entrypoint": False,
            "callers": [],
            "callees": [],
            "callees_external": [],
            "caller_edges": [],
            "callee_edges": [],
            "base_edges": [],
            "text": "\n".join(header) + "\n" + part,
            **_cut_mark(part, lo, hi, long_lines),
        }


def iter_chunks(
    g: Any, include_files: bool = True, max_chunks: int = 0
) -> Iterator[dict[str, Any]]:
    """Yield chunk dicts ready for embedding, one at a time.

    A generator, so write_jsonl streams the single biggest allocation straight
    to disk. A file's source leaves the cache once its last symbol is emitted.
    """
    if max_chunks == 0 and hasattr(g, "config") and getattr(g.config, "max_chunks", 0) > 0:
        max_chunks = g.config.max_chunks
    out_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    in_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in g.edges:
        out_edges[e["src"]].append(e)
        in_edges[e["dst"]].append(e)

    # Content redaction is governed by --secret-policy alone: --include-secrets
    # only lifts the secret-PATH refusal and must never turn off text scanning.
    policy = getattr(getattr(g, "config", None), "secret_policy", "redact-match")
    _redact.cache_clear()  # per build: a test or caller may swap the scanner between builds
    sources = _Sources(g)
    covered: dict[str, list[tuple[int, int]]] = defaultdict(list)
    # Symbols left per file, so its source can leave the cache once done.
    pending = Counter(n["path"] for n in g.nodes.values() if n["type"] == "symbol")
    yielded = 0

    for nid, n in g.nodes.items():
        if n["type"] != "symbol":
            continue
        lines = sources.lines(n["path"])
        covered[n["path"]].append((n["start_line"], n["end_line"]))
        for chunk in _symbol_chunks(g, nid, n, lines, out_edges, in_edges, policy, sources):
            if _chunk_limit_reached(g, yielded, max_chunks):
                return
            yielded += 1
            yield chunk
        pending[n["path"]] -= 1
        if pending[n["path"]] <= 0:
            if include_files:
                sources.retain(n["path"])  # the file pass reads it next
            else:
                sources.drop(n["path"])

    if not include_files:
        return

    for nid, n in g.nodes.items():
        if n["type"] != "file":
            continue
        src = sources.get(n["path"])
        if lang := getattr(g, "secret_files", {}).get(n["path"]):
            sources.scrubber(n["path"], lang)
        sources.drop(n["path"])  # nothing else reads this file's text
        kept = covered.get(n["path"], [])
        for chunk in _file_chunks(g, nid, n, src, kept, out_edges, policy, sources):
            if _chunk_limit_reached(g, yielded, max_chunks):
                return
            yielded += 1
            yield chunk
