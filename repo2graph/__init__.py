import importlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if sys.platform == "win32":
    # Windows looks in the current directory before PATH, so a `git.exe` in the
    # repository being indexed would run in place of git.
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

if TYPE_CHECKING:
    from .chunks import build_chunks, iter_chunks
    from .graph import Graph, build
    from .viz import write_html

__all__ = ["Graph", "build", "build_chunks", "iter_chunks", "write_html"]

# Imported on first use (PEP 562): `graph` alone costs a tree-sitter import,
# which `repo2graph --version` and every query would otherwise pay.
_LAZY = {
    "Graph": "graph",
    "build": "graph",
    "build_chunks": "chunks",
    "iter_chunks": "chunks",
    "write_html": "viz",
}
# Submodules `import repo2graph` used to load, so `repo2graph.graph` still resolves.
_SUBMODULES = frozenset(
    "bindings chunks cochange config derived discovery edgemeta events export graph imports "
    "integrity parse parsepool scip security viz".split()
)


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        value = getattr(importlib.import_module(f"{__name__}.{_LAZY[name]}"), name)
        globals()[name] = value
        return value
    if name in _SUBMODULES:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__, *_SUBMODULES})


# Static fallback: kept in sync with pyproject.toml's [project] version by
# scripts/bump_version.py (see scripts/version_surfaces.py's SURFACES table)
# and checked on every commit by scripts/check_version.py. This is the only
# quoted __version__ literal in this file (tests/test_compat.py asserts
# exactly that) -- _resolve_version() below never assigns a second one, only
# the result of a function call.
__version__ = "5.3.0"


def _parse_toml(content: str) -> dict[str, Any] | None:
    """Parsed TOML, or None if the content is malformed.

    `tomllib` is stdlib on the 3.11 floor, so there is no availability case to
    distinguish any more -- this used to return
    `(tomllib_was_available, parsed_or_None)` and carry a regex reader for
    3.10, where the import could fail. Both went with the 3.10 drop.

    A local import rather than a module-level one: `import repo2graph` should
    not pay for `tomllib` unless a version actually has to be resolved from a
    source checkout.
    """
    import tomllib

    try:
        return tomllib.loads(content)
    except (ValueError, TypeError):
        return None


def _pyproject_version(pyproject: Path) -> str | None:
    """`[project] version` read straight out of a pyproject.toml, or None.

    stdlib-only, matching what scripts/check_version.py and
    tests/test_version_surfaces.py do.
    """
    try:
        content = pyproject.read_text(encoding="utf8")
    except OSError:
        return None
    data = _parse_toml(content)
    project = data.get("project") if isinstance(data, dict) else None
    if isinstance(project, dict) and project.get("name") == "repo2graph":
        v = project.get("version")
        return v if isinstance(v, str) else None
    return None


def _sibling_dist_info_version(site: Path) -> str | None:
    """The version of the one `repo2graph-X.Y.Z.dist-info` beside this package.

    What `importlib.metadata` would answer for a plain install, without its
    import cost. Anything but exactly one plain version is left to it.
    """
    import re

    found = list(site.glob("repo2graph-*.dist-info"))
    if len(found) != 1:
        return None
    dist_info = found[0]
    m = re.fullmatch(r"repo2graph-(\d+(?:\.\d+)*)\.dist-info", dist_info.name)
    if not m:
        return None
    metadata = dist_info / "METADATA"
    if metadata.is_file():
        try:
            for line in metadata.read_text(encoding="utf8").splitlines():
                if not line:
                    break
                if line.startswith("Version:"):
                    ver = line.split(":", 1)[1].strip()
                    return ver or None
        except UnicodeError:
            return m.group(1)
        except OSError:
            return None
        return None
    return m.group(1)


def _resolve_version() -> str:
    """Source checkout beats a stale installed dist-info (issue #340).

    `importlib.metadata.version("repo2graph")` answers from whatever
    package this interpreter's environment happens to have registered -- a
    leftover `pip install repo2graph==1.6.0` elsewhere on the path silently
    shadows the real version of a source checkout being run directly
    (`python -m repo2graph.cli`, `pytest`, an editable checkout that ended
    up behind a stale dist-info). When this file's own directory sits
    inside a checkout with a top-level pyproject.toml that names this
    project, that pyproject.toml is unambiguous and wins. Otherwise this
    genuinely is an installed package -- including a normal `pip install
    -e .` whose dist-info pip itself keeps current -- so dist-info answers
    correctly, which is doctor.py's `code_ver != dist_ver` drift check's
    other half.
    """
    checkout_root = Path(__file__).resolve().parent.parent
    v = _pyproject_version(checkout_root / "pyproject.toml")
    if v is not None:
        return v
    if (v := _sibling_dist_info_version(checkout_root)) is not None:
        return v
    import importlib.metadata

    try:
        return importlib.metadata.version("repo2graph")
    except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
        return __version__


__version__ = _resolve_version()
