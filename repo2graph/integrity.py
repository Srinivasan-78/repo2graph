"""Artifact integrity verification, provenance capture, and output path hardening.

Implements:
- Output path safety guards (prevent clobbering root, repo root, source files, symlinks).
- Checksum calculation for generated artifacts.
- Repository provenance capture (commit, branch, tag, dirty status, sanitized origin URL).
- Comprehensive index verification (detecting valid, corrupt, stale, incompatible, partial).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import IO, Any

from . import safeio
from .security import sanitize_url


# Standard repo2graph markers indicating a valid index directory
@dataclass
class IntegrityReport:
    """Detailed diagnostic report on an index's integrity."""

    status: str  # "valid", "corrupt", "stale", "incompatible", "partial"
    build_id: str | None = None
    tool_version: str | None = None
    schema_version: int | None = None
    source_revision: dict[str, Any] = field(default_factory=dict)
    checked_files: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return self.status == "valid"


_WINDOWS = os.name == "nt"


def _is_link_like(path: Path) -> bool:
    """A symlink, or on Windows any reparse point (junctions included).

    `Path.is_symlink()` is False for an NTFS junction, which redirects a
    directory exactly as a symlink does, so it alone lets a junction bypass
    every guard that relies on it.
    """
    if path.is_symlink():
        return True
    if not _WINDOWS:
        return False
    try:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def validate_outdir(
    outdir: str | Path,
    repo_root: str | Path | None = None,
    *,
    allow_symlink: bool = False,
    force: bool = False,
) -> Path:
    """Validate that `outdir` is safe to write index artifacts into.

    Refuses:
    - Filesystem root or top-level drive root.
    - Target repository root (to avoid clobbering source code).
    - An existing file (not directory).
    - Symlinked path unless `allow_symlink` is True.
    - Existing non-empty directory with non-repo2graph files unless `force` is True.

    Returns:
        Resolved absolute Path.
    """
    raw = Path(outdir)

    # Checked on the unresolved path: after resolve() is_symlink() can never fire.
    if _is_link_like(raw) and not allow_symlink:
        raise ValueError(
            f"Output path is a symlink: {raw}. Pass --allow-symlink-out to explicitly allow writing through symlinks."
        )

    target = raw.resolve()

    if target == target.parent or target == Path(target.anchor):
        raise ValueError(f"Refusing to use filesystem root as output directory: {target}")

    if sys.platform != "win32":
        if str(target) in ("/", "/etc", "/usr", "/bin", "/sbin", "/var", "/dev"):
            raise ValueError(f"Refusing to use system directory as output directory: {target}")
    else:
        norm_str = str(target).lower().replace("/", "\\")
        windir = os.environ.get("SystemRoot", r"C:\Windows").lower()
        progfiles = os.environ.get("ProgramFiles", r"C:\Program Files").lower()
        if (
            norm_str.startswith(windir)
            or norm_str.startswith(progfiles)
            or norm_str in ("c:\\", "c:")
        ):
            raise ValueError(f"Refusing to use system or drive root as output directory: {target}")

    if repo_root is not None:
        r_root = Path(repo_root).resolve()
        if target == r_root:
            raise ValueError(
                f"Refusing to use repository root as output directory: {target}. "
                "Output directory must be a dedicated subfolder (e.g. .r2g)."
            )
        if r_root.is_relative_to(target):
            raise ValueError(
                f"Refusing to use {target} as output directory: it contains the repository root "
                f"being indexed ({r_root}), which the build would delete."
            )

    home = Path.home().resolve()
    if home.is_relative_to(target) or (target / ".git").exists():
        raise ValueError(
            f"Refusing to use {target} as output directory: it is your home directory, a parent "
            "of it, or a directory with a .git in it. Not even with --force."
        )

    # Any git dir, not only this repo's: a worktree's gitdir lives in the main checkout's
    # `.git/worktrees/`. Not even with --force: there is no undo for this.
    if any(part.lower() == ".git" for part in target.parts):
        raise ValueError(f"Refusing to use a .git directory as output directory: {target}")

    if target.exists() and not target.is_dir():
        raise ValueError(f"Output path exists and is not a directory: {target}")

    if not force:
        from .export import check_no_foreign_files

        check_no_foreign_files(target)

    return target


