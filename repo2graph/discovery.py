"""Which files a build indexes: git or directory walk, exclusions, and `explain-path` (#315)."""

from __future__ import annotations

import os
import re
import stat as statmod
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import safeio
from .events import diagnostic
from .integrity import run_git
from .parse import (
    _SWAP_DIR_RE,
    DEFAULT_SKIP_DIRS,
    EXT_LANG,
    INDEX_MARKER_FORMAT,
    BuildConfig,
)
from .security import has_unsafe_path_chars

if TYPE_CHECKING:
    from .config import RepoConfig


def _is_index_dir(d: Path) -> bool:
    """True when `d` is a repo2graph output directory (any build, any -o)."""
    manifest = d / "agent" / "manifest.json"
    try:
        # A valid index has manifest.json plus nodes.jsonl, or chunks.jsonl when built without jsonl.
        # Requiring a companion file stops a planted agent/manifest.json from dropping subtrees (W20).
        has_data = any((d / "agent" / name).is_file() for name in ("nodes.jsonl", "chunks.jsonl"))
        if not manifest.is_file() or not has_data or manifest.stat().st_size > 5_000_000:
            return False

        data = safeio.loads(safeio.read_text(manifest) or "")
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and str(data.get("format", "")).startswith(INDEX_MARKER_FORMAT)


def _index_owned(rest: Sequence[str]) -> bool:
    """Whether `rest`, a path below an index directory, is a file a build writes there.

    Anything else beside a marker (planted, or an index copied into a source folder)
    is the user's file, and is indexed.
    """
    from .export import _SECTION_EXTRAS, SECTIONS

    name = rest[-1]
    if len(rest) == 1:
        return name in ("local.json", ".gitignore", "index.json") or name.startswith("graph.sqlite")
    if len(rest) != 2 or rest[0] not in ("agent", "human"):
        return False
    return name in SECTIONS or name in _SECTION_EXTRAS or name.endswith(".tmp")


def _output_rel_prefix(root: Path, config: BuildConfig) -> tuple[str, ...] | None:
    """The configured output dir's path parts relative to `root`, if inside it."""
    if not config.output_dir:
        return None
    try:
        out = Path(config.output_dir).resolve()
        rel = out.relative_to(root)
    except (OSError, ValueError):
        return None
    return rel.parts or None


def _git_files(root: Path) -> list[Path] | None:
    out = run_git(
        root,
        ["ls-files", "-z", "-co", "--exclude-standard"],
        allow_empty=True,
        strip=False,
    )
    return None if out is None else [root / p for p in out.split("\0") if p]


def _walk_files(
    root: Path, skip_dirs: Iterable[str] | None = None, stats: dict[str, Any] | None = None
) -> list[Path]:
    """Files under `root`. Each directory that could not be listed, so whose
    files are missing here, is counted in `stats["skipped_unreadable_dir"]`."""
    if skip_dirs is None:
        skip_dirs = DEFAULT_SKIP_DIRS
    skip_set = set(skip_dirs)
    unlisted: list[OSError] = []
    files = []
    pruned = 0
    for dirpath, dirnames, filenames in _walk(os.fspath(root), unlisted):
        dirpath_p = Path(dirpath)
        pruned += sum(1 for d in dirnames if d in skip_set and not d.startswith("."))
        # Exclude skip_dirs and submodules (.git inside subdirectories) so walk matches git discovery (W14).
        # os.path.exists, not Path.exists: before 3.14 the latter raises on a directory
        # that cannot be searched, where the walk should count it as unlisted instead.
        dirnames[:] = [
            d
            for d in dirnames
            if d not in skip_set
            and not os.path.islink(os.path.join(dirpath, d))
            and not _is_dir_link(os.path.join(dirpath, d))
            and not os.path.exists(os.path.join(dirpath, d, ".git"))
            and not os.path.exists(os.path.join(dirpath, d, "pyvenv.cfg"))
        ]
        for fn in filenames:
            files.append(dirpath_p / fn)
    errors = len(unlisted)
    if pruned and stats is not None:
        stats["skipped_vendor_dir"] = stats.get("skipped_vendor_dir", 0) + pruned
    if errors and stats is not None:
        stats["skipped_unreadable_dir"] = stats.get("skipped_unreadable_dir", 0) + errors
    return files


