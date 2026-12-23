"""`repo2graph index-status`: what is in this index, and does it still hold?

Joins the manifest and stats into one report, adding the index's disk size and
whether the tree has moved since the build. Freshness has one implementation,
here, shared by every command that reports it.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import io
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .events import shell_arg
from .export import LOCAL_FILE, SECTIONS, atomic_write
from .export import path as artifact_path
from .integrity import (
    _is_link_like,
    compute_file_checksum,
    compute_machine_marker,
    get_source_provenance,
    is_foreign_index,
    read_bounded,
    run_git,
)

if TYPE_CHECKING:  # `query`/`rag` read freshness and must not load the parser
    from .parse import BuildConfig

# Past this many recorded files the file-level check is skipped (and said
# so); the commit comparison still runs.
MAX_FRESHNESS_FILES = 50_000

# Changed paths named per category; the counts are always exact.
MAX_LISTED_PATHS = 10


@dataclass
class Freshness:
    """Whether an index still describes the tree it was built from.

    `status` is one of:
      "current"  -- every signal checked agrees the index is up to date
      "stale"    -- at least one signal says it is not
      "unknown"  -- nothing could be checked (no state file, no git, bound hit)
    """

    status: str = "unknown"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    indexed_commit: str | None = None
    head_commit: str | None = None
    commit_moved: bool = False
    built_dirty: bool = False
    files_checked: int = 0
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    remote: str | None = None

    @property
    def is_current(self) -> bool:
        return self.status == "current"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "remote": self.remote,
            "reasons": self.reasons,
            "notes": self.notes,
            "indexed_commit": self.indexed_commit,
            "head_commit": self.head_commit,
            "commit_moved": self.commit_moved,
            "built_dirty": self.built_dirty,
            "files_checked": self.files_checked,
            "added": self.added[:MAX_LISTED_PATHS],
            "removed": self.removed[:MAX_LISTED_PATHS],
            "modified": self.modified[:MAX_LISTED_PATHS],
            "counts": {
                "added": len(self.added),
                "removed": len(self.removed),
                "modified": len(self.modified),
            },
        }


def _git_head(repo: Path) -> str | None:
    """The tree's current HEAD sha, or None when `repo` is not a git checkout."""
    return run_git(repo, ["rev-parse", "HEAD"])


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _parse_cache_format(path: Path) -> int | None:
    """The `cache_format` of a parse cache, or None when there is none to read."""
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as fh:
            head = fh.read(256)  # written with sorted keys, so it comes first
    except OSError:
        return None
    found = re.match(rb'\s*\{\s*"cache_format"\s*:\s*(\d{1,9})\b', head)
    return int(found[1]) if found else None


def _index_root_of(agent_dir: Path) -> Path:
    agent_dir = Path(agent_dir)
    return agent_dir.parent if agent_dir.name == "agent" else agent_dir


def stored_source_root(agent_dir: Path) -> Path | None:
    """The source root the build recorded, if it still exists.

    From the machine-local `local.json` (never shipped), else an older index's
    `manifest.json`. None when neither has one or the root is gone; callers
    then fall back to the `<repo>/.r2g` layout.
    """
    from .export import LOCAL_FILE

    for data in (
        _read_json(_index_root_of(agent_dir) / LOCAL_FILE),
        _read_json(Path(agent_dir) / "manifest.json"),
    ):
        raw = data.get("source_root")
        if raw and isinstance(raw, str):
            root = Path(raw)
            return root if root.is_dir() else None
    return None


def stored_remote_source(agent_dir: Path) -> str | None:
    """`github:owner/repo@sha` for an index `repo2graph github` built, else None."""
    raw = _read_json(Path(agent_dir) / "manifest.json").get("source_remote")
    return raw if isinstance(raw, str) and raw else None


def remote_refresh_command(remote: str, out: Path | str) -> str:
    """The command that rebuilds a remote index: `github owner/repo`, never `build <cwd>`."""
    spec = remote.split(":", 1)[-1].rsplit("@", 1)[0]
    return f"repo2graph github {spec} -o {shell_arg(out)}"


def remote_freshness(remote: str, agent_dir: Path, out: Path | str) -> Freshness:
    """Freshness for a remote build: not checkable, and says how to refresh.

    Its clone is gone; comparing against any local tree would report every
    file as added and suggest rebuilding the wrong directory.
    """
    fresh = Freshness(status="unknown")
    revision = _read_json(Path(agent_dir) / "manifest.json").get("source_revision") or {}
    if isinstance(revision, dict):
        fresh.indexed_commit = str(revision.get("commit") or "") or None
    fresh.remote = remote
    fresh.notes.append(
        f"built from a remote clone ({remote}); freshness cannot be checked against a local "
        f"tree. Refresh with: {remote_refresh_command(remote, out)}"
    )
    return fresh


def _index_prefix(idx_dir: Path, repo: Path) -> str:
    """The index directory relative to `repo`, or "" when it lies outside it."""
    try:
        return idx_dir.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return ""


def _under(rel: str, prefix: str) -> bool:
    return bool(prefix) and (rel == prefix or rel.startswith(prefix + "/"))


_HEAD_MOVED = "HEAD moved since the build"


