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

import hashlib
import json
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from functools import partial
from pathlib import Path
from typing import Any

from .edgemeta import counts_as_call
from .export import AGENT_DIR, atomic_write, make_path
from .export import path as artifact_path
from .graph import Graph
from .query import read_jsonl
from .security import MAX_QUALNAME_CHARS, clean_identifier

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
        if name:
            # Identifiers only: `return "red"` vs `return "blue"` is a real change.
            body = _string_or_name_re(name).sub(partial(_mask_name, name), body)
        out[nid] = hashlib.sha256(body.encode("utf8", "surrogateescape")).hexdigest()
    return out


def _mask_name(name: str, m: re.Match[str]) -> str:
    return "\0" if m.group(0) == name else m.group(0)


def _string_or_name_re(name: str) -> re.Pattern[str]:
    """A string literal (left as is) or a whole-word `name` (masked)."""
    return re.compile(rf"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\b{re.escape(name)}\b)""")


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
    for nid in sorted(removed):
        n = removed[nid]
        if n.get("type") != "symbol" or nid not in old_hash:
            continue
        cands = by_body.get((*kind(n), old_hash[nid]), [])
        if len(cands) == 1:
            renames.append({"from": nid, "to": cands.pop(), "match": "same body"})
    paired_old = {r["from"] for r in renames}
    paired_new = {r["to"] for r in renames}

    possible: list[dict[str, str]] = []
    by_qual: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for nid, n in added.items():
        if n.get("type") == "symbol" and nid not in paired_new:
            by_qual[(*kind(n), n.get("qualname"))].append(nid)
    for nid in sorted(removed):
        n = removed[nid]
        if n.get("type") != "symbol" or nid in paired_old:
            continue
        cands = by_qual.get((*kind(n), n.get("qualname")), [])
        if len(cands) == 1:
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

    old_e = {_edge_key(e): e for e in map(moved, old_edges)}
    new_e = {_edge_key(e): e for e in new_edges}
    added_edges = [e for k, e in new_e.items() if k not in old_e]
    removed_edges = [e for k, e in old_e.items() if k not in new_e]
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

    def __init__(self) -> None:
        super().__init__()
        self.deleted = set()
        self.incomplete = []


def parse_git_diff_ranges(diff_text: str) -> DiffSpans:
    """Parse unified git diff output into file -> list of (start_line, end_line) spans.

    A renamed file is listed under its new name, a deleted one under its old
    name (and in `.deleted`).
    """
    spans = DiffSpans()
    current: list[tuple[int, int]] | None = None
    header: list[str] = []
    live: set[str] = set()

    def end_header() -> None:
        nonlocal current
        if header:
            path = _header_path(header)
            norm_path = None if path is None else path.replace("\\", "/")
            current = None if norm_path is None else spans.setdefault(norm_path, [])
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
                start = int(m.group(3))
                count = int(m.group(4)) if m.group(4) is not None else 1
                if count == 0 and start > 0:
                    # A pure deletion: `start` is the line before the gap, so the
                    # line after it (a decorator's function) changed too.
                    current.append((start, start + 1))
                else:
                    current.append((start, start + max(1, count) - 1))
        elif header:
            header.append(line)
    end_header()
    return spans


def get_git_diff_spans(base_commit: str, repo_path: str | Path = ".") -> DiffSpans:
    """Get modified file spans by running git diff against base_commit."""
    from .integrity import GIT_HARDENING_ARGS, _no_repo_filters

    # An option-shaped value would be parsed by git as a flag
    # (`--output=<file>` writes anywhere).
    if base_commit.startswith("-"):
        raise ValueError(f"failed to run git diff against '{base_commit}': not a revision")
    env = _no_repo_filters(repo_path)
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
        raise ValueError(f"failed to run git diff against '{base_commit}': {failed}") from failed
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
    return out


#: Edge types a reverse walk follows from a node to the things that depend on it.
_WALKED_EDGE_TYPES = ("TESTS", "CALLS", "INHERITS", "ROUTES_TO", "USES_FIXTURE")


