"""CO_CHANGE edges (and --git-authors) from a bounded read of `git log` (#315)."""

from __future__ import annotations

import itertools
import re
import subprocess
import threading
from collections import Counter, defaultdict
from pathlib import Path
from typing import IO, TYPE_CHECKING

from .edgemeta import METHOD_GIT_LOG
from .integrity import GIT_HARDENING_ARGS, _clean_git_env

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


# One `--pretty=format:%H` header line: a SHA-1 or SHA-256 object name.
_COMMIT_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


# Authors kept per file by --git-authors: the most frequent, then by name.
MAX_FILE_AUTHORS = 5


def _read_git_log(root: Path, commits: int, authors: bool) -> tuple[bytes, bool] | None:
    """`(output, capped)` of a bounded `git log --name-only`, or None on any failure."""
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
                # %aN (display name after .mailmap), never %ae: an email address
                # is personal data, and these artifacts are published (#394).
                "--pretty=format:%H%x00%aN" if authors else "--pretty=format:%H",
                "--no-merges",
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
        # Drop the trailing partial commit; commits are blank-line delimited.
        last_end = 0
        for m in re.finditer(rb"(\r?\n){2}", stdout):
            last_end = m.end()
        stdout = stdout[:last_end]
    pairs: Counter[tuple[str, str]] = Counter()
    current: list[str] = []
    sampled = 0
    author = ""
    file_authors: dict[str, Counter[str]] = defaultdict(Counter)
    # split("\n"), not splitlines(): raw paths may contain U+2028/U+2029/U+0085.
    for line in [*stdout.decode("utf8", "surrogateescape").split("\n"), ""]:
        line = line.rstrip("\r")
        if not line:
            if 1 < len(current) <= 25:
                for a, b in itertools.combinations(sorted(set(current)), 2):
                    pairs[(a, b)] += 1
            elif len(current) > 25:
                g.stats["cochange_commits_skipped"] += 1
            current = []
        elif line in file_index:
            current.append(line)
            if authors and author:
                file_authors[line][author] += 1
        elif _COMMIT_HASH.fullmatch(line.partition("\x00")[0]):
            sampled += 1
            author = line.partition("\x00")[2].strip()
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
