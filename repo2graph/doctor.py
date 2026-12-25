"""Environment diagnostics for `repo2graph doctor`.

Inspects Python version, platform encoding, git CLI, tree-sitter grammars,
whether the MCP server's SDK preflight would pass, directory write permissions,
and whether an existing index's artifacts are intact. Freshness is left to
`index-status` (`status.compute_freshness`), so the two cannot disagree.
"""

from __future__ import annotations

import hashlib
import json
import locale
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import safeio


@dataclass
class CheckResult:
    """The result of a single diagnostic probe."""

    name: str
    status: str  # "ok", "warn", "fail"
    summary: str
    details: list[str] = field(default_factory=list)
    remediation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
            "details": self.details,
        }
        if self.remediation:
            d["remediation"] = self.remediation
        return d


@dataclass
class DoctorReport:
    """Aggregated health report across diagnostic probes."""

    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    @property
    def has_warnings(self) -> bool:
        return any(c.status == "warn" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "ok" if self.ok else "fail",
            "checks": [c.to_dict() for c in self.checks],
        }

    def format_text(self) -> str:
        lines: list[str] = [
            "repo2graph doctor: system and environment diagnostic report",
            "=" * 60,
        ]
        for c in self.checks:
            mark = "[OK]" if c.status == "ok" else ("[WARN]" if c.status == "warn" else "[FAIL]")
            lines.append(f"{mark:<8} {c.name}: {c.summary}")
            for d in c.details:
                lines.append(f"             - {d}")
            if c.remediation:
                lines.append(f"             * Remediation: {c.remediation}")
        lines.append("-" * 60)
        if self.ok and not self.has_warnings:
            lines.append("All checks passed. System is fully operational.")
        elif self.ok:
            lines.append("All required checks passed, but warnings were found.")
        else:
            lines.append("One or more critical checks failed.")
        return "\n".join(lines)


def check_python() -> CheckResult:
    """Check Python interpreter version (requires >= 3.11, tested <= 3.14)."""
    vi = sys.version_info
    ver_str = f"{vi[0]}.{vi[1]}.{vi[2]}"
    # Compare `vi[:2]`, never `vi`: a 5-tuple sorts after its own prefix, so
    # `(3, 13, 15, "final", 0) <= (3, 13)` is False.
    minor = vi[:2]
    if (3, 11) <= minor <= (3, 14):
        return CheckResult("Python Version", "ok", f"Python {ver_str} (>= 3.11, <= 3.14)")
    if minor > (3, 14):
        return CheckResult(
            "Python Version",
            "warn",
            f"Python {ver_str} is newer than tested support matrix (<= 3.14)",
            remediation="Python 3.11 through 3.14 are verified. Newer versions may encounter grammar wheel compatibility issues.",
        )
    return CheckResult(
        "Python Version",
        "fail",
        f"Python {ver_str} is unsupported (< 3.11)",
        remediation="Upgrade to Python 3.11 or newer.",
    )