def _walk(top: str, unlisted: list[OSError]) -> Iterator[tuple[str, list[str], list[str]]]:
    """Top-down `os.walk`, on a stack of its own: before 3.12 `os.walk` recurses per
    level and a tree 1000 deep raised RecursionError. The caller prunes `dirnames`."""
    stack = [top]
    while stack:
        dirpath = stack.pop()
        dirnames: list[str] = []
        filenames: list[str] = []
        try:
            with os.scandir(dirpath) as entries:
                for entry in entries:
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    (dirnames if is_dir else filenames).append(entry.name)
        except OSError as exc:
            unlisted.append(exc)
            continue
        yield dirpath, dirnames, filenames
        stack.extend(os.path.join(dirpath, d) for d in reversed(dirnames))


def _is_dir_link(path: str) -> bool:
    """A Windows junction or directory symlink, which the walk never enters.

    os.walk(followlinks=False) skips symlinks but descends junctions, so a
    junction loop never ends. 0x20000000 is the name-surrogate bit.
    """
    if os.name != "nt":
        return False  # the walk already stays out of symlinked directories
    try:
        return bool(getattr(os.lstat(path), "st_reparse_tag", 0) & 0x20000000)
    except OSError:
        return False


_WILD = ("(?:[^/]+/)*", ".*", "[^/]*")
# On Windows, path matching is case-insensitive so globs don't silently no-op (W13).
_GLOB_FLAGS = re.IGNORECASE if os.name == "nt" else 0


def _glob_parts(pattern: str) -> list[str]:
    """A glob as regex pieces, each wildcard (`_WILD`) a piece of its own."""
    pat = pattern.strip("/")
    out = [] if "/" in pat else ["(?:[^/]+/)*"]
    i = 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            while pat.startswith("**/", i):  # a run of them means the same as one
                i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif pat[i] == "[":
            j = pat.find("]", i + 1)
            cls = pat[i + 1 : j].replace("\\", "\\\\") if j != -1 else ""
            body = ("^/" + cls[1:]) if cls.startswith("!") else cls
            if j == -1 or body in ("", "^", "^/"):
                out.append(re.escape(pat[i]))
                i += 1
            else:
                out.append("[" + body + "]")
                i = j + 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return out


@lru_cache(maxsize=512)
def _glob_re(pattern: str) -> re.Pattern[str]:
    return re.compile("".join(_glob_parts(pattern)) + r"\Z", _GLOB_FLAGS)


@lru_cache(maxsize=512)
def _many_wildcards(pattern: str) -> tuple[str | re.Pattern[str], ...] | None:
    """The pieces `_glob_walk` needs, or None when a regex is safe.

    Each wildcard multiplies the ways a regex can fail, so past three of them
    one long path can take minutes.
    """
    parts = _glob_parts(pattern)
    if sum(p in _WILD for p in parts) <= 3:
        return None
    return tuple(p if p in _WILD else re.compile(p, _GLOB_FLAGS) for p in parts)


def _glob_walk(parts: tuple[str | re.Pattern[str], ...], rel: str) -> bool:
    """Match piece by piece, tracking every offset reachable so far: never backtracks."""
    n = len(rel)
    at = {0}
    for part in parts:
        if isinstance(part, re.Pattern):
            at = {m.end() for i in at if (m := part.match(rel, i))}
        elif part == ".*":
            at = set(range(min(at), n + 1))
        elif part == "[^/]*":
            for i in sorted(at):
                while i < n and rel[i] != "/" and i + 1 not in at:
                    i += 1
                    at.add(i)
        else:  # whole directories
            for i in range(n):
                if i in at and rel[i] != "/" and (end := rel.find("/", i)) != -1:
                    at.add(end + 1)
        if not at:
            return False
    return n in at


def _glob_match(pattern: str, rel: str) -> bool:
    parts = _many_wildcards(pattern)
    return bool(_glob_re(pattern).match(rel)) if parts is None else _glob_walk(parts, rel)


def matches_any(rel: str, patterns: Iterable[str]) -> bool:
    return any(_glob_match(p, rel) for p in patterns)


def is_lfs_pointer(header: bytes) -> bool:
    """True if header matches Git LFS pointer format (W16)."""
    return header.startswith(b"version https://git-lfs.github.com/spec/v1\n") or header.startswith(
        b"version https://git-lfs.github.com/spec/v1\r\n"
    )


