"""What changed structurally between two builds of a graph (#395).

One computation behind three outputs: `repo2graph diff`, the per-build
`human/CHANGELOG.md` (`graphdiff.py`), and through that file the GitHub
Action's job summary.

Two choices make the output readable rather than merely complete:

- **Renames are paired, not reported as delete + add.** A symbol id is
  `sym:<path>::<qualname>`, so moving a file renames every symbol in it. A
  removed and an added symbol of the same kind with the same body are one
  symbol renamed or moved; with the same qualname but a different body they
  are a *possible* rename, and are labelled so rather than guessed.
- **Confidence-only edge changes are not changes.** Adding one `get` anywhere
  shifts the `1/n` confidence of every ambiguous `get` call in the repository.
  An edge counts as changed when its source, target or type does; confidence
  moves are counted, and listed only on request.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import posixpath
import re
import shlex
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from copy import copy
from functools import cached_property, lru_cache, partial
from inspect import signature
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from . import safeio
from .edgemeta import (
    constructor_class,
    counts_as_call,
    is_test_path,
    same_name_constructor,
)
from .export import AGENT_DIR, atomic_write, make_path, md_name
from .export import path as artifact_path
from .graph import Graph
from .imports import _js_uncomment
from .parse import EXT_LANG, JS_REGEX_LITERAL
from .query import read_jsonl
from .security import MAX_QUALNAME_CHARS, clean_identifier

if TYPE_CHECKING:
    from .loaders import Loaders

Record = dict[str, Any]

GIT_DIFF_TIMEOUT = 120


def body_hashes(chunks: Iterable[Record]) -> dict[str, str]:
    """node id -> sha256 of its source lines, for symbols held in one chunk.

    The chunk header names the file, so it is cut off: the last
    `end_line - start_line + 1` lines are the body. A symbol split across
    several chunks gets no hash and is never paired as an exact rename.
    The symbol's own name is masked, so a plain rename (def line and any
    recursive call changed, nothing else) still hashes the same.
    """
    out: dict[str, str] = {}
    for c in chunks:
        nid = c.get("node_id")
        start, end = c.get("start_line"), c.get("end_line")
        if not nid or c.get("split") or not isinstance(start, int) or not isinstance(end, int):
            continue
        lines = (c.get("text") or "").split("\n")
        body = "\n".join(lines[-(end - start + 1) :]) if end >= start else ""
        name = str(nid).rpartition("::")[2].rpartition(".")[2]
        # Identifiers only: `return "red"` vs `return "blue"` is a real change.
        if re.fullmatch(r"\w+", name):
            # One regex for every plain name: compiling one per symbol dominated the diff.
            parts = _STRING_OR_WORD_RE.split(body)
            parts[1::2] = ["\0" if t == name else t for t in parts[1::2]]
            body = "".join(parts)
        elif name:  # `empty?`, `operator<<`
            body = _string_or_name_re(name).sub(partial(_mask_name, name), body)
        out[nid] = hashlib.sha256(body.encode("utf8", "surrogateescape")).hexdigest()
    return out


_STRING = r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
_STRING_OR_WORD_RE = re.compile(rf"({_STRING}|\w+)")


def _mask_name(name: str, m: re.Match[str]) -> str:
    return "\0" if m.group(0) == name else m.group(0)


def _string_or_name_re(name: str) -> re.Pattern[str]:
    """A string literal (left as is) or a whole-word `name` (masked)."""
    return re.compile(rf"({_STRING}|\b{re.escape(name)}\b)")


def _edge_key(e: Record) -> tuple[Any, Any, Any]:
    return (e.get("src"), e.get("dst"), e.get("type"))


def _pair_renames(
    removed: dict[str, Record],
    added: dict[str, Record],
    old_hash: dict[str, str],
    new_hash: dict[str, str],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """(renames, possible renames) between removed and added symbols, one-to-one."""

    def kind(n: Record) -> tuple[Any, Any]:
        return (n.get("type"), n.get("kind"))

    renames: list[dict[str, str]] = []
    by_body: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for nid, n in added.items():
        if n.get("type") == "symbol" and nid in new_hash:
            by_body[(*kind(n), new_hash[nid])].append(nid)
    # A pair needs one candidate on each side; two identical removed bodies are ambiguous.
    old_bodies = Counter(
        (*kind(n), old_hash[nid])
        for nid, n in removed.items()
        if n.get("type") == "symbol" and nid in old_hash
    )
    for nid in sorted(removed):
        n = removed[nid]
        if n.get("type") != "symbol" or nid not in old_hash:
            continue
        cands = by_body.get((*kind(n), old_hash[nid]), [])
        if len(cands) == 1 and old_bodies[(*kind(n), old_hash[nid])] == 1:
            renames.append({"from": nid, "to": cands.pop(), "match": "same body"})
    paired_old = {r["from"] for r in renames}
    paired_new = {r["to"] for r in renames}

    possible: list[dict[str, str]] = []
    by_qual: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for nid, n in added.items():
        if n.get("type") == "symbol" and nid not in paired_new:
            by_qual[(*kind(n), n.get("qualname"))].append(nid)
    old_quals = Counter(
        (*kind(n), n.get("qualname"))
        for nid, n in removed.items()
        if n.get("type") == "symbol" and nid not in paired_old
    )
    for nid in sorted(removed):
        n = removed[nid]
        if n.get("type") != "symbol" or nid in paired_old:
            continue
        cands = by_qual.get((*kind(n), n.get("qualname")), [])
        if len(cands) == 1 and old_quals[(*kind(n), n.get("qualname"))] == 1:
            possible.append({"from": nid, "to": cands.pop(), "match": "same name, body changed"})
    return renames, possible


def _pair_files(
    removed: dict[str, Record], added: dict[str, Record], symbol_pairs: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Removed files whose paired symbols all moved to one added file."""
    targets: dict[str, set[str]] = defaultdict(set)
    for r in symbol_pairs:
        old_path, new_path = removed[r["from"]].get("path"), added[r["to"]].get("path")
        if old_path and new_path:
            targets[f"file:{old_path}"].add(f"file:{new_path}")
    taken: set[str] = set()
    out = []
    for fid in sorted(targets):
        (dest,) = targets[fid] if len(targets[fid]) == 1 else (None,)
        if fid in removed and dest in added and dest not in taken:
            taken.add(dest)
            out.append({"from": fid, "to": dest, "match": "its symbols moved"})
    return out


def diff_graphs(
    old_nodes: Iterable[Record],
    old_edges: Iterable[Record],
    new_nodes: Iterable[Record],
    new_edges: Iterable[Record],
    *,
    old_chunks: Iterable[Record] = (),
    new_chunks: Iterable[Record] = (),
    detect_renames: bool = True,
) -> dict[str, Any]:
    """The structural difference from the old graph to the new one.

    Returns a dict of sorted lists: `added_nodes`, `removed_nodes`, `renamed`,
    `possible_renames`, `added_edges`, `removed_edges`,
    `confidence_changed_edges`, and `callers_changed` (per node present in
    both builds, the CALLS sources gained and lost). Node and edge entries are
    the records themselves.
    """
    old_n = {n["id"]: n for n in old_nodes if "id" in n}
    new_n = {n["id"]: n for n in new_nodes if "id" in n}
    removed = {nid: n for nid, n in old_n.items() if nid not in new_n}
    added = {nid: n for nid, n in new_n.items() if nid not in old_n}

    renames: list[dict[str, str]] = []
    possible: list[dict[str, str]] = []
    if detect_renames and removed and added:
        renames, possible = _pair_renames(
            removed, added, body_hashes(old_chunks), body_hashes(new_chunks)
        )
        renames += _pair_files(removed, added, renames + possible)
    # Paired symbols are reported in their own sections, not as added/removed.
    # Only exact renames rewrite ids for the edge comparison: an edge of a
    # moved symbol is the same edge, but a possible rename is a guess and must
    # not hide a change.
    alias: dict[Any, Any] = {r["from"]: r["to"] for r in renames}
    for r in renames + possible:
        removed.pop(r["from"], None)
        added.pop(r["to"], None)

    def moved(e: Record) -> Record:
        src, dst = e.get("src"), e.get("dst")
        if src in alias or dst in alias:
            e = {**e, "src": alias.get(src, src), "dst": alias.get(dst, dst)}
        return e

    old_as_new = [(moved(e), e) for e in old_edges]
    old_e = {_edge_key(m): m for m, _ in old_as_new}
    new_e = {_edge_key(e): e for e in new_edges}
    added_edges = [e for k, e in new_e.items() if k not in old_e]
    # Reported under the ids it had: a removed edge lives only in the old graph.
    removed_edges = list(
        {_edge_key(m): e for m, e in old_as_new if _edge_key(m) not in new_e}.values()
    )
    conf_changed = [
        {"edge": e, "was": old_e[k].get("confidence"), "now": e.get("confidence")}
        for k, e in new_e.items()
        if k in old_e and old_e[k].get("confidence") != e.get("confidence")
    ]

    def callers(edges: Iterable[Record]) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for e in edges:
            src, dst = e.get("src"), e.get("dst")
            if e.get("type") == "CALLS" and src is not None and dst is not None:
                out[dst].add(src)
        return out

    old_callers, new_callers = callers(old_e.values()), callers(new_e.values())
    callers_changed = []
    for nid in sorted(set(old_callers) | set(new_callers)):
        if nid not in new_n:
            continue
        gained = sorted(new_callers.get(nid, set()) - old_callers.get(nid, set()))
        lost = sorted(old_callers.get(nid, set()) - new_callers.get(nid, set()))
        if gained or lost:
            callers_changed.append({"node": nid, "gained": gained, "lost": lost})

    def edge_sort(e: Record) -> tuple[str, str, str]:
        return (e.get("type") or "", e.get("src") or "", e.get("dst") or "")

    return {
        "added_nodes": sorted(added.values(), key=lambda n: n["id"]),
        "removed_nodes": sorted(removed.values(), key=lambda n: n["id"]),
        "renamed": renames,
        "possible_renames": possible,
        "added_edges": sorted(added_edges, key=edge_sort),
        "removed_edges": sorted(removed_edges, key=edge_sort),
        "confidence_changed_edges": sorted(conf_changed, key=lambda c: edge_sort(c["edge"])),
        "callers_changed": callers_changed,
    }


def diff_indexes(old_dir: str | Path, new_dir: str | Path) -> dict[str, Any]:
    """`diff_graphs` over two index directories' nodes, edges and chunks."""
    from .export import path as artifact_path
    from .query import read_jsonl

    def load(d: str | Path, name: str) -> list[Record]:
        p = artifact_path(d, name)
        return read_jsonl(p) if p.exists() else []

    return diff_graphs(
        load(old_dir, "nodes.jsonl"),
        load(old_dir, "edges.jsonl"),
        load(new_dir, "nodes.jsonl"),
        load(new_dir, "edges.jsonl"),
        old_chunks=load(old_dir, "chunks.jsonl"),
        new_chunks=load(new_dir, "chunks.jsonl"),
    )


def render_text(d: dict[str, Any], *, limit: int = 50, show_confidence: bool = False) -> str:
    """The diff as plain text, each list capped at `limit` lines."""

    def capped(lines: list[str]) -> list[str]:
        if len(lines) > limit:
            return [*lines[:limit], f"  ... and {len(lines) - limit} more"]
        return lines

    def edge(e: Record) -> str:
        return f"{e.get('type')}: {e.get('src')} -> {e.get('dst')}"

    syms_add = [n for n in d["added_nodes"] if n.get("type") == "symbol"]
    syms_del = [n for n in d["removed_nodes"] if n.get("type") == "symbol"]
    files_moved = [r for r in d["renamed"] if str(r["from"]).startswith("file:")]
    syms_renamed = [r for r in d["renamed"] if r not in files_moved]
    out = [
        f"symbols: +{len(syms_add)} -{len(syms_del)}, {len(syms_renamed)} renamed, "
        f"{len(d['possible_renames'])} possible renames; {len(files_moved)} files moved",
        f"edges: +{len(d['added_edges'])} -{len(d['removed_edges'])} "
        f"({len(d['confidence_changed_edges'])} confidence-only changes not counted)",
    ]
    sections: list[tuple[str, list[str]]] = [
        ("added symbols", [f"  + {n['id']}" for n in syms_add]),
        ("removed symbols", [f"  - {n['id']}" for n in syms_del]),
        ("moved files", [f"  {r['from']} -> {r['to']}" for r in files_moved]),
        ("renamed (same body)", [f"  {r['from']} -> {r['to']}" for r in syms_renamed]),
        (
            "possible renames (same name, body changed)",
            [f"  {r['from']} -> {r['to']}" for r in d["possible_renames"]],
        ),
        (
            "callers changed",
            [
                f"  {c['node']}: "
                + ", ".join([*("+" + s for s in c["gained"]), *("-" + s for s in c["lost"])])
                for c in d["callers_changed"]
            ],
        ),
        ("added edges", [f"  + {edge(e)}" for e in d["added_edges"]]),
        ("removed edges", [f"  - {edge(e)}" for e in d["removed_edges"]]),
    ]
    if show_confidence:
        sections.append(
            (
                "confidence changed",
                [
                    f"  {edge(c['edge'])}: {c['was']} -> {c['now']}"
                    for c in d["confidence_changed_edges"]
                ],
            )
        )
    for title, lines in sections:
        if lines:
            out += ["", f"{title}:", *capped(lines)]
    return "\n".join(out) + "\n"


def _format_sym(nid: str) -> str:
    """Format node ID for human and CI display (e.g. sym:pkg/a.py::b -> pkg/a.py::b)."""
    if nid.startswith("sym:"):
        return nid[4:]
    if nid.startswith("route:"):
        return nid[6:]
    if nid.startswith("file:"):
        return nid[5:]
    return nid


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_C_ESCAPE_RE = re.compile(r"\\([0-7]{3}|.)")
_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _unquote_git_path(name: str) -> str:
    """A path as git prints it: plain, or C-quoted with octal-escaped bytes."""
    name = name.rstrip("\t")  # git ends a `+++` name that holds a space with a tab
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    out = bytearray()
    pos = 0
    body = name[1:-1]
    for m in _C_ESCAPE_RE.finditer(body):
        out += body[pos : m.start()].encode("utf8", "surrogateescape")
        esc = m.group(1)
        out.append(int(esc, 8) & 0xFF if len(esc) == 3 else _C_ESCAPES.get(esc, ord(esc) & 0xFF))
        pos = m.end()
    out += body[pos:].encode("utf8", "surrogateescape")
    return out.decode("utf8", "surrogateescape")


def _header_path(header: list[str]) -> str | None:
    """The file one `diff --git` block is about, from its lines before the first hunk.

    The `diff --git` line itself is the last resort: it separates the two names
    with a space that the names may hold too, so it is only unambiguous when
    they are equal (which every block without the other lines has).
    """
    by_prefix: dict[str, str] = {}
    for line in header[1:]:
        for prefix in ("rename to ", "copy to ", "+++ ", "--- "):
            if line.startswith(prefix):
                by_prefix.setdefault(prefix, _unquote_git_path(line[len(prefix) :]))
    for prefix in ("rename to ", "copy to "):
        if prefix in by_prefix:
            return by_prefix[prefix]
    for prefix, side in (("+++ ", "b/"), ("--- ", "a/")):
        if by_prefix.get(prefix, "").startswith(side):
            return by_prefix[prefix][2:]
    names = header[0][len("diff --git ") :]
    half = len(names) // 2
    old, new = _unquote_git_path(names[:half]), _unquote_git_path(names[half + 1 :])
    if names[half : half + 1] == " " and old[:2] == "a/" and new[:2] == "b/" and old[2:] == new[2:]:
        return new[2:]
    _, sep, new = names.rpartition(" b/")
    return new or None if sep else None


class DiffSpans(dict[str, list[tuple[int, int]]]):
    """path -> changed line spans, plus which of those paths the diff deletes.

    A plain dict to every caller that compares or iterates it; `deleted` is for
    test selection, which must not hand a runner a file that no longer exists.
    """

    deleted: set[str]
    #: Why these spans may miss a change; each makes a test selection incomplete.
    incomplete: list[str]

    #: path -> names of definitions the diff removes and does not add back.
    removed_defs: dict[str, set[str]]
    #: path -> (name, old line) of each of those, to tell `A.f` from `B.f` in one file.
    removed_at: dict[str, set[tuple[str, int]]]
    #: path -> spans of hunks that remove more lines than they add.
    shrunk: dict[str, list[tuple[int, int]]]

    def __init__(self) -> None:
        super().__init__()
        self.deleted = set()
        self.incomplete = []
        self.removed_defs = {}
        self.removed_at = {}
        self.shrunk = {}


# The line-comment marker of a file type, for hunks that change no code.
_LINE_COMMENT = {
    **dict.fromkeys((".py", ".pyi", ".rb", ".sh", ".bash"), "#"),
    **dict.fromkeys(
        (
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".ts",
            ".tsx",
            ".go",
            ".rs",
            ".java",
            ".kt",
            ".cs",
            ".swift",
            ".c",
            ".h",
            ".cc",
            ".cpp",
            ".hpp",
            ".scala",
            ".php",
            ".dart",
        ),
        "//",
    ),
}


#: Comments that change behaviour: build tags, shebang, encoding and pragma-style magic comments.
_DIRECTIVE_PREFIXES = (
    "//go:",
    "// +build",
    "#!",
    "# frozen_string_literal:",
    "# -*-",
    "# type:",
    "# noqa",
    "# pragma",
    "# shellcheck",
    "# rubocop",
)


def _inert(path: str, body: list[str], hunk: list[str]) -> bool:
    """Whether a hunk's added and removed lines are all blank or line comments.

    Not when the hunk may sit in a string (a triple-quoted return value, a JS template), whose
    `#` or `//` is text, nor for Rust doc comments, whose examples run as doc tests.
    shortcut: the string test reads only the hunk and its context lines; a string opened
    further up still passes, upgrade by reading the file if that bites."""
    marker = _LINE_COMMENT.get(PurePosixPath(path).suffix.lower())
    if marker is None or any(q in ln for ln in hunk for q in ('"""', "'''", "`")):
        return False
    return all(
        not (text := ln[1:].strip())
        or (text.startswith(marker) and not text.startswith(("///", "//!", *_DIRECTIVE_PREFIXES)))
        for ln in body
    )


#: A definition line: `def f`, `function f`, `func (r *T) F`, `pub fn f`, `class C`, Kotlin
#: `private suspend fun f`, Swift `public func f`, Rust `pub const unsafe fn f`.
_DEF_LINE_RE = re.compile(
    r"^\s*(?:(?:export|default|pub(?:\([^)]*\))?|async|static|public|private|internal|protected"
    r"|override|suspend|open|inline|const|unsafe|final|abstract)\s+)*"
    r"(?:def|function\*?|func|fun|fn|class)\s+(?:<[^>]*>\s*)?(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_$][\w$]*)"
)
#: A type declaration, whose indented body is no module code: `public static class X {`,
#: `internal sealed class X`, Kotlin `data class` / `object`, `interface`, Rust `impl X {`.
_TYPE_LINE_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|sealed|open|data|partial"
    r"|export|default|inline|value|annotation|readonly|pub(?:\([^)]*\))?)\s+)*"
    r"(?:class|interface|object|struct|enum|record|trait|impl|namespace)\b"
)
#: A removed line at column 0 that is not part of a definition: module code went with it.
_MODULE_LINE_RE = re.compile(r"[^\s@#/})\]*]")


def _removed_defs(hunk: list[str], old_start: int) -> tuple[set[tuple[str, int]], bool]:
    """((name, old line) of each definition a hunk removes and does not add back, whether
    the hunk changes nothing but whole definitions removed)."""
    gone: set[tuple[str, int]] = set()
    old = old_start
    for ln in hunk:
        if ln[:1] == "-" and (m := _DEF_LINE_RE.match(ln[1:])):
            gone.add((m["name"], old))
        old += ln[:1] != "+"
    back = {m["name"] for ln in hunk if ln[:1] == "+" and (m := _DEF_LINE_RE.match(ln[1:]))}
    body = [ln for ln in hunk if ln[:1] in ("+", "-")]
    whole = bool(gone) and all(
        ln[:1] == "-" and (_DEF_LINE_RE.match(ln[1:]) or not _MODULE_LINE_RE.match(ln[1:2]))
        for ln in body
    )
    return {g for g in gone if g[0] not in back}, whole


def _code_runs(hunk: list[str], new_start: int) -> list[tuple[int, int]]:
    """The new-side spans of a hunk's added non-blank lines, blank runs cut out; none when
    the hunk removes lines (its span then marks the gap) or adds only blank lines."""
    if any(ln[:1] == "-" for ln in hunk):
        return []
    runs: list[tuple[int, int]] = []
    line = new_start
    for ln in hunk:
        if ln[:1] != "+":
            continue
        if ln[1:].strip():
            if runs and runs[-1][1] == line - 1:
                runs[-1] = (runs[-1][0], line)
            else:
                runs.append((line, line))
        line += 1
    return runs


def _close_hunk(
    spans: DiffSpans,
    current: list[tuple[int, int]],
    path: str,
    hunk: list[str],
    old_start: int,
    new_start: int,
) -> bool:
    """Settle the last span from its hunk's lines; True when the hunk changed no code."""
    body = [ln for ln in hunk if ln[:1] != " "]  # the changed lines
    if not body:
        return False
    # A blank-line or comment-only hunk changes no symbol; at module level it
    # used to mark every symbol of the file modified.
    if _inert(path, body, hunk):
        current.pop()
        return True
    if _note_removed_defs(spans, current, path, hunk, old_start):
        return True
    lo, hi = current[-1]
    if hi - lo + 1 == sum(ln[:1] == "+" for ln in hunk) and (runs := _code_runs(hunk, new_start)):
        # Blank lines around an added function lie outside every symbol and
        # read as module code, which marked the file's every symbol modified.
        current[-1:] = runs
    removed, added = (sum(ln[:1] == sign and bool(ln[1:].strip()) for ln in body) for sign in "-+")
    if removed > added > 0:  # a pure deletion's span already straddles its gap
        spans.shrunk.setdefault(path, []).append(current[-1])
    return False


def _note_removed_defs(
    spans: DiffSpans, current: list[tuple[int, int]], path: str, hunk: list[str], old_start: int
) -> bool:
    """Record the definitions a hunk removes; drop its span (True) when it removed only them."""
    gone, whole = _removed_defs(hunk, old_start)
    if gone:
        spans.removed_defs.setdefault(path, set()).update(n for n, _ in gone)
        spans.removed_at.setdefault(path, set()).update(gone)
    if whole and current[-1][1] == current[-1][0] + 1:
        # Whole definitions deleted: the gap span is the blank line between two
        # neighbours, which read as module code and marked the file's every symbol.
        current.pop()
        return True
    return False


def parse_git_diff_ranges(diff_text: str) -> DiffSpans:
    """Parse unified git diff output into file -> list of (start_line, end_line) spans.

    A renamed file is listed under its new name, a deleted one under its old
    name (and in `.deleted`).
    """
    spans = DiffSpans()
    current: list[tuple[int, int]] | None = None
    current_path = ""
    header: list[str] = []
    live: set[str] = set()
    hunk: list[str] = []  # the open hunk's lines, context too, to count old line numbers
    old_start = [0]
    new_start = [0]
    quiet: set[str] = set()  # paths with a hunk that changed no code

    def end_hunk() -> None:
        if current and _close_hunk(spans, current, current_path, hunk, old_start[0], new_start[0]):
            quiet.add(current_path)
        hunk.clear()

    def end_header() -> None:
        nonlocal current, current_path
        end_hunk()
        if header:
            path = _header_path(header)
            norm_path = None if path is None else path.replace("\\", "/")
            current = None if norm_path is None else spans.setdefault(norm_path, [])
            current_path = norm_path or ""
            is_deleted = norm_path is not None and any(
                line.startswith("deleted file mode") or line == "+++ /dev/null" for line in header
            )
            if norm_path is not None:
                if is_deleted:
                    spans.deleted.add(norm_path)
                    live.discard(norm_path)
                else:
                    # A later block for the same path (a symlink became a file) means it lives.
                    spans.deleted.discard(norm_path)
                    live.add(norm_path)
            for line in header[1:]:
                if line.startswith("rename from "):
                    old_path = _unquote_git_path(line[len("rename from ") :]).replace("\\", "/")
                    if old_path and old_path not in live:
                        spans.deleted.add(old_path)
                    break
            header.clear()

    # split("\n"), not splitlines(): a form feed or U+2028 in a changed line
    # would otherwise start a new "line" that could read as a header.
    for raw in diff_text.split("\n"):
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            end_header()
            header.append(line)
        elif line.startswith("@@ "):
            end_header()
            m = _HUNK_RE.match(line)
            if m and current is not None:
                old_start[0] = int(m.group(1))
                start = new_start[0] = int(m.group(3))
                count = int(m.group(4)) if m.group(4) is not None else 1
                if count == 0 and start > 0:
                    # A pure deletion: `start` is the line before the gap, so the
                    # line after it (a decorator's function) changed too.
                    current.append((start, start + 1))
                else:
                    current.append((start, start + max(1, count) - 1))
        elif header:
            header.append(line)
        elif current is not None and line[:1] in ("+", "-", " "):
            hunk.append(line)
    end_header()
    for path in quiet:
        if not spans.get(path) and path not in spans.deleted:
            del spans[path]  # nothing but comments changed: no span means "all symbols"
    return spans


def get_git_diff_spans(base_commit: str, repo_path: str | Path = ".") -> DiffSpans:
    """Get modified file spans by running git diff against base_commit."""
    from .integrity import GIT_HARDENING_ARGS, _no_repo_filters

    # An option-shaped value would be parsed by git as a flag
    # (`--output=<file>` writes anywhere).
    if base_commit.startswith("-"):
        raise ValueError(f"failed to run git diff against '{base_commit}': not a revision")
    env = _no_repo_filters(repo_path)
    if env is None and not Path(repo_path).is_dir():
        raise ValueError(
            f"failed to run git diff against '{base_commit}': {repo_path} is not a directory"
        )
    if env is None:
        raise ValueError(
            f"failed to run git diff against '{base_commit}': unreadable git config, "
            "or it defines filter programs, which need git >= 2.31 to turn off"
        )
    try:
        proc = subprocess.run(
            # --no-ext-diff/--no-textconv: porcelain `diff` would otherwise run
            # the checkout's configured external diff and textconv programs.
            [
                "git",
                *GIT_HARDENING_ARGS,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=dirty",
                # The user's color, prefix and relative-path settings would
                # otherwise change the format parsed below.
                "--no-color",
                "--no-relative",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                "-U0",
                base_commit,
                "--",  # a file named like the revision would be ambiguous
            ],
            cwd=str(repo_path),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=GIT_DIFF_TIMEOUT,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"failed to run git diff against '{base_commit}': {exc}") from exc
    if proc.returncode != 0:
        failed = subprocess.CalledProcessError(proc.returncode, proc.args, proc.stdout, proc.stderr)
        why = proc.stderr.decode("utf8", "replace").strip().splitlines()
        raise ValueError(
            f"failed to run git diff against '{base_commit}': {why[0] if why else failed}"
        ) from failed
    spans = parse_git_diff_ranges(proc.stdout.decode("utf8", "surrogateescape"))
    try:
        shown = subprocess.run(
            ["git", *GIT_HARDENING_ARGS, "rev-parse", "--show-prefix"],
            cwd=str(repo_path),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=GIT_DIFF_TIMEOUT,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"failed to locate {repo_path} in its repository: {exc}") from exc
    # Only git's newline: a directory may start or end with a space (` svc` beside `svc`).
    out = shown.stdout.decode("utf8", "surrogateescape").removesuffix("\n")
    prefix = out if shown.returncode == 0 else ""
    return _under_prefix(spans, prefix) if prefix else spans


def _under_prefix(spans: DiffSpans, prefix: str) -> DiffSpans:
    """Paths from the repository root made relative to an index of the subdirectory `prefix`.

    A path outside it becomes `../`-relative: the index has no such file, so the
    selection is reported incomplete rather than silently narrowed, and it can
    never collide with an inside path (`pkg/a.py` beside `svc/pkg/a.py`).
    """
    up = "../" * prefix.count("/")

    def rel(p: str) -> str:
        return p[len(prefix) :] if p.startswith(prefix) else up + p

    out = DiffSpans()
    for path, line_spans in spans.items():
        out[rel(path)] = line_spans
    out.deleted = {rel(p) for p in spans.deleted}
    out.incomplete = list(spans.incomplete)
    out.removed_defs = {rel(p): v for p, v in getattr(spans, "removed_defs", {}).items()}
    out.removed_at = {rel(p): v for p, v in getattr(spans, "removed_at", {}).items()}
    out.shrunk = {rel(p): v for p, v in getattr(spans, "shrunk", {}).items()}
    return out


#: Edge types a reverse walk follows from a node to the things that depend on it.
_SPLIT_TYPE_LANGS = frozenset({"c", "cpp", "csharp", "swift", "rust"})
_WALKED_EDGE_TYPES = ("TESTS", "CALLS", "INHERITS", "ROUTES_TO", "USES_FIXTURE", "INJECTS")


def _read_json(index_dir: str | Path, name: str) -> dict[str, Any]:
    """An index artifact as a dict; {} when it is missing or unreadable."""
    try:
        data = safeio.loads(safeio.read_regular(artifact_path(index_dir, name)).decode("utf8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _build_cuts(index: Any) -> list[str]:
    """What the index's own build left out, as recorded in its manifest and stats."""
    limits = index.manifest.get("limits_hit")
    cuts = sorted(limits) if isinstance(limits, dict) else []
    if not cuts and index.manifest.get("incomplete"):
        cuts.append("incomplete")
    stats = _read_json(index.dir, "stats.json")
    cuts += [k for k in ("skipped_parse_timeout", "skipped_parse_crash") if stats.get(k)]
    return cuts


def _spans_to_check(
    index: Any,
    base_commit: str | None,
    repo_path: str | Path | None,
    modified_files: Iterable[str] | None,
    modified_spans: dict[str, list[tuple[int, int]]] | None,
    old_index_dir: str | Path | None,
) -> dict[str, list[tuple[int, int]]]:
    """path -> changed line spans (empty: the whole file), from whichever source was given."""
    if modified_spans is not None:
        given = DiffSpans()  # keeps `.deleted` when a caller passes a parsed diff
        given.update({k.replace("\\", "/"): v for k, v in modified_spans.items()})
        given.deleted = {p.replace("\\", "/") for p in getattr(modified_spans, "deleted", ())}
        given.incomplete = list(getattr(modified_spans, "incomplete", ()))
        given.removed_defs = {
            p.replace("\\", "/"): v for p, v in getattr(modified_spans, "removed_defs", {}).items()
        }
        given.removed_at = {
            p.replace("\\", "/"): v for p, v in getattr(modified_spans, "removed_at", {}).items()
        }
        given.shrunk = {
            p.replace("\\", "/"): v for p, v in getattr(modified_spans, "shrunk", {}).items()
        }
        return given
    if base_commit is not None:
        return get_git_diff_spans(base_commit, repo_path=repo_path or ".")
    if modified_files is not None:
        return {f.replace("\\", "/"): [] for f in modified_files}
    if old_index_dir is None:
        out = DiffSpans()
        out.incomplete.append(
            "no diff source given (no base commit, modified files or spans, or old index), "
            "so no change could be seen"
        )
        return out
    return _index_pair_spans(index, old_index_dir)


def _index_pair_spans(index: Any, old_index_dir: str | Path) -> DiffSpans:
    """Files touched between `old_index_dir` and `index`, each as a whole-file span."""
    out = DiffSpans()
    delta = diff_indexes(old_index_dir, index.dir)
    touched: set[str] = set()
    deleted: set[str] = set()
    # The per-file sha256 of each build sees a body-only edit, which leaves the
    # nodes and edges compared below unchanged.
    old_files = _read_json(old_index_dir, "index.state.json").get("files")
    new_files = _read_json(index.dir, "index.state.json").get("files")
    if isinstance(old_files, dict) and isinstance(new_files, dict):
        for f in set(old_files) | set(new_files):
            if old_files.get(f) != new_files.get(f):
                touched.add(f)
                if f not in new_files and f"file:{f}" not in index.nodes:
                    deleted.add(f.replace("\\", "/"))
    else:
        out.incomplete.append(
            "an index has no per-file hashes (index.state.json), so an edit that changes "
            "no node or edge cannot be seen"
        )
    for n in delta.get("added_nodes", []):
        if n.get("path"):
            touched.add(n["path"])
    for n in delta.get("removed_nodes", []):
        if n.get("path"):
            touched.add(n["path"])
            if n.get("type") == "file":
                deleted.add(n["path"].replace("\\", "/"))
    for r in delta.get("renamed", []) + delta.get("possible_renames", []):
        from_end = r.get("from", "")
        if from_end.startswith("file:"):
            old_path = from_end[5:].replace("\\", "/")
            if f"file:{old_path}" not in index.nodes:
                deleted.add(old_path)
        for end in (from_end, r.get("to", "")):
            if end.startswith("file:"):
                touched.add(end[5:])
            elif end.startswith("sym:"):
                touched.add(end[4:].split("::")[0])
    for c in delta.get("callers_changed", []):
        nid = c.get("node", "")
        if nid.startswith("sym:"):
            touched.add(nid[4:].split("::")[0])
    out.update({f.replace("\\", "/"): [] for f in touched})
    out.deleted = deleted
    out.incomplete += _unhashed_reasons(old_index_dir, index.dir)
    return out


#: stats.json counts of files a build saw and did not hash. Not `.gitignore`d ones:
#: a base-commit diff never lists those either.
_UNHASHED_STATS = tuple(
    f"skipped_{k}"
    for k in ("binary", "vendor", "vendor_dir", "secret", "too_large", "lfs", "dotfile")
)


def _build_filters(index_dir: str | Path) -> tuple[list[str], list[str], list[str]]:
    """(include globs, exclude globs, extra excluded directory names) a build ran with."""
    f = _read_json(index_dir, "index.state.json").get("filters")
    f = f if isinstance(f, dict) else {}
    include, exclude, dirs = (
        [str(x) for x in f.get(k) or ()] for k in ("include", "exclude", "extra_exclude_dirs")
    )
    return include, exclude, dirs


def _unhashed_reasons(*index_dirs: str | Path) -> list[str]:
    """Why comparing two builds cannot see every edit: neither hashed what it skipped."""
    skipped: set[str] = set()
    filtered = False
    for d in index_dirs:
        stats = _read_json(d, "stats.json")
        skipped |= {k for k in _UNHASHED_STATS if stats.get(k)}
        filtered = filtered or any(_build_filters(d))
    if filtered:
        skipped.add("include/exclude filters")
    if not skipped:
        return []
    return [
        f"a build left files out ({', '.join(sorted(skipped))}), and two indexes cannot "
        "show whether those changed; use --base-commit or run the full suite"
    ]


def _drop_index_output(
    spans: dict[str, list[tuple[int, int]]], index_dir: Path, repo_path: str | Path | None
) -> dict[str, list[tuple[int, int]]]:
    """`spans` minus files of a repo2graph index: a committed `.r2g` is build output, not code.

    An index is the one in use, or any directory holding `agent/manifest.json`.
    """
    from .discovery import _index_owned, _is_index_dir

    root = Path(repo_path or ".").resolve()
    own = index_dir.resolve()
    if own.name == AGENT_DIR:
        own = own.parent
    seen: dict[str, bool] = {}

    def is_index(d: str) -> bool:
        if d not in seen:
            full = root / d
            # Discovery's own test, so a planted `agent/manifest.json` hides nothing.
            seen[d] = full.resolve() == own or _is_index_dir(full)
        return seen[d]

    def output(p: str) -> bool:
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            # All of the index in use; of another, only the files a build writes.
            if is_index(d) and ((root / d).resolve() == own or _index_owned(parts[i:])):
                return True
        return False

    out = DiffSpans()
    out.update({p: v for p, v in spans.items() if not output(p)})
    out.deleted = {p for p in getattr(spans, "deleted", ()) if not output(p)}
    out.incomplete = list(getattr(spans, "incomplete", ()))
    out.removed_defs = {
        p: v for p, v in getattr(spans, "removed_defs", {}).items() if not output(p)
    }
    out.removed_at = {p: v for p, v in getattr(spans, "removed_at", {}).items() if not output(p)}
    out.shrunk = {p: v for p, v in getattr(spans, "shrunk", {}).items() if not output(p)}
    return out


def _outside_symbols(line_spans: list[tuple[int, int]], sym_nodes: list[Record]) -> bool:
    """Whether a changed line lies outside every symbol: module-level code changed.

    A span is inside only when one symbol holds all of it. Not adjacent symbols
    merged: a deletion gap between `f`'s last line and `g`'s first held module
    code. An index without columns cannot tell a body's last lines from indented
    module code after it either, so those cases over-select rather than miss tests.
    """
    ranges = [
        (s["start_line"], s["end_line"])
        for s in sym_nodes
        if isinstance(s.get("start_line"), int) and isinstance(s.get("end_line"), int)
    ]
    return any(not any(lo <= a and b <= hi for lo, hi in ranges) for a, b in line_spans)


def _inline_test(index: Any, nid: str, root: Any = None) -> bool:
    """Whether `nid` is a test function defined in a non-test file (`mod tests { fn t() }`)."""
    node = index.store.node(nid) or {}
    from .edgemeta import is_test_path

    path = str(node.get("path") or nid[4:].split("::")[0])
    if is_test_path(path) or path.endswith((".py", ".pyi")):
        # A test file's tests the file list selects; pytest collects no other Python file.
        return False
    if path.endswith(".rs") and any(  # a doc test: `cargo test --doc` runs its fence
        set(m[1].split(",")) <= _RUST_DOCTEST_TAGS
        for m in _RUST_FENCE_RE.finditer(str(node.get("docstring") or ""))
    ):
        return True
    qual = str(node.get("qualname") or "")
    parts = qual.split(".")
    if node.get("kind") not in ("function", "method"):
        return False
    if "tests" in parts[:-1] or parts[-1].startswith("test_"):
        return True
    return path.endswith(".rs") and _rust_test_item(
        _source(root, path) or "", node.get("start_line"), parts[:-1]
    )


#: `#[test]`, `#[tokio::test]`, `#[rstest]`, `#[test_case(..)]`, `#[cfg(test)]` on a function.
_RUST_TEST_ATTR_RE = re.compile(
    r"#\[\s*(?:(?:\w+::)*(?:test|rstest|test_case|wasm_bindgen_test|quickcheck)\b|cfg\(test\))"
)
_RUST_TEST_MOD_RE = re.compile(
    r"#\[cfg\((?:all\()?\s*test\b[^\]]*\]\s*(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)"
)
#: Macros that generate tests from a body the parser sees no function in.
_RUST_TEST_MACRO_RE = re.compile(r"\b(?:proptest|quickcheck)!\s*[({\[]")


def _rust_test_item(src: str, start: Any, owners: list[str]) -> bool:
    """A function under a test attribute, or inside a `#[cfg(test)]` module of any name."""
    if set(_RUST_TEST_MOD_RE.findall(src)) & set(owners):
        return True
    if not isinstance(start, int):
        return False
    lines = src.splitlines()
    i = min(start, len(lines)) - 1
    head = [lines[i]] if i >= 0 else []
    for ln in reversed(lines[max(0, i - 15) : max(0, i)]):
        ln = ln.strip()
        if ln.endswith(("{", "}", ";")) and not ln.startswith("//"):
            break
        head.append(ln)
    return any(_RUST_TEST_ATTR_RE.search(ln) for ln in head if not ln.lstrip().startswith("//"))


def _rust_macro_tests(
    index: Any, walk: _TestWalk, near: set[str], spans: Any, root: Any
) -> list[str]:
    """Source files whose `proptest!` tests may run changed code: the macro body has no symbol."""
    reached = {p.replace("\\", "/") for p in spans}
    reached |= {walk._path_of(n) for n in walk.visited | walk.impacted}
    reached = {p for p in reached if p.endswith(".rs")}
    if not reached:
        return []
    files = {str(c.get("path") or "").replace("\\", "/") for c in index.chunks}
    crate = set().union(*(_rust_crate_files(dict.fromkeys(files), p) for p in reached))
    names = {walk._name(n) for n in near}
    named = (
        re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(names))) + r")\b") if names else None
    )
    out = []
    for f in sorted(crate | reached):
        src = _source(root, f) or ""
        if (
            not is_test_path(f.rpartition("/")[0] + "/x.rs")
            and _RUST_TEST_MACRO_RE.search(src)
            and (f in reached or (named and named.search(src)))
        ):
            out.append(f)
    return out


