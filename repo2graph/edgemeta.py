"""Edge metadata schema, confidence scoring constants, and evidence formatting."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

# --- Which repo-relative paths are test code.

__all__ = ["is_test_path"]

_TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__", "spec", "specs"})
# Matched against the lowercased basename.
_TEST_BASENAME_SUFFIXES = (
    "_test.py",
    "_test.go",
    "_test.rb",
    "_spec.rb",
    ".test.ts",
    ".test.js",
    ".test.tsx",
    ".test.jsx",
    ".spec.ts",
    ".spec.js",
    ".spec.tsx",
    ".spec.jsx",
    ".test.mjs",
    ".test.cjs",
    ".test.mts",
    ".spec.mjs",
    ".spec.cjs",
    ".spec.mts",
    ".test.cts",
    ".spec.cts",
    # Cypress specs and Nest's `app.e2e-spec.ts`.
    *(f"{kind}.{ext}" for kind in (".cy", ".e2e-spec") for ext in ("ts", "tsx", "js", "jsx")),
    # Deno's `{*_,*.,}test.*` and Bun's `*_test.*` / `*_spec.*`.
    *(
        f"_{kind}.{ext}"
        for kind in ("test", "spec")
        for ext in ("ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs")
    ),
)
# Matched against the basename as written. JVM convention is a capitalised
# `FooTest.java`; lowercasing first would also claim `Latest.java` and
# `Contest.java`, which is the suffix bug this module exists to avoid.
_TEST_BASENAME_SUFFIXES_CASED = (
    "Test.java",
    "Tests.java",
    "Test.kt",
    "Tests.kt",
    "Test.php",
    "Tests.php",
    "Test.cs",
    "Tests.cs",
    "Tests.swift",
    "Test.scala",
    "Spec.scala",
)


@lru_cache(maxsize=1 << 16)  # asked of the same few thousand paths a million times a build
def is_test_path(path: str) -> bool:
    """Whether a repo-relative path is test code, matched per path component.

    `endswith("test.py")` is true of `latest.py`, `fastest.py` and
    `manifest.py`, so the check is on components and known suffixes -- the bug
    the original version of this predicate was written to fix, which is why the
    property test in `tests/test_properties.py` pins separator invariance.
    """
    raw = str(path or "").replace("\\", "/").split("/")
    parts = [p.lower() for p in raw]
    if any(p in _TEST_DIR_NAMES or p.startswith("test_") for p in parts[:-1]):
        return True
    base = parts[-1]
    return (
        base in ("test.py", "tests.py", "conftest.py")  # `tests.py`: Django's app tests
        or base.startswith("test_")
        or base.endswith(_TEST_BASENAME_SUFFIXES)
        or raw[-1].endswith(_TEST_BASENAME_SUFFIXES_CASED)
    )


EDGE_SCHEMA_VERSION = "2"
OVERVIEW_MIN_CALL_CONFIDENCE = 0.5
SCOPED_CALL_KINDS = frozenset(
    {
        "self_recursive",
        "same_class",
        "base_class",
        "same_file",
        "import_alias",
        "imported_symbol",
        # imports.py: the module member resolves to one target.
        "module_member",
        # `Response.success()`, `Walker::new()`: the call names the type.
        "static_type",
    }
)


def counts_as_call(e: dict[str, Any]) -> bool:
    """Determine whether a CALLS edge represents a confident call target.

    Args:
        e: Edge dictionary containing confidence and resolution attributes.

    Returns:
        True if the edge represents a scoped or sufficiently confident call.
    """
    # Both flags mean "an in-repo name collided with one the language defines":
    # a builtin method on a receiver of unknown type, or a bare call to a builtin
    # free function. Neither is evidence of a call, so neither belongs in the
    # repo map's most-called ranking -- which is what this gate feeds.
    if e.get("untyped_receiver") or e.get("shadowed_builtin"):
        return False
    if e.get("resolution_kind") in SCOPED_CALL_KINDS:
        return True
    conf = e.get("confidence", 1.0)
    return not isinstance(conf, (int, float)) or conf >= OVERVIEW_MIN_CALL_CONFIDENCE


METHOD_TREE_SITTER = "tree-sitter"
METHOD_NAME_RESOLVER = "name-resolver"
METHOD_FILESYSTEM = "filesystem"
METHOD_GIT_LOG = "git-log"
# Derived from edges already in the graph rather than read from source or
# history. `TESTS` is the one user: a path over CALLS edges, so its confidence
# is the product of theirs and its evidence is the call site the path starts at.
METHOD_CALL_GRAPH = "call-graph"
# `build --scip` only (#380): the target a SCIP index (a compiler-grade
# indexer's output) names for the call or base at `evidence`. Always 1.0.
METHOD_SCIP = "scip"

METHODS: dict[str, str] = {
    METHOD_TREE_SITTER: "read directly from a tree-sitter parse tree",
    METHOD_NAME_RESOLVER: "a parsed name matched against the repository's definitions",
    METHOD_FILESYSTEM: "directory structure; no parsing involved",
    METHOD_GIT_LOG: "commit history; correlational, never causal",
    METHOD_CALL_GRAPH: "derived from a path of CALLS edges; inherits their confidence",
    METHOD_SCIP: "the target a SCIP index names for this call site or base; exact",
}

STANDARD_FIELDS: tuple[str, ...] = ("src", "dst", "type", "method", "confidence", "evidence")


def tree_sitter_method(lang: str | None) -> str:
    """Format tree-sitter extraction method string.

    Args:
        lang: Programming language identifier, or None.

    Returns:
        Method string formatted as 'tree-sitter/<lang>' or 'tree-sitter'.
    """
    return f"{METHOD_TREE_SITTER}/{lang}" if lang else METHOD_TREE_SITTER


def evidence(path: str | None, line: int | None) -> dict[str, Any] | None:
    """Construct an evidence record for a relationship.

    Args:
        path: File path where the relationship is declared.
        line: 1-based line number.

    Returns:
        Dictionary with 'path' and 'line', or None if invalid or absent.
    """
    if not path or not line or line < 1:
        return None
    return {"path": path, "line": int(line)}


_CONSTRUCTORS = frozenset({"__init__", "__new__", "__post_init__", "constructor", "initialize"})


def constructor_class(node_id: str, node: Any) -> str | None:
    """The class a constructor method builds: `Client()` is a call edge to `Client`, not `__init__`.

    `node` looks a node up by id. Covers `__init__`-style names and Java/C# `Foo.Foo`.
    """
    cls, dot, name = node_id.rpartition(".")
    name = name.partition("@")[0]  # an overload, `Foo.Foo@L10`
    if not dot or "::" not in cls:
        return None
    if name not in _CONSTRUCTORS and name != cls.rpartition("::")[2].rpartition(".")[2]:
        return None
    rec = node(cls) or {}
    return cls if rec.get("kind") in ("class", "struct", "object") else None


def same_name_constructor(node: Any) -> str | None:
    """The class name a Java, C# or C++ constructor (`Foo.Foo`) builds, else None.

    No call edge targets one: `new Foo()` calls the class. C++ out-of-line `Foo::Foo()`
    definitions are kind "function".
    """
    lang, name = node.get("lang"), str(node.get("name") or "")
    kinds = ("method", "function") if lang == "cpp" else ("method",)
    if (
        lang in ("java", "csharp", "cpp")
        and node.get("kind") in kinds
        and str(node.get("qualname") or "").split(".")[-2:] == [name] * 2
    ):
        return name
    return None


def file_of(node_id: str) -> str | None:
    """Extract relative source file path from a graph node identifier.

    Args:
        node_id: Graph node identifier (e.g. 'sym:pkg/mod.py::fn', 'file:pkg/mod.py').

    Returns:
        Relative file path string, or None if the identifier has no file component.
    """
    if node_id.startswith("sym:"):
        return node_id[4:].split("::", 1)[0] or None
    if node_id.startswith("file:"):
        return node_id[5:] or None
    return None


def normalize(edge: dict[str, Any]) -> dict[str, Any]:
    """Populate default edge metadata fields in standard key order.

    Args:
        edge: Edge dictionary to normalize.

    Returns:
        Edge dictionary with standard fields and sorted attributes.
    """
    edge.setdefault("method", METHOD_TREE_SITTER)
    edge.setdefault("confidence", 1.0)
    edge.setdefault("evidence", None)

    ordered = {key: edge[key] for key in STANDARD_FIELDS if key in edge}
    if len(ordered) < len(edge):
        for key in sorted(edge.keys() - ordered.keys()):
            ordered[key] = edge[key]
    return ordered


def cite(edge: dict[str, Any]) -> str | None:
    """Format an edge's evidence as 'path:line'.

    Args:
        edge: Edge dictionary.

    Returns:
        'path:line' string, or None if evidence is absent.
    """
    ev = edge.get("evidence")
    if not isinstance(ev, dict):
        return None
    path, line = ev.get("path"), ev.get("line")
    if not path or not line:
        return None
    return f"{path}:{line}"


def describe(edge: dict[str, Any]) -> str:
    """Format a summary string of an edge's confidence, method, and evidence.

    Args:
        edge: Edge dictionary.

    Returns:
        Single-line human-readable summary.
    """
    conf = edge.get("confidence")
    method = str(edge.get("method") or "unknown")
    bits = []
    if isinstance(conf, (int, float)):
        n = edge.get("candidate_count")
        if conf >= 1.0 and isinstance(n, int) and n > 1:
            # Scope picked one of several same-named definitions: certain only
            # as far as that scope rule is, so never call it unambiguous.
            how = edge.get("resolution_kind") or "scope"
            bits.append(f"confidence 1.0 (picked by {how} from {n} same-named definitions)")
        elif conf >= 1.0:
            bits.append("confidence 1.0 (unambiguous)")
        else:
            bits.append(
                f"confidence {conf} (1 of {n} candidate targets)"
                if n
                else f"confidence {conf} (ambiguous)"
            )
    bits.append(f"via {method}")
    where = cite(edge)
    if where:
        bits.append(f"evidence {where}")
    kind = edge.get("call_kind")
    if kind and kind != "static":
        bits.append(f"call is {kind}, so the runtime target may differ")
    return "; ".join(bits)
