"""CO_CHANGE edges (and --git-authors) from a bounded read of `git log` (#315)."""

from __future__ import annotations

import itertools
import re
import subprocess
import threading
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import IO, TYPE_CHECKING

from .edgemeta import METHOD_GIT_LOG
from .events import diagnostic
from .integrity import GIT_HARDENING_ARGS, _clean_git_env, run_git

if TYPE_CHECKING:
    from .graph import Graph

# Co-change signal saturates long before this many commits.
MAX_COCHANGE_COMMITS = 5000
# Bytes of `git log` output read: one vendor-import commit can emit an unbounded
# path list within any commit count. Enforced while streaming, then git is killed.
MAX_COCHANGE_BYTES = 10 * 1024 * 1024  # 10 MB
# Wall clock for the whole `git log` read.
COCHANGE_TIMEOUT = 120
_COCHANGE_READ_BLOCK = 64 * 1024
# How long to wait for a killed child (and the thread reading it) to go away.
_COCHANGE_REAP_TIMEOUT = 10


def _read_capped(stream: IO[bytes], limit: int) -> tuple[bytes, bool]:
    """Read at most `limit` bytes from `stream`, and report whether there were more.

    Reads one byte past the cap: the only way to tell "exactly `limit`" from
    "larger" without reading the rest.
    """
    buf = bytearray()
    while len(buf) <= limit:
        block = stream.read(min(_COCHANGE_READ_BLOCK, limit + 1 - len(buf)))
        if not block:
            return bytes(buf), False
        buf.extend(block)
    return bytes(buf[:limit]), True