#: Languages with package or file level values their siblings read with no import.
_PACKAGE_VALUE_EXTS = (".go", ".kt", ".kts", ".swift", ".scala")
_PACKAGE_DECL_RE = re.compile(
    r"(?:(?:public|private|internal|fileprivate|open|static|final|lazy|implicit|override"
    r"|protected|actual|expect|nonisolated|@\w+(?:\([^)]*\))?)\s+)*(?:const\s+)?"
    r"(?:const|var|val|let|type|typealias)\s+(?:(\()|(?:<[^>]*>\s*)?(?:[\w.<>?]+\.)?`?(\w+))"
)


def _package_decls(src: str) -> list[tuple[int, int, set[str], str]]:
    """(first line, last line, names, text) of each top-level const/var/type/val/let."""
    statements: list[list[tuple[int, str]]] = []
    for i, ln in enumerate(src.splitlines(), 1):
        if not ln.strip() or _COMMENT_LINE_RE.match(ln):
            continue
        if statements and (ln[0] in " \t)}]"):
            statements[-1].append((i, ln))
        else:
            statements.append([(i, ln)])
    out = []
    for st in statements:
        if not (m := _PACKAGE_DECL_RE.match(st[0][1])):
            continue
        if m[1]:  # Go `const (` block: an `iota` edit renumbers every member
            names = {
                n
                for _, ln in st[1:]
                if (member := re.match(r"\s+(\w+(?:[ \t]*,[ \t]*\w+)*)", ln))
                for n in re.findall(r"\w+", member[1])
            }
        else:
            names = {m[2]}
        out.append((st[0][0], st[-1][0], names - {"_"}, "\n".join(ln for _, ln in st)))
    return out


def _package_value_users(
    index: Any, walk: _TestWalk, spans: Any, root: Any
) -> tuple[set[str], list[str]]:
    """Users of a changed package-level value or type in a shared-namespace language: a
    sibling file names it with no import and no call. Returns the symbols to walk from,
    records test files naming it, and lists the changed names nothing was found to use."""
    by_path: dict[str, list[Record]] = defaultdict(list)
    for c in index.chunks:
        by_path[str(c.get("path") or "").replace("\\", "/")].append(c)
    users: set[str] = set()
    unused: list[str] = []
    for rel, line_spans in spans.items():
        path = rel.replace("\\", "/")
        if not path.endswith(_PACKAGE_VALUE_EXTS):
            continue
        names = {
            n
            for lo, hi, decl, _ in _package_decls(_source(root, path) or "")
            if not line_spans or any(a <= hi and b >= lo for a, b in line_spans)
            for n in decl
        }
        if not names:
            continue
        scope = _value_scope(index, walk, by_path, path) | {
            p for p in by_path if p.rpartition("/")[0] == path.rpartition("/")[0]
        }
        decls = [d for f in scope for d in _package_decls(_source(root, f) or "")]
        while True:  # `const Double = Rate * 2` carries the change on
            rx = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(names))) + r")\b")
            more = {n for *_, decl, text in decls if rx.search(text) for n in decl} - names
            if not more:
                break
            names |= more
        found = False
        for f in scope:
            if walk._test_like(f):
                if f != path and rx.search(_source(root, f) or ""):
                    walk.record_test_path(f)
                    found = True
                continue
            for c in by_path.get(f, ()):
                user = str(c.get("node_id") or "")
                own = f == path and user.rpartition("::")[2].partition(".")[0] in names
                if (
                    user.startswith("sym:")
                    and not own
                    and rx.search(_code_of(str(c.get("text") or "")))
                ):
                    users.add(user)
                    found = True
        if not found:
            unused += sorted(names)
    return users, unused


def _custom_js_matchers(root: Any, spans: Any) -> list[str]:
    """jest / vitest configs above a changed script whose test patterns cannot be applied."""
    from .runner_config import js_named_tests

    base = Path(root or ".")
    folders: set[str] = set()
    for rel in spans:
        parts = rel.replace("\\", "/").split("/")
        if parts[0] != ".." and parts[-1].endswith(_JS_SOURCE_EXTS):
            folders |= {"/".join(parts[:i]) for i in range(len(parts))}
    out = []
    for folder in sorted(folders):
        try:
            names = sorted(p.name for p in (base / folder).iterdir())
        except OSError:
            continue
        for name in names:
            rel = f"{folder}/{name}" if folder else name
            stem = name.split(".")[0]
            if name == "package.json":
                try:
                    jest = safeio.loads(_source(root, rel) or "{}").get("jest")
                except (ValueError, AttributeError, RecursionError):
                    continue
                custom = isinstance(jest, dict) and bool({"testMatch", "testRegex"} & set(jest))
            elif stem in ("jest", "vitest", "vite") and ".config." in name:
                text = re.sub(r"coverage\s*:\s*\{[^{}]*\}", "", _source(root, rel) or "")
                if stem == "jest":
                    custom = re.search(r"\btest(?:Match|Regex)\b", text) is not None
                else:
                    custom = re.search(r"\btest\s*:\s*\{", text) is not None and bool(
                        re.search(r"\binclude(?:Source)?\s*:", text)
                    )
            else:
                continue
            if custom and not js_named_tests(rel, root, _repo_files(root))[1]:
                out.append(rel)
    return out


#: A fence opening in a Rust doc comment (`/// ```rust,no_run`): its info string.
_RUST_FENCE_RE = re.compile(r"^[ \t]*(?://[/!]|\*)?[ \t]*```([\w,]*)[ \t]*\r?$", re.M)
_RUST_DOCTEST_TAGS = frozenset(
    {"", "rust", "should_panic", "no_run", "compile_fail", "edition2015", "edition2018"}
    | {"edition2021", "edition2024"}
)


def _is_code_file(index: Any, path: str) -> bool:
    """Whether `path` is indexed as code: a data, config or doc file has no edges to tests."""
    node = index.nodes.get(f"file:{path}")
    return node is not None and node.get("file_type", "code") == "code"


def _looks_like_code(path: str) -> bool:
    """Whether an unindexed path has a source extension the parser reads."""
    return Path(path).suffix.lower() in EXT_LANG


def _mocked_module_users(index: Any, walk: _TestWalk, spans: Iterable[str]) -> set[str]:
    """A jest manual mock (`src/__mocks__/api.js`) stands in for `src/api.js` in every test
    that calls `jest.mock('../api')`: its edit reaches the module's own users."""
    files = {(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}
    real = set()
    for rel in spans:
        folder, sep, name = rel.replace("\\", "/").partition("/__mocks__/")
        if sep and "/" not in name:
            stem = name.rsplit(".", 1)[0]
            real |= {f for f in files if f.rsplit(".", 1)[0] == f"{folder}/{stem}"}
    if not real:
        return set()
    own = {
        n["id"] for n in index.nodes.values() if n.get("type") == "symbol" and n.get("path") in real
    }
    return own | _importer_symbols(index, walk, real)


_URL_NAME_RE = re.compile(r"""\bname\s*=\s*["']([\w.:-]+)["']""")
#: A Django URL-table entry's route: `path("sum/",`, `re_path(r"^sum/",`.
_DJANGO_PATH_RE = re.compile(r"""\b(?:re_path|path|url)\(\s*r?["']\^?/?([^"'$]*)""")


#: A Spring handler's path: `@GetMapping("/pay")`, `@RequestMapping(value = "/api")`.
_JVM_MAPPING_RE = re.compile(
    r"""@(?:Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:(?:value|path)\s*=\s*)?[{\[]?\s*["']([^"']*)"""
)
_JVM_HANDLER_RE = re.compile(r"@(?:Get|Post|Put|Delete|Patch|Request)Mapping\b")
#: A Laravel route: `Route::get('/cart/{id}', [CartController::class, 'show'])`, the handlers
#: it names (`X::class, 'show'`, `'X@show'`) and its `->name('cart.show')`.
_LARAVEL_ROUTE_RE = re.compile(r"""\bRoute::\w+\(\s*["']([^"']+)""")
_LARAVEL_ACTION_RE = re.compile(r"""\b(\w+)(?:::class\s*,\s*|@)['"]?(\w+)""")
_LARAVEL_NAME_RE = re.compile(r"""->name\(\s*["']([\w.:-]+)["']""")

#: Route handler -> (its URL paths, its route names); either may be empty.
_Routes = dict[str, tuple[set[str], set[str]]]


def _jvm_routes(index: Any, nid: str, path: str, cls: str, routes: _Routes) -> None:
    """A Spring handler: the class `@RequestMapping` joined to the method's `@GetMapping`."""
    signature = str((index.store.node(nid) or {}).get("signature") or "")
    if _JVM_HANDLER_RE.search(signature):
        owner = index.store.node(f"sym:{path}::{cls}") or {}
        base = _JVM_MAPPING_RE.search(str(owner.get("signature") or ""))
        m = _JVM_MAPPING_RE.search(signature)
        url = (base[1].rstrip("/") if base else "") + "/" + (m[1].lstrip("/") if m else "")
        routes[nid][0].add(url)


def _method_routes(index: Any, reached: set[str], root: Any, routes: _Routes) -> None:
    """Spring handlers and Laravel controller methods a `routes/*.php` line names: the parser
    makes no route edge for either."""
    php: dict[tuple[str, str], str] = {}
    for nid in reached:
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        cls, _, meth = str(node.get("qualname") or "").rpartition(".")
        if node.get("kind") != "method" or not cls:
            continue
        if path.endswith((".java", ".kt")):
            _jvm_routes(index, nid, path, cls, routes)
        elif path.endswith(".php"):
            php[cls.rpartition(".")[2], meth] = nid
    for f in Path(root).glob("routes/*.php") if php and root else ():
        # Laravel serves `routes/api.php` under `/api`. The bare path stays too: the prefix is
        # configurable, and a test may join it onto a base URL.
        api = f.name == "api.php"
        for ln in (_source(root, f"routes/{f.name}") or "").splitlines():
            for action in _LARAVEL_ACTION_RE.findall(ln):
                if nid := php.get(action, ""):
                    paths, names = routes[nid]
                    for url in _LARAVEL_ROUTE_RE.findall(ln):
                        bare = url.lstrip("/")
                        paths.update((url, "/" + bare))
                        # `/api/{id}` would cut to `/api/`, matching every API test.
                        if api and bare.partition("{")[0]:
                            paths.update(("api/" + bare, "/api/" + bare))
                    names.update(_LARAVEL_NAME_RE.findall(ln))


def _django_routes(index: Any, reached: set[str], root: Any, routes: _Routes) -> None:
    """Views a `urls.py` table beside them names, routes or not: `path("", views.item_list,`."""
    folders: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for nid in reached:
        node = index.store.node(nid) or {}
        fn = str(node.get("name") or "")
        if node.get("kind") in ("function", "class") and fn:
            folder = str(node.get("path") or "").replace("\\", "/").rpartition("/")[0]
            folders[folder][fn].append(nid)
    for folder, views in folders.items():
        urls = _source(root, f"{folder}/urls.py" if folder else "urls.py") or ""
        if not re.search(r"^[ \t]*urlpatterns\b", urls, re.M):
            continue  # a helper module that happens to be called urls.py is no URL table
        for ln in urls.splitlines():
            # Nor is a function's own `def` line an entry naming it.
            if ln.lstrip().startswith(("from ", "import ", "#", "def ", "async def ", "class ")):
                continue
            # A route or name that merely spells a function (`name="total"`) is not a view.
            code = re.sub(r"""(["'])(?:(?!\1).)*\1""", "", ln)
            for word in set(re.findall(r"\w+", code)) & views.keys():
                for nid in views[word]:
                    paths, names = routes[nid]
                    paths.update("/" + p for p in _DJANGO_PATH_RE.findall(ln))
                    names.update(_URL_NAME_RE.findall(ln))


def _route_handlers(index: Any, walk: _TestWalk, reached: set[str], root: Any) -> _Routes:
    """The routes of every handler in `reached`; ROUTES_TO edges come from `--framework-edges`."""
    routes: _Routes = defaultdict(lambda: (set(), set()))
    for e in index.edges:
        if e.get("type") == "ROUTES_TO" and str(e.get("src")) in walk.visited:
            paths, names = routes[str(e.get("dst"))]
            paths.add(str(e.get("src")).partition(" ")[2])
            ev = e.get("evidence") or {}
            text = (_source(root, str(ev.get("path") or "")) or "").splitlines()
            line = int(ev.get("line") or 0)
            if 0 < line <= len(text):
                names.update(_URL_NAME_RE.findall(text[line - 1]))
    handlers = {nid for nid in reached if not walk._test_like(walk._path_of(nid))}
    _django_routes(index, handlers, root, routes)
    _method_routes(index, handlers, root, routes)
    return {
        nid: ({p for u in paths if len(p := re.split(r"[<{:*(\[]", u)[0]) > 1}, names)
        for nid, (paths, names) in routes.items()
    }


def _url_tests(
    index: Any, walk: _TestWalk, reached: set[str], root: Any
) -> tuple[set[str], list[str]]:
    """(Tests that request a reached route by URL (`client.get("/shop/")`) or by its name
    (`reverse("item-list")`, `url_for("shop.list")`), or run a reached Django management
    command (`call_command("restock")`): neither leaves a call edge; the reached handlers
    no test was found that way, as incomplete reasons)."""
    routes = _route_handlers(index, walk, reached, root)
    prefixes = {p for paths, _ in routes.values() for p in paths}
    names = {n for _, ns in routes.values() for n in ns}
    commands = {  # Django `call_command("restock")` runs `management/commands/restock.py`
        m[1]
        for nid in reached
        if (m := re.search(r"/management/commands/(\w+)\.py$", walk._path_of(nid) or ""))
    }

    def any_of(words: set[str]) -> str:  # longest first, so `/cart/items` beats `/cart/`
        return "|".join(map(re.escape, sorted(words, key=len, reverse=True)))

    alts = [rf"""["'](?P<url>{any_of(prefixes)})"""] if prefixes else []
    if names:
        alts.append(
            r"""\b(?:reverse|url_for|reverse_lazy|resolve_url|route)\(\s*["'](?:[\w.-]+[:.])?"""
            rf"""(?P<name>{any_of(names)})["']"""
        )
    if commands:
        alts.append(rf"""\bcall_command\(\s*["'](?:{any_of(commands)})["']""")
    out: set[str] = set()
    urls: set[str] = set()
    named: set[str] = set()
    if alts:
        rx = re.compile("|".join(alts))
        for f in {str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}:
            if not walk._test_like(f):
                continue
            for m in rx.finditer(_source(root, f) or ""):
                out.add(f)
                found = m.groupdict()
                urls.add(found.get("url") or "")
                named.add(found.get("name") or "")
    unresolved = sorted(
        nid
        for nid, (paths, ns) in routes.items()
        if not ns & named and not any(u.startswith(p) for p in paths for u in urls)
    )
    if not unresolved:
        return out, []
    return out, [
        f"{len(unresolved)} reached route handler(s) "
        f"({', '.join(_format_sym(n) for n in unresolved[:5])}) have no test naming their "
        "URL path or route name, so a test requesting them may be missed"
    ]


#: A class named as a value in a test: Java `PayController.class`, Kotlin `Greeter::class`,
#: C# `typeof(Greeter)`; `{0}` its name.
_CLASS_LITERAL = r"\b{0}(?:\.class\b|::class\b)|\btypeof\(\s*(?:[\w.]+\.)?{0}\s*\)"
_CLASS_LITERAL_EXTS = (".java", ".kt", ".kts", ".cs")


def _tests_naming_classes(index: Any, walk: _TestWalk, near: set[str], root: Any) -> set[str]:
    """Test files that name an edited class without a call the graph links: a class literal
    (`@WebMvcTest(PayController.class)`, `getBean(...)`, `typeof(X)`), or, in Ruby, the
    constant itself (`RSpec.describe Author`), which Rails autoloads with no `require`."""
    names: dict[str, set[str]] = defaultdict(set)  # extension group -> class names
    for nid in near:
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "")
        qual = str(node.get("qualname") or "")
        cls = qual if node.get("kind") == "class" else qual.rpartition(".")[0]
        cls = cls.rpartition(".")[2]
        if not cls or not cls[:1].isupper():
            continue
        if path.endswith(_CLASS_LITERAL_EXTS):
            names["typed"].add(cls)
        elif path.endswith(".rb"):
            names["ruby"].add(cls)
    if not names:
        return set()
    typed = [re.compile(_CLASS_LITERAL.format(re.escape(c))) for c in names["typed"]]
    ruby = [re.compile(rf"\b{re.escape(c)}\b") for c in names["ruby"]]
    out = set()
    for f in {str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}:
        rxs = typed if f.endswith(_CLASS_LITERAL_EXTS) else ruby if f.endswith(".rb") else []
        if rxs and walk._test_like(f) and any(r.search(_source(root, f) or "") for r in rxs):
            out.add(f)
    return out


def _record_snapshot_test(walk: _TestWalk, rel: str) -> None:
    """jest: `__tests__/__snapshots__/X.test.tsx.snap` belongs to `__tests__/X.test.tsx`."""
    folder, sep, snap = rel.rpartition("/__snapshots__/")
    if sep and snap.endswith(".snap"):
        walk.record_test_path(f"{folder}/{snap.removesuffix('.snap')}")


def _type_users(index: Any, walk: _TestWalk, ids: set[str], root: Any) -> set[str]:
    """For an edited TS interface or type: the code of the files that import it and name it.
    A type leaves no call edge, yet a type-checking runner (ts-jest) fails on it."""
    declared: dict[str, set[str]] = defaultdict(set)  # file -> its edited type names
    for nid in ids:
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        if node.get("kind") in ("interface", "type") and path.endswith((".ts", ".tsx")):
            declared[path].add(str(node.get("name") or ""))
    out: set[str] = set()
    # One pass per declaring file and one word scan per importer: a regex per (type,
    # importing symbol) took 19 minutes on a 900-symbol diff of zod.
    for path, names in declared.items():
        hit: dict[str, bool] = {}
        for sid in _importer_symbols(index, walk, {path}):
            spath = str((index.store.node(sid) or {}).get("path") or "")
            if spath not in hit:
                hit[spath] = _names_any(root, spath, names)
            if hit[spath]:
                out.add(sid)
    return out - ids


def _names_any(root: Any, path: str, names: set[str]) -> bool:
    r"""Whether `path` matches `\bname\b` for one of `names`."""
    if not names.isdisjoint(_words(root, path)):
        return True
    src = _source(root, path) or ""
    # `$ZodType` is not one word, so the word set cannot answer for it; and `\b` never
    # matches before `$` after a space or `.`, so identifier lookarounds bound it instead.
    return any(
        name in src and re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", src)
        for name in names
        if not re.fullmatch(r"\w+", name)
    )


