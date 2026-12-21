"""Background index builds, so a first tool call need not block for a minute.

Synchronous build on the first call stays the default (a build that outlives its
client still leaves an index, so the retry is instant). `--async-build` is for a
very large repository behind a short client timeout: the caller gets a handle to
poll instead.

Progress is an estimate and labelled as one: elapsed time against a rate
estimated from the file count, capped below 100 until the build finishes.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --- `repo2graph build --watch`: rebuild incrementally when the tree changes (#392).

Snapshot = dict[str, tuple[int, int]]

#: Seconds between polls, and of stillness before a rebuild, by default.
DEFAULT_INTERVAL = 1.0
DEFAULT_QUIET = 1.0
#: Files per second of poll interval: polling is a stat per file, so a large
#: tree is polled less often rather than kept busy (100,000 files -> 2 s).
FILES_PER_INTERVAL_SECOND = 50_000


def snapshot(
    root: Path,
    skip_dirs: Iterable[str],
    out_dir: Path | None = None,
    include_globs: Iterable[str] | None = None,
) -> Snapshot:
    """{relative path: (mtime_ns, size)} for every file a build could look at.

    The candidate set is discovery's own, not a second approximation of it (#483).
    Its path-level exclusions are repeated here, `include_globs` rescuing a
    skipped directory as they do there; the content-level ones (binary,
    over-size, secret path) are not, because they would cost a read per file per
    poll and a needless rebuild is cheaper than one that never happens.
    """
    from .discovery import candidate_files, matches_any, walk_skip_dirs
    from .parse import _SWAP_DIR_RE

    root = root.resolve()
    skip = set(skip_dirs)
    include = list(include_globs or ())
    # A path prefix computed once: resolving each file would cost a syscall per
    # file per poll, and would drop symlinks that point out of the tree.
    out_parts: tuple[str, ...] | None = None
    if out_dir is not None:
        try:
            out_parts = out_dir.resolve().relative_to(root).parts
        except ValueError:
            out_parts = None  # an outdir outside the tree excludes nothing in it
    found: Snapshot = {}
    for p in candidate_files(root, walk_skip_dirs(skip, include)):
        try:
            rel = p.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        if any(part in skip for part in parts[:-1]) and not (
            include and matches_any(rel.as_posix(), include)
        ):
            continue
        if out_parts is not None and parts[: len(out_parts)] == out_parts:
            continue
        # BuildLock's sibling lock file, and dump_all's staging and backup
        # directories -- the three things under the root that a build writes
        # and never indexes.
        if rel.name.startswith(".") and rel.name.endswith(".r2glock"):
            continue
        if any(_SWAP_DIR_RE.match(part) for part in parts[:-1]):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        found[rel.as_posix()] = (st.st_mtime_ns, st.st_size)
    return found


def poll_interval(n_files: int, requested: float = DEFAULT_INTERVAL) -> float:
    return max(requested, n_files / FILES_PER_INTERVAL_SECOND)


def watch(
    take_snapshot: Callable[[], Snapshot],
    rebuild: Callable[[], object],
    *,
    interval: float = DEFAULT_INTERVAL,
    quiet: float = DEFAULT_QUIET,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    max_rebuilds: int | None = None,
    baseline: Snapshot | None = None,
) -> int:
    """Poll until interrupted (or `max_rebuilds` rebuilds); return how many ran.

    `baseline` says the tree was snapshotted before the index being watched was
    built: one reconciling (incremental, and so cheap) rebuild is scheduled at
    once, since an edit made while that build ran may or may not be in it.
    After every rebuild the tree is snapshotted again; a difference from what
    the rebuild started from is a change still to pick up, never absorbed.
    """
    last = take_snapshot()
    changed_at: float | None = clock() if baseline is not None else None
    rebuilds = 0
    while max_rebuilds is None or rebuilds < max_rebuilds:
        sleep(interval)
        current = take_snapshot()
        if current != last:
            last, changed_at = current, clock()
            continue
        if changed_at is not None and clock() - changed_at >= quiet:
            changed_at = None
            rebuild()
            rebuilds += 1
            after = take_snapshot()
            if after != last:
                changed_at = clock()
            last = after
    return rebuilds


# --- Building an index on the project's own initiative, rather than on request.

#: Formats the served index needs: retrieval reads `chunks.jsonl`, and
#: `repo_map` reads the overview. Anything else is cost with no reader.
AUTO_BUILD_FORMATS = {"jsonl", "overview"}

#: Commits of history an auto-built index reads for CO_CHANGE edges, as docs/cli.md's example.
AUTO_BUILD_GIT_HISTORY = 200

#: Written into an index built on the tool's own initiative.
AUTO_BUILD_GITIGNORE = "# written by repo2graph: an auto-built index holds full source text\n*\n"

#: An organisation's own secret rules (`repo2graph-mcp --secret-keyword/--secret-dir`).
#: Process-wide, set once by `mcp.server.main` before the first tool call: one
#: server serves one repository under one policy. A dict, so that every importer
#: shares the one object and sees a later assignment.
SECRET_RULES: dict[str, list[str]] = {"keywords": [], "dirs": []}


def _is_auto_built(out: Path) -> bool:
    """Whether `build_index` wrote the index at `out`; any other build drops the mark."""
    from .export import LOCAL_FILE
    from .status import _read_json

    return _read_json(out / LOCAL_FILE).get("auto_built") is True


def _is_users_own(out: Path) -> bool:
    from .export import path as artifact_path

    return artifact_path(out, "manifest.json").is_file() and not _is_auto_built(out)


def _may_refresh(repo: Path, out: Path) -> bool:
    """Whether `out` is this module's own index *of `repo`*: the auto-built mark
    says who built it, `source_root` says from what, and a refresh needs both,
    or two servers sharing one `--out` would overwrite each other's index."""
    from .export import LOCAL_FILE
    from .status import _read_json

    local = _read_json(out / LOCAL_FILE)
    root = local.get("source_root")
    return (
        local.get("auto_built") is True
        and isinstance(root, str)
        and bool(root)
        and Path(root).resolve() == Path(repo).resolve()
    )