def _read_header(path: Path) -> bytes:
    """The first 4 KiB of `path`, opened once. Raises OSError if unreadable."""
    p_str = str(path)
    if os.name == "nt" and len(p_str) >= 250 and not p_str.startswith("\\\\?\\"):
        p_str = os.path.abspath(p_str)
        p_str = "\\\\?\\UNC" + p_str[1:] if p_str.startswith("\\\\") else "\\\\?\\" + p_str
    with open(p_str, "rb") as fh:
        return fh.read(4096)


# Binary formats whose first 4 KiB can hold no NUL (an Illustrator file opens as
# PostScript text): the NUL sniff passed them and their bytes were served as code.
BINARY_DOC_EXTS = (".pdf", ".ai", ".eps", ".psd", ".xcf")


def _header_is_binary(header: bytes) -> bool:
    if not header:
        return False
    # Check for UTF BOMs (UTF-8, UTF-16, UTF-32) (W10)
    if header.startswith(
        (b"\xef\xbb\xbf", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")
    ):
        for enc in ("utf-8-sig", "utf-16", "utf-32"):
            try:
                header.decode(enc)
                return False  # Decodes as valid text with BOM
            except (UnicodeDecodeError, LookupError):
                continue
    return b"\0" in header


def is_binary(path: Path) -> bool:
    """True if file contains null bytes (binary) and is not BOM-encoded text (W10).
    Raises OSError if unreadable (e.g. permission or missing sparse file) (W15).
    """
    return _header_is_binary(_read_header(path))


_ORIG_IS_BINARY = is_binary


def _count_gitignored(root: Path) -> int:
    """How many untracked paths an exclude-standard rule kept out of `_git_files`.

    A count for the overview only; it never changes what `discover()` yields.
    """
    out = run_git(
        root,
        # `--directory`: one entry per ignored directory, not per file in it.
        ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
        allow_empty=True,
        strip=False,
    )
    return 0 if out is None else sum(1 for n in out.split("\0") if n)


def candidate_files(root: Path, skip_dirs: Iterable[str]) -> list[Path]:
    """Every path `discover` will consider, before it reads any file's content.

    `git ls-files -co --exclude-standard` where git answers, else a
    `skip_dirs`-pruned walk. The git listing is not pruned by `skip_dirs`, so a
    caller must prune too. Used by `watch.snapshot` (#483).
    """
    files = _git_files(root)
    return files if files is not None else _walk_files(root, skip_dirs=skip_dirs)


def _build_skip_dirs(
    config: BuildConfig, include_globs: Iterable[str] | None
) -> tuple[set[str], set[str]]:
    skip_dirs = set(DEFAULT_SKIP_DIRS) | set(config.extra_exclude_dirs)
    if config.include_vendor:
        skip_dirs.discard("vendor")
    return skip_dirs, walk_skip_dirs(skip_dirs, include_globs)


def walk_skip_dirs(skip_dirs: Iterable[str], include_globs: Iterable[str] | None) -> set[str]:
    """`skip_dirs` less every directory an include glob names outright.

    `vendor/**` and `**/vendor/**` both open `vendor` to the walk; a `**` says
    nothing about a level, so it is stepped over rather than ending the glob.
    Shared with `tasks.snapshot`, so a watch sees the files a build does.
    """
    walk = set(skip_dirs)
    for pat in include_globs or ():
        for part in pat.strip("/").split("/"):
            if part == "**":
                continue
            if "*" in part or "?" in part or "[" in part:
                continue
            if _GLOB_FLAGS:
                literal = re.compile(re.escape(part), _GLOB_FLAGS)
                walk.difference_update([name for name in walk if literal.fullmatch(name)])
            else:
                walk.discard(part)
    return walk


def _should_keep_candidate(
    rp: str,
    rel: Path,
    abspath: Path,
    skip_dirs: set[str],
    include_globs: Iterable[str] | None,
    exclude_globs: Iterable[str] | None,
    config: BuildConfig,
    seen_case: set[str],
    stats: dict[str, Any] | None,
) -> tuple[bool, bool]:
    """Return (keep, is_secret_dir_source) for a candidate path."""
    try:
        rp.encode("utf8")
    except UnicodeEncodeError:
        if stats is not None:
            stats["skipped_undecodable_path"] = stats.get("skipped_undecodable_path", 0) + 1
        return False, False
    if has_unsafe_path_chars(rp):
        if stats is not None:
            stats["skipped_unsafe_path"] = stats.get("skipped_unsafe_path", 0) + 1
        return False, False
    if os.name == "nt" or sys.platform == "darwin":
        rp_lower = rp.lower()
        if rp_lower in seen_case:
            if stats is not None:
                stats["skipped_case_collision"] = stats.get("skipped_case_collision", 0) + 1
            return False, False
        seen_case.add(rp_lower)

    rescued = bool(include_globs and matches_any(rp, include_globs))
    skip_part = next((part for part in rel.parts if part in skip_dirs), None)
    if skip_part is not None and not rescued:
        if stats is not None:
            key = "skipped_dotfile" if skip_part.startswith(".") else "skipped_vendor"
            stats[key] += 1
        return False, False
    # A build's own lock and half-swapped output: not counted, nothing of the user's is missed.
    if abspath.name.startswith(".") and abspath.name.endswith(".r2glock"):
        return False, False
    if any(_SWAP_DIR_RE.match(part) for part in rel.parts[:-1]):
        return False, False
    # Before the secret test: that test counts files, and a file the include never selected is not one.
    if include_globs and not matches_any(rp, include_globs):
        return False, False
    if exclude_globs and matches_any(rp, exclude_globs):
        return False, False
    if not config.include_secrets:
        from .security import _is_secret_path

        if _is_secret_path(
            rp,
            extra_keywords=config.extra_secret_keywords,
            extra_dirs=config.extra_secret_dirs,
        ):
            secret_src = False
            if stats is not None:
                stats["skipped_secret"] += 1
                if Path(rp).suffix.lower() in EXT_LANG and not _is_secret_path(
                    rel.name, extra_keywords=config.extra_secret_keywords
                ):
                    secret_src = True
            return False, secret_src
    return True, False


# The first open of a file is the expensive one where an on-access scanner
# checks it, and that cost is per file, not per byte: sniffing headers on
# threads turns a serial wait into a parallel one.
_SNIFF_THREADS = 16
_SNIFF_BATCH = 1024
_SNIFF_MIN_PARALLEL = 64


def _sniff(paths: Sequence[Path]) -> list[bytes | None]:
    """The header of each path, or None where it cannot be read."""
    out: list[bytes | None] = []
    for path in paths:
        try:
            out.append(_read_header(path))
        except OSError:
            out.append(None)
    return out


def _sniff_all(paths: list[Path], pool: ThreadPoolExecutor) -> list[bytes | None]:
    if len(paths) < _SNIFF_MIN_PARALLEL:
        return _sniff(paths)
    step = -(-len(paths) // _SNIFF_THREADS)
    slices = [paths[i : i + step] for i in range(0, len(paths), step)]
    return [header for part in pool.map(_sniff, slices) for header in part]


def _is_binary_patched(abspath: Path, small: bool) -> tuple[bool, bool]:
    """(is an LFS pointer, is binary) through a replaced `is_binary` (tests)."""
    lfs = False
    if small:
        try:
            lfs = is_lfs_pointer(_read_header(abspath))
        except OSError:
            pass
    return lfs, not lfs and is_binary(abspath)


def _inspect_candidates_python(
    candidates: list[tuple[str, Path]],
    config: BuildConfig,
    stats: dict[str, Any] | None,
) -> Iterator[tuple[str, Path]]:
    def count(key: str) -> None:
        if stats is not None:
            stats[key] = stats.get(key, 0) + 1

    with ThreadPoolExecutor(_SNIFF_THREADS, thread_name_prefix="r2g-sniff") as pool:
        for start in range(0, len(candidates), _SNIFF_BATCH):
            batch: list[tuple[str, Path, bool]] = []  # (rel, abs, under 512 bytes)
            for rp, abspath in candidates[start : start + _SNIFF_BATCH]:
                try:
                    st = abspath.lstat()
                except FileNotFoundError:
                    continue  # tracked but deleted from the tree: not a file to index
                except OSError:
                    count("skipped_unreadable")
                    continue
                if not statmod.S_ISREG(st.st_mode):  # a symlink, or a submodule's gitlink
                    count("skipped_not_regular")
                    continue
                if st.st_size > config.max_file_bytes and not config.chunk_large_files:
                    count("skipped_too_large")
                    continue
                batch.append((rp, abspath, st.st_size < 512))
            patched = is_binary is not _ORIG_IS_BINARY
            headers = [] if patched else _sniff_all([p for _, p, _ in batch], pool)
            for i, (rp, abspath, small) in enumerate(batch):
                try:
                    if patched:
                        lfs, binary = _is_binary_patched(abspath, small)
                    else:
                        header = headers[i]
                        if header is None:
                            raise OSError(abspath)
                        lfs = small and is_lfs_pointer(header)
                        binary = not lfs and _header_is_binary(header)
                except OSError:
                    count("skipped_unreadable")
                    continue
                if lfs:
                    count("skipped_lfs")
                elif binary:
                    count("skipped_binary")
                else:
                    yield rp, abspath


def _say_nothing(message: str) -> None:
    pass


def _drop_linked_out(
    candidates: list[tuple[str, Path]], root: Path, stats: dict[str, Any] | None
) -> list[tuple[str, Path]]:
    """`candidates` without those reached through a directory link: one out of `root`
    leaks, and one back into it lists the same files again (a junction loop, many times)."""
    real_root = Path(os.path.realpath(root))
    inside: dict[Path, bool] = {}
    linked: dict[Path, bool] = {root: False}

    def _linked(folder: Path) -> bool:
        pending = []
        while folder not in linked:  # a loop, not recursion: a tree can be 1000 deep
            pending.append(folder)
            folder = folder.parent
        hit = linked[folder]
        for below in reversed(pending):
            hit = linked[below] = hit or _is_dir_link(str(below))
        return hit

    kept = []
    for rp, abspath in candidates:
        parent = abspath.parent
        if parent not in inside:
            inside[parent] = Path(os.path.realpath(parent)).is_relative_to(real_root)
        if inside[parent]:
            if not _linked(parent):  # as the walk, which never enters one
                kept.append((rp, abspath))
        elif stats is not None:
            stats["skipped_outside"] = stats.get("skipped_outside", 0) + 1
    return kept


def discover(
    root: Path,
    include_globs: Iterable[str] | None = None,
    exclude_globs: Iterable[str] | None = None,
    stats: dict[str, Any] | None = None,
    config: BuildConfig | None = None,
    announce: bool = True,
) -> Iterator[tuple[str, Path]]:
    """Yield (relative_path, absolute_path) for candidate source files.

    `announce=False` keeps its stderr notes to itself, for a caller that will
    run a build (and discovery again) if it does not like the answer.
    """
    config = config or BuildConfig()
    skip_dirs, walk_skip_dirs = _build_skip_dirs(config, include_globs)
    tell = diagnostic if announce else _say_nothing

    root = root.resolve()
    secret_dir_source = 0
    files = _git_files(root)
    listed_by_git = files is not None
    # Real source sometimes lives in `build/`; git listing it means nobody ignored it (#40).
    git_build_skipped = 0
    if files is not None:
        if stats is not None:
            stats["discovery"] = "git"
            stats["skipped_gitignore"] = _count_gitignored(root)
    else:
        files = _walk_files(root, skip_dirs=walk_skip_dirs, stats=stats)
        if stats is not None:
            stats["discovery"] = "walk"
        if (root / ".git").exists():
            if stats is not None:
                stats["discovery_git_failed"] = 1
            tell(
                f"warning: {root} is a git checkout but `git ls-files` failed; "
                "falling back to a directory walk that does not honour .gitignore, "
                "so untracked and ignored files will be indexed"
            )

    files = sorted(files, key=lambda p: p.as_posix())
    out_parts = _output_rel_prefix(root, config)
    index_dir_cache: dict[tuple[str, ...], bool] = {}

    def _inside_index(parts: tuple[str, ...]) -> bool:
        if out_parts is not None and parts[: len(out_parts)] == out_parts:
            return True
        for i in range(1, len(parts)):
            prefix = parts[:i]
            hit = index_dir_cache.get(prefix)
            if hit is None:
                hit = index_dir_cache[prefix] = _is_index_dir(root.joinpath(*prefix))
            if hit and _index_owned(parts[i:]):
                return True
        return False

    seen_case: set[str] = set()
    candidates: list[tuple[str, Path]] = []
    for abspath in files:
        try:
            rel = abspath.relative_to(root)
        except ValueError:
            continue
        if _inside_index(rel.parts):
            continue
        rp = rel.as_posix()
        keep, secret_src = _should_keep_candidate(
            rp, rel, abspath, skip_dirs, include_globs, exclude_globs, config, seen_case, stats
        )
        if secret_src:
            secret_dir_source += 1
        if keep:
            candidates.append((rp, abspath))
        elif listed_by_git and "build" in rel.parts[:-1] and "build" in skip_dirs:
            git_build_skipped += 1
    candidates = _drop_linked_out(candidates, root, stats)
    kept = [c for c in candidates if not c[0].lower().endswith(BINARY_DOC_EXTS)]
    if stats is not None and len(kept) < len(candidates):
        stats["skipped_binary"] = stats.get("skipped_binary", 0) + len(candidates) - len(kept)
    candidates = kept

    yield from _inspect_candidates_python(candidates, config, stats)

    _tell_skipped_source(tell, stats, secret_dir_source, git_build_skipped)


def _tell_skipped_source(
    tell: Callable[[str], None],
    stats: dict[str, Any] | None,
    secret_dir_source: int,
    git_build_skipped: int,
) -> None:
    """The notes for source files discovery dropped by directory name."""
    if git_build_skipped:
        tell(
            f"note: skipped {git_build_skipped} file(s) git lists under a build/ directory "
            "(skipped by default as build output); if they are source, add 'build/**' to "
            "--include, together with globs for the rest of the tree"
        )
    if secret_dir_source:
        if stats is not None:
            stats["skipped_secret_dir_source"] = secret_dir_source
        tell(
            f"note: {secret_dir_source} source file(s) under secret-named directories "
            "were not indexed; rebuild with `repo2graph build --include-secrets` to index them"
        )


def _verdict(
    target_path: Path, rel_str: str, rule: str, reason: str, step: int, **extra: Any
) -> dict[str, Any]:
    """One `explain_path` answer; `extra` keys sit before `precedence_step`."""
    return {
        "path": str(target_path),
        "relative_path": rel_str,
        "included": rule == "included",
        "rule": rule,
        "reason": reason,
        **extra,
        "precedence_step": step,
    }


def _explain_path_text(rel_str: str) -> tuple[str, str] | None:
    """(rule, reason) when the relative path itself is one `discover()` drops."""
    try:
        rel_str.encode("utf8")
    except UnicodeEncodeError:
        return (
            "undecodable_path",
            "Path is not valid UTF-8, so no JSONL, overview or HTML writer downstream "
            "can encode it",
        )
    if has_unsafe_path_chars(rel_str):
        return (
            "unsafe_path",
            "Path holds a control, line-separator or hidden character, which forges "
            "structure wherever the path is printed",
        )
    return None


def _git_ignores(root_path: Path, target_path: Path) -> bool:
    if not (root_path / ".git").exists():
        return False
    return (
        run_git(root_path, ["check-ignore", "-q", str(target_path)], allow_empty=True) is not None
    )


def _explain_not_first(
    root: Path, rel_str: str, config: BuildConfig, include_globs: Iterable[str] | None
) -> tuple[str, str] | None:
    """(rule, reason) when another path, equal but for case, is the one `discover()` keeps."""
    if os.name != "nt" and sys.platform != "darwin":
        return None
    listed = candidate_files(root, _build_skip_dirs(config, include_globs)[1])
    same = [p.relative_to(root).as_posix() for p in listed if p.is_relative_to(root)]
    rivals = sorted(r for r in same if r.lower() == rel_str.lower())
    if rel_str not in rivals or rivals[0] == rel_str:
        return None
    return (
        "case_collision",
        f"Path differs only in case from '{rivals[0]}', which is indexed instead",
    )


def _explain_unlisted(
    root: Path,
    target: Path,
    rel_str: str,
    config: BuildConfig,
    include_globs: Iterable[str] | None,
) -> tuple[str, str] | None:
    """(rule, reason) when the file listing itself leaves the path out."""
    if _git_ignores(root, target):
        return "gitignore", "Path is matched and ignored by .gitignore rules"
    return _explain_not_first(root, rel_str, config, include_globs)


def _explain_own_file(rel: Path) -> tuple[str, str] | None:
    """(rule, reason) when the path is something a build itself left in the tree."""
    if rel.name.startswith(".") and rel.name.endswith(".r2glock"):
        return "internal_lock", "Internal BuildLock artifact file"
    if any(_SWAP_DIR_RE.match(part) for part in rel.parts[:-1]):
        return "swap_dir", "Path is inside a staging or backup directory left by a build"
    return None


def _explain_skip_dir(
    rel: Path, rel_str: str, target_path: Path, config: BuildConfig, repo_config: RepoConfig | None
) -> dict[str, Any] | None:
    skip_dirs = _build_skip_dirs(config, None)[0]
    skip_part = next((part for part in rel.parts if part in skip_dirs), None)
    if skip_part is None:
        return None
    file_values = repo_config.values if repo_config is not None else {}
    if skip_part not in DEFAULT_SKIP_DIRS and skip_part in file_values.get(
        "extra_exclude_dirs", ()
    ):
        source = cast("RepoConfig", repo_config).label("extra_exclude_dirs")
        reason = f"Path component '{skip_part}' is excluded by {source}"
        return _verdict(target_path, rel_str, "skip_dir", reason, 2, source=source)
    cat = "dot-directory" if skip_part.startswith(".") else "vendor/build directory"
    reason = (
        f"Path component '{skip_part}' is in excluded {cat} filter "
        "(DEFAULT_SKIP_DIRS/--exclude-dir)"
    )
    return _verdict(target_path, rel_str, "skip_dir", reason, 2)


def _explain_stat(target_path: Path, rel_str: str) -> os.stat_result | dict[str, Any]:
    """The file's lstat, or the step-5 verdict for anything but a regular file."""
    try:
        st = target_path.lstat()
    except OSError as exc:
        return _verdict(target_path, rel_str, "stat_error", f"Cannot stat file: {exc}", 5)
    if statmod.S_ISDIR(st.st_mode):
        reason = (
            "Path is a directory, and builds index files: no skip-directory or "
            ".gitignore rule excludes it, so its files are judged one by one "
            "(ask about a file inside it)"
        )
        return _verdict(target_path, rel_str, "non_regular_file", reason, 5, directory=True)
    if not statmod.S_ISREG(st.st_mode):
        reason = "Path is a special file (symlink/device/fifo), not a regular file"
        return _verdict(target_path, rel_str, "non_regular_file", reason, 5)
    return st


def explain_path(
    root: Path | str,
    target: Path | str,
    config: BuildConfig | None = None,
    include_globs: Iterable[str] | None = None,
    exclude_globs: Iterable[str] | None = None,
    repo_config: RepoConfig | None = None,
) -> dict[str, Any]:
    """Evaluate a path against the 10 inclusion/exclusion precedence rules.

    `repo_config` holds the settings a config file supplied (#391); a decision
    one of them made names that file instead of the CLI flag, and carries it
    as `source`.

    Returns a dict with:
        path: target path
        relative_path: relative path to root
        included: bool (True if the file would be indexed)
        rule: string identifier of the determining rule
        reason: human-readable explanation
        precedence_step: step number (1-10) where the decision was reached
        exists / would_include: present only for a path not on disk yet; the
            name-based rules still decide what a file there would get
    """
    res = _judge_path(root, target, config, include_globs, exclude_globs, repo_config)
    if res["rule"] not in ("not_found", "outside_root") and not Path(res["path"]).exists():
        res["exists"] = False
        res["reason"] = f"Path does not exist yet, but would be excluded: {res['reason']}"
    return res


def _leaf_unresolved(path: Path) -> Path:
    """`path` with its parent resolved and its leaf left as typed.

    `discover()` lstats the leaf unresolved, so a symlink must stay a symlink.
    A trailing `..` names a different leaf: it is collapsed first, the way the
    OS will when it stats (Win32 lexically, POSIX physically), or `F/x/..`
    would be judged by its literal spelling and not as `F`.
    """
    if path.name == "..":
        path = Path(os.path.normpath(path)) if os.name == "nt" else path.resolve()
    return path.parent.resolve() / path.name


def _explain_content(target_path: Path, rel_str: str) -> tuple[str, str] | None:
    if rel_str.lower().endswith(BINARY_DOC_EXTS):
        return "binary", "File extension marks a binary document format; it is never indexed"
    # Under 512 bytes, as in `discover`: a larger text that starts so is a document about LFS.
    if target_path.stat().st_size < 512 and is_lfs_pointer(_read_header(target_path)):
        return (
            "lfs_pointer",
            "File is a Git LFS pointer, not the content; run `git lfs pull` and rebuild",
        )
    if is_binary(target_path):
        return "binary", "File content detected as binary (contains null bytes in header)"
    return None


def _judge_path(
    root: Path | str,
    target: Path | str,
    config: BuildConfig | None = None,
    include_globs: Iterable[str] | None = None,
    exclude_globs: Iterable[str] | None = None,
    repo_config: RepoConfig | None = None,
) -> dict[str, Any]:
    config = config or BuildConfig()
    file_values = repo_config.values if repo_config is not None else {}
    root_path = Path(root).resolve()
    target_path = Path(target)
    if not target_path.is_absolute():
        target_path = root_path / target_path
    target_path = _leaf_unresolved(target_path)

    try:
        rel = target_path.relative_to(root_path)
        rel_str = rel.as_posix()
    except ValueError:
        reason = f"Path '{target_path}' is outside repository root '{root_path}'"
        return _verdict(target_path, str(target_path), "outside_root", reason, 0)

    # Step 1: the path is one `discover()` can carry at all. A path that does not
    # exist yet still meets every rule that reads only its name (#39).
    missing = not target_path.exists()
    if (bad := _explain_path_text(rel_str)) is not None:
        return _verdict(target_path, rel_str, bad[0], bad[1], 1)

    # Step 2: skip directories, unless an include glob names the path (as in discover()).
    if include_globs is not None:
        include_globs = list(include_globs)
    if not (include_globs and matches_any(rel_str, include_globs)):
        skipped = _explain_skip_dir(rel, rel_str, target_path, config, repo_config)
        if skipped is not None:
            return skipped

    # Step 3: Sibling .r2glock internal lock files, and interrupted swaps
    if (own := _explain_own_file(rel)) is not None:
        return _verdict(target_path, rel_str, own[0], own[1], 3)

    # Step 4: Git-ignore check (if in git repo), then the one-name-per-case rule
    if unlisted := _explain_unlisted(root_path, target_path, rel_str, config, include_globs):
        return _verdict(target_path, rel_str, unlisted[0], unlisted[1], 4)

    # Step 5: Regular file check (stat.S_ISREG)
    st = None
    if not missing:
        judged = _explain_stat(target_path, rel_str)
        if isinstance(judged, dict):
            return judged
        st = judged

    # Step 6: File size check
    if st is not None and st.st_size > config.max_file_bytes and not config.chunk_large_files:
        reason = (
            f"File size ({st.st_size} bytes) exceeds limit ({config.max_file_bytes} bytes); "
            "--chunk-large-files is disabled"
        )
        return _verdict(target_path, rel_str, "too_large", reason, 6)

    # Step 7: Secret detection
    if not config.include_secrets:
        from .security import _is_secret_path

        if _is_secret_path(
            rel_str,
            extra_keywords=config.extra_secret_keywords,
            extra_dirs=config.extra_secret_dirs,
        ):
            reason = "Path matches secret credential file pattern (rebuild with `repo2graph build --include-secrets` to override)"
            return _verdict(target_path, rel_str, "secret_file", reason, 7)

    # Step 8: Include globs
    if include_globs and not matches_any(rel_str, include_globs):
        reason = f"Path does not match any --include glob: {include_globs}"
        res = _verdict(target_path, rel_str, "not_included", reason, 8)
        if "include" in file_values:
            source = cast("RepoConfig", repo_config).label("include")
            res["reason"] = f"Path does not match any glob in {source}: {include_globs}"
            res["source"] = source
        return res

    # Step 9: Exclude globs. Name the one pattern that matched: an
    # `--exclude-group` expands to dozens.
    if exclude_globs and matches_any(rel_str, exclude_globs):
        matched = next((g for g in exclude_globs if matches_any(rel_str, [g])), None)
        reason = f"Path matches exclude glob {matched!r}"
        res = _verdict(target_path, rel_str, "exclude_glob", reason, 9, matched_glob=matched)
        if matched in file_values.get("exclude", ()):
            source = cast("RepoConfig", repo_config).label("exclude")
            res["reason"] = f"Path matches exclude glob {matched!r} from {source}"
            res["source"] = source
        return res

    if missing:
        reason = (
            f"Path '{target_path}' does not exist yet; no name-based rule excludes it, so "
            "a regular text file there within the size limit would be indexed"
        )
        return _verdict(target_path, rel_str, "not_found", reason, 1, would_include=True)

    # Step 10: Binary check, by extension as discovery skips them (`logo.ai`), then content
    if (content := _explain_content(target_path, rel_str)) is not None:
        return _verdict(target_path, rel_str, content[0], content[1], 10)

    reason = "Path passed all exclusion checks and is eligible for indexing"
    return _verdict(target_path, rel_str, "included", reason, 10)