@lru_cache(maxsize=4096)
def _words(root: Any, path: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", _source(root, path) or ""))


def _static_ctor(index: Any, nid: str, root: Any) -> bool:
    """A C# `static Sq() {...}`: it runs before the type's first use, static or not."""
    node = index.store.node(nid) or {}
    path = str(node.get("path") or "").replace("\\", "/")
    owner, _, meth = str(node.get("qualname") or "").rpartition(".")
    if not (path.endswith(".cs") and meth and meth == owner.rpartition(".")[2]):
        return False
    lines = (_source(root, path) or "").splitlines()
    body = "\n".join(lines[int(node.get("start_line") or 1) - 1 : node.get("end_line")])
    return bool(re.search(rf"\bstatic\s+(?:(?:unsafe|extern)\s+)*{re.escape(meth)}\s*\(", body))


def _static_property(index: Any, nid: str) -> bool:
    """A C# `static int Limit { get; } = 10;`: a symbol of its own, read as `Sq.Limit`."""
    node = index.store.node(nid) or {}
    return (
        node.get("kind") == "property"
        and str(node.get("path") or "").endswith(".cs")
        and re.search(r"\bstatic\b", str(node.get("signature") or "")) is not None
    )


def _load_time_members(index: Any, near: set[str], root: Any) -> set[str]:
    """Every member of a class built at load time (`CONF = Conf()`, `static final Conf
    INSTANCE = new Conf()`, an enum constant, a Kotlin `object`) when an edit reaches its
    constructor or class-level code: that runs before any member is used."""
    out: set[str] = set()
    for nid in near:
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        qual = str(node.get("qualname") or "")
        if node.get("kind") in ("class", "object", "enum"):
            cls_id, name = nid, qual.rpartition(".")[2]
        elif node.get("kind") == "method" and "." in qual:
            owner, _, meth = qual.rpartition(".")
            name = owner.rpartition(".")[2]
            if meth not in _CONSTRUCTORS and meth not in (name, "init"):
                continue
            cls_id = nid.rpartition(".")[0]
        else:
            continue
        n = re.escape(name)
        if not _static_ctor(index, nid, root) and not re.search(
            rf"(?m)^[A-Za-z_]\w*[ \t]*=[ \t]*{n}\(|\bstatic\b[^\n;=]*=[ \t]*new[ \t]+{n}[ \t]*[(<]"
            rf"|^[ \t]*(?:(?:public|internal|private|data)[ \t]+)*(?:object|enum(?:[ \t]+class)?)[ \t]+{n}\b",
            _source(root, path) or "",
        ):
            continue
        prefix = cls_id + "."
        out |= {
            str(m["id"]) for m in index.nodes.values() if str(m.get("id", "")).startswith(prefix)
        }
    return out


def _trait_impl_users(index: Any, ids: set[str]) -> set[str]:
    """The type's own methods for an edited Rust `impl Add for Point`: `a + b`, `{}` and
    `.into()` call it with no edge, so whoever builds or holds a `Point` may run it."""
    types = set()
    for nid in ids:
        n = index.store.node(nid) or {}
        if n.get("kind") == "impl" and " for " in str(n.get("signature") or ""):
            types.add(str(n.get("name") or ""))
    if not types:
        return set()
    return {
        str(n["id"])
        for n in index.nodes.values()
        if n.get("lang") == "rust"
        and n.get("kind") == "method"
        and str(n.get("qualname") or "").partition(".")[0] in types
    }


def _uncalled_definition(node: Record) -> bool:
    """A definition used by name, not through a CALLS edge: a Rust `type` or macro, a Scala
    `type` or `given`, a signature, an extension. Outside a container, an edit to one is
    module-level code."""
    kind = node.get("kind")
    path = str(node.get("path") or "")
    if kind == "type":
        return path.endswith((".rs", ".scala", ".sc"))
    if path.endswith((".scala", ".sc")) and str(node.get("signature") or "").startswith("given "):
        return True
    return kind in ("macro", "signature", "method_signature", "extension")


def _unreferenced_reasons(index: Any, walk: _TestWalk, spans: Any) -> list[str]:
    """An edited `type`, macro or signature that led to no test: its users may name it
    where no edge records them, so an empty selection proves nothing."""
    if walk.tests:
        return []
    hit = sorted(
        _format_sym(str(n["id"]))
        for n in index.nodes.values()
        if n.get("type") == "symbol"
        and _uncalled_definition(n)
        and any(
            a <= int(n.get("end_line") or 0) and int(n.get("start_line") or 0) <= b
            for a, b in spans.get((n.get("path") or "").replace("\\", "/"), ())
        )
    )
    if not hit:
        return []
    return [
        f"{len(hit)} edited definition(s) are used by name rather than called "
        f"({', '.join(hit[:5])}) and no test was traced to them"
    ]


def _modified_symbols(
    index: Any,
    spans: dict[str, list[tuple[int, int]]],
    reverse_edges: dict[str, list[Record]] | None = None,
) -> tuple[set[str], set[str]]:
    """(symbols overlapping a changed span, files whose module-level code changed).

    A file changed outside its symbols (an import, a constant), or with no line
    spans at all, has every symbol counted: module code is what they run under.
    """
    by_path: dict[str, list[Record]] = defaultdict(list)
    for n in index.nodes.values():
        if n.get("type") == "symbol":
            by_path[(n.get("path") or "").replace("\\", "/")].append(n)
    ids: set[str] = set()
    module_level: set[str] = set()
    for rel_path, line_spans in spans.items():
        rel = rel_path.replace("\\", "/")
        sym_nodes = by_path.get(rel, [])
        holders = [s for s in sym_nodes if not _uncalled_definition(s)]
        if not line_spans or _outside_symbols(line_spans, holders):
            module_level.add(rel)
            ids.update(s["id"] for s in sym_nodes)
            continue
        for start, end in line_spans:
            hit = [
                s
                for s in sym_nodes
                if isinstance(s.get("start_line"), int)
                and isinstance(s.get("end_line"), int)
                and not (end < s["start_line"] or start > s["end_line"])
            ]
            # An uncalled definition is a seed only when something does call it, and
            # never narrows away the container that stands for it.
            ids.update(
                s["id"]
                for s in hit
                if _uncalled_definition(s) and _has_sure_caller(reverse_edges or {}, s["id"])
            )
            hit = [s for s in hit if not _uncalled_definition(s)]
            ids.update(s["id"] for s in _narrowest(reverse_edges or {}, hit, start, end))
    return ids, module_level


def _has_sure_caller(reverse_edges: dict[str, list[Record]], nid: str) -> bool:
    """Whether the graph knows a caller of `nid`. A name-only guess (`@app.endpoint(...)`
    linked to the `Request.endpoint` property) is no evidence of how it is reached."""
    return any(
        e.get("type") in _CALLER_EDGES
        and not e.get("ambiguous")
        and float(e.get("confidence", 1.0)) >= 0.8
        for e in reverse_edges.get(nid, ())
    )


def _narrowest(
    reverse_edges: dict[str, list[Record]], hit: list[Record], start: int, end: int
) -> list[Record]:
    """`hit` without the containers of the one symbol that holds the whole edit.

    A body edit to `Box.perim` seeds `Box.perim`, not every user of `Box`, when the
    graph has callers of `perim` itself. shortcut: with none (a method reached only
    through untyped receivers), the class stays a seed, so its users are not lost.
    """
    inner = [s for s in hit if s["start_line"] <= start and end <= s["end_line"]]
    if not inner:
        return hit
    best = min(inner, key=lambda s: s["end_line"] - s["start_line"])
    name = str(best.get("name") or "")
    if name.startswith("__") and name.endswith("__"):
        return hit  # `len(bag)` reaches `__len__` with no edge: its class stays a seed
    if not _has_sure_caller(reverse_edges, best["id"]):
        return hit
    return [
        s
        for s in hit
        if s is best
        or not (s["start_line"] <= best["start_line"] and best["end_line"] <= s["end_line"])
    ]


_REEXPORT_FILES = frozenset({"__init__.py", "index.js", "index.ts", "index.mjs", "mod.rs"})


def _importer_symbols(
    index: Any, walk: _TestWalk, paths: set[str], through_reexports: bool = True
) -> set[str]:
    """Every symbol of the non-test files importing `paths`, through re-exporting files.

    A module-level name (a constant) is read without a call, so the code that
    imports it has no edge to the change: all of it is treated as affected.
    """
    seen, queue, out = set(paths), list(paths), set()
    while queue:
        path = queue.pop()
        for e in walk.reverse_edges.get(f"file:{path}", []):
            if e.get("type") != "IMPORTS":
                continue
            src = (e.get("src") or "").removeprefix("file:").replace("\\", "/")
            conftest = src.endswith("conftest.py")  # its fixtures run for tests elsewhere
            if not src or src in seen or (walk.is_test_path(src) and not conftest):
                continue
            seen.add(src)
            out.update(walk.symbols_by_path.get(src, []))
            passes_on = src.rsplit("/", 1)[-1] in _REEXPORT_FILES or (
                src not in walk.has_symbols and not _type_only_import(walk.root, src, path)
            )
            if through_reexports and passes_on:
                queue.append(src)
    return out


#: Methods of Python's and JS's built-in containers, strings and files.
_BUILTIN_METHOD_NAMES = frozenset(
    "pop clear get items keys values update append extend insert remove add discard copy "
    "setdefault popitem sort reverse index count join split strip format replace close read "
    "write push shift unshift splice slice has set delete forEach map filter".split()
)


#: The languages the builtin names above, and the graph's list of builtin functions, are from.
_SCRIPT_LANGS = frozenset({"python", "javascript", "typescript", "tsx", "vue", "svelte", "ipynb"})
#: The names of that list a bare Go call really means.
_GO_BUILTINS = frozenset(
    "append cap clear close complex copy delete imag len make max min new panic print println "
    "real recover".split()
)


def _uses_pytest_relaxed(root: str | Path | None) -> bool:
    """Whether the project depends on pytest-relaxed, which collects spec-style names."""
    for name in (
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "tox.ini",
        "dev-requirements.txt",
        "requirements-dev.txt",
        "requirements.txt",
    ):
        text = safeio.read_text(Path(root or ".") / name) or ""
        if re.search(r"pytest[-_]relaxed", text, re.IGNORECASE):
            return True
    return False


def pytest_python_files(start: str | Path | None) -> tuple[str, ...]:
    """pytest's `python_files` globs from the nearest config at or above `start`, else ().

    The defaults (`test_*.py`, `*_test.py`) are `is_test_path`'s own; this is only
    a widened setting (paramiko: `python_files = *`).
    """
    return _ini_list(pytest_options(start).get("python_files"))


def _ini_list(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return tuple(value.split())
    return tuple(map(str, value)) if isinstance(value, list) else ()


def _addopts_args(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            return shlex.split(value)
        except ValueError:
            return value.split()
    return [str(v) for v in value] if isinstance(value, list) else []


@lru_cache(maxsize=4096)
def pytest_options(start: str | Path | None) -> dict[str, Any]:
    """The nearest pytest config's settings, with the `-o name=value` of its `addopts`."""
    options = dict(_pytest_section(start))
    args = _addopts_args(options.get("addopts", ""))
    for arg, after in zip(args, [*args, ""][1:], strict=True):
        if arg in ("-o", "--override-ini"):
            arg = after
        else:
            arg = arg.removeprefix("--override-ini=").removeprefix("-o")
        key, eq, value = arg.partition("=")
        if eq and key in ("python_files", "python_classes", "python_functions"):
            options[key] = value
    return options


def _pytest_section(start: str | Path | None) -> dict[str, Any]:
    """The settings of the nearest pytest config at or above `start`, else {}."""
    import configparser
    import tomllib

    here = Path(start or ".").resolve()
    for d in (here, *here.parents):
        for name, section in (
            ("pytest.toml", "pytest"),
            (".pytest.toml", "pytest"),
            ("pytest.ini", "pytest"),
            (".pytest.ini", "pytest"),
            ("pyproject.toml", ""),
            ("tox.ini", "pytest"),
            ("setup.cfg", "tool:pytest"),
        ):
            f = d / name
            if not f.is_file():
                continue
            try:
                if name.endswith(".toml"):
                    node: Any = tomllib.loads(safeio.read_text(f) or "")
                    for key in (section,) if section else ("tool", "pytest"):
                        node = node.get(key) if isinstance(node, dict) else None
                    if not section and isinstance(node, dict):
                        node = node.get("ini_options", node)
                    if not isinstance(node, dict):
                        continue
                    return node
                cp = configparser.ConfigParser(interpolation=None)
                cp.read_string(safeio.read_text(f) or "")
                if not cp.has_section(section):
                    continue
                # pytest stops at the first config that has the section, set or not.
                return dict(cp.items(section))
            except (OSError, ValueError, RecursionError, configparser.Error):
                continue
        if (d / ".git").exists():
            break
    return {}


_JS_TEST_EXTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")


#: Maven Surefire's and Failsafe's default includes: `Test*`, `*Test(s)`, `*TestCase`,
#: `IT*`, `*IT`, `*ITCase`.
_JVM_TEST_CLASS_RE = re.compile(r"Test\w*|\w*Tests?|\w*TestCase|IT\w*|\w*IT|\w*ITCase|\w*Spec")


#: Runners that collect by content, not file name, so any source file in a test location is
#: a test: XCTest (`Tests/`), googletest, xUnit/NUnit test projects, Gradle under `src/test`.
_CONTENT_COLLECTED_EXTS = frozenset(
    {"swift", "c", "cc", "cpp", "cxx", "cs", "kt", "kts", "groovy", "scala", "m", "mm"}
)


_CALLER_EDGES = frozenset({"CALLS", "REFERENCES", "READS", "TESTS", "INJECTS"})
_CLASS_KINDS = frozenset({"class", "struct", "object", "interface", "trait", "extension"})
#: Decorators that register a handler for a framework to call: `@bp.route`, `@app.get`,
#: `@celery.task`, `@receiver(post_save)`, `@app.on_event`.
_REGISTERING_RE = re.compile(
    r"route|get|post|put|patch|delete|head|options|websocket|api_route|task|shared_task"
    r"|receiver|connect|listener|listens_for|on|on_event|event|handler|errorhandler"
    r"|before_request|after_request|teardown_request|before_app_request|app_errorhandler"
    r"|context_processor|template_filter|template_global|job|scheduled_job"
    r"|subscribe|subscriber|register|hook|callback|middleware|exception_handler"
    r"|command|group|tool"
)
#: `class X(Base, Mixin):`, the bases of a Python class signature.
_CLASS_BASES_RE = re.compile(r"^\s*class\s+\w+\s*\(([^)]*)\)")
#: Bases no framework instantiates for the user.
_PLAIN_BASES = frozenset(
    "object Exception BaseException ValueError TypeError RuntimeError KeyError ABC Protocol "
    "Enum IntEnum StrEnum Flag NamedTuple TypedDict Generic dict list str int tuple set "
    "BaseModel".split()
)


#: A JS/TS statement naming a module: `import type .. from`, `export .. from`, `require(..)`.
_JS_SPECIFIER_RE = re.compile(
    r"\b(?:import|export)\b(?P<type>\s+type\b(?!\s+from\b))?[^'\";()]{0,600}?\bfrom\s*"
    r"['\"](?P<a>[^'\"\n]{0,300})['\"]"
    r"|\b(?:require|import)\s*(?:\(\s*)?['\"](?P<b>[^'\"\n]{0,300})['\"]"
)


@lru_cache(maxsize=4096)
def _type_only_import(root: Any, importer: str, imported: str) -> bool:
    """Whether every import of `imported` in `importer` is for types alone: under
    `if TYPE_CHECKING:`, or a TS `import type`. False where that cannot be told."""
    parts = imported.split("/")
    stem = parts[-1].split(".")[0]
    if stem in ("__init__", "index") and len(parts) > 1:
        stem = parts[-2]
    seen: set[bool] = set()  # True: a type-only mention; False: one that runs
    if importer.endswith(_JS_SOURCE_EXTS):
        for m in _JS_SPECIFIER_RE.finditer(_source(root, importer) or ""):
            if (m["a"] or m["b"] or "").rstrip("/").split("/")[-1].split(".")[0] == stem:
                seen.add(bool(m["type"]))
    elif importer.endswith(".py"):
        seen = {typed for names, typed in _python_imports(root, importer) if stem in names}
    return seen == {True}


@lru_cache(maxsize=4096)
def _python_imports(root: Any, importer: str) -> list[tuple[set[str], bool]]:
    """The words of each import of a Python file that has a `TYPE_CHECKING`, and whether it
    stands under one."""
    src = _source(root, importer) or ""
    if "TYPE_CHECKING" not in src:
        return []
    try:
        todo: list[tuple[ast.AST, bool]] = [(ast.parse(src), False)]
    except (SyntaxError, ValueError, RecursionError):
        return []
    found: list[tuple[set[str], bool]] = []
    while todo:
        node, typed = todo.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names]
            names.append(getattr(node, "module", None) or "")
            found.append(({w for n in names for w in n.split(".")}, typed))
            continue
        guard = isinstance(node, ast.If) and (
            getattr(node.test, "id", getattr(node.test, "attr", "")) == "TYPE_CHECKING"
        )
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):  # no expression imports
            inner = getattr(node, field, None)
            if isinstance(inner, list):
                todo += [(x, typed or (guard and field == "body")) for x in inner]
    return found


#: What a JS/TS file binds with an import or `require`.
#: One way to split a clause into words, and a cap on them: linear on a run of spaces.
_JS_BOUND_RE = re.compile(
    r"\bimport\s+(?:type\s+)?(?P<clause>[\w$*{},]+(?:\s+(?!import\b)[\w$*{},]+){0,400}?)\s+from\b"
    r"|\b(?:const|let|var)\s+(?P<target>[\w$]+|\{[^{}=]*\})\s*=\s*require\s*\("
)
#: What it exports by name without `from`: `export {a}`, `export default a`,
#: `module.exports = {a}`, `exports.x = a`, `export const x = a`.
_JS_OUT_RE = re.compile(
    r"\bexport\s*(?:type\s*)?\{(?P<braces>[^{}]*)\}(?!\s*from\b)"
    r"|\bmodule\.exports\s*=\s*\{(?P<object>[^{}]*)\}"
    r"|(?:\bexport\s+default\s+|\bexport\s*=\s*|\bmodule\.exports\s*=\s*"
    r"|\bexports\.[\w$]+\s*=\s*|\bexport\s+(?:const|let|var)\s+[\w$]+\s*=\s*)"
    r"(?P<name>[A-Za-z_$][\w$]*)(?![\w$])(?!\s*[(\w$])"
)


@lru_cache(maxsize=4096)
def _exports_an_import(root: Any, path: str) -> bool:
    """Whether a JS/TS file exports a name it imported (`import {X}; export {X}`): it
    forwards that name to its own importers, whatever else it defines."""
    if not path.endswith(_JS_SOURCE_EXTS):
        return False
    src = _source(root, path) or ""
    bound: set[str] = set()
    for m in _JS_BOUND_RE.finditer(src):
        clause = re.sub(r"[\w$]+\s*(?:as\s+|:\s*)", "", m["clause"] or m["target"])
        bound.update(re.findall(r"[A-Za-z_$][\w$]*", clause))
    if not bound:
        return False
    return any(
        not bound.isdisjoint(
            re.findall(r"[A-Za-z_$][\w$]*", m["braces"] or m["object"] or m["name"] or "")
        )
        for m in _JS_OUT_RE.finditer(src)
    )


#: Methods the standard library calls through its own interfaces (`errors.Is` calls
#: `Unwrap`, `sort.Sort` calls `Less`): no call in the repository leads to them.
_GO_STDLIB_METHODS = frozenset(
    "Error String GoString Format Unwrap Is As Timeout Temporary MarshalJSON UnmarshalJSON "
    "MarshalText UnmarshalText MarshalBinary UnmarshalBinary MarshalXML UnmarshalXML "
    "MarshalYAML UnmarshalYAML GobEncode GobDecode ServeHTTP RoundTrip Header WriteHeader "
    "Flush Hijack CloseNotify Push Pop Less Len Swap Read Write Close Seek ReadAt WriteAt "
    "ReadFrom WriteTo ReadByte WriteByte WriteString Scan Value Set Get Type Open Stat ReadDir "
    "ReadFile Sub Glob LogValue Handle Enabled WithAttrs WithGroup Deadline Done Err".split()
)


#: Those of them the library runs on a value it is handed (`json.Marshal(x)`, `Println(x)`), and
#: hardly any code calls: a caller the graph knows is not how they are reached.
_GO_IMPLICIT_RE = re.compile(
    r"(?:Unm|M)arshal|Gob|(?:Error|String|GoString|Format|ServeHTTP|Less|Swap|LogValue)$"
)


#: The text before a name on the line that declares it.
_GO_DECLARES_RE = re.compile(r"func\b[ \t]*(?:\([^)]*\)[ \t]*)?$")


#: How many parameters the everyday names among them take in the standard library
#: (`flag.Getter.Get()`, `flag.Value.Set(s)`): Go matches an interface by exact signature.
_GO_STDLIB_PARAMS = {
    **dict.fromkeys(
        "Get Type Value Pop Len Done Err String Error Close Flush Header".split(), (0,)
    ),
    **dict.fromkeys("Set Open ReadDir ReadFile Sub Glob Read Write Is As".split(), (1,)),
    "Stat": (0, 1),  # `fs.File.Stat()`, `fs.StatFS.Stat(name)`
    **dict.fromkeys(("Scan", "Push"), (1, 2)),  # `heap.Push(x)`, `http.Pusher.Push(t, o)`
}

_GO_STDLIB_FAILS = frozenset(
    "Set Open Stat ReadDir ReadFile Sub Glob Read Write Scan Close".split()
)  # and these return an error


def _go_stdlib_shape(node: Record) -> bool:
    """Whether a method named like a standard-library one can be it: `Get(key string)` and
    `Sub(key string) *Viper` cannot. True where its parameters cannot be counted."""
    name = str(node.get("name") or "")
    m = re.search(rf"\)\s*{re.escape(name)}\s*\(", str(node.get("signature") or ""))
    if name not in _GO_STDLIB_PARAMS or m is None:
        return True
    depth, commas, given = 1, 0, ""
    for i, ch in enumerate(m.string[m.end() :], m.end() + 1):
        depth += (ch in "([{") - (ch in ")]}")
        if not depth:
            params = commas + bool(given.strip())  # a trailing comma adds none
            fails = name in _GO_STDLIB_FAILS
            return params in _GO_STDLIB_PARAMS[name] and (not fails or "error" in m.string[i:])
        if ch == "," and depth == 1:
            commas, given = commas + 1, ""
        else:
            given += ch
    return True


def _go_value_names(walk: _TestWalk, names: set[str]) -> set[str]:
    """Those of `names` some Go file mentions other than to declare or call them."""
    left, out = set(names), set()
    for path in walk.by_path:
        if not left or not path.endswith(".go"):
            continue
        src = _source(walk.root, path) or ""
        for name in [n for n in left if n in src]:
            for m in re.finditer(rf"\b{re.escape(name)}\b(?![ \t]*[(\[])", src):
                # Bounded: a long line must not be re-read for every mention on it.
                low = max(0, m.start() - 300)
                line = src[max(low, src.rfind("\n", low, m.start()) + 1) : m.start()]
                if "//" not in line and not _GO_DECLARES_RE.match(line):
                    out.add(name)
                    left.discard(name)
                    break
    return out


#: C code, or another package, runs the function: `//export onData`, `//go:linkname f`.
_GO_EXPORT_RE = re.compile(r"(?m)^//(?:export|go:linkname)[ \t]+(\w+)")
_GO_FUNC_NAME_RE = re.compile(r"(?m)^func\s*(?:\([^)\n]*\)\s*)?\w+")
_GO_USE_RE = re.compile(r"(\.[ \t]*)?\b([A-Za-z_]\w*)\b(?=([ \t]*[(\[])?)")


def _go_named(walk: _TestWalk, path: str) -> tuple[set[str], set[str]]:
    """(names Go code can mean a function of `path`'s package by, those said without a call).
    A function is named bare in its own package and in what imports it, never otherwise."""
    folder = path.rpartition("/")[0]
    if (known := walk.go_named.get(folder)) is not None:
        return known
    own = {p for p in walk.by_path if p.endswith(".go") and p.rpartition("/")[0] == folder}
    users = {
        str(e.get("src") or "").removeprefix("file:")
        for p in own
        for e in walk.reverse_edges.get(f"file:{p}", ())
        if e.get("type") == "IMPORTS"
    }
    if not any(posixpath.basename(p) == "go.mod" for p in walk.by_path):
        users = {p for p in walk.by_path if p.endswith(".go")} - own  # imports are guesses
    named, held = walk.go_named[folder] = set(), set()
    for f in own | users:
        source = _source(walk.root, f)
        named.update(_GO_EXPORT_RE.findall(source or ""))
        texts = [str(c.get("text") or "") for c in walk.by_path.get(f, ())]
        code = _without_comments("go", "\n".join(texts) if source is None else source)
        for dot, name, call in _GO_USE_RE.findall(_GO_FUNC_NAME_RE.sub("func", code)):
            if f in users or not dot or f.endswith("_test.go"):  # `package x_test` says `x.F`
                named.add(name)
                if not call:
                    held.add(name)
    return named, held


def _uncalled_go_functions(walk: _TestWalk) -> list[str]:
    """Reached Go functions and methods nothing calls: almost always a function value
    (`map[string]func(int) int{"a": handleA}`, `h.List`), whose users have no edge. A
    function no code names has no user; a method may still serve an interface."""
    out = []
    free: dict[str, str] = {}
    for nid in walk.visited:
        node = walk.index.store.node(nid) or {}
        path = str(node.get("path") or "")
        name = str(node.get("name") or "")
        # A guess (`x.Unwrap()` on some other type) is no proof of who calls it.
        if (
            node.get("kind") not in ("function", "method")
            or not path.endswith(".go")
            or name in ("main", "init")
            or is_test_path(path)
            or (_has_sure_caller(walk.reverse_edges, nid) and not _GO_IMPLICIT_RE.match(name))
        ):
            continue
        called = any(e.get("type") in _CALLER_EDGES for e in walk.reverse_edges.get(nid, ()))
        if node.get("kind") == "method":
            if not called or name in _GO_STDLIB_METHODS:
                out.append(nid)
            continue
        named, held = _go_named(walk, path.replace("\\", "/"))
        if not called and name in named:
            out.append(nid)
        elif called and name in held:
            free[nid] = name  # guessed calls only: a value use can hide the real caller
    values = _go_value_names(walk, set(free.values()))
    out += [nid for nid, name in free.items() if name in values]
    return sorted(out)


_RUST_TRAIT_IMPL_RE = re.compile(r"\bfor\s+[^<\s]")  # `impl T for X`, not `for<'a> Fn(&'a)`


def _uncalled_rust_trait_methods(walk: _TestWalk) -> list[str]:
    """Reached methods of an `impl Trait for X` or a trait that nothing surely calls: they
    run through the trait (`Display::fmt`, a generic bound), and no edge records that."""
    reached: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for nid in walk.visited:
        node = walk.index.store.node(nid) or {}
        path = str(node.get("path") or "")
        if (
            node.get("kind") in ("method", "function", "signature", "method_signature")
            and path.endswith(".rs")
            and not is_test_path(path)
            and not _has_sure_caller(walk.reverse_edges, nid)
        ):
            reached[path].append((nid, int(node.get("start_line") or 0)))
    if not reached:
        return []
    out: set[str] = set()
    for n in walk.index.nodes.values():
        methods = reached.get(str(n.get("path") or ""))
        if methods and (
            n.get("kind") == "trait"
            or (n.get("kind") == "impl" and _RUST_TRAIT_IMPL_RE.search(str(n.get("signature"))))
        ):
            low, high = int(n.get("start_line") or 0), int(n.get("end_line") or 0)
            out.update(nid for nid, line in methods if low <= line <= high)
    return sorted(out)


def _package_init_tests(index: Any, walk: _TestWalk, module_level: set[str]) -> set[str]:
    """The tests that run a changed `__init__.py`: importing any module of its package does,
    with no import edge to the `__init__.py` itself."""
    packages = tuple(p[: -len("__init__.py")] for p in module_level if p.endswith("/__init__.py"))
    if not packages:
        return set()
    files = {
        path
        for n in index.nodes.values()
        if (path := str(n.get("path") or "").replace("\\", "/")).startswith(packages)
    }
    queue = list(files)
    while queue:
        for e in walk.reverse_edges.get(f"file:{queue.pop()}", ()):
            src = str(e.get("src") or "").removeprefix("file:")
            if e.get("type") == "IMPORTS" and src not in files:
                files.add(src)
                queue.append(src)
    return {f for f in files if walk._test_like(f)}


def _go_init_tests(index: Any, walk: _TestWalk, spans: Any) -> set[str]:
    """The tests of each package whose `init` was reached, and of its transitive importers:
    `init` runs on import, so no call edge leads from it to a test. `TestMain` runs for the
    tests beside it.
    A deleted `init` is no node of the new tree's index: the diff names its file."""
    queue = [
        path.rpartition("/")[0]
        for p, names in getattr(spans, "removed_defs", {}).items()
        if "init" in names
        and (path := p.replace("\\", "/")).endswith(".go")
        and not is_test_path(path)
    ]
    mains: set[str] = set()
    for nid in walk.visited:
        node = walk.index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        if node.get("kind") == "function" and path.endswith(".go"):
            if node.get("name") == "init" and not is_test_path(path):
                queue.append(path.rpartition("/")[0])
            elif node.get("name") == "TestMain" and is_test_path(path):
                mains.add(path.rpartition("/")[0])
    if not queue and not mains:
        return set()
    by_folder: dict[str, list[str]] = defaultdict(list)
    for nid in index.nodes:
        if nid.startswith("file:") and nid.endswith(".go"):
            by_folder[nid[5:].rpartition("/")[0]].append(nid[5:])
    seen: set[str] = set()
    out = {t for folder in mains for t in by_folder[folder] if t.endswith("_test.go")}
    while queue:
        folder = queue.pop()
        if folder in seen:
            continue
        seen.add(folder)
        for f in by_folder.get(folder, ()):
            if f.endswith("_test.go"):
                out.add(f)
            for e in walk.reverse_edges.get(f"file:{f}", ()):
                if e.get("type") != "IMPORTS":
                    continue
                src = str(e.get("src") or "").removeprefix("file:")
                if src.endswith("_test.go"):  # nothing imports a test: stop at its folder
                    out.update(
                        t for t in by_folder[src.rpartition("/")[0]] if t.endswith("_test.go")
                    )
                else:
                    queue.append(src.rpartition("/")[0])
    return out


#: Languages whose files share a namespace with no import naming each other.
_NAMESPACE_EXTS = frozenset({"cs", "go", "java", "kt", "kts", "scala", "swift"})
#: Where a one-line def's body starts: after `)`, a return type, and `{` or `=`.
#: Scala also `def all: List[Int] = xs.map(work)`.
_DEF_BODY_RE = re.compile(r"\)[^(){}=\n]*?(?:\{|=(?![=>]))|^(?:=>|[^(){}=\n])*=(?![=>])")
#: A function given as a parameter's default or injected dependency, `{0}` its name.
_DEFAULT_USE = (
    r"=[ \t]*(?:[\w.]*[\[({{][^\])}}]*?(?<![\w$.]))?&?(?:[\w$]*(?:\.|::))*{0}[ \t]*[,)\]}}]"
    r"|\b(?:Depends|Security|Inject|Provide)\([ \t]*(?:\w+\.)?{0}[ \t]*[,)]"
)
_MAIN_GUARD_RE = re.compile(r"(?m)^if __name__ == ['\"]__main__['\"]:.*(?:\n[ \t].*)*")
_CHUNK_HEADER_RE = re.compile(r"\A(?:# [^\n]*\n)+")
#: Not Rust's `#[serde(..)]` or C's `*out = work;`.
_COMMENT_LINE_RE = re.compile(r"^\s*(?:#(?!!?\[)|//|/\*|\*+(?=[\s/]|$)|--)")
#: Lines whose mention of a name is no use of its value. C# `using var t = new Timer(work);`,
#: RxJS `from(xs).pipe(map(work))` are code.
_IMPORT_LINE_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:#include\b|using\b(?!\s*\(|\s+[\w.<>?]+\s+\w+\s*=)"
    r"|(?:import|from|use|require|package)\b(?!\.|\s*[(=:,)\]]))"
)
#: The names of a Python import over several lines: a `)` in a comment ends none.
_PY_NAMES = r"\((?:#[^\n]*\n|[^)#])*\)"
#: A line of either kind, in a whole text.
_NO_USE_LINE_RE = re.compile(
    rf"(?m)(?:{_COMMENT_LINE_RE.pattern}|{_IMPORT_LINE_RE.pattern}).*".replace(
        r"^\s*", r"^[^\S\n]*"
    )
)
_WORD_RE = re.compile(r"\w+")
_UNCALLED_WORD_RE = re.compile(r"\b\w+(?![\w(])")
#: An import whose names stand on lines of their own, or a JS re-export: who imports that is
#: walked itself. `export { work as run } from` stays: its importers never say `work`.
_IMPORT_LIST_RE = re.compile(
    rf"(?m)^[ \t]*(?:from[ \t]+[\w.]+[ \t]+import[ \t]*{_PY_NAMES}"
    r"|(?:pub(?:\([^)\n]*\))?[ \t]+)?use[ \t][^;{(\n]*\{[^;]*;|import\b[^\n;{(=]*\{[^}]*\}"
    r"|export\s*(?:type\s*)?\{(?![^}]*\bas\b)[^}]*\}\s*from\b)"
)
_STRING = r"\"(?:\\.|[^\"\\])*(?:\"|$)"
#: The strings and the comment of one line, `#` or `//` its mark. Rust's `'a` is no string,
#: nor the JS regex `/^https:\/\//` a comment or the `"` in `/"/g` the start of a string.
_NO_CODE_RES = {
    "#": re.compile(rf"{_STRING}|'(?:\\.|[^'\\])*'|(?:^|(?<=\s))#.*"),
    "//": re.compile(
        rf"{JS_REGEX_LITERAL}|{_STRING}|'(?:\\.|[^'\\])*'|(?<![:\\])//.*|(?<!\\)/\*.*?(?:\*/|$)"
    ),
    ".rs": re.compile(rf"{_STRING}|'(?:\\.[^']*|[^'\\])'|//.*|/\*.*?(?:\*/|$)"),
}


@lru_cache(maxsize=16384)
def _imported_names(root: Any, path: str) -> frozenset[str] | None:
    """The names the imports of a Python or JS/TS file bind, None where that cannot be told
    (`import *`, a script that imports nothing): any other bare name is no function of
    another file, nor is `row.name` a function `name`."""
    src = _source(root, path) or ""
    if path.endswith(".py"):
        rx = _PY_BINDS_RE
    elif path.endswith(_JS_SOURCE_EXTS):
        rx = _JS_BINDS_RE
    else:
        return None
    found = [m[0] for m in rx.finditer(src)]
    if not found or any(re.search(r"import\s*\*\s*(?:#|$)", x) for x in found):
        return None
    return frozenset(re.findall(r"[A-Za-z_$][\w$]*", " ".join(found)))


_PY_BINDS_RE = re.compile(
    rf"(?m)(?:^|[:;])[ \t]*(?:from[ \t]+[\w.]+[ \t]+import[ \t]*(?:{_PY_NAMES}|(?:[^\n\\]|\\\r?\n)*)"
    r"|import[ \t](?:[^\n\\]|\\\r?\n)*)"
    r"|^[ \t]*\w+[ \t]*=[^\n]*\b(?:import_\w+|__import__|importorskip|lazy\w*)\b"
)
#: `import x, {y} from`, `export {x} from`, `const {x} = require(..)`, `const {x} = foo`.
_JS_BINDS_RE = re.compile(
    r"\bimport\b(?://[^\n]*\n|/\*[\s\S]{0,2000}?\*/|[^'\"();=/]){0,2000}|\bexport\s*(?:type\s*)?\{[^{}]*\}"
    r"|\b(?:const|let|var)\s*(?:\{[^{}=]*\}\s*=|[\w$]+\s*=\s*(?:await\s+)?(?:require|import)\b)"
)


@lru_cache(maxsize=16384)
def _go_package_names(root: Any, path: str, user: str) -> tuple[str, ...]:
    """What Go file `user` calls the package of `path`: its name, an import's alias, "" for
    its own folder or `import . "x"`."""
    folder = path.rpartition("/")[0]
    if user.rpartition("/")[0] == folder:
        return ("",)
    clause = re.search(r"(?m)^package[ \t]+(\w+)", _source(root, path) or "")
    package = clause[1] if clause else folder.rpartition("/")[2]
    found = {package}
    for alias, target in re.findall(
        r"(?m)^[ \t]*(?:import[ \t]+)?([\w.]+)[ \t]+\"([^\"\n]+)\"", _source(root, user) or ""
    ):
        last = re.sub(r"/v\d+\Z", "", target).rpartition("/")[2]
        if last in (package, folder.rpartition("/")[2]):
            found.add("" if alias == "." else alias)
    return tuple(sorted(found))


def _js_specifier(path: str) -> str:
    """How an import of JS/TS file `path` names it."""
    stem = path.rpartition("/")[2].partition(".")[0]
    stem = re.escape(path.split("/")[-2] if stem == "index" and "/" in path else stem)
    return rf"['\"][^'\"\n]*(?<![\w-]){stem}(?:/index)?(?:\.\w+)?['\"]"


@lru_cache(maxsize=16384)
def _holds_module(root: Any, user: str, path: str) -> bool:
    """Whether `user` imports the whole module `path` and passes it on (`apply(foo, x)`,
    `self.impl = foo`, `{...foo}`): any `mod.work` there may then be its `work`."""
    src = _source(root, user) or ""
    found: set[str] = set()
    if user.endswith(".py"):
        file = path.removesuffix("/__init__.py") + ".py" if path.endswith("/__init__.py") else path
        stem = file.rpartition("/")[2].removesuffix(".py")
        if _imports_module(root, user, file) or stem in (_imported_names(root, user) or ()):
            dotted = rf"\bimport[ \t]+(?:\w+\.)+{re.escape(stem)}[ \t]+as[ \t]+(\w+)"
            found = {stem, *_import_aliases(root, user, stem), *re.findall(dotted, src)}
    else:
        module = _js_specifier(path)
        held = (
            rf"\bimport\s+(?:\*\s*as\s+)?([\w$]+)\s*(?:,\s*(?:\{{[^{{}}]*\}}|\*\s*as\s+([\w$]+))\s*)?"
            rf"from\s*{module}|(?<![\w$.])([\w$]+)\s*=\s*(?:await\s+)?(?:require|import)\(\s*{module}"
        )
        found = {x for names in re.findall(held, src) for x in names if x}
    if not found:
        return False
    alt = "|".join(map(re.escape, sorted(found)))
    # Not `foo.work`, `foo = ..`, the `'./foo'` of its import or a `"foo"`.
    passed = rf"(?<![\w$/\"'])(?:{alt})(?![\w$\"'])(?!\s*(?:\??\.(?!\.)|\(|=(?!=)))"
    return bool(re.search(passed, _NO_USE_LINE_RE.sub("", _without_import_lists(src))))


@lru_cache(maxsize=16384)
def _default_names(root: Any, path: str, user: str) -> tuple[str, ...]:
    """What JS/TS file `user` calls the default export of `path`."""
    module = _js_specifier(path)
    found = re.findall(
        rf"\bimport\s+([\w$]+)\s*(?:,\s*\{{[^{{}}]*\}}\s*)?from\s*{module}"
        rf"|\b(?:const|let|var)\s+([\w$]+)\s*=\s*(?:await\s+)?require\(\s*{module}",
        _source(root, user) or "",
    )
    return tuple(sorted({a or b for a, b in found}))


#: What a JS/TS file exports as its default.
_JS_DEFAULT = (
    r"(?:\bexport\s+default\s+|\bmodule\.exports\s*=\s*)(?:async\s+)?(?:function\s*\*?\s*|new\s+)?"
)


def _value_ref_re(
    node: Record,
    local: bool = False,
    module: str | None = None,
    through: tuple[str, ...] = (),
) -> re.Pattern[str] | None:
    """How a value use of `node` reads, or None when none can be told from other text.
    `local`: in a file of the method's class or a subclass, where `self.m` is the method too.
    `module`: the use must name it (`users::list`), for a Rust file no import ties to it.
    `through`: what holds an object of the method's class, or the Go names of its package."""
    name, signature = str(node.get("name") or ""), str(node.get("signature") or "")
    path, qual = str(node.get("path") or "").replace("\\", "/"), str(node.get("qualname") or name)
    if path.endswith(_C_EXTS) and node.get("kind") == "function":
        # `void Foo::run()` is a method; without the `Foo::`, a function of a namespace.
        qual = qual if re.search(rf"::\s*{re.escape(name)}\s*\(", signature) else name
    rx = _value_ref(
        name,
        path,
        node.get("kind"),
        qual,
        local,
        module,
        through,
    )
    if re.match(r"[^(]*\binfix\s+fun\b", signature):  # `a plusOne b`
        infix = rf"(?<=[\w)\]}}\"'])[ \t]+{re.escape(name)}[ \t]+(?=[\w(\[{{\"'])"
        return re.compile(rf"{rx.pattern}|{infix}" if rx else infix)
    return rx


def _named_uses(node: Record, names: tuple[str, ...]) -> list[re.Pattern[str]]:
    """How a value use of `node` reads under each of `names`."""
    found = (_value_ref_re({**node, "name": x, "qualname": x}) for x in names)
    return [r for r in found if r]


def _value_position(ref: str, path: str) -> str:
    """`ref` where a value stands (`map(fmt, xs)`, `x ? fmt : g`, `return fmt`, a line of a
    list), so prose and docstrings that say "put" or "quote" are no use of `put` or `quote`."""
    before = r"[(,=\[{:?]|=>|&&|\|\||\b(?:return|yield|else|or|and)\b"
    after = r"[,)\]};]|$|&&|\|\||\?\?|(?:if|else|or|and|as|satisfies)\b"
    if path.endswith(_C_EXTS):  # `(Fn)work`, `out << work`, `xs | work`, `{conv<int>, &work}`
        before += r"|<<|\||\([\w:<>*& \t]+\)"
        ref = rf"&?(?:{ref})(?:{_C_TEMPLATE})?"
    elif path.endswith(".rs"):
        before += "|&"
    elif path.endswith((".scala", ".sc")):  # `xs map work`, `work _`
        before += r"|[\w)\]][ \t]"
        after += r"|_(?!\w)"
    elif path.endswith(_JS_SOURCE_EXTS):  # `work!`
        after += "|!(?!=)"
    elif path.endswith(".py"):  # `for f in work, other`
        before += r"|\bin\b"
    return (
        rf"(?:{before})[ \t]*\*?(?:{ref})[ \t]*(?={after})"
        rf"|(?:\?|:=)[ \t]*(?:{ref})[ \t]*:|^[ \t]*(?:{ref})[ \t]*[,;]?[ \t]*$"
    )


#: Ruby code that names a method: `method(:work)`, `send("work")`, `before_action :work`, `&:work`.
_RUBY_NAMES_METHOD = (
    r"(?:\b(?:\w*method|\w*send\w*|try!?|\w+_(?:action|filter|save|create|update|destroy|commit"
    r"|validation)|validate|delegate|rescue_from)\b[^\n]{0,80}?|&)"
)


def _sure_values(n: str, path: str) -> list[str]:
    """What names the function `n` and nothing else, wherever it stands."""
    if path.endswith(".rb"):
        return [rf"{_RUBY_NAMES_METHOD}(?::{n}(?!:)|[\"']{n}[\"'])"]
    if path.endswith((".java", ".kt", ".kts")):  # `Fmt::shout`, `mapper::toDto`, `::transform`
        return [rf"(?<![\w$.])(?:[A-Za-z_$][\w$.]*)?::{n}"]
    if path.endswith(".rs"):  # `#[serde(default = "work")]`
        by_name = r"(?:default|with|getter|function|\w+_(?:with|if|fn))"
        return [rf"\b{by_name}[ \t]*=[ \t]*\"(?:\w+::)*{n}\""]
    return []


@lru_cache(maxsize=16384)
def _value_ref(
    name: str,
    path: str,
    kind: Any,
    qual: str,
    local: bool,
    module: str | None,
    through: tuple[str, ...],
) -> re.Pattern[str] | None:
    # Kotlin's `::g` is unambiguous at any length.
    short = len(name) < 2 and not (path.endswith((".kt", ".kts")) and kind == "function")
    if kind == "object" and path.endswith((".kt", ".kts", ".scala", ".sc")) and not short:
        # A singleton passed as a value: `xs.sorted(ByLength)`, `register(Handler)`.
        return re.compile(rf"[(,{{=][ \t]*{re.escape(name)}\b[ \t]*(?=[,)\]}};]|$)")
    if kind not in ("function", "method", "class") or not name or short or is_test_path(path):
        return None
    if kind == "class":
        return _class_value_re(name, path, qual)
    n = re.escape(name) + (r"(?![\w?!])" if path.endswith(".rb") else r"(?![\w$])")
    bare = rf"(?<![\w$.:]){n}"
    sure = _sure_values(n, path)
    if path.endswith(".go"):
        if kind == "method":  # through any receiver: `mux.HandleFunc("/x", h.List)`
            ref = rf"(?:(?<![\w$.])[A-Za-z_]\w*|\(\*[\w.]+\))\.{n}"  # or `(*Server).List`
        else:
            ref = "|".join(rf"(?<![\w$.]){x + '.' if x else ''}{n}" for x in through or ("",))
            ref = rf"(?:{ref})(?:\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\])?"  # `show[int]`, `show[[]byte]`
    # A C++ method defined out of line is a function named `Foo.run`.
    elif kind == "method" or ("." in qual and path.endswith(_C_EXTS)):
        # Only `Owner.method` reads as the method itself.
        owner = qual.rpartition(".")[0].rpartition(".")[2]
        if not owner:
            return None
        # `Calculator.Gross`, Java/Kotlin/C++ `Fmt::shout`
        owners = "|".join(map(re.escape, (owner, *through)))
        if local:
            owners += r"|self|this|cls|Self|static|parent|super(?:\(\))?"
        sure.append(rf"(?<![\w$])(?:{owners})(?:\??\.|::){n}")
        ref = ""
        if path.endswith(".php"):  # `array_map([self::class, "helper"], $xs)`
            sure.append(rf"(?:[\w\\]+::class|\$\w+)[ \t]*,[ \t]*[\"']{n}[\"']")
            sure.append(rf"[\"'](?:(?:[\w\\]*\\)?{re.escape(owner)}|self|static|parent)::{n}[\"']")
        elif path.endswith(_JS_SOURCE_EXTS):  # `xs.map(this.mapper.toDto)`
            # Through a field only: any `x.value` in value position is mostly a property.
            ref = rf"(?<![\w$.])this\.[A-Za-z_$][\w$]*\.{n}"
        elif path.endswith(".cs"):  # `[Column]` is no constructor; `xs.Select(calc.Gross)`
            ref = rf"(?<![\w$.:])(?:this\.)?(?:[A-Za-z_]\w*\.)?{n}" if name != owner else ""
        elif path.endswith((".scala", ".sc")) or (local and path.endswith(".swift")):
            ref = bare if name != owner else ""
    elif path.endswith((".kt", ".kts")):
        ref = ""  # only `::price`: a bare `price` is a variable, `item.price` a property
    elif "." in qual:
        return None  # nested (`run_command.app`): only its parent can name it
    elif module:
        ref = rf"(?<![\w$.:])(?:[A-Za-z_]\w*::){{0,3}}{re.escape(module)}::{n}"
    elif path.endswith(".swift"):
        ref = bare  # `xs.map(price)`; `item.price` is a property
    else:
        # `fmt`, or through its module: `fmt.fmt_lower`, `fmt::shout`
        dot = "::" if path.endswith((*_C_EXTS, ".rs", ".php")) else r"(?:\??\.|::)"
        ref = rf"(?<![\w$.:])(?:[A-Za-z_$][\w$]*{dot}){{0,4}}{n}"
        if path.endswith(".php"):  # `array_map('fmt', $xs)`; `$xs['fmt']` is a key
            ref += rf"|(?<![\w)\]]\[)[\"']\\?(?:\w+\\)*{n}[\"']"
        elif path.endswith(_JS_SOURCE_EXTS):
            sure.append(rf"(?<![\w$.]){n}\.(?:bind|call|apply)\(")
    # A mention that is no call, and no `Owner.method = ...` putting another in its place.
    uses = [rf"(?:{x})(?![ \t]*(?:{_C_TEMPLATE})?\()(?![ \t]*=(?!=))" for x in sure]
    return re.compile("|".join([*uses, *([_value_position(ref, path)] if ref else [])]))


#: Methods the language or its standard library runs with no call naming them: duck-typed
#: streams (`print(file=x)`), JS, Java, C# and Ruby protocols, Kotlin operator functions.
_IMPLICIT_METHODS = frozenset(
    "write writelines read readline flush close keys toString toJSON valueOf then next "
    "equals hashCode compareTo compare run call apply iterator hasNext invoke plus minus "
    "times div contains ToString Equals GetHashCode Dispose CompareTo GetEnumerator "
    "to_s to_str to_a to_ary to_h to_proc inspect each hash coerce".split()
)
#: A declaration naming a base: `extends`, `implements`, `: Base`, Ruby's `< Base`.
_BASE_CLAUSE_RE = re.compile(r"\b(?:extends|implements)\b|(?<!:):(?!:)|<[ \t]+[A-Z]")
#: How code uses a type with no call the graph can link, `{0}` the type's name: a C++
#: declaration (`Foo f;`, a member, `vector<Foo>`; `Foo*` builds nothing) or a `const Foo&`
#: parameter, which converts its argument, Scala's `case Foo(x)` and `import Foo._`,
#: Java `Foo::new` and `Class.forName("a.Foo")`, Kotlin `::Foo`, C# `Foo f = new();`, Swift `@Foo` and `Foo.init`, PHP
#: `[Foo::class, "m"]`.
_TYPE_USE = {
    "c": r"\b{0}\b(?!\s*(?:[*&]|::))",
    "cpp": r"\b{0}\b(?!\s*(?:[*&]|::))|\bconst\s+{0}\s*&",
    "scala": r"\b{0}\b",
    "java": r"\b{0}\s*::\s*new\b|\"[\w.$]*\b{0}\"",
    "kotlin": r"::{0}\b|\"[\w.$]*\b{0}\"",
    "csharp": r"\b{0}\b",
    "swift": r"@{0}\b|\b{0}\.init\b",
    "php": r"\b{0}::class\b|[\"'][\w\\]*\b{0}::",
}
#: Where a method is passed through an object by name: `xs.map(svc.work)`.
_INSTANCE_EXTS = (
    *(".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"),
    *(".swift", ".scala", ".sc"),
)
#: Where `_TYPE_USE` is more than building the type.
_NAMED_USE_EXTS = (".scala", ".sc", ".swift", ".php")
_TARGET_TYPED_NEW_RE = re.compile(r"\bnew\s*\(")
_C_LANGS = ("c", "cpp", "objc")
_C_HEADER_EXTS = (".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp", ".tpp")
_C_EXTS = (".c", ".cc", ".cpp", ".cxx", ".ino", ".m", ".mm", *_C_HEADER_EXTS)
#: `<int, Vec<int>>`
_C_TEMPLATE = r"<[^<>;(){}]*(?:<[^<>;(){}]*>[^<>;(){}]*)*>"
_C_ALIAS_RE = re.compile(
    r"\btypedef\s([^;{}]{0,400}?)(\w+)\s*;|\busing\s+(\w+)\s*=([^;{}]{0,400});"
)
_C_DEFINE_RE = re.compile(r"(?m)^[ \t]*#[ \t]*define[ \t]+\w+(\([^()\n]*\))?((?:\\\r?\n|[^\n])*)")
_C_NO_CODE_RE = re.compile(
    r'"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])\'|//[^\n]*|/\*(?:[^*]|\*(?!/))*(?:\*/)?'
)
_SPAN_EXTS = (
    *_C_EXTS,
    *(".cs", ".java", ".kt", ".kts", ".scala", ".sc", ".swift", ".php", ".rs", ".go"),
)
_CONSTRUCTORS = frozenset({"__init__", "__new__", "__post_init__", "constructor"})
#: Files where a class names its type in a value position: a dispatch table
#: (`{"gzip": GzipDecoder}`), a default (`retry_cls=Retry`), an argument, a `return`.
_CLASS_VALUE_EXTS = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")


def _class_value_re(name: str, path: str, qual: str) -> re.Pattern[str] | None:
    """A class used as a value. Not an annotation (`x: Pager`), a generic (`List[Pager]`) or a
    TypeVar bound; an untyped JS object key (`{ gzip: GzipDecoder }`) is a value."""
    if not path.endswith(_CLASS_VALUE_EXTS) or "." in qual:
        return None
    key = r"|\w[ \t]*:" if path.endswith((".js", ".jsx", ".mjs", ".cjs")) else ""
    ref = rf"(?<![\w$.:])(?:[A-Za-z_$][\w$]*\.){{0,4}}{re.escape(name)}\b"
    return re.compile(
        rf"(?:(?<![\w\]])\[|[(,{{]|(?<!\bbound)=|(?<=[\"'])[ \t]*:{key}|\breturn)[ \t]*{ref}[ \t]*(?=[,)\]}};]|$)"
    )