def check_platform_support() -> CheckResult:
    """Check operating system and C runtime (glibc) compatibility."""
    import platform

    system = platform.system()
    details = [f"OS: {system} {platform.release()} ({platform.machine()})"]

    if system == "Linux":
        lib, ver = platform.libc_ver()
        if Path("/etc/alpine-release").exists() or "musl" in lib.lower():
            details.append("C library: musl libc (Alpine Linux)")
            return CheckResult(
                "Platform Support",
                "warn",
                "musl libc detected (Alpine Linux)",
                details=details,
                remediation=(
                    "Precompiled tree-sitter grammar wheels are not distributed for musl libc. "
                    "Use a glibc-based container (Debian 12+, Ubuntu 22.04+) or compile "
                    "tree-sitter grammars with a C toolchain."
                ),
            )

        if lib == "glibc" and ver:
            details.append(f"C library: glibc {ver}")
            try:
                parts = tuple(int(p) for p in ver.split(".")[:2] if p.isdigit())
                if len(parts) >= 2 and parts < (2, 34):
                    return CheckResult(
                        "Platform Support",
                        "fail",
                        f"glibc {ver} is below minimum requirement (>= 2.34)",
                        details=[
                            *details,
                            "tree-sitter precompiled grammar wheels require glibc >= 2.34.",
                            "RHEL 8, CentOS 8, Amazon Linux 2, Debian 11, and Ubuntu 20.04 ship glibc < 2.34.",
                        ],
                        remediation=(
                            "Upgrade glibc to >= 2.34, run inside a newer container "
                            "(e.g., Ubuntu 22.04+, Debian 12+, RHEL 9+), or build tree-sitter "
                            "grammars from source."
                        ),
                    )
            except (ValueError, TypeError):
                pass
            return CheckResult(
                "Platform Support",
                "ok",
                f"Linux with glibc {ver} (>= 2.34)",
                details=details,
            )
        details.append(f"C library: {lib or 'unknown'} {ver or ''}".strip())
        return CheckResult(
            "Platform Support",
            "ok",
            f"Linux ({lib or 'unknown libc'})",
            details=details,
        )

    return CheckResult(
        "Platform Support",
        "ok",
        f"{system} is supported",
        details=details,
    )


def check_platform_encoding() -> CheckResult:
    """Check system and standard I/O encodings."""
    default_enc = sys.getdefaultencoding()
    pref_enc = locale.getpreferredencoding(False)
    stdout_enc = getattr(sys.stdout, "encoding", "unknown")
    details = [
        f"default encoding: {default_enc}",
        f"preferred encoding: {pref_enc}",
        f"stdout encoding: {stdout_enc}",
    ]
    return CheckResult(
        "Platform Encoding",
        "ok",
        f"stdout: {stdout_enc}, default: {default_enc}",
        details=details,
    )