def _read_json(index_dir: str | Path, name: str) -> dict[str, Any]:
    """An index artifact as a dict; {} when it is missing or unreadable."""
    try:
        with open(artifact_path(index_dir, name), encoding="utf8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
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
    return out


def _drop_index_output(
    spans: dict[str, list[tuple[int, int]]], index_dir: Path, repo_path: str | Path | None
) -> dict[str, list[tuple[int, int]]]:
    """`spans` minus files of a repo2graph index: a committed `.r2g` is build output, not code.

    An index is the one in use, or any directory holding `agent/manifest.json`.
    """
    from .discovery import _is_index_dir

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
        return any(is_index("/".join(parts[:i])) for i in range(1, len(parts)))

    out = DiffSpans()
    out.update({p: v for p, v in spans.items() if not output(p)})
    out.deleted = {p for p in getattr(spans, "deleted", ()) if not output(p)}
    out.incomplete = list(getattr(spans, "incomplete", ()))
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


def _is_code_file(index: Any, path: str) -> bool:
    """Whether `path` is indexed as code: a data, config or doc file has no edges to tests."""
    node = index.nodes.get(f"file:{path}")
    return node is not None and node.get("file_type", "code") == "code"


def _looks_like_code(path: str) -> bool:
    """Whether an unindexed path has a source extension the parser reads."""
    from .parse import EXT_LANG

    return Path(path).suffix.lower() in EXT_LANG


def _modified_symbols(
    index: Any, spans: dict[str, list[tuple[int, int]]]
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
        if not line_spans or _outside_symbols(line_spans, sym_nodes):
            module_level.add(rel)
            ids.update(s["id"] for s in sym_nodes)
            continue
        ids.update(
            s["id"]
            for s in sym_nodes
            if isinstance(s.get("start_line"), int)
            and isinstance(s.get("end_line"), int)
            and any(
                not (end < s["start_line"] or start > s["end_line"]) for start, end in line_spans
            )
        )
    return ids, module_level


_REEXPORT_FILES = frozenset({"__init__.py", "index.js", "index.ts", "index.mjs", "mod.rs"})


def _importer_symbols(index: Any, walk: _TestWalk, paths: set[str]) -> set[str]:
    """Every symbol of the non-test files importing `paths`, through re-exporting files.

    A module-level name (a constant) is read without a call, so the code that
    imports it has no edge to the change: all of it is treated as affected.
    """
    by_path: dict[str, list[str]] = defaultdict(list)
    for n in index.nodes.values():
        if n.get("type") == "symbol":
            by_path[(n.get("path") or "").replace("\\", "/")].append(n["id"])
    seen, queue, out = set(paths), list(paths), set()
    while queue:
        for e in walk.reverse_edges.get(f"file:{queue.pop()}", []):
            if e.get("type") != "IMPORTS":
                continue
            src = (e.get("src") or "").removeprefix("file:").replace("\\", "/")
            if not src or src in seen or walk.is_test_path(src):
                continue
            seen.add(src)
            out.update(by_path.get(src, []))
            if src.rsplit("/", 1)[-1] in _REEXPORT_FILES:
                queue.append(src)
    return out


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
        for e in index.edges:
            self.reverse_edges[e["dst"]].append(e)
            if e.get("capped_candidates") and e.get("type") == "CALLS":
                self.capped_by_name[self._name(e.get("dst", ""))].append(e)
        self.tests: set[str] = set()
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

    def record_test_path(self, path: str) -> None:
        if path.rsplit("/", 1)[-1] == "conftest.py":
            self.conftests.add(path)
        else:
            self.tests.add(path)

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
        if src_path and self.is_test_path(src_path):
            # Not a sink: fixtures and helpers under `tests/` define no test of
            # their own, and the real tests are their callers.
            self.record_test_path(src_path)
        else:
            self.impacted.add(src)
        if src not in self.expanded:
            self.expanded.add(src)
            self.next_frontier.append(src)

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
        if e.get("shadowed_builtin") and not self.follow_shadowed_builtins:
            self.shadowed_builtin_skipped += 1
            return False
        if self.min_confidence > 0:
            try:
                conf = float(e.get("confidence", 1.0))
            except (TypeError, ValueError):
                conf = 1.0
            if conf < self.min_confidence or e.get("untyped_receiver"):
                self.pruned_low_confidence += 1
                return False
        return True

    def note_test_importers(self, path: str) -> None:
        """Record the test files that import `path`."""
        file_id = f"file:{path}"
        self.visited.add(file_id)
        for e in self.reverse_edges.get(file_id, []):
            if e.get("type") != "IMPORTS":
                continue
            imp_src = e.get("src", "")
            imp_path = (self.index.store.node(imp_src) or {}).get("path") or imp_src.removeprefix(
                "file:"
            )
            imp_path = imp_path.replace("\\", "/")
            if imp_path and self.is_test_path(imp_path):
                self.record_test_path(imp_path)
                self.visited.add(imp_src)

    def run(self, start: set[str], max_hops: int) -> list[str]:
        """Walk up to `max_hops`; return the frontier still unexpanded at the limit."""
        self.visited |= start
        self.expanded |= start
        frontier = list(start)
        hop = 0
        while frontier and hop < max_hops:
            hop += 1
            self.next_frontier = []
            for u in frontier:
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
                    if (
                        e.get("type") == "TESTS"
                        or src not in self.visited
                        or src not in self.expanded
                    ):
                        self.note(src)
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
                "injection rather than by calling it has no call edge to follow, so such tests "
                "cannot be detected"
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


def find_affected_tests(
    index_or_dir: Any,
    *,
    base_commit: str | None = None,
    repo_path: str | Path | None = None,
    modified_files: Iterable[str] | None = None,
    modified_spans: dict[str, list[tuple[int, int]]] | None = None,
    old_index_dir: str | Path | None = None,
    max_hops: int = 4,
    min_confidence: float = 0.0,
    follow_shadowed_builtins: bool = False,
) -> dict[str, Any]:
    """Identify modified symbols, impacted callers, and the tests that cover them.

    **Tuned for recall.** An extra test costs CI seconds; a missed one makes a
    green run on unexercised code. So `min_confidence` defaults to 0.0: an
    ambiguous call (confidence `1/n`) is a candidate call and is followed, as
    are `untyped_receiver` edges. A `min_confidence > 0` narrows the walk and is
    reported in `pruned_low_confidence`.

    `shadowed_builtin` CALLS edges are dropped unconditionally (the builtin is
    almost always what ran), counted in `shadowed_builtin_skipped`, and mark
    the result `truncated`; `follow_shadowed_builtins=True` keeps them for code
    that really defines its own `len`.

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
    """
    from .query import Index

    index = index_or_dir if isinstance(index_or_dir, Index) else Index(index_or_dir)
    spans = _spans_to_check(
        index, base_commit, repo_path, modified_files, modified_spans, old_index_dir
    )
    spans = _drop_index_output(spans, index.dir, repo_path)

    walk = _TestWalk(index, min_confidence, follow_shadowed_builtins)
    for rel_path in spans:
        rel_norm = rel_path.replace("\\", "/")
        # Data under `tests/` is no test to start: it falls to the untraceable files.
        # A test the index has not seen yet (a PR adding it) is one, if it is code.
        if walk.is_test_path(rel_norm) and (
            _is_code_file(index, rel_norm)
            or (f"file:{rel_norm}" not in index.nodes and _looks_like_code(rel_norm))
        ):
            walk.record_test_path(rel_norm)
    modified_sym_ids, module_level = _modified_symbols(index, spans)
    importers = _importer_symbols(index, walk, module_level) - modified_sym_ids
    walk.impacted |= importers
    frontier = walk.run(modified_sym_ids | importers, max_hops)
    for rel_path in spans:
        walk.note_test_importers(rel_path.replace("\\", "/"))

    blast_radius = len(walk.visited)
    risk_score = round(min(1.0, len(walk.impacted) * 0.08 + blast_radius * 0.02), 2)
    high_risk = bool(blast_radius >= 20 or len(walk.impacted) >= 8)

    reasons: list[str] = list(getattr(spans, "incomplete", ()))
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
    if walk.pruned_low_confidence:
        reasons.append(
            f"{walk.pruned_low_confidence} ambiguous CALLS edge(s) were pruned by "
            f"min_confidence={min_confidence}"
        )
    if walk.shadowed_builtin_skipped:
        reasons.append(
            f"{walk.shadowed_builtin_skipped} CALLS edge(s) were skipped as calls to a "
            "shadowed builtin, which is a heuristic"
        )
    conftests = sorted(walk.conftests)
    if conftests:
        reasons += walk.fixture_reasons(conftests)
    if deleted:
        # The index is of the new tree: a deleted file's symbols, and so the
        # callers and tests that reached them, cannot seed the walk.
        reasons.append(
            f"{len(deleted)} deleted file(s) whose former callers and tests this index "
            "cannot see; run the full suite"
        )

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
        *(f"    + {s}" for s in mod_syms[:20]),
        *(["    ... and more"] if len(mod_syms) > 20 else []),
        f"  Impacted callers & routes ({len(callers)}):",
        *(f"    + {c}" for c in callers[:20]),
        *(["    ... and more"] if len(callers) > 20 else []),
        f"  Affected tests ({len(tests)}):",
        *(f"    * {t}" for t in tests),
        f"  Blast radius nodes: {nodes}",
        f"  Risk assessment: {risk_label} (score: {risk_score:g})",
    ]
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
        data = json.loads(idx_path.read_text(encoding="utf8"))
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


def _escape_md(text: Any) -> str:
    return str(text or "").replace("`", "'").replace("|", "\\|")


def _node_line(n: dict[str, Any]) -> str:
    return f"- {_escape_md(n.get('id'))}  ({_escape_md(n.get('type', ''))})"


def _edge_line(e: dict[str, Any]) -> str:
    conf = e.get("confidence")
    suffix = f"  (confidence: {conf})" if conf is not None else ""
    return f"- {_escape_md(e.get('type'))}: {_escape_md(e.get('src'))} → {_escape_md(e.get('dst'))}{suffix}"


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
        lines = [f"- {_escape_md(nid)}  (was {old}, now {new})" for nid, old, new in hotspots]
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