# Ceilings for index files read whole. Indexes are consumed from elsewhere (the
# `graph` branch, Action artifacts), so their sizes are attacker-chosen. Both
# are far above any real index; they bound the hostile case.
MAX_METADATA_BYTES = 256 * 1024 * 1024
MAX_VECTORS_BYTES = 512 * 1024 * 1024


_READ_BLOCK = 1 << 20


def read_bounded(path: Path | str, limit: int, *, what: str = "file") -> bytes:
    """Read `path` whole, refusing anything over `limit` bytes.

    The size comes from the open descriptor's fstat, so a file swapped after
    the check cannot slip past, and the read stops at `limit + 1` to catch one
    that grows. Read in blocks, never one `read(limit + 1)`: CPython allocates
    that whole buffer up front, which on Windows is real commit charge.

    Raises:
        ValueError: When the file is larger than `limit`.
    """
    with safeio.open_regular(path) as fh:
        size = os.fstat(fh.fileno()).st_size
        if size > limit:
            raise ValueError(f"{path}: {what} is {size} bytes, over the {limit}-byte limit")
        blocks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            block = fh.read(min(remaining, _READ_BLOCK))
            if not block:
                break
            blocks.append(block)
            remaining -= len(block)
        raw = b"".join(blocks)
    if len(raw) > limit:
        raise ValueError(f"{path}: {what} grew past the {limit}-byte limit while being read")
    return raw


# Per-line ceiling for streamed JSONL artifacts: a chunk's text is capped at
# 4000 characters before it is written, so a line near 1 MiB is malformed.
MAX_JSONL_LINE_BYTES = 1 << 20  # 1 MiB

# Total-bytes ceiling for verify_artifacts only. query.Index does not apply it:
# chunks.jsonl is legitimately large on a big monorepo.
MAX_JSONL_TOTAL_BYTES = 1 << 30  # 1 GiB

# Framing block size: also the whole overshoot allowance on a hostile line.
JSONL_READ_BLOCK = 1 << 16  # 64 KiB


def _iter_raw_lines(fh: IO[bytes], max_line_bytes: int, what: str = "input") -> Iterator[bytes]:
    """Frame `b"\\n"`-terminated lines over fixed-size blocks.

    `for raw in fh` cannot bound a line: a file with no newline is allocated
    whole before the caller can measure it. Measuring the partial line between
    blocks caps peak memory at `max_line_bytes + JSONL_READ_BLOCK`. Lines keep
    their trailing newline so `len(raw)` sums to the real byte count.
    """
    buf = b""
    while True:
        block = fh.read(JSONL_READ_BLOCK)
        if not block:
            break
        buf += block
        start = 0
        while (nl := buf.find(b"\n", start)) >= 0:
            yield buf[start : nl + 1]
            start = nl + 1
        buf = buf[start:]
        if len(buf) > max_line_bytes:
            raise ValueError(
                f"{what}: an unterminated line exceeds the {max_line_bytes}-byte per-line limit"
            )
    if buf:
        yield buf


def iter_jsonl_bounded(
    path: Path | str,
    *,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
    max_total_bytes: int | None = None,
) -> Iterator[tuple[int, Any]]:
    """Stream `(lineno, record)` from a JSONL file, refusing oversized input.

    Splits on raw `b"\\n"` only: universal newlines would also break on
    U+2028/U+2029/U+0085 inside an `ensure_ascii=False` record.
    `max_line_bytes` bounds every line; `max_total_bytes`, when given, bounds
    the running total.

    Raises:
        ValueError: a line, or the running total, exceeds its ceiling; or a
        line is not valid JSON. Never lets a lower-level exception escape.
    """
    total = 0
    with safeio.open_regular(path) as fh:
        for lineno, raw in enumerate(_iter_raw_lines(fh, max_line_bytes, str(path)), 1):
            total += len(raw)
            if len(raw) > max_line_bytes:
                # _iter_raw_lines allows one block of overshoot; this is exact.
                raise ValueError(
                    f"{path}: line {lineno} is {len(raw)} bytes, over the "
                    f"{max_line_bytes}-byte per-line limit"
                )
            if max_total_bytes is not None and total > max_total_bytes:
                raise ValueError(
                    f"{path}: exceeds the {max_total_bytes}-byte total limit at line {lineno}"
                )
            line = raw.decode("utf8", "surrogateescape")
            if not line.strip():
                continue
            try:
                rec = safeio.loads(line)
            except ValueError as e:
                raise ValueError(f"{path}: line {lineno} is not valid JSON: {e}") from None
            yield lineno, rec