_TYPE_KINDS = frozenset(
    {"class", "enum", "struct", "interface", "object", "record", "type", "trait"}
)


def _only_members_edited(
    index: Any, walk: _TestWalk, nid: str, spans: Any, modified: set[str]
) -> bool:
    """Whether every changed span touching `nid` lies inside one edited member of it: its own
    body (a field, a constant) is untouched, so what its readers read is too. A span running
    past a member's end is a change there: a deleted field leaves only the two lines around
    the gap."""
    node = index.store.node(nid) or {}
    path = str(node.get("path") or "").replace("\\", "/")
    start, end = node.get("start_line") or 0, node.get("end_line") or 0
    inner = []
    for m in modified.intersection(walk.symbols_by_path.get(path, ())):
        n = index.store.node(m) or {}
        a, b = n.get("start_line") or 0, n.get("end_line") or 0
        if m != nid and start <= a and b <= end and (a, b) != (start, end):
            inner.append((a, b))
    changed = [
        (s, e)
        for p, line_spans in spans.items()
        if p.replace("\\", "/") == path
        for s, e in line_spans
        if s <= end and e >= start
    ]
    return bool(changed) and all(any(a <= s and e <= b for a, b in inner) for s, e in changed)


def _shrunk_types(index: Any, walk: _TestWalk, spans: Any) -> set[str]:
    """Types where a line-removing hunk touches a member's first or last line: git merges a
    field deleted beside a one-line or re-declared method into that method's hunk, and only
    the new method line is left to show for it."""
    out: set[str] = set()
    for p, hunks in getattr(spans, "shrunk", {}).items():
        nodes = [
            index.store.node(n) or {} for n in walk.symbols_by_path.get(p.replace("\\", "/"), ())
        ]
        for s, e in hunks:
            edges = [
                line
                for n in nodes
                if n.get("kind") in ("method", "function")
                for line in (n.get("start_line") or 0, n.get("end_line") or 0)
                if s <= line <= e
            ]
            out.update(
                str(n["id"])
                for n in nodes
                if n.get("kind") in _TYPE_KINDS | {"impl"}
                and any((n.get("start_line") or 0) < ln < (n.get("end_line") or 0) for ln in edges)
            )
    return out


#: A Rust associated `const` / `static` (not a `const fn`), its name.
_RUST_ASSOC_RE = re.compile(r"\b(?:const|static)\s+(?:mut\s+)?([A-Za-z_]\w*)\s*:")


def _class_attr_readers(
    index: Any, walk: _TestWalk, near: set[str], root: Any, spans: Any, modified: set[str]
) -> set[str]:
    """Code reading a member of an edited type (`Cfg.MAX`,
    `Color.Red`, `Cfg::LIMIT`): an edit to the type's body changes what it reads, and an
    attribute read leaves no edge. Looked for where the type can be named, and for Java and
    Kotlin in every file of its package (`src/test/...` shares the package of `src/main/...`).
    C# `using A;` names no file, so every `.cs` file is searched; an edited static
    constructor or static property counts as an edit to the type's body. After
    `using static A.Sq;` a member is read bare, so any member's name counts there.
    A Rust `impl` or `trait` constant (`const TABLE: T = build();`) is read as `X::TABLE`
    through any implementor or generic, so it is looked for by name in every `.rs` file."""
    built = {
        n.rpartition(".")[0]
        for n in near
        if _static_ctor(index, n, root) or _static_property(index, n)
    }
    gapped = _shrunk_types(index, walk, spans)
    types = [
        n
        for n in near | built | gapped
        if (index.store.node(n) or {}).get("kind") in _TYPE_KINDS | {"impl"}
        and (n in built | gapped or not _only_members_edited(index, walk, n, spans, modified))
    ]
    if not types:
        return set()
    by_path = walk.by_path
    out: set[str] = set()
    for nid in types:
        node = index.store.node(nid) or {}
        name = str(node.get("name") or "")
        path = str(node.get("path") or "").replace("\\", "/")
        consts: list[str] = []
        if path.endswith(".rs") and node.get("kind") in ("impl", "trait"):
            consts = [
                m
                for c in by_path.get(path, ())
                if c.get("node_id") == nid
                for m in _RUST_ASSOC_RE.findall(_code_of(str(c.get("text") or "")))
            ]
        if not name:
            continue
        scope = _value_scope(index, walk, by_path, path)
        if path.endswith(".cs"):
            scope |= {f for f in by_path if f.endswith(".cs")}
        elif path.endswith((".java", ".kt")):
            pkg = re.sub(r"^(?:.*?/)?(?:java|kotlin)/", "", path.rpartition("/")[0])
            scope |= {
                f
                for f in by_path
                if f.endswith((".java", ".kt"))
                and re.sub(r"^(?:.*?/)?(?:java|kotlin)/", "", f.rpartition("/")[0]) == pkg
            }
        rx = re.compile(rf"(?<![\w.]){re.escape(name)}[ \t]*(?:\.|::)[ \t]*[A-Za-z_]")
        if path.endswith(".go") and "interface" in str(node.get("signature") or ""):
            # A Go interface or constraint is used as a type (`s st.Store`, `[T Number]`),
            # never through a member: an edit to it changes what satisfies it.
            rx = re.compile(rf"(?<![\w.]){re.escape(name)}\b|\b[A-Za-z_]\w*\.{re.escape(name)}\b")
        # shortcut: by constant name alone, so another type's `X::TABLE` selects too.
        if consts:
            scope |= {f for f in by_path if f.endswith(".rs")}
            rx = re.compile(rf"{rx.pattern}|::[ \t]*(?:{'|'.join(consts)})\b")
        if path.endswith(".php"):
            scope |= _php_namespace_files(by_path, path, name, root)
        static_files: set[str] = set()
        bare: frozenset[str] = frozenset()
        if path.endswith(".cs"):
            static_files, bare = _using_static(by_path, node, root)
        for f in scope:
            if not (consts or f in static_files or walk.names_in(f, (name,))):
                continue
            for c in by_path.get(f, ()):
                user = str(c.get("node_id") or "")
                text = str(c.get("text") or "")
                if not (f in static_files or name in text or any(k in text for k in consts)):
                    continue
                if not user or user == nid or user.startswith(nid + "."):
                    continue
                if (consts or name in text) and rx.search(_code_of(text)):
                    out.add(user)
                elif f in static_files and not bare.isdisjoint(
                    re.findall(r"(?<![\w.])[A-Za-z_]\w*", _code_of(text))
                ):
                    out.add(user)
    return out


_PHP_NAMESPACE_RE = re.compile(r"(?m)^[ \t]*(?:<\?php[ \t]+)?namespace[ \t]+([\w\\]+)")


def _php_namespace_files(files: Iterable[str], path: str, name: str, root: Any) -> set[str]:
    """The `.php` files that can name `path`'s class with no import: those declaring its
    namespace, and those writing it in full (`\\App\\Name`)."""
    found = _PHP_NAMESPACE_RE.search(_source(root, path) or "")
    ns = found[1] if found else ""
    full = f"{ns}\\{name}"
    out: set[str] = set()
    for f in files:
        if not f.endswith(".php"):
            continue
        src = _source(root, f) or ""
        other = _PHP_NAMESPACE_RE.search(src)
        if (other[1] if other else "") == ns or full in src:
            out.add(f)
    return out


def _using_static(files: Iterable[str], node: Record, root: Any) -> tuple[set[str], frozenset[str]]:
    """(the `.cs` files that say `using static <...>.Name;`, the names `node`'s body declares).
    A `global using static` covers every file."""
    cs = {f for f in files if f.endswith(".cs")}
    rx = re.compile(
        r"(?m)^\ufeff?[ \t]*(global[ \t]+)?using[ \t]+static[ \t]+(?:[\w.]{0,200}[.:])?"
        rf"{re.escape(str(node.get('name')))}[ \t]*(?:<[^;\n]{{0,200}}>)?[ \t]*;"
    )
    found: set[str] = set()
    for f in cs:
        if m := rx.search(_source(root, f) or ""):
            if m[1]:
                found = cs
                break
            found.add(f)
    if not found:
        return found, frozenset()
    path = str(node.get("path") or "").replace("\\", "/")
    lines = (_source(root, path) or "").splitlines()
    body = "\n".join(lines[int(node.get("start_line") or 1) - 1 : node.get("end_line")])
    # A field, const, property or enum member: the word before `;`, `=`, `,`, `{`, `}`.
    return found, frozenset(re.findall(r"\b([A-Za-z_]\w*)(?=\s*(?:[;=,{}]|=>))", _code_of(body)))


def _dynamic_importers(index: Any, near: set[str]) -> set[str]:
    """Code loading an edited Python module by name, `importlib.import_module("app.x")`,
    which leaves no IMPORTS edge (a plugin loader)."""
    mods = set()
    for n in near:
        path = str((index.store.node(n) or {}).get("path") or "").replace("\\", "/")
        if path.endswith(".py"):
            dotted = path[:-3].removesuffix("/__init__").replace("/", ".")
            mods |= {dotted, dotted.removeprefix("src.")}
    if not mods:
        return set()
    rx = re.compile(
        r"import_module\(\s*[\"'](" + "|".join(map(re.escape, sorted(mods))) + r")[\"']"
    )
    return {
        str(c.get("node_id"))
        for c in index.chunks
        if c.get("node_id")
        and "import_module" in (c.get("text") or "")
        and rx.search(c.get("text") or "")
    }


def _js_dynamic_importers(walk: _TestWalk, near: set[str], root: Any) -> set[str]:
    """Code loading an edited JS/TS module with `import('./x')` (`React.lazy`, `.then`):
    what it takes from the module has no call edge."""
    out: set[str] = set()
    for path in {walk._path_of(n) for n in near}:
        if not path.endswith(_JS_SOURCE_EXTS):
            continue
        folder, _, base = path.rpartition("/")
        stem = base.rsplit(".", 1)[0]
        if stem == "index":
            stem = folder.rpartition("/")[2] or stem
        rx = re.compile(
            rf"\bimport\(\s*['\"`][^'\"`\n]*\b{re.escape(stem)}(?:/index)?(?:\.\w+)?['\"`]"
        )
        for e in walk.reverse_edges.get(f"file:{path}", ()):
            if e.get("type") != "IMPORTS":
                continue
            importer = str(e.get("src") or "").removeprefix("file:")
            src = _source(root, importer) or ""
            for m in rx.finditer(src) if "import(" in src else ():
                line = src.count("\n", 0, m.start()) + 1
                holders = {
                    str(c["node_id"])
                    for c in walk.by_path.get(importer, ())
                    if c.get("node_id")
                    and c.get("kind") in ("function", "method")
                    and (c.get("start_line") or 0) <= line <= (c.get("end_line") or 0)
                }
                out |= holders or {f"file:{importer}"}
    return out


def _value_scope(index: Any, walk: _TestWalk, by_path: dict[str, Any], path: str) -> set[str]:
    """Files that can name `path`'s functions: itself, its importers and theirs through a
    re-export (`__init__.py`, a barrel), and its folder where files share a namespace."""
    files = {path}
    if path.rpartition(".")[2] in _NAMESPACE_EXTS:  # no per-file import names the user
        files |= {p for p in by_path if p.rpartition("/")[0] == path.rpartition("/")[0]}
        defined = {
            str(c.get("node_id") or "").rpartition("::")[2].partition(".")[0]
            for c in by_path.get(path, ())
        }
        files |= _package_importers(walk, path, frozenset(defined - {""}))
        if path.endswith(".swift") and (target := re.match(r"(.*?Sources/[^/]+/)", path)):
            files |= {p for p in by_path if p.startswith(target[1])}  # one Swift module
    if path.endswith((".php", ".rb")):  # autoloaded: no line of the user names the file
        files |= {p for p in by_path if p.endswith(path[path.rfind(".") :])}
    queue = [path]
    while queue:
        for e in walk.reverse_edges.get(f"file:{queue.pop()}", []):
            if e.get("type") != "IMPORTS":
                continue
            src = str(e.get("src") or "")
            imp = str((index.store.node(src) or {}).get("path") or src.removeprefix("file:"))
            imp = imp.replace("\\", "/")
            if imp not in files:
                files.add(imp)
                if e.get("reexport") or imp.endswith("__init__.py"):
                    queue.append(imp)
    if path.endswith(".go"):  # a package's files share what one of them imports the value into
        folders = {f.rpartition("/")[0] for f in files}
        files |= {p for p in by_path if p.endswith(".go") and p.rpartition("/")[0] in folders}
    return files


def _package_importers(walk: _TestWalk, path: str, defined: frozenset[str]) -> set[str]:
    """Files importing `path`'s package or namespace, wherever they live: Kotlin
    `import util.logIt`, C# `using App.Util;`, Java `import com.x.util.*;`. Their
    import names a module node, so no IMPORTS edge reaches `path` itself. A symbol import
    counts only for a symbol `path` defines: `com.acme.BuildConfig` is no import of it."""
    if walk.packages is None:
        walk.packages = []
        for dst, edges in walk.reverse_edges.items():
            if dst.startswith("module:"):
                segs = [x.lower() for x in re.split(r"[.:/\\]+", dst[7:]) if x and x != "*"]
                srcs = {str(e.get("src") or "").removeprefix("file:") for e in edges}
                last = re.split(r"[.:/\\]+", dst[7:])[-1]
                walk.packages.append((segs, srcs, last))
    folder = path.lower().split("/")[:-1]

    def under(segs: list[str]) -> bool:
        n = len(segs)
        return n > 0 and any(folder[i : i + n] == segs for i in range(len(folder) - n + 1))

    out: set[str] = set()
    for segs, srcs, last in walk.packages:
        if under(segs) or (len(segs) > 1 and last in defined and under(segs[:-1])):
            out |= srcs
    return out


def _rust_crate_files(by_path: dict[str, Any], path: str) -> set[str]:
    """The `.rs` files of `path`'s crate (its `src/` tree)."""
    if not (path.endswith(".rs") and "src/" in path):
        return set()
    crate = path[: path.rfind("src/") + 4]
    return {p for p in by_path if p.startswith(crate) and p.endswith(".rs")}


def _rust_module(path: str) -> str:
    """The module name a Rust file is used by: `routes/users.rs` and `users/mod.rs` are
    `users`, a crate root is `crate`."""
    folder, _, stem = path.removesuffix(".rs").rpartition("/")
    if stem in ("lib", "main"):
        return "crate"
    return folder.rpartition("/")[2] if stem == "mod" else stem


def _lines_with(text: str, names: tuple[str, ...]) -> Iterator[str]:
    """The lines of `text` holding one of `names`. Splitting every text took most of the walk."""
    at = {n: text.find(n) for n in names if n}  # the next place of each name
    while found := [i for i in at.values() if i >= 0]:
        first = min(found)
        end = text.find("\n", first)
        end = len(text) if end < 0 else end
        for ln in text[text.rfind("\n", 0, first) + 1 : end].splitlines():
            if any(map(ln.__contains__, names)):
                yield ln
        at = {n: text.find(n, end) if 0 <= i < end else i for n, i in at.items()}


@lru_cache(maxsize=16384)
def _without_import_lists(text: str) -> str:
    return _IMPORT_LIST_RE.sub("", text)


def _value_hits(
    rx: re.Pattern[str],
    text: str,
    names: tuple[str, ...],
    path: str = "",
    bound: frozenset[str] | None = None,
) -> Iterator[tuple[str, str]]:
    """The code lines of `text` with a value use, and the use: not an import, a def, a
    comment or inside a string. Every match of `rx` holds one of `names`; in Python and
    JS/TS it starts at one of `bound`, the names the file imports, where these are known. A
    "." in `bound` lets in every `x.work`: the file passes the module itself on."""
    if not any(map(text.__contains__, names)):
        return
    mark = path[path.rfind(".") :] if path.endswith(".rs") else "//"
    dead = _NO_CODE_RES["#" if path.endswith((".py", ".rb")) else mark]
    for ln in _lines_with(_without_import_lists(text), names):
        if not rx.search(ln) or _IMPORT_LINE_RE.match(ln) or _COMMENT_LINE_RE.match(ln):
            continue
        start = 0
        if _DEF_LINE_RE.match(ln):
            # A one-line body counts: Kotlin `fun f() = xs.map(::g)`, Swift `{ return h(g) }`.
            if (body := _DEF_BODY_RE.search(ln)) is None:
                continue
            start = body.end() - 1  # its `{` or `=` stands before `work` in `= work`
        spans = [m.span() for m in dead.finditer(ln)]
        for m in rx.finditer(ln, start):
            at = m.start()
            if any(
                a < at < b and ln.count("{", a, at) <= ln.count("}", a, at) for a, b in spans
            ):  # but in `f"{map(work, xs)}"`
                continue
            first = _FIRST_NAME_RE.search(m[0]) if bound is not None else None
            if (
                bound is None
                or first is None
                or first[1] in bound
                or ("." in bound and "." in first[0])
            ):
                yield ln, m[0]


#: `foo` of the use `(foo.bar.work`.
_FIRST_NAME_RE = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?:\??\.[A-Za-z_$][\w$]*)*[^\w$]*\Z")


def _value_line(
    rx: re.Pattern[str],
    text: str,
    names: tuple[str, ...],
    path: str = "",
    bound: frozenset[str] | None = None,
) -> str | None:
    """The first line of `_value_hits`."""
    return next((ln for ln, _ in _value_hits(rx, text, names, path, bound)), None)


def _line_finder(
    rxs: list[re.Pattern[str]], names: tuple[str, ...], path: str, bound: frozenset[str] | None
) -> Callable[[str], str | None]:
    """`_value_line` of the first of `rxs` that finds one."""
    return lambda text: next(
        filter(None, (_value_line(r, text, names, path, bound) for r in rxs)), None
    )


def _parameters(text: str, name: str, path: str) -> str:
    """The parameter list of the function `name` that starts `text`, in Go with its receiver
    and results; of `const run = useMemo((x) => {`, that of the callback."""
    at = -1
    while name and (at := text.find(name, at + 1)) >= 0:
        before = text[text.rfind("\n", 0, at) + 1 : at]
        if re.search(r"[\w$.]\Z", before) or _NO_HEADER_RE.match(before):
            continue
        if bare := _BARE_ARROW_RE.match(text, at + len(name)):
            return bare[1]
        if begin := _TO_PARAMETERS_RE.match(text, at + len(name)):
            break
    else:
        return ""
    first = end = begin.end()
    depth = 0
    for i, ch in enumerate(text[end : end + 4000], end):
        depth += (ch == "(") - (ch == ")")
        if not depth and ch == ")":
            end = i + 1
            if not (path.endswith(".go") and text[end : end + 2] == " ("):
                break
    head = text[first:end]
    if callback := re.search(r"[(,]\s*(?:async\s+)?(?:\([^()]*\)|[\w$]+)\s*=>", head):
        head = head[: callback.end()]
    return before + head if path.endswith(".go") else head


#: `const run = x => apply(work, x)`, its parameter without parentheses.
_BARE_ARROW_RE = re.compile(
    r"[ \t]*(?::[^=\n]*)?(?:=(?!>)|:)[ \t]*(?:async[ \t]+)?([A-Za-z_$][\w$]*)[ \t]*=>"
)
_TO_PARAMETERS_RE = re.compile(r"(?![\w$])[^(){}\n]*(?=\()")
#: Before a function's name: a comment, a decorator, or code that calls it.
_NO_HEADER_RE = re.compile(r"[ \t]*(?:[#*@]|//|/\*)")


@lru_cache(maxsize=4096)
def _plain_re(name: str) -> re.Pattern[str]:
    """`name` alone: not `Foo.work`, `:work` or `"work"`, which no parameter or local hides."""
    return re.compile(rf"(?<![\w$.:\"']){re.escape(name)}(?![\w$])")


@lru_cache(maxsize=4096)
def _default_use_re(name: str) -> re.Pattern[str]:
    return re.compile(_DEFAULT_USE.format(re.escape(name)))


@lru_cache(maxsize=4096)
def _local_re(name: str, ext: str) -> re.Pattern[str]:
    """Where a function binds a local `name`, which hides the function of that name:
    `let price = n + 1`. An argument on its own line (`work=work,`, `work={x}`) binds none."""
    n = rf"(?<![\w$.]){re.escape(name)}(?![\w$])"
    ways = [
        rf"\b(?:let|var|val|const|auto)[ \t]+(?:mut[ \t]+)?{n}",
        rf"^[ \t]*{n}(?:[ \t]+=|=(?!\{{))(?!=)(?![^\n]*,[ \t]*$)(?![ \t]*(?:::)?{n})",
    ]
    if ext == ".py":
        ways += [
            rf"\bfor[ \t]+[\w, \t()*]{{0,80}}{n}[\w, \t()*]{{0,80}}\bin\b",
            rf"^[ \t]*(?:with|except)\b[^\n]*\bas[ \t]+\(?{n}",
            rf"^[ \t]*(?:\w+,[ \t]*)*{n}[\w, \t]*=(?!=)(?![^\n]*,[ \t]*$)(?![ \t]*{n})",
        ]
    elif ext == ".go":
        ways.append(rf"(?:^|[;{{(]|\b(?:if|for|switch|case)\b)[ \t]*(?:\w+,[ \t]*)*{n}[\w, \t]*:=")
    elif ext in (*_C_EXTS, ".java", ".cs"):  # `Fn* work;`, `for (String work : xs)`
        ways.append(
            r"(?:^|[(;{,])[ \t]*(?:(?:const|final|static|unsigned|struct|readonly)[ \t]+)*"
            r"(?!(?:return|else|throw|new|delete|goto|case|do|yield|await|sizeof|co_\w+)\b)"
            r"[A-Za-z_][\w.]*(?:::\w+)*(?:<[^;(){}=\n]*>)?(?:\[\])*\??(?:[ \t]*[*&]+[ \t]*|[ \t]+)"
            rf"{n}[ \t]*(?:=(?!=)|[;:,)\[]|\bin\b)"
        )
    return re.compile("|".join(ways), re.M)


def _function_value_line(
    node: Record,
    names: tuple[str, ...],
    rxs: list[re.Pattern[str]],
    text: str,
    holder: str | None,
    path: str,
    bound: frozenset[str] | None = None,
) -> str | None:
    """The line of a function's `text` that uses `node` as a value, "" for a default in its
    signature, None for no use. `names`: the node's and its aliases in the file. `holder`:
    the function's own name, None for a later window of a long one, which has no signature."""
    text = _without_docstring(text) if holder and path.endswith(".py") else text
    for x in names:
        if holder and (bound is None or x in bound) and _default_use_re(x).search(text):
            if _default_use_re(x).search(_parameters(text, holder, path)):
                return ""  # `def run(x, cb=helper)`, FastAPI `db = Depends(get_db)`
    name = str(node.get("name") or "")
    hidden: bool | None = None
    for rx in rxs:
        for ln, use in _value_hits(rx, text, names, path, bound):
            if not _plain_re(name).search(use):
                return ln
            if hidden is None:  # by a parameter or a local of that name
                head = _parameters(text, holder, path) if holder else ""
                local = _local_re(name, path[path.rfind(".") :])
                hidden = bool(_plain_re(name).search(head) or local.search(text))
            if not hidden:
                return ln
    return None


def _names_for(
    root: Any, path: str, name: str, scope: set[str]
) -> tuple[Callable[[str], tuple[str, ...]], bool]:
    """What a file calls the function `name` of `path`: its name, then its aliases there.
    And whether a file that never says `name` may have one."""
    if path.endswith(_C_EXTS):  # no import gives a name there
        return lambda f: (name,), False
    renamed: set[str] = set()  # `from app.foo import work as do_work` in a package's file
    if path.endswith(".py"):
        packages = (f for f in scope if f.endswith("/__init__.py"))
        renamed.update(*(_import_aliases(root, f, name) for f in packages))
    default = path.endswith(_JS_SOURCE_EXTS) and re.search(
        rf"{_JS_DEFAULT}{re.escape(name)}(?![\w$])", _source(root, path) or ""
    )

    def names(f: str) -> tuple[str, ...]:
        if f == path:
            return (name,)
        default_names = _default_names(root, path, f) if default else ()
        found = {*_import_aliases(root, f, name), *renamed, *default_names}
        return (name, *sorted(found - {name}))

    return names, bool(renamed or default)


def _class_value_users(
    index: Any, walk: _TestWalk, user: str, text: str, f: str, line: Callable[[str], str | None]
) -> set[str]:
    """What uses a value in the chunk `text` of class `user`: its method lines belong to the
    methods, its own statements (`serializer_class = UserSerializer`) to the class. `line`
    finds the line with the value."""
    own, decorators = _class_level_code(_body(walk.root, index.store.node(user) or {}) or text, f)
    out: set[str] = set()
    if (ln := line(own)) is not None:
        out = {user} | _field_readers(index, walk, user, own, ln)
    for decorator, method in decorators:  # `@cached(key=cache_key)` on a method
        if line(decorator) is not None:
            mid = f"{user}.{method}"
            out.add(mid if index.store.node(mid) else user)
    return out


def _value_users(
    index: Any, walk: _TestWalk, near: set[str], root: Any = None, seen: set[str] | None = None
) -> set[str]:
    """Symbols that use a reached function as a value (`xs.map(fmt)`, `map(fmt, xs)`,
    `Sum(Calculator.Gross)`): no CALLS edge records that, so the walk stops short.
    Looked for in the function's own file, its importers and its folder. Go has its own
    fallback (`_uncalled_go_functions`)."""
    by_path = walk.by_path
    out: set[str] = set()
    for nid in sorted(near):
        node = index.store.node(nid) or {}
        if node.get("kind") == "class":
            out |= _dependency_users(index, walk, by_path, nid, root)
            # A class value (`{"gzip": GzipDecoder}`) is built elsewhere: only its
            # constructor or class body runs there, not an edited `flush`.
            edited = [m for m in seen or near if m.startswith(nid + ".")]
            if edited and not any(_run_by_holder(walk, m) for m in edited):
                continue
        name = str(node.get("name") or "")
        path = str(node.get("path") or "").replace("\\", "/")
        out |= _alias_readers(index, walk, nid, root)
        # Go functions have no value-use regex, but a package-level `var x = f()` call.
        go_fn = path.endswith(".go") and node.get("kind") == "function" and len(name) >= 3
        if _value_ref_re(node, local=True) is None and not go_fn:
            continue
        scope, readers = walk.value_files(index, path)
        if declared := walk.declared_scope(path, name) - scope:
            scope, readers = scope | declared, sorted({*readers, *declared})
        bare: list[re.Pattern[str]] | None = None
        names_of, renamed = _names_for(root, path, name, scope)
        family: set[str] = {path}  # the files where `self.work` is this method
        through: tuple[str, ...] = ()
        if node.get("kind") == "method" and path.endswith(_INSTANCE_EXTS):
            through, files = walk.instances(nid.rpartition(".")[0], path, readers)
            family |= files
        for f in readers:
            if not renamed and not walk.mentions(f, name):
                continue
            names = names_of(f)  # every use regex holds one of these literally
            # `mod x;` is no import edge: the rest of the crate must name the module.
            module = None if f in scope else _rust_module(path)
            if path.endswith(".go") and node.get("kind") == "function":
                through = _go_package_names(root, path, f)
            rxs: list[re.Pattern[str]] = []
            if walk.may_hold(f, names):
                rx = _value_ref_re(node, local=f in family, module=module, through=through)
                bare = walk.bare_uses(node) if bare is None else bare
                rxs = [*([rx] if rx else []), *bare, *_named_uses(node, names[1:])]
            out |= _file_value_users(index, walk, node, f, names, rxs, root)
    return out


def _file_value_users(
    index: Any,
    walk: _TestWalk,
    node: Record,
    f: str,
    names: tuple[str, ...],
    rxs: list[re.Pattern[str]],
    root: Any,
) -> set[str]:
    """What in file `f` uses `node`, called one of `names` there, as `rxs` read it: none when
    the file only calls it."""
    out: set[str] = set()
    path = str(node.get("path") or "").replace("\\", "/")
    if not walk.main_words(f).isdisjoint(names):
        walk.started.add(f)
    # Module code using it: a small file has no chunk for that, and a module-level
    # call (`FLAGS = load_flags()`) leaves no edge.
    code = walk.module_code(root, f)
    at_module_level = any((x if rxs else f"{x}(") in code for x in names)
    if not rxs and not at_module_level:
        return out
    bound = _imported_names(root, f) if node.get("kind") == "function" else None
    if bound is not None and f == path:
        bound |= {names[0]}
    elif bound is not None and _holds_module(root, f, path):
        bound |= {"."}
    line = _line_finder(rxs, names, f, bound)
    for c in walk.by_path.get(f, ()) if rxs and walk.names_in(f, names) else ():
        user = c.get("node_id")
        if not user or user == node["id"] or (user in walk.visited and user[:5] != "file:"):
            continue
        if not any(x in str(c.get("text") or "") for x in names):
            continue
        # Without the chunk's `# calls: src/core/Button.tsx::...` header lines.
        text = _code_of(str(c.get("text") or ""))
        holder = index.store.node(user) or {}
        if holder.get("kind") == "class":
            out |= _class_value_users(index, walk, str(user), text, f, line)
            continue
        # A later window of a long function is all body: no signature in it.
        first = (c.get("start_line") or 0) <= (holder.get("start_line") or 0)
        called = str(holder.get("name") or "").rpartition(".")[2] if first else None
        ln = _function_value_line(node, names, rxs, text, called, f, bound)
        if ln is not None:
            out.add((ln and _decorated(index, root, f, ln)) or str(user))
            if f.endswith(".rs") and walk._is_class(str(user)):
                # `#[serde(default = "work")]` runs where the type is read.
                out |= walk.type_users(str(user), any_mention=True)
    if not at_module_level:
        return out
    code = _without_declarations(code, f, names)
    regexes = [*rxs, _call_re(names, in_c=f.endswith(_C_EXTS))]
    hits = (_value_line(r, code, names, f, bound) for r in regexes)
    if (ln := next(filter(None, hits), None)) is not None:
        out.add(f"file:{f}")
        walk.holder_lines[f].add(ln)
        kept = code
        if f == path and f.endswith(_JS_SOURCE_EXTS):
            kept = _without_own_export(code, names[0])
        held = kept == code or any(_value_line(r, kept, names, f, bound) for r in regexes)
        (walk.holds if held else walk.exports).add(f)
    return out


def _without_own_export(code: str, name: str) -> str:
    """`code` without the CommonJS statements exporting `name` under that name
    (`module.exports = {a, b: b}`, `exports.a = a`), what ESM writes as `export {a}`."""
    n = re.escape(name)
    code = re.sub(
        rf"\b(?:module\.)?exports\.{n}[ \t]*=[ \t]*{n}[ \t]*(?=;|$)", "", code, flags=re.M
    )
    return re.sub(
        r"\bmodule\.exports\s*=\s*\{[^{}]*\}",
        lambda m: re.sub(rf"(?<=[{{,])\s*(?:{n}\s*:\s*)?{n}(?=\s*[,}}])", "", m[0]),
        code,
    )


#: A class injected by FastAPI: `Depends(Pager)`, `p: Pager = Depends()`,
#: `Annotated[Pager, Depends()]`; `{0}` its name.
_CLASS_DEPENDS = (
    r"\b(?:Depends|Security)\([ \t]*(?:\w+\.)?{0}[ \t]*[,)]"
    r"|:[ \t]*(?:\w+\.)?{0}[ \t]*=[ \t]*(?:\w+\.)?Depends\([ \t]*\)"
    r"|Annotated\[[ \t]*(?:\w+\.)?{0}[ \t]*,[ \t]*(?:\w+\.)?Depends\("
)


#: The name a module-level line assigns: `CONFIG = load()`, `static CONFIG: LazyLock<C> =`,
#: `var defaultClient = newClient()`, `static final Config CFG = load();`.
_ASSIGNED_NAME_RE = re.compile(
    r"^\s*(?:(?:pub(?:\([^)]*\))?|static|const|let|var|export|final|private|public|readonly)\s+)*"
    r"(?:[\w.?\[\]]+(?:<[^=\n]*>)?[\[\]?]*\s+)?(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]*)?=(?!=)"
)


def _field_readers(index: Any, walk: _TestWalk, cls: str, code: str, line: str) -> set[str]:
    """The code reading the field of class `cls` whose statement holds `line`
    (`FMTS = Map.of(` ... `"lower", Fmt::lower,`): a static method's callers build nothing."""
    lines = code.splitlines()
    name = next(
        (
            m["name"]
            for ln in reversed(lines[: lines.index(line) + 1])
            if (m := _ASSIGNED_NAME_RE.match(ln))
        ),
        None,
    )
    return _attr_readers(index, walk, cls, name) if name else set()


def _family(walk: _TestWalk, cls: str) -> set[str]:
    """`cls`, its bases and its subclasses: whose `self.x` can be `cls`'s `x`."""
    out = {cls}
    for down in (False, True):
        queue = [cls]
        while queue:
            here = queue.pop()
            more = (
                [
                    str(e["src"])
                    for e in walk.reverse_edges.get(here, ())
                    if e.get("type") == "INHERITS"
                ]
                if down
                else walk.bases.get(here, [])
            )
            queue += [c for c in more if c not in out]
            out.update(more)
    return out


def _attr_readers(index: Any, walk: _TestWalk, cls: str, name: str) -> set[str]:
    """Code reading attribute `name` of class `cls`: any mention in its own methods and
    its family's, and, in Python, `x.name` on a receiver other than `self` anywhere
    (`app.permanent_session_lifetime`), which no edge records and no type is known for."""
    if name.startswith("__"):
        return set()
    if (cls, name) in walk.attr_readers:
        return walk.attr_readers[cls, name]
    family = _family(walk, cls)
    own = re.compile(rf"\b{re.escape(name)}\b")
    other = None
    if str((index.store.node(cls) or {}).get("path") or "").endswith(".py"):
        other = re.compile(
            rf"(?<![\w$])(?!(?:self|cls)\.)(?:[A-Za-z_]\w*|(?<=[)\]]))\."
            rf"{re.escape(name)}\b(?![ \t]*=(?!=))"
        )
    out: set[str] = walk.attr_readers.setdefault((cls, name), set())
    for c in index.chunks:
        user = str(c.get("node_id") or "")
        text = str(c.get("text") or "")
        if not user.startswith("sym:") or name not in text:
            continue
        if (index.store.node(user) or {}).get("kind") not in ("function", "method"):
            continue
        mine = user.rpartition(".")[0] in family
        if (mine and own.search(_code_of(text))) or (
            other and str(c.get("path") or "").endswith(".py") and other.search(_code_of(text))
        ):
            out.add(user)
    return out


def _body(root: Any, node: Record) -> str:
    """The source lines of a symbol, "" when the file cannot be read."""
    src = _source(root, str(node.get("path") or "").replace("\\", "/")) or ""
    start, end = node.get("start_line"), node.get("end_line")
    if not (isinstance(start, int) and isinstance(end, int)):
        return ""
    return "\n".join(src.split("\n")[start - 1 : end])


#: `a = b = value`, `a: T = value` or a bare annotated field `a: T`; `names` the targets.
_ATTR_TARGETS_RE = re.compile(
    r"^\s*(?P<names>(?:[A-Za-z_]\w*[ \t]*=(?!=)[ \t]*)+|[A-Za-z_]\w*(?=[ \t]*:))"
)


def _targets(line: str) -> list[str]:
    m = _ATTR_TARGETS_RE.match(line)
    return re.findall(r"[A-Za-z_]\w*", m["names"]) if m else []


def _alias_readers(index: Any, walk: _TestWalk, nid: str, root: Any) -> set[str]:
    """Readers of the names a Python class body binds to method `nid`: `tag = to_json`,
    `clear = pop = _fail`, `value = property(_get, _set)`."""
    cls, _, name = nid.rpartition(".")
    node = index.store.node(cls) or {}
    if node.get("kind") != "class" or not str(node.get("path") or "").endswith(".py"):
        return set()
    code, _ = _class_level_code(_body(root, node), str(node.get("path") or ""))
    if name not in code:
        return set()
    rx = re.compile(rf"(?<![\w.]){re.escape(name)}\b(?![ \t]*[=:(])")
    out: set[str] = set()
    target: list[str] = []
    for ln in code.splitlines():
        target = _targets(ln) or target
        if rx.search(ln):
            for attr in target:
                out |= _attr_readers(index, walk, cls, attr)
    return out


def _edited_attr_readers(
    index: Any, walk: _TestWalk, spans: Any, modified: set[str], root: Any
) -> set[str]:
    """Readers of the Python class attributes whose class-body lines changed
    (`mimetype = "application/json"`, read as `self.mimetype`)."""
    out: set[str] = set()
    for nid in sorted(modified):
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        start, end = node.get("start_line"), node.get("end_line")
        if node.get("kind") != "class" or not path.endswith(".py") or not isinstance(start, int):
            continue
        lines = (_source(root, path) or "").split("\n")
        members = [index.store.node(m) or {} for m in walk.symbols_by_path.get(path, ())]
        inside = {
            i
            for m in members
            if str(m.get("id", "")).startswith(nid + ".")
            for i in range(m.get("start_line") or 0, (m.get("end_line") or -1) + 1)
        }
        body = [ln for ln in lines[start : end or start] if ln[:1].isspace() and ln.strip()]
        level = min((len(ln) - len(ln.lstrip()) for ln in body), default=0)
        names: set[str] = set()
        for a, b in spans.get(path, ()):
            for i in range(max(a, start + 1), min(b, end or b, len(lines)) + 1):
                if i in inside:
                    continue
                # Back to the statement's first line: at the body's indent, no closer.
                for ln in reversed(lines[start:i]):
                    text = ln.lstrip()
                    if text and len(ln) - len(text) <= level and text[0] not in ")]}":
                        names.update(_targets(ln))
                        break
        for name in sorted(names):
            out |= _attr_readers(index, walk, nid, name)
    return out