def _redaction_floor(out: Path, config_kw: dict[str, Any]) -> None:
    """Keep a refresh from weakening the redaction the served index already has.

    The repository's config is reloaded on every refresh; a `secret-policy`
    change to `warn-only` or `off` is an operator decision for `repo2graph
    build`, not something a background rebuild adopts on its own.
    """
    from .export import path as artifact_path
    from .status import _read_json

    held = _read_json(artifact_path(out, "manifest.json")).get("secret_filter_policy")
    # `exclude-file` is kept whatever the config now says (an absent setting
    # means the default, `redact-match`, which would be a downgrade); a
    # `redact-match` index is only kept from the policies that stop redacting,
    # so moving it up to `exclude-file` stays possible.
    if held == "exclude-file" or (
        held == "redact-match"
        and config_kw.get("secret_policy", "redact-match") in ("warn-only", "off")
    ):
        config_kw["secret_policy"] = held


def build_index(
    repo: Path, out: Path, *, refresh: bool = False, replace_auto: bool = False
) -> bool:
    """Index `repo` into `out`, in-process, silent on stdout; False if it stood down.

    `refresh` is the background rebuild of an index this module built: it
    stops, under the build lock, if that index has meanwhile been replaced by
    one it may not touch (built by hand, or from another repository).
    `replace_auto` is `setup` rebuilding a stale auto-built index: rechecked under
    the lock, and held to the redaction it was built with.
    """
    import argparse

    from .chunks import iter_chunks
    from .config import build_options
    from .config import load as load_repo_config
    from .export import LOCAL_GITIGNORES, atomic_write, dump_all, load_parse_cache
    from .graph import build
    from .integrity import validate_outdir
    from .lock import BuildLock
    from .parse import BuildConfig
    from .status import build_key, record, scan_clean

    was_users_own = _is_users_own(out)  # first, so a build by hand during the rest is noticed
    # dump_all's swap deletes whatever is at `out`, which a misconfigured client
    # may have pointed at a real directory. ValueError, not SystemExit: a live
    # stdio server must answer the tool call rather than exit.
    validate_outdir(out, repo_root=repo)
    # The repo's own config file (#391), as `repo2graph build` there would read
    # it. A ConfigError is a ValueError, answered like the one above. The
    # server's --secret-keyword/--secret-dir are its CLI flags: when given they
    # replace the file's lists, as on the command line.
    config_kw, build_kw = build_options(load_repo_config(repo).values)
    # Co-change is local `git log`, no network; without it every `include_cochange`
    # answer is empty (#11). The repo's config file still decides, 0 included.
    build_kw.setdefault("git_history", AUTO_BUILD_GIT_HISTORY)
    if SECRET_RULES["keywords"]:
        config_kw["extra_secret_keywords"] = list(SECRET_RULES["keywords"])
    if SECRET_RULES["dirs"]:
        config_kw["extra_secret_dirs"] = list(SECRET_RULES["dirs"])
    # The same lock `repo2graph build` takes: without it two servers (or a
    # server and a CLI build) pointed at one index interleave their swaps.
    with BuildLock(out):
        if _is_users_own(out) and not was_users_own:
            return False  # the user built one while this got ready or waited for the lock
        if refresh:
            if not _may_refresh(repo, out):
                return False  # superseded since the refresh was admitted
            _redaction_floor(out, config_kw)
        elif replace_auto:
            if not _is_auto_built(out):
                return False  # built by hand since setup looked: not setup's to replace
            _redaction_floor(out, config_kw)
        config = BuildConfig(output_dir=str(out), **config_kw)
        # Nobody asked for --incremental, so reuse only what this machine signed.
        # History only adds CO_CHANGE edges, never changes a parse or a secret scan, so
        # it stays out of the key: in it, `build_key` gives None and every refresh reparses.
        keyed = {k: v for k, v in build_kw.items() if k != "git_history"}
        key = build_key(argparse.Namespace(**keyed), config, repo, out, None)
        cache = load_parse_cache(out, config)
        clean = scan_clean(out, key)
        graph = build(
            repo,
            config=config,
            cache=None if clean is None else cache,
            clean=clean or (),
            **build_kw,
        )
        dump_all(graph, iter_chunks(graph), out, AUTO_BUILD_FORMATS, auto_built=True)
        record(out, key, graph, {})
    # Nobody asked for this index, so nobody decided to commit it: chunks.jsonl
    # carries full source text, and `git add -A` would publish it. An explicit
    # `repo2graph build` keeps the narrower ignore file, because committing an
    # index on purpose is a supported workflow (the Action's commit-branch).
    ignore = out / ".gitignore"
    if (
        not ignore.exists()
        or ignore.read_text(encoding="utf8", errors="replace") in LOCAL_GITIGNORES
    ):
        with atomic_write(ignore, "w", encoding="utf8", newline="\n") as fh:
            fh.write(AUTO_BUILD_GITIGNORE)
    # As `repo2graph build` does, after the lock (the cache takes it): the server opens it.
    from .cli_build import _save_query_cache

    _save_query_cache(out)
    return True