def _check_head(fresh: Freshness, repo: Path, idx_dir: Path) -> list[str] | None:
    """Signal 1: the indexed commit against HEAD.

    A HEAD that moved only to commit the index's own artifacts is a note, not staleness.
    Returns the source paths the commits changed, relative to `repo`, when HEAD
    moved and git could list them; None otherwise.
    """
    fresh.head_commit = _git_head(repo)
    if not fresh.head_commit:
        fresh.notes.append("not a git repository (commit comparison skipped)")
        return None
    if not fresh.indexed_commit or fresh.indexed_commit == fresh.head_commit:
        return None
    # --relative: paths relative to (and limited to) `repo`, which may be a
    # subdirectory of the checkout; the index's own paths are relative to it too.
    diff_out = run_git(
        repo,
        # --no-renames: a rename lists both ends, so a path re-created after a
        # `git mv` is still compared.
        [
            "diff",
            "--name-only",
            "--no-renames",
            "--relative",
            "-z",
            fresh.indexed_commit,
            fresh.head_commit,
        ],
        timeout=5,
        allow_empty=True,
        strip=False,
    )
    changed = None
    if diff_out is not None:
        prefix = _index_prefix(idx_dir, repo)
        changed = [rel for rel in diff_out.split("\0") if rel and not _under(rel, prefix)]
    if changed is None or changed:
        fresh.commit_moved = True
        fresh.reasons.append(_HEAD_MOVED)
    else:
        fresh.notes.append(
            f"HEAD moved ({fresh.indexed_commit[:8]}..{fresh.head_commit[:8]}) "
            "only to commit index artifacts or files outside the indexed tree"
        )
    return changed


def _settle_head(
    fresh: Freshness,
    repo: Path,
    changed: list[str],
    recorded: dict[str, str],
    indexable: set[str],
) -> None:
    """Withdraw "HEAD moved" when no path the commits changed differs from the index.

    Committing edits that were already indexed moves HEAD but changes nothing
    the index holds; a path neither recorded nor discoverable was never in it.
    """

    def differs(rel: str) -> bool:
        if rel not in recorded:
            return rel in indexable
        if rel not in indexable:
            return True  # reported as removed
        try:
            return _sha256(repo / rel) != recorded[rel]
        except (OSError, ValueError):
            return True

    if any(differs(rel) for rel in changed):
        return
    fresh.commit_moved = False
    fresh.reasons.remove(_HEAD_MOVED)
    fresh.notes.append(
        f"HEAD moved ({str(fresh.indexed_commit)[:8]}..{str(fresh.head_commit)[:8]}) "
        "but every file it changed still matches the index"
    )


def _rediscover(repo: Path, filters: dict[str, Any], out_dir: Path) -> set[str]:
    """The paths discovery finds now, under the filters the build recorded.

    `out_dir` is excluded before the caps, as the build excluded it: its files
    would otherwise take slots in --max-files / --max-bytes.
    """
    from .discovery import discover
    from .graph import byte_budget_prefix
    from .parse import BuildConfig

    size_limit: dict[str, Any] = {}
    max_bytes = int(filters.get("max_file_bytes") or 0)
    if max_bytes > 0:
        size_limit["max_file_bytes"] = max_bytes
    config = BuildConfig(
        output_dir=str(out_dir),
        include_vendor=bool(filters.get("include_vendor")),
        include_secrets=bool(filters.get("include_secrets")),
        chunk_large_files=bool(filters.get("chunk_large_files")),
        extra_exclude_dirs=list(filters.get("extra_exclude_dirs") or []),
        extra_secret_keywords=list(filters.get("extra_secret_keywords") or []),
        extra_secret_dirs=list(filters.get("extra_secret_dirs") or []),
        **size_limit,
    )
    found = list(
        discover(
            repo,
            include_globs=filters.get("include") or None,
            exclude_globs=filters.get("exclude") or None,
            config=config,
        )
    )
    # The build's --max-files / --max-bytes, as it applied them: a file they
    # cut is not new, and a rebuild would cut it again.
    max_files = int(filters.get("max_files") or 0)
    if max_files > 0:
        from .graph import first_files

        found = first_files(found, max_files)
    max_bytes = int(filters.get("max_bytes") or 0)
    if max_bytes > 0:
        found = byte_budget_prefix(found, max_bytes)[0]
    return {rel for rel, _abs in found}


def indexed_files_changed(repo: Path, agent_dir: Path) -> list[str]:
    """Indexed files edited or gone since the build: the half of `compute_freshness`
    that cites depend on, without re-discovery, so `query` never loads the parser."""
    state_file = agent_dir / "index.state.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf8", errors="replace"))
        recorded: dict[str, str] = dict(state.get("files") or {})
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    if not all(isinstance(k, str) for k in recorded):
        return []  # malformed state (`[[1, "x"]]`): no freshness, never a crashed query
    if len(recorded) > MAX_FRESHNESS_FILES:
        return []
    present = {rel for rel in recorded if (repo / rel).is_file()}
    cutoff = _sources_read_after(agent_dir, state_file)
    return _modified(repo, recorded, present, cutoff) + sorted(set(recorded) - present)


