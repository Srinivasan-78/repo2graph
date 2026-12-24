"""Fetch a GitHub repository and index it end to end."""

import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from .integrity import hide_userinfo

CLONE_TIMEOUT = 900
GIT_TIMEOUT = 120

# Every git call here touches a not-yet-trusted clone, so fsmonitor, external
# diff and hooks are disabled on each one (see integrity.GIT_HARDENING_ARGS).
GIT_HARDENING_ARGS = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "diff.external=",
    "-c",
    "core.hooksPath=" + os.devnull,
)


def _rmtree(path: Path) -> None:
    """Best-effort recursive delete of a temp clone.

    Git marks pack files read-only, which on Windows makes unlink fail; clear
    the bit and retry rather than leave the clone behind.
    """

    def _on_error(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    # onerror was renamed onexc in 3.12; the callback signature is compatible.
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_on_error)
        else:
            shutil.rmtree(path, onerror=_on_error)
    except (OSError, RecursionError):
        pass  # before 3.13 rmtree recurses per level, which a deep clone exhausts
    if os.path.lexists(path):
        _remove_deep(os.fspath(path))


def _remove_deep(top: str) -> None:
    """Best-effort delete of what `shutil.rmtree` left, without recursion."""
    from .discovery import _is_dir_link

    if os.path.islink(top) or _is_dir_link(top):
        return
    stack, dirs = [top], []
    while stack:
        here = stack.pop()
        dirs.append(here)
        try:
            with os.scandir(here) as entries:
                for entry in entries:
                    # A junction reads as a directory; entering it would delete its target.
                    if entry.is_dir(follow_symlinks=False) and not _is_dir_link(entry.path):
                        stack.append(entry.path)
                        continue
                    try:
                        if _is_dir_link(entry.path):
                            os.rmdir(entry.path)
                        else:
                            os.unlink(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass
    for here in reversed(dirs):
        try:
            os.rmdir(here)
        except OSError:
            pass


class Refused(ValueError):
    """Input `index_github` will not act on; the message says why."""


def _server_url() -> str:
    url = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    # It becomes the clone URL: on git's command line and in the clone's config.
    if "@" in url:
        raise Refused("GITHUB_SERVER_URL must not carry credentials; set GH_TOKEN")
    return url


def _github_spec_regex() -> re.Pattern[str]:
    server_url = _server_url()
    domains = ["github\\.com"]
    if server_url and server_url != "https://github.com":
        host = urllib.parse.urlparse(server_url).netloc
        if host:
            domains.append(re.escape(host))
    domain_pat = "|".join(domains)
    return re.compile(
        rf"^(?:(?:https?://)?(?:www\.)?(?:{domain_pat})/|git@(?:{domain_pat}):)?"
        r"(?P<owner>[\w.\-]+)/(?P<repo>[\w.\-]+?)(?:\.git)?/?$"
    )


# A security check, not a spelling check: every "/"-component opens with an
# alphanumeric or "_", so the value can never be read as an option ("-..."),
# be a "."/".." segment, or have an empty component; git's magic characters
# (" ~^:?*[\", "@{", control bytes) are absent from the class. Anchored with
# \Z, not $, which would also accept a trailing newline.
GIT_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*\Z")


_git_version_cache: tuple[int, ...] | None = None


def _probe_git_version() -> tuple[int, ...] | None:
    """Probe `git --version` (None: it would not answer), memoizing only success.

    A transient failure must not be cached: it would mask `_auth_env`'s
    version gate for the rest of the process.
    """
    global _git_version_cache
    if _git_version_cache is not None:
        return _git_version_cache
    try:
        out = subprocess.run(
            ["git", "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf8",
            errors="replace",
            timeout=10,
        )
        if out.returncode == 0 and out.stdout:
            m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out.stdout)
            if m:
                _git_version_cache = tuple(int(x) for x in m.groups() if x is not None)
                return _git_version_cache
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _git_version() -> tuple[int, ...]:
    """The probed version, or a conservative baseline when git won't answer."""
    return _probe_git_version() or (2, 40, 0)


def parse_spec(spec: str) -> tuple[str, str]:
    """'owner/repo', a GitHub URL or an SSH remote -> (owner, repo)."""
    m = _github_spec_regex().match(spec.strip())
    if not m:
        raise Refused(f"not a GitHub repo spec: {hide_userinfo(spec)!r}")
    owner, repo = m.group("owner"), m.group("repo")
    # "owner/.." would clone into dest's parent; "-x/-y" smuggles git options.
    for part in (owner, repo):
        if not part or part in (".", "..") or part.startswith("-"):
            raise Refused(f"not a GitHub repo spec: {hide_userinfo(spec)!r}")
    return owner, repo


def parse_ref(ref: str) -> str:
    """Validate a refname that will be interpolated into a git argv.

    `ref` is a bare argv element of `git checkout`, where "--upload-pack=..."
    would run a command of the caller's choosing. Deliberately narrower than
    git's own rules (see GIT_REF), and checked without a subprocess.
    """
    if not GIT_REF.match(ref) or ".." in ref:
        raise Refused(f"not a valid git ref: {ref!r}")
    return ref


def _redact(msg: str, token: str | None) -> str:
    """Strip URL userinfo, and the token in its plain, base64 'basic' and URL-encoded
    forms, from user-facing text."""
    msg = re.sub(r"://[^/\s'\"]*@", "://[redacted:userinfo]@", msg)
    if not token:
        return msg
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    msg = msg.replace(token, "***").replace(basic, "***")
    quoted = urllib.parse.quote(token)
    if quoted != token:
        msg = msg.replace(quoted, "***")
    return msg


# Ambient variables that would override `-C` and redirect git to another
# repository. `GIT_CONFIG_*` is kept: `_auth_env` extends the caller's count.
_GIT_ENV_REDIRECT_KEYS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")


def _auth_env(token: str | None) -> dict[str, str]:
    """Environment carrying the clone credential out of band.

    Never an argv element, which every local user can read through `ps`:
    git reads `http.extraheader` from GIT_CONFIG_* for this invocation only, so
    nothing lands on disk either. Repository-redirecting variables are stripped.
    """
    env = dict(os.environ)
    for key in _GIT_ENV_REDIRECT_KEYS:
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env

    # GIT_CONFIG_* requires git >= 2.31
    if _git_version() < (2, 31):
        raise RuntimeError("git >= 2.31 is required for token-authenticated clone")

    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    try:
        count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        count = 0
    server_url = _server_url()
    env[f"GIT_CONFIG_KEY_{count}"] = f"http.{server_url}/.extraheader"
    env[f"GIT_CONFIG_VALUE_{count}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    return env


def _git(
    args: list[str], token: str | None, timeout: float = GIT_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    """Run one hardened git command; the token travels in the environment only."""
    return subprocess.run(
        ["git", *GIT_HARDENING_ARGS, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=timeout,
        env=_auth_env(token),
    )


def _checkout_existing(target: Path, ref: str, token: str | None) -> None:
    """Move an existing clone to `ref`, fetching it first in case it is shallow."""
    try:
        # "--" makes an option-shaped ref a refspec error even if GIT_REF is
        # ever loosened. `checkout` gets none: there it would mean "pathspec".
        # A depth would cut a full clone's history down to it.
        depth = ["--depth", "1"] if (target / ".git" / "shallow").exists() else []
        fetch_ok = _git(["-C", str(target), "fetch", *depth, "origin", "--", ref], token)
        fetched = fetch_ok.returncode == 0
    except subprocess.TimeoutExpired:
        raise RuntimeError("git fetch timed out") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git fetch failed: {e}") from None
    try:
        # What was just fetched, not `ref`: the clone's own branch of that name
        # still points at the commit it was cloned at.
        what = ["--detach", "FETCH_HEAD"] if fetched else [ref]
        proc = _git(["-C", str(target), "checkout", *what], token)
    except subprocess.TimeoutExpired:
        raise RuntimeError("git checkout timed out") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git checkout failed: {e}") from None
    # Otherwise the wrong commit would be indexed with no error.
    if proc.returncode != 0:
        raise RuntimeError(
            f"git checkout {ref!r} in existing clone failed: "
            f"{_redact((proc.stderr or '').strip(), token)}"
        )


def _require_origin(target: Path, owner: str, repo: str, host: str | None) -> None:
    """Refuse to reuse a clone of some other repository of the same name."""
    try:
        config = (target / ".git" / "config").read_text(encoding="utf8", errors="replace")
    except OSError:
        return
    url = re.search(r'(?mi)^\s*\[remote "origin"\][^\[]*?^\s*url\s*=\s*"?([^\s"]+)', config)
    if url is None:
        return
    shown = hide_userinfo(url.group(1).rstrip("/"))
    found = "/".join(re.split(r"[/:]", shown)[-2:]).removesuffix(".git")
    parsed = urllib.parse.urlsplit(url.group(1))
    if parsed.scheme in ("http", "https") and parsed.hostname != host:  # ssh hosts can be aliases
        found = f"{parsed.hostname}/{found}"
    if found.lower() != f"{owner}/{repo}".lower():
        raise RuntimeError(
            f"'{target}' is a clone of {found}, not {owner}/{repo}; use another --keep-clone folder"
        )


def clone(
    spec: str, dest: Path, ref: str | None = None, depth: int = 0, token: str | None = None
) -> Path:
    """Clone a GitHub repo into dest/<repo>. depth=0 means full history."""
    owner, repo = parse_spec(spec)
    # Before anything runs: a hostile ref is refused without git being spawned.
    if ref:
        parse_ref(ref)
    token = token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    server_url = _server_url()
    url = f"{server_url}/{owner}/{repo}.git"
    target = Path(dest) / repo

    if target.is_dir() and (target / ".git").exists():
        _require_origin(target, owner, repo, urllib.parse.urlsplit(server_url).hostname)
        if ref:
            _checkout_existing(target, ref, token)
        return target
    if target.is_dir() and any(target.iterdir()):
        raise RuntimeError(f"destination directory '{target}' exists and is not an empty directory")
    if target.exists() and not target.is_dir():
        raise RuntimeError(f"destination path '{target}' exists and is not a directory")

    cmd = ["clone", "--quiet"]
    if depth:
        cmd += ["--depth", str(depth)]
    if ref:
        cmd += ["--branch", ref]
    cmd += [url, str(target)]
    try:
        proc = _git(cmd, token, timeout=CLONE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError("git clone timed out") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"git clone failed: {e}") from None
    if proc.returncode != 0:
        raise RuntimeError(f"git clone failed: {_redact((proc.stderr or '').strip(), token)}")
    return target


def head_sha(path: Path) -> str:
    try:
        out = _git(["-C", str(path), "rev-parse", "HEAD"], None)
    except (subprocess.TimeoutExpired, OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip()[:12] if out.returncode == 0 else "unknown"


def index_github(
    spec: str,
    outdir: Path,
    ref: str | None = None,
    depth: int = 0,
    git_history: int = 0,
    git_authors: bool = False,
    formats: str = "jsonl,overview,html",
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    max_files: int = 0,
    keep_clone: Path | None = None,
    token: str | None = None,
    viz_nodes: int = 300,
    jobs: int = 0,
    config: Any = None,
    max_call_candidates: int = 5,
    no_chunks: bool = False,
    cochange_min: int = 3,
    max_bytes: int = 0,
    max_edges: int = 0,
    max_chunks: int = 0,
    max_memory_mb: float = 0.0,
    max_build_seconds: float = 0.0,
    limit_policy: str | None = None,
    force: bool = False,
    allow_symlink: bool = False,
) -> dict[str, Any]:
    """Clone a GitHub repo, build its graph, write artifacts to outdir.

    Raises:
        ValueError: `outdir` is not safe to replace (see
            `integrity.validate_outdir`, which `force` and `allow_symlink` are
            passed to), or holds the clone that `keep_clone` asks to keep.
    """
    from .chunks import iter_chunks
    from .export import atomic_write, dump_all, make_path
    from .graph import build
    from .integrity import validate_outdir
    from .lock import BuildLock

    owner, repo = parse_spec(spec)
    if ref:
        parse_ref(ref)

    def checked(repo_root: Path | None) -> Path:
        try:
            return validate_outdir(
                outdir, repo_root=repo_root, allow_symlink=allow_symlink, force=force
            )
        except ValueError as exc:
            raise Refused(str(exc)) from None

    # dump_all replaces the whole directory, so it is checked before any clone.
    clone_dir = Path(keep_clone, repo).resolve() if keep_clone else None
    initial_target = checked(clone_dir)
    target = initial_target
    if clone_dir is not None and clone_dir.is_relative_to(target):
        raise Refused(f"Output directory {target} would replace the kept clone at {clone_dir}")
    workdir = Path(keep_clone) if keep_clone else Path(tempfile.mkdtemp(prefix="r2g-"))
    workdir.mkdir(parents=True, exist_ok=True)
    lock: BuildLock | None = None
    try:
        src = clone(spec, workdir, ref=ref, depth=depth, token=token)
        # Again, now the checkout exists: a kept clone may have put tracked
        # files where the output goes, and the swap below would delete them.
        target = checked(src)
        if (
            clone_dir is not None and clone_dir.is_relative_to(target)
        ) or src.resolve().is_relative_to(target):
            raise Refused(f"Output directory {target} would replace the kept clone at {src}")
        sha = head_sha(src)
        g = build(
            src,
            include=include,
            exclude=exclude,
            git_history=git_history,
            git_authors=git_authors,
            max_files=max_files,
            jobs=jobs,
            config=config,
            max_call_candidates=max_call_candidates,
            cochange_min=cochange_min,
            max_bytes=max_bytes,
            max_edges=max_edges,
            limit_policy=limit_policy,
            max_memory_mb=max_memory_mb,
            max_build_seconds=max_build_seconds,
        )
        g.name = f"{owner}/{repo}"
        # The clone is deleted below, so record the remote for index-status.
        g.source_remote = f"github:{owner}/{repo}@{sha}"
        chunks = iter(()) if no_chunks else iter_chunks(g, max_chunks=max_chunks)
        outdir = target
        # Same cleaning as cli.parse_formats: tolerate "jsonl, html".
        fmts = {f.strip() for f in formats.split(",") if f.strip()}
        if target != initial_target:
            lock = BuildLock(outdir)
            lock.__enter__()
        written, n_chunks = dump_all(g, chunks, outdir, fmts, viz_nodes, force=force)
        meta = {
            "repo": f"{owner}/{repo}",
            "ref": ref or "default",
            "commit": sha,
            "nodes": len(g.nodes),
            "edges": len(g.edges),
            "chunks": n_chunks,
            "stats": dict(g.stats),
            "written": written,
            "out": str(outdir),
        }
        with atomic_write(
            make_path(outdir, "index.json"), "w", encoding="utf8", newline="\n"
        ) as fh:
            fh.write(json.dumps(meta, indent=2))
        return meta
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)
        if keep_clone is None:
            _rmtree(workdir)