#: Shortest gap between background refreshes of one index, so a tree that never
#: settles is not rebuilt on every tool call.
REFRESH_GAP_S = 10.0
# index directory -> when its refresh may next start (inf while one runs).
_next_refresh: dict[Path, float] = {}
# index directories whose last refresh failed.
_refresh_failed: set[Path] = set()
_refresh_lock = threading.Lock()


def refresh_in_background(repo: Path, out: Path) -> bool:
    """Rebuild a stale index on a thread; True when one is running now.

    False in the gap after one finished (nothing is running, so the caller
    must not promise a refresh), and after a failed one, though that is tried
    again once the gap has passed.

    Only an index this module built itself, from `repo`: rebuilding one the
    user made would drop the formats they asked for, and one from another
    repository is not this server's to replace.
    """
    if not _may_refresh(repo, out):
        return False
    out = out.resolve()
    with _refresh_lock:
        working = out not in _refresh_failed
        if time.monotonic() < _next_refresh.get(out, 0.0):
            # Running, not merely cooling down after the last one.
            return working and _next_refresh[out] == float("inf")
        _next_refresh[out] = float("inf")

    def run() -> None:
        from .events import diagnostic

        failed = True
        try:
            build_index(repo, out, refresh=True)
            failed = False
        except Exception as exc:  # noqa: BLE001 - the old index still serves; say why it is old
            diagnostic(f"repo2graph: could not refresh {out}: {exc}")
        finally:
            with _refresh_lock:
                (_refresh_failed.add if failed else _refresh_failed.discard)(out)
                _next_refresh[out] = time.monotonic() + REFRESH_GAP_S

    try:
        threading.Thread(target=run, name="r2g-refresh", daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - thread startup failure must not break callers
        from .events import diagnostic

        with _refresh_lock:
            _next_refresh.pop(out, None)
        diagnostic(f"repo2graph: could not start refresh for {out}: {exc}")
        return False
    return working


# Rough parse rate (files/second), for an eta of the right order of magnitude.
FILES_PER_SECOND = 120.0
# Progress never reports beyond this until the build actually completes.
MAX_REPORTED_PROGRESS = 99
# A build that has produced no estimate yet still reports something non-zero,
# so a client can tell "starting" from "stuck".
MIN_REPORTED_PROGRESS = 1
# Tasks TaskManager._by_id retains; the oldest finished ones are evicted first,
# and a task still BUILDING never is.
MAX_TRACKED_TASKS = 1000

BUILDING = "building"
READY = "ready"
FAILED = "failed"


@dataclass
class BuildTask:
    """One background index build.

    Attributes:
        task_id: Opaque handle the caller polls with.
        status: "building", "ready" or "failed".
        error: Human-readable failure message when status is "failed".
        started_at: Monotonic start time.
        finished_at: Monotonic completion time, or None.
        estimated_s: Predicted duration, used for progress and eta.
    """

    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: str = BUILDING
    error: str | None = None
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    estimated_s: float = 1.0

    def _elapsed(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def progress_pct(self) -> int:
        """Completion estimate, 0-100. Never reaches 100 while still building."""
        if self.status == READY:
            return 100
        if self.status == FAILED:
            return 0
        fraction = self._elapsed() / max(self.estimated_s, 0.001)
        pct = int(fraction * 100)
        return max(MIN_REPORTED_PROGRESS, min(pct, MAX_REPORTED_PROGRESS))

    def eta_s(self) -> int:
        """Estimated seconds remaining; 0 once the build has settled."""
        if self.status != BUILDING:
            return 0
        return max(0, round(self.estimated_s - self._elapsed()))

    def snapshot(self) -> dict[str, Any]:
        """The status document `repo_build_status` returns."""
        return {
            "task_id": self.task_id,
            "status": self.status,
            "progress_pct": self.progress_pct(),
            "eta_s": self.eta_s(),
            "error": self.error,
            # Named so nobody mistakes the number above for a measurement.
            "progress_is_estimated": True,
        }


class TaskManager:
    """Owns at most one in-flight build per index directory.

    Two concurrent builds of one directory would race through `atomic_write`, so
    a second request joins the existing task.

    Args:
        builder: Callable taking `(repo, out)` that performs the build. Injected
            so tests need not parse a real repository.
        estimator: Callable taking `repo` and returning an estimated duration in
            seconds. Injected for the same reason.
    """

    def __init__(
        self,
        builder: Callable[[Any, Any], None] | None = None,
        estimator: Callable[[Any], float] | None = None,
    ) -> None:
        self._builder = builder or _default_builder
        self._estimator = estimator or _default_estimator
        self._lock = threading.Lock()
        self._by_dir: dict[str, BuildTask] = {}
        # Oldest-first for eviction; `start()` only ever adds new ids.
        self._by_id: OrderedDict[str, BuildTask] = OrderedDict()

    def start(self, repo: str | Path, out: str | Path) -> BuildTask:
        """Begin (or join) a background build for `out`.

        Args:
            repo: Repository to index.
            out: Index directory to write.

        Returns:
            The task covering this build, new or already running.
        """
        key = str(out)
        with self._lock:
            existing = self._by_dir.get(key)
            if existing is not None and existing.status == BUILDING:
                return existing
            est = 1.0 if self._estimator is _default_estimator else self._estimate(repo)
            task = BuildTask(estimated_s=est)
            self._by_dir[key] = task
            self._by_id[task.task_id] = task
            self._evict_locked()

        thread = threading.Thread(
            target=self._run,
            args=(task, repo, out),
            name=f"repo2graph-build-{task.task_id[:8]}",
            daemon=True,
        )
        thread.start()
        return task

    def _evict_locked(self) -> None:
        """Drop the oldest finished tasks once `_by_id` exceeds MAX_TRACKED_TASKS.

        Caller must hold self._lock. BUILDING tasks are never evicted, so the
        map can briefly exceed the cap.
        """
        if len(self._by_id) <= MAX_TRACKED_TASKS:
            return
        for task_id, task in list(self._by_id.items()):
            if len(self._by_id) <= MAX_TRACKED_TASKS:
                break
            if task.status == BUILDING:
                continue
            del self._by_id[task_id]

    def _estimate(self, repo: str | Path) -> float:
        try:
            return max(1.0, float(self._estimator(repo)))
        except Exception:  # noqa: BLE001 - resilience boundary: custom estimator failure falls back to 1.0s
            return 1.0

    def _run(self, task: BuildTask, repo: str | Path, out: str | Path) -> None:
        if self._estimator is _default_estimator:
            est = self._estimate(repo)
            with self._lock:
                task.estimated_s = est
        try:
            self._builder(repo, out)
        except BaseException as exc:  # noqa: BLE001 - resilience boundary: background worker thread must capture task failure
            # BaseException: a SystemExit must still mark the task failed.
            with self._lock:
                task.error = f"{type(exc).__name__}: {exc}"
                task.status = FAILED
                task.finished_at = time.monotonic()
            from .events import emit

            emit("index_build_failed", level="error", task_id=task.task_id, error=task.error)
            return
        with self._lock:
            task.status = READY
            task.finished_at = time.monotonic()

    def get(self, task_id: str) -> BuildTask | None:
        """The task with this id, or None if it was never issued."""
        with self._lock:
            return self._by_id.get(task_id)

    def for_dir(self, out: str | Path) -> BuildTask | None:
        """The most recent task for this index directory, or None."""
        with self._lock:
            return self._by_dir.get(str(out))


def _default_estimator(repo: str | Path) -> float:
    """Guess a build's duration from how many files discovery finds.

    Args:
        repo: Repository directory.

    Returns:
        Estimated seconds, never less than one.
    """
    try:
        from .discovery import discover

        count = sum(1 for _ in discover(Path(repo)))
    except OSError:
        return 1.0
    return max(1.0, count / FILES_PER_SECOND)


def _default_builder(repo: str | Path, out: str | Path) -> None:
    """Build an index the same way the synchronous path does."""

    build_index(Path(repo), Path(out))


BUILDING_MESSAGE = (
    "the index for this repository is still being built. Call "
    "repo_build_status with task_id {task_id!r} to check; roughly {eta_s}s "
    "remaining ({progress_pct}% done, estimated)."
)

FAILED_MESSAGE = (
    "the index build failed and no index is available: {error}. Fix the cause "
    "and rebuild with `repo2graph build <repo> -o <out>`, or restart this "
    "server to retry."
)