def _modified(repo: Path, recorded: dict[str, str], present: set[str], cutoff: float) -> list[str]:
    """Signal 3: files newer than `cutoff` whose sha256 no longer matches the record."""
    modified: list[str] = []
    for rel in sorted(set(recorded) & present):
        abspath = repo / rel
        try:
            if abspath.stat().st_mtime <= cutoff:
                continue
            h = hashlib.sha256()
            with open(abspath, "rb") as f:
                while chunk := f.read(65536):
                    h.update(chunk)
            digest = h.hexdigest()
        except OSError:
            continue
        if digest != recorded[rel]:
            modified.append(rel)
    return modified


def _sources_read_after(agent_dir: Path, state_file: Path) -> float:
    """When the build began reading sources: an edit after it may not be indexed.

    Not the manifest's mtime: `map`, `embed` and the changelog rewrite it later,
    which hid every edit made in between. An index without the recorded time
    (older, or shipped without its machine-local `local.json`) falls back to
    `index.state.json`, which only a build writes.
    """
    started = _read_json(_index_root_of(agent_dir) / LOCAL_FILE).get("sources_read_after")
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        return float(started)
    try:
        return state_file.stat().st_mtime
    except OSError:
        return 0.0


def _inconclusive(fresh: Freshness, note: str) -> Freshness:
    """Stop after signal 1: stale if it already said so, else unknown."""
    fresh.notes.append(note)
    fresh.status = "stale" if fresh.reasons else "unknown"
    return fresh


def compute_freshness(repo: Path, idx_dir: Path, agent_dir: Path) -> Freshness:
    """Three independent signals that the index no longer matches the tree.

    Cheapest first, and each one degrades to a note rather than an error:

    1. The commit recorded in `manifest.json` against the tree's `HEAD`.
    2. The file set discovery finds now against the one `index.state.json`
       recorded -- a set difference over paths, no file reads.
    3. A real sha256 for each file whose mtime is newer than the build's start.
       The mtime only chooses what to hash, so a fresh clone (every mtime
       rewritten) does not read as stale; an edit that preserves the mtime is
       missed, which is why signal 1 exists and `--incremental` re-hashes all.
    """
    fresh = Freshness()

    manifest_file = agent_dir / "manifest.json"
    revision = _read_json(manifest_file).get("source_revision") or {}
    if not isinstance(revision, dict):
        revision = {}
    fresh.indexed_commit = str(revision.get("commit") or "") or None
    fresh.built_dirty = bool(revision.get("dirty"))

    head_changed = _check_head(fresh, repo, idx_dir)
    if revision.get("status_error"):
        fresh.notes.append(
            "git status failed or timed out when the index was built (dirty state unknown)"
        )
    elif fresh.built_dirty:
        fresh.notes.append("the tree had uncommitted changes when the index was built")

    state_file = agent_dir / "index.state.json"
    if not state_file.exists():
        return _inconclusive(
            fresh, "no index.state.json (built by an older version); file-level check skipped"
        )
    try:
        state = json.loads(state_file.read_text(encoding="utf8", errors="replace"))
        if not isinstance(state, dict):
            raise ValueError("not a JSON object")
        recorded: dict[str, str] = dict(state.get("files") or {})
    except (OSError, ValueError, TypeError) as exc:
        fresh.notes.append(f"index.state.json is unreadable ({exc}); file-level check skipped")
        fresh.reasons.append("change-detection state is unreadable")
        fresh.status = "stale"
        return fresh

    if len(recorded) > MAX_FRESHNESS_FILES:
        return _inconclusive(
            fresh,
            f"{len(recorded)} indexed files exceeds the {MAX_FRESHNESS_FILES} scan bound; "
            "file-level check skipped",
        )

    # Re-discover with the build's own filters, or every deliberately excluded
    # file reads as newly added and the index as permanently stale.
    filters = state.get("filters") if isinstance(state.get("filters"), dict) else None
    if filters is None:
        fresh.notes.append(
            "index.state.json records no discovery filters (built by an older version); "
            "comparing against defaults, so any --exclude may show as added files"
        )
    try:
        current = _rediscover(repo, filters or {}, idx_dir)
    except (OSError, ValueError) as exc:
        return _inconclusive(
            fresh, f"could not re-discover the source tree ({exc}); file check skipped"
        )

    # Drop the index's own artifacts: on a non-git tree nothing filters them,
    # and a brand-new index would report its own files as added.
    prefix = _index_prefix(idx_dir, repo)
    if prefix:
        current = {r for r in current if not _under(r, prefix)}

    fresh.files_checked = len(recorded)
    fresh.added = sorted(current - set(recorded))
    fresh.removed = sorted(set(recorded) - current)
    fresh.modified = _modified(repo, recorded, current, _sources_read_after(agent_dir, state_file))
    if head_changed:
        _settle_head(fresh, repo, head_changed, recorded, current)

    for label, items in (
        ("added", fresh.added),
        ("removed", fresh.removed),
        ("modified", fresh.modified),
    ):
        if items:
            fresh.reasons.append(f"{len(items)} {label}")

    fresh.status = "stale" if fresh.reasons else "current"
    return fresh