def check_git(path: Path | None = None) -> CheckResult:
    """Check availability and version of the git CLI."""
    git_bin = shutil.which("git")
    if not git_bin:
        return CheckResult(
            "Git CLI",
            "warn",
            "git CLI not available in PATH",
            remediation="Install Git to enable VCS discovery and co-change analysis.",
        )
    try:
        out = subprocess.run(
            [git_bin, "--version"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=True,
        )
        version_str = out.stdout.strip()
        return CheckResult("Git CLI", "ok", f"available ({version_str})")
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(
            "Git CLI",
            "warn",
            f"git CLI not available: {exc}",
            remediation="Install Git to enable VCS discovery and co-change analysis.",
        )


def check_tree_sitter() -> CheckResult:
    """Check that grammars actually *load*, not merely that they are configured.

    `parser_for()` returns None for a grammar that fails to load, so without
    asking for each parser an unusable install looks like an empty repository.
    """
    try:
        from .parse import LANG_CFG, parser_for
    except ImportError as exc:
        return CheckResult(
            "Tree-sitter Grammars",
            "fail",
            f"tree-sitter grammars missing: {exc}",
            remediation="Ensure tree-sitter and language grammars are installed.",
        )

    configured = sorted(LANG_CFG.keys())
    loaded: list[str] = []
    failed: list[str] = []
    for lang in configured:
        try:
            ok = parser_for(lang) is not None
        except Exception:  # noqa: BLE001 - a broken grammar must read as failed, not crash doctor
            ok = False
        (loaded if ok else failed).append(lang)

    details = [f"loaded {len(loaded)}/{len(configured)}: {', '.join(loaded) or 'none'}"]
    if failed:
        details.append(f"failed to load: {', '.join(failed)}")

    if not loaded:
        return CheckResult(
            "Tree-sitter Grammars",
            "fail",
            f"no grammars could be loaded ({len(configured)} configured)",
            details=details,
            remediation=(
                "Every parse will yield an empty graph. Reinstall with grammars bundled: "
                "`pip install -U 'tree-sitter-language-pack>=0.7,<1.0'`. The 1.x line ships "
                "a loader and downloads grammars on first use, which fails in offline or "
                "egress-restricted environments."
            ),
        )
    if failed:
        return CheckResult(
            "Tree-sitter Grammars",
            "warn",
            f"{len(failed)} of {len(configured)} grammars could not be loaded",
            details=details,
            remediation=(
                "Files in the affected languages will contribute no symbols or edges. "
                "Reinstall `tree-sitter-language-pack` (>=0.7,<1.0 bundles all grammars)."
            ),
        )
    return CheckResult(
        "Tree-sitter Grammars",
        "ok",
        f"{len(loaded)} grammars loaded",
        details=details,
    )


def check_mcp_server() -> CheckResult:
    """Check that `repo2graph-mcp` could actually start, without launching it.

    An MCP client swallows the server's SDK preflight error, so a wrong `mcp`
    SDK cannot be diagnosed from inside an editor. The version gate is imported
    from `mcp/server.py`, not restated, so the two cannot disagree. Never reads
    a client's own config (`~/.claude.json` etc.): `doctor --json` must stay
    safe to paste into a bug report.
    """
    name = "MCP Server"
    try:
        from .mcp.server import SDK_SPEC, _sdk_major, _sdk_version
    except Exception as exc:  # noqa: BLE001 - a broken import must read as a check, not a crash
        return CheckResult(name, "fail", f"repo2graph's own MCP module failed to import: {exc}")

    launcher = shutil.which("repo2graph-mcp")
    details = [f"required SDK: {SDK_SPEC}"]
    details.append(
        f"`repo2graph-mcp` on PATH: {launcher}"
        if launcher
        else "`repo2graph-mcp` is not on PATH (clients that invoke it via `uvx` do not need it)"
    )

    try:
        import mcp as mcp_sdk
    except ImportError:
        return CheckResult(
            name,
            "warn",
            "the mcp SDK is not installed, so repo2graph-mcp cannot start",
            details=details,
            remediation=(
                'Only the MCP server needs it: `pip install "repo2graph[mcp]"`. '
                "The CLI and the GitHub Action work without it."
            ),
        )

    installed = _sdk_version(mcp_sdk)
    details.insert(1, f"installed SDK: mcp {installed}")

    try:
        from mcp.server import Server as _Server  # noqa: F401
    except ImportError as exc:
        return CheckResult(
            name,
            "fail",
            f"the installed mcp SDK ({installed}) is unusable: {exc}",
            details=details,
            remediation=f'pip install "{SDK_SPEC}"',
        )

    major = _sdk_major(installed)
    if major is not None and major < 2:
        return CheckResult(
            name,
            "fail",
            f"mcp {installed} is a 1.x release; repo2graph-mcp requires {SDK_SPEC}",
            details=details,
            remediation=(
                f'pip install "{SDK_SPEC}" -- 1.x hangs on the first tool call '
                f"under repo2graph-mcp (#407), which an MCP client shows as a "
                f"server that never responds."
            ),
        )

    broken = _foreign_launcher_error(launcher) if launcher else None
    if broken:
        return CheckResult(
            name,
            "warn",
            f"mcp {installed} is fine, but the `repo2graph-mcp` on PATH is another install "
            f"that does not start: {broken}",
            details=details,
            remediation=(
                f"Remove or upgrade the stale install at {launcher}, or put "
                f"{sysconfig.get_path('scripts')} first on PATH."
            ),
        )

    return CheckResult(
        name,
        "ok",
        f"mcp {installed} satisfies {SDK_SPEC}",
        details=details,
    )


def _foreign_launcher_error(launcher: str) -> str | None:
    """Why a `repo2graph-mcp` from outside this install fails `--help`, or None.

    One beside this interpreter is this install and is not run (its import
    cost is seconds); another one may be a stale global install whose entry
    point no longer imports.
    """
    here = {
        os.path.normcase(str(Path(d).resolve()))
        for d in (sysconfig.get_path("scripts"), Path(sys.executable).parent)
    }
    if os.path.normcase(str(Path(launcher).resolve().parent)) in here:
        return None
    try:
        proc = subprocess.run(
            [launcher, "--help"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return None  # slow is not broken
    except OSError as exc:
        return str(exc)
    if proc.returncode == 0:
        return None
    lines = proc.stderr.decode("utf8", "replace").strip().splitlines()
    return lines[-1] if lines else f"exit code {proc.returncode}"


def check_permissions(path: Path | str) -> CheckResult:
    """Verify write permissions for the target directory."""
    target = Path(path).resolve()
    cur = target
    created_parents: list[Path] = []
    while not cur.exists() and cur.parent != cur:
        created_parents.append(cur)
        cur = cur.parent

    cleanup_root = created_parents[-1] if created_parents else None

    try:
        target.mkdir(parents=True, exist_ok=True)
        # A random name: a fixed one could be a planted link to somewhere else.
        with tempfile.NamedTemporaryFile(dir=target, prefix=".r2g_write_test_"):
            pass
        return CheckResult("Permissions", "ok", f"write access verified for {target}")
    except OSError as exc:
        return CheckResult(
            "Permissions",
            "fail",
            f"Cannot create directory or write to {target}: {exc}",
            remediation="Verify filesystem permissions and user access rights.",
        )
    finally:
        if cleanup_root and cleanup_root.exists():
            shutil.rmtree(cleanup_root, ignore_errors=True)


def check_artifact_integrity(path: Path | str) -> CheckResult:
    """Validate artifact integrity of an index directory if present."""
    p = Path(path).resolve()
    target_idx = None
    if (p / "manifest.json").exists() or (p / "agent" / "manifest.json").exists():
        target_idx = p
    elif (p / ".r2g").is_dir():
        target_idx = p / ".r2g"

    if not target_idx:
        return CheckResult("Artifact Integrity", "ok", "No existing index found to verify")

    agent_dir = target_idx / "agent" if (target_idx / "agent").exists() else target_idx
    manifest_file = agent_dir / "manifest.json"
    if not manifest_file.exists():
        return CheckResult(
            "Artifact Integrity",
            "fail",
            "Missing manifest.json",
            details=["Missing agent/manifest.json"],
            remediation="Rebuild index with: repo2graph build",
        )
    try:
        from .integrity import verify_artifacts

        result = verify_artifacts(target_idx)
        if result.warnings and not result.errors:
            limited = any("resource limits" in w for w in result.warnings)
            fixes = ["Rebuild with a higher limit"] if limited else []
            if not limited or result.status == "stale":
                fixes.append("Refresh the vectors with: repo2graph embed")
            return CheckResult(
                "Artifact Integrity",
                "warn",
                f"index artifacts are intact, but {result.status}",
                details=result.warnings,
                remediation=". ".join(fixes),
            )
        if result.status != "valid":
            return CheckResult(
                "Artifact Integrity",
                "fail",
                "Index artifacts are corrupt or incomplete",
                details=result.errors or ["Corrupt manifest.json"],
                remediation="Rebuild index with: repo2graph build",
            )
        return CheckResult("Artifact Integrity", "ok", "index artifacts are intact")
    except (OSError, ValueError, RecursionError) as exc:
        return CheckResult(
            "Artifact Integrity",
            "fail",
            f"Artifact verification failed: {exc}",
            details=[f"Corrupt manifest.json: {exc}"],
            remediation="Rebuild index with: repo2graph build",
        )


def run_doctor(path: str | Path = ".") -> DoctorReport:
    """Execute diagnostic checks against the specified environment and path."""
    target_path = Path(path).resolve()
    report = DoctorReport()
    report.checks.append(check_python())
    report.checks.append(check_platform_support())
    report.checks.append(check_platform_encoding())
    report.checks.append(check_git(target_path))
    report.checks.append(check_tree_sitter())
    report.checks.append(check_mcp_server())
    # check_permissions creates what is missing, so a typo'd path would pass it.
    report.checks.append(
        check_permissions(target_path)
        if target_path.exists()
        else CheckResult(
            "Permissions",
            "fail",
            f"{target_path} does not exist",
            remediation="Check the path passed to `repo2graph doctor`.",
        )
    )
    report.checks.append(check_artifact_integrity(target_path))
    return report


# --- `repo2graph bug-report`: a bundle that is useful to a maintainer and safe to post.

# Each is reachable from a .github/ISSUE_TEMPLATE/ form (incorrect_edge.yml or
# bug_report.yml's dropdown); tests/test_bugreport.py asserts the pairing.
CATEGORIES: dict[str, str] = {
    "incorrect-relationship": "An edge exists that should not, or points at the wrong target",
    "missing-relationship": "An edge that should exist does not",
    "stale-index": "The index does not match the working tree, or will not refresh",
    "parser-failure": "A file in a supported language failed to parse, or produced no symbols",
    "answer-unhelpful": "`rag`/`query`/an MCP tool returned an answer that did not help",
}

# What each category needs beyond the common bundle, for the user to add by hand.
_CATEGORY_ASKS: dict[str, tuple[str, ...]] = {
    "incorrect-relationship": (
        "the output of `repo2graph explain edge <src-id> <dst-id> -o <out>`",
        "what you expected the edge to be, and why",
    ),
    "missing-relationship": (
        "the two node ids that should be connected (`repo2graph explain node <id> -o <out>`)",
        "the line of code that should have produced the edge, if you can share it",
        "whether the call is dynamic -- see docs/architecture.md, which makes most of these expected",
    ),
    "stale-index": (
        "the output of `repo2graph index-status -o <out>`",
        "whether the index was built by CI, the Action, or by hand",
    ),
    "parser-failure": (
        "the language and the file extension",
        "a *minimal* snippet that reproduces it, if the code can be shared",
        "the output of `repo2graph doctor .` (grammar versions)",
    ),
    "answer-unhelpful": (
        "the exact question you asked",
        "what you expected to be cited that was not",
        "the `--budget` you used, if not the default",
    ),
}


# A quoted string holding a separator: how an OSError quotes its path, spaces
# and all. Matched first, so no fragment of a spaced filename survives.
_QUOTED_PATH = re.compile(r"'[^'\n]*[\\/][^'\n]*'" + r'|"[^"\n]*[\\/][^"\n]*"')
# Any whitespace-delimited token with a separator in it.
_PATHISH_TOKEN = re.compile(r"\S*[\\/]\S*")


def _scrub(text: str) -> str:
    """Redact anything path-shaped out of free-text prose bound for the bundle.

    Notes and summaries are written elsewhere and often interpolate an
    exception, which carries the absolute path that failed. Scrubbing here,
    not in each producer, keeps the guarantee for prose added later.
    """
    return _PATHISH_TOKEN.sub("<path redacted>", _QUOTED_PATH.sub("<path redacted>", text))


def _scrub_all(items: Any) -> Any:
    """`_scrub` over a list of strings, preserving order."""
    return [_scrub(str(i)) for i in (items or [])]


def _fingerprint(value: str) -> str:
    """A short, stable, non-reversible tag for a path we will not print.

    Eight hex characters: enough to tell a report's few paths apart, too few
    to brute-force a filesystem from.
    """
    return hashlib.sha256(value.encode("utf8", "surrogateescape")).hexdigest()[:8]


def _safe_environment() -> dict[str, Any]:
    """Versions and platform. No environment variable values, ever."""
    import importlib.metadata

    try:
        from . import __version__
    except ImportError:
        __version__ = "unknown"

    versions: dict[str, Any] = {"repo2graph": __version__, "python": sys.version.split()[0]}
    for dist in (
        "tree-sitter",
        "tree-sitter-language-pack",
        "mcp",
        "numpy",
        "sentence-transformers",
    ):
        try:
            versions[dist] = importlib.metadata.version(dist)
        except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
            versions[dist] = None

    return {
        "versions": versions,
        "platform": {
            # platform.platform() can embed a hostname on some systems;
            # system/release/machine cannot, and answer the same question.
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python_implementation": platform.python_implementation(),
            "stdout_encoding": getattr(sys.stdout, "encoding", None),
            "filesystem_encoding": sys.getfilesystemencoding(),
        },
    }


def _index_summary(out: Path, repo: Path | None, include_paths: bool) -> dict[str, Any]:
    """Shape and health of the index, with provenance narrowed to what helps."""
    try:
        from .status import index_status

        report = index_status(out, repo=repo)
    except Exception as exc:  # noqa: BLE001 - resilience boundary: bugreport gathering must survive index inspection failure
        from .events import reraise_if_debug

        reraise_if_debug(exc)
        if isinstance(exc, FileNotFoundError):
            # Its message names the output directory, which the scrubber cannot
            # fully hide (a space in the path leaves its tail in the bundle).
            return {"available": False, "error": "no repo2graph index at the output directory"}
        return {"available": False, "error": "Index status could not be collected."}

    src = report["source"]
    # The commit stays (it makes a report reproducible); remote URL, repo name
    # and branch are dropped -- a branch name can leak a plan.
    return {
        "available": True,
        "commit": src.get("commit"),
        "dirty_at_build": src.get("dirty"),  # None when git status was not trustworthy
        "index": {
            "tool_version": report["index"].get("tool_version"),
            "schema_version": report["index"].get("schema_version"),
            "age_seconds": report["index"].get("age_seconds"),
            "size_bytes": report["index"].get("size_bytes"),
            "has_vectors": report["index"].get("has_vectors"),
        },
        "contents": report["contents"],
        "discovery": report["discovery"],
        "parsing": report["parsing"],
        "freshness": {
            "status": report["freshness"]["status"],
            "reasons": _scrub_all(report["freshness"]["reasons"]),
            "notes": _scrub_all(report["freshness"]["notes"]),
            "counts": report["freshness"]["counts"],
            # Fingerprints unless paths were opted in.
            "changed": (
                {k: report["freshness"][k] for k in ("added", "removed", "modified")}
                if include_paths
                else {
                    k: [_fingerprint(p) for p in report["freshness"][k]]
                    for k in ("added", "removed", "modified")
                }
            ),
        },
    }


def _edge_quality(out: Path) -> dict[str, Any]:
    """How much of the graph is confident, and how it was extracted. Counts only."""
    from .edgemeta import EDGE_SCHEMA_VERSION

    edges_file = (
        (out / "agent" / "edges.jsonl") if (out / "agent").is_dir() else (out / "edges.jsonl")
    )
    if not edges_file.exists():
        return {"available": False}

    by_type: dict[str, int] = {}
    by_method: dict[str, int] = {}
    confidence_buckets = {"1.0": 0, "0.5-0.99": 0, "0.25-0.49": 0, "<0.25": 0}
    with_evidence = 0
    ambiguous = 0
    total = 0
    try:
        with open(edges_file, encoding="utf8", errors="surrogateescape", newline="\n") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    e = safeio.loads(line)
                except ValueError:
                    continue  # a damaged (or absurdly nested) record is not the report's end
                if not isinstance(e, dict):
                    continue
                total += 1
                etype, method = str(e.get("type", "?")), str(e.get("method"))
                by_type[etype] = by_type.get(etype, 0) + 1
                by_method[method] = by_method.get(method, 0) + 1
                if e.get("evidence"):
                    with_evidence += 1
                if e.get("ambiguous"):
                    ambiguous += 1
                conf = e.get("confidence")
                if isinstance(conf, (int, float)):
                    if conf >= 1.0:
                        confidence_buckets["1.0"] += 1
                    elif conf >= 0.5:
                        confidence_buckets["0.5-0.99"] += 1
                    elif conf >= 0.25:
                        confidence_buckets["0.25-0.49"] += 1
                    else:
                        confidence_buckets["<0.25"] += 1
    except OSError as exc:
        return {"available": False, "error": _scrub(str(exc))}

    return {
        "available": True,
        "edge_schema_version": EDGE_SCHEMA_VERSION,
        "total": total,
        "by_type": by_type,
        "by_method": by_method,
        "confidence": confidence_buckets,
        "with_evidence": with_evidence,
        "ambiguous": ambiguous,
    }


def _doctor_summary() -> dict[str, Any]:
    """Every check's name, status and scrubbed summary. No detail lines.

    Detail lines are where doctor prints paths, so they are dropped wholesale
    rather than filtered in step with another module's output.
    """
    try:
        report = run_doctor(".")
    except Exception as exc:  # noqa: BLE001 - resilience boundary: bugreport gathering must survive doctor check failure
        from .events import reraise_if_debug

        reraise_if_debug(exc)
        return {"available": False, "error": "Diagnostics could not be collected."}
    return {
        "available": True,
        "ok": report.ok,
        "checks": [
            {
                "name": c.name,
                "status": c.status,
                "summary": (
                    "The directory write probe failed."
                    if c.name == "Permissions"
                    else _scrub(c.summary)
                ),
            }
            for c in report.checks
            if c.status != "ok"
        ],
        "passing": [c.name for c in report.checks if c.status == "ok"],
    }


def build_report(
    out: Path | str = ".r2g",
    *,
    repo: Path | str | None = None,
    category: str | None = None,
    include_paths: bool = False,
) -> dict[str, Any]:
    """Assemble the bundle. Never reads a source file."""
    out = Path(out)
    repo_path = Path(repo) if repo is not None else None

    report: dict[str, Any] = {
        "bundle": "repo2graph/bug-report-1",
        "category": category,
        "privacy": {
            "paths_included": include_paths,
            "contains_source_code": False,
            "contains_env_values": False,
            "contains_remote_url": False,
        },
        "environment": _safe_environment(),
        "doctor": _doctor_summary(),
        "index": _index_summary(out, repo_path, include_paths),
        "edges": _edge_quality(out),
    }
    if category and category in _CATEGORY_ASKS:
        report["please_also_attach"] = list(_CATEGORY_ASKS[category])
    return report


def format_report(report: dict[str, Any]) -> str:
    """The markdown a user pastes into an issue."""
    env = report["environment"]
    lines = [
        "<!-- repo2graph bug-report bundle. No source code, no environment",
        "     variable values, no remote URL, no absolute paths. -->",
        "",
        "### repo2graph bug report",
        "",
    ]
    if report.get("category"):
        lines += [
            f"**Category:** `{report['category']}` -- {CATEGORIES.get(report['category'], '')}",
            "",
        ]

    lines += ["**Environment**", "", "```json", json.dumps(env, indent=2), "```", ""]

    doc = report["doctor"]
    lines.append("**Diagnostics**")
    lines.append("")
    if not doc.get("available"):
        lines.append(f"- doctor could not run: {doc.get('error')}")
    elif not doc["checks"]:
        lines.append(f"- all {len(doc['passing'])} checks passed")
    else:
        for c in doc["checks"]:
            lines.append(f"- **{c['status'].upper()}** {c['name']}: {c['summary']}")
    lines.append("")

    idx = report["index"]
    lines.append("**Index**")
    lines.append("")
    if not idx.get("available"):
        lines.append(f"- no readable index: {idx.get('error')}")
    else:
        lines += [
            "```json",
            json.dumps({k: v for k, v in idx.items() if k != "available"}, indent=2),
            "```",
        ]
    lines.append("")

    edges = report["edges"]
    if edges.get("available"):
        lines += [
            "**Edge quality**",
            "",
            "```json",
            json.dumps({k: v for k, v in edges.items() if k != "available"}, indent=2),
            "```",
            "",
        ]

    if report.get("please_also_attach"):
        lines.append("**Please also attach, by hand:**")
        lines.append("")
        for ask in report["please_also_attach"]:
            lines.append(f"- [ ] {ask}")
        lines.append("")

    if not report["privacy"]["paths_included"]:
        lines.append(
            "_File paths are omitted from this bundle. Re-run with `--include-paths` "
            "to include repo-relative paths if your repository is public._"
        )
    return "\n".join(lines)