def _run_by_holder(walk: _TestWalk, nid: str) -> bool:
    """A method whoever holds an instance may run with no call edge: a constructor, a
    protocol dunder (`__call__`), or one nothing is known to call."""
    name = nid.rpartition(".")[2]
    return (
        name in _CONSTRUCTORS
        or (name.startswith("__") and name.endswith("__"))
        or not walk._has_code_caller(nid)
    )


def _protocol_doubts(walk: _TestWalk, modified: set[str]) -> list[_Doubt]:
    """An edited Python dunder is run by syntax and builtins (`repr(x)`, `with x`), which
    leave no edge. So is a constructor of a class only a registry builds."""

    def from_registry(cls: str) -> bool:
        named = cls in walk.decorated or cls in walk.bases or walk._framework_class(cls)
        return named and not walk._has_code_caller(cls)

    hit = sorted(
        n
        for n in modified
        if walk._path_of(n).endswith(".py")
        and (name := n.rpartition(".")[2]).startswith("__")
        and name.endswith("__")
        and (name not in _CONSTRUCTORS | {"__call__"} or from_registry(n.rpartition(".")[0]))
    )
    if not hit:
        return []
    return [
        (
            f"edited protocol method(s) Python calls implicitly ({', '.join(map(_format_sym, hit[:5]))}), "
            "so tests running them through an operator or builtin may be missing",
            {walk._path_of(n) for n in hit},
        )
    ]


def _holder_readers(index: Any, walk: _TestWalk, files: set[str]) -> set[str]:
    """The functions of a holder file that read its module-level value (`def port():
    return CONFIG["port"]`): their callers, reached through a package `__init__` or a
    crate path, are no importer of the holder file."""
    out: set[str] = set()
    for f in files:
        names = {
            m["name"] for ln in walk.holder_lines.get(f, ()) if (m := _ASSIGNED_NAME_RE.match(ln))
        }
        if not names:
            continue
        rx = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(names))) + r")\b")
        for c in walk.by_path.get(f, ()):
            user = c.get("node_id")
            if (
                user
                and (index.store.node(user) or {}).get("kind") in ("function", "method")
                and rx.search(_CHUNK_HEADER_RE.sub("", str(c.get("text") or "")))
            ):
                out.add(str(user))
    return out


@lru_cache(maxsize=4096)
def _source(root: Any, path: str) -> str | None:
    """A file's text, read once per `find_affected_tests` run (which clears the cache)."""
    try:
        return safeio.read_text(Path(root or ".") / path)
    except TypeError:
        return None


@lru_cache(maxsize=16384)
def _import_aliases(root: Any, path: str, name: str) -> tuple[str, ...]:
    """The local names `path` imports `name` under: Python `normalize as norm`, Rust
    `use crate::util::normalize as norm;`, JS `{ formatUser as fmt }`."""
    return _alias_map(root, path).get(name, ())


@lru_cache(maxsize=4096)
def _alias_map(root: Any, path: str) -> dict[str, tuple[str, ...]]:
    """Every `name as alias` in `path`, by name: one pass per file, not one per name."""
    if root is None or (src := _source(root, path)) is None:
        return {}
    found: dict[str, set[str]] = defaultdict(set)
    for name, alias in re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)", src):
        found[name].add(alias)
    return {k: tuple(sorted(v)) for k, v in found.items()}


@lru_cache(maxsize=16384)
def _imports_module(root: Any, importer: str, path: str) -> bool:
    """`_TestWalk._imports_whole`, once per file pair: every symbol of an importer asks."""
    stem = re.escape(path.rpartition("/")[2].rpartition(".")[0])
    if (src := _source(root, importer)) is None:
        return True
    return bool(
        re.search(
            rf"^[ \t]*(?:from\s+[\w.]*\s+import\s+[^\n]*\b{stem}\b|import\s+[\w.]*\b{stem}\b"
            rf"|import\s+['\"][^'\"]*\b{stem}\b)|require\(\s*['\"][^'\"]*\b{stem}\b",
            src,
            re.M,
        )
    )


@lru_cache(maxsize=4096)
def _call_re(names: tuple[str, ...], in_c: bool = False) -> re.Pattern[str]:
    """A call of any of `names`, bare or through a module: `load_flags()`, `app.cfg.load()`;
    in C, through anything: `reg.add(1)`, `Reg::get().add(1)`, `conv<int>(1)`."""
    alt = "|".join(map(re.escape, names))
    if in_c:
        return re.compile(rf"(?<![\w$])(?:{alt})(?:{_C_TEMPLATE})?[ \t]*\(")
    return re.compile(rf"(?<![\w$.])(?:[A-Za-z_$][\w$]*\.)*(?:{alt})[ \t]*\(")


def _without_declarations(code: str, path: str, names: tuple[str, ...]) -> str:
    """Module `code` without what declares one of `names` and reads as a call: a Go
    interface, a C or C++ prototype. A literal argument makes it a call."""
    if path.endswith(".go"):  # `type Shape interface{ Area() float64 }`
        return re.sub(r"\binterface\s*\{[^{}]*\}", "interface{}", code)
    if not path.endswith(_C_EXTS):
        return code
    alt = "|".join(map(re.escape, names))
    rx = re.compile(rf"(?<![\w$])(?:{alt})(?=(?:{_C_TEMPLATE})?[ \t]*\((?![ \t]*[\d\"']))")
    if not rx.search(code):
        return code

    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m[0])

    plain = re.sub(r"(?m)^[ \t]*#[^\n]*", blank, _C_NO_CODE_RE.sub(blank, code))
    return rx.sub(lambda m: "" if _declared_at(plain, m.start()) else m[0], code)


def _declared_at(code: str, at: int) -> bool:
    """Whether the C or C++ statement holding the name at `at` declares it: before it stands
    only a type (`[[nodiscard]] static int work(int x);`), or nothing, not even an indent."""
    before = code[max(0, at - 400) : at]
    cut = max(map(before.rfind, ";{}")) + 1
    scope, head = before[:cut], before[cut:]
    if scope.endswith("{") and not re.search(
        r"\b(?:namespace|extern|class|struct|union)\b[^;{}()=]*\{\Z", scope
    ):
        return False  # `{base * work(n)}`
    head = re.sub(r"(?:\w+::)+\Z", "", head)
    depth = ""
    while depth != head:
        depth, head = head, re.sub(r"\([^()]*\)", "@", head)
    # `__attribute__((unused)) int`, `API(1) int`: no expression has a word after a `)`.
    head = re.sub(rf"\[\[[^\[\]]*\]\]|{_C_TEMPLATE}|@(?=\s+(?:\w|\Z))", " ", head)
    if not head.strip():
        return head.endswith("\n") or at == len(head)
    return bool(
        re.fullmatch(r"[\w\s:*&~]*", head)
        and re.search(r"[\w~]", head)
        and not re.match(r"\s*(?:return|else|throw|do|case|new|if|for|while|switch|co_\w+)\b", head)
    )


def _dependency_users(
    index: Any, walk: _TestWalk, by_path: dict[str, Any], nid: str, root: Any = None
) -> set[str]:
    """Functions that take a Python class as an injected dependency: FastAPI builds it, so
    no CALLS edge records the use. And modules that build it or alias it at module level
    (`client = Client()`, `PagerDep = Annotated[Pager, Depends()]`): no edge records that."""
    node = index.store.node(nid) or {}
    path = str(node.get("path") or "").replace("\\", "/")
    name = str(node.get("name") or "")
    if not path.endswith(".py") or len(name) < 3 or is_test_path(path):
        return set()
    rx = re.compile(_CLASS_DEPENDS.format(re.escape(name)))
    out: set[str] = set()
    call = _call_re((name,))
    for f in _value_scope(index, walk, by_path, path):
        for c in by_path.get(f, ()):
            user = c.get("node_id")
            text = str(c.get("text") or "")
            if user and user not in walk.visited and name in text and rx.search(text):
                out.add(str(user))
        code = _module_code(root, f)
        if (
            ln := _value_line(rx, code, (name,), f) or _value_line(call, code, (name,), f)
        ) is not None:
            out.add(f"file:{f}")
            walk.holder_lines[f].add(ln)
    return out