def _dir_size(path: Path) -> tuple[int, int]:
    """(total bytes, file count) under `path`. Symlinks are not followed."""
    total = 0
    count = 0
    for item in path.rglob("*"):
        try:
            if item.is_symlink() or not item.is_file():
                continue
            total += item.stat().st_size
        except OSError:
            continue
        count += 1
    return total, count


def human_bytes(n: int) -> str:
    """'1.4 MB', in decimal units like `ls -lh --si` and storage bills."""
    step = 1000.0
    value = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if abs(value) < step or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= step
    return f"{value:.1f} GB"


# stats.json key -> label: export._SKIP_STAT_LABELS's categories, reordered
# "most likely to surprise you first". Parse timeouts and crashes keep their
# file node, so they are reported under Parsing instead.
_SKIP_LABELS: tuple[tuple[str, str], ...] = (
    ("skipped_gitignore", "ignored by .gitignore"),
    ("skipped_vendor", "vendor/build directories"),
    ("skipped_dotfile", "dot-directories"),
    ("skipped_binary", "binary"),
    ("skipped_too_large", "over the size ceiling"),
    ("skipped_secret", "secret/credential paths"),
    ("skipped_secret_dir_source", "of which source files under secret-named directories"),
    ("skipped_lfs", "Git LFS pointer files"),
    ("skipped_case_collision", "case collisions"),
    ("skipped_unreadable", "unreadable/inaccessible files"),
    ("skipped_unreadable_dir", "directories that could not be listed (files inside uncounted)"),
    ("skipped_vendor_dir", "vendor/build directories the walk pruned (files inside uncounted)"),
    ("skipped_not_regular", "symlinks and submodule entries"),
    ("skipped_outside", "reached through a directory link out of the repo"),
    ("skipped_undecodable_path", "non-UTF-8 filenames"),
    ("skipped_unsafe_path", "filenames with control or hidden characters"),
)
# Skip counters that are not a count of files the index lacks: a subset of
# another row, or directories. Shown, but kept out of `skipped_total`.
_NOT_IN_SKIPPED_TOTAL = frozenset(
    {"skipped_secret_dir_source", "skipped_unreadable_dir", "skipped_vendor_dir"}
)


def build_gaps(manifest: dict[str, Any], counts: dict[str, Any]) -> dict[str, Any]:
    """What the build left out of the graph: the resource limits it hit (the
    manifest's `incomplete`, as `integrity` reads it) and the files it kept
    without symbols because their parse timed out or crashed."""
    limits = manifest.get("limits_hit")
    limits = dict(limits) if isinstance(limits, dict) else {}
    return {
        "incomplete": bool(
            manifest.get("incomplete") or manifest.get("complete") is False or limits
        ),
        "limits_hit": limits,
        "files_parse_timeout": int(counts.get("skipped_parse_timeout") or 0),
        "files_parse_crash": int(counts.get("skipped_parse_crash") or 0),
    }


