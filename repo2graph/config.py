"""Build options read from the repository, so they need not be repeated (#391).

Two sources, most specific first: the `[tool.repo2graph]` table of the repo's
`pyproject.toml`, then the top-level keys of `.repo2graph.toml` in the repo
root. A command-line flag beats both; built-in defaults lose to all three.
Keys are spelled like the CLI flags they stand in for.

No config file means no change at all: `load` returns an empty result and every
caller falls through to exactly the values it used before.
"""

from __future__ import annotations

import math
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, NamedTuple

# --- Confidence and limitations reporting for LLM answer packs.

# A packed chunk's `why` when an edge brought it in: "<EDGE_TYPE> <in|out> of <name>".
_WHY_EDGE = re.compile(r"^([A-Z_]+)\s+(in|out)\s+of\s+(.+)$")

STANDING_LIMITS = (
    "calls made through dynamic dispatch, reflection, or a DI container are not "
    "edges in this graph, so a caller list can be incomplete",
    "the graph models the code as written, not as executed: an edge is not proof the line runs",
    "only files that were indexed are visible -- anything excluded by a filter, "
    "a .gitignore, or a size limit is absent rather than reported as missing",
)


def _edge_stats(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Count edge types and ambiguous edges for non-seed chunks.

    Args:
        chunks: List of chunk metadata dictionaries.

    Returns:
        Dictionary with 'by_type' count mapping and 'ambiguous' edge count.
    """
    by_type: dict[str, int] = {}
    ambiguous = 0
    for c in chunks:
        why = str(c.get("why") or "")
        m = _WHY_EDGE.match(why)
        if not m:
            continue
        by_type[m.group(1)] = by_type.get(m.group(1), 0) + 1
        conf = c.get("confidence")
        if isinstance(conf, (int, float)) and conf < 1.0:
            ambiguous += 1
    return {"by_type": by_type, "ambiguous": ambiguous}


def confidence_report(pack: dict[str, Any] | None) -> dict[str, Any]:
    """Generate structured confidence metrics from a context pack.

    Args:
        pack: Packed context dictionary containing chunks and token/character usage.

    Returns:
        Dictionary detailing block counts, seed/neighbor breakdown, and budget usage.
    """
    pack = pack or {}
    chunks = [c for c in (pack.get("chunks") or []) if isinstance(c, dict)]
    seeds = [c for c in chunks if c.get("why") == "seed"]
    neighbours = [c for c in chunks if c.get("why") != "seed"]
    files = sorted({str(c.get("path")) for c in chunks if c.get("path")})

    budget = pack.get("budget_chars") or 0
    used = pack.get("used_chars") or 0
    # A token budget, when given, is the one that governed the pack. Packs say
    # so in `budget_unit`; an older pack dict without it is inferred.
    unit = pack.get("budget_unit")
    tokens = unit == "tokens" if unit else bool(pack.get("tokens_budget"))
    limit = (pack.get("tokens_budget") or 0) if tokens else budget
    spent = (pack.get("tokens_used") or 0) if tokens else used
    return {
        "blocks": len(chunks),
        "files": len(files),
        "seeds": len(seeds),
        "neighbours": len(neighbours),
        "edges": _edge_stats(neighbours),
        "truncated": bool(pack.get("truncated")),
        "used_chars": used,
        "budget_chars": budget,
        "omitted_chunk_count": pack.get("omitted_chunk_count") or 0,
        "budget_unit": "tokens" if tokens else "characters",
        "budget_used": spent,
        "budget_limit": limit,
        "budget_used_pct": round(100 * spent / limit) if limit else None,
        "cited_files": files,
        "limits": list(STANDING_LIMITS),
    }


def render(pack: dict[str, Any] | None, *, heading: str = "Confidence and limitations") -> str:
    """Format confidence metrics and standing limitations as a markdown section.

    Args:
        pack: Packed context dictionary.
        heading: Title for the limitations markdown section.

    Returns:
        Rendered markdown string ready to append to model responses.
    """
    r = confidence_report(pack)
    lines = ["", "---", f"**{heading}**", ""]

    if not r["blocks"]:
        lines.append(
            "- This answer rests on **no cited source**: retrieval returned nothing. "
            "Treat any specific claim in it as unsupported."
        )
        for limit in r["limits"]:
            lines.append(f"- {limit}")
        return "\n".join(lines)

    lines.append(
        f"- Based on **{r['blocks']} cited block(s) across {r['files']} file(s)** "
        f"-- {r['seeds']} matched the question directly, "
        f"{r['neighbours']} were pulled in by graph edges."
    )

    by_type = r["edges"]["by_type"]
    if by_type:
        kinds = ", ".join(f"{n}x {t}" for t, n in sorted(by_type.items(), key=lambda kv: -kv[1]))
        lines.append(f"- Graph edges used: {kinds}.")
    ambiguous = r["edges"]["ambiguous"]
    if ambiguous:
        lines.append(
            f"- **{ambiguous} of those edge(s) {'is' if ambiguous == 1 else 'are'} ambiguous** "
            "(the called name matched more than one definition, so the block shown may not "
            "be the one that actually runs)."
        )

    # A limit of 0 is no limit: say so rather than "of 0 tokens".
    unit = r["budget_unit"]
    spent = (
        f"{r['budget_used']} of {r['budget_limit']} {unit}"
        if r["budget_limit"]
        else f"{r['budget_used']} {unit} (no budget limit)"
    )
    flag = "--budget-tokens" if unit == "tokens" else "--budget"
    if r["truncated"]:
        lines.append(
            f"- **The context was truncated** at {spent}. Relevant code may have been cut before the model saw it, so an "
            "absence in this answer is not evidence of absence in the repository. "
            f"Re-run with a larger `{flag}` to check."
        )
    elif r["omitted_chunk_count"] and r["budget_limit"]:
        lines.append(
            f"- **{r['omitted_chunk_count']} lower-ranked candidate chunk(s) were left out** "
            f"for space ({spent} used). "
            "The direct matches all fit, but related code may be missing; re-run with a "
            f"larger `{flag}` to include it."
        )
    elif r["omitted_chunk_count"]:
        # No budget limit, so not for space: a larger --budget would not help.
        lines.append(
            f"- **{r['omitted_chunk_count']} candidate chunk(s) were left out** although no "
            "budget limit applied, so related code may be missing."
        )
    elif r["budget_used_pct"] is not None:
        lines.append(
            f"- The context fit within budget ({r['budget_used_pct']}% of "
            f"{r['budget_limit']} {r['budget_unit']}), so nothing was cut for space."
        )

    for limit in r["limits"]:
        lines.append(f"- {limit}")

    lines.append("")
    lines.append(
        "Every claim above should carry a `[path:line-line]` citation. "
        "A claim without one was not grounded in the retrieved source -- "
        "open the cited lines before acting on it."
    )
    return "\n".join(lines)


# --- Named exclusion groups: generated, vendor, build, dependencies, sensitive.


class ExclusionGroup(NamedTuple):
    """One named set of paths, as the globs that exclude them.

    Args:
        name: The `--exclude-group` value.
        description: One line, shown by `--exclude-group help`.
        globs: Patterns for `build --exclude`, in `discovery._glob_re` syntax.
        already_default: True when repo2graph's *defaults* already keep these
            out of an index, so naming the group changes nothing. Recorded so
            the docs and `--exclude-group help` cannot overclaim.
        representative: Paths the group must match. The determinism suite
            feeds these back through the real matcher.
    """

    name: str
    description: str
    globs: tuple[str, ...] = ()
    already_default: bool = False
    representative: tuple[str, ...] = ()


GENERATED = ExclusionGroup(
    name="generated",
    description="machine-written source: protobuf/gRPC stubs, codegen output, minified bundles",
    globs=(
        "**/generated/**",
        "**/__generated__/**",
        "**/autogen/**",
        "*_pb2.py",
        "*_pb2_grpc.py",
        "*_pb.js",
        "*_pb.ts",
        "*.pb.go",
        "*.pb.cc",
        "*.pb.h",
        "*.pb.swift",
        "*_generated.go",
        "*_generated.ts",
        "*.generated.cs",
        "*.designer.cs",
        "*.g.dart",
        "*.freezed.dart",
        "*.min.js",
        "*.min.css",
        "*.bundle.js",
    ),
    representative=(
        "api/generated/client.py",
        "pkg/schema_pb2.py",
        "proto/user.pb.go",
        "web/static/app.min.js",
        "lib/models.freezed.dart",
    ),
)

VENDOR = ExclusionGroup(
    name="vendor",
    description="third-party source checked into the tree",
    globs=(
        "**/vendor/**",
        "**/third_party/**",
        "**/thirdparty/**",
        "**/Pods/**",
        "**/bower_components/**",
    ),
    # `vendor` alone is in parse.DEFAULT_SKIP_DIRS; the other four are not, and
    # DEFAULT_SKIP_DIRS is a flat directory-name set rather than a glob, so it
    # cannot express "under any depth" the way these do.
    representative=(
        "vendor/github.com/pkg/errors/errors.go",
        "packages/api/vendor/lib.go",
        "third_party/zlib/zlib.c",
        "ios/Pods/Alamofire/Source/Alamofire.swift",
    ),
)

BUILD = ExclusionGroup(
    name="build",
    description="compiler and bundler output directories",
    globs=(
        "**/dist/**",
        "**/build/**",
        "**/out/**",
        "**/target/**",
        "**/.next/**",
        "**/.nuxt/**",
        "**/coverage/**",
        "**/__pycache__/**",
    ),
    # Every one of these names is in parse.DEFAULT_SKIP_DIRS except "out", so
    # at the repository root this group is close to a no-op. It earns its keep
    # in a monorepo: DEFAULT_SKIP_DIRS matches a path *segment* anywhere, which
    # also means a legitimate source package literally named `build/` is
    # already invisible -- see docs/architecture.md.
    already_default=True,
    representative=(
        "dist/main.js",
        "packages/web/dist/main.js",
        "target/debug/app",
        "out/gen.go",
    ),
)

DEPENDENCIES = ExclusionGroup(
    name="dependencies",
    description="installed packages and lockfiles",
    globs=(
        "**/node_modules/**",
        "**/site-packages/**",
        "**/.venv/**",
        "**/venv/**",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
        "uv.lock",
        "Cargo.lock",
        "composer.lock",
        "Gemfile.lock",
        "go.sum",
    ),
    representative=(
        "node_modules/react/index.js",
        "packages/web/node_modules/react/index.js",
        "package-lock.json",
        "services/api/go.sum",
    ),
)

SENSITIVE = ExclusionGroup(
    name="sensitive",
    description="credentials, keys and environment files",
    globs=(
        ".env",
        ".env.*",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "*.keystore",
        "*.jks",
        "id_rsa*",
        "id_ed25519*",
        "**/secrets/**",
        "**/.aws/**",
        "**/.ssh/**",
        "**/.gnupg/**",
    ),
    # `repo2graph/security.py` already refuses these by default (and redacts
    # matches inside files it does index). This group is a second, *glob*-shaped
    # net for a tree that names its credentials something security.py does not
    # recognise -- not a replacement for it. `--include-secrets` disables that
    # default; it does not disable this group.
    already_default=True,
    representative=(
        ".env",
        "config/.env.production",
        "certs/server.pem",
        "deploy/secrets/db-password.txt",
    ),
)

GROUPS: dict[str, ExclusionGroup] = {
    g.name: g for g in (GENERATED, VENDOR, BUILD, DEPENDENCIES, SENSITIVE)
}

GROUP_NAMES: tuple[str, ...] = tuple(GROUPS)


def globs_for(names: list[str] | tuple[str, ...]) -> list[str]:
    """Every glob for the named groups, de-duplicated, in a stable order.

    "all" expands to every group. An unknown name raises ValueError naming the
    valid ones -- argparse `choices` already rejects it at the CLI, so this is
    for the Python API.
    """
    wanted: list[str] = []
    for name in names:
        if name == "all":
            wanted.extend(GROUP_NAMES)
        elif name in GROUPS:
            wanted.append(name)
        else:
            raise ValueError(
                f"unknown exclusion group {name!r}; choose from {', '.join(GROUP_NAMES)}, all"
            )

    seen: set[str] = set()
    out: list[str] = []
    for name in wanted:
        for glob in GROUPS[name].globs:
            if glob not in seen:
                seen.add(glob)
                out.append(glob)
    return out


def describe() -> str:
    """The table `--exclude-group help` prints."""
    lines = ["Exclusion groups for `repo2graph build --exclude-group NAME`:", ""]
    for group in GROUPS.values():
        default = "  (most already excluded by default)" if group.already_default else ""
        lines.append(f"  {group.name:<13} {group.description}{default}")
        lines.append(f"  {'':<13} {len(group.globs)} pattern(s), e.g. {', '.join(group.globs[:3])}")
    lines.append("")
    lines.append("  all           every group above")
    lines.append("")
    lines.append("Repeatable, and composable with --exclude. See docs/architecture.md.")
    return "\n".join(lines)


CONFIG_FILE = ".repo2graph.toml"
PYPROJECT = "pyproject.toml"
PYPROJECT_LABEL = f"{PYPROJECT} [tool.repo2graph]"

SECRET_POLICIES = ("redact-match", "exclude-file", "warn-only", "off")


class ConfigError(ValueError):
    """A config file that cannot be used; the message names the file and key."""


def _str_list(v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise TypeError("expected a list of strings")
    return list(v)


def _nonneg_int(v: Any) -> int:
    # bool is an int subclass: `git-history = true` is a mistake, not 1.
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise TypeError("expected an integer >= 0")
    return v


def _pos_int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise TypeError("expected an integer >= 1")
    return v


def _viz_nodes(v: Any) -> int | None:
    if isinstance(v, str) and v.strip().lower() == "all":
        return None
    try:
        return _nonneg_int(v)
    except TypeError:
        raise TypeError('expected an integer >= 0 or "all"') from None


def _max_file_mb(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.1 <= v < float("inf"):
        raise TypeError("expected a finite number >= 0.1")
    return float(v)


def _bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise TypeError("expected true or false")
    return v


def _secret_policy(v: Any) -> str:
    if v not in SECRET_POLICIES:
        raise TypeError(f"expected one of {', '.join(SECRET_POLICIES)}")
    return str(v)


def _repo_relative_path(v: Any) -> str:
    # The repository naming a file of its own: never an absolute path or one
    # that climbs out (`build` also re-checks the resolved path, for symlinks).
    if not isinstance(v, str) or not v.strip() or "\0" in v:
        raise TypeError("expected a path relative to the repository root")
    if (
        PurePosixPath(v).is_absolute()
        or PureWindowsPath(v).anchor
        or ".." in PurePosixPath(v.replace("\\", "/")).parts
    ):
        raise TypeError("expected a path inside the repository, relative to its root")
    return v


# key -> (argparse dest it stands in for, validator)
KEYS: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "include": ("include", _str_list),
    "exclude": ("exclude", _str_list),
    "exclude-dir": ("extra_exclude_dirs", _str_list),
    "git-history": ("git_history", _nonneg_int),
    "git-authors": ("git_authors", _bool),
    "viz-nodes": ("viz_nodes", _viz_nodes),
    "max-call-candidates": ("max_call_candidates", _pos_int),
    "secret-policy": ("secret_policy", _secret_policy),
    "secret-keywords": ("extra_secret_keywords", _str_list),
    "secret-dirs": ("extra_secret_dirs", _str_list),
    "max-file-mb": ("max_file_mb", _max_file_mb),
    "chunk-large-files": ("chunk_large_files", _bool),
    "include-vendor": ("include_vendor", _bool),
    "reference-edges": ("reference_edges", _bool),
    "framework-edges": ("framework_edges", _bool),
    # `build` only: the in-process auto-builds (`rag <src>`, the MCP server)
    # never read an index, so `build_options` below leaves it out.
    "scip": ("scip", _repo_relative_path),
}


@dataclass
class RepoConfig:
    """Validated settings keyed by argparse dest, and where each one came from."""

    values: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.values)

    def label(self, dest: str) -> str | None:
        """`'<source> <key>'` for a dest the config set, e.g. for explain-path."""
        src = self.sources.get(dest)
        if src is None:
            return None
        key = next(k for k, (d, _) in KEYS.items() if d == dest)
        return f"{src} {key}"


def _validate(table: Any, where: str) -> dict[str, Any]:
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: expected a table of settings")
    out: dict[str, Any] = {}
    for key, raw in table.items():
        if key not in KEYS:
            raise ConfigError(
                f"{where}: unknown key {key!r} (known keys: {', '.join(sorted(KEYS))})"
            )
        dest, check = KEYS[key]
        try:
            out[dest] = value = check(raw)
        except TypeError as exc:
            raise ConfigError(f"{where}: key {key!r}: {exc}, got {raw!r}") from None
        except OverflowError:
            raise ConfigError(f"{where}: key {key!r}: number out of range") from None
        if isinstance(value, float) and not math.isfinite(value):
            raise ConfigError(f"{where}: key {key!r}: expected a finite number, got {raw!r}")
    return out


def load(repo: Path | str) -> RepoConfig:
    """Read and validate the repo's config files.

    Raises:
        ConfigError: An unknown key, a mistyped value, or an unparseable
            `.repo2graph.toml`. An unparseable `pyproject.toml` is only noted:
            it belongs to the project, and indexing it did not need it before.
    """
    from .events import diagnostic

    root = Path(repo)
    own = root / CONFIG_FILE
    pyproject = root / PYPROJECT
    try:
        own_text = _read(own)
    except (OSError, UnicodeDecodeError) as exc:
        # Never silently ignored: it may carry the repo's secret rules.
        raise ConfigError(f"{own}: cannot be read as UTF-8 text: {exc}") from None
    try:
        py_text = _read(pyproject)
    except (OSError, UnicodeDecodeError):
        py_text = None
    # The cheap textual check keeps every repo without a table from paying for a
    # TOML parse.
    if own_text is None and (py_text is None or "repo2graph" not in py_text):
        return RepoConfig()

    cfg = RepoConfig()
    if own_text is not None:
        try:
            data = tomllib.loads(own_text)
        except (ValueError, RecursionError) as exc:
            raise ConfigError(f"{own}: not valid TOML: {exc}") from None
        for dest, value in _validate(data, str(own)).items():
            cfg.values[dest] = value
            cfg.sources[dest] = CONFIG_FILE
    if py_text is not None and "repo2graph" in py_text:
        try:
            data = tomllib.loads(py_text)
        except (ValueError, RecursionError) as exc:
            diagnostic(f"note: {pyproject} ignored for repo2graph settings: not valid TOML: {exc}")
            return cfg
        tool = data.get("tool")
        if isinstance(tool, dict) and "repo2graph" in tool:
            where = f"{pyproject} [tool.repo2graph]"
            for dest, value in _validate(tool["repo2graph"], where).items():
                cfg.values[dest] = value
                cfg.sources[dest] = PYPROJECT_LABEL
    return cfg


def _read(path: Path) -> str | None:
    """The file's text; None only when there is no entry at all at `path`.

    A directory or a dangling symlink there raises (OSError), so a config that
    exists but cannot be read is never mistaken for an absent, optional one.
    """
    if not path.exists() and not path.is_symlink():
        return None
    if not path.is_file():  # a directory, a dangling symlink, or a FIFO that would block
        raise OSError(f"{path} is not a regular file")
    # -sig: some Windows editors start the file with a BOM, which TOML rejects.
    return path.read_text(encoding="utf-8-sig")


_BUILD_CONFIG_DESTS = (
    "extra_exclude_dirs",
    "include_vendor",
    "chunk_large_files",
    "reference_edges",
    "framework_edges",
    "secret_policy",
    "extra_secret_keywords",
    "extra_secret_dirs",
)
_BUILD_DESTS = ("include", "exclude", "git_history", "git_authors", "max_call_candidates")


def build_options(values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split config values into `BuildConfig(...)` and `build(...)` keyword arguments.

    For the in-process builds that have no argparse namespace to merge into
    (`rag <src>`, the MCP auto-build). Only keys the config set appear, so an
    empty config leaves both calls exactly as they were.
    """
    config_kw = {d: values[d] for d in _BUILD_CONFIG_DESTS if d in values}
    if "max_file_mb" in values:
        config_kw["max_file_bytes"] = int(values["max_file_mb"] * 1_000_000)
    build_kw = {d: values[d] for d in _BUILD_DESTS if d in values}
    for d in ("include", "exclude"):
        if d in build_kw:
            build_kw[d] = build_kw[d] or None
    return config_kw, build_kw