def compute_file_checksum(path: Path | str) -> str:
    """Compute sha256 checksum of a file formatted as 'sha256:<hex>'."""
    p = Path(path)
    hasher = hashlib.sha256()
    with safeio.open_regular(p) as fh:
        while chunk := fh.read(65536):
            hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"


# Everything a build leaves at the top of its output directory.
_INDEX_TOP = frozenset({"agent", "human", "local.json", ".gitignore"})


def _is_index_dir(path: Path) -> bool:
    """An index directory holding nothing else: a source tree that merely
    contains an index (or its look-alike) is still the user's change."""
    if not (path / "agent" / "manifest.json").is_file():
        return False
    try:
        names = [p.name for p in path.iterdir()]
    except OSError:
        return False
    return all(n in _INDEX_TOP or n.startswith("graph.sqlite") for n in names)


def hide_userinfo(url: str) -> str:
    """`url` with everything before its last "@" masked, for a value that is about
    to be refused or echoed. Coarse on purpose: a password holding "/" or "#"
    breaks URL parsing, so nothing before the "@" can be assumed to be harmless.
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        scheme, rest = "", url
    if "@" not in rest:
        return url
    return f"{scheme}{sep}[redacted:userinfo]@{rest.rsplit('@', 1)[1]}"


def _stored_remote_url(url: str) -> str:
    """A remote URL as the artifacts record it, without credentials."""
    cleaned = sanitize_url(url)

    def userinfo(m: re.Match[str]) -> str:
        info = m[2]
        # Kept: plain account names, and what sanitize_url already redacted --
        # unless the "password" is GitHub's filler, so the name is the token.
        redacted = info == "[redacted:userinfo]" or info.endswith(":[redacted:password]")
        filler = url.partition("@")[0].endswith((":x-oauth-basic", ":"))
        if info in ("git", "oauth2") or (redacted and not filler):
            return m[0]
        return f"{m[1]}[redacted:userinfo]@"

    return re.sub(r"^((?:[^/?#:]*:)?//)([^/?#]*)@", userinfo, cleaned)


def _is_own_transient(porcelain_line: str, root: Path | None = None) -> bool:
    """True for repo2graph's own files in a `git status --porcelain` line.

    With `root`, an untracked index directory (`?? .r2g/`) is ours too: the
    recommended `build . -o .r2g` otherwise marked every rebuild dirty.

    The build lock (`..r2g.r2glock`) and the staging directory
    (`..r2g.staging.<pid>.<hex>/`) sit *beside* the output directory, so
    `.r2g/` in .gitignore misses them, and they exist while provenance is
    captured; counting them marked every clean checkout dirty. Only untracked
    (`??`) entries qualify: anything git tracks is the user's.
    """
    status, _, rest = porcelain_line.partition(" ")
    if status.strip() != "??":
        return False
    # Porcelain may quote the path; untracked directories end in "/".
    path = rest.strip().strip('"')
    if root is not None and path.endswith("/") and _is_index_dir(root / path):
        return True
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if not name.startswith("."):
        return False
    return name.endswith(".r2glock") or ".staging." in name


# Flags for every git invocation in the package (#455). git honours an untrusted
# checkout's own `.git/config`, whose fsmonitor, external diff and hooks run
# code on a mere `status`/`diff`/`log`; `-c` outranks repo-level config.
# `core.hooksPath` is the null device: it exists but never holds a hook.
# Only a hung git should reach it: on a busy or slow disk a short limit turns a good
# answer into "no provenance", "unchanged unknown" or "unreadable git config".
LOCAL_GIT_TIMEOUT = 60

GIT_HARDENING_ARGS: tuple[str, ...] = (
    "--no-optional-locks",
    "-c",
    "core.quotepath=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.useBuiltinFSMonitor=false",
    "-c",
    "diff.external=",
    "-c",
    "core.hooksPath=" + os.devnull,
    "-c",
    "log.showSignature=false",  # runs gpg.program
)

# Environment variables that override `-C <root>` and so redirect which
# repository (or config) git actually reads.
_GIT_ENV_REDIRECT_PREFIXES = ("GIT_CONFIG_",)
_GIT_ENV_REDIRECT_KEYS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")


def _clean_git_env() -> dict[str, str]:
    """A copy of the process environment with repo-redirecting variables removed."""
    env = dict(os.environ)
    for key in list(env):
        if key in _GIT_ENV_REDIRECT_KEYS or key.startswith(_GIT_ENV_REDIRECT_PREFIXES):
            env.pop(key, None)
    # A partial clone fetches missing objects from wherever its config says,
    # `ext::<command>` included. Nothing read here may reach a remote.
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = "none"
    return env


def _repo_filter_keys(root: str | Path, env: Mapping[str, str]) -> list[str] | None:
    """The `filter.*` keys of the checkout's own config, or None if it cannot be read."""

    def config(*args: str) -> tuple[int, list[str]]:
        proc = subprocess.run(
            ["git", *GIT_HARDENING_ARGS, "-C", str(root), "config", *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=LOCAL_GIT_TIMEOUT,
            env=env,
        )
        return proc.returncode, proc.stdout.decode("utf8").split("\n")

    listing = ("--name-only", "--get-regexp", r"^filter\.")
    try:
        code, lines = config("--show-scope", *listing)
        if code in (0, 1):  # 1: none configured
            rows = [line.partition("\t") for line in lines]
            return [key for scope, _, key in rows if scope in ("local", "worktree")]
        if code != 129:  # 129: usage error, so git < 2.26 has no --show-scope
            return None
        # A named file skips includes unless told otherwise.
        code, keys = config("--local", "--includes", *listing)
        if code not in (0, 1):
            return None
        code, value = config("--local", "--bool", "--get", "extensions.worktreeConfig")
        if code not in (0, 1):
            return None
        if value[0].strip() == "true":
            code, more = config("--worktree", "--includes", *listing)
            if code not in (0, 1):
                return None
            keys += more
        return keys
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        return None


def _no_repo_filters(root: str | Path) -> dict[str, str] | None:
    """`_clean_git_env` with the checkout's own `filter.*` programs turned off.

    `status` and `diff` run a filter's `clean` command on changed files. Only the
    repository's config is overridden; the user's own (Git LFS, say) still runs.
    Set through the environment, since a filter name holding `=` would escape `-c`.
    None when the filters cannot be listed, named or (git < 2.31, which ignores
    GIT_CONFIG_COUNT) turned off, so the command must not run.
    """
    env = _clean_git_env()
    keys = _repo_filter_keys(root, env)
    if keys is None:
        return None
    names = {k[len("filter.") : k.rindex(".")] for k in keys if k.count(".") >= 2}
    if not names:
        return env
    from .fetch import _probe_git_version

    if (_probe_git_version() or (0,)) < (2, 31):
        return None
    off = [(f"filter.{n}.{k}", "") for n in sorted(names) for k in ("clean", "smudge", "process")]
    off += [(f"filter.{n}.required", "false") for n in sorted(names)]
    env["GIT_CONFIG_COUNT"] = str(len(off))
    for i, (key, value) in enumerate(off):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value
    return env


def run_git(
    root: str | Path,
    args: Sequence[str],
    *,
    timeout: float = LOCAL_GIT_TIMEOUT,
    allow_empty: bool = False,
    scope: dict[str, Any] | None = None,
    strip: bool = True,
) -> str | None:
    """Run a read-only git command in `root` and return its stdout.

    `scope`, when given, is told what narrowed a `status`/`diff` comparison
    (`filters_disabled`), so a caller can report that rather than the result.

    Bytes out with an explicit `surrogateescape` decode, never `text=True`
    (a cp1252 console raises on a non-ASCII path); stdin closed so a credential
    helper cannot block; hardened argv and a cleaned environment.

    Args:
        root: Repository directory to run in.
        args: Git arguments after the repository options, e.g. `["rev-parse", "HEAD"]`.
        timeout: Seconds to wait before giving up.
        allow_empty: When True, return empty string for zero-output commands that exit 0.
        strip: False for `-z` output, where a leading space belongs to a path.

    Returns:
        Stripped stdout, or None when git is missing, the directory is not a
        checkout, the command failed, or it timed out.
    """
    command = [*args]
    env = _clean_git_env()
    if command and command[0] in ("status", "diff"):
        unfiltered = _no_repo_filters(root)
        if unfiltered is None:
            return None
        env = unfiltered
        if scope is not None and "GIT_CONFIG_COUNT" in env:
            scope["filters_disabled"] = True  # the comparison is not the checkout's own
        # A submodule has a config of its own, which none of the above reaches.
        command.insert(1, "--ignore-submodules=dirty")
    try:
        proc = subprocess.run(
            ["git", *GIT_HARDENING_ARGS, "-C", str(root), *command],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.decode("utf8", "surrogateescape")
    out = out.strip() if strip else out
    if not out and not allow_empty:
        return None
    return out


def get_source_provenance(root: str | Path) -> dict[str, Any]:
    """Capture Git provenance metadata safely for the repository at `root`."""
    root_path = Path(root)
    provenance: dict[str, Any] = {}

    def _run_git(args: list[str]) -> str | None:
        return run_git(root_path, args)

    # One git start for both: --short applies to the revisions after it.
    heads = _run_git(["rev-parse", "HEAD", "--short", "HEAD"])
    if not heads:
        return {}

    commit, *short_commit = heads.split()
    provenance["commit"] = commit
    if short_commit:
        provenance["short_commit"] = short_commit[0]

    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
    if branch and branch != "HEAD":
        provenance["branch"] = branch

    tag = _run_git(["describe", "--tags", "--exact-match"])
    if tag:
        provenance["tag"] = tag

    # split("\n"), not splitlines(): a raw path containing U+2028 would count twice.
    scope: dict[str, Any] = {}
    status_out = run_git(
        root_path,
        ["status", "--porcelain"],
        allow_empty=True,
        scope=scope,
    )
    # run_git skips submodule worktrees: a clean verdict is for the superproject only.
    provenance["submodules_checked"] = False
    if status_out is None:
        provenance["dirty"] = None
        provenance["status_error"] = True
    else:
        dirty_lines = [ln for ln in status_out.split("\n") if ln.strip()]
        # Only an untracked (`??`) entry can be one of ours.
        if any(ln.startswith("??") for ln in dirty_lines):
            # Porcelain paths are relative to the top of the checkout, not to `root`.
            top = Path(_run_git(["rev-parse", "--show-toplevel"]) or root_path)
            dirty_lines = [ln for ln in dirty_lines if not _is_own_transient(ln, top)]
        provenance["dirty"] = bool(dirty_lines)
        if dirty_lines and scope.get("filters_disabled"):
            # Compared without the checkout's clean filters, a file they
            # normalise reads as modified; that is not a verdict to publish.
            provenance["dirty"] = None
            provenance["dirty_unverified"] = "checkout filters disabled for the comparison"
        elif dirty_lines:
            provenance["dirty_files"] = len(dirty_lines)

    # `origin/HEAD` is authoritative but CI checkouts often lack it.
    base = None
    # In full: `--short` keeps more of the name when a tag is called `origin/main`.
    head_ref = _run_git(["symbolic-ref", "refs/remotes/origin/HEAD"])
    if head_ref:
        base = head_ref.removeprefix("refs/remotes/origin/")
    else:
        for candidate in ("main", "master", "develop", "trunk"):
            if _run_git(["rev-parse", "--verify", f"refs/remotes/origin/{candidate}"]) or _run_git(
                ["rev-parse", "--verify", f"refs/heads/{candidate}"]
            ):
                base = candidate
                break
    if base:
        provenance["base_branch"] = base
        # Full names: a tag can share the branch's, and git prefers the tag.
        merge_base = _run_git(["merge-base", "HEAD", f"refs/remotes/origin/{base}"]) or _run_git(
            ["merge-base", "HEAD", f"refs/heads/{base}"]
        )
        if merge_base and merge_base != commit:
            provenance["merge_base"] = merge_base
            ahead = _run_git(["rev-list", "--count", f"{merge_base}..HEAD"])
            if ahead and ahead.isdigit():
                provenance["commits_ahead_of_base"] = int(ahead)

    remote_url = _run_git(["config", "--get", "remote.origin.url"])
    if remote_url:
        provenance["remote_url"] = _stored_remote_url(remote_url)

    return provenance


def _read_json_object(path: Path, what: str) -> dict[str, Any]:
    """A bounded metadata file parsed as a JSON object; ValueError otherwise."""
    raw = read_bounded(path, MAX_METADATA_BYTES, what=what).decode("utf8", "replace")
    data = safeio.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{what} is not a JSON object")
    return data


def _check_checksums(out: Path, checksums: Any, report: IntegrityReport) -> None:
    if not isinstance(checksums, dict):
        report.status = "corrupt"
        report.errors.append("Corrupt manifest.json: checksums is not an object")
        return
    for rel_path, expected_hash in checksums.items():
        # Untrusted keys: an absolute or `..` key would make this an arbitrary
        # file hash and existence oracle, so it is refused before anything is read.
        # Judged as text first: on Windows, resolving `//host/share` contacts that host.
        win = PureWindowsPath(rel_path)
        artifact_file = out / rel_path
        resolved: Path | None = None
        if not win.anchor and ".." not in win.parts:
            try:
                resolved = artifact_file.resolve()
            except (OSError, ValueError):
                pass
        if resolved is None or not resolved.is_relative_to(out):
            report.status = "corrupt"
            report.errors.append(f"Manifest names a path outside the index: {rel_path}")
            continue
        if not artifact_file.exists():
            report.status = "partial"
            report.errors.append(f"Missing artifact: {rel_path}")
            continue
        try:
            actual_hash = compute_file_checksum(artifact_file)
            report.checked_files += 1
            if actual_hash != expected_hash:
                report.status = "corrupt"
                report.errors.append(
                    f"Checksum mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
                )
        except OSError as exc:
            report.status = "corrupt"
            report.errors.append(f"Cannot read artifact {rel_path}: {exc}")


def _embed_view(agent_dir: Path) -> str:
    """The text view the vectors were embedded from; "full" when there is no readable record."""
    try:
        meta = _read_json_object(agent_dir / "vectors.meta.json", "vectors.meta.json")
    except (OSError, ValueError):
        return "full"
    return str(meta.get("embed_view") or "full")


def _chunk_text_hashes(
    chunks_path: Path, report: IntegrityReport, view: str = "full"
) -> dict[str, str]:
    """chunk id -> sha256 of its embedded text, for comparison with the vectors sidecar."""
    from .embed import text_hash

    hashes: dict[str, str] = {}
    try:
        for lineno, c in iter_jsonl_bounded(
            chunks_path, max_line_bytes=MAX_JSONL_LINE_BYTES, max_total_bytes=MAX_JSONL_TOTAL_BYTES
        ):
            if not isinstance(c, dict) or not c.get("id"):
                continue
            cid, text = c["id"], c.get("text") or ""
            if not isinstance(cid, str) or not isinstance(text, str):
                raise ValueError(f"line {lineno} has a non-string id or text")
            hashes[cid] = text_hash(text, view)
    except ValueError as exc:
        # Malformed JSON, an oversized line or the total ceiling: all "corrupt".
        report.status = "corrupt"
        report.errors.append(f"chunks.jsonl: {exc}")
    except OSError as exc:
        report.status = "corrupt"
        report.errors.append(f"Error reading chunks.jsonl: {exc}")
    return hashes


def _check_vectors(agent_dir: Path, text_hashes: dict[str, str], report: IntegrityReport) -> None:
    if not (agent_dir / "vectors.npy").exists():
        return
    meta_file = agent_dir / "vectors.meta.json"
    if not meta_file.exists():
        report.status = "partial"
        report.errors.append("vectors.npy present but vectors.meta.json is missing")
        return
    try:
        vmeta = _read_json_object(meta_file, "vectors.meta.json")
        v_build_id = vmeta.get("build_id")
        if report.build_id and v_build_id and v_build_id != report.build_id:
            report.status = "stale"
            report.warnings.append(
                f"Vectors build_id ({v_build_id}) differs from manifest build_id ({report.build_id})"
            )
        v_ids = vmeta.get("chunk_ids") or []
        v_hashes = vmeta.get("text_hashes") or []
        if not isinstance(v_ids, list) or not isinstance(v_hashes, list):
            raise ValueError("chunk_ids and text_hashes must be lists")
        if not all(isinstance(x, str) for x in (*v_ids, *v_hashes)):
            raise ValueError("chunk_ids and text_hashes must hold strings")
    except (OSError, ValueError) as exc:
        report.status = "corrupt"
        report.errors.append(f"Corrupt vectors.meta.json: {exc}")
        return
    if len(v_ids) != len(v_hashes):
        report.status = "corrupt"
        report.errors.append("vectors.meta.json chunk_ids and text_hashes length mismatch")
        return
    mismatched = sum(
        1
        for cid, v_hash in zip(v_ids, v_hashes, strict=True)
        if cid in text_hashes and text_hashes[cid] != v_hash
    )
    if mismatched:
        report.status = "stale"
        report.warnings.append(f"{mismatched} chunks have text differing from vector text_hashes")


def verify_artifacts(outdir: str | Path) -> IntegrityReport:
    """Verify an index's integrity, schema, checksums, and vector correspondence."""
    out = Path(outdir).resolve()
    report = IntegrityReport(status="valid")

    if not out.is_dir():
        report.status = "partial"
        report.errors.append(f"Directory does not exist: {out}")
        return report

    agent_dir = out / "agent" if (out / "agent").is_dir() else out
    manifest_path = agent_dir / "manifest.json"

    if not manifest_path.exists():
        report.status = "partial"
        report.errors.append(f"Missing agent/manifest.json: {manifest_path}")
        return report

    try:
        manifest = _read_json_object(manifest_path, "manifest.json")
    except (OSError, ValueError) as exc:
        report.status = "corrupt"
        report.errors.append(f"Corrupt manifest.json: {exc}")
        return report

    report.build_id = manifest.get("build_id")
    report.tool_version = manifest.get("tool_version")
    report.schema_version = manifest.get("schema_version")
    report.source_revision = manifest.get("source_revision") or {}

    fmt = manifest.get("format")
    if fmt and not str(fmt).startswith("repo2graph/"):
        report.status = "incompatible"
        report.errors.append(f"Incompatible manifest format: {fmt}")
        return report

    if (
        manifest.get("incomplete")
        or manifest.get("complete") is False
        or manifest.get("limits_hit")
    ):
        report.status = "partial"
        limits = manifest.get("limits_hit") or {}
        report.warnings.append(f"Index is marked incomplete due to resource limits: {limits}")

    # Only what the build wrote: `--formats html` has no jsonl. Neither list: an old index.
    # `written` as well, so dropping a file's checksum does not drop the file from the check.
    sums, written = manifest.get("checksums"), manifest.get("written")
    listed = {
        str(k).rsplit("/", 1)[-1]
        for names in (sums, written)
        if isinstance(names, dict | list)
        for k in names
    }
    for req in ("nodes.jsonl", "edges.jsonl", "chunks.jsonl"):
        if (not listed or req in listed) and not (agent_dir / req).exists():
            report.status = "partial"
            report.errors.append(f"Missing critical artifact: {req}")

    _check_checksums(out, manifest.get("checksums") or {}, report)

    chunks_path = agent_dir / "chunks.jsonl"
    text_hashes = (
        _chunk_text_hashes(chunks_path, report, _embed_view(agent_dir))
        if chunks_path.exists()
        else {}
    )
    _check_vectors(agent_dir, text_hashes, report)
    return report


MACHINE_KEY_FILE = ".repo2graph_machine_key"


# Stands in for the key file when there is no usable home directory. Random and
# never stored, so this process can vouch for what it built itself and nothing
# else: a fixed fallback would let anyone sign a hostile index.
_PROCESS_KEY = secrets.token_bytes(32)


def _stored_key(path: Path) -> bytes | None:
    key = path.read_bytes() if path.is_file() else b""
    return key if len(key) == 32 else None


def get_machine_key() -> bytes:
    """Return this user/machine's private secret key for local provenance.

    Without a writable home (a read-only container), a per-process key: an index
    then counts as foreign in every process but the one that built it.
    """
    try:
        key_path = Path.home() / MACHINE_KEY_FILE
        if stored := _stored_key(key_path):
            return stored
        key = secrets.token_bytes(32)
        # Created owner-only, never narrowed after writing: a chmod afterwards
        # leaves a window in which another local user can read the key.
        tmp = key_path.with_name(f"{MACHINE_KEY_FILE}.{os.getpid()}.{secrets.token_hex(4)}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(key)
            # A link, unlike a replace, fails when another process made the key
            # first. Replacing that one would turn its index foreign.
            try:
                os.link(tmp, key_path)
            except OSError:
                if stored := _stored_key(key_path):
                    return stored
                os.replace(tmp, key_path)  # a damaged key, or no hard links here
        finally:
            # A leftover file is harmless; raising would discard the stored key.
            with contextlib.suppress(OSError):
                tmp.unlink()
        return key
    except (OSError, RuntimeError):  # Path.home() raises RuntimeError
        return _PROCESS_KEY


def compute_machine_marker(build_id: str) -> str:
    """Compute HMAC-SHA256 signature binding build_id to this machine."""
    key = get_machine_key()
    return hmac.new(key, build_id.encode("utf8"), hashlib.sha256).hexdigest()


def is_foreign_index(outdir: str | Path) -> bool:
    """True if outdir lacks a valid machine-local marker for its build_id.

    An index arriving from a remote branch, a PR, or an external artifact
    lacks local.json (which is git-ignored and stripped) or carries a marker
    computed with another machine's key.
    """
    out = Path(outdir)
    local_path = out / "local.json"
    if _is_link_like(local_path) or not local_path.is_file():
        return True
    manifest_path = out / "agent" / "manifest.json"
    if _is_link_like(manifest_path) or not manifest_path.is_file():
        return True
    try:
        with open(local_path, encoding="utf8") as fh:
            local_data = safeio.loads(fh.read())
        with open(manifest_path, encoding="utf8") as fh:
            manifest_data = safeio.loads(fh.read())
        if not isinstance(local_data, dict) or not isinstance(manifest_data, dict):
            return True
        marker = local_data.get("machine_marker")
        build_id = manifest_data.get("build_id")
        if not marker or not build_id:
            return True
        presented = str(marker).encode("utf8", "replace")
        expected = compute_machine_marker(str(build_id)).encode("ascii")
        if hmac.compare_digest(presented, expected):
            return False
        fallback = (
            hmac.new(_PROCESS_KEY, str(build_id).encode("utf8"), hashlib.sha256)
            .hexdigest()
            .encode("ascii")
        )
        return not hmac.compare_digest(presented, fallback)
    except (OSError, ValueError, RecursionError):
        return True