def index_status(out: Path | str, repo: Path | str | None = None) -> dict[str, Any]:
    """The full report. Raises FileNotFoundError when there is no index.

    Args:
        out: The `-o` output directory (or the `agent/` directory itself).
        repo: The source tree. Defaults to the index directory's parent,
            which is right for the conventional `<repo>/.r2g` layout.

    Returns:
        A JSON-serialisable dict. `repo2graph index-status --json` prints it
        verbatim, so every key here is public.
    """
    out = Path(out)
    agent = out / "agent" if (out / "agent").is_dir() else out
    manifest_file = agent / "manifest.json"
    if not manifest_file.exists():
        raise FileNotFoundError(
            f"no repo2graph index at {out}: run `repo2graph build <repo> -o {shell_arg(out)}` first"
        )

    manifest = json.loads(manifest_file.read_text(encoding="utf8", errors="replace"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json is not a JSON object")
    stats = _read_json(agent / "stats.json")

    # `out` may be the -o directory or the agent/ directory itself; both
    # resolve to the same index root, whose parent is the default source tree.
    index_root = out.parent if (agent == out and out.name == "agent") else out
    remote = None
    if repo is not None:
        repo_path = Path(repo)
        if not repo_path.is_dir():  # else every indexed file reads as removed
            raise NotADirectoryError(
                f"repository directory does not exist or is not a directory: {repo}"
            )
    else:
        local_root = stored_source_root(agent)
        remote = None if local_root else stored_remote_source(agent)
        repo_path = local_root or index_root.parent

    revision = manifest.get("source_revision") or {}
    if not isinstance(revision, dict):
        revision = {}
    size_bytes, artifact_count = _dir_size(index_root)
    if remote:
        fresh = remote_freshness(remote, agent, out)
    else:
        fresh = compute_freshness(repo_path, index_root, agent)

    old_format = _parse_cache_format(agent / "parse.cache.json")
    from .parse import PARSE_CACHE_FORMAT  # late: `query`/`rag` import this module
    from .query import check_index_format

    try:
        check_index_format(manifest)
    except ValueError as exc:
        fresh.status = "stale"
        fresh.reasons.append(f"{exc}; rebuild")

    if old_format is not None and old_format != PARSE_CACHE_FORMAT:
        fresh.status = "stale"
        fresh.reasons.append(
            f"built by a different extractor (parse cache format {old_format}, "
            f"this version writes {PARSE_CACHE_FORMAT}); rebuild"
        )

    skipped = {key: int(stats.get(key) or 0) for key, _label in _SKIP_LABELS if stats.get(key)}
    from .integrity import verify_artifacts

    try:
        # Counts above come from stats.json, so a truncated artifact needs its own check.
        intact = not verify_artifacts(index_root).errors
    except (OSError, ValueError, RecursionError):
        intact = False
    gaps = build_gaps(manifest, stats)

    return {
        "index": {
            "path": str(index_root),
            "build_id": manifest.get("build_id"),
            "tool_version": manifest.get("tool_version") or manifest.get("version"),
            "schema_version": stats.get("index_schema_version"),
            "created_at": manifest.get("created_at"),
            "age_seconds": _age_seconds(manifest.get("created_at")),
            "size_bytes": size_bytes,
            "size_human": human_bytes(size_bytes),
            "artifact_files": artifact_count,
            "has_vectors": bool(stats.get("has_vectors")),
            "intact": intact,
            "incomplete": gaps["incomplete"],
            "limits_hit": gaps["limits_hit"],
        },
        "source": {
            "repo": manifest.get("repo"),
            "path": str(repo_path),
            "commit": revision.get("commit"),
            "short_commit": revision.get("short_commit"),
            "branch": revision.get("branch"),
            "base_branch": revision.get("base_branch"),
            "merge_base": revision.get("merge_base"),
            "commits_ahead_of_base": revision.get("commits_ahead_of_base"),
            "tag": revision.get("tag"),
            # None: git status could not be trusted (filters disabled), not "clean".
            "dirty": revision.get("dirty"),
            "dirty_unverified": revision.get("dirty_unverified"),
            # False: git status skipped submodule worktrees; None on an older manifest.
            "submodules_checked": revision.get("submodules_checked"),
            "dirty_files": revision.get("dirty_files"),
            "remote_url": revision.get("remote_url"),
            "remote": remote,
        },
        "contents": {
            # Before --max-files / --max-bytes cut any: those are discovered too.
            "files_discovered": int(stats.get("files") or 0)
            + sum(
                int(gaps["limits_hit"].get(k) or 0)
                for k in ("files_dropped_over_max_files", "files_dropped_over_max_bytes")
            ),
            "files_parsed": int(stats.get("parsed") or 0),
            "nodes": int(stats.get("nodes") or 0),
            "edges": int(stats.get("edges") or 0),
            "symbols": sum(
                v for k, v in stats.items() if k.startswith("symbol:") and isinstance(v, int)
            ),
            "symbols_by_kind": {
                key.split(":", 1)[1]: int(value)
                for key, value in sorted(stats.items())
                if key.startswith("symbol:") and isinstance(value, int)
            },
            "edges_by_type": {
                key.split(":", 1)[1]: int(value)
                for key, value in sorted(stats.items())
                if key.startswith("edge:") and isinstance(value, int)
            },
            "languages": dict(stats.get("languages") or {}),
        },
        "discovery": {
            "mode": stats.get("discovery"),
            "skipped": skipped,
            "skipped_total": sum(v for k, v in skipped.items() if k not in _NOT_IN_SKIPPED_TOTAL),
        },
        "parsing": {
            "parse_errors": int(stats.get("parse_errors") or 0),
            "files_with_parse_errors": int(stats.get("files_with_parse_errors") or 0),
            "cpp_fallback_files": int(stats.get("cpp_fallback_files") or 0),
            "files_parse_timeout": gaps["files_parse_timeout"],
            "files_parse_crash": gaps["files_parse_crash"],
        },
        "freshness": fresh.to_dict(),
    }


def _age_seconds(created_at: Any) -> int | None:
    """Seconds since `created_at`, or None when it is absent or unparseable."""
    if not isinstance(created_at, str) or not created_at:
        return None
    try:
        when = datetime.fromisoformat(created_at)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, int((datetime.now(UTC) - when).total_seconds()))


def format_age(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 5400:
        return f"{seconds // 60}m ago"
    if seconds < 172800:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _parsing_lines(par: dict[str, Any]) -> list[str]:
    lines = []
    if par["files_with_parse_errors"]:
        lines.append(
            f"  parse errors   {par['parse_errors']} error(s) in "
            f"{par['files_with_parse_errors']} file(s)"
        )
    else:
        lines.append("  parse errors   none")
    no_symbols = par.get("files_parse_timeout", 0) + par.get("files_parse_crash", 0)
    if no_symbols:
        lines.append(
            f"  no symbols     {no_symbols} file(s) indexed bare: "
            f"{par['files_parse_timeout']} parse timeout(s), {par['files_parse_crash']} crash(es)"
        )
    if par["cpp_fallback_files"]:
        lines.append(f"  cpp fallback   {par['cpp_fallback_files']} file(s)")
    return lines


def format_status(report: dict[str, Any]) -> str:
    """The human rendering. `--json` prints `index_status()` instead."""
    idx = report["index"]
    src = report["source"]
    con = report["contents"]
    dis = report["discovery"]
    par = report["parsing"]
    fresh = report["freshness"]

    mark = {"current": "[CURRENT]", "stale": "[STALE]", "unknown": "[UNKNOWN]"}[fresh["status"]]
    doctor = f"[CORRUPT] run `repo2graph doctor {shell_arg(idx['path'])}`"
    mark = mark if idx.get("intact", True) else doctor
    if idx.get("incomplete"):
        mark += " [INCOMPLETE]"
    lines = [
        f"repo2graph index-status  {mark}",
        "=" * 62,
        "",
        "Source",
    ]
    if src["commit"]:
        head = f"  commit         {src['short_commit'] or src['commit'][:10]}"
        if src["tag"]:
            head += f"  tag={src['tag']}"
        lines.append(head)
        branch = f"  branch         {src['branch'] or '(detached)'}"
        if src["base_branch"]:
            branch += f"  base={src['base_branch']}"
            if src["commits_ahead_of_base"] is not None:
                branch += f" (+{src['commits_ahead_of_base']} commits)"
        lines.append(branch)
        dirty = "unknown" if src["dirty"] is None else ("yes" if src["dirty"] else "no")
        if src["dirty"] and src["dirty_files"]:
            dirty = f"yes ({src['dirty_files']} file(s) uncommitted at build time)"
        lines.append(f"  dirty at build {dirty}")
    else:
        lines.append("  commit         (not a git repository)")
    if src.get("remote"):
        lines.append(f"  remote         {src['remote']}")
    else:
        lines.append(f"  path           {src['path']}")

    lines += [
        "",
        "Index",
        f"  built          {format_age(idx['age_seconds'])}  ({idx['created_at'] or 'unknown'})",
        f"  size           {idx['size_human']} across {idx['artifact_files']} artifact file(s)",
        f"  tool version   {idx['tool_version'] or 'unknown'}",
        f"  dense vectors  {'yes' if idx['has_vectors'] else 'no (BM25 only)'}",
    ]
    if idx.get("incomplete"):
        limits = ", ".join(f"{k}={v}" for k, v in sorted(idx["limits_hit"].items()))
        lines.append(f"  complete       no: the build hit a limit ({limits or 'unrecorded'})")
    lines += [
        "",
        "Contents",
        f"  files          {con['files_parsed']} parsed of {con['files_discovered']} discovered",
        f"  symbols        {con['symbols']}"
        + (
            "  (" + ", ".join(f"{k}={v}" for k, v in con["symbols_by_kind"].items()) + ")"
            if con["symbols_by_kind"]
            else ""
        ),
        f"  nodes / edges  {con['nodes']} / {con['edges']}",
    ]
    if con["edges_by_type"]:
        by_type = ", ".join(f"{k}={v}" for k, v in con["edges_by_type"].items())
        lines.append(f"  edge types     {by_type}")
    if con["languages"]:
        langs = ", ".join(f"{k}={v}" for k, v in con["languages"].items())
        lines.append(f"  languages      {langs}")

    lines += ["", "Discovery"]
    lines.append(
        f"  mode           {dis['mode']}"
        + ("  (git ls-files)" if dis["mode"] == "git" else "  (os.walk; .gitignore not consulted)")
    )
    if dis["skipped"]:
        lines.append(f"  skipped        {dis['skipped_total']} file(s)")
        for key, label in _SKIP_LABELS:
            if dis["skipped"].get(key):
                lines.append(f"                   {dis['skipped'][key]:>6}  {label}")
    else:
        lines.append("  skipped        nothing")

    lines += ["", "Parsing", *_parsing_lines(par)]

    lines += ["", "Freshness"]
    if fresh["status"] == "current":
        lines.append(f"  up to date     {fresh['files_checked']} indexed file(s) match the tree")
    else:
        for reason in fresh["reasons"]:
            lines.append(f"  out of date    {reason}")
        for label in ("added", "removed", "modified"):
            shown = fresh[label]
            total = fresh["counts"][label]
            if shown:
                more = f" ... and {total - len(shown)} more" if total > len(shown) else ""
                lines.append(f"    {label}: " + ", ".join(shown) + more)
    for note in fresh["notes"]:
        lines.append(f"  note           {note}")

    if fresh["status"] == "stale":
        lines += [
            "",
            "Refresh it (only re-parses what changed): re-run the command that built it,",
            "with --incremental added. Keep all its flags (filters, limits, --formats):",
            "dropping one silently widens or reshapes the index.",
            f"  repo2graph build {shell_arg(src['path'])} -o {shell_arg(idx['path'])}"
            " ... --incremental",
        ]
    return "\n".join(lines)


# --- Whether `build --incremental` would write the index that is already there.

#: The key in `local.json` that `record` writes.
RECORD = "unchanged_check"
_MAX_LOCAL_BYTES = 8 << 20
# Clean-text digests kept for the next build: ~44 bytes each in local.json, so
# at most ~4.4 MB on disk and ~12 MB held while a build reads them (~6 ms to parse).
_MAX_CLEAN_TEXTS = 100_000

# Flags that cannot change an artifact. Every other flag, including one added
# later and not listed here, is part of the key. `repo` and `out` go in resolved.
_NEUTRAL_FLAGS = frozenset(
    "allow_symlink_out cmd debug explicit_flags force func incremental jobs lock_timeout "
    "neo4j_database neo4j_uri out repo watch watch_interval watch_quiet".split()
)
# Build outcomes that depend on timing, or that the next build should retry.
# `skipped_*` counters that chunking and export add to the manifest's counts;
# a rediscovery of the tree never produces them (see `_sources_match`).
_EXPORT_TIME_COUNTERS = frozenset({"skipped_secret_chunks"})

_UNREPEATABLE_STATS = (
    "files_changed_during_build",  # a source read twice gave two different bytes
    "grammar_unavailable",
    "parse_cache_invalidated",
    "scip_error",
    "skipped_parse_crash",
    "skipped_parse_timeout",
)


def _ineligible(args: argparse.Namespace, config: BuildConfig) -> bool:
    return bool(
        # Co-change reads history through replace refs, grafts, .mailmap and a timeout.
        getattr(args, "git_history", 0)
        # Depend on the clock, or on a rebuild's own warnings.
        or config.max_build_seconds
        or config.max_memory_mb
        or config.parse_policy == "warn"
        # A build that writes secrets through also re-applies restrictive file modes.
        or config.include_secrets
        or config.secret_policy not in ("redact-match", "exclude-file")
    )


def _code_fingerprint() -> list[tuple[str, int, int]]:
    """This package's own files: a source checkout changes without a version bump."""
    out = []
    with os.scandir(Path(__file__).parent) as entries:
        for e in entries:
            if e.name.endswith((".py", ".pyd", ".so")):
                st = e.stat()
                out.append((e.name, st.st_size, st.st_mtime_ns))
    return sorted(out)


def build_key(
    args: argparse.Namespace,
    config: BuildConfig,
    repo: Path,
    outdir: Path,
    exclude: Sequence[str] | None,
) -> str | None:
    """Digest of everything but file contents and git state that decides the artifacts.

    None when this build cannot be proved repeatable. Computed before the build
    starts, so an input that changes while it runs no longer matches.
    """
    if _ineligible(args, config):
        return None
    from . import __version__
    from .imports import repo_context
    from .parse import PARSE_CACHE_FORMAT, parse_cache_identity

    flags = {k: v for k, v in vars(args).items() if k not in _NEUTRAL_FLAGS}
    try:
        scip = compute_file_checksum(config.scip_index) if config.scip_index else None
        parts = [
            __version__,
            sys.version,
            _code_fingerprint(),
            sorted((k, v) for k, v in os.environ.items() if k.startswith("REPO2GRAPH_")),
            str(repo.resolve()),
            str(outdir.resolve()),
            sorted(flags.items()),
            sorted(asdict(config).items()),
            list(exclude or []),
            PARSE_CACHE_FORMAT,
            sorted(parse_cache_identity(config).items()),
            # go.mod and Cargo.toml decide imports even when they are not indexed.
            sorted(repo_context(repo).items()),
            scip,
        ]
    except OSError:
        return None
    key = hashlib.sha256(repr(parts).encode("utf8", "surrogateescape")).hexdigest()
    if scip is not None:
        _SCIP_DIGEST_OF_KEY[key] = scip
    return key


# build key -> the SCIP file digest hashed into it, so `record` can tell whether
# the resolver read that same file (an index outside the repository is not
# covered by the source checks). Process-local, like the key itself.
_SCIP_DIGEST_OF_KEY: dict[str, str] = {}


def record(outdir: Path, key: str | None, g: Any, performance: dict[str, Any]) -> None:
    """Note in `local.json` that `key` produced the index now in `outdir`."""
    if key is None or g.limits_hit or any(g.stats.get(s) for s in _UNREPEATABLE_STATS):
        return
    scip = getattr(getattr(g, "config", None), "scip_index", None)
    if scip and getattr(g, "scip_digest", None) != _SCIP_DIGEST_OF_KEY.get(key):
        return  # the key hashed one SCIP file, the resolver read another: no reuse
    try:
        local = json.loads(read_bounded(outdir / LOCAL_FILE, _MAX_LOCAL_BYTES))
        if not isinstance(local, dict):
            return
        local[RECORD] = {
            "key": key,
            "manifest": compute_file_checksum(artifact_path(outdir, "manifest.json")),
            "performance": performance,
        }
        # Over the cap, a subset rather than none: a missing digest only means a rescan.
        clean = sorted(g.clean_texts.digests)[:_MAX_CLEAN_TEXTS]
        local[RECORD]["scan"] = {"clean": clean, "seal": _seal(outdir, key, clean)}
        with atomic_write(outdir / LOCAL_FILE, "w", encoding="utf8", newline="\n") as fh:
            fh.write(json.dumps(local, indent=2) + "\n")
    except (OSError, ValueError):
        pass  # no record only means the next build is a full one


def _seal(outdir: Path, key: str, clean: list[str]) -> str:
    """This machine's signature over a build's secret-scan verdicts.

    Covers the parse cache too, since the MCP server reuses both unasked, and
    the scanner by content, which `key` knows only by size and mtime.
    """
    here = Path(__file__).parent
    parts = [
        "scan-1",
        key,
        clean,
        compute_file_checksum(artifact_path(outdir, "parse.cache.json")),
        *(compute_file_checksum(here / f) for f in ("security.py", "chunks.py", "graph.py")),
    ]
    return compute_machine_marker(json.dumps(parts))


def scan_clean(outdir: Path, key: str | None) -> list[str] | None:
    """Digests of the texts the last build scanned for secrets and found none in.

    None unless this machine signed them for exactly this build key and this
    code, so nothing an index brings from elsewhere can switch a scan off.
    """
    if key is None or is_foreign_index(outdir):
        return None
    try:
        scan = json.loads(read_bounded(outdir / LOCAL_FILE, _MAX_LOCAL_BYTES))[RECORD]["scan"]
        clean = scan["clean"]
        if hmac.compare_digest(str(scan["seal"]).encode(), _seal(outdir, key, clean).encode()):
            return list(clean)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def check(
    outdir: Path,
    key: str | None,
    repo: Path,
    include: Sequence[str] | None,
    exclude: Sequence[str] | None,
    config: BuildConfig,
) -> dict[str, Any] | None:
    """The build report to give instead of building, or None to build."""
    if key is None:
        return None
    try:
        manifest, performance = _recorded(outdir, key)
        state = json.loads(_read_regular(artifact_path(outdir, "index.state.json")))
        # Sources before artifacts: usually the ones that changed, and the smaller.
        if not _sources_match(repo, state["files"], manifest["counts"], include, exclude, config):
            return None
        if not _artifacts_intact(outdir, manifest):
            return None
        # Last: a dozen git processes.
        if manifest["source_revision"] != get_source_provenance(repo):
            return None
        return {
            "out": str(outdir),
            "written": manifest["written"],
            "stats": manifest["counts"],
            "chunks": state["chunks"],
            "incremental": {"cached": len(state["files"]), "reparsed": 0},
            "unchanged": True,
            "build_id": manifest["build_id"],
            "performance": performance,
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _recorded(outdir: Path, key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(manifest, performance) of the build `key` describes; ValueError if it is not this one."""
    # The marker is keyed to this machine, so a shipped index cannot vouch for itself.
    if is_foreign_index(outdir):
        raise ValueError("foreign index")
    noted = json.loads(read_bounded(outdir / LOCAL_FILE, _MAX_LOCAL_BYTES))[RECORD]
    manifest_path = artifact_path(outdir, "manifest.json")
    if noted["key"] != key or noted["manifest"] != compute_file_checksum(manifest_path):
        raise ValueError("another build")
    manifest = json.loads(manifest_path.read_bytes())
    # A status git could not give is not a state to compare against.
    if manifest["source_revision"].get("status_error"):
        raise ValueError("git status unknown")
    return manifest, dict(noted["performance"])


def _read_regular(path: Path) -> bytes:
    """`path` read whole, refusing anything but a regular file.

    Opened without blocking and checked on the descriptor: an idle FIFO at an
    artifact's name would otherwise park the build inside its lock, and a
    check on the path alone can be swapped out from under the open.
    """
    import stat

    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            return fh.read()
    finally:
        if fd != -1:
            os.close(fd)


def _artifacts_intact(outdir: Path, manifest: dict[str, Any]) -> bool:
    """Every artifact the manifest lists is still the file that was checksummed."""
    known = {f"{section}/{name}" for name, sections in SECTIONS.items() for section in sections}
    if any(_is_link_like(p) for p in (outdir, outdir / "agent", outdir / "human")):
        return False
    for rel in manifest["written"]:
        if rel == "agent/manifest.json":
            continue  # checked against the record
        path = outdir / rel
        if rel not in known or _is_link_like(path) or not path.is_file():
            return False  # is_file(): a FIFO or device is not an artifact to checksum
        if manifest["checksums"][rel] != compute_file_checksum(path):
            return False
    return True


def _sources_match(
    repo: Path,
    hashes: dict[str, str],
    counts: dict[str, Any],
    include: Sequence[str] | None,
    exclude: Sequence[str] | None,
    config: BuildConfig,
) -> bool:
    """Discovery finds the same files, skips the same others, and no file's bytes changed."""
    from .discovery import discover

    found: Counter[str] = Counter()
    files = list(discover(repo, include, exclude, stats=found, config=config, announce=False))
    if [rel for rel, _ in files] != list(hashes):
        return False
    # Discovery's own counters only: `skipped_secret_chunks` and the like are
    # export-time totals rediscovery never produces, and must not fail the match.
    skips = {
        k: v
        for k, v in counts.items()
        if k.startswith(("skipped_", "discovery")) and k not in _EXPORT_TIME_COUNTERS
    }
    if skips != dict(found):
        return False
    return all(_sha256(path) == hashes[rel] for rel, path in files)


def _sha256(path: Path) -> str:
    from .graph import _safe_open

    with _safe_open(path) as fh:
        # cast: typeshed's overloads moved between mypy 2.4 and 2.5; the handle is a buffered reader.
        return hashlib.file_digest(cast("io.BufferedReader", fh), "sha256").hexdigest()