def _reap_child(proc: subprocess.Popen[bytes], reader: threading.Thread | None = None) -> None:
    """Kill a child, let go of its pipe and collect its exit status.

    Killed first: a reader parked in read() returns only when the write end
    goes, and closing the read end under it is unsafe. Every step is best-effort.
    """
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass
    if reader is not None:
        reader.join(_COCHANGE_REAP_TIMEOUT)
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except OSError:
            pass
    try:
        proc.wait(timeout=_COCHANGE_REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass


# The token opening a commit in `_read_git_log`'s output: \x01 and a SHA-1 or
# SHA-256 object name.
_COMMIT_HEADER = re.compile("\x01([0-9a-f]{40}|[0-9a-f]{64})")


# Authors kept per file by --git-authors: the most frequent, then by name.
MAX_FILE_AUTHORS = 5


def _only_below(root: Path) -> list[str]:
    """Limits `git log` to commits touching `root`, when it is a checkout's subdirectory:
    others would use up the commit limit and dilute the confidence. `--full-history`
    keeps the commits of a merged branch that path simplification would drop."""
    return ["--full-history", "--", "."] if run_git(root, ["rev-parse", "--show-prefix"]) else []


def _read_git_log(root: Path, commits: int, authors: bool) -> tuple[bytes, bool] | None:
    """`(output, capped)` of a bounded `git log --name-only`, or None on any failure.

    NUL-separated, so no path is quoted or split: per commit `\x01<hash>`, the
    author (empty without `authors`), then its paths, the first after a newline.
    """
    try:
        # Popen, not run(): run() reads to EOF before returning, so only
        # streaming makes MAX_COCHANGE_BYTES a memory bound. No text=True: the
        # bytes are decoded as UTF-8 by the caller, never by the console codec.
        proc = subprocess.Popen(
            [
                "git",
                *GIT_HARDENING_ARGS,
                "-C",
                str(root),
                "log",
                f"-n{commits}",
                "--name-only",
                "-z",
                # Paths relative to `root` (and only those under it), which may be
                # a subdirectory of the checkout, as the index's paths are.
                "--relative",
                # Whatever the user's diff.renames / log.showRoot / output encoding.
                "--no-renames",
                "--root",
                "--encoding=UTF-8",
                # %aN (display name after .mailmap), never %ae: an email address
                # is personal data, and these artifacts are published (#394).
                "--pretty=format:%x01%H%x00" + ("%aN" if authors else "") + "%x00",
                "--no-merges",
                *_only_below(root),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=_clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None

    # Read in a thread so the timeout applies to a blocking read(): select()
    # does not work on Windows pipes.
    read: list[tuple[bytes, bool]] = []

    def _drain() -> None:
        try:
            assert proc.stdout is not None  # stdout=PIPE
            read.append(_read_capped(proc.stdout, MAX_COCHANGE_BYTES))
        except (OSError, ValueError):
            pass  # pipe torn down mid-read: same outcome as no output at all

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    reader.join(COCHANGE_TIMEOUT)
    timed_out = reader.is_alive()
    try:
        _reap_child(proc, reader)
    except (OSError, subprocess.SubprocessError):
        pass
    # A timeout is silent: no co-change edges, and the build goes on.
    if timed_out or not read:
        return None
    stdout, capped = read[0]
    # Capping kills git, so only a read that reached EOF has a meaningful status.
    if not capped and proc.returncode not in (0, None):
        return None
    return stdout, capped


def _grafted_commits(root: Path) -> set[str]:
    """The boundary commits of a shallow clone, or an empty set for a full one.

    Git shows each as parentless, so as having added every file it holds: they
    are evidence of neither authorship nor co-change.
    """
    where = run_git(root, ["rev-parse", "--git-path", "shallow"])
    if not where:
        return set()
    try:
        return set((root / where).read_text(encoding="ascii", errors="replace").split())
    except OSError:
        return set()


def _commits(stdout: bytes) -> Iterator[tuple[str, str, list[str]]]:
    """`(hash, author, paths)` per commit of `_read_git_log`'s output."""
    tokens = iter(stdout.decode("utf8", "surrogateescape").split("\0"))
    sha, author = "", ""
    paths: list[str] = []
    for token in tokens:
        header = _COMMIT_HEADER.fullmatch(token)
        if header:
            if sha:
                yield sha, author, paths
            sha, author, paths = header[1], next(tokens, "").strip(), []
        elif token:
            # The newline git puts between a header and its first path.
            paths.append(token if paths else token.removeprefix("\n"))
    if sha:
        yield sha, author, paths


def add_cochange(
    g: Graph,
    root: Path,
    commits: int,
    file_index: set[str],
    min_pairs: int = 3,
    authors: bool = False,
) -> None:
    """CO_CHANGE edges from files edited together in the last N commits.

    Formula and semantics:
    - History depth: Scans up to `commits` commits (capped at MAX_COCHANGE_COMMITS = 5000).
    - Merge handling: `--no-merges` skips merge commits to avoid false co-change correlations.
    - Noise filter: Commits touching > 25 files are skipped as bulk refactors/noise.
    - Path filtering: Only paths matching `file_index` (current indexed tree) are paired.
    - Shallow clones: the boundary commits are not counted (`_grafted_commits`).
    - Pair counting: Each commit touching 2..25 files increments pair count by +1 for all pairs.
    - Threshold: Emits an edge if pair count >= `min_pairs` (default: 3, configurable).
    """
    # "sampled" is what git actually returned: a shallow clone must not report 50.
    g.stats["cochange_requested_commits"] = commits
    g.stats["cochange_sampled_commits"] = 0
    g.stats["cochange_min_pairs"] = min_pairs
    if commits > MAX_COCHANGE_COMMITS:
        g.stats["cochange_history_capped"] = commits
        commits = MAX_COCHANGE_COMMITS
    result = _read_git_log(root, commits, authors)
    if result is None:
        return
    stdout, capped = result
    if capped:
        g.stats["cochange_output_capped"] = len(stdout)
        # Drop the trailing partial commit.
        stdout = stdout[: max(0, stdout.rfind(b"\0\x01"))]
    grafted = _grafted_commits(root)
    if grafted:
        g.stats["cochange_shallow_clone"] = 1
        diagnostic(
            f"warning: {root} is a shallow clone: CO_CHANGE edges and authors cover only "
            "the history it holds, without its boundary commit(s); run `git fetch "
            "--unshallow` for the rest"
        )
    pairs: Counter[tuple[str, str]] = Counter()
    sampled = 0
    file_authors: dict[str, Counter[str]] = defaultdict(Counter)
    for sha, author, paths in _commits(stdout):
        if sha in grafted:
            continue
        sampled += 1
        current = [p for p in paths if p in file_index]
        if authors and author:
            for p in current:
                file_authors[p][author] += 1
        if 1 < len(current) <= 25:
            for a, b in itertools.combinations(sorted(set(current)), 2):
                pairs[(a, b)] += 1
        elif len(current) > 25:
            g.stats["cochange_commits_skipped"] += 1
    g.stats["cochange_sampled_commits"] = sampled
    commits = sampled
    for path, counts in file_authors.items():
        node = g.nodes.get(f"file:{path}")
        if node is not None:
            ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            node["authors"] = [{"name": n, "commits": c} for n, c in ranked[:MAX_FILE_AUTHORS]]
    if authors:
        g.stats["files_with_authors"] = sum(1 for p in file_authors if f"file:{p}" in g.nodes)
    for (a, b), n in pairs.items():
        if n >= min_pairs:
            g.add_edge(
                f"file:{a}",
                f"file:{b}",
                "CO_CHANGE",
                count=n,
                cochange_count=n,
                sampled_commits=commits,
                min_pairs=min_pairs,
                method=METHOD_GIT_LOG,
                # Correlational, never causal: the share of sampled commits
                # that touched both files.
                confidence=round(n / commits, 3) if commits else 0.0,
                evidence=None,
            )