_BLOCK_COMMENT_RE = re.compile(r"(?m)^[ \t]*/\*[\s\S]*?\*/")
_TRIPLE_QUOTED_RE = re.compile(r"(\"{3}|'{3})[\s\S]*?\1")
_METHOD_NAME_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*(?:<[^()]*>\s*)?\(")


def _brace_method(stripped: str) -> str | None:
    """The name a brace-language member line declares as a method (`public static
    List<String> process(`, `public int Foo() {`), or None for a field: one with `=` outside
    brackets (`private fmts: Record<string, (s: string) => string> = {`) or a statement."""
    if stripped.endswith(";") or "(" not in stripped:
        return None
    depth = 0
    for i, ch in enumerate(stripped):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>" and depth:
            depth -= 1
        elif ch == "=" and not depth and stripped[i + 1 : i + 2] not in ("=", ">"):
            if stripped[i - 1 : i] not in ("=", "!", "<", ">"):
                return None
    m = _METHOD_NAME_RE.search(stripped)
    return m[1] if m else None


@lru_cache(maxsize=8192)
def _class_level_code(text: str, path: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """The statements of a class chunk outside its methods (`fmts = {"lower": lower}`,
    `private static final Map<...> FMTS = Map.of("lower", Fmt::lower);`), and each member
    decorator line with the method it decorates (`@cached(key=cache_key)`, `fetch`).
    Empty for a window that does not start at the class's first line."""
    python = path.endswith(".py")
    lines = [ln for ln in _TRIPLE_QUOTED_RE.sub('""', text).splitlines() if ln.strip()]
    while lines and lines[0].lstrip().startswith(("@", "[", "#", "//")):
        lines.pop(0)  # decorators, attributes
    if not lines or not _TYPE_LINE_RE.match(lines[0]):  # a later window starts at a `def`
        return "", ()
    base = len(lines[0]) - len(lines[0].lstrip())
    body = [(len(ln) - len(ln.lstrip()), ln) for ln in lines[1:]]
    level = min((i for i, _ in body if i > base), default=-1)
    out: list[str] = []
    decorators: list[tuple[str, str]] = []
    pending: list[str] = []  # decorator lines waiting for their method
    inside = level < 0  # in a method's body; a class with no indented body has no statements
    for indent, ln in body:
        stripped = ln.strip()
        if indent > level or (indent == level and stripped[0] in ")]}{"):
            if pending:
                pending.append(ln)  # a decorator's arguments: `retry=retry_if(is_transient),`
            elif not inside and indent > level:
                out.append(ln)  # a statement's continuation: `"lower": lower,`
            continue
        if indent < level:
            continue
        if stripped.startswith("@"):
            pending.append(ln)
            continue
        d = _DEF_LINE_RE.match(ln)
        method = d["name"] if d else None if python else _brace_method(stripped)
        decorators += [(p, method) for p in pending if method]
        pending = []
        inside = method is not None
        if not inside:
            out.append(ln)
    return "\n".join(out), tuple(decorators)


@lru_cache(maxsize=65536)
def _code_of(chunk_text: str) -> str:
    """A chunk's code, without its `# calls: src/core/Button.tsx::...` header lines."""
    return _CHUNK_HEADER_RE.sub("", chunk_text)


def _without_docstring(code: str) -> str:
    """A Python function's `code` without the docstring it starts with, whose words are no code."""
    m = _TRIPLE_QUOTED_RE.search(code)
    return (
        code
        if m is None or code.count("\n", 0, m.start()) > 8
        else code[: m.start()] + code[m.end() :]
    )


@lru_cache(maxsize=4096)
def _module_code(root: Any, path: str, functions: tuple[tuple[int, int, str], ...] = ()) -> str:
    """The module-level statements of `path`: every line outside a `def`, `class` or
    decorator, nested ones included (`if WIN:` then `def getchar():`), or a type's body
    (`public class Util {`, Kotlin `object Util {`). `functions` are the (start, end, name) of
    indexed functions and classes: `export const f = (x) => ...` defines one, its lines are no
    module code, not even those of a string that starts at the margin."""
    if root is None or (text := _source(root, path)) is None:
        return ""
    # A docstring's examples run nowhere; its newlines stay so line numbers hold.
    src = _TRIPLE_QUOTED_RE.sub(lambda m: '""' + "\n" * m[0].count("\n"), text).splitlines()
    for start, end, name in functions:
        declares = (
            r"\s*(?:export\s+default\b|(?:export\s+)?(?:(?:async\s+)?function\b|(?:abstract\s+)?class\b"
            rf"|(?:const|let|var)\s+{re.escape(name)}(?![\w$])))"
        )
        if 0 < start <= len(src) and re.match(declares, src[start - 1]):
            src[start - 1 : end] = [""] * len(src[start - 1 : end])
    out: list[str] = []
    inside: int | None = None  # the indent of the definition being skipped
    for ln in src:
        body = ln.lstrip()
        if not body:
            continue
        indent = len(ln) - len(body)
        if inside is not None and (indent > inside or body.startswith((")", "]", "}", "{"))):
            continue
        defines = _DEF_LINE_RE.match(ln) or _TYPE_LINE_RE.match(ln) or body.startswith("@")
        inside = indent if defines else None
        if inside is None:
            out.append(ln)
    return "\n".join(out)


def _decorated(index: Any, root: Any, path: str, line: str) -> str | None:
    """The function a decorator line belongs to (`@click.option(..., callback=f)` above
    `def main`): read from the source, the line is a decorator's or inside one, and the
    lines after it run, with no blank line, through decorators to that `def`. None for
    module code (`HANDLERS = {"up": f}`, `opt = click.Option(callback=f)`), where the
    file itself holds the value."""
    if not line[:1].isspace() and not line.startswith("@"):
        return None
    try:
        src = (Path(root) / path).read_text("utf8", "replace").splitlines()
    except (OSError, TypeError):
        return None
    if line not in src:
        return None
    for ln in src[src.index(line) + 1 :]:
        if m := _DEF_LINE_RE.match(ln):
            want = f"{path}::{m['name']}"
            return next(
                (str(n["id"]) for n in index.nodes.values() if str(n.get("id", "")).endswith(want)),
                None,
            )
        if not ln.strip() or not (ln[0].isspace() or ln.startswith(("@", ")"))):
            return None
    return None


_RUST_TEST_HELPER_RE = re.compile(r"^(?P<tests>(?:.*/)?tests)/(?P<rest>\w+/(?:.*/)?\w+\.rs)$")


_RUST_AUTOMOD_RE = re.compile(r"\bautomod::dir!\s*\(\s*\"([^\"]+)\"")
_RUST_INCLUDE_RE = re.compile(r"(?:\binclude!\s*\(|#\[path\s*=)\s*\"([^\"]+\.rs)\"")


def _rust_included_tests(index: Any, walk: _TestWalk, spans: Any, root: Any) -> list[str]:
    """A changed `.rs` file under `tests/<dir>/` that cargo does not run itself: select the
    targets that pull it in by macro (`automod::dir!`, `include!`, `#[path]`); with none,
    and no `mod` naming it, say the selection is incomplete."""
    deleted: set[str] = getattr(spans, "deleted", set())
    changed = {
        p: m
        for p in (k.replace("\\", "/") for k in spans)
        if p not in deleted and (m := _RUST_TEST_HELPER_RE.match(p)) and not _runner_collects(p)
    }
    if not changed or root is None:  # no known checkout: the cwd is not it
        return []
    rs = {str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}
    rs = {p for p in rs if p.endswith(".rs")}
    lost = []
    for path, m in sorted(changed.items()):
        tests = m["tests"]
        targets = {
            p
            for p in rs
            if p != path
            and p.startswith(f"{tests}/")
            and (p.rpartition("/")[0] == tests or _runner_collects(p))
        }
        included = {t for t in targets if _rust_includes(root, t, path, tests)}
        walk.tests.update(included)
        if not included and not _rust_declared(root, path, rs, targets):
            lost.append(path)
    if not lost:
        return []
    return [
        f"{len(lost)} changed Rust file(s) under tests/ that no `mod` or include reaches "
        f"({', '.join(lost[:5])}), so the test target that compiles them is unknown"
    ]


def _rust_includes(root: Any, target: str, path: str, tests: str) -> bool:
    """Whether `target` compiles `path` in through a macro or `#[path]`."""
    src = _source(root, target) or ""
    crate = tests.removesuffix("tests")  # "" or "member/"
    folder = path.rpartition("/")[0]
    return any(
        posixpath.normpath(crate + d) == folder for d in _RUST_AUTOMOD_RE.findall(src)
    ) or any(
        posixpath.normpath(posixpath.join(target.rpartition("/")[0], f)) == path
        for f in _RUST_INCLUDE_RE.findall(src)
    )


def _rust_declared(root: Any, path: str, rs: set[str], targets: set[str]) -> bool:
    """Whether a file that could own `path` as a module says `mod <name>;`."""
    folder, _, base = path.rpartition("/")
    name = base.removesuffix(".rs")
    if name == "mod":
        folder, _, name = folder.rpartition("/")
    owners = {f"{folder}/mod.rs", f"{folder}/main.rs", f"{folder}.rs"} & rs
    if folder.rpartition("/")[2] == "tests":
        owners |= targets  # `mod common;` in any target
    decl = re.compile(rf"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+{re.escape(name)}\s*;")
    return any(decl.search(_source(root, o) or "") for o in owners - {path})


def _rust_mod_users(index: Any, walk: _TestWalk) -> set[str]:
    """Rust test targets that load a reached helper module with `mod x;`, a declaration
    no edge records: `tests/area.rs` with `mod common;` for `tests/common/mod.rs`, and
    `tests/integration/main.rs` with `mod helpers;` for `tests/integration/helpers/mod.rs`."""
    want: dict[str, set[str]] = defaultdict(set)  # folder -> module names declared there
    for nid in walk.visited:
        path = str((index.store.node(nid) or {}).get("path") or "").replace("\\", "/")
        if m := _RUST_TEST_HELPER_RE.match(path):
            folder, parts = m["tests"], m["rest"].removesuffix(".rs").split("/")
            for part in parts:
                if part != "mod":
                    want[folder].add(part)
                folder = f"{folder}/{part}"
    out: set[str] = set()
    if not want:
        return out
    for c in index.chunks:
        path = str(c.get("path") or "").replace("\\", "/")
        folder, _, base = path.rpartition("/")
        mods = want.get(folder)
        # A target is a file directly in `tests/` or a `tests/<target>/main.rs`.
        target = folder.endswith("tests") or base == "main.rs"
        if (
            mods
            and target
            and base.endswith(".rs")
            and any(
                re.search(rf"^\s*(?:pub\s+)?mod\s+{m}\s*;", str(c.get("text") or ""), re.M)
                for m in mods
            )
        ):
            out.add(path)
    return out


def _go_tests_naming(index: Any, funcs: list[str]) -> set[str]:
    """Same-package `_test.go` files naming one of `funcs`: `getCommand(NoArgs, false)`
    passes the function as a value, which leaves no edge."""
    want: dict[str, re.Pattern[str]] = {}
    for nid in funcs:
        node = index.store.node(nid) or {}
        folder = str(node.get("path") or "").replace("\\", "/").rpartition("/")[0]
        want[folder] = re.compile(
            "|".join(
                [p.pattern for p in (want.get(folder),) if p]
                + [rf"\b{re.escape(str(node.get('name') or ''))}\b"]
            )
        )
    out = set()
    for c in index.chunks:
        path = str(c.get("path") or "").replace("\\", "/")
        rx = want.get(path.rpartition("/")[0])
        if rx and path.endswith("_test.go") and rx.search(c.get("text") or ""):
            out.add(path)
    return out


def _go_interface_builders(index: Any, walk: _TestWalk, root: Any) -> set[str]:
    """Functions that build a type whose reached method a standard-library interface names
    (`fs.FileSystem{..}` for its `Open`): that value is called where no edge records it."""
    types: set[tuple[str, str]] = set()  # (package folder, type)
    for nid in walk.visited:
        node = index.store.node(nid) or {}
        path = str(node.get("path") or "").replace("\\", "/")
        owner = str(node.get("qualname") or "").rpartition(".")[0]
        if (
            owner
            and path.endswith(".go")
            and str(node.get("name") or "") in _GO_STDLIB_METHODS
            and _go_stdlib_shape(node)
        ):
            types.add((path.rpartition("/")[0], owner))
    out: set[str] = set()
    for folder, owner in types:
        name, package = re.escape(owner), re.escape(folder.rpartition("/")[2])
        # `T{`, `&T{`, `new(T)`, `T(x)`; from another package, through its name.
        near = re.compile(rf"(?<![\w.\]])(?:{name}[ \t]*\{{|new\({name}\)|{name}\()")
        far = (
            re.compile(rf"\.{name}[ \t]*[{{()]")
            if not package
            else re.compile(rf"\b{package}\.{name}(?:[ \t]*[{{(]|\))")
        )
        for path, chunks in walk.by_path.items():
            if not path.endswith(".go"):
                continue
            rx = near if path.rpartition("/")[0] == folder else far
            src = _source(root, path) or ""
            lines = [src.count("\n", 0, m.start()) + 1 for m in rx.finditer(src)]
            for c in chunks:
                if c.get("kind") in ("function", "method") and any(
                    (c.get("start_line") or 0) <= n <= (c.get("end_line") or 0) for n in lines
                ):
                    out.add(str(c.get("node_id")))
    return out


_RSPEC_REQUIRE_RE = re.compile(r"(?:^|\s)(?:-r|--require)[ \t=]+(\S+)")


def _seed_removed_defs(
    index: Any,
    walk: _TestWalk,
    removed: dict[str, set[str]],
    removed_at: dict[str, set[tuple[str, int]]],
    seeds: set[str],
    root: Any = None,
) -> list[str]:
    """Seed the definitions a diff deleted; return the names the index no longer holds.

    An index of the old tree still has them: they seed the walk. One of the new tree lost
    them with their edges, so the test files naming one are selected by their text.
    """
    gone: dict[str, str] = {}
    for path, names in removed.items():
        rel = path.replace("\\", "/")
        syms = [
            n
            for n in index.nodes.values()
            if n.get("type") == "symbol"
            and str(n.get("path") or "").replace("\\", "/") == rel
            and n.get("name") in names
        ]
        no_line: set[tuple[str, int | None]] = {(n, None) for n in names}
        where: set[tuple[str, int | None]] = set(removed_at.get(path, ())) or no_line
        for name, line in where:
            # The old line tells `Request.summary` from `Response.summary` in an old-tree
            # index (a decorator may start the symbol a few lines above its `def`).
            hit = [
                str(n["id"])
                for n in syms
                if n.get("name") == name
                and (
                    line is None
                    or (
                        isinstance(n.get("start_line"), int) and line - 5 <= n["start_line"] <= line
                    )
                )
            ]
            seeds.update(hit)
            # A namesake the working tree still defines at that line is the new tree's
            # (`B.summary` moved up into the deleted lines): the deletion is still unseen.
            if not hit or (line is not None and _defined_now(root, rel, name, syms, hit)):
                gone[f"{rel}::{name}"] = name
    if gone:
        rx = re.compile(r"\b(?:" + "|".join(map(re.escape, set(gone.values()))) + r")\b")
        for c in index.chunks:
            path = str(c.get("path") or "").replace("\\", "/")
            if walk._test_like(path) and rx.search(c.get("text") or ""):
                walk.record_test_path(path)
    return sorted(gone)


def _defined_now(root: Any, rel: str, name: str, syms: list[Record], hit: list[str]) -> bool:
    """Whether the working tree's `rel` defines `name` at a line where `hit` starts."""
    text = _source(root, rel) if root else None
    if text is None:
        return False
    lines = text.split("\n")
    rx = re.compile(rf"\b{re.escape(name)}\b")
    for n in syms:
        start = n.get("start_line")
        if str(n["id"]) in hit and isinstance(start, int):
            if any(rx.search(ln) for ln in lines[max(0, start - 1) : start + 5]):
                return True
    return False


def _rspec_requires(root: Any) -> set[str]:
    """`spec/<name>.rb` for each `--require <name>` in the repo's `.rspec`."""
    text = (safeio.read_text(Path(root) / ".rspec") or "") if root else ""
    return {f"spec/{name.removesuffix('.rb')}.rb" for name in _RSPEC_REQUIRE_RE.findall(text)}


def _rspec_files(index: Any) -> list[str]:
    """Every `spec/**/*_spec.rb` in the index: what `rspec` runs by default."""
    return [
        p
        for p in (str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values())
        if p.startswith("spec/") and p.endswith("_spec.rb")
    ]


_JS_SOURCE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


#: A bundler or test-runner alias (`@/x`, `~/x`, `#x`, Jest's `@lib/x`): its tail after the prefix.
_JS_ALIAS_RE = re.compile(r"^(?:[@~]/|~|#|(@[\w.-]+)/)(.+)$")


def _alias_imports(index: Any, walk: _TestWalk, spans: Any, root: Any) -> list[str]:
    """Select the tests importing a reached JS/TS file through an alias the resolver never
    bound (Vite `resolve.alias`, Jest `moduleNameMapper`), matched by path suffix; the
    match is a guess, so say so."""
    reached = {p.replace("\\", "/") for p in spans} | {walk._path_of(n) for n in walk.visited}
    stems = {
        p.rsplit(".", 1)[0].removesuffix("/index") for p in reached if p.endswith(_JS_SOURCE_EXTS)
    }
    if not stems:
        return []
    declared = _source(root, "package.json") or ""
    hits: dict[str, set[str]] = defaultdict(set)
    for e in index.edges:
        target = str(e.get("target") or "")
        if e.get("type") != "IMPORTS" or e.get("internal") is not False:
            continue
        m = _JS_ALIAS_RE.match(target)
        src = str(e.get("src", "")).removeprefix("file:")
        if not m or not src.endswith(_JS_SOURCE_EXTS):
            continue
        if m[1] and f'"{m[1]}/' in declared:
            continue  # a real scoped package, `@acme/core`
        tail = m[2].rsplit(".", 1)[0] if m[2].endswith(_JS_SOURCE_EXTS) else m[2]
        own = _package_root(root, src)
        if any(
            (s == tail or s.endswith(f"/{tail}")) and _package_root(root, s) == own for s in stems
        ):
            hits[target].add(src)
    for t in {f for srcs in hits.values() for f in srcs if walk._test_like(f)}:
        walk.record_test_path(t)
    if not hits:
        return []
    return [
        f"{len(hits)} import(s) through an alias the index did not resolve "
        f"({', '.join(sorted(hits)[:5])}) were matched to edited files by path suffix"
    ]


def _package_root(root: Any, path: str) -> str:
    """The folder of the nearest `package.json` above `path`: a monorepo package, whose
    aliases (`~/utils`) name its own files, not another package's."""
    parts = path.split("/")[:-1]
    while parts:
        if (Path(root or ".") / "/".join(parts) / "package.json").is_file():
            return "/".join(parts)
        parts.pop()
    return ""


def _in_source_tests(index: Any, walk: _TestWalk, spans: Any) -> set[str]:
    """Reached JS/TS files carrying Vitest in-source tests (`if (import.meta.vitest)`)."""
    reached = {p.replace("\\", "/") for p in spans}
    reached |= {walk._path_of(n) for n in walk.visited | walk.impacted}
    reached = {p for p in reached if p.endswith(_JS_SOURCE_EXTS)}
    if not reached:
        return set()
    # Like a test file, an in-source test runs whatever it imports (`xs.reduce(add, 0)`).
    reached |= {
        str(e.get("src", "")).removeprefix("file:")
        for p in list(reached)
        for e in walk.reverse_edges.get(f"file:{p}", ())
        if e.get("type") == "IMPORTS"
    }
    return {
        str(c.get("path") or "").replace("\\", "/")
        for c in index.chunks
        if str(c.get("path") or "").replace("\\", "/") in reached
        and "import.meta.vitest" in (c.get("text") or "")
    }


_GRADLE_TEST_SET_RE = re.compile(r"/src/[a-z]\w*Test/")
_C_FAMILY_EXTS = frozenset({"c", "cc", "cpp", "cxx", "m", "mm"})
_C_TEST_STEM_RE = re.compile(r"\w*(?:_(?:unit)?tests?|_spec|Tests?)")


_JS_TEST_NAME_RE = re.compile(r"(?:^|/)(?:test|spec|test-[^/]*|[^/]*[-_]test)\.[cm]?[jt]sx?$")
_JS_TEST_TEXT_RE = re.compile(
    r"(?:\bfrom|\brequire\(|\bimport)\s*['\"](?:(?:node:)?(?:test|assert)(?:/strict)?|ava|tap|tape|uvu"
    r"|vitest|@jest/globals|bun:test)['\"]|(?<![\w$.])(?:describe|it|test)\("
)


def _runner_collects(path: str) -> bool:
    """A test file by its runner's default: Surefire/Failsafe names for Java under `src/test/`,
    Jasmine's `**/*[sS]pec.?(m)js` under `spec/`, cargo's `tests/<dir>/main.rs`, and
    content-collected languages anywhere under a test folder or test project."""
    parent, _, base = path.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    folders = parent.lower().split("/") if parent else []
    if dot and ext == "java" and "src/test/" in f"{parent}/":
        return _JVM_TEST_CLASS_RE.fullmatch(stem) is not None
    # Gradle/KMP test source sets: `src/integrationTest/`, `src/commonTest/`, `src/jvmTest/`.
    gradle_set = _GRADLE_TEST_SET_RE.search(f"/{parent}/") is not None
    if dot and ext in ("java", "kt", "kts", "groovy", "scala") and gradle_set:
        return True
    if dot and ext in _CONTENT_COLLECTED_EXTS:
        if "src/test/" in f"{parent}/" or is_test_path(path):
            return True
        if ext in _C_FAMILY_EXTS and _C_TEST_STEM_RE.fullmatch(stem):
            return True  # gtest's colocated `util/coding_test.cc` (LevelDB, Abseil)
        # .NET test projects: `Calc.Tests/`, `Calc.UnitTests/`, `CalcTests/`, `UnitTest/`.
        # Not a bare `test` suffix: that claims `Latest/` and `Contest/`.
        suffixes = ("tests", ".test", "unittest", "integrationtest")
        return ext == "cs" and any(f.endswith(suffixes) for f in folders)
    if base == "main.rs" and len(folders) >= 2 and folders[-2] == "tests":
        return True  # cargo `tests/integ/main.rs`
    lower = base.lower()
    return "spec" in folders and lower.endswith(("spec.js", "spec.mjs", "spec.cjs", "spec.ts"))


_JUNIT_RE = re.compile(r"@(?:[\w.]+\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory)\b")


#: A JVM source set other than `main`: `src/test/`, or a custom `src/e2e/`.
_JVM_TEST_SET_RE = re.compile(r"(?:^|/)src/(?!main/)[^/]+/")


def _annotated_java_test(root: Any, path: str) -> bool:
    return (
        path.endswith((".java", ".kt", ".groovy", ".scala"))
        and _JVM_TEST_SET_RE.search(path) is not None
        and _JUNIT_RE.search(_source(root, path) or "") is not None
    )


def _gradle_only(root: Any, path: str) -> bool:
    """Whether the nearest build file above `path` is Gradle's, with no `pom.xml` beside it."""
    base = Path(root or ".")
    parts = path.split("/")[:-1]
    while True:
        folder = base.joinpath(*parts)
        if (folder / "pom.xml").is_file():
            return False
        if (folder / "build.gradle").is_file() or (folder / "build.gradle.kts").is_file():
            return True
        if not parts:
            return False
        parts.pop()


def _ava_collects(path: str) -> bool:
    """AVA's and Mocha's default: every script under `test/`, `tests/` or `__tests__/`,
    except `_`-prefixed files and folders and `helpers`/`fixtures` folders (ky: `test/main.ts`)."""
    parts = path.lower().split("/")
    if not parts[-1].endswith(_JS_TEST_EXTS) or parts[-1].endswith(".d.ts"):
        return False
    for i, p in enumerate(parts[:-1]):
        if p in ("test", "tests", "__tests__"):
            rest = parts[i + 1 :]
            return not any(
                (q.startswith("_") and q != "__tests__") or q in ("helpers", "fixtures")
                for q in rest
            )
    return False


_RUBY_HELPERS = ("test_helper.rb", "spec_helper.rb", "rails_helper.rb")
#: A note on a step the walk could not follow, and the files that step is in: it is told only
#: where a test left out may load one of them (`Loaders`).
_Doubt = tuple[str, set[str]]


class _TestWalk:
    """The reverse walk from modified symbols to the callers and tests that reach them."""

    def __init__(self, index: Any, min_confidence: float, follow_shadowed_builtins: bool) -> None:
        from .edgemeta import is_test_path

        self.index = index
        self.is_test_path = is_test_path
        self.min_confidence = min_confidence
        self.follow_shadowed_builtins = follow_shadowed_builtins
        self.reverse_edges: dict[str, list[Record]] = defaultdict(list)
        # A call with more candidates than `max_call_candidates` keeps edges to
        # only some; one of the same method name it dropped is reached through it.
        self.capped_by_name: dict[str, list[Record]] = defaultdict(list)
        # A name's capped calls are crossed once: their callers do not depend on
        # which same-named node reached them.
        self.capped_names_done: set[str] = set()
        # Each edge is weighed once, whichever way it was reached, so the
        # pruned and skipped counts count edges, not visits.
        self.edges_seen: set[int] = set()
        # A subclass's bases: `self.m()` in a base method resolves to the base's `m`,
        # so an override is reached only through the callers of what it overrides.
        self.bases: dict[str, list[str]] = defaultdict(list)
        self.fixtures: set[str] = set()
        self.decorated: set[str] = set()  # symbols under a registering decorator
        self.root: Any = index.repo_root  # the checkout `find_affected_tests` reads
        # Module-level lines holding a reached function's result (`CONFIG = load()`), by file.
        self.holder_lines: dict[str, set[str]] = defaultdict(set)
        self._main_words: dict[str, frozenset[str]] = {}
        self._file_words: dict[str, frozenset[str]] = {}
        self._held_words: dict[str, frozenset[str]] = {}
        self.started: set[str] = (
            set()
        )  # Python files that, run as a program, use a reached function
        self._instances: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {}
        self.packages: list[tuple[list[str], set[str], str]] | None = None  # `_package_importers`
        # Files `_value_users` found holding a value, or only exporting it (CommonJS).
        self.holds: set[str] = set()
        self.exports: set[str] = set()
        # Reached handlers a framework calls (`@bp.route`, a Django view class), not code.
        self.registered: set[str] = set()
        for e in index.edges:
            self.reverse_edges[e["dst"]].append(e)
            if e.get("type") == "INHERITS":
                self.bases[e["src"]].append(e["dst"])
            elif (
                e.get("call_kind") == "decorator"
                and re.split(r"[.:]", e.get("dst", ""))[-1] == "fixture"
            ):
                self.fixtures.add(e["src"])  # `@pytest.fixture`, with or without --framework-edges
            if e.get("call_kind") == "decorator" and _REGISTERING_RE.fullmatch(
                re.split(r"[.:]", str(e.get("dst", "")))[-1]
            ):
                self.decorated.add(e["src"])
            if e.get("capped_candidates") and e.get("type") == "CALLS":
                self.capped_by_name[self._name(e.get("dst", ""))].append(e)
        self.tests: set[str] = set()
        # Files a runner config's own patterns name as tests, set by `find_affected_tests`.
        self.custom_tests: set[str] = set()
        # Java tests under `src/test` that Surefire's default names leave out.
        self.surefire_skipped: set[str] = set()
        # Files that define a function or class: one that defines none (a barrel, a config
        # module, Express wiring) can only pass on what it imports, so importers walk through it.
        self.has_symbols = {
            str(n.get("path") or "").replace("\\", "/")
            for n in index.nodes.values()
            if n.get("kind") in ("function", "method", "class")
        }
        # Helpers `.rspec` loads into every spec (`spec/spec_helper.rb`), set by `find_affected_tests`.
        self.rspec_requires: set[str] = set()
        # (kind, name) of each file's functions and classes, for `python_functions`.
        self.py_defs: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for n in index.nodes.values():
            if n.get("kind") in ("function", "method", "class"):
                path = str(n.get("path") or "").replace("\\", "/")
                self.py_defs[path].append((str(n["kind"]), str(n.get("name", ""))))
        # Files that define a `test_*` function or `Test*` class: what pytest collects
        # from a file `python_files` matches (paramiko: `python_files = *`).
        self.defines_tests = {
            str(n.get("path") or "").replace("\\", "/")
            for n in index.nodes.values()
            if (
                n.get("kind") in ("function", "method")
                and str(n.get("name", "")).startswith("test")
            )
            or (n.get("kind") == "class" and str(n.get("name", "")).startswith("Test"))
        }
        self.pytest_relaxed = False  # set by `find_affected_tests`
        # For `Loaders`: the files a runner's configuration loads for every test, the documents
        # it runs as doc tests.
        self.config_loaded: dict[str, set[str] | None] = {}
        self.docs: set[str] = set()
        self.has_public_defs = {
            str(n.get("path") or "").replace("\\", "/")
            for n in index.nodes.values()
            if n.get("kind") in ("function", "class")
            and not str(n.get("name", "_")).startswith("_")
        }
        self._test_paths: dict[str, bool] = {}
        self._load_built: dict[str, bool] = {}
        self._type_users: dict[tuple[str, bool], set[str]] = {}
        # Classes whose constructor or destructor was reached: declaring one runs it.
        self.built: set[str] = set()
        self._symbol_spans: dict[str, list[tuple[int, int, str]]] = {}
        self._mixed: dict[str, list[str]] = {}
        self._included_by: dict[str, set[str]] = {}
        self._includers_of: dict[str, set[str]] = {}
        self._value_files: dict[str, tuple[set[str], list[str]]] = {}
        # (class, attribute) -> readers, and file -> its chunks.
        self.attr_readers: dict[tuple[str, str], set[str]] = {}
        self.by_path: dict[str, list[Record]] = defaultdict(list)
        for c in index.chunks:
            self.by_path[str(c.get("path") or "").replace("\\", "/")].append(c)
        self._file_texts: dict[str, str] = {}  # `names_in`
        self._module_codes: dict[str, str] = {}  # `module_code`
        self.go_named: dict[str, tuple[set[str], set[str]]] = {}  # `_go_named`, by folder
        # Kept out of `tests`: pytest collects nothing from a conftest, but
        # reaching one means fixture consumers may be invisible (#513).
        self.conftests: set[str] = set()
        # `visited` is the blast radius; `expanded` is whether a node's own
        # callers were queued. They must differ: a node visited but never
        # expanded (a helper under `tests/`) made the real tests unreachable.
        self.visited: set[str] = set()
        self.expanded: set[str] = set()
        self.impacted: set[str] = set()
        self.next_frontier: list[str] = []
        self.pruned_low_confidence = 0
        self.shadowed_builtin_skipped = 0
        self.pruned_from: list[str] = []  # the callers those two declined
        self.skipped_from: list[str] = []
        self.members: dict[str, list[str]] = defaultdict(list)  # class -> its methods
        for n in index.nodes.values():
            if n.get("kind") == "method":
                self.members[str(n["id"]).rpartition(".")[0]].append(str(n["id"]))
        self._texts: dict[str, str] | None = None
        self.symbols_by_path: dict[str, list[str]] = defaultdict(list)
        for n in index.nodes.values():
            if n.get("type") == "symbol":
                self.symbols_by_path[(n.get("path") or "").replace("\\", "/")].append(n["id"])

    def names_in(self, path: str, names: tuple[str, ...]) -> bool:
        """Whether a chunk of `path` holds one of `names`: most files of a scope hold none."""
        if (text := self._file_texts.get(path)) is None:
            text = self._file_texts[path] = "\0".join(
                str(c.get("text") or "") for c in self.by_path.get(path, ())
            )
        return any(map(text.__contains__, names))

    def mentions(self, path: str, name: str) -> bool:
        """Whether `path` says `name` at all: most files do not, and this costs one lookup."""
        if (words := self._file_words.get(path)) is None:
            words = _words(self.root, path).union(*map(_WORD_RE.findall, self._unsourced(path)))
            self._file_words[path] = words
        return name in words if name.isidentifier() else self.names_in(path, (name,))

    def _unsourced(self, path: str) -> list[str]:
        """The code of the chunks of `path` that its file does not hold: redacted, or changed
        since the index was built."""
        src = _source(self.root, path) or ""
        chunks = (_code_of(str(c.get("text") or "")) for c in self.by_path.get(path, ()))
        return [text for text in chunks if text not in src]

    def may_hold(self, path: str, names: tuple[str, ...]) -> bool:
        """Whether a line of `path` that is no import says one of `names` without calling it.
        Most files that name a function only import and call it: they need no pattern."""
        if (words := self._held_words.get(path)) is None:
            texts = (_source(self.root, path) or "", *self._unsourced(path))
            code = (_NO_USE_LINE_RE.sub("", _without_import_lists(text)) for text in texts)
            words = frozenset().union(*map(_UNCALLED_WORD_RE.findall, code))
            self._held_words[path] = words
        return any(x in words or not x.isidentifier() for x in names)

    def collects(self, path: str) -> bool:
        """Whether a runner starts `path` itself, not only what it holds."""
        parent, _, base = path.rpartition("/")
        folder = parent.rpartition("/")[2]
        # The Ruby helpers are loaded by the tests, never run themselves.
        return base not in ("conftest.py", *_RUBY_HELPERS) and (
            path in self.custom_tests
            or self.is_test_path(base)
            # Jest collects every file in `__tests__`; cargo every `tests/*.rs`.
            or folder == "__tests__"
            or (folder == "tests" and base.endswith(".rs"))
            or _ava_collects(path)
            or _runner_collects(path)
            or self._named_like_a_js_test(path)
            or self._pytest_collects(path)
        )

    def _named_like_a_js_test(self, path: str) -> bool:
        """`test.js`, `test-x.js` or `x-test.js`, which node, AVA, tap and Jest run, if it reads
        like a test and nothing imports it: `commands/test.js` may be a command."""
        return (
            _JS_TEST_NAME_RE.search(path) is not None
            and _JS_TEST_TEXT_RE.search(_source(self.root, path) or "") is not None
            and not any(
                e.get("type") == "IMPORTS" for e in self.reverse_edges.get(f"file:{path}", ())
            )
        )

    def loaded_by_config(self, path: str, only: set[str] | None) -> None:
        """Note that a runner's configuration loads `path`, for the tests `only` or for all."""
        before = self.config_loaded.get(path, set())
        self.config_loaded[path] = None if before is None or only is None else before | only

    def record_test_path(self, path: str) -> None:
        base = path.rpartition("/")[2]
        if base == "conftest.py":
            self.conftests.add(path)
        elif self.collects(path):
            self.tests.add(path)
        elif base in _RUBY_HELPERS:
            pass
        elif _annotated_java_test(self.root, path):
            if _gradle_only(self.root, path):
                self.tests.add(path)  # `useJUnitPlatform()` runs any annotated class
            else:
                self.surefire_skipped.add(path)
        # else a helper under a test directory (`tests/_server.py`, `test/fixtures/x.ts`):
        # no runner collects it, and the walk still passes through it to its callers.

    def _pytest_configs(self, path: str) -> list[dict[str, Any]]:
        """The root's pytest settings and the nearest ones above `path` (a monorepo package's)."""
        root = Path(self.root or ".")
        parent = path.rpartition("/")[0]
        return [pytest_options(root), pytest_options(root / parent)]

    def doctests(self, path: str) -> bool:
        """A module whose `>>>` examples `--doctest-modules` runs."""
        return (
            path.endswith(".py")
            and any(
                "--doctest-modules" in str(c.get("addopts", "")) for c in self._pytest_configs(path)
            )
            and re.search(r"(?m)^[ \t]*>>> ", _source(self.root, path) or "") is not None
        )

    def _pytest_collects(self, path: str) -> bool:
        """A `.py` file the configured `python_files` names that defines a test."""
        base = path.rpartition("/")[2]
        # pytest-relaxed collects every public class and function of a spec file
        # (paramiko `tests/pkey.py`: `class PKey_:` with `def loads_from_str`).
        if not base.endswith(".py"):
            return False
        configs = self._pytest_configs(path)
        functions = [p for c in configs for p in _ini_list(c.get("python_functions"))]
        classes = [p for c in configs for p in _ini_list(c.get("python_classes"))]
        custom = any(
            name.startswith(p) or fnmatch.fnmatch(name, p)
            for kind, name in self.py_defs.get(path, ())
            for p in (classes if kind == "class" else functions)
        )
        defines = (
            path in self.defines_tests
            or custom
            or (
                self.pytest_relaxed
                and not base.startswith("_")
                and self.is_test_path(path)
                and path in self.has_public_defs
            )
        )
        return defines and any(
            (fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(path, f"*/{pat}"))
            if "/" in pat
            else fnmatch.fnmatch(base, pat)
            for c in configs
            for pat in _ini_list(c.get("python_files"))
        )

    def _test_like(self, path: str) -> bool:
        """Under the usual test layout, or collected by pytest's own `python_files` (`shop/x_tests.py`)."""
        if (known := self._test_paths.get(path)) is None:
            known = self._test_paths[path] = self._looks_tested(path)
        return known

    def _looks_tested(self, path: str) -> bool:
        return (
            path in self.custom_tests
            or self.is_test_path(path)
            or self._pytest_collects(path)
            or _runner_collects(path)
            or self._named_like_a_js_test(path)
            or _annotated_java_test(self.root, path)
        )

    def _test_sink(self, path: str) -> bool:
        """A test file nothing imports: the only kind whose dependents need no walk. One
        classified as a test wrongly (or a helper) still has code resting on it."""
        return self._test_like(path) and not any(
            e.get("type") == "IMPORTS" for e in self.reverse_edges.get(f"file:{path}", ())
        )

    def _runner_runs(self, nid: str) -> bool:
        """A test function or class in a test file: the runner runs it, no app registers it,
        even when another test imports the file."""
        node = self.index.store.node(nid) or {}
        if not self._test_like(self._path_of(nid)):
            return False
        if node.get("kind") == "class":
            return self._name(nid).startswith("Test") or bool(
                re.search(r"TestCase\b", str(node.get("signature") or ""))
            )
        return self._name(nid).startswith("test")

    def module_code(self, root: Any, path: str) -> str:
        """`_module_code` without the JS/TS functions assigned at module level. In the typed
        languages, the lines outside every indexed type and function: a C++ or C# signature
        over several lines, and the body below it, read as module code by their indentation."""
        if (code := self._module_codes.get(path)) is not None:
            return code  # asked for every (function, file) pair
        if path.endswith(_SPAN_EXTS):
            text = _source(root, path) or ""
            if path.endswith(_C_EXTS):  # `macro_words` has those
                text = _C_DEFINE_RE.sub(lambda m: "\n" * m[0].count("\n"), text)
            whole = text.splitlines()
            lines = [*whole]
            # The outermost last: `struct {..} table[] = {work};` goes on after the type.
            for start, last, nid in reversed(self._spans(path)):
                kind = (self.index.store.node(nid) or {}).get("kind")
                if start < 1 or -last > len(lines) or kind in ("namespace", "module"):
                    continue
                lines[start - 1 : -last] = [""] * (1 - last - start)
                if kind in _CLASS_KINDS or kind in ("union", "enum"):
                    lines[-last - 1] = whole[-last - 1].partition("}")[2]
            code = _BLOCK_COMMENT_RE.sub("", "\n".join(ln for ln in lines if ln.strip()))
            self._module_codes[path] = code
            return code
        functions = []
        if path.endswith(_JS_SOURCE_EXTS):
            for nid in self.symbols_by_path.get(path, ()):
                n = self.index.store.node(nid) or {}
                if n.get("kind") in ("function", "class") and n.get("start_line"):
                    functions.append(
                        (int(n["start_line"]), int(n.get("end_line") or 0), str(n.get("name")))
                    )
        code = _module_code(root, path, tuple(sorted(functions)))
        if path.endswith(_JS_SOURCE_EXTS):
            code = _js_uncomment(code)
        if path.endswith(".py") and not self._test_like(path):  # an import does not run it
            code = _MAIN_GUARD_RE.sub("", code)
        self._module_codes[path] = code
        return code

    def main_words(self, path: str) -> frozenset[str]:
        """The words of a Python file's `if __name__ == "__main__":`, which only running it runs."""
        if (words := self._main_words.get(path)) is None:
            runs = "__main__" in (_source(self.root, path) or "") and path.endswith(".py")
            runs = runs and not self._test_like(path)
            guard = _MAIN_GUARD_RE.search(_module_code(self.root, path)) if runs else None
            words = frozenset(re.findall(r"\w+", guard[0])) if guard else frozenset()
            self._main_words[path] = words
        return words

    def _name(self, nid: str) -> str:
        n = self.index.store.node(nid) or {}
        return str(n.get("name") or nid.rsplit("::", 1)[-1].rsplit(".", 1)[-1])

    def _path_of(self, nid: str) -> str:
        return ((self.index.store.node(nid) or {}).get("path") or "").replace("\\", "/")

    def note(self, src: str) -> None:
        """Record `src`, and queue its own callers if they are still unexplored."""
        self.visited.add(src)
        src_path = self._path_of(src)
        if not src_path and src.startswith("sym:"):
            src_path = src[4:].split("::")[0].replace("\\", "/")
        if src_path and self._test_like(src_path):
            # Not a sink: fixtures and helpers under `tests/` define no test of
            # their own, and the real tests are their callers.
            self.record_test_path(src_path)
            fixture = src in self.fixtures or (self.index.store.node(src) or {}).get("is_fixture")
            if fixture and src_path not in self.tests:  # a test file's own fixture feeds only it
                # A fixture outside conftest.py (`pytest_plugins = [...]`): its
                # consumers are injected, exactly as a conftest's are.
                self.conftests.add(src_path)
        else:
            self.impacted.add(src)
        if src not in self.expanded:
            self.expanded.add(src)
            self.next_frontier.append(src)

    def _builtin_method_guess(self, e: Record) -> bool:
        """A long-shot guess at a container method (`kwargs.pop(k)` linked to one of 36
        project `pop`s at 0.009): the builtin `dict.pop` is what ran."""
        return (
            bool(e.get("ambiguous"))
            and float(e.get("confidence", 1.0)) < 0.1
            and self._name(str(e.get("dst", ""))) in _BUILTIN_METHOD_NAMES
        )

    def _ran_a_builtin(self, e: Record) -> bool:
        """Whether `e` is most likely a call of the builtin its name has in the caller's
        language. A Java `get` or a PHP `open` is nobody's builtin: the link is followed."""
        if not (e.get("shadowed_builtin") or self._builtin_method_guess(e)):
            return False
        lang = (self.index.store.node(e.get("src")) or {}).get("lang")
        if lang == "go":
            return bool(e.get("shadowed_builtin")) and self._name(e["dst"]) in _GO_BUILTINS
        return lang in _SCRIPT_LANGS

    def follows(self, e: Record) -> bool:
        """Whether the walk crosses `e`; counts what it declines to cross."""
        etype = e.get("type")
        if etype not in _WALKED_EDGE_TYPES:
            return False
        if etype != "CALLS":
            return True
        # Dropped unconditionally, unlike the confidence floor: an ambiguous edge
        # is a candidate call, a shadowed-builtin edge almost certainly went to
        # the builtin (an edit to a local `len` must not select every test).
        if not self.follow_shadowed_builtins and self._ran_a_builtin(e):
            self.shadowed_builtin_skipped += 1
            self.skipped_from.append(str(e.get("src") or ""))
            return False
        if self.min_confidence > 0:
            try:
                conf = float(e.get("confidence", 1.0))
            except (TypeError, ValueError):
                conf = 1.0
            if conf < self.min_confidence or e.get("untyped_receiver"):
                self.pruned_low_confidence += 1
                self.pruned_from.append(str(e.get("src") or ""))
                return False
        return True

    def unreached(self, callers: list[str]) -> bool:
        """Whether declining an edge from one of `callers` may have lost something: one
        the walk expanded anyway, or a test already selected, adds nothing."""
        return any(
            src not in self.expanded
            and not (self._path_of(src) in self.tests and self._name(src).startswith("test"))
            for src in callers
        )

    def skipped_tests(self, loaders: Loaders, max_hops: int) -> frozenset[str] | None:
        """The tests a call taken for a builtin's may have cost: those left out that following
        such calls reaches, or that may load code whose users the walk cannot see. None where
        they cannot be told."""
        trial = copy(self)
        for name, value in vars(self).items():
            if isinstance(value, (set, list)):
                setattr(trial, name, copy(value))
        trial.follow_shadowed_builtins = True
        start = {s for s in self.skipped_from if s not in self.expanded}
        for src in start:
            trial.note(src)
        trial.run(start, max_hops)
        blind = {
            self._path_of(n)
            for n in trial.visited - self.visited
            if n.startswith("sym:") and not self._has_code_caller(n)
        }
        blind = {p for p in blind if not self._test_like(p)} | (trial.conftests - self.conftests)
        lost = loaders.missing(blind)
        return None if lost is None or loaders.left is None else lost | trial.tests & loaders.left

    def _note_constructed(self, nid: str, frontier: list[str]) -> None:
        """A reached `Foo.Foo` is run by whoever calls `Foo`: no call edge names it."""
        node = self.index.store.node(nid) or {}
        name = same_name_constructor(node)
        if not name and node.get("lang") == "cpp":  # `~Guard` runs where a Guard dies
            name = str(node.get("name") or "").removeprefix("~")
            name = name if name != node.get("name") else None
        if not name:
            return
        owner = constructor_class(nid, self.index.store.node) or nid.rpartition(".")[0]
        if self._is_class(owner):
            owners = [owner]
        else:  # C++ out-of-line `Foo::Foo()`: the class is declared in a header
            owners = self._cpp_classes(self._path_of(nid), name)
        self.built.update(owners)
        for cls in owners:
            if cls not in self.expanded:
                self.note(cls)
                frontier.append(self.next_frontier.pop())

    def _cpp_classes(self, path: str, name: str) -> list[str]:
        """The C++ classes called `name` that code in `path` can mean: its own file's, else
        those of the headers it includes, directly or not, else any."""
        found = [
            n
            for n in self.split_names.get(name, ())
            if (node := self.index.store.node(n) or {}).get("lang") == "cpp"
            and node.get("kind") in _CLASS_KINDS
        ]
        for near in ({path}, self._included(path) if len(found) > 1 else ()):
            if here := [n for n in found if self._path_of(n) in near]:
                return here
        return found

    def _uncalled_owner(self, nid: str) -> str | None:
        """What holds a reached function nothing calls by name. A method's class: a
        property, a getter, a protocol dunder (`__exit__`, `__iter__`) or a bound-method
        value runs through the class's users. A closure's enclosing function: the
        decorator factory (`route` returning `decorator`) is what its users call."""
        kind = (self.index.store.node(nid) or {}).get("kind")
        holder = nid.rpartition(".")[0]
        if kind not in ("method", "function") or "::" not in holder:
            return None
        # A test calling it directly is not how the code under test reaches it.
        if (
            _has_sure_caller(self.reverse_edges, nid)
            and not self._called_only_within(nid, holder)
            # A protocol method is run with no call whoever else calls it: `closing(res)`.
            and self._name(nid) not in _IMPLICIT_METHODS
            # A method of a module-level instance, or one the language or a base class's
            # framework runs (`emit`, `to_s`), that only tests call by name.
            and (
                self._has_code_caller(nid)
                or not (self._built_at_load(holder) or self._runs_implicitly(nid, holder))
            )
        ):
            return None
        hk = (self.index.store.node(holder) or {}).get("kind")
        if hk in ("function", "method") or (kind == "method" and hk in _CLASS_KINDS):
            return holder
        return None

    def _is_function(self, nid: str) -> bool:
        return (self.index.store.node(nid) or {}).get("kind") in ("function", "method")

    def _is_class(self, nid: str) -> bool:
        return (self.index.store.node(nid) or {}).get("kind") in _CLASS_KINDS

    def _operator_users(self, nid: str) -> set[str]:
        """The code naming the class whose C++ operator `nid` is (`f[1]`, `int x = f`)."""
        node = self.index.store.node(nid) or {}
        owner = str(node.get("qualname") or "").rpartition(".")[0].rpartition(".")[2]
        if node.get("lang") != "cpp" or not owner or not self._name(nid).startswith("operator"):
            return set()
        classes = self._cpp_classes(self._path_of(nid), owner)
        return {u for cls in classes for u in self.type_users(cls, any_mention=True)}

    def type_users(self, cls: str, any_mention: bool = False) -> set[str]:
        """The symbols using type `cls` in a way that leaves no edge (`_TYPE_USE`), or naming it.
        A matching line belongs to the innermost symbol around it; a global's (`static Foo g;`)
        to the code of its file that reads the global."""
        if (known := self._type_users.get((cls, any_mention))) is not None:
            return known
        out: set[str] = set()
        self._type_users[cls, any_mention] = out
        node = self.index.store.node(cls) or {}
        # `class Table::Rep {`: code around it says `Rep`.
        name = str(node.get("name") or "").rpartition("::")[2]
        lang = str(node.get("lang") or "")
        if node.get("kind") not in _CLASS_KINDS or not name:
            return out
        if lang not in _TYPE_USE and not any_mention:
            return out
        in_c, path = lang in ("c", "cpp"), self._path_of(cls)
        ext = path.rpartition(".")[2]
        files = self._includers(path) if in_c else {f for f in self.by_path if f.endswith(ext)}
        names = {name} | (self._c_aliases.get(name, set()) if in_c else set())
        any_name = "(?:" + "|".join(map(re.escape, sorted(names))) + ")"
        foo = rf"\b{any_name}\b"
        rx = re.compile(foo if any_mention else _TYPE_USE[lang].format(any_name))
        for f in files:
            # The index holds all the code of a language with none outside its types: no read.
            if not (in_c or lang == "scala" or self.names_in(f, (name,))):
                continue
            if names.isdisjoint(_words(self.root, f)):
                continue
            src = _source(self.root, f) or ""
            for user, line in self._line_users(f, src, rx):
                holder = self.index.store.node(user) or {}
                runs = holder.get("kind") in ("function", "method")
                if lang == "csharp" and not _TARGET_TYPED_NEW_RE.search(
                    _body(self.root, holder) if runs else line
                ):
                    continue  # a type or an attribute, `[Column]`: it builds nothing
                if user and holder.get("kind") != "namespace":
                    # In a C++ class, `Foo make();` and `void set(Foo f);` declare a method.
                    declares = rf"\([^()]*{foo}|{foo}\s+\w+\s*\("
                    if runs or not (in_c and re.search(declares, line)):
                        out.add(user)
                elif m := re.search(rf"{foo}[^;(){{}}=]{{0,200}}?\b(\w+)\s*[;({{=\[]", line):
                    reads = re.compile(rf"\b{re.escape(m[1])}\b")
                    out.update(u for u, _ in self._line_users(f, src, reads) if u)
                elif lang == "scala":  # `import Foo._`: its implicits
                    out.update(self.symbols_by_path.get(f, ()))
        out.discard(cls)
        return out

    def _spans(self, path: str) -> list[tuple[int, int, str]]:
        """(first line, -last line, id) of the symbols of `path`, each before what it holds."""
        if (spans := self._symbol_spans.get(path)) is None:
            nodes = [self.index.store.node(n) or {} for n in self.symbols_by_path.get(path, ())]
            spans = self._symbol_spans[path] = sorted(
                (int(n.get("start_line") or 0), -int(n.get("end_line") or 0), str(n["id"]))
                for n in nodes
                if n
            )
        return spans

    def _line_users(self, path: str, src: str, rx: re.Pattern[str]) -> list[tuple[str, str]]:
        """(innermost symbol or "", line) of every code line of `path` where `rx` matches."""
        spans = self._spans(path)
        out, number, counted, done = [], 1, 0, -1
        for m in rx.finditer(src):
            start = src.rfind("\n", 0, m.start()) + 1
            if start == done:
                continue
            done = start
            number += src.count("\n", counted, start)
            counted = start
            end = src.find("\n", start)
            line = src[start : end if end >= 0 else len(src)]
            if _COMMENT_LINE_RE.match(line):
                continue
            around = [n for a, b, n in spans if a <= number <= -b]
            out.append((around[-1] if around else "", line))
        return out

    def declared_scope(self, path: str, name: str) -> set[str]:
        """The files including a header of C or C++ file `path` that names `name`."""
        if not path.endswith(_C_EXTS):
            return set()
        headers = [h for h in self._included(path) if self.names_in(h, (name,))]
        return {f for h in headers for f in self._includers(h)}

    def value_files(self, index: Any, path: str) -> tuple[set[str], list[str]]:
        """`_value_scope` of `path`, and the code files to look in for a value use of its
        functions. Not a CHANGELOG, which holds no value."""
        if (known := self._value_files.get(path)) is None:
            scope = _value_scope(index, self, self.by_path, path)
            files = scope | _rust_crate_files(self.by_path, path)
            known = scope, sorted(f for f in files if _is_code_file(index, f))
            self._value_files[path] = known
        return known

    def instances(
        self, cls: str, path: str, files: list[str]
    ) -> tuple[tuple[str, ...], frozenset[str]]:
        """What holds an object of class `cls` of `path` in one of `files` (`svc = Service()`,
        `svc: Service`, a `userService`), and the files of its bases and subclasses."""
        if (known := self._instances.get(cls)) is None:
            family = _family(self, cls)
            names = tuple(sorted({self._name(c) for c in family}))
            alt = "|".join(map(re.escape, names))
            found = {re.sub(r"(?<=[a-z\d])(?=[A-Z])", "_", n).lower() for n in names}
            found |= {n[:1].lower() + n[1:] for n in names}
            rx = re.compile(
                r"([A-Za-z_$][\w$]*)\??[ \t]*(?::(?!:)|:?=(?![=>]))"
                rf"[^\n,;]{{0,120}}?(?<![\w$])(?:{alt})(?![\w$])"
            )
            default = re.search(rf"{_JS_DEFAULT}(?:{alt})\(", _source(self.root, path) or "")
            for f in files:
                for ln in _lines_with(_source(self.root, f) or "", names):
                    found.update(rx.findall(ln))
                if default:
                    found.update(_default_names(self.root, path, f))
            of_family = frozenset(self._path_of(c) for c in family)
            known = tuple(sorted(found - {*names})), of_family
            self._instances[cls] = known
        return known

    def bare_uses(self, node: Record) -> list[re.Pattern[str]]:
        """How a value use of C++ function `Foo::work` reads without the `Foo::`: in its own
        class when it is `static` (`Schedule(work, this)`), or in its namespace."""
        path, name = self._path_of(str(node.get("id") or "")), str(node.get("name") or "")
        owner = str(node.get("qualname") or "").rpartition(".")[0].rpartition(".")[2]
        if not owner or not name or not path.endswith(_C_EXTS):
            return []
        rx = re.compile(rf"\bstatic\b[^;{{}}()]{{0,200}}\b{re.escape(name)}\s*\(")
        if self._cpp_classes(path, owner) and not any(
            rx.search(_source(self.root, f) or "")
            for f in (path, *self._included(path))
            if self.names_in(f, (name,))
        ):
            return []
        return _named_uses({**node, "kind": "function", "signature": ""}, (name,))

    @cached_property
    def _c_aliases(self) -> dict[str, set[str]]:
        """C and C++ type name -> what `typedef Foo Bar;` and `using Bar = Foo;` also call it."""
        found: dict[str, set[str]] = defaultdict(set)
        for f in self.by_path:
            for m in (
                _C_ALIAS_RE.finditer(_source(self.root, f) or "") if f.endswith(_C_EXTS) else ()
            ):
                for word in re.findall(r"\w+", m[1] or m[4]):
                    found[word].add(m[2] or m[3])
        return found

    @cached_property
    def macro_words(self) -> set[str]:
        """What the C and C++ macros name: a function one names is run where the macro is."""
        found: set[str] = set()
        for f in self.by_path:
            if f.endswith(_C_EXTS):
                for params, body in _C_DEFINE_RE.findall(_source(self.root, f) or ""):
                    words = set(re.findall(r"\w+", _C_NO_CODE_RE.sub(" ", body)))
                    found |= words.difference(re.findall(r"\w+", params))
        return found

    @cached_property
    def _includes(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = defaultdict(list)
        for e in self.index.edges:
            src, dst = str(e.get("src") or ""), str(e.get("dst") or "")
            if e.get("type") == "IMPORTS" and src[:5] == dst[:5] == "file:":
                found[src[5:].replace("\\", "/")].append(dst[5:].replace("\\", "/"))
        return found

    def _included(self, path: str) -> set[str]:
        """The files `path` includes, directly or through other headers."""
        if (files := self._included_by.get(path)) is None:
            files = self._included_by[path] = set()
            queue = [path]
            while queue:
                new = set(self._includes.get(queue.pop(), ())) - files
                files |= new
                queue += new
        return files

    def _includers(self, path: str) -> set[str]:
        """`path` and the C or C++ files that include it, through other headers."""
        if (files := self._includers_of.get(path)) is None:
            files, queue = {path}, [path]
            while queue:
                for e in self.reverse_edges.get(f"file:{queue.pop()}", ()):
                    src = str(e.get("src") or "").removeprefix("file:").replace("\\", "/")
                    if e.get("type") == "IMPORTS" and src and src not in files:
                        files.add(src)
                        if src.endswith(_C_HEADER_EXTS):
                            queue.append(src)
            self._includers_of[path] = files
        return files

    def _runs_implicitly(self, nid: str, cls: str) -> bool:
        """Whether something may run `nid` with no call naming it: an operator or protocol
        name, or a method of a class that declares a base (`Enc(json.JSONEncoder)`)."""
        name = self._name(nid)
        if (
            name in _IMPLICIT_METHODS
            or not re.fullmatch(r"\w+[?!=]?", name)  # `<=>`, `operator<<`
            or (name[:1] == name[-1:] == "_" and name[:2] != "__")  # Enum `_missing_`
        ):
            return True
        node = self.index.store.node(cls) or {}
        signature = str(node.get("signature") or "")
        if str(node.get("path") or "").endswith((".py", ".pyi")):
            bases = _CLASS_BASES_RE.search(signature)
            named = re.split(r"[\s,]+", bases[1]) if bases else []
            return any(b.rpartition(".")[2] not in _PLAIN_BASES for b in named if b)
        # Without the constructor's parameters: Kotlin `class V(val n: Int)`.
        return _BASE_CLAUSE_RE.search(re.sub(r"\([^()]*\)", "", signature)) is not None

    def _built_at_load(self, cls: str) -> bool:
        """Whether non-test module code holds an instance, `serializer = Serializer()`:
        whoever reads that name runs its methods, typed or not."""
        if (known := self._load_built.get(cls)) is None:
            node = self.index.store.node(cls) or {}
            name = re.escape(str(node.get("name") or ""))
            rx = re.compile(
                rf"(?m)^[A-Za-z_]\w*[ \t]*(?::[^=\n]*)?=[ \t]*(?:[A-Za-z_]\w*\.)*{name}\("
            )
            known = self._load_built[cls] = node.get("kind") == "class" and any(
                path.endswith(".py")
                and not self._test_like(path)
                and rx.search(_source(self.root, path) or "")
                for path in self.by_path
            )
        return known

    def _handler_names(self, nid: str) -> set[str]:
        """The names code that registers `nid` reads: its own, and its decorators' objects
        (`bp` of `@bp.route`, `router` of `@router.get`)."""
        node = self.index.store.node(nid) or {}
        names = {str(node.get("name") or nid.rpartition(".")[2].rpartition("::")[2])}
        lines = (_source(self.root, self._path_of(nid)) or "").splitlines()
        i = int(node.get("start_line") or 1) - 2
        while 0 <= i < len(lines) and lines[i].lstrip().startswith(("@", ")")):
            if m := re.match(r"\s*@([A-Za-z_]\w*)\.", lines[i]):
                names.add(m[1])
            i -= 1
        return names

    def _imports_whole(self, importer: str, path: str) -> bool:
        """Whether `importer` imports `path` as a module (`from . import views`, `import
        app.views`, `require('./views')`): its import registers the handlers."""
        return _imports_module(self.root, importer, path)

    def _reads_names(self, imp: str, names: set[str]) -> bool:
        """Whether `imp`'s code reads one of `names`, or the local name its file imports it
        under (`from app.main import bp as main_bp`)."""
        local = set(names)
        for n in names:
            local.update(_import_aliases(self.root, self._path_of(imp), n))
        rx = r"\b(?:" + "|".join(map(re.escape, sorted(local))) + r")\b"
        return re.search(rx, self._text(imp)) is not None

    def _walk_handler_module(self, path: str, names: set[str] | None = None) -> None:
        """Note the code importing a handler's module, through files that only import
        (`app/main/__init__.py` doing `from app.main import routes`) but not past a file
        that defines code: past a package `__init__` is every user of it. Of an importer
        that takes names from the handler's own file, only code reading `names` (the
        registrar, the handler): `from app.api import slugify` is no route registration.
        Past a file that only imports, the names are its own (`api_router`): not filtered."""
        files, done = [path], set()
        while files:
            f = files.pop()
            if f in done:
                continue
            done.add(f)
            for imp in _importer_symbols(self.index, self, {f}, False):
                if (
                    names is not None
                    and f == path
                    and not (
                        self._reads_names(imp, names) or self._imports_whole(self._path_of(imp), f)
                    )
                ):
                    continue
                if imp not in self.visited or imp not in self.expanded:
                    self.note(imp)
            for e in self.reverse_edges.get(f"file:{f}", ()):
                src = str(e.get("src") or "").removeprefix("file:").replace("\\", "/")
                if e.get("type") == "IMPORTS" and src and src not in self.has_symbols:
                    self.note_test_importers(src)
                    if not self._test_sink(src):
                        files.append(src)

    def _registered_handler(self, nid: str) -> bool:
        """A function under a registering decorator (`@bp.route`, `@app.task`): the framework
        calls it, whatever else does (`send_welcome.delay()` next to a CLI's direct call)."""
        return (
            nid in self.decorated
            and (self.index.store.node(nid) or {}).get("kind") == "function"
            and not self._test_sink(self._path_of(nid))
            and not self._runner_runs(nid)
        )

    def _has_code_caller(self, nid: str) -> bool:
        """A sure caller outside tests: a unit test calling a handler directly
        (`index()`, `send_email("a")`) is not how the app reaches it."""
        edges = [
            e
            for e in self.reverse_edges.get(nid, ())
            if not self._test_like(self._path_of(str(e.get("src") or "")))
        ]
        return _has_sure_caller({nid: edges}, nid)

    def _framework_class(self, nid: str) -> bool:
        """A reached class nothing builds (no caller, no factory): a framework does, as with
        a Django view routed by `views.PostDetail.as_view()`."""
        node = self.index.store.node(nid) or {}
        # Python's `class V(DetailView)`; Kotlin's `class V(val r: Int)` is a constructor.
        py = str(node.get("path") or "").endswith((".py", ".pyi"))
        bases = _CLASS_BASES_RE.search(str(node.get("signature") or "")) if py else None
        named = [b for b in re.split(r"[\s,]+", bases[1]) if b] if bases else []
        # Only a framework's base (`DetailView`, `APIView`) is the framework's to build.
        external = len(named) > len(self.bases.get(nid, ())) and not all(
            b.rpartition(".")[2] in _PLAIN_BASES for b in named
        )
        return (
            node.get("kind") == "class"
            and external
            and not self._test_sink(self._path_of(nid))
            and not self._runner_runs(nid)
            and not self._has_code_caller(nid)
            and not self.factories(nid)
            # A base class is reached through its subclasses' users instead.
            and not any(e.get("type") == "INHERITS" for e in self.reverse_edges.get(nid, ()))
        )

    def _called_only_within(self, nid: str, holder: str) -> bool:
        """Whether every caller of `nid`, followed back, is another member of `holder`: a
        cycle of methods (`get_source` <-> `_get_source_fast`) entered from outside only
        through code the graph has no edge for (Jinja calling the loader)."""
        seen, queue = {nid}, [nid]
        while queue:
            for e in self.reverse_edges.get(queue.pop(), ()):
                src = str(e.get("src") or "")
                if src in seen or not _has_sure_caller({src: [e]}, src):
                    continue  # not a sure caller edge
                if not src.startswith(f"{holder}.") or len(seen) > 200:
                    return False
                seen.add(src)
                queue.append(src)
        return True

    def factories(self, cls: str) -> list[str]:
        """`cls`'s methods that build it (`Bag.of` returning `cls(...)`, Rust `Label::new`,
        Java `Money.of`): with a private constructor or a struct literal, their callers are
        the class's only users the graph names."""
        if (self.index.store.node(cls) or {}).get("kind") not in _CLASS_KINDS:
            return []
        ctor = cls.rpartition("::")[2].rpartition(".")[2]
        name = re.escape(ctor)
        builds = re.compile(rf"\b(?:cls|Self|{name})[ \t]*[({{]")
        return [
            m
            for m in self.members.get(cls, ())
            # A Java or C++ constructor's own signature reads `Name(`: it is no factory.
            if m.rpartition(".")[2].partition("@")[0] != ctor
            and builds.search(str((self.index.store.node(m) or {}).get("text") or self._text(m)))
        ]

    def _text(self, nid: str) -> str:
        if self._texts is None:
            self._texts = {
                str(c.get("node_id")): str(c.get("text") or "") for c in self.index.chunks
            }
        return self._texts.get(nid, "")

    def overridden(self, nid: str) -> list[str]:
        """The base-class methods `nid` overrides, nearest first (`Square.area` -> `Shape.area`)."""
        cls, dot, name = nid.rpartition(".")
        if not dot or "::" not in cls:
            return []
        if (name.startswith("__") and name.endswith("__")) or name in ("constructor", "new"):
            # `Base(...)` never runs `Sub.__init__`, and every sibling's `super().__init__()`
            # calls the base's: walking up fanned out over a whole exception hierarchy.
            return []
        lang = (self.index.store.node(nid) or {}).get("lang")
        out: list[str] = []
        seen = {cls}
        queue = [*self._bases_of(cls, lang), *self._mixed_with(cls)]
        while queue:
            base = queue.pop(0)
            if base in seen:
                continue
            seen.add(base)
            out.extend(self._definitions(f"{base}.{name}", lang, 2))
            queue.extend(self._bases_of(base, lang))
        return out

    def _bases_of(self, cls: str, lang: object) -> list[str]:
        parts = dict.fromkeys([cls, *self._definitions(cls, lang, 1)])
        return [base for part in parts for base in self.bases.get(part, ())]

    def _definitions(self, nid: str, lang: object, segments: int) -> list[str]:
        """`nid` where it exists, and in a language that splits a type over files (C++ out of
        line, C# `partial`, Swift extensions, Rust `impl`) every definition of its qualified
        name, matched on at least `segments` trailing parts."""
        found = [nid] if self.index.store.node(nid) is not None else []
        if lang not in _SPLIT_TYPE_LANGS:
            return found
        qual = nid.partition("::")[2].partition("@")[0]
        for other in self.split_names.get(qual.rpartition(".")[2], ()):
            short, long = sorted((qual, other.partition("::")[2].partition("@")[0]), key=len)
            if (
                other != nid
                and short.count(".") >= segments - 1
                and f".{long}".endswith(f".{short}")
            ):
                found.append(other)
        return found

    @cached_property
    def bound(self) -> Counter[tuple[str, str]]:
        """(caller, name) -> the sites the graph binds to a symbol of that name, for certain."""
        out: Counter[tuple[str, str]] = Counter()
        for edges in self.reverse_edges.values():
            for e in edges:
                if e.get("type") in ("CALLS", "INHERITS") and not e.get("ambiguous"):
                    if float(e.get("confidence", 1.0)) >= 1.0:
                        src, name = str(e["src"]), self._name(e["dst"])
                        # A class's own text holds what its members say.
                        for user in (src, src.rpartition(".")[0]):
                            out[user, name] += int(e.get("count", 1))
        return out

    @cached_property
    def split_names(self) -> dict[str, list[str]]:
        """Simple name -> symbols so called, in the languages that split a type over files."""
        found: dict[str, list[str]] = defaultdict(list)
        for n in self.index.nodes.values():
            if n.get("lang") in _SPLIT_TYPE_LANGS:
                found[str(n.get("name"))].append(str(n["id"]))
        return found

    def _mixed_with(self, cls: str) -> list[str]:
        """The other bases of the classes that mix `cls` in: `class App(Mixin, Base)` has
        `Base.run`'s `self.hook()` run `Mixin.hook`."""
        if (known := self._mixed.get(cls)) is None:
            seen, queue = {cls}, [cls]
            found: dict[str, None] = {}
            while queue:
                sub = queue.pop()
                for e in self.reverse_edges.get(sub, ()):
                    if e.get("type") == "INHERITS" and e["src"] not in seen:
                        seen.add(e["src"])
                        queue.append(e["src"])
                        found.update(dict.fromkeys(b for b in self.bases[e["src"]] if b != sub))
            known = self._mixed[cls] = list(found)
        return known

    def note_test_importers(self, path: str) -> None:
        """Record the test files that import `path`."""
        # A stack, not recursion: a chain of helpers importing helpers can be 1000 long.
        pending = [path]
        while pending:
            pending += self._note_importers_of(pending.pop())

    def _note_importers_of(self, path: str) -> list[str]:
        """Record the test files that import `path`; return the paths to walk next."""
        self.visited.add(f"file:{path}")
        more: list[str] = []
        for e in self.reverse_edges.get(f"file:{path}", []):
            if e.get("type") != "IMPORTS":
                continue
            imp_src = e.get("src", "")
            imp_path = (self.index.store.node(imp_src) or {}).get("path") or imp_src.removeprefix(
                "file:"
            )
            imp_path = imp_path.replace("\\", "/")
            if imp_path and _type_only_import(self.root, imp_path, path):
                # Nothing runs through it: a test file is still selected, nothing is
                # forwarded to whoever imports a helper or a module that only annotates.
                if is_test_path(imp_path.rpartition("/")[2]):
                    self.record_test_path(imp_path)
                continue
            if imp_path and self._test_like(imp_path):
                self.record_test_path(imp_path)
                # Walked even when recorded: what imports a "test" depends on it.
                if imp_src not in self.visited:
                    # A helper (`spec/spec_helper.rb`, `test/helpers.ts`): the tests that load it.
                    more.append(imp_path)
                    if imp_path in self.rspec_requires:  # `.rspec`: `--require spec_helper`
                        self.tests.update(_rspec_files(self.index))
            elif (
                imp_path
                and imp_src not in self.visited
                # A barrel that re-exports `path` forwards it, symbols of its own or not.
                and (
                    imp_path not in self.has_symbols
                    or e.get("reexport")
                    or e.get("alternate")
                    or _exports_an_import(self.root, imp_path)
                )
                # A package's `__init__` re-exports for callers the call edges already find.
                and not imp_path.endswith("__init__.py")
            ):
                more.append(imp_path)
            else:
                continue
            self.visited.add(imp_src)
        return more

    def run(self, start: set[str], max_hops: int) -> list[str]:
        """Walk up to `max_hops`; return the frontier still unexpanded at the limit."""
        self.visited |= start
        self.expanded |= start
        self.built |= {n for n in start if self._is_class(n)}
        frontier = list(start)
        hop = 0
        while frontier and hop < max_hops:
            hop += 1
            self.next_frontier = []
            for u in frontier:  # grows: a constructor's class is expanded in the same hop
                self._note_constructed(u, frontier)
                capped: list[Record] = []
                if self.capped_by_name:
                    name = self._name(u)
                    if name not in self.capped_names_done:
                        self.capped_names_done.add(name)
                        capped = self.capped_by_name.get(name, [])
                for e in [*self.reverse_edges.get(u, []), *capped]:
                    if id(e) in self.edges_seen:
                        continue
                    self.edges_seen.add(id(e))
                    src = e.get("src")
                    if not src or not self.follows(e):
                        continue
                    if e.get("type") == "INHERITS" and u in self.built:
                        self.built.add(src)
                    if (
                        e.get("type") == "TESTS"
                        or src not in self.visited
                        or src not in self.expanded
                    ):
                        self.note(src)
                cls = constructor_class(u, self.index.store.node) or self._uncalled_owner(u)
                if cls and (cls not in self.visited or cls not in self.expanded):
                    self.note(cls)  # `Client()` is a call edge to `Client`, never to `__init__`
                if self._registered_handler(u) or self._framework_class(u):
                    # The app that registers it imports its module (`create_app` doing
                    # `from . import views`): that code, and its tests, reach it.
                    self.registered.add(u)
                    self._walk_handler_module(self._path_of(u), self._handler_names(u))
                unlinked = self._operator_users(u)
                if u in self.built or self._path_of(u).endswith(_NAMED_USE_EXTS):
                    unlinked |= (users := self.type_users(u))
                    # A member or a base class is built with the class around it.
                    self.built |= {n for n in users if self._is_class(n)}
                for f in (*self.factories(u), *sorted(unlinked)):
                    if f not in self.visited or f not in self.expanded:
                        self.note(f)
                for base_m in self.overridden(u):
                    if base_m not in self.visited or base_m not in self.expanded:
                        self.note(base_m)
                u_path = self._path_of(u)
                if u_path:
                    self.note_test_importers(u_path)
            frontier = self.next_frontier
        return frontier

    def fixture_reasons(self, conftests: list[str]) -> list[str]:
        """Why reaching `conftests` leaves the selection incomplete, if it does.

        A test that receives a fixture never calls it by name, so with no
        USES_FIXTURE tracking its consumers are invisible.
        """
        index = self.index
        tracking = any(e.get("type") == "USES_FIXTURE" for e in index.edges) or any(
            bool(n.get("is_fixture")) for n in index.nodes.values()
        )
        reached = ", ".join(conftests)
        if not tracking:
            return [
                f"the walk reached {reached}, and a test that consumes a fixture by "
                "injection rather than by calling it has no call edge to follow: rebuild with "
                "`--framework-edges` to track pytest fixtures"
            ]
        conftest_set = {cf.replace("\\", "/") for cf in conftests}
        reachable_conftest_syms = [
            s
            for s in self.visited
            if s.startswith("sym:")
            and (
                (index.store.node(s) or {}).get("path", s[4:].split("::")[0]).replace("\\", "/")
                in conftest_set
            )
        ]

        def fixture_edges(s: str) -> list[Record]:
            return [e for e in self.reverse_edges.get(s, []) if e.get("type") == "USES_FIXTURE"]

        reachable_fixtures = [
            s
            for s in reachable_conftest_syms
            if (index.store.node(s) or {}).get("is_fixture") or fixture_edges(s)
        ]
        if not reachable_fixtures:
            return [f"the walk reached {reached}, but no fixture consumers could be identified"]
        hooks = sorted(
            _format_sym(s) for s in set(reachable_conftest_syms) - set(reachable_fixtures)
        )
        if hooks:
            return [
                f"the walk reached conftest code that is not a fixture ({', '.join(hooks)}): "
                "a hook or helper there can apply to every test under its directory"
            ]
        unconsumed = [_format_sym(fix) for fix in reachable_fixtures if not fixture_edges(fix)]
        if unconsumed:
            return [
                f"the walk reached {reached}, but unconsumed fixture(s) "
                f"({', '.join(sorted(unconsumed))}) have no identified test consumers"
            ]
        return []


def _ruby_reasons(spans: Any, walk: _TestWalk) -> list[str]:
    ruby = [p for p in (k.replace("\\", "/") for k in spans) if p.endswith(".rb")]
    if not ruby or any(t.endswith(".rb") for t in walk.tests):
        return []
    return [
        f"{len(ruby)} Ruby file(s) changed and no Ruby test reached them; code loaded by "
        "autoloading (Rails, Zeitwerk) or a block-level call (`it { ... }`) has no edge"
    ]


def _lua_reasons(spans: Any) -> list[str]:
    """Lua tests are blocks at file level, and `require` makes no import edge to find them by."""
    lua = [p for p in spans if p.endswith(".lua") and not is_test_path(p.replace("\\", "/"))]
    if not lua:
        return []
    return [
        f"{len(lua)} Lua file(s) changed; a test that calls them from a block "
        "(`it('..', function() .. end)`) has no edge"
    ]


#: Calls like `system("x")`, bare in C, PHP and Ruby; `re.exec(s)` and `platform.system()`
#: are something else.
_BARE_EXEC = r"(?<![\w.>$])(?:system|popen|exec[lv]?[pe]{0,2}|posix_spawnp?)\s*\("
_BACKTICKS = r"=\s*`"  # a command in PHP and Ruby; a string or a name elsewhere


def _starter_re(words: str, *extra: str) -> re.Pattern[str]:
    """`words`, a `spawn("x"` with a literal program, and any of `extra`."""
    return re.compile("|".join((rf"""\b(?:{words}|spawn\w*\s*\(\s*["'\[])""", *extra)))


#: Code that starts another program. This one reads a file of a language not listed below.
_STARTS_PROGRAM_RE = _starter_re(
    r"Command::new|cargo_bin|CARGO_BIN_EXE|trycmd|exec\.Command|testscript|ProcessBuilder"
    r"|getRuntime\(|Process\.(?:Start|run|start)|ProcessStartInfo|subprocess|runpy|pexpect|child_process|execa"
    r"|Open3|proc_open|shell_exec|passthru|create_subprocess_\w+|sys\.process"
    r"|os\.(?:system|popen|exec\w+|posix_spawnp?|spawn\w+)|new Process\b|Process\(\)",
    _BARE_EXEC,
    _BACKTICKS,
)
_JVM_STARTS = r"ProcessBuilder|getRuntime\(|new Process\b|sys\.process"
_JS_STARTS = _starter_re(
    r"""child_process|execa|cross-spawn|shelljs|tinyexec|nano-spawn|node-pty|zx(?=["'/])"""
    r"|new Deno\.Command"
)
_C_STARTS = _starter_re(r"subprocess|CreateProcess\w*", _BARE_EXEC)
_STARTS_BY_LANG = {
    "python": _starter_re(
        r"subprocess|runpy|pexpect|create_subprocess_\w+"
        r"|os\.(?:system|popen|exec\w+|posix_spawnp?|spawn\w+)"
    ),
    **dict.fromkeys(("javascript", "typescript", "tsx", "vue", "svelte"), _JS_STARTS),
    "go": _starter_re(r"exec\.Command|testscript|os\.StartProcess|syscall\.(?:Exec|ForkExec)"),
    "rust": _starter_re(r"Command::new|cargo_bin|CARGO_BIN_EXE|trycmd"),
    "java": _starter_re(_JVM_STARTS),
    "scala": _starter_re(_JVM_STARTS),
    "kotlin": _starter_re(_JVM_STARTS, _BARE_EXEC),
    "csharp": _starter_re(r"Process\.(?:Start|run|start)|ProcessStartInfo|new Process\b"),
    "swift": _starter_re(r"Process\(\)|Process\.(?:run|start)", _BARE_EXEC),
    **dict.fromkeys(("c", "cpp", "objc"), _C_STARTS),
    "php": _starter_re(r"proc_open|shell_exec|passthru|new Process\b", _BARE_EXEC, _BACKTICKS),
    "ruby": _starter_re(
        r"Open3|IO\.popen|Process\.(?:spawn|exec)", r"%x[\(\[{]", _BARE_EXEC, _BACKTICKS
    ),
    "lua": _starter_re(r"os\.(?:execute|exec\w+|system|popen)|io\.popen"),
}

#: Prose, data and expected output: nothing in them runs.
_NOT_CODE_EXTS = frozenset(
    ".md .mdx .rst .txt .adoc .json .yaml .yml .toml .ini .cfg .xml .csv .html .svg .lock "
    ".log .diff .patch .snap .out .stdout .stderr".split()
)

# A string (group 1, kept) or a comment (dropped).
_DOUBLE = r""""{3}[\s\S]*?(?:"{3}|\Z)|"(?:\\.|[^"\\\n])*"?|`[^`]*`?"""
_SINGLE = r"""'{3}[\s\S]*?(?:'{3}|\Z)|'(?:\\.|[^'\\\n])*'?"""
_CHAR = r"""'(?:\\[^'\n]{1,8}|[^'\\\n])'"""  # C-like: a lone `'a` is a Rust lifetime
_SLASHES = r"//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
_C_UNCOMMENT_RE = re.compile(rf"({_DOUBLE}|{_CHAR})|{_SLASHES}")
_UNCOMMENT_RES = {
    "php": re.compile(rf"({_DOUBLE}|{_SINGLE})|{_SLASHES}|#(?!\[)[^\n]*"),
    "ruby": re.compile(
        rf"({_DOUBLE}|{_SINGLE})|^=begin\b[\s\S]*?(?:^=end\b|\Z)|(?<![^\s;])#[^\n]*", re.M
    ),
    "lua": re.compile(rf"""({_DOUBLE}|{_SINGLE})|--\[\[[\s\S]*?(?:\]\]|\Z)|--[^\n]*"""),
    **dict.fromkeys(
        ("c", "cpp", "objc", "java", "kotlin", "scala", "swift", "csharp", "go", "rust"),
        _C_UNCOMMENT_RE,
    ),
}
_PY_PART_RE = re.compile(
    rf"""(?P<long>[rRuUbBfF]{{0,2}}(?:"{{3}}[\s\S]*?(?:"{{3}}|\Z)|'{{3}}[\s\S]*?(?:'{{3}}|\Z)))"""
    rf"""|(?P<comment>#[^\n]*)|{_DOUBLE}|{_SINGLE}|\n|[^\s#"']+"""
)


def _without_comments(lang: str, text: str) -> str:
    """`text` without its comments, and in Python without its doc strings. A language not
    known here keeps all of it."""
    if lang in ("javascript", "typescript", "tsx", "vue", "svelte"):
        return _js_uncomment(text)
    if lang != "python":
        rx = _UNCOMMENT_RES.get(lang)
        return rx.sub(lambda m: m[1] or " ", text) if rx else text
    out: list[str] = []
    end, last, fresh = 0, ":", True  # the last character of code; whether a line just began
    for m in _PY_PART_RE.finditer(text):
        part = m[0]
        # A doc string: a `"""` alone at the start of a file or of a `:` block.
        if m["comment"] or (m["long"] and fresh and last == ":"):
            out.append(text[end : m.start()])
            end = m.end()
        elif part == "\n":
            fresh = True
        else:
            fresh, last = False, part[-1]
    return "".join(out) + text[end:]


_TEST_SUPPORT_RE = re.compile(r"test|spec|e2e", re.I)
_SCRIPT_EXTS = (".sh", ".bash", ".bats", ".ps1", ".bat", ".cmd")
#: What a CMake or Meson test runs, and the programs those build: (name, sources).
_BUILD_ARGS = r"((?:[^()]|\([^()]*\))*)"
_BUILD_TEST_RE = re.compile(rf"\b(?:add_test|test)\s*\({_BUILD_ARGS}\)", re.I)
_BUILD_PROGRAM_RE = re.compile(
    rf"\b(?:add_executable|target_sources)\s*\(\s*\"?([^\s\"()]+)(?![^\s\"()]){_BUILD_ARGS}\)"
    rf"|\b(\w+)\s*=\s*executable\s*\({_BUILD_ARGS}\)",
    re.I,
)
_BUILD_NAME_RE = re.compile(r"\bproject\s*\(\s*\"?([\w.+-]+)", re.I)
_BUILD_SET_RE = re.compile(r"\bset\s*\(\s*(\w+)\s([^()]*)\)", re.I)
#: A program or folder of the tests' own: `unit_tests`, `AppTest`; not `inspector`.
_BUILD_SUPPORT_RE = re.compile(
    r"(?<![A-Za-z])(?i:test\w*|[a-z]+tests|unittest|runtest|specs?|e2e)(?![a-z])"
    r"|(?<=[a-z])(?:Tests?|Specs?)(?![a-z])"
)
#: `check: app` then `./app < in | diff - out`, in a Makefile, and the programs that runs.
_MAKE_TEST_RE = re.compile(r"(?m)^(?:test|check)[\w.-]*[ \t]*:[^\n]*((?:\n\t[^\n]*)*)")
_MAKE_RUN_RE = re.compile(
    r"(?<![\w.)}])(?:\./|\$[({]\w+[)}]/)([\w./-]+)|\n\t[@-]?\$[({](\w*(?:PROG|BIN|EXE|APP|TARGET)\w*)[)}]"
)


def _build_tests(root: Any, files: list[str], mains: set[str]) -> list[str]:
    """The build files whose tests run a program with its `main` in one of `mains`, and the
    scripts those tests run that start one."""
    found: list[str] = []
    texts: dict[str, str] = {}
    for f in files:
        base = f.rpartition("/")[2].lower()
        if base in ("makefile", "gnumakefile") or base.endswith(".mk"):
            for recipe in _MAKE_TEST_RE.findall(_source(root, f) or ""):
                if any(
                    not _BUILD_SUPPORT_RE.search(a or b) for a, b in _MAKE_RUN_RE.findall(recipe)
                ):
                    found.append(f)
        elif base in ("cmakelists.txt", "meson.build") or base.endswith(".cmake"):
            texts[f] = re.sub(r"#[^\n]*", "", _source(root, f) or "")

    def settings(*texts: str) -> dict[str, str]:
        """The variables with one plain value in all of `texts`."""
        found: dict[str, set[str]] = defaultdict(set)
        for text in texts:
            found["PROJECT_NAME"].update(_BUILD_NAME_RE.findall(text))
            for var, value in _BUILD_SET_RE.findall(text):
                found[var].add(re.sub(r"\s+(?:PARENT_SCOPE|CACHE\s.*)", "", value).strip('" \t\n'))
        one = {var: min(v) for var, v in found.items() if len(v) == 1}
        return {var: v for var, v in one.items() if re.fullmatch(r"[\w.+-]+", v)}

    shared = settings(*texts.values())
    programs: dict[str, list[str]] = defaultdict(list)  # name -> sources, not of the tests
    names: set[str] = set()
    commands: list[tuple[str, str]] = []  # (build file, what a test runs)
    for f, text in texts.items():
        known = {**shared, **settings(text)}

        def plain(words: str, known: dict[str, str] = known) -> str:
            for var, value in known.items():
                words = words.replace(f"${{{var}}}", value)
            return words

        # The sources keep their variables: `list(APPEND SRCS main.cc)` may add to one.
        for name, sources, meson, more in _BUILD_PROGRAM_RE.findall(text):
            name = plain(name or meson)
            names.add(name)
            if not _BUILD_SUPPORT_RE.search(f"{f} {name}"):
                programs[name].append(sources + more)
        commands += [(f, plain(command)) for command in _BUILD_TEST_RE.findall(text)]
    tested: dict[str, str] = {}  # a word of a test's command -> its build file
    # Who runs a program named by a variable, or one no build file here names.
    hidden = unnamed = ""
    set_here = [x for text in texts.values() for x in _BUILD_SET_RE.findall(text)]
    ours = {var for var, _ in set_here}
    # `set(PYTHON_EXECUTABLE ${Python3_EXECUTABLE})` renames a found tool, no program of ours.
    tool = re.compile(r"[\s\"']*\$\{(\w+_EXECUTABLE)\}")
    ours = {v for v, value in set_here if not (m := tool.match(value)) or m[1] in ours}
    for f, command in commands:
        words = _build_command(command, ours)
        tested.update((w, f) for w in words)
        if words and words[0] not in names:
            unnamed = f
            if any(w[0] == "$" and w not in names for w in words):
                hidden = f
    for name, parts in programs.items():
        by = tested.get(name) or hidden or (unnamed if "$" in name else "")
        sources = " ".join(parts)
        files_built = set(re.findall(r"[\w.+-]+\.(?:c|cc|cpp|cxx|m|mm)\b", sources))
        if by and (files_built & mains or not files_built or "$" in sources):
            found.append(by)
    scripts = (f for f in files if f.rpartition("/")[2] in tested)
    return found + [f for f in scripts if _starts_program(root, f)]


def _build_command(arguments: str, ours: set[str]) -> list[str]:
    """What an `add_test` or Meson `test` runs, the program first: `$<TARGET_FILE:app>` and
    `${BIN}/app` as `app`. A folder or a found tool (`${Python3_EXECUTABLE}`, not one of the
    variables `ours` that a build file sets) is no program."""
    _, new_form, command = arguments.partition("COMMAND")
    if new_form:
        command = re.split(r"\b(?:WORKING_DIRECTORY|CONFIGURATIONS)\b", command)[0]
    else:  # after the test's name
        command = re.sub(r"\A\s*(?:'[^']*'|\"[^\"]*\"|\S+)", "", arguments)
    command = re.sub(r"\$<TARGET_FILE\w*:([^<>]*)>", r" \1 ", command)
    command = re.sub(
        r"\$\{(?:CMAKE_\w*|\w+_DIR|(\w+_EXECUTABLE))\}",
        lambda m: m[0] if m[1] in ours else "",
        command,
    )
    words = (w.rpartition("/")[2] for w in re.split(r"[\s\"',;()\[\]]+", command))
    return [w for w in words if w and w[0] != "-"]


def _starts_program(root: Any, path: str) -> bool:
    """Whether `path` is a script, or code (not comments) that starts another program."""
    if path.endswith(_SCRIPT_EXTS):
        return True
    suffix = Path(path).suffix.lower()
    if suffix in _NOT_CODE_EXTS:
        return False
    lang = EXT_LANG.get(suffix, "")
    rx = _STARTS_BY_LANG.get(lang, _STARTS_PROGRAM_RE)
    text = _source(root, path) or ""
    # Searched twice so that the many files with no such word cost one pass.
    return bool(rx.search(text)) and bool(rx.search(_without_comments(lang, text)))


def _program_doubts(index: Any, walk: _TestWalk, reached: set[str], root: Any) -> list[_Doubt]:
    """A test that starts the built program runs `main`, and no edge says so: what starts one."""
    scripts = "\n".join(_source(root, f) or "" for f in ("pyproject.toml", "setup.cfg", "setup.py"))
    mains = []
    for nid in sorted(reached):
        name, path = str((index.store.node(nid) or {}).get("name") or ""), walk._path_of(nid)
        module = Path(path).parent.name if path.endswith("/__init__.py") else Path(path).stem
        if name.lower() == "main" or (
            path.endswith(".py")
            and name in scripts  # a compiled pattern for each reached name took seconds
            and re.search(rf"\b{re.escape(module)}\s*:\s*{re.escape(name)}\b", scripts)
        ):
            if not walk._test_like(path):
                mains.append(nid)
    mains += [f"file:{f}" for f in sorted(walk.started)]
    if not mains:
        return []
    files = sorted({str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()})
    main_files = {walk._path_of(n) or n.removeprefix("file:") for n in mains}

    def evidence() -> Iterator[str]:
        tests = {f for f in files if walk._test_like(f)}
        yield from (
            f
            for f in files
            if (f in tests or _TEST_SUPPORT_RE.search(f)) and _starts_program(root, f)
        )
        yield from _build_tests(root, files, {f.rpartition("/")[2] for f in main_files})
        # A helper of the tests that the program itself does not use: `harness/run.go`.
        uses: dict[str, set[str]] = defaultdict(set)
        for e in index.edges:
            if e.get("type") in (*_WALKED_EDGE_TYPES, "IMPORTS"):
                uses[_file_of(e.get("src"))].add(_file_of(e.get("dst")))
        helpers = _reachable(uses, tests) - _reachable(uses, main_files) - tests
        yield from (f for f in sorted(helpers) if _starts_program(root, f))

    if not (starters := list(dict.fromkeys(evidence()))):
        return []
    note = (
        f"the change reaches a program's entry point ({', '.join(_format_sym(n) for n in mains[:5])}), "
        f"and tests here start programs ({', '.join(starters[:5])}); a test that runs the built "
        "program has no edge to its code"
    )
    return [(note, set(starters))]


def _file_of(nid: Any) -> str:
    return str(nid or "").partition(":")[2].partition("::")[0].replace("\\", "/")


def _reachable(graph: dict[str, set[str]], start: set[str]) -> set[str]:
    seen, queue = set(start), [*start]
    while queue:
        new = graph.get(queue.pop(), set()) - seen
        seen |= new
        queue += new
    return seen


_DOUBLE_QUOTED_RE = re.compile(r'"(?:\\.|[^"\\\n])*"')
_EITHER_QUOTED_RE = re.compile(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""")
#: What stands before a name where it is declared and not used: `fun put`, `class Put`, and a
#: typed `void put(K k) {`, `Status Put(const Slice& k);`, but not `return put(k);`.
_DECLARATION = (
    r"(?<![\w$])(?:fun|func|fn|def|function|class|struct|interface|trait|record|enum|object|protocol)"
    r"[ \t]+(?:<[^<>\n]*>[ \t]*)?(?:[\w$]+(?:\.|::))*{0}(?![\w$])"
    r"|(?<![\w$.>])(?!(?:return|new|else|throw|await|yield|case|delete|co_\w+|goto|do|in|try|assert)\b)"
    r"[A-Za-z_][\w$]*(?:<[^<>;(){{}}]*(?:<[^<>;(){{}}]*>[^<>;(){{}}]*)*>|\[\])*"
    r"(?:[ \t]+|[*&]+[ \t]+|[ \t]+[*&]+)(?:[\w$]+::)*{0}(?=[ \t]*\((?:[^()]|\([^()]*\))*\)\s*"
    r"(?:(?:const|noexcept|override|final)\b\s*)*(?:throws\s+[\w.,\s]+)?(?:[{{;:]|=>))"
)


def _mentionable(lang: str, code: str) -> str:
    """`code` without what says a name and cannot use it: comments, and strings of several
    words. A string that is one word (`"put"`) may name code by reflection."""
    strings = _EITHER_QUOTED_RE if lang == "php" else _DOUBLE_QUOTED_RE
    return strings.sub(lambda m: '""' if " " in m[0] else m[0], _without_comments(lang, code))


def _unbound(walk: _TestWalk, user: str, code: str, words: tuple[str, ...]) -> bool:
    """Whether `user` says one of `words` more often than it declares it or the graph binds it
    to a symbol: what is left is a use the resolver could not bind."""
    for word in words:
        if not (said := len(re.findall(rf"(?<![\w$]){re.escape(word)}(?![\w$])", code))):
            continue
        declared = len(re.findall(_DECLARATION.format(re.escape(word)), code))
        if said > declared + walk.bound[user, word]:
            return True
    return False


def _named_by(index: Any, walk: _TestWalk, node: Record, words: tuple[str, ...]) -> str | None:
    """The code outside the walk that names one of `words` (`node`, its class), if any does."""
    rx = re.compile(r"\b(?:" + "|".join(map(re.escape, words)) + r")\b")
    nid, name = str(node["id"]), str(node["name"])
    in_c = node.get("lang") in _C_LANGS
    langs = _C_LANGS if in_c else (node.get("lang"),)
    first, last = node.get("start_line") or 0, node.get("end_line") or 0
    uses = [_call_re((name,), in_c=in_c), _value_ref_re(node, local=True), *walk.bare_uses(node)]

    def used_in(code: str) -> bool:
        code = _mentionable(str(node.get("lang")), code)
        code = _without_declarations(code, walk._path_of(nid), (name,))
        return any(_value_line(r, code, (name,), walk._path_of(nid)) for r in uses if r)

    for f, chunks in walk.by_path.items():
        if not walk.names_in(f, words):
            continue
        for c in chunks:
            user = str(c.get("node_id") or "")
            holder = index.store.node(user) or {}
            if user[:4] != "sym:" or user in walk.visited or holder.get("lang") not in langs:
                continue
            if holder.get("kind") in ("namespace", "module"):
                continue  # what is in it has its own chunk, or is module code
            text = _code_of(str(c.get("text") or ""))
            if f == walk._path_of(nid) and (
                (holder.get("start_line") or 0) <= first <= last <= (holder.get("end_line") or 0)
            ):  # its own class names it by defining it
                if used_in(_class_level_code(_body(walk.root, holder) or text, f)[0]):
                    return _format_sym(user)
            elif rx.search(text):
                code = _mentionable(str(holder.get("lang")), text)
                if _unbound(walk, user, _without_declarations(code, f, words), words):
                    return _format_sym(user)
        if EXT_LANG.get(Path(f).suffix.lower()) in langs and used_in(
            walk.module_code(walk.root, f)
        ):
            return f
    return None


def _unlinked_reasons(index: Any, walk: _TestWalk) -> list[str]:
    """Where the walk ended at a function nothing links to, while other code names it or its
    class: a macro, reflection, a form of use this module does not know. Only for the languages
    whose selection was not compared with test coverage; it runs last, as it adds nothing to a
    selection already marked incomplete."""
    langs = {*_TYPE_USE, "rust", "objc"}

    def linked(nid: str) -> bool:
        return any(
            e.get("type") in _WALKED_EDGE_TYPES and e.get("src") != nid
            for e in walk.reverse_edges.get(nid, ())
        )

    found: list[str] = []
    for nid in sorted(walk.visited):
        node = index.store.node(nid) or {}
        lang, name = str(node.get("lang") or ""), str(node.get("name") or "")
        if (
            len(found) == 5
            or lang not in langs
            or node.get("kind") not in ("function", "method")
            or walk._test_like(walk._path_of(nid))
        ):
            continue
        in_c, plain = lang in _C_LANGS, re.fullmatch(r"\w+", name) is not None
        # Not a namespace: `leveldb.operator!=` is a free function.
        owners = walk._definitions(nid.rpartition(".")[0], lang, 1)
        cls = next(filter(walk._is_class, owners), "")
        words = [name]
        if in_c and name in walk.macro_words:
            found.append(f"{_format_sym(nid)} in a #define")
            continue
        if linked(nid) or (
            # A constructor, or an operator: followed through its class.
            cls
            and (cls in walk.built or not plain)
            and (linked(cls) or walk.type_users(cls) - {nid})
        ):
            continue
        if not plain and not cls:  # a free `operator==`
            found.append(_format_sym(nid))
            continue
        if cls and (cls in walk.built or not (in_c or linked(cls))):
            words.append(str((index.store.node(cls) or {}).get("name")))
        if user := _named_by(index, walk, node, tuple(words)):
            found.append(f"{_format_sym(nid)} in {user}")
    if not found:
        return []
    return [
        f"code the graph has no link to names function(s) reached or their class ({', '.join(found)})"
    ]


def _object_members(walk: _TestWalk) -> list[str]:
    """Reached JS/TS functions written in an object literal (`{ up: (t) => t }`, `{ up(t) {} }`)
    that no code but a test surely calls: a table of handlers is looked up by a key."""
    out = []
    for nid in walk.visited:
        node = walk.index.store.node(nid) or {}
        name, path = str(node.get("name") or ""), walk._path_of(nid)
        if (
            path.endswith((*_JS_SOURCE_EXTS, ".vue", ".svelte"))
            and node.get("kind") in ("function", "method")
            and "." not in str(node.get("qualname") or "")
            and re.match(
                rf"\s*(?:{re.escape(name)}\s*:|(?:async\s+)?\*?{re.escape(name)}\s*\()",
                str(node.get("signature") or ""),
            )
            and not walk._test_like(path)
            and not walk._has_code_caller(nid)
        ):
            out.append(nid)
    return sorted(out)


#: Not the name in `patch("app.x.send")` or `setattr("app.x.send", f)`, which replace it.
_PY_DOTTED_RE = re.compile(r"(?<!patch\()(?<!attr\()['\"](\w+(?:\.\w+)*[.:]\w+)['\"]")


def _named_by_path(walk: _TestWalk) -> dict[str, set[str]]:
    """Reached Python functions and classes -> the files with a string naming them by path
    (`HANDLER = "app.handlers.handle"`), for a framework to load."""
    paths: dict[str, list[tuple[str, str]]] = defaultdict(list)  # last name -> (path, symbol)
    for nid in walk.visited:
        file, _, qual = nid.removeprefix("sym:").partition("::")
        if file.endswith(".py") and qual and "." not in qual and not walk._test_like(file):
            module = file[:-3].removesuffix("/__init__").replace("/", ".")
            paths[qual].append((f".{module}.{qual}", nid))
    out: dict[str, set[str]] = defaultdict(set)
    for file in walk.by_path if paths else ():
        if file.endswith(".py"):
            for said in set(_PY_DOTTED_RE.findall(_source(walk.root, file) or "")):
                said = said.replace(":", ".")
                for path, nid in paths.get(said.rpartition(".")[2], ()):
                    if path.endswith(f".{said}"):
                        out[nid].add(file)
    return out


#: The body of an interface, which may hold `interface{}` or `struct{}`.
_GO_INTERFACE_RE = re.compile(r"\binterface\s*\{((?:[^{}]|\{[^{}]*\})+)\}")


def _go_interface_calls(walk: _TestWalk) -> dict[str, set[str]]:
    """Reached Go methods an interface may name -> the files that call one of that name of
    another type. The graph links `s.Area()` to the types of the caller's package,
    and `s` may hold one of any other."""
    reached: dict[str, list[str]] = defaultdict(list)
    others: list[tuple[str, str]] = []
    for node in walk.index.nodes.values():
        nid, name, path = str(node.get("id")), str(node.get("name") or ""), str(node.get("path"))
        if node.get("kind") == "method" and path.endswith(".go"):
            if nid in walk.visited:
                reached[name].append(nid)
            else:
                others.append((name, nid))
    held = {*_GO_STDLIB_METHODS}
    for f in walk.by_path if reached and others else ():
        if f.endswith(".go"):
            for body in _GO_INTERFACE_RE.findall(_source(walk.root, f) or ""):
                held.update(re.findall(r"(\w+)\s*\(", body))
    out: dict[str, set[str]] = defaultdict(set)
    for name, other in others:
        if name in held and name in reached:
            for e in walk.reverse_edges.get(other, ()):
                if e.get("type") in _CALLER_EDGES and str(e.get("src")) not in walk.visited:
                    for nid in reached[name]:
                        out[nid].add(walk._path_of(str(e.get("src"))))
    return out


def _uncalled_doubts(index: Any, walk: _TestWalk) -> list[_Doubt]:
    """Notes for reached code nothing in the graph calls: framework entry points and Go
    function values (whose same-package tests are selected by name)."""
    doubts: list[_Doubt] = []

    def doubt(note: str, nids: Iterable[str]) -> None:
        doubts.append((note, {walk._path_of(n) for n in nids}))

    if walk.registered:
        shown = ", ".join(_format_sym(n) for n in sorted(walk.registered)[:5])
        doubt(
            f"{len(walk.registered)} reached function(s) or class(es) are registered with a "
            f"framework, which calls them where the graph cannot see ({shown}); a test that reaches one through a "
            "framework (a test client, a URL, a task queue) is found only if it uses the "
            "code that imports the handler's module",
            walk.registered,
        )
    if uncalled := _uncalled_go_functions(walk):
        walk.tests.update(_go_tests_naming(index, uncalled))
        doubt(
            f"{len(uncalled)} Go function(s) reached have no callers in the graph, or only guessed ones, "
            f"({', '.join(_format_sym(n) for n in uncalled[:5])}); one used as a value "
            "(`RunE: run`, `map[string]func{...}`) has users the call graph cannot see",
            uncalled,
        )
    if members := _object_members(walk):
        doubt(
            f"{len(members)} reached function(s) are members of an object literal "
            f"({', '.join(_format_sym(n) for n in members[:5])}), which `handlers[key]()` "
            "calls with no edge",
            members,
        )
    if named := _named_by_path(walk):
        shown = ", ".join(_format_sym(n) for n in sorted(named)[:5])
        note = f"a string names {len(named)} reached function(s) or class(es) by path ({shown})"
        doubts.append((note, set().union(*named.values())))
    if calls := _go_interface_calls(walk):
        shown = ", ".join(_format_sym(n) for n in sorted(calls)[:5])
        note = f"a call through an interface may run {len(calls)} reached method(s) ({shown})"
        doubts.append((note, set().union(*calls.values())))
    if uncalled := _uncalled_rust_trait_methods(walk):
        doubt(
            f"{len(uncalled)} Rust trait method(s) reached have no certain caller "
            f"({', '.join(_format_sym(n) for n in uncalled[:5])}); a call through the trait "
            "(`{}` formatting, a generic bound, `dyn Trait`) has no edge",
            uncalled,
        )
    return doubts


_PY_DEF_RE = re.compile(r"\bdef (\w+)\(([^)]*)\)")


_PY_HEADER_RE = re.compile(r"(?m)^(?:@|(?:async\s+)?def\b|class\b)[^\n]*")


def _runs_reached_code(walk: _TestWalk, conftest: str, edited: Iterable[str]) -> bool:
    """Whether the module code of `conftest` (`STATE = connect()`), which runs for every test
    below it, uses reached code or what it imports from a reached or edited file."""
    known = {walk._name(n) for n in walk.visited}
    for path in {*edited, *(walk._path_of(n) for n in walk.visited)}:
        parts = path.replace("\\", "/").removesuffix("/__init__.py").rsplit("/", 1)
        known.add(parts[-1].partition(".")[0])
    src = _source(walk.root, conftest) or ""
    imports = [{*_WORD_RE.findall(m[0])} for m in _PY_BINDS_RE.finditer(src)]
    used = known.union(*(words for words in imports if words & known)) - {"import", "from", "as"}
    code = _PY_BINDS_RE.sub("", _PY_HEADER_RE.sub("", walk.module_code(walk.root, conftest)))
    return not used.isdisjoint(_WORD_RE.findall(code))


def _fixture_users(
    walk: _TestWalk, conftests: Iterable[str], edited: Iterable[str], module_level: set[str]
) -> set[str]:
    """The test files a reached fixture may serve: those that say its name or that of one built
    on it, that ask for one by a computed name, and every one below the conftest for a hook, an
    `autouse` fixture or code of the module itself (one in `module_level` was edited there)."""
    texts = {
        p: text
        for p in walk.by_path
        if p.endswith(".py")
        and (((text := _source(walk.root, p) or "") and "fixture" in text) or walk._test_like(p))
    }
    said = {p: frozenset(_WORD_RE.findall(text)) for p, text in texts.items()}
    names = {walk._name(n) for n in walk.visited if walk._path_of(n) in conftests}
    for p in conftests:  # `@pytest.fixture(name="client")`
        names.update(re.findall(r"\bname\s*=\s*['\"](\w+)['\"]", texts.get(p, "")))
    defined = [m for text in texts.values() for m in _PY_DEF_RE.findall(text)]
    while grown := {
        name for name, args in defined if name not in names and names & {*_WORD_RE.findall(args)}
    }:
        names |= grown
    hook = any(n.startswith("pytest_") for n in names)
    everywhere = {
        p.removesuffix("conftest.py") if p.endswith("conftest.py") else ""
        for p, words in said.items()
        if (p in conftests and (hook or p in module_level or _runs_reached_code(walk, p, edited)))
        or ("autouse" in words and names & words)
        or ("getfixturevalue" in words and p.endswith("conftest.py"))
    }
    if names & {*_WORD_RE.findall(str(pytest_options(walk.root).get("usefixtures", "")))}:
        everywhere.add("")
    return {
        p
        for p, words in said.items()
        if p not in conftests
        and not p.endswith("conftest.py")
        and (names & words or "getfixturevalue" in words or p.startswith(tuple(everywhere)))
    }


def _doctest_modules(walk: _TestWalk, spans: Any) -> set[str]:
    """Changed or reached modules whose doc tests pytest runs."""
    paths = {k.replace("\\", "/") for k in spans}
    paths |= {walk._path_of(n) for n in walk.visited | walk.impacted}
    return {p for p in paths - getattr(spans, "deleted", set()) if walk.doctests(p)}


def _unread_test_reasons(
    index: Any,
    walk: _TestWalk,
    near: set[str],
    spans: Any,
    unused_values: list[str],
    root: Any,
) -> list[str]:
    """Tests the selection cannot see: macro bodies, unused values, custom JS patterns."""
    reasons: list[str] = []
    if macros := _rust_macro_tests(index, walk, near, spans, root):
        reasons.append(
            f"{', '.join(macros[:5])} holds `proptest!`/`quickcheck!` tests with no symbol to "
            "walk, which a file list cannot select"
        )
    if unused_values:
        reasons.append(
            f"no user was found for the changed package-level name(s) "
            f"{', '.join(unused_values[:5])}; files sharing the namespace read them without "
            "an import"
        )
    if configs := _custom_js_matchers(root, spans):
        reasons.append(
            f"{', '.join(configs[:5])} sets its own jest/vitest test patterns, which are not "
            "read, so tests it names may be missing"
        )
    return reasons


#: A class or method Spring builds into its context.
_SPRING_BEAN_RE = re.compile(
    r"@(?:[\w.]+\.)?(?:Component|Service|Repository|Configuration|Controller|RestController"
    r"|ControllerAdvice|RestControllerAdvice|Bean)\b"
)
#: A test that loads an application context: it runs beans it never names.
_SPRING_TEST_RE = re.compile(
    r"@(?:[\w.]+\.)?(?:SpringBootTest|ContextConfiguration|SpringJUnitConfig|SpringJUnitWebConfig"
    r"|WebMvcTest|WebFluxTest|DataJpaTest|JdbcTest|JsonTest|RestClientTest)\b"
)
_SPRING_SHARED_RE = re.compile(r"\babstract\s+class\b|@interface\b|\bannotation\s+class\b")


def _spring_context_tests(index: Any, walk: _TestWalk, spans: Any, root: Any) -> list[str]:
    """Select the context tests when a changed or reached JVM file declares a bean."""
    reached = {p.replace("\\", "/") for p in spans}
    reached |= {walk._path_of(n) for n in walk.visited | walk.impacted}
    if not any(
        p.endswith((".java", ".kt"))
        and "src/test/" not in p
        and _SPRING_BEAN_RE.search(_source(root, p) or "")
        for p in reached
    ):
        return []
    shared = []
    for f in {str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}:
        if not f.endswith((".java", ".kt")) or not walk._test_like(f):
            continue
        src = _source(root, f) or ""
        if _SPRING_TEST_RE.search(src):
            walk.record_test_path(f)
            if _SPRING_SHARED_RE.search(src):
                shared.append(f)
    if not shared:
        return []
    return [
        f"a changed Spring bean is loaded by the context declared in {', '.join(sorted(shared)[:5])}, "
        "and the tests inheriting that base class or annotation may be missing"
    ]


def _repo_files(root: Any) -> list[str]:
    """Every file of the checkout, indexed or not."""
    from .discovery import _git_files, _walk_files
    from .parse import DEFAULT_SKIP_DIRS

    base = Path(root or ".").resolve()
    files = _git_files(base)
    if files is None:
        files = _walk_files(base, skip_dirs=set(DEFAULT_SKIP_DIRS))
    return [p.relative_to(base).as_posix() for p in files if p.is_relative_to(base)]


def _select_unindexed_tests(index: Any, walk: _TestWalk, spans: Any, root: Any) -> None:
    """A test file on disk that the index does not hold (secret-named, filtered out, too
    large) may exercise anything in its language: select it."""

    def family(path: str) -> str:
        lang = EXT_LANG.get(Path(path).suffix.lower(), "")
        return "javascript" if lang in ("typescript", "tsx") else lang

    changed = {family(p) for p in spans} - {""}
    if not changed or root is None:  # no known checkout: the cwd is not it
        return
    for f in _repo_files(root):
        if (
            family(f) in changed
            # By its own name: a helper or fixture under `tests/` is not run.
            and (is_test_path(f.rpartition("/")[2]) or _runner_collects(f))
            and index.store.node(f"file:{f}") is None
            and Path(root or ".", f).is_file()
        ):
            walk.record_test_path(f)


def _excluded_tests(index: Any, root: Any) -> list[str]:
    """Test files the build's own filters kept out of the index."""
    from .discovery import matches_any

    include, exclude, dirs = _build_filters(index.dir)
    if not (include or exclude or dirs):
        return []
    out = sorted(
        f
        for f in _repo_files(root)
        if (is_test_path(f) or _runner_collects(f))
        and f"file:{f}" not in index.nodes  # an include rescued it from an excluded folder
        and (f.endswith(".bats") or _looks_like_code(f))
        and (
            (include and not matches_any(f, include))
            or matches_any(f, exclude)
            or set(f.split("/")[:-1]) & set(dirs)
        )
    )
    if not out:
        return []
    return [
        f"the index was built without {len(out)} test file(s) ({', '.join(out[:5])}), "
        "so whether they exercise the change is unknown"
    ]


def _bats_tests(walk: _TestWalk, spans: Any, module_level: set[str], root: Any) -> list[str]:
    """Select the bats tests naming a shell script whose top-level code changed: `run
    ./deploy.sh` leaves no edge."""
    scripts = [
        p
        for p in (k.replace("\\", "/") for k in spans)
        if (p in module_level or p not in walk.has_symbols)
        and (
            p.endswith((".sh", ".bash"))
            or re.match(r"#!.*\b(?:ba)?sh\b", _source(root, p) or "") is not None
        )
    ]
    if not scripts:
        return []
    files = _repo_files(root)
    bats = [f for f in files if f.endswith(".bats")]
    if not bats:
        return []
    unsure = []
    for script in scripts:
        rx = re.compile(rf"(?<![\w.-]){re.escape(script.rpartition('/')[2])}(?![\w.-])")
        named = [f for f in bats if rx.search(_source(root, f) or "")]
        walk.tests.update(named)
        # Another script running it is a path no name match in a bats file shows.
        if not named or any(
            f != script and f.endswith((".sh", ".bash")) and rx.search(_source(root, f) or "")
            for f in files
        ):
            unsure.append(script)
    if not unsure:
        return []
    return [
        f"top-level shell code changed ({', '.join(unsure[:5])}) and the bats tests running "
        "it, directly or through another script, cannot all be told apart"
    ]


_C_SOURCE_EXTS = (".c", ".cc", ".cpp", ".cxx")
#: Lines that define nothing another file could read.
_C_INERT_RE = re.compile(
    r"\s*(?:$|//|/\*|\*|#|using\b|namespace\b|extern\s+\"C\"|[{}();]*\s*(?://.*)?$)"
)


def _c_global_reasons(index: Any, spans: Any, module_level: set[str], root: Any) -> list[str]:
    """A C/C++ file-scope value changed: code reads it through a header, with no edge."""
    changed = []
    for rel, line_spans in spans.items():
        path = rel.replace("\\", "/")
        if path not in module_level or not path.endswith(_C_SOURCE_EXTS):
            continue
        inside = {
            i
            for n in index.nodes.values()
            if n.get("type") == "symbol"
            and n.get("kind") != "namespace"
            and str(n.get("path") or "").replace("\\", "/") == path
            for i in range(int(n.get("start_line") or 0), int(n.get("end_line") or -1) + 1)
        }
        for i, ln in enumerate((_source(root, path) or "").splitlines(), 1):
            if i in inside or _C_INERT_RE.match(ln):
                continue
            if line_spans:
                hit = any(a <= i <= b for a, b in line_spans)
            else:  # a whole-file span: only a file that defines a value at all
                hit = not ln[0].isspace() and "=" in ln
            if hit:
                changed.append(path)
                break
    if not changed or root is None:  # no known checkout: the cwd is not it
        return []
    return [
        f"file-scope code changed in {', '.join(sorted(changed)[:5])}; a global or constant "
        "there is read through a header with no call edge, so its tests may be missing"
    ]


def _framework_reasons(
    index: Any, walk: _TestWalk, spans: Any, module_level: set[str], root: Any
) -> list[str]:
    """Tests a framework or runner reaches with no edge: selected where they can be told."""
    reasons = _spring_context_tests(index, walk, spans, root)
    reasons += _bats_tests(walk, spans, module_level, root)
    reasons += _c_global_reasons(index, spans, module_level, root)
    reasons += _excluded_tests(index, root)
    _select_unindexed_tests(index, walk, spans, root)
    if walk.surefire_skipped:
        shown = ", ".join(sorted(walk.surefire_skipped)[:5])
        reasons.append(
            f"{len(walk.surefire_skipped)} reached file(s) with @Test in a test source set do not "
            f"match Surefire's default names and were left out ({shown})"
        )
    return reasons


def _walk_held_values(
    index: Any,
    walk: _TestWalk,
    spans: Any,
    modified: set[str],
    near: set[str],
    root: Any,
    max_hops: int,
) -> tuple[list[_Doubt], list[str]]:
    """Walk on from the code holding a reached function, class or attribute as a value,
    until nothing new is found. Returns (doubts, unexpanded frontier)."""
    frontier: list[str] = []
    attr_users = _edited_attr_readers(index, walk, spans, modified, root)
    held: set[str] = set()  # modules whose importers were walked
    others: set[str] = set()  # those some other reader holds a value in
    pending, looked = near, set(near)
    deep: set[str] = set()  # reached functions with a caller, which may be held as well
    for _ in range(max_hops + 1):
        raw = _value_users(index, walk, pending | deep, root, looked)
        other, attr_users = attr_users, set()
        other |= _load_time_members(index, pending, root)
        other |= _class_attr_readers(index, walk, pending, root, spans, modified)
        other |= _dynamic_importers(index, pending)
        other |= _js_dynamic_importers(walk, pending, root)
        others |= {u.removeprefix("file:") for u in other if u.startswith("file:")}
        raw |= other
        if users := {u for u in raw if u.startswith("file:")} | (raw - walk.visited):
            # Module code holds it (`HANDLERS = {"up": fmt}`): what imports that file reads it.
            files = {u.removeprefix("file:") for u in users if u.startswith("file:")}
            for f in [f for f in files if walk._test_like(f)]:
                walk.record_test_path(f)  # a test's own module code: the test file itself
            users |= _holder_readers(index, walk, {f for f in files if f.endswith("conftest.py")})
            files -= {f for f in files if walk._test_sink(f)}
            users -= {f"file:{f}" for f in files}
            files -= held
            held |= files
            users |= _importer_symbols(index, walk, files) | _holder_readers(index, walk, files)
            for f in files:
                walk.note_test_importers(f)
            users -= walk.visited
            for u in users:  # `CliRunner().invoke(cli)` in a test: the user is the test
                if walk._test_like(u_path := walk._path_of(u)):
                    walk.record_test_path(u_path)
            walk.impacted |= users
            frontier += walk.run(users, max_hops)
        new = {
            n
            for n in walk.visited - looked
            if n.startswith("sym:") and not walk._test_like(walk._path_of(n))
        }
        # Where the walk stopped for want of a caller, the code is held as a value
        # (`callback=handle_help`, `formatter_class = HelpFormatter`): look again.
        pending = {n for n in new if not walk._has_code_caller(n)}
        deep = {n for n in new - pending if walk._is_function(n)}
        if not pending | deep:
            break
        looked |= pending | deep
    else:
        frontier += sorted(pending | deep)  # still finding holders: flag the walk as unfinished
    # A module that only exports the function by its name holds nothing to warn about.
    shown = held - (walk.exports - walk.holds - others)
    if not shown:
        return [], frontier
    return [
        (
            f"{len(shown)} module(s) hold an edited function in a module-level value "
            f"({', '.join(sorted(shown)[:5])}); every importer of them was walked",
            shown,
        )
    ], frontier


def find_affected_tests(
    index_or_dir: Any,
    *,
    base_commit: str | None = None,
    repo_path: str | Path | None = None,
    modified_files: Iterable[str] | None = None,
    modified_spans: dict[str, list[tuple[int, int]]] | None = None,
    old_index_dir: str | Path | None = None,
    max_hops: int = 100,
    min_confidence: float = 0.0,
    follow_shadowed_builtins: bool = False,
) -> dict[str, Any]:
    """Identify modified symbols, impacted callers, and the tests that cover them.

    **Tuned for recall.** An extra test costs CI seconds; a missed one makes a
    green run on unexercised code. So `min_confidence` defaults to 0.0: an
    ambiguous call (confidence `1/n`) is a candidate call and is followed, as
    are `untyped_receiver` edges. A `min_confidence > 0` narrows the walk and is
    reported in `pruned_low_confidence`.

    In Python, JavaScript/TypeScript and Go, a CALLS edge that almost certainly
    ran the builtin of the same name is dropped and counted in
    `shadowed_builtin_skipped`; `follow_shadowed_builtins=True` keeps them for
    code that really defines its own `len`.

    A reached `conftest.py` is reported in `conftests_reached`, never in
    `affected_tests`, which stays a list a caller can pass to `pytest` (#513).

    A call capped at `max_call_candidates` may have dropped the edge to a
    modified method; its callers are walked when a modified symbol shares the
    capped call's name.

    Whenever the subset is not provably complete (no diff source, frontier left
    at `max_hops`, pruned or skipped edges, invisible fixture consumers, a
    changed file outside the index, an index whose own build was cut, two
    indexes without per-file hashes to compare) `truncated` is True and
    `incomplete_reason` says why; a CI caller should then run the full suite.
    A step the walk could not follow counts only where it may have cost a test
    (`Loaders`).
    """
    from .loaders import Loaders
    from .query import Index
    from .runner_config import config_reasons, custom_tests, spawn_links

    for cached in _FILE_CACHES:  # the files may have changed since the last run
        cached.cache_clear()
    index = index_or_dir if isinstance(index_or_dir, Index) else Index(index_or_dir)
    spans = _spans_to_check(
        index, base_commit, repo_path, modified_files, modified_spans, old_index_dir
    )
    spans = _drop_index_output(spans, index.dir, repo_path)

    walk = _TestWalk(index, min_confidence, follow_shadowed_builtins)
    walk.root = repo_path or index.repo_root
    pytest_options.cache_clear()
    walk.custom_tests, pattern_reasons = custom_tests(spans, walk.root)
    walk.rspec_requires = _rspec_requires(repo_path or index.repo_root)
    walk.pytest_relaxed = bool(
        pytest_python_files(repo_path or index.repo_root)
    ) and _uses_pytest_relaxed(repo_path or index.repo_root)
    spawn_links(index, walk, walk.root)  # once what counts as a test is settled
    for rel_path in spans:
        rel_norm = rel_path.replace("\\", "/")
        # Data under `tests/` is no test to start: it falls to the untraceable files.
        # A test the index has not seen yet (a PR adding it) is one, if it is code.
        if (
            walk.is_test_path(rel_norm)
            or rel_norm in walk.custom_tests
            or _annotated_java_test(walk.root, rel_norm)
        ) and (
            _is_code_file(index, rel_norm)
            or (f"file:{rel_norm}" not in index.nodes and _looks_like_code(rel_norm))
        ):
            walk.record_test_path(rel_norm)
    modified_sym_ids, module_level = _modified_symbols(index, spans, walk.reverse_edges)
    removed = {  # a deleted file's definitions have the deleted-file note
        p: v
        for p, v in getattr(spans, "removed_defs", {}).items()
        if p not in getattr(spans, "deleted", ())
    }
    removed_at = getattr(spans, "removed_at", {})
    gone = _seed_removed_defs(
        index, walk, removed, removed_at, modified_sym_ids, repo_path or index.repo_root
    )
    importers = _importer_symbols(index, walk, module_level) - modified_sym_ids
    importers |= _trait_impl_users(index, modified_sym_ids) - modified_sym_ids
    importers |= _mocked_module_users(index, walk, spans) - modified_sym_ids
    importers |= _type_users(index, walk, modified_sym_ids, repo_path or index.repo_root)
    value_users, unused_values = _package_value_users(
        index, walk, spans, repo_path or index.repo_root
    )
    importers |= value_users - modified_sym_ids
    walk.impacted |= importers
    frontier = walk.run(modified_sym_ids | importers, max_hops)
    # The edited symbols and their direct callers only, one round: from whatever a long
    # walk reached, a value use fans out over the whole package.
    near = modified_sym_ids | {
        str(e.get("src"))
        for nid in modified_sym_ids
        for e in walk.reverse_edges.get(nid, ())
        if e.get("type") in _CALLER_EDGES
    }
    reasons_early = pattern_reasons
    reasons_early += _alias_imports(index, walk, spans, repo_path or index.repo_root)
    root = repo_path or index.repo_root
    doubts, more = _walk_held_values(index, walk, spans, modified_sym_ids, near, root, max_hops)
    frontier += more
    for rel_path in spans:
        walk.note_test_importers(rel_path.replace("\\", "/"))
        _record_snapshot_test(walk, rel_path.replace("\\", "/"))

    walk.tests.update(_in_source_tests(index, walk, spans))
    # Every handler the walk reached, however far above the edit.
    url_tests, url_reasons = _url_tests(index, walk, walk.visited | near, root)
    for t in _tests_naming_classes(index, walk, near, root) | url_tests:
        walk.record_test_path(t)
    if builders := _go_interface_builders(index, walk, root) - walk.visited:
        for u in builders:
            if walk._test_like(u_path := walk._path_of(u)):
                walk.record_test_path(u_path)
        walk.impacted |= builders
        frontier += walk.run(builders, max_hops)
    walk.tests.update(_rust_mod_users(index, walk))
    walk.tests.update(_go_init_tests(index, walk, spans))
    for t in _package_init_tests(index, walk, module_level):
        walk.record_test_path(t)

    walk.tests.update(_doctest_modules(walk, spans))
    reasons_early += _framework_reasons(index, walk, spans, module_level, root)
    reasons_early += config_reasons(index, walk, spans, root)
    reasons_early += _rust_included_tests(index, walk, spans, root)
    doubts += _protocol_doubts(walk, modified_sym_ids)

    blast_radius = len(walk.visited)
    risk_score = round(min(1.0, len(walk.impacted) * 0.08 + blast_radius * 0.02), 2)
    high_risk = bool(blast_radius >= 20 or len(walk.impacted) >= 8)

    reasons: list[str] = list(getattr(spans, "incomplete", ())) + reasons_early
    if cuts := _build_cuts(index):
        reasons.append(
            f"the index's own build was cut ({', '.join(cuts)}), so code it left out "
            "has no callers or tests to walk"
        )
    deleted: set[str] = getattr(spans, "deleted", set())
    unindexed = sorted(
        p
        for p in (k.replace("\\", "/") for k in spans)
        if not _is_code_file(index, p)
        and p not in deleted
        and p not in walk.tests
        and p not in walk.conftests
        and not (p.endswith(".snap") and "/__snapshots__/" in p)
    )
    if unindexed:
        shown = ", ".join(unindexed[:10]) + (" ..." if len(unindexed) > 10 else "")
        reasons.append(
            f"{len(unindexed)} changed file(s) are not indexed code ({shown}), so "
            "the tests that read them cannot be found"
        )
    if frontier:
        reasons.append(
            f"the reverse walk still had {len(frontier)} node(s) to expand at the "
            f"max_hops={max_hops} limit"
        )
    if walk.unreached(walk.pruned_from):
        reasons.append(
            f"{walk.pruned_low_confidence} ambiguous CALLS edge(s) were pruned by "
            f"min_confidence={min_confidence}"
        )
    inline = sorted(
        n
        for n in walk.impacted | set(modified_sym_ids)
        if walk._path_of(n) not in walk.custom_tests and _inline_test(index, n, root)
    )
    if inline:
        # Rust `#[cfg(test)] mod tests` and the like: a test no file selection runs.
        reasons.append(
            f"{len(inline)} test function(s) live inside source files "
            f"({', '.join(_format_sym(n) for n in inline[:5])}), which a file list cannot select"
        )
    reasons += _unread_test_reasons(index, walk, near, spans, unused_values, root)
    conftests = sorted(walk.conftests)
    if conftests and (notes := walk.fixture_reasons(conftests)):
        served = _fixture_users(walk, walk.conftests, spans, module_level)
        doubts += [(note, served) for note in notes]
    doubts += _uncalled_doubts(index, walk)
    programs = _program_doubts(index, walk, walk.impacted | set(modified_sym_ids), root)
    reasons += _ruby_reasons(spans, walk)
    reasons += _lua_reasons(spans)
    reasons += url_reasons
    reasons += _unreferenced_reasons(index, walk, spans)
    if gone:
        reasons.append(
            f"{len(gone)} deleted definition(s) the index no longer holds "
            f"({', '.join(gone[:5])}); tests naming them were selected by text, and callers "
            "reaching them indirectly are not seen"
        )
    if deleted:
        # The index is of the new tree: a deleted file's symbols, and so the
        # callers and tests that reached them, cannot seed the walk.
        reasons.append(
            f"{len(deleted)} deleted file(s) whose former callers and tests this index "
            "cannot see; run the full suite"
        )

    # Last, as it asks which tests are still left out.
    loaders = Loaders(walk, spans)
    walk.tests |= loaders.callers() | loaders.unbound()
    lost = [(note, loaders.missing(files)) for note, files in doubts]
    # A helper that starts a program, and that no test seems to load, is still a doubt.
    lost += [(note, loaders.loading(frozenset(files)) or None) for note, files in programs]
    if walk.unreached(walk.skipped_from):
        note = (
            f"{walk.shadowed_builtin_skipped} CALLS edge(s) were skipped as calls to a "
            "shadowed builtin or a builtin container method, which is a heuristic"
        )
        lost.append((note, walk.skipped_tests(loaders, max_hops)))
    # The tests a doubt may have cost are cheaper to run than the full suite a reason asks for.
    reasons += [note for note, tests in lost if tests is None]
    walk.tests |= frozenset().union(*(tests or () for _, tests in lost))
    reasons = reasons or _unlinked_reasons(index, walk)
    return {
        "modified_symbols": sorted({_format_sym(nid) for nid in modified_sym_ids}),
        "impacted_callers": sorted({_format_sym(nid) for nid in walk.impacted}),
        # A deleted test file is impact to report, not a test for a runner to start.
        "affected_tests": sorted(walk.tests - deleted),
        "blast_radius_nodes": blast_radius,
        "risk_score": risk_score,
        "high_risk": high_risk,
        "truncated": bool(reasons),
        "incomplete_reason": "; ".join(reasons),
        "shadowed_builtin_skipped": walk.shadowed_builtin_skipped,
        "conftests_reached": conftests,
        # Files changed outside any function or class (an import, a constant, a
        # `{ post: () => ... }` property): every symbol in them counts as modified.
        "module_level_changes": sorted(p for p in module_level if p in walk.has_symbols),
    }


def render_pr_summary_text(result: dict[str, Any]) -> str:
    """Format PR blast radius and affected tests as concise readable text."""
    mod_syms = result.get("modified_symbols", [])
    callers = result.get("impacted_callers", [])
    tests = result.get("affected_tests", [])
    nodes = result.get("blast_radius_nodes", 0)
    risk_score = result.get("risk_score", 0.0)
    high_risk = result.get("high_risk", False)
    risk_label = "High Risk" if high_risk else "Low Risk"

    lines = [
        "PR Semantic Blast Radius:",
        f"  Modified symbols ({len(mod_syms)}):",
        *(f"    + {_reason_text(s)}" for s in mod_syms[:20]),
        *(["    ... and more"] if len(mod_syms) > 20 else []),
        f"  Impacted callers & routes ({len(callers)}):",
        *(f"    + {_reason_text(c)}" for c in callers[:20]),
        *(["    ... and more"] if len(callers) > 20 else []),
        f"  Affected tests ({len(tests)}):",
        *(f"    * {_reason_text(t)}" for t in tests),
        f"  Blast radius nodes: {nodes}",
        f"  Risk assessment: {risk_label} (score: {risk_score:g})",
    ]
    if wide := result.get("module_level_changes"):
        lines.append(
            f"  Note: {', '.join(_reason_text(w) for w in wide[:5])} changed outside any function or class, so every "
            "symbol there counts as modified."
        )
    if result.get("truncated"):
        lines.append(
            "  WARNING: this test selection is incomplete -- "
            f"{_reason_text(result.get('incomplete_reason', ''))}. Run the full suite."
        )
    return "\n".join(lines) + "\n"


def render_pr_summary_markdown(result: dict[str, Any]) -> str:
    """Format PR blast radius as a GitHub Actions markdown step summary card."""
    mod_syms = result.get("modified_symbols", [])
    callers = result.get("impacted_callers", [])
    tests = result.get("affected_tests", [])
    nodes = result.get("blast_radius_nodes", 0)
    high_risk = result.get("high_risk", False)
    risk_label = "🔴 High Risk" if high_risk else "🟢 Low Risk"

    def item(name: str) -> str:
        # Names come from the diff and the checkout: a backtick or newline would
        # end the code span and let the rest render as markdown.
        return f"- `{clean_identifier(name, MAX_QUALNAME_CHARS).replace('`', chr(39))}`"

    lines = [
        "### 🎯 Semantic PR Blast Radius & Test Selection",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| **Directly Modified Symbols** | {len(mod_syms)} |",
        f"| **Impacted Callers & Routes** | {len(callers)} |",
        f"| **Affected Test Files** | {len(tests)} |",
        f"| **Blast Radius Nodes** | {nodes} |",
        f"| **Risk Assessment** | {risk_label} |",
        "",
    ]
    if result.get("truncated"):
        lines += [
            "> [!WARNING]",
            "> **This test selection is incomplete — run the full suite.**  ",
            f"> {_reason_md(result.get('incomplete_reason', ''))}.",
            "",
        ]
    if mod_syms:
        lines.append("#### 📝 Directly Modified Symbols")
        lines += [item(s) for s in mod_syms]
        lines.append("")
    if tests:
        lines.append("#### 🧪 Selected Test Files to Run")
        lines += [item(t) for t in tests]
        lines.append("")
    if callers:
        lines.append("<details><summary><b>Impacted Callers & Routes</b></summary>\n")
        lines += [item(c) for c in callers]
        lines.append("\n</details>\n")
    return "\n".join(lines)


# --- `human/CHANGELOG.md`: a per-push structural diff of the graph.

MAX_ITEMS = 50

INITIAL_MESSAGE = "## Initial build — no previous index to diff against.\n"

# Same edge types as export.write_overview's hub ranking, so a node counted as
# a hub there and a node counted as a "hotspot" here agree with each other.
INDEGREE_EDGE_TYPES = ("IMPORTS", "CALLS")

# A hotspot is a node whose in-degree grew by at least this many since the
# previous build.
HOTSPOT_DELTA = 3


def previous_state(
    outdir: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Snapshot the previous build's nodes/edges, or None if there is none.

    Must be called before `export.dump_all` runs: `dump_all` overwrites
    `agent/nodes.jsonl` and `agent/edges.jsonl` with the *new* build's data,
    and by the time this function's return value is used the on-disk files no
    longer hold what it needs to read.

    Returns:
        `(prev_nodes, prev_edges)` read from `agent/nodes.jsonl` and
        `agent/edges.jsonl`, or None when either file is missing or
        unreadable -- the "no previous build" case, which callers must render
        as `INITIAL_MESSAGE` rather than an empty diff.
    """
    nodes_path = artifact_path(outdir, "nodes.jsonl")
    edges_path = artifact_path(outdir, "edges.jsonl")
    if not nodes_path.exists() or not edges_path.exists():
        return None
    try:
        prev_nodes = read_jsonl(nodes_path)
        prev_edges = read_jsonl(edges_path)
    except (OSError, ValueError):
        return None
    return prev_nodes, prev_edges


def _prev_commit_sha(outdir: str | Path) -> str | None:
    """A previously recorded commit sha, if one exists.

    `agent/index.json` is written only by `repo2graph github`/`fetch.py`, so a
    plain `repo2graph build` run over the same `-o` directory has usually never
    recorded one; that is expected, not an error -- the header then shows only
    the current sha.
    """
    idx_path = artifact_path(outdir, "index.json")
    if not idx_path.exists():
        return None
    try:
        data = safeio.loads(safeio.read_regular(idx_path).decode("utf8"))
    except (OSError, ValueError):
        return None
    sha = data.get("commit") if isinstance(data, dict) else None
    return sha if isinstance(sha, str) and sha and sha != "unknown" else None


def resolve_shas(repo_path: str | Path, outdir: str | Path) -> tuple[str | None, str | None]:
    """(current_short_sha, previous_short_sha) for the CHANGELOG.md header.

    Call before `dump_all` writes a new `agent/index.json` (`build` itself
    never writes one, but a directory reused from a prior `repo2graph github`
    run might already carry one) -- same "read the old state first" ordering
    as `previous_state`.
    """
    from .fetch import head_sha

    prev_sha = _prev_commit_sha(outdir)
    sha = head_sha(Path(repo_path))
    current = sha if sha and sha != "unknown" else None
    return current, prev_sha


def _indegree(edges: list[dict[str, Any]]) -> dict[str, int]:
    deg: dict[str, int] = {}
    for e in edges:
        if e.get("type") in INDEGREE_EDGE_TYPES:
            # Same gate as the repo map: a low-confidence CALLS guess (e.g.
            # `d.get()` capped as an untyped receiver) is not a caller.
            if e.get("type") == "CALLS" and not counts_as_call(e):
                continue
            dst = e.get("dst")
            if dst is not None:
                deg[dst] = deg.get(dst, 0) + 1
    return deg


def _reason_text(reason: Any) -> str:
    """`incomplete_reason` for display: it quotes paths from the checkout, so a
    newline or control character in a filename is spelled out, not obeyed."""
    text = str(reason or "")
    return clean_identifier(text, cap=len(text) * 6 + 1)


def _reason_md(reason: Any) -> str:
    """`_reason_text`, with the characters that make inline markdown or HTML escaped,
    and `.`, `@` and `:` too, so a filename such as `www.evil.example` is not autolinked."""
    return re.sub(r"([\\`*_\[\]<>|.@:])", r"\\\1", _reason_text(reason))


def _node_line(n: dict[str, Any]) -> str:
    return f"- {md_name(n.get('id'))}  ({n.get('type', '')})"


def _edge_line(e: dict[str, Any]) -> str:
    conf = e.get("confidence")
    suffix = f"  (confidence: {conf})" if conf is not None else ""
    return f"- {e.get('type')}: {md_name(e.get('src'))} → {md_name(e.get('dst'))}{suffix}"


def _section(lines: list[str], count: int) -> list[str]:
    """Cap a section at MAX_ITEMS lines, appending the "... and N more" line."""
    if count > MAX_ITEMS:
        lines = [*lines[:MAX_ITEMS], f"... and {count - MAX_ITEMS} more"]
    return lines


def build_changelog_markdown(
    g: Graph,
    prev_nodes: list[dict[str, Any]],
    prev_edges: list[dict[str, Any]],
    short_sha: str | None,
    prev_short_sha: str | None,
    build_date: str,
) -> str:
    """The CHANGELOG.md body for a build that has a previous index to diff.

    `g` is the just-built `Graph` (its `.nodes`/`.edges` are the *new* state);
    `prev_nodes`/`prev_edges` is the snapshot `previous_state` took before this
    build's `dump_all` overwrote them.
    """
    # The same computation as `repo2graph diff`, without rename pairing: this
    # file has always listed what moved as removed + added, and the Action's
    # job summary parses its section counts.
    delta = diff_graphs(prev_nodes, prev_edges, g.nodes.values(), g.edges, detect_renames=False)
    new_nodes = delta["added_nodes"]
    removed_nodes = delta["removed_nodes"]
    new_edges = delta["added_edges"]
    removed_edges = delta["removed_edges"]

    prev_indeg = _indegree(prev_edges)
    curr_indeg = _indegree(g.edges)
    hotspots = sorted(
        (
            (nid, prev_indeg.get(nid, 0), new_deg)
            for nid, new_deg in curr_indeg.items()
            if new_deg - prev_indeg.get(nid, 0) >= HOTSPOT_DELTA
        ),
        key=lambda t: (-(t[2] - t[1]), t[0]),
    )

    if short_sha and prev_short_sha:
        header = f"## Graph delta — {short_sha} vs {prev_short_sha}  ({build_date})"
    elif short_sha:
        header = f"## Graph delta — {short_sha}  ({build_date})"
    else:
        header = f"## Graph delta  ({build_date})"

    out = [header]
    if new_nodes:
        out += ["", f"### New nodes (+{len(new_nodes)})"]
        out += _section([_node_line(n) for n in new_nodes], len(new_nodes))
    if removed_nodes:
        out += ["", f"### Removed nodes (-{len(removed_nodes)})"]
        out += _section([_node_line(n) for n in removed_nodes], len(removed_nodes))
    if new_edges:
        out += ["", f"### New edges (+{len(new_edges)})"]
        out += _section([_edge_line(e) for e in new_edges], len(new_edges))
    if removed_edges:
        out += ["", f"### Removed edges (-{len(removed_edges)})"]
        out += _section([_edge_line(e) for e in removed_edges], len(removed_edges))
    if hotspots:
        out += ["", "### New hotspots (nodes that gained 3+ in-degree since last build)"]
        lines = [f"- {md_name(nid)}  (was {old}, now {new})" for nid, old, new in hotspots]
        out += _section(lines, len(hotspots))

    return "\n".join(out) + "\n"


def write_changelog(
    outdir: str | Path,
    g: Graph,
    prev_state: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
    short_sha: str | None,
    prev_short_sha: str | None,
    build_date: str,
) -> Path:
    """Write `human/CHANGELOG.md` via the shared `atomic_write`.

    `prev_state` is `previous_state(outdir)`'s return value, captured before
    `dump_all` ran; None means "no previous build" and produces the
    `INITIAL_MESSAGE` file verbatim.
    """
    target = make_path(outdir, "CHANGELOG.md")
    if prev_state is None:
        text = INITIAL_MESSAGE
    else:
        prev_nodes, prev_edges = prev_state
        text = build_changelog_markdown(
            g, prev_nodes, prev_edges, short_sha, prev_short_sha, build_date
        )
    with atomic_write(target, "w", encoding="utf8", newline="\n") as fh:
        fh.write(text)
    return target


#: The caches of what files say: those keyed by a checkout's `root`, or by a file's text, which
#: only take memory.
_FILE_CACHES = [
    f
    for f in list(globals().values())
    if hasattr(f, "cache_clear") and {"root", "text", "chunk_text"} & {*signature(f).parameters}
]
