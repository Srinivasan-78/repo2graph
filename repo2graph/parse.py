"""Discovery, language configs, and tree-sitter based symbol/call extraction."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
from bisect import bisect_left
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from functools import cache, lru_cache
from pathlib import Path
from typing import Any, TypedDict, cast

from tree_sitter import Node, Parser, Tree

from .bindings import (
    BINDING_LANGS,
    FRAMEWORK_LANGS,
    REF_LANGS,
    VALUE_KINDS,
    Bindings,
    LocalNames,
    _finish_refs,
    _js_ref,
    _js_value_kind,
    _py_ref,
    _py_value_symbol,
    _RefState,
    _text,
    annotation_type,
    injected_dependencies,
    model_relations,
    mount_prefix,
    route_from_decorator,
)
from .events import diagnostic
from .parsepool import PARSE_TIMEOUT_S
from .security import (
    MAX_QUALNAME_CHARS,
    clean_identifier,
    redact_content,
    scan_content_secrets,
)

# Shared with graph._IMPORT_RE so the two readers of an import line cannot drift.
PY_FROM_IMPORT_RE = re.compile(r"^from\s+(?=[\w.])(\.*(?:\w[\w.]*)?)\s+import\s+([\w\s,*()]+)")
PY_IMPORT_RE = re.compile(r"^import\s+([\w\.,\s]+)")
JAVA_IMPORT_RE = re.compile(r"import\s+(?:static\s+)?([\w\.\*]+)")
RUBY_REQUIRE_RE = re.compile(r"""(?:require_relative|require|load)\s*(?:\(\s*)?['"]([^'"]+)['"]""")


class ParseError(RuntimeError):
    """Raised when parser strictness policy encounters parse errors."""


@dataclass
class ImportDetail:
    """Structured information about an import statement."""

    raw: str
    module: str
    name: str | None = None
    alias: str | None = None
    # 1-based line, counted on "\n" only (tree-sitter's Point.row and
    # chunks._lines() agree; splitlines() would not).
    line: int | None = None


EXT_LANG = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".ino": "cpp",
    ".inl": "cpp",
    ".ipp": "cpp",
    ".tpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".cs": "csharp",
    ".php": "php",
    ".phtml": "php",
    ".kt": "kotlin",
    ".scala": "scala",
    ".swift": "swift",
    ".sh": "bash",
    ".ksh": "bash",
    ".bash": "bash",
    ".lua": "lua",
    # `.m` is also MATLAB: `refine_lang` keeps it only with an Objective-C signal.
    ".m": "objc",
    ".mm": "objc",
    ".tf": "hcl",
    ".tfvars": "hcl",
    ".hcl": "hcl",
    # Not grammars of their own: `refine_lang` hands the code inside them to
    # the JavaScript/TypeScript or Python parser (#398).
    ".vue": "vue",
    ".svelte": "svelte",
    ".ipynb": "ipynb",
}

# `.h` defaults to "c" in EXT_LANG; any of these in the content makes it C++
# (#377). None appears in ordinary code of a plain C header.
CPP_HEADER_HINTS = (
    b"class ",
    b"namespace ",
    b"template",
    b"public:",
    b"private:",
    b"protected:",
    b"#include <string>",
    b"#include <vector>",
    b"::",
    b"std::",
)
# A header can be C++ by its base classes or virtual members alone.
_CPP_HEADER_RE = re.compile(
    rb"^[ \t]*(?:struct[ \t]+(?:[A-Z][A-Z0-9_]+[ \t]+)?\w+[ \t]*(?:final[ \t]*)?:[^:;{}]*\{|virtual\b[^;{}()\n]*\(|~\w+[ \t]*\()",
    re.M,
)


# Directives no C, C++ or MATLAB file contains. `@interface`/`@protocol`
# settle a `.h` as Objective-C before the C++ hints are consulted, and any of
# these keeps a `.m` file as Objective-C rather than MATLAB (#398).
OBJC_HINTS = (b"@interface", b"@implementation", b"@protocol", b"#import")


def sniff_header_lang(raw: bytes) -> str:
    """Guess "c", "cpp" or "objc" for a `.h` file from its content (#377).

    Best-effort: any single C++ signal anywhere in `raw` wins.
    """
    if b"@interface" in raw or b"@protocol" in raw:
        return "objc"
    if any(h in raw for h in CPP_HEADER_HINTS) or _CPP_HEADER_RE.search(raw):
        return "cpp"
    return "c"


# The end tag may carry whitespace or junk before its `>` (`</script\t\n x>`);
# HTML still closes the block there, so the code must stop there too.
_SCRIPT_OPEN_RE = re.compile(r"<script\b", re.I)
_SCRIPT_CLOSE_RE = re.compile(r"</script\b", re.I)
_TS_LANG_ATTR_RE = re.compile(r"""\blang\s*=\s*["']?(tsx|ts|typescript)\b""", re.I)


def component_script(raw: bytes) -> tuple[str, bytes]:
    """The `<script>` blocks of a Vue or Svelte component, at their own lines.

    Everything outside them becomes empty lines, so every line number the
    JavaScript/TypeScript parser reports is the line in the `.vue`/`.svelte`
    file. A `lang="ts"` on any block parses them all as TypeScript.
    """
    text = raw.decode("utf-8", "replace")
    parts: list[str] = []
    lang, pos, resume = "javascript", 0, 0
    # Found step by step: one regex for the whole block is quadratic on a file
    # of unclosed tags. `pos` counts newlines from; `resume` is where the next
    # opening tag is looked for: past the closing tag, whose attributes may
    # themselves spell `<script>`.
    while tag := _SCRIPT_OPEN_RE.search(text, resume):
        start = text.find(">", tag.end()) + 1
        close = _SCRIPT_CLOSE_RE.search(text, start) if start else None
        if close is None or (close_end := text.find(">", close.end())) == -1:
            break
        parts.append("\n" * text.count("\n", pos, start))
        parts.append(text[start : close.start()])
        pos, resume = close.start(), close_end + 1
        attr = _TS_LANG_ATTR_RE.search(text, tag.end(), start)
        if attr:
            lang = "tsx" if attr.group(1).lower() == "tsx" else "typescript"
    parts.append("\n" * text.count("\n", pos))
    return lang, "".join(parts).encode("utf8")


# nbformat writes one cell key per line, sorted, so `cell_type` comes before
# `source` and both sit at the same indent; a key at any other indent is
# inside an output or metadata and is not the cell's.
_NB_CELL_TYPE_RE = re.compile(r'^(\s*)"cell_type"\s*:\s*"(\w+)"')
_NB_SOURCE_RE = re.compile(r'^(\s*)"source"\s*:\s*\[\s*$')
_NB_STRING_RE = re.compile(r'^\s*("(?:[^"\\]|\\.)*")\s*,?\s*$')
_NB_MAGIC_RE = re.compile(r"^\s*[%!?]")


def notebook_code(raw: bytes) -> bytes:
    """A Jupyter notebook's code cells, each at the lines it occupies in the file.

    Every other line becomes empty, so the Python parser's line numbers are
    the notebook's own and a citation opens on the right line of the `.ipynb`.
    The `"source": [` line of each code cell becomes `# cell N` (N counts
    every cell from 1, as Jupyter shows them), so a chunk names its cell.
    IPython magics and shell escapes (`%time`, `!pip`) become empty lines.
    A notebook not written one source line per JSON line (minified) yields
    nothing rather than wrong line numbers.
    """
    lines = raw.decode("utf-8", "replace").split("\n")
    out = [""] * len(lines)
    cell, cell_type, indent, in_source = 0, "", None, False
    for i, line in enumerate(lines):
        if in_source:
            m = _NB_STRING_RE.match(line)
            if m is None:
                in_source = False
            elif cell_type == "code":
                try:
                    code = json.loads(m.group(1))
                except ValueError:
                    code = ""
                code = code.rstrip("\r\n").replace("\r", "").replace("\n", " ")
                out[i] = "" if _NB_MAGIC_RE.match(code) else code
            continue
        if m := _NB_CELL_TYPE_RE.match(line):
            if indent is None or len(m.group(1)) == indent:
                indent = len(m.group(1))
                cell += 1
                cell_type = m.group(2)
        elif (m := _NB_SOURCE_RE.match(line)) and len(m.group(1)) == indent:
            in_source = True
            if cell_type == "code":
                out[i] = f"# cell {cell}"
    return "\n".join(out).encode("utf8")


def refine_lang(lang: str | None, suffix: str, raw: bytes) -> tuple[str | None, bytes]:
    """The language to parse a file as, and the bytes to give that parser.

    `EXT_LANG` maps an extension; this settles what the extension cannot:
    a `.h` header's C, C++ or Objective-C (#377), a `.m` file's Objective-C
    or MATLAB (None: not parsed), and the code inside a Vue or Svelte
    component or a notebook (#398). Line numbers are always the file's own.
    """
    if lang == "c" and suffix == ".h":
        return sniff_header_lang(raw), raw
    if lang == "objc" and suffix == ".m":
        return ("objc" if any(h in raw for h in OBJC_HINTS) else None), raw
    if lang in ("vue", "svelte"):
        return component_script(raw)
    if lang == "ipynb":
        return "python", notebook_code(raw)
    return lang, raw


# Languages read through `refine_lang` as a whole file: their code cannot be
# found in an arbitrary slice, so `--chunk-large-files` does not slice them.
EMBEDDED_LANGS = frozenset({"vue", "svelte", "ipynb"})


DOC_EXT = {".md", ".mdx", ".rst", ".txt", ".adoc"}
CONFIG_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}


class LangConfig(TypedDict):
    kind_map: dict[str, str]
    call_types: set[str]
    import_types: set[str]
    doc: str


LANG_CFG: dict[str, LangConfig] = {
    "python": {
        "kind_map": {"function_definition": "function", "class_definition": "class"},
        "call_types": {"call"},
        "import_types": {"import_statement", "import_from_statement"},
        "doc": "python",
    },
    "javascript": {
        "kind_map": {
            "function_declaration": "function",
            "generator_function_declaration": "function",
            "method_definition": "method",
            "class_declaration": "class",
            "variable_declarator": "maybe_function",
            # `class C { json = (body) => ... }` defines a method;
            # `maybe_function` keeps `limit = 42` out.
            "field_definition": "maybe_function",
            # `res.send = function send() {}`; see _js_member_assignment.
            "assignment_expression": "maybe_function",
            # `export { Hono as HonoBase }`; `maybe_alias` keeps the bare
            # `export { Hono }` and re-exports out. See _export_specifier_alias.
            "export_specifier": "maybe_alias",
            # `const A = class {}`, `module.exports = class Foo {}`
            "class": "class",
            # `export const api = { get: () => 1 }`; see _resolve_kind.
            "pair": "maybe_function",
            # `export default () => 2`: a symbol only there; see _is_default_export.
            "arrow_function": "maybe_default",
            "function_expression": "maybe_default",
            "generator_function": "maybe_default",
        },
        "call_types": {"call_expression", "new_expression"},
        "import_types": {"import_statement", "export_statement"},
        "doc": "jsdoc",
    },
    "go": {
        "kind_map": {
            "function_declaration": "function",
            "method_declaration": "method",
            "type_spec": "type",
            "type_alias": "type",
            # Interface methods (`method_spec` in older grammars) and `var F = func(){}`.
            "method_elem": "method_signature",
            "method_spec": "method_signature",
            "var_spec": "maybe_function",
        },
        # `type_conversion_expression`: how `util.Generic[int](x)` parses.
        "call_types": {"call_expression", "type_conversion_expression"},
        "import_types": {"import_spec"},
        "doc": "line",
    },
    "rust": {
        "kind_map": {
            "function_item": "function",
            "struct_item": "struct",
            "enum_item": "enum",
            "trait_item": "trait",
            "impl_item": "impl",
            "mod_item": "module",
            "type_item": "type",
            "union_item": "struct",
            "macro_definition": "macro",
            "function_signature_item": "method_signature",
        },
        "call_types": {"call_expression", "macro_invocation"},
        "import_types": {"use_declaration"},
        "doc": "line",
    },
    "java": {
        "kind_map": {
            "method_declaration": "method",
            "constructor_declaration": "method",
            "compact_constructor_declaration": "method",
            "class_declaration": "class",
            "record_declaration": "class",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            "annotation_type_declaration": "interface",
        },
        "call_types": {"method_invocation", "object_creation_expression"},
        "import_types": {"import_declaration"},
        "doc": "jsdoc",
    },
    "ruby": {
        "kind_map": {
            "method": "method",
            "singleton_method": "method",
            "class": "class",
            "module": "module",
            # `attr_reader :x`, `define_method(:x)`, `alias`, `S = Struct.new do`.
            "simple_symbol": "ruby_dsl",
            "call": "ruby_dsl",
            "alias": "ruby_dsl",
            "assignment": "ruby_dsl",
        },
        "call_types": {"call"},
        "import_types": set(),
        "doc": "line",
    },
    "c": {
        "kind_map": {
            "function_definition": "function",
            "struct_specifier": "struct",
            "union_specifier": "struct",
            "enum_specifier": "enum",
            "preproc_function_def": "function",  # `#define F(x) ...`
        },
        "call_types": {"call_expression"},
        "import_types": {"preproc_include"},
        "doc": "line",
    },
    "csharp": {
        "kind_map": {
            "method_declaration": "method",
            "class_declaration": "class",
            "record_declaration": "class",
            "interface_declaration": "interface",
            "struct_declaration": "struct",
            "enum_declaration": "enum",
            "delegate_declaration": "type",
            "constructor_declaration": "method",
            "destructor_declaration": "method",
            # Its own kind: `graph` never takes a property as a call target.
            "property_declaration": "property",
            "indexer_declaration": "method",
            "operator_declaration": "method",
            "conversion_operator_declaration": "method",
            "local_function_statement": "function",
        },
        "call_types": {"invocation_expression", "object_creation_expression"},
        "import_types": {"using_directive"},
        "doc": "line",
    },
    "php": {
        "kind_map": {
            "function_definition": "function",
            "method_declaration": "method",
            "class_declaration": "class",
            "interface_declaration": "interface",
            "trait_declaration": "trait",
            "enum_declaration": "enum",
        },
        "call_types": {
            "function_call_expression",
            "member_call_expression",
            "scoped_call_expression",
            "object_creation_expression",
            "nullsafe_member_call_expression",  # `$a?->help()`
        },
        "import_types": {"namespace_use_declaration"},
        "doc": "jsdoc",
    },
    "kotlin": {
        "kind_map": {
            "function_declaration": "function",
            "class_declaration": "class",
            "object_declaration": "object",
            "secondary_constructor": "method",
            "getter": "method",
            "setter": "method",
        },
        "call_types": {"call_expression"},
        "import_types": {"import_header"},
        "doc": "jsdoc",
    },
    "swift": {
        "kind_map": {
            "function_declaration": "function",
            "class_declaration": "class",
            "protocol_declaration": "protocol",
            "init_declaration": "function",
            "deinit_declaration": "function",
            "subscript_declaration": "function",
            "protocol_function_declaration": "function",
        },
        "call_types": {"call_expression"},
        "import_types": {"import_declaration"},
        "doc": "line",
    },
    "scala": {
        "kind_map": {
            "function_definition": "function",
            "class_definition": "class",
            "object_definition": "object",
            "trait_definition": "trait",
            "function_declaration": "function",  # abstract `def abs: Int`
            "enum_definition": "enum",
            "package_object": "object",
            "type_definition": "type",
            "given_definition": "object",
        },
        "call_types": {"call_expression", "instance_expression"},  # `new X()`
        "import_types": {"import_declaration"},
        "doc": "line",
    },
    "bash": {
        "kind_map": {"function_definition": "function"},
        "call_types": {"command"},
        "import_types": set(),
        "doc": "line",
    },
    "lua": {
        "kind_map": {
            "function_declaration": "function",
            # `M.d = function() end` and `{ f = function() end }`.
            "assignment_statement": "maybe_function",
            "field": "maybe_function",
        },
        "call_types": {"function_call"},
        "import_types": set(),
        "doc": "line",
    },
    "objc": {
        "kind_map": {
            # A category (`@interface Cache (Extra)`) is the same node type
            # and the same first identifier, so its methods join the class.
            "class_interface": "class",
            "class_implementation": "class",
            "protocol_declaration": "protocol",
            "method_definition": "method",
            "function_definition": "function",
        },
        "call_types": {"call_expression", "message_expression"},
        "import_types": {"preproc_include"},
        "doc": "line",
    },
    "hcl": {
        # Resolved per node by `_hcl_symbol`: a top-level block is named by its
        # Terraform address (`aws_s3_bucket.logs`, `var.env`, `module.vpc`),
        # and each attribute of a top-level `locals` block is `local.<name>`.
        "kind_map": {"block": "hcl", "attribute": "hcl"},
        "call_types": {"function_call"},
        "import_types": set(),
        "doc": "line",
    },
}
LANG_CFG["typescript"] = cast(LangConfig, dict(LANG_CFG["javascript"]))
LANG_CFG["typescript"]["kind_map"] = dict(
    LANG_CFG["javascript"]["kind_map"],
    interface_declaration="interface",
    type_alias_declaration="type",
    enum_declaration="enum",
    abstract_class_declaration="class",
    internal_module="namespace",
    abstract_method_signature="method",
    method_signature="method_signature",  # an interface member; see _declaration_kind
    # Ambient `declare function f()`; a `declare class C { m() }` member is settled in _settle_kind.
    function_signature="signature",
    # TypeScript's grammar names the class-field node differently from
    # JavaScript's `field_definition`, so inheriting the map is not enough.
    public_field_definition="maybe_function",
)
LANG_CFG["tsx"] = LANG_CFG["typescript"]
LANG_CFG["cpp"] = cast(LangConfig, dict(LANG_CFG["c"]))
# `new Foo(1)` calls the class `Foo`; C has no `new`.
LANG_CFG["cpp"]["call_types"] = LANG_CFG["c"]["call_types"] | {"new_expression"}
LANG_CFG["cpp"]["kind_map"] = dict(
    LANG_CFG["c"]["kind_map"], class_specifier="class", namespace_definition="namespace"
)

# Callee names that mean a dynamic/reflective call. Per language, never one
# global set: "send"/"call"/"apply" are ordinary method names elsewhere.
DYNAMIC_CALLEES: dict[str, frozenset[str]] = {
    "python": frozenset({"getattr", "setattr", "eval", "exec", "__import__"}),
    "javascript": frozenset({"eval", "apply", "call"}),
    "typescript": frozenset({"eval", "apply", "call"}),
    "tsx": frozenset({"eval", "apply", "call"}),
    "ruby": frozenset({"send", "public_send", "instance_eval", "eval"}),
    "php": frozenset({"call_user_func", "call_user_func_array", "eval"}),
}

DEFAULT_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "venv",
    ".venv",
    # Not "env": axios keeps source in `lib/env/`. A virtualenv of any name is pruned
    # by its `pyvenv.cfg` (discovery._walk_files), and its packages by "site-packages".
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    "vendor",
    ".idea",
    ".vscode",
    "site-packages",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    "coverage",
    ".terraform",
    ".ruff_cache",
    ".eggs",
    ".cache",
    ".gradle",
    ".direnv",
    ".yarn",
}
MAX_BYTES = 1_500_000


@dataclass
class BuildConfig:
    max_file_bytes: int = 1_500_000
    extra_exclude_dirs: list[str] = field(default_factory=list)
    include_vendor: bool = False
    chunk_large_files: bool = False
    max_nodes: int = 0
    max_edges: int = 0
    max_chunks: int = 0
    max_bytes: int = 0
    max_memory_mb: float = 0.0
    max_build_seconds: float = 0.0
    limit_policy: str | None = None
    include_secrets: bool = False
    secret_policy: str = "redact-match"  # noqa: S105 - a policy name, not a credential
    extra_secret_keywords: list[str] = field(default_factory=list)
    extra_secret_dirs: list[str] = field(default_factory=list)
    parse_policy: str = "best-effort"
    # Opt-in READS / WRITES / REFERENCES edges (#397).
    reference_edges: bool = False
    framework_edges: bool = False
    # Wall-clock budget for one file's parse, in seconds; 0 = none (#81).
    parse_timeout: float = PARSE_TIMEOUT_S
    # Opt-in SCIP index (#380). Not part of the parse cache identity: no parse
    # result depends on it.
    scip_index: str | None = None
    # Artifact directory; discovery never indexes it, or a second build inside
    # the root would cite its own outputs.
    output_dir: str | None = None


# `<out>/agent/manifest.json` whose "format" starts with this marks a repo2graph index.
INDEX_MARKER_FORMAT = "repo2graph/"


#: `.<out>.staging.<pid>.<hex8>` and `.<out>.backup.<pid>`, from export.dump_all.
_SWAP_DIR_RE = re.compile(r"^\..+\.(?:staging\.\d+\.[0-9a-f]{8}|backup\.\d+)$")


# `Callable[..., Parser]`: language-pack 0.x types the argument as a Literal,
# 1.x as `str`, and no narrower signature type-checks against both.
_get_parser: Callable[..., Parser] | None
try:
    from tree_sitter_language_pack import get_parser as _get_parser
except ImportError:  # pragma: no cover
    _get_parser = None


@lru_cache(maxsize=1)
def grammar_fingerprint() -> str:
    """Identity of the installed grammars, for the incremental parse cache key.

    A grammar upgrade changes what a parse yields without touching
    `PARSE_CACHE_FORMAT`, so it must invalidate the cache on its own. An
    unknown version reads as "unknown" rather than raising.
    """
    from importlib.metadata import version as _dist_version

    parts: list[str] = []
    for dist in ("tree-sitter", "tree-sitter-language-pack"):
        try:
            parts.append(f"{dist}={_dist_version(dist)}")
        except Exception:  # noqa: BLE001 - any lookup failure is "unknown"; see docstring
            parts.append(f"{dist}=unknown")
    return " ".join(parts)


@lru_cache(maxsize=1)
def lang_config_fingerprint() -> str:
    """Digest of `LANG_CFG`: editing it invalidates cached parses like a grammar upgrade."""
    import hashlib

    def _norm(o: object) -> str | list[str]:
        if isinstance(o, (set, frozenset)):
            return sorted(o, key=repr)
        return repr(o)

    blob = json.dumps(LANG_CFG, sort_keys=True, default=_norm)
    return hashlib.sha256(blob.encode("utf8")).hexdigest()[:16]


def parse_cache_identity(config: BuildConfig | None) -> dict[str, str]:
    """Everything besides a file's bytes that decides what its cached parse holds.

    Compared field by field on load, so a mismatch can say which one changed.
    """
    config = config or BuildConfig()
    return {
        "grammars": grammar_fingerprint(),
        "lang_config": lang_config_fingerprint(),
        "max_file_bytes": str(config.max_file_bytes),
        "chunk_large_files": str(bool(config.chunk_large_files)),
        "secret_policy": str(config.secret_policy),
        # Only when on, so a default build's cache identity is what it was.
        **({"reference_edges": "True"} if config.reference_edges else {}),
        **({"framework_edges": "True"} if config.framework_edges else {}),
    }


@cache
def parser_for(lang: str) -> Parser | None:
    """The parser for `lang`, or None if one cannot be obtained for any reason.

    The except is deliberately broad: language-pack 1.x raises its own
    download/load errors from a private base class, and every failure means
    the same thing here. `parse_source` reports it as `grammar_unavailable`.
    """
    if _get_parser is None:
        return None
    try:
        return _get_parser(lang)
    except Exception:  # noqa: BLE001 - any failure means "no parser"; see docstring
        return None


@dataclass
class Symbol:
    name: str
    qualname: str
    kind: str
    start_line: int
    end_line: int
    parent: str | None = None
    signature: str = ""
    docstring: str = ""
    calls: list[str] = field(default_factory=list)
    bases: list[str] = field(default_factory=list)
    call_details: list[dict[str, Any]] = field(default_factory=list)
    base_details: list[dict[str, Any]] = field(default_factory=list)
    # Unique-in-file id key; "" means "same as qualname" (every first
    # definition). See `symbol_key`.
    key: str = ""
    # The enclosing symbol's `key` when that differs from `parent`; "" means
    # "same as parent".
    parent_key: str = ""
    # `--reference-edges` only (#397): unresolved names read, written or typed.
    refs: list[dict[str, Any]] = field(default_factory=list)
    # `--framework-edges` only: unresolved routes, injections, ORM relations.
    # Both are empty otherwise and omitted from the parse cache.
    frameworks: list[dict[str, Any]] = field(default_factory=list)
    # Receiver typing (bindings.py): the class a function's return annotation
    # names, and a class's attributes as `{name: hint}`.
    returns: str = ""
    attr_types: dict[str, str] = field(default_factory=dict)
    # The line holding the name, where it is below `start_line` (annotations,
    # modifiers or a return type on lines of their own); 0 otherwise.
    name_line: int = 0
    # A Java, C# or C++ constructor: `new X()` is a call of `X`, never of it.
    ctor: bool = False
    # JS: the other names of one function, `res.set = res.header = function`.
    aliases: list[str] = field(default_factory=list)


def symbol_key(sym: Symbol) -> str:
    """The part of a symbol's node id after `sym:<path>::`.

    Equal to `qualname` for every first definition of a name in a file; a later
    definition with the same qualname (Java/C#/Kotlin/Swift/C++ overloads, a
    Python conditional redefinition) carries `@L<line>` so it gets a node and
    a chunk of its own instead of silently collapsing into the first one.
    """
    return sym.key or sym.qualname


def symbol_parent_key(sym: Symbol) -> str | None:
    """The `symbol_key` of the enclosing symbol, or None for a file-level one."""
    return sym.parent_key or sym.parent


def disambiguate_key(qualname: str, line: int, used: set[str]) -> str:
    """Empty string if `qualname` is still free in `used`, else a stable `@L<line>` key.

    Deterministic: depends only on source order and line numbers. Two same-named
    definitions on one line (minified code) fall back to `@L<line>~<n>`.
    """
    if qualname not in used:
        used.add(qualname)
        return ""
    key = f"{qualname}@L{line}"
    n = 2
    while key in used:
        key = f"{qualname}@L{line}~{n}"
        n += 1
    used.add(key)
    return key


@dataclass
class ParsedFile:
    lang: str
    symbols: list[Symbol]
    imports: list[str]
    parse_errors: int = 0
    used_cpp: bool = False
    is_chunked: bool = False
    # No grammar could be loaded, so the file was never parsed. Distinguishes
    # that from "parsed, declares nothing" for the build's stats.
    grammar_unavailable: bool = False
    import_details: list[ImportDetail] = field(default_factory=list)
    # 1-based line per entry of `imports`, index-aligned with it. Matching
    # `imports` to `import_details` by text is unsafe (truncation, cleaning).
    import_lines: list[int] = field(default_factory=list)
    # "timeout" or "crash" when the parse worker gave up on this file (#81).
    parse_skipped: str = ""
    # Redaction found a secret in the file: its chunks are scrubbed of it too.
    has_secrets: bool = False


def _js_member_assignment(src: bytes, node: Node) -> tuple[str, str] | None:
    """`(object, property)` of `obj.prop = <function>`; `Foo.prototype.bar` gives `Foo`."""
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    if left is None or left.type != "member_expression" or right is None:
        return None
    if _unwrap_function(right) is None:
        return None
    obj, prop = left.child_by_field_name("object"), left.child_by_field_name("property")
    if obj is None or prop is None or prop.type != "property_identifier":
        return None
    o = _text(src, obj).strip().removesuffix(".prototype")
    # shortcut: plain dotted receivers only (no `this.x =`, no `a[0].b =`).
    if not re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", o) or o.split(".")[0] == "this":
        return None
    return o, _text(src, prop).strip()


def _js_chain_names(src: bytes, node: Node) -> list[str]:
    """`set` for the `res.header = function` of `res.set = res.header = function`."""
    names = []
    while (up := node.parent) is not None and up.type == "assignment_expression":
        left = up.child_by_field_name("left")
        if left is not None and left.type == "member_expression":
            if prop := left.child_by_field_name("property"):
                names.append(clean_identifier(_text(src, prop).strip()))
        node = up
    return names


_C_NAMES = frozenset(
    {
        "identifier",
        "field_identifier",
        "type_identifier",
        "qualified_identifier",
        "operator_name",
        "operator_cast",
        "destructor_name",
        "template_function",
    }
)


def _c_declared(node: Node) -> Node | None:
    """The name node under a C-family `declarator` chain."""
    decl = node.child_by_field_name("declarator")
    while decl is not None and decl.type not in _C_NAMES:
        # `T& f()` and `(f)` hold their inner declarator in no field.
        decl = decl.child_by_field_name("declarator") or next(
            (
                c
                for c in decl.named_children
                if c.type in _C_NAMES or c.type.endswith("_declarator")
            ),
            None,
        )
    return decl


def _c_split_name(src: bytes, n: Node) -> tuple[list[str], str]:
    """`N::C<T>::f` -> (["N", "C"], "f")."""
    scope: list[str] = []
    while n.type == "qualified_identifier" and (inner := n.child_by_field_name("name")):
        if (outer := n.child_by_field_name("scope")) is not None:
            scope.append(_text(src, outer).split("<")[0].strip())
        n = inner
    if n.type == "operator_cast" and (t := n.child_by_field_name("type")) is not None:
        return scope, f"operator {_text(src, t)}"
    if n.type == "template_function":
        n = n.child_by_field_name("name") or n
    return scope, _text(src, n).strip()


def _csharp_member_name(src: bytes, node: Node) -> str | None:
    """The name of a member that has no plain `name`; None for every other node."""
    if node.type == "indexer_declaration":
        return "this[]"
    if node.type == "destructor_declaration" and (n := node.child_by_field_name("name")):
        return "~" + _text(src, n)
    if node.type == "operator_declaration" and (n := node.child_by_field_name("operator")):
        return "operator" + _text(src, n)
    if node.type == "conversion_operator_declaration":
        t = node.child_by_field_name("type")
        return f"operator {_text(src, t)}" if t is not None else None
    return None


#: Members whose name is their kind, not a `name` field.
_FIXED_NAMES = {
    ("swift", "init_declaration"): "init",
    ("swift", "deinit_declaration"): "deinit",
    ("swift", "subscript_declaration"): "subscript",
    ("kotlin", "secondary_constructor"): "constructor",
    ("kotlin", "getter"): "get",
    ("kotlin", "setter"): "set",
}


def _declared_name(src: bytes, node: Node, n: Node, lang: str) -> str:
    """The text of `node`'s `name` field `n`, as its members qualify it."""
    if n.type == "nested_namespace_specifier":  # C++ `a::b`
        return ".".join(_text(src, c) for c in n.named_children)
    if lang == "swift" and node.type == "class_declaration":
        return _text(src, n).split("<")[0].strip()  # `extension Array<Int>` is `Array`
    return _text(src, n).strip()


_ANONYMOUS_VALUES = ("arrow_function", "function_expression", "generator_function", "class")


def _is_default_export(node: Node) -> bool:
    """Whether `node` is the function or class of `export default <value>`, `memo()` included."""
    up = node.parent
    for _ in range(6):
        if up is None:
            break
        if up.type == "export_statement":
            value = up.child_by_field_name("value")
            return value is not None and (value == node or _unwrap_function(value, True) == node)
        up = up.parent
    return False


def _py_overload(node: Node, src: bytes) -> bool:
    return node.type == "decorated_definition" and any(
        c.type == "decorator"
        and _text(src, c).lstrip("@ ").split("(")[0].strip().rpartition(".")[2] == "overload"
        for c in node.children
    )


def _definition_of(node: Node) -> Node:
    """The definition under `@dec`, `export` and `declare` wrappers."""
    for _ in range(3):
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition") or node
        elif node.type in ("export_statement", "ambient_declaration"):
            node = node.child_by_field_name("declaration") or (
                node.named_children[0] if node.named_children else node
            )
        else:
            break
    return node


#: parent node id -> name -> (first definition's start byte, kinds: "overload" or node type).
_Siblings = dict[int, dict[str, tuple[int, set[str]]]]


def _sibling_index(src: bytes, parent: Node) -> dict[str, tuple[int, set[str]]]:
    index: dict[str, tuple[int, set[str]]] = {}
    for sibling in parent.named_children:
        other = _definition_of(sibling)
        if (n := other.child_by_field_name("name")) is None:
            continue
        kind = "overload" if _py_overload(sibling, src) else other.type
        index.setdefault(_text(src, n), (sibling.start_byte, set()))[1].add(kind)
    return index


def _is_redundant_stub(src: bytes, node: Node, cache: _Siblings) -> bool:
    """An `@overload` stub or TS signature that a sibling implements, or repeats.

    One symbol per name: the implementation, else the first stub.
    """
    if node.type == "decorated_definition":
        if not _py_overload(node, src):
            return False
    elif node.type not in ("function_signature", "method_signature"):
        return False
    stub = _definition_of(node)
    name = stub.child_by_field_name("name")
    top = node
    while top.parent is not None and top.parent.type in ("export_statement", "ambient_declaration"):
        top = top.parent
    if name is None or top.parent is None:
        return False
    # One index per parent: rescanning the siblings for every stub is quadratic.
    index = cache.get(top.parent.id)
    if index is None:
        index = cache[top.parent.id] = _sibling_index(src, top.parent)
    first, kinds = index.get(_text(src, name), (top.start_byte, set()))
    # An earlier definition of the name, or an implementation anywhere.
    return first < top.start_byte or any(
        k != "overload" and (k != stub.type or k == "function_definition") for k in kinds
    )


_RUBY_ATTRS = ("attr_accessor", "attr_reader", "attr_writer", "attr")


def _ruby_literal(src: bytes, node: Node | None) -> str:
    """`:name` or `"name"` -> `name`; "" for anything computed."""
    if node is None or node.type not in ("simple_symbol", "string", "identifier"):
        return ""
    name = _text(src, node).strip("\"'").removeprefix(":")
    return name if re.fullmatch(r"\w+[?!=]?", name) else ""


def _ruby_bare_method(src: bytes, call: Node) -> str:
    """The method name of a receiverless call, else ""."""
    method = call.child_by_field_name("method")
    if method is None or call.child_by_field_name("receiver") is not None:
        return ""
    return _text(src, method)


def _ruby_dsl(src: bytes, node: Node) -> tuple[str | None, str | None, str]:
    """(kind, name, aliased method) of a definition Ruby makes without `def`."""
    if node.type == "simple_symbol":
        args = node.parent
        call = args.parent if args is not None and args.type == "argument_list" else None
        method = _ruby_bare_method(src, call) if call is not None else ""
        name = _ruby_literal(src, node)
        if method in _RUBY_ATTRS and name:
            return "property", name + ("=" if method == "attr_writer" else ""), ""
    elif node.type == "call":
        method = _ruby_bare_method(src, node)
        args = node.child_by_field_name("arguments")
        if method in ("define_method", "alias_method") and args is not None and args.named_children:
            values = args.named_children
            target = ""
            if method == "alias_method" and len(values) > 1:  # `alias_method(*pair)` has one
                target = _ruby_literal(src, values[1])
            return "method", _ruby_literal(src, values[0]) or None, target
    elif node.type == "alias":
        name = _ruby_literal(src, node.child_by_field_name("name"))
        return "method", name or None, _ruby_literal(src, node.child_by_field_name("alias"))
    elif node.type == "assignment":
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if (
            left is not None
            and left.type == "constant"
            and right is not None
            and right.type == "call"
            and right.child_by_field_name("block") is not None
            and (recv := right.child_by_field_name("receiver")) is not None
            and _text(src, recv) in ("Struct", "Class", "Module")
            and (method_node := right.child_by_field_name("method")) is not None
            and _text(src, method_node) == "new"
        ):
            return ("module" if _text(src, recv) == "Module" else "class"), _text(src, left), ""
    return None, None, ""


#: Parents under which a bare Ruby identifier is a whole statement.
_RUBY_STATEMENTS = frozenset(
    {"body_statement", "block_body", "then", "else", "do", "begin", "ensure"}
)
_RUBY_MODIFIERS = ("if_modifier", "unless_modifier", "while_modifier", "until_modifier")


def _note_ruby_statements(node: Node, statements: set[int]) -> None:
    """Add the ids of `node`'s children that are a whole statement. Asking each child for
    `node.parent` walks down from the root, quadratic in the depth of the tree."""
    if node.type in _RUBY_STATEMENTS:
        statements.update(c.id for c in node.children)
    elif node.type in (*_RUBY_MODIFIERS, "method", "singleton_method"):
        if (body := node.child_by_field_name("body")) is not None:
            statements.add(body.id)


def _ruby_locals(src: bytes, node: Node) -> set[str]:
    """Every name the method around `node` binds: parameters, assignments, patterns."""
    top = node
    while top.parent is not None and top.type not in (
        "method",
        "singleton_method",
        "class",
        "module",
    ):
        top = top.parent
    # A regex's named captures bind locals too.
    names = set(re.findall(r"\(\?<([a-z_]\w*)>", _text(src, top)))
    stack = [(top, False)]
    while stack:
        cur, binding = stack.pop()
        if binding and cur.type in ("identifier", "hash_key_symbol"):
            names.add(_text(src, cur).rstrip(":"))
        for i, c in enumerate(cur.children):
            if c.type in ("block_parameters", "lambda_parameters"):
                continue  # bound in their block only: `_ruby_block_params`
            field_name = cur.field_name_for_child(i)
            binds = (
                binding
                or c.type.endswith(("_parameters", "_pattern"))
                or c.type in ("exception_variable", "left_assignment_list")
                or (field_name == "left" and cur.type in ("assignment", "operator_assignment"))
                or (field_name == "pattern" and cur.type != "call")
            )
            # `a.b = 1` and `a[i] = 1` read `a`; they bind nothing.
            stack.append((c, binds and c.type not in ("call", "element_reference")))
    return names


def _ruby_block_params(src: bytes, node: Node) -> set[str]:
    """The parameters of the blocks and lambdas around `node`."""
    names: set[str] = set()
    up: Node | None = node
    while up is not None and up.type not in ("method", "singleton_method", "class", "module"):
        if up.type in ("block", "do_block", "lambda"):
            params = up.child_by_field_name("parameters")
            stack = [params] if params is not None else []
            while stack:
                cur = stack.pop()
                if cur.type == "identifier":
                    names.add(_text(src, cur))
                stack += cur.named_children
        up = up.parent
    return names


def _add_ruby_bare_calls(
    src: bytes, symbols: list[Symbol], pending: list[tuple[Symbol, Node | None, str, int]]
) -> None:
    """`helper` with no parens or arguments is a call, when the same class defines it."""
    defined = {
        (s.parent, s.name, s.signature.startswith("def self."))
        for s in symbols
        if s.kind == "method"
    }
    local: dict[int, set[str]] = {}
    for owner, node, name, line in pending:
        if (owner.parent, name, owner.signature.startswith("def self.")) not in defined:
            continue
        if node is not None:
            key = id(owner)
            if key not in local:
                local[key] = _ruby_locals(src, node)
            if name in local[key] or name in _ruby_block_params(src, node):
                continue
        owner.calls.append(name)
        owner.call_details.append(
            {"name": name, "kind": "static", "line": line} | _receiver_fields("", False)
        )


def _lua_name(src: bytes, node: Node) -> str | None:
    """A Lua assignment's or field's name: "" when it has none, None to use the generic rules."""
    if node.type == "assignment_statement":
        # shortcut: single assignment only; `a, b = f, g` is skipped.
        lhs = node.named_children[0].named_children if node.named_child_count == 2 else []
        if len(lhs) != 1 or lhs[0].type not in ("identifier", "dot_index_expression"):
            return ""
        return _text(src, lhs[0]).strip()
    if node.type == "field" and node.children[0].type == "[":
        return ""  # `[k] = v`: the key is computed
    return None


def _name_of(src: bytes, node: Node, lang: str) -> str | None:
    if lang == "lua" and (lua := _lua_name(src, node)) is not None:
        return lua or None
    if lang == "csharp" and (member := _csharp_member_name(src, node)):
        return member
    if node.type in _ANONYMOUS_VALUES and _is_default_export(node):
        n = node.child_by_field_name("name")
        return _text(src, n) if n is not None else "default"
    if node.type == "assignment_expression":
        target = _js_member_assignment(src, node)
        return target[1] if target else None
    if (fixed := _FIXED_NAMES.get((lang, node.type))) is not None:
        # Swift `subscript`'s `name` field holds its return type.
        return fixed
    if node.type == "pair":
        key = node.child_by_field_name("key")
        return _text(src, key) if key is not None and key.type == "property_identifier" else None
    # `const A = class Named {}` is used as `A`.
    if (
        node.type == "class"
        and node.parent is not None
        and node.parent.type == "variable_declarator"
    ):
        node = node.parent
    n = node.child_by_field_name("name")
    if n is not None:
        return _declared_name(src, node, n, lang)
    if node.type == "given_definition":
        return None  # anonymous: the fallback below would name it after its value
    if lang == "kotlin" and node.type == "function_declaration":
        # No `name` field; the generic fallback below misses `simple_identifier`.
        for c in node.children:
            if c.type == "simple_identifier":
                return _text(src, c).strip()
        return None
    if lang == "rust" and node.type == "impl_item":
        t = node.child_by_field_name("type")
        # `impl<T> W<T>` is `W`.
        return _text(src, _generic_callee(t)) if t is not None else None
    # C-family: dig through declarators for the identifier
    if node.child_by_field_name("declarator") is not None:
        decl = _c_declared(node)
        return _c_split_name(src, decl)[1] if decl is not None else None
    # `typedef struct { ... } Pt;`: the typedef names the anonymous type.
    if node.type in _C_SPECIFIERS and (up := node.parent) and up.type == "type_definition":
        alias = up.child_by_field_name("declarator")
        if alias is not None and alias.type == "type_identifier":
            return _text(src, alias)
    for c in node.children:
        if c.type in ("identifier", "type_identifier", "constant", "property_identifier"):
            return _text(src, c)
    return None


def _generic_callee(fn: Node) -> Node:
    """The callee under explicit type arguments: Rust `util::ident::<i32>`, Go
    `util.Generic[int]`."""
    if fn.type in ("generic_function", "generic_type"):
        return fn.child_by_field_name("function") or fn.child_by_field_name("type") or fn
    return fn


def _callee_name(src: bytes, node: Node) -> str | None:
    # "method": Ruby's `call`, whose first named child is the receiver.
    # "macro": Rust `macro_invocation`.
    fn = (
        node.child_by_field_name("function")
        or node.child_by_field_name("name")
        or node.child_by_field_name("method")
        or node.child_by_field_name("constructor")
        or node.child_by_field_name("macro")
        or node.child_by_field_name("type")
    )
    if fn is None:
        if node.named_child_count:
            fn = node.named_children[0]
        else:
            return None
    if node.type == "instance_expression" and fn.type == "template_body":
        return None  # Scala `new { ... }` names no type
    if fn.type in ("anonymous_class", "declaration_list", "class_body"):
        return None  # PHP `new class(..) {..}` names no class
    if fn.type == "subscript":  # Python `Box[int]()` calls `Box`; `table[key]()` names nothing
        value, index = fn.child_by_field_name("value"), fn.child_by_field_name("subscript")
        if value is not None and index is not None and index.type not in ("string", "integer"):
            if _text(src, value).rpartition(".")[2][:1].isupper():
                fn = value
    if node.type == "type_conversion_expression" and fn.type != "generic_type":
        return None  # Go `[]byte(x)`: a conversion; `util.Box[int](x)` is a call
    if node.type == "new_expression" and fn.type in ("primitive_type", "sized_type_specifier"):
        return None  # C++ `new int[n]` constructs no class
    fn = _generic_callee(fn)
    txt = _text(src, fn).strip()
    if not txt:
        return None
    # Strip wrapping parens for function-pointer / expression invocations e.g. (*fn)(arg) or (cb)(arg)
    while txt.startswith("(") and txt.endswith(")") and len(txt) >= 2:
        txt = txt[1:-1].strip()
    # Take the rightmost member segment *before* stripping "(" / "<": in
    # `obj.get_user().save` splitting on "(" first would lose `.save`.
    # "\\" is PHP's namespace separator (#344).
    for sep in ("::", ".", "->", "\\"):
        if sep in txt:
            txt = txt.split(sep)[-1]
    txt = txt.split("(")[0].split("<")[0]
    # Strip only leading pointer/deref and trailing macro !
    txt = txt.strip().lstrip("*& \t\n").removesuffix("!").strip()
    # What is left of `x[k]()`, `func(){..}()` or `f("a.b")()` is source text, not a name.
    # Kotlin backticked names hold spaces; `[]` is an operator method.
    if txt[:1] != "`" and txt not in _BRACKET_NAMES and _NOT_A_NAME.search(txt):
        return None
    return txt or None


_BRACKET_NAMES = frozenset({"[]", "[]=", "operator[]"})
_NOT_A_NAME = re.compile(r"""[\s"'()\[\]{}]""")


# Receivers that name the calling object itself. A call on one of these can be
# resolved against the enclosing class; a call on anything else has a receiver
# whose type the parser does not know.
_SELF_RECEIVERS = frozenset(
    {"self", "cls", "this", "super", "super()", "$this", "Self", "static", "@"}
)

# `base` / `parent` are keywords only in C# (`base.F()`) and PHP (static
# `parent::f()`); elsewhere they are ordinary identifiers of unknown type.
_LANG_SELF_RECEIVERS: dict[str, frozenset[str]] = {"csharp": frozenset({"base"})}
_LANG_STATIC_SELF_RECEIVERS: dict[str, frozenset[str]] = {"php": frozenset({"parent"})}


# Receivers that name the base implementation, not the calling object.
# graph.build consults this only for calls already classified "self".
SUPER_RECEIVERS = frozenset({"super", "super()", "base", "parent"})


def _split_receiver_text(txt: str) -> tuple[str, bool]:
    """Split callee text like `a.b.get` into (`a.b`, static_scope).

    `static_scope` is True when the last separator is `::` (`Config::get`,
    `std::find`, Ruby `Foo::bar`): the head names a type or namespace, never a
    value of unknown type. Returns ("", False) for a bare name.
    """
    cut, sep = -1, ""
    for s in (".", "->", "::"):
        i = txt.rfind(s)
        if i > cut:
            cut, sep = i, s
    if cut <= 0:
        return "", False
    return txt[:cut].strip().rstrip("?").strip(), sep == "::"


def _receiver_of(src: bytes, node: Node) -> tuple[str, bool]:
    """(receiver head text, static_scope) of a call node; ("", False) if bare."""
    recv = (
        node.child_by_field_name("object")
        or node.child_by_field_name("receiver")
        # PHP `scoped_call_expression`: `parent::f()`, `Foo::bar()`
        or node.child_by_field_name("scope")
    )
    if recv is None and node.child_by_field_name("function") is None and node.named_child_count:
        # Kotlin/Swift: `call_expression` has no `function` field; a member
        # call's first child is a `navigation_expression` whose first child is
        # the target (`list` in `list.add(1)`).
        first = node.named_children[0]
        if first.type == "navigation_expression" and first.named_child_count:
            recv = first.child_by_field_name("target") or first.named_children[0]
    if recv is not None:
        head = _text(src, recv).strip().rstrip("?").strip()
        # Ruby's `call` keeps `::` / `.` as a bare token between the receiver
        # and the method field.
        meth = node.child_by_field_name("method") or node.child_by_field_name("name")
        gap = src[recv.end_byte : meth.start_byte] if meth is not None else b""
        return head, b"::" in gap
    fn = node.child_by_field_name("function")
    if fn is None and node.type == "type_conversion_expression":
        fn = node.child_by_field_name("type")
    if fn is None:
        return "", False
    text = _text(src, _generic_callee(fn)).strip()
    # C# `a?.M()`, `a?.B()?.M()`: the receiver sits outside the call, up the chain.
    at, up = node, node.parent
    while text.startswith(".") and up is not None:
        if up.type == "conditional_access_expression" and up.named_child_count:
            held = up.child_by_field_name("condition") or up.named_children[0]
            if not held.start_byte <= at.start_byte < held.end_byte:
                text = _text(src, held).strip() + text
        at, up = up, up.parent
    return _split_receiver_text(text)


def _classify_receiver(
    head: str,
    self_names: frozenset[str] = frozenset(),
    lang: str = "",
    static: bool = False,
) -> str:
    """Classify what a call is made on: "none", "self" or "other".

    "none" is a bare call (`helper()`), "self" is a call on the calling object
    (`self.x()`, `this.x()`, `super().x()`), and "other" is a call on anything
    else (`d.get()`, `os.environ.get()`, `self.cache.get()`).
    """
    if not head:
        return "none"
    if lang == "rust" and head.split("::")[0] == "super":
        return "other"  # `super::fm()`: the parent module, not a base class
    if head in _SELF_RECEIVERS or head in self_names or head.startswith("super("):
        return "self"
    if head in _LANG_SELF_RECEIVERS.get(lang, ()):
        return "self"
    if static and head in _LANG_STATIC_SELF_RECEIVERS.get(lang, ()):
        return "self"
    return "other"


def _receiver_fields(
    head: str, static: bool, self_names: frozenset[str] = frozenset(), lang: str = ""
) -> dict[str, Any]:
    """The receiver keys of one `call_details` entry.

    "receiver" is always present (none/self/other). "receiver_head" is the
    receiver's source text when there is one, so `graph.build` can tell an
    imported module (`store.get()`) or a type (`Util.remove()`) from a value of
    unknown type (`d.get()`); "receiver_static" marks a `::`-scoped call.
    """
    out: dict[str, Any] = {"receiver": _classify_receiver(head, self_names, lang, static)}
    if head:
        out["receiver_head"] = head[:200]
    if static:
        out["receiver_static"] = True
    return out


def _go_receiver_name(src: bytes, node: Node) -> str | None:
    """The receiver identifier of a Go `func (c *T) M()` -- Go's `self`."""
    params = node.child_by_field_name("receiver")
    if params is None:
        return None
    for p in params.named_children:
        name = p.child_by_field_name("name")
        if name is not None:
            return _text(src, name).strip() or None
    return None


def _clean_type_name(txt: str) -> str | None:
    """`*List[T]` / `Map<K, V>?` / `(T)` -> `List` / `Map` / `T`."""
    txt = txt.strip().lstrip("*&(").rstrip(")?").strip()
    txt = txt.split("[")[0].split("<")[0].strip().lstrip("*").strip()
    return txt or None


def _go_receiver_type(src: bytes, node: Node) -> str | None:
    """The receiver type of a Go `func (c *T[K]) M()`, pointer/generics stripped."""
    params = node.child_by_field_name("receiver")
    if params is None:
        return None
    for p in params.named_children:
        t = p.child_by_field_name("type")
        if t is not None:
            return _clean_type_name(_text(src, t))
    return None


def _kotlin_receiver_type(src: bytes, node: Node) -> str | None:
    """The receiver type of a Kotlin extension `fun Foo<T>.bar()`, or None."""
    for c in node.children:
        if c.type == "receiver_type":
            return _clean_type_name(_text(src, c))
    return None


def _decorator_receiver(src: bytes, node: Node) -> dict[str, Any]:
    """Receiver keys for a decorator/annotation entry: `@router.get("/x")` is `get` on `router`."""
    txt = _text(src, node).strip().lstrip("@").split("(")[0].strip()
    return _receiver_fields(*_split_receiver_text(txt))


_ATTR_OR_COMMENT_TYPES = (
    "comment",
    "line_comment",
    "block_comment",
    "doc_comment",
    "attribute_item",
    "attribute",
    "decorator",
    "annotation",
)
_COMMENT_TYPES = ("comment", "line_comment", "block_comment", "doc_comment")


# Terraform's address prefix per block type; `resource` has none.
_HCL_PREFIX = {"variable": "var", "module": "module", "output": "output", "provider": "provider"}
# Heads of references that name no block: `count.index`, `each.value`, ...
_HCL_NOT_BLOCKS = frozenset({"count", "each", "path", "self", "terraform"})


def _hcl_words(src: bytes, block: Node) -> list[str]:
    """A block's type and labels: `resource "aws_s3_bucket" "logs"` -> 3 words."""
    words = []
    for c in block.children:
        if c.type == "identifier":
            words.append(_text(src, c))
        elif c.type == "string_lit":
            words.append(_text(src, c).strip('"'))
        elif c.type != "comment":
            # the `{`, or the ERROR node that holds it when a quoted key follows: the
            # strings after it are the body's keys and values, never labels
            break
    return words


def _hcl_symbol(src: bytes, node: Node) -> tuple[str | None, str | None]:
    """(kind, Terraform address) of a top-level block or local; else (None, None).

    Only top-level blocks are symbols: a nested `lifecycle {}` or `ingress {}`
    belongs to its resource. Every attribute of a top-level `locals` block is
    its own symbol, `local.<name>`, since that is how it is referenced.
    """
    body = node.parent
    if node.type == "attribute":
        block = body.parent if body is not None else None
        if (
            block is None
            or block.type != "block"
            or _hcl_words(src, block) != ["locals"]
            or block.parent is None
            or block.parent.parent is None
            or block.parent.parent.type != "config_file"
        ):
            return None, None
        ident = next((c for c in node.children if c.type == "identifier"), None)
        return ("local", f"local.{_text(src, ident)}") if ident is not None else (None, None)
    if body is None or body.parent is None or body.parent.type != "config_file":
        return None, None
    words = _hcl_words(src, node)
    if not words:
        return None, None
    btype, labels = words[0], words[1:]
    if btype == "resource" and len(labels) >= 2:
        return "resource", f"{labels[0]}.{labels[1]}"
    if btype == "data" and len(labels) >= 2:
        return "data", f"data.{labels[0]}.{labels[1]}"
    if btype in _HCL_PREFIX and labels:
        return btype, f"{_HCL_PREFIX[btype]}.{labels[0]}"
    if labels:
        return "block", ".".join(words)
    return None, None


def _hcl_reference(src: bytes, node: Node) -> str | None:
    """The address a `variable_expr` refers to: `aws_s3_bucket.logs.arn` -> `aws_s3_bucket.logs`."""
    head = _text(src, node)
    if head in _HCL_NOT_BLOCKS:
        return None
    attrs: list[str] = []
    sib = node.next_named_sibling
    while sib is not None and sib.type == "get_attr" and len(attrs) < 2:
        attrs.append(_text(src, sib).lstrip(".").strip())
        sib = sib.next_named_sibling
    need = 2 if head == "data" else 1
    return ".".join([head, *attrs[:need]]) if len(attrs) >= need else None


_LONG_WORD_RE = re.compile(r"\w{16,}")


def _clip(text: str, limit: int, redact: bool) -> str:
    """`text` cut to `limit`, redacted first: a cut can drop the quote that marks a secret."""
    return (redact_content(text)[0] if redact else text)[:limit]


def _safe_name(name: str, redact: bool) -> str:
    """`name`, redacted when it is itself shaped like a token (`ghp_...`)."""
    # Plain words only: a qualified `token::parser` would read as `key: value`.
    return redact_content(name)[0] if redact and _LONG_WORD_RE.fullmatch(name) else name


#: What gives a statement a context to judge a value in: a quote, `=`, a comment, a line.
_IMPORT_CONTEXT_RE = re.compile(r"""["'`=\n#]|//|/\*""")


def _safe_import(raw: str, lang: str) -> str:
    """An import or export statement without secrets."""
    if lang == "bash" or _IMPORT_CONTEXT_RE.search(raw):
        raw = redact_content(raw)[0]
        if lang == "bash" or '"' in raw or "'" in raw:
            return raw
    # Without quotes, judge word by word: Rust's `use token::parser` and C#'s
    # `using Token = A.B` would read as `key: value`.
    return _LONG_WORD_RE.sub(lambda m: redact_content(m.group())[0], raw)


# A string literal, or one cut off by a length cap (no closing quote).
# The closer takes a lone last `\` too: failing there, every quote after it was rescanned.
_LITERAL_RE = re.compile(r"""(["'`])(?:\\.|(?!\1)[^\\])*(\1|\\?$)""")


# Rust: `'a` with no closing quote is a lifetime, not the start of a literal.
_RUST_LITERAL_RE = re.compile(r"""(["`]|'(?![A-Za-z_]\w*(?![\w'])))(?:\\.|(?!\1)[^\\])*(\1|\\?$)""")


#: Below this a "secret" is a word that code repeats.
_MIN_SCRUBBED = 8


_NAME_RE = re.compile(r"[A-Za-z_]\w*")


def _used_as_code(text: str, value: str) -> bool:
    """The file also declares, reads as a member or calls `value`: it is one of its names."""
    if not _NAME_RE.fullmatch(value):
        return False
    declared = (
        r"(?:\b(?:def|class|function|func|fn|sub|interface|struct|type|enum|trait|module)[ \t]+|\.)"
    )
    quote = "[\\w'\"`]"
    return (
        re.search(rf"{declared}{value}(?!{quote})|(?<![\w'\"`.]){value}(?=[ \t]*\()", text)
        is not None
    )


def _found_secrets(source: bytes, lang: str) -> tuple[list[str], list[str]]:
    """What redacting the whole file takes out of it: `(secrets, named)`, the second being
    those the file also writes as a name, which stay where they stand as one."""
    text = source.decode("utf-8", errors="replace")
    spans = scan_content_secrets(text, "x.tf" if lang == "hcl" else "")
    found = {text[a:b].strip().strip("\"'`") for _type, a, b in spans}
    # longest first: a secret inside another must not leave the rest behind
    ordered = sorted((v for v in found if len(v) >= _MIN_SCRUBBED), key=len, reverse=True)
    named = [v for v in ordered if _used_as_code(text, v)]
    return [v for v in ordered if v not in named], named


#: Where text is data, not code: a string literal or a comment (an unclosed one to its end).
_TEXTUAL_RE = re.compile(
    r'''"""(?s:.*?)(?:"""|\Z)|'{3}(?s:.*?)(?:'{3}|\Z)|"(?:\\.|[^"\\\n])*+"?|'(?:\\.|[^'\\\n])*+'?'''
    r"""|`(?:\\.|[^`\\])*+`?|(?:#|//)[^\n]*+|/\*(?s:.*?)(?:\*/|\Z)"""
)


def _replace(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret not in text:
            continue
        if _NAME_RE.fullmatch(secret):  # not inside a longer name
            text = re.sub(rf"(?<![A-Za-z0-9_]){secret}(?![A-Za-z0-9_])", "[REDACTED]", text)
        else:
            text = text.replace(secret, "[REDACTED]")
    return text


def _without(value: Any, secrets: list[str], named: list[str]) -> Any:
    """`value` (a string, or lists and dicts of them) with every one of `secrets` removed,
    and `named` removed from the literals and comments in it."""
    if isinstance(value, str):
        value = _replace(value, secrets)
        if any(n in value for n in named):
            value = _TEXTUAL_RE.sub(lambda m: _replace(m[0], named), value)
        return value
    if isinstance(value, list):
        return [_without(v, secrets, named) for v in value]
    if isinstance(value, dict):
        return {k: _without(v, secrets, named) for k, v in value.items()}
    return value


def file_scrubber(text: str, lang: str) -> Callable[[str], str]:
    """For a file the parser found secrets in: removes them from any text cut from it."""
    secrets, named = _found_secrets(text.encode("utf-8", errors="replace"), lang)
    return lambda cut: _without(cut, secrets, named)


def _scrub_parsed(parsed: ParsedFile, source: bytes, redact: bool) -> ParsedFile:
    """A fragment cut from its file has lost the context that marks a secret, so what the
    whole file's redaction found leaves every string that will be written."""
    secrets, named = _found_secrets(source, parsed.lang) if redact else ([], [])
    if not secrets and not named:
        return parsed
    parsed.has_secrets = True
    # an imported path or name is already redacted in its own statement, and names an edge
    imported = {v for d in parsed.import_details for v in (d.module, d.name, d.alias)}
    literals = named  # names in code elsewhere, but not in their strings and comments
    named = named + [v for v in secrets if v in imported]
    secrets = [v for v in secrets if v not in imported]
    for sym in parsed.symbols:
        for name, value in vars(sym).items():
            if name == "docstring":  # all of it is a comment or a literal
                sym.docstring = _without(value, secrets + named, [])
            else:
                setattr(sym, name, _without(value, secrets, named))
    parsed.imports = _without(parsed.imports, secrets, literals)
    for detail in parsed.import_details:
        detail.raw = _without(detail.raw, secrets, literals)
        detail.module = _without(detail.module, secrets, literals)
        detail.name = _without(detail.name, secrets, literals)
        detail.alias = _without(detail.alias, secrets, literals)
    return parsed


def _scrub(value: Any, literal: re.Pattern[str] = _LITERAL_RE) -> Any:
    """A source fragment bound for the graph or parse cache, its literals emptied.

    Cut from its context a literal has lost the key that marks it (`password = "X".encode()`
    leaves only `"X"`), and nothing resolves on a literal's content.
    """
    if isinstance(value, str):
        return redact_content(literal.sub(r"\1\1", value))[0] if value else value
    if isinstance(value, list):
        return [_scrub(v, literal) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, literal) for k, v in value.items()}
    return value


def _scrub_facts(symbols: list[Symbol], redact: bool, lang: str) -> None:
    """Every text field of a symbol that is not already redacted in context."""
    literal = _RUST_LITERAL_RE if lang == "rust" else _LITERAL_RE
    for s in symbols if redact else ():
        s.bases = _scrub(s.bases, literal)
        s.base_details = _scrub(s.base_details, literal)
        s.call_details = _scrub(s.call_details, literal)
        s.frameworks = [  # a route's path is a value, not source: `/o'brien` stays whole
            {
                k: redact_content(v)[0] if k in ("path", "prefix") else _scrub(v, literal)
                for k, v in f.items()
            }
            for f in s.frameworks
        ]
        s.refs = _scrub(s.refs, literal)
        s.returns = _scrub(s.returns, literal)
        s.attr_types = _scrub(s.attr_types, literal)


def _docstring(src: bytes, node: Node, lang: str, redact: bool = False) -> str:
    if lang == "python":
        body = node.child_by_field_name("body")
        if body is not None and body.named_child_count:
            first = body.named_children[0]
            # functions wrap the docstring in an expression_statement, classes do not
            if first.type == "expression_statement" and first.named_child_count:
                first = first.named_children[0]
            if first.type == "string":
                # Strip only the matching outer quote delimiter (handling r/u/b prefixes)
                raw = _text(src, first).strip()
                pfx = 0
                while pfx < len(raw) and raw[pfx] in "rRuUbB":
                    pfx += 1
                body_txt = raw[pfx:]
                for q in ('"""', "'''", '"', "'"):
                    if (
                        body_txt.startswith(q)
                        and body_txt.endswith(q)
                        and len(body_txt) >= 2 * len(q)
                    ):
                        body_txt = body_txt[len(q) : -len(q)]
                        break
                return _clip(body_txt.strip(), 600, redact)
        return ""
    # otherwise: comment lines immediately above the definition, skipping attributes/annotations
    # In HCL `attribute` is `x = y`, not an annotation: walking back over them gave a later
    # local the comment of an earlier one, and was quadratic in a `locals` block.
    skip = _COMMENT_TYPES if lang == "hcl" else _ATTR_OR_COMMENT_TYPES
    out, prev = [], node.prev_sibling
    while prev is not None and prev.type in skip:
        if prev.type in _COMMENT_TYPES:
            out.append(_text(src, prev))
        prev = prev.prev_sibling
    return _clip("\n".join(reversed(out)).strip(), 600, redact)


def _signature(src: bytes, node: Node, redact: bool = False) -> str:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else min(node.end_byte, node.start_byte + 4096)
    return _clip(src[node.start_byte : end].decode("utf8", "replace").strip(), 300, redact)


# ---------- JS/TS export aliases ----------
# `export const getQueryParam = _getQueryParam as (...)` and
# `export { Hono as HonoBase }` bind the public name consumers import.

# `as` and `satisfies` keep the aliased expression as their first named child;
# a parenthesised or non-null expression has only that child.
_ALIAS_WRAPPERS = frozenset(
    {"as_expression", "satisfies_expression", "parenthesized_expression", "non_null_expression"}
)
# A value that is only a *reference* renames something. Anything else -- a
# literal, a call, a template -- is data or a computation, and `export const
# LIMIT = 42` must stay out for the same reason `limit = 42` does.
_ALIAS_REFERENCES = frozenset({"identifier", "member_expression", "nested_identifier"})


def _alias_target(src: bytes, value: Node | None) -> str | None:
    """The name an exported binding's value refers to, or None if it is not a reference."""
    # Bounded rather than recursive: `((x as T)!)` nests, but only a little, and
    # a malformed tree must not spin here.
    for _ in range(8):
        if value is None:
            return None
        if value.type in _ALIAS_REFERENCES:
            return _text(src, value).strip() or None
        if value.type in _ALIAS_WRAPPERS:
            value = value.named_children[0] if value.named_children else None
            continue
        return None
    return None


def _exported_declarator_alias(src: bytes, node: Node) -> str | None:
    """The target of `export const NAME = TARGET`, or None.

    Only a declarator whose own statement carries the `export` keyword counts.
    A file-local `const b = a` renames nothing a consumer can reach, and the
    direct parent chain -- never an ancestor search -- is what keeps the fields
    of an `export class C { foo = bar }` out of this path.
    """
    parent = node.parent
    if parent is None or parent.type not in ("lexical_declaration", "variable_declaration"):
        return None
    grandparent = parent.parent
    if grandparent is None or grandparent.type != "export_statement":
        return None
    return _alias_target(src, node.child_by_field_name("value"))


def _export_specifier_alias(src: bytes, node: Node) -> str | None:
    """The new name bound by `export { TARGET as NAME }`, or None.

    `export { x as y } from './mod'` is excluded: nothing is defined at that
    line, and a barrel file of them would become dozens of one-line nodes
    bidding against real definitions. Resolving a re-export to the file it
    forwards to is a separate feature.
    """
    alias = node.child_by_field_name("alias")
    if alias is None:
        return None
    stmt = node.parent
    for _ in range(3):
        if stmt is None or stmt.type == "export_statement":
            break
        stmt = stmt.parent
    if stmt is not None and stmt.child_by_field_name("source") is not None:
        return None
    return _text(src, alias).strip() or None


# Node types that hold a class's supertypes. Grammars differ: some expose them
# through a field, others only as an unnamed child clause.
_BASE_NODES = {
    "class_heritage",
    "extends_clause",
    "implements_clause",
    "superclass",
    "super_interfaces",
    "type_list",
    "base_list",
    "base_clause",
    "class_interface_clause",
    "delegation_specifier",
    "inheritance_specifier",
    "base_class_clause",
}
# Keywords and access specifiers that sit inside those clauses.
_BASE_WORDS = {
    "extends",
    "implements",
    "with",
    "public",
    "private",
    "protected",
    "internal",
    "virtual",
    "open",
    "abstract",
    "final",
    "sealed",
    "override",
    "case",
    "class",
    "interface",
    "struct",
    "typename",
}


def _split_bases(text: str) -> list[str]:
    """Split a base-class list on top-level commas only.

    A generic's type arguments (`Generic[T, U]`, `Handler<Request, Response>`)
    contain commas that must not split the base list itself, so track bracket
    depth and only split where it is zero.
    """
    opens, closes = "([<", ")]>"
    parts = []
    depth = 0
    start = 0
    for i, ch in enumerate(text):
        if ch in opens:
            depth += 1
        elif ch in closes:
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


# The C++/Kotlin base-clause colon (`class A : public B`) is punctuation and
# must become whitespace; the C++/Rust "::" scope operator inside a qualified
# base name (`NS::Base`, `std::runtime_error`) is part of the name and must
# not. A blanket `.replace(":", " ")` turns "::" into two spaces and leaves
# only the namespace segment as `words[0]` -- the class name after it is lost
# entirely, not merely left unresolved (#341). This matches a lone ":" only.
_SINGLE_COLON_RE = re.compile(r"(?<!:):(?!:)")


def _clean_base(text: str) -> str:
    """'public B', 'extends B', '< B' -> 'B'; 'public NS::Base' -> 'NS::Base'."""
    words = [
        w
        for w in _SINGLE_COLON_RE.sub(" ", text).replace("<", " <").split()
        if w and w not in _BASE_WORDS and w not in ("<", ">", "&", "*", ",")
    ]
    return words[0].split("(")[0].strip(",;") if words else ""


def _base_clauses(node: Node) -> list[Node]:
    """Supertype clauses of a definition, preferring the innermost one.

    TypeScript wraps extends_clause/implements_clause in a class_heritage and
    Java wraps a type_list in super_interfaces; the outer node's text would join
    several names into one string, so descend when a child is a clause too.
    """
    out = []
    for child in node.children:
        if child.type not in _BASE_NODES:
            continue
        inner = [c for c in child.children if c.type in _BASE_NODES]
        out += inner or [child]
    return out


_IMPLEMENTS_CLAUSES = ("implements_clause", "super_interfaces", "class_interface_clause")
_EXTENDS_CLAUSES = ("extends_clause", "superclass", "base_class_clause")


def _clause_subtype(clause: Node) -> str:
    """IMPLEMENTS / EXTENDS / INHERITS for a supertype clause, from it or its parent."""
    types = (clause.type, clause.parent.type if clause.parent is not None else "")
    if any(t in _IMPLEMENTS_CLAUSES for t in types):
        return "IMPLEMENTS"
    if any(t in _EXTENDS_CLAUSES for t in types):
        return "EXTENDS"
    return "INHERITS"


def _objc_bases(src: bytes, node: Node) -> list[dict[str, Any]]:
    """`@interface Cache : NSObject <Store, Codable>` -> EXTENDS + IMPLEMENTS entries."""
    details: list[dict[str, Any]] = []
    sup = node.child_by_field_name("superclass")
    if sup is not None:
        name = _text(src, sup)
        details.append({"name": name, "subtype": "EXTENDS", "raw": name})
    for c in node.children:
        if c.type == "parameterized_arguments":
            for arg in c.named_children:
                name = _text(src, arg).strip()
                details.append({"name": name, "subtype": "IMPLEMENTS", "raw": name})
    return details


def _clause_bases(src: bytes, clause: Node) -> list[dict[str, Any]]:
    """The supertypes in one clause; a Scala `A with B` makes B a MIXES_IN."""
    subtype = _clause_subtype(clause)
    raw = _text(src, clause)
    if " with " in raw:
        first, *mixins = raw.split(" with ")
        parts = [(first, subtype)] + [(p, "MIXES_IN") for p in mixins]
    else:
        parts = [(t, subtype) for t in _split_bases(raw)]
    details = []
    for text, sub in parts:
        clean = _clean_base(text)
        if clean:
            details.append({"name": clean, "subtype": sub, "raw": text})
    return details


def _ruby_mixins(src: bytes, node: Node) -> list[dict[str, Any]]:
    """`include M` / `extend N::O` / `prepend P` written directly in a class or module body."""
    body = node.child_by_field_name("body") if node.type in ("class", "module") else None
    details: list[dict[str, Any]] = []
    for call in body.named_children if body is not None else ():
        method = call.child_by_field_name("method")
        args = call.child_by_field_name("arguments")
        if (
            call.type != "call"
            or call.child_by_field_name("receiver") is not None
            or method is None
            or args is None
            or _text(src, method) not in ("include", "extend", "prepend")
        ):
            continue
        for arg in args.named_children:
            if arg.type in ("constant", "scope_resolution"):
                name = _text(src, arg)
                details.append({"name": name, "subtype": "MIXES_IN", "raw": name})
    return details


def _bases_with_details(
    src: bytes, node: Node, lang: str
) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract supertype names along with their relationship subtype and raw expression."""
    details: list[dict[str, Any]] = []
    if lang == "objc" and node.type == "class_interface":
        details += _objc_bases(src, node)
    for fname in ("superclasses", "bases", "trait"):
        n = node.child_by_field_name(fname)
        if n is not None:
            for t in _split_bases(_text(src, n).strip("(): ")):
                clean = t.strip()
                # Python `metaclass=M` is a class keyword, not a base.
                if clean and not re.match(r"\w+\s*=", clean):
                    details.append({"name": clean, "subtype": "INHERITS", "raw": t})
    for clause in _base_clauses(node):
        details += _clause_bases(src, clause)
    if lang == "ruby":
        details += _ruby_mixins(src, node)
    seen: set[str] = set()
    uniq: list[dict[str, Any]] = []
    for d in details:
        if d["name"] not in seen:
            seen.add(d["name"])
            uniq.append(d)
    uniq = uniq[:8]
    return [d["name"] for d in uniq], uniq


_cpp_available_cache: bool | None = None

# Backslash-newline splices are joined before directives are recognised, so
# "#\<newline>include" is still an include; drop them first. As cpp does it:
# blanks may follow the backslash, and a lone CR ends a line.
_CPP_SPLICE_RE = re.compile(rb"\\[ \t\f\v\0]*(?:\r\n?|\n)")
# `#` or its `%:` digraph, then blanks or /* */ comments, then any directive
# that makes cpp open another file. `#embed` is C23.
_CPP_INCLUDE_RE = re.compile(
    rb"^[ \t]*(?:#|%:)(?:[ \t]|/\*[^*]*\*+(?:[^/*][^*]*\*+)*/)*(?:include|include_next|import|embed)\b[^\n]*",
    re.MULTILINE,
)
# A comment, a BOM, a lone CR or a form feed before `#` gets a directive past the
# pattern above. These are the directives that read a file: on any line that could
# hold one, however it is spelled, the name is changed so cpp does not know it.
_CPP_OPENER_RE = re.compile(rb"\b(?:include|include_next|import|embed)\b")


CPP_TIMEOUT = 10
_CPP_READ_BLOCK = 1 << 16

#: Memory the `cpp` child may commit. Bounding the output we read is not
#: enough: a macro bomb allocates (tens of GB, in `tests/test_cpp_parse.py`)
#: before printing anything. 1 GB against a <100 MB worst case on the benchmarks.
CPP_MEMORY_MB = 1024

# Windows Job Object: the rlimit equivalent, and it also covers the `cc1` that
# `cpp` spawns, which is the process that actually allocates.
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def _win_cap_child_memory(pid: int, cap_bytes: int) -> int | None:
    """Put `pid` and its descendants under a job capping per-process memory.

    Returns the job handle, which the caller must keep alive (closing it kills
    the job's processes). Best effort: None on any failure, leaving only the
    wall-clock bound in `_run_cpp`.
    """
    if sys.platform != "win32":  # pragma: no cover - platform-guarded
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rt", "wt", "ot")]

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_void_p),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.ProcessMemoryLimit = cap_bytes
        if not k32.SetInformationJobObject(
            wintypes.HANDLE(job),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        handle = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not handle:
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        try:
            if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle)):
                k32.CloseHandle(wintypes.HANDLE(job))
                return None
        finally:
            k32.CloseHandle(wintypes.HANDLE(handle))
        return int(job)  # HANDLE is typed Any under `mypy --platform win32`
    except (OSError, AttributeError, ValueError):  # pragma: no cover - defensive
        return None


def _win_close_job(job: int | None) -> None:
    if job is None or sys.platform != "win32":  # pragma: no cover - platform-guarded
        return
    try:
        import ctypes
        from ctypes import wintypes

        ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(job))
    except (OSError, AttributeError, ValueError):  # pragma: no cover - defensive
        pass


def _kill_cpp(proc: subprocess.Popen[bytes], job: int | None) -> None:
    """Kill `cpp` and the `cc1` it runs: the driver alone leaves `cc1` allocating
    and holding the output pipe, so the read of it never ends."""
    _win_close_job(job)
    try:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)  # its own group: start_new_session
        else:
            proc.kill()
    except OSError:
        pass


def _run_cpp(source: bytes, limit: int, timeout: float = CPP_TIMEOUT) -> tuple[int, bytes | None]:
    """Preprocess `source` on stdin; return (returncode, output or None if over `limit`).

    Streamed, not `capture_output`: macros expand exponentially, so hostile
    source can make cpp print gigabytes. The read stops one byte past `limit`
    and cpp is killed. Bytes, never text=True (cp1252 decoding on Windows).
    """
    import threading

    cmd = ["cpp", "-w", "-P", "-undef", "-"]
    if sys.platform != "win32":
        # The shell sets the limits before `cc1` exists. The CPU one ends a `cc1`
        # whose build was killed; a limit the system refuses (macOS -v) is skipped.
        limits = (
            f"ulimit -v {CPP_MEMORY_MB * 1024} 2>/dev/null; "
            f"ulimit -t {CPP_TIMEOUT * 3} 2>/dev/null; "
        )
        cmd = ["/bin/sh", "-c", limits + 'exec "$0" "$@"', *cmd]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # ignored on Windows, where the job holds the tree
    )
    # cpp allocates nothing worth capping before reading stdin, so capping it
    # here rather than spawning it suspended is enough.
    job = _win_cap_child_memory(proc.pid, CPP_MEMORY_MB * 1024 * 1024)
    assert proc.stdin is not None and proc.stdout is not None
    stdin, stdout = proc.stdin, proc.stdout

    def _feed() -> None:
        try:
            stdin.write(source)
        except OSError:
            pass  # cpp exited early or was killed: nothing left to feed
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    got: list[bytes] = []

    def _drain() -> None:
        buf = bytearray()
        try:
            while len(buf) <= limit:
                block = stdout.read(min(_CPP_READ_BLOCK, limit + 1 - len(buf)))
                if not block:
                    break
                buf.extend(block)
        except (OSError, ValueError):
            pass
        got.append(bytes(buf))

    writer = threading.Thread(target=_feed, daemon=True)
    reader = threading.Thread(target=_drain, daemon=True)
    writer.start()
    reader.start()
    try:
        reader.join(timeout)
    except BaseException:
        _kill_cpp(proc, job)  # Ctrl-C does not reach another session
        raise
    timed_out = reader.is_alive()
    over = bool(got) and len(got[0]) > limit
    if timed_out or over:
        _kill_cpp(proc, job)
        job = None
    reader.join(1)
    writer.join(1)
    try:
        stdout.close()
    except OSError:
        pass
    try:
        rc = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        rc = -1
    # After the wait: closing the job kills what is left; earlier would race the kill.
    _win_close_job(job)
    if timed_out:
        raise subprocess.TimeoutExpired(proc.args, timeout)
    if over:
        return 0, None
    return rc, got[0] if got else b""


def _strip_cpp_includes(source: bytes) -> bytes:
    """`source` with no way left to open a file, for the cpp retry.

    Security: following includes would let an untrusted file point cpp at
    `/dev/zero`, a FIFO or any readable path. The retry only needs this file's
    own macros, and its output is only scored, never adopted.
    """
    out = _CPP_INCLUDE_RE.sub(b"", _CPP_SPLICE_RE.sub(b"", source))
    return b"".join(
        _CPP_OPENER_RE.sub(rb"\g<0>_r2g", line)
        if b"#" in line or b"%:" in line or b"*/" in line
        else line
        for line in out.splitlines(keepends=True)  # bytes: only \n and \r end a line
    )


def _cpp_available() -> bool:
    """Is a usable `cpp` on PATH? Memoizes only a successful probe.

    Not lru_cache: a transient failure must not disable the fallback for the
    life of the process. stdin=DEVNULL so cpp never inherits the MCP server's
    JSON-RPC stdin.
    """
    global _cpp_available_cache
    if _cpp_available_cache:
        return True
    try:
        subprocess.run(
            ["cpp", "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    _cpp_available_cache = True
    return True


def _split_alias(item: str) -> tuple[str, str | None]:
    """`orig as alias` -> (orig, alias); `orig` -> (orig, None)."""
    if " as " in item:
        orig, alias = item.split(" as ", 1)
        return orig.strip(), alias.strip()
    return item, None


def _named_imports(
    raw: str, names: str, module: str, module_is_name: bool = False
) -> list[ImportDetail]:
    """One detail per comma-separated `name [as alias]` in `names`."""
    details = []
    for item in names.split(","):
        item = item.strip()
        if not item:
            continue
        orig, alias = _split_alias(item)
        if orig:
            mod = orig if module_is_name else module
            details.append(ImportDetail(raw=raw, module=mod, name=orig, alias=alias))
    return details


_JS_MODULE_RE = re.compile(r"""(?:from\s+)?['"]([^'"]+)['"]""")
# A string literal (group 1, kept) or a comment (dropped), for `_js_import_details`.
_JS_STRING_OR_COMMENT_RE = re.compile(
    # An unterminated `/*` runs to the end: without `\Z` each opener in a long
    # template literal would rescan everything after it.
    # An unterminated string runs to the end for the same reason: each `\"` in a
    # long template literal would otherwise start a search for a closer.
    r"""("(?:\\.|[^"\\])*(?:"|\\?\Z)|'(?:\\.|[^'\\])*(?:'|\\?\Z))|//[^\n]*|/\*.*?(?:\*/|\Z)""",
    re.S,
)
# A JS regex literal, told from a division by what stands before it: `!/"/.test(x)`, not the
# TS `total! / n`. Capped, so that many unclosed ones do not each read the whole line.
JS_REGEX_LITERAL = (
    r"(?:(?<=[(,=:\[&|?])|(?<==>)|(?<=(?<![\w$)\]])!))[ \t]*/(?![/*])"
    r"(?:\\.|\[(?:\\.|[^\]\\\n]){0,100}\]|[^/\\\[\n]){1,300}/"
)
# An unclosed `{` takes the rest (group 2 empty), so no later `{` rescans it.
_JS_NAMED_RE = re.compile(r"\{([^}]+)(\}|\Z)")
_JS_NAMESPACE_RE = re.compile(r"\*\s+as\s+(\w+)")
_JS_DEFAULT_RE = re.compile(r"^import\s+(?:type\s+(?=\w+(?:\s*,|\s+from\b)))?(\w+)(?:\s*,|\s+from)")
# The `type` of one specifier, not a name called `type` (`{ type as t }`).
_JS_TYPE_SPECIFIER_RE = re.compile(r"(^|,)\s*type(?:of)?\s+(?!as\b)(?=[\w$])")
_JS_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.S)
# The `export` statements that name another module.
_JS_REEXPORT_RE = re.compile(r"export\s*(?:type\s*)?(?:\*|\{[^{}]*\}\s*from\b)|export\s+import\b")
# The `export` statements whose braces list names.
_JS_EXPORT_CLAUSE_RE = re.compile(
    r"export\s*(?:type\s*)?[{*]|export\s*=|export\s+(?:import|default|const|let|var)\s*\{"
)
_GO_IMPORT_RE = re.compile(r"""(?:((?<!\w)\w+|\.)\s+)?['"]([^'"]+)['"]""")
_USING_PREFIX_RE = re.compile(r"^(?:using|use)\s+(?:function\s+|const\s+|static\s+)?")
_CS_ALIAS_RE = re.compile(r"^(\w+)\s*=\s*([\w.\\]+)$")
_PHP_ALIAS_RE = re.compile(r"^([\w.\\]+)\s+as\s+(\w+)$")
_HCL_SOURCE_RE = re.compile(r'source\s*=\s*"([^"]+)"')
_C_INCLUDE_RE = re.compile(r"""([<"])([^<>"]+)[>"]""")
#: lang -> (regex, group holding the module) for `_one_module_detail`.
_ONE_MODULE_RE: dict[str, tuple[re.Pattern[str], int]] = {
    "go": (_GO_IMPORT_RE, 2),
    "hcl": (_HCL_SOURCE_RE, 1),
    "c": (_C_INCLUDE_RE, 2),
    "cpp": (_C_INCLUDE_RE, 2),
    "objc": (_C_INCLUDE_RE, 2),
}
_RUST_USE_RE = re.compile(r"use\s+([\w:]+)(?:::\{([^}]+)\})?(?:\s+as\s+(\w+))?")
_SWIFT_IMPORT_RE = re.compile(
    r"^(?:@\w+\s+)?import\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?([\w.]+)"
)
_BASH_SOURCE_RE = re.compile(r"""^(?:source|\.)\s+['"]?([^'"\s]+)['"]?""")
# The sourcing script's own path, and the idioms that take its directory.
_BASH_SELF = r""""?(?:\$0|\$\{0\}|\$BASH_SOURCE|\$\{BASH_SOURCE(?:\[0\])?\})"?"""
_BASH_DIRNAME = rf"""\$\(\s*dirname\s+(?:--\s+)?{_BASH_SELF}\s*\)"""
_BASH_OWN_DIR_RE = re.compile(
    rf"""(?:\$\(\s*cd\s+(?:--\s+)?"?{_BASH_DIRNAME}"?[^&;()]*(?:2>&1\s*)?&&\s*pwd(?:\s+-P)?\s*\)"""
    rf"""|{_BASH_DIRNAME}|\$\{{(?:BASH_SOURCE(?:\[0\])?|0)%/\*\}})/"""
)
_BASH_VAR_DIR_RE = re.compile(r"^\$(?:\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)/")
# The form `_php_include` writes; `use` statements never match it.
PHP_INCLUDE_RE = re.compile(r"(?:require|include)(?:_once)?\s+'([^']+)'")


def bash_source_target(raw: str) -> str | None:
    """The path a `source` / `.` line names, or None when only the shell can know it.

    The script's own directory becomes `./`; a leading `$DIR/` is kept for the
    resolver.
    """
    m = _BASH_SOURCE_RE.match(_BASH_OWN_DIR_RE.sub("./", raw.strip()))
    if not m:
        return None
    rest = _BASH_VAR_DIR_RE.sub("", m.group(1))
    return None if "$" in rest or "`" in rest else m.group(1)


def _php_literal(src: bytes, node: Node) -> str | None:
    """The value of a PHP string with no interpolation or escapes."""
    if node.type not in ("string", "encapsed_string"):
        return None
    parts = node.named_children
    if len(parts) != 1 or parts[0].type != "string_content":
        return None
    return _text(src, parts[0])


def _php_include(src: bytes, node: Node) -> str:
    """`require __DIR__ . '/b.php'` as `require './b.php'`; "" for a computed path."""
    expr = node.named_children[0] if node.named_children else None
    while expr is not None and expr.type == "parenthesized_expression":
        expr = expr.named_children[0] if expr.named_children else None
    if expr is None:
        return ""
    path = _php_literal(src, expr)
    if expr.type == "binary_expression":
        left, right = expr.child_by_field_name("left"), expr.child_by_field_name("right")
        tail = _php_literal(src, right) if right is not None else None
        own_dir = left is not None and "".join(_text(src, left).split()) in (
            "__DIR__",
            "dirname(__FILE__)",
        )
        if own_dir and tail and tail.startswith("/") and any(c.type == "." for c in expr.children):
            path = "." + tail
    if not path or "'" in path:
        return ""
    return f"{node.type.removesuffix('_expression')} '{path}'"


def _php_use_clauses(src: bytes, node: Node) -> list[str]:
    """`use A\\{B, C};` and `use A, B;` as one `use` statement per name."""
    group = node.child_by_field_name("body")
    clauses = [c for c in (group or node).named_children if c.type.startswith("namespace_use_")]
    if group is None and len(clauses) < 2:
        return []
    kinds = ("function", "const")
    outer = "".join(f"{c.type} " for c in node.children if c.type in kinds)
    head = next((c for c in node.named_children if c.type == "namespace_name"), None)
    prefix = f"{_text(src, head)}\\" if group is not None and head is not None else ""
    out = []
    for clause in clauses:
        words = _text(src, clause).split()
        kind = f"{words.pop(0)} " if words[0] in kinds else outer
        out.append(f"use {kind}{prefix}{' '.join(words)};")
    return out


def without_comments(raw: str) -> str:
    """A Python import statement without the comments between its names."""
    return re.sub(r"#[^\n]*", "", raw)


def _python_import_details(raw: str) -> list[ImportDetail] | None:
    statement, raw = raw, without_comments(raw)
    m = PY_FROM_IMPORT_RE.match(raw)
    if m:
        names = m.group(2).replace("(", " ").replace(")", " ")
        return _named_imports(statement, names, m.group(1) or "")
    m = PY_IMPORT_RE.match(raw)
    if m:
        return _named_imports(statement, m.group(1), "", module_is_name=True)
    return None


def _declaration_export(lang: str, node: Node, sym: Symbol) -> list[ImportDetail]:
    """`export const first = 0, run = () => {}`: every declarator of an exported
    declaration is an explicit export of its own name, which the statement-level
    regexes see only for the first. The clause is synthesised for `imports.py`."""
    parent = node.parent
    # A named declaration under `export`, from the AST rather than the statement
    # text, which `pf.imports` truncates at 300 characters.
    if (
        lang in ("javascript", "typescript", "tsx")
        and node.type
        in ("function_declaration", "generator_function_declaration", "class_declaration")
        and parent is not None
        and parent.type == "export_statement"
        and not any(child.type == "default" for child in parent.children)
    ):
        return [ImportDetail(f"export {{ {sym.name} }}", "", sym.name, line=sym.start_line)]
    if lang in ("javascript", "typescript", "tsx") and (
        node.type in _ANONYMOUS_VALUES and _is_default_export(node)
    ):
        raw = f"export {{ {sym.name} as default }}"
        return [ImportDetail(raw, "", sym.name, "default", line=sym.start_line)]
    if (
        lang not in ("javascript", "typescript", "tsx")
        or node.type != "variable_declarator"
        or parent is None
        or parent.type not in ("lexical_declaration", "variable_declaration")
        or parent.parent is None
        or parent.parent.type != "export_statement"
    ):
        return []
    return [ImportDetail(f"export {{ {sym.name} }}", "", sym.name, line=sym.start_line)]


#: Import attributes, `with { type: 'json' }`: their string names no module.
JS_ATTRIBUTES_RE = re.compile(r"\b(?:with|assert)\s*\{[^{}()]*\}(?=\s*(?:;\s*)?$)")


def _js_import_details(raw: str) -> list[ImportDetail]:
    # Comments out before the module specifier is looked for: a quoted path in
    # `export { run /* './other.js' */ }` is a remark, not a source. Strings are
    # kept whole, so a specifier holding `//` still reads correctly.
    uncommented = _JS_STRING_OR_COMMENT_RE.sub(lambda mm: mm[1] or " ", raw)
    uncommented = JS_ATTRIBUTES_RE.sub("", uncommented)
    m = _JS_MODULE_RE.search(uncommented)
    module = m.group(1) if m else ""
    named = _JS_NAMED_RE.search(JS_ATTRIBUTES_RE.sub("", raw))
    named = named if named and named[2] else None
    names = _JS_COMMENT_RE.sub("", named.group(1)) if named else ""
    names = _JS_TYPE_SPECIFIER_RE.sub(r"\1", names)  # `{ type Foo }` binds `Foo`
    head = uncommented.lstrip()
    if head.startswith("export") and not _JS_EXPORT_CLAUSE_RE.match(head):
        names = ""  # `export function run() { a.b(); }`: a body, not a list of names
    if head.startswith("export") and not _JS_REEXPORT_RE.match(head):
        module = ""  # a quoted string in an exported body is data, not a specifier
    if names and not raw.lstrip().startswith(("import", "export")):
        names = re.sub(r"(?<!\s)\s*:\s*", " as ", names)  # `{ add: plus } = require(...)`
    details = _named_imports(raw, names, module)
    ns = _JS_NAMESPACE_RE.search(raw)
    if ns:
        details.append(ImportDetail(raw=raw, module=module, name="*", alias=ns.group(1)))
    default = _JS_DEFAULT_RE.match(raw)
    if default:
        details.append(ImportDetail(raw=raw, module=module, name="default", alias=default.group(1)))
    if not details and module:
        details.append(ImportDetail(raw=raw, module=module))
    return details


def _jvm_import_details(raw: str) -> list[ImportDetail] | None:
    m = JAVA_IMPORT_RE.search(raw)
    if not m:
        return None
    full = m.group(1)
    renamed = re.match(r"\s+as\s+(\w+)", raw[m.end() :])  # Kotlin
    alias = renamed[1] if renamed else None
    module, sep, name = full.rpartition(".")
    if not sep:
        return [ImportDetail(raw=raw, module=full, name=None, alias=alias)]
    return [ImportDetail(raw=raw, module=module, name=name, alias=alias)]


def scala_import_paths(raw: str) -> list[tuple[str, str | None]]:
    """(path, alias) of everything `import a.{b, c => d, _}, e.F` names."""
    body = re.sub(r"//[^\n]*|/\*.*?\*/", " ", raw.strip(), flags=re.S).removeprefix("import")
    paths: list[tuple[str, str | None]] = []
    for m in re.finditer(r"([\w.*]+)(?:\{([^{}]*)\}|\s+as\s+(\w+))?", body):
        path, selectors, alias = m.groups()
        if selectors is None:
            paths.append((path, alias))
            continue
        for sel in selectors.split(","):
            words = sel.replace("=>", " as ").split()
            if not words or words[1:] == ["as", "_"]:  # `X => _` hides X
                continue
            name = "*" if words[0] in ("_", "*", "given") else words[0]
            renamed = words[2] if words[1:2] == ["as"] and len(words) > 2 else None
            paths.append((path + name, renamed))
    return paths


def _scala_import_details(raw: str) -> list[ImportDetail]:
    details = []
    for path, alias in scala_import_paths(raw):
        module, sep, name = path.rpartition(".")
        details.append(
            ImportDetail(
                raw=raw, module=module if sep else path, name=name if sep else None, alias=alias
            )
        )
    return details


def _using_import_details(raw: str, lang: str) -> list[ImportDetail]:
    # C# writes `using Alias = Target`; PHP writes `use Target as Alias`.
    body = _USING_PREFIX_RE.sub("", raw).rstrip(";").strip()
    m = (_CS_ALIAS_RE if lang == "csharp" else _PHP_ALIAS_RE).match(body)
    if lang == "csharp":
        module, alias = (m.group(2), m.group(1)) if m else (body, None)
    else:
        module, alias = (m.group(1), m.group(2)) if m else (body, None)
    name = module.split("\\")[-1].split(".")[-1]
    return [ImportDetail(raw=raw, module=module, name=name, alias=alias)]


def _rust_import_details(raw: str) -> list[ImportDetail] | None:
    m = _RUST_USE_RE.search(raw)
    if not m:
        return None
    base_mod, group_items, alias = m.group(1), m.group(2), m.group(3)
    if group_items:
        return _named_imports(raw, group_items, base_mod)
    mod_name, sep, sym_name = base_mod.rpartition("::")
    if not sep:
        return [ImportDetail(raw=raw, module=base_mod, name=None, alias=alias)]
    return [ImportDetail(raw=raw, module=mod_name, name=sym_name, alias=alias)]


def _path_import_detail(raw: str, m: re.Match[str] | None) -> list[ImportDetail] | None:
    """Ruby `require` / bash `source`: the path is the module, its basename the name."""
    if not m:
        return None
    mod = m.group(1)
    return [ImportDetail(raw=raw, module=mod, name=mod.rsplit("/", 1)[-1])]


def _one_module_detail(raw: str, lang: str) -> list[ImportDetail] | None:
    """Go, HCL and C-family: one regex names the module (Go's also its alias)."""
    pattern, group = _ONE_MODULE_RE[lang]
    m = pattern.search(raw)
    if not m:
        return None
    alias = m.group(1) if lang == "go" else None
    return [ImportDetail(raw=raw, module=m.group(group), alias=alias)]


def parse_import_details(raw: str, lang: str) -> list[ImportDetail]:
    """Extract structured import metadata (modules, names, aliases)."""
    raw_clean = raw.strip()
    if not raw_clean:
        return []
    details: list[ImportDetail] | None = None
    if lang == "python":
        details = _python_import_details(raw_clean)
    elif lang in ("javascript", "typescript", "tsx"):
        details = _js_import_details(raw_clean)
    elif lang in _ONE_MODULE_RE:
        details = _one_module_detail(raw_clean, lang)
    elif lang in ("java", "kotlin"):
        details = _jvm_import_details(raw_clean)
    elif lang == "scala":
        details = _scala_import_details(raw_clean)
    elif lang == "php" and (inc := PHP_INCLUDE_RE.match(raw_clean)):
        details = _path_import_detail(raw_clean, inc)
    elif lang in ("csharp", "php"):
        details = _using_import_details(raw_clean, lang)
    elif lang == "rust":
        details = _rust_import_details(raw_clean)
    elif lang == "swift":
        m = _SWIFT_IMPORT_RE.match(raw_clean)
        if m:
            mod = m.group(1)
            name = mod.rsplit(".", 1)[-1] if "." in mod else None
            details = [ImportDetail(raw=raw_clean, module=mod, name=name)]
    elif lang == "ruby":
        details = _path_import_detail(raw_clean, RUBY_REQUIRE_RE.search(raw_clean))
    elif lang == "bash":
        target = bash_source_target(raw_clean)
        if target is None:
            return []
        details = [ImportDetail(raw=raw_clean, module=target, name=target.rsplit("/", 1)[-1])]
    if details is None:
        details = [ImportDetail(raw=raw_clean, module=raw_clean)]
    return details


def normalize_source_bytes(source: bytes) -> bytes:
    """If source has UTF BOM (UTF-16/UTF-32), decode and re-encode to UTF-8 for tree-sitter (W10)."""
    if source.startswith(
        (b"\xef\xbb\xbf", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")
    ):
        for enc in ("utf-8-sig", "utf-16", "utf-32"):
            try:
                return source.decode(enc).encode("utf-8")
            except (UnicodeDecodeError, LookupError):
                continue
    return source


def _count_errors(node: Node) -> int:
    errs = 0
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR":
            errs += 1
        stack.extend(n.children)
    return errs


def _cpp_retry_helps(parser: Parser, root: Node, source: bytes, filepath: Path | str) -> bool:
    """Whether a macro-expanded (`cpp`) parse of an erroring C/C++ file has fewer ERRORs.

    The expanded tree is only scored, never adopted: `-P` drops line markers,
    so its rows cannot be mapped back to the file that chunks cite.
    """
    if Path(filepath).suffix.lower() not in (".c", ".cc", ".cpp", ".h", ".hpp"):
        return False
    errors = _count_errors(root)
    if errors == 0 or not _cpp_available():
        return False
    try:
        rc, cpp_bytes = _run_cpp(_strip_cpp_includes(source), 2 * len(source))
    except (OSError, subprocess.SubprocessError):
        return False
    if rc != 0:
        return False
    if cpp_bytes is None:
        diagnostic(f"repo2graph: warning: cpp output for {filepath} is too large, skipping")
        return False
    return _count_errors(parser.parse(cpp_bytes).root_node) < errors


# Preprocessor constructs tree-sitter cannot place: a `#if` splitting a Swift type body, a
# C# member or a C++ initializer list, and C/C++ export macros (`FMT_EXPORT enum class color`).
_CONDITIONAL_RE = re.compile(rb"[ \t]*#[ \t]*(if(?:n?def)?|elif(?:n?def)?|elseif|else|endif)\b")
_MACRO = rb"\b[A-Z][A-Z0-9]*_[A-Z0-9_]*"
_C_MACRO_RES = (
    # Alone on its line, and not the continuation of a `#define`.
    re.compile(rb"(?<!\\\n)(?<!\\\r\n)^[ \t]*" + _MACRO + rb"[ \t]*(?=\r?$)", re.M),
    # A pragma-style call alone on its line: `FMT_PRAGMA_GCC(optimize("O1"))`.
    re.compile(rb"^[ \t]*" + _MACRO + rb'\([^"\r\n]*"[^\r\n]*\)[ \t]*(?=\r?$)', re.M),
    # Before a declaration keyword, or between `class`/`struct` and the name.
    re.compile(
        rb"^[ \t]*" + _MACRO + rb"(?=[ \t]+(?:enum|class|struct|union|template|namespace)\b)", re.M
    ),
    re.compile(
        rb"(?:(?<=\bclass )|(?<=\bstruct )|(?<=\bunion ))" + _MACRO + rb"(?=[ \t]+[A-Za-z_])"
    ),
    # Before a constructor, which has no return type: `FMT_CONSTEXPR join_view(`.
    re.compile(rb"^[ \t]*" + _MACRO + rb"(?=[ \t]+[A-Za-z_]\w*\()", re.M),
    # `if FMT_CONSTEXPR20 (x)`
    re.compile(rb"(?<=\bif )" + _MACRO + rb"(?=[ \t]*\()"),
)


# Kotlin `object : X by delegate() {}`: the grammar gives up on the body after `by`, and
# two of them in one function lose the enclosing class.
# One token each, so a header is read once however many `object :` or `by` it holds.
_KOTLIN_DELEGATE_RE = re.compile(rb"\bobject\s*:|\bby\b|[{}=\n]")


def _blank_delegates(source: bytes) -> bytes:
    """`source` with the `by ...` of each `object : X by y {` header blanked."""
    out: list[bytes] = []
    done = 0
    header = False  # after `object :`, with no `{`, `}`, `=` or newline since
    by = -1  # where the header's first `by` starts
    for m in _KOTLIN_DELEGATE_RE.finditer(source):
        token = m.group()
        if token == b"by":
            if header and by < 0:
                by = m.start()
        elif token == b"=":
            header = header and by >= 0  # `by lazy(x = 1)` is still the delegate
        elif token in (b"{", b"}", b"\n"):
            if token == b"{" and by >= 0:
                end = m.start()
                while source[end - 1] in b" \t":
                    end -= 1
                out += (source[done:by], _blank(source[by:end]))
                done = end
            header, by = False, -1
        else:
            header = True
    out.append(source[done:])
    return b"".join(out)


def _blank(text: bytes) -> bytes:
    return re.sub(rb"[^\r\n]", b" ", text)


def _blank_conditionals(source: bytes, drop_else: bool) -> bytes:
    """`source` without its `#if` lines and, with `drop_else`, without the other branches."""
    out: list[bytes] = []
    skipping: list[bool] = []  # one entry per open `#if`
    continued = False  # in a `#if` condition that ends its line with a backslash
    for line in source.splitlines(keepends=True):
        m = None if continued else _CONDITIONAL_RE.match(line)
        word = m.group(1) if m else b""
        if word.startswith(b"if"):
            skipping.append(False)
        elif word == b"endif" and skipping:
            skipping.pop()
        elif word and skipping:
            skipping[-1] = drop_else
        out.append(_blank(line) if m or continued or any(skipping) else line)
        continued = bool(m or continued) and line.rstrip().endswith(b"\\")
    return b"".join(out)


def _preprocessor_variants(source: bytes, lang: str) -> Iterator[bytes]:
    """Same-length rewrites of `source`, so every offset and line still holds."""
    if lang == "kotlin":
        yield _blank_delegates(source)
    if lang in ("c", "cpp"):
        for pattern in _C_MACRO_RES:
            source = pattern.sub(lambda m: _blank(m.group()), source)
        yield source
    if lang in ("swift", "csharp", "c", "cpp"):
        yield _blank_conditionals(source, drop_else=False)
        yield _blank_conditionals(source, drop_else=True)


def _damage(tree: Tree) -> int:
    count, stack = 0, [tree.root_node]
    while stack:
        n = stack.pop()
        count += n.type == "ERROR" or n.is_missing
        stack.extend(c for c in n.children if c.has_error or c.is_missing)
    return count


_C_TYPE_MACRO_RE = re.compile(
    rb"\b(?:class|struct|union)[ \t]+([A-Z][A-Z0-9_]+)(?=[ \t]+[A-Za-z_])"
)


#: The name and the start of the base list, after the macro of `class API Foo : public Base`.
_C_BASES_RE = re.compile(rb"[ \t]+\w+[ \t]*(?:final[ \t]*)?:(?!:)")


def _without_type_macros(tree: Tree, source: bytes) -> bytes:
    """`source` with the macro of `struct LIB_EXPORT Options {` blanked: that is read as a
    function called `Options` with no parameter list, often without a parse error, and
    `class API Foo : ns::Base {` as a variable after an error. A variable,
    `struct timeval tv{..}`, is read as one."""
    at = [m.start(1) for m in _C_TYPE_MACRO_RE.finditer(source)]
    out, stack = bytearray(source), [tree.root_node] if at else []
    while stack:
        n = stack.pop()
        kind, name = n.child_by_field_name("type"), n.child_by_field_name("declarator")
        macro = kind.child_by_field_name("name") if kind is not None else None
        if (
            kind is not None
            and name is not None
            and macro is not None
            and _C_TYPE_MACRO_RE.match(source, kind.start_byte)
            and (
                b"(" not in source[name.start_byte : name.end_byte]
                if n.type == "function_definition"
                else n.type == "declaration" and _C_BASES_RE.match(source, macro.end_byte)
            )
        ):
            out[macro.start_byte : macro.end_byte] = b" " * (macro.end_byte - macro.start_byte)
        stack += (
            c for c in n.children if bisect_left(at, c.start_byte) < bisect_left(at, c.end_byte)
        )
    return bytes(out)


def _parse_tree(parser: Parser, source: bytes, lang: str) -> Tree:
    """The tree of `source`, or of a preprocessor-blanked rewrite that parses better."""
    tree = parser.parse(source)
    if lang in ("c", "cpp") and (plain := _without_type_macros(tree, source)) != source:
        source, tree = plain, parser.parse(plain)
    if not tree.root_node.has_error:
        return tree
    best = _damage(tree)
    for variant in _preprocessor_variants(source, lang):
        if variant == source:
            continue
        candidate = parser.parse(variant)
        if (score := _damage(candidate)) < best:
            tree, best = candidate, score
    return tree


#: A misparse can "declare" a symbol named after the keyword it tripped on.
_KEYWORD_NAMES = {
    "c": frozenset({"struct", "union", "enum"}),
    "cpp": frozenset({"struct", "union", "enum", "class", "typename", "template", "namespace"}),
}


#: Grammars whose imports are ordinary nodes, told apart by their text.
_IMPORTS_BY_TEXT = {
    "ruby": {"call"},
    "bash": {"command"},
    "php": {
        "require_expression",
        "require_once_expression",
        "include_expression",
        "include_once_expression",
    },
    "hcl": {"attribute"},
    # CommonJS `require('./x')`: the module system jest and node tests still use.
    "javascript": {"call_expression"},
    "typescript": {"call_expression"},
    "tsx": {"call_expression"},
}


_CJS_EXPORT_TARGETS = ("exports", "module.exports")
#: What may stand between a `require()` and the export it is part of: `{v1: {a: wrap(..)}}`.
_CJS_HOLDERS = frozenset(
    "object pair spread_element array arguments call_expression ternary_expression "
    "binary_expression member_expression parenthesized_expression as_expression "
    "satisfies_expression non_null_expression".split()
)
#: Levels climbed to that export. Each `.parent` walks down from the root, so no limit
#: would make a long `.use(require(..)).use(..)` chain cubic.
_CJS_DEPTH = 32


def _cjs_forwarding(src: bytes, call: Node) -> str | None:
    """What a CommonJS barrel assigns the `require()` it forwards to, else None:
    `module.exports = {...require('./x'), own}`, `{ w: require('./x').w }`,
    `module.exports = require('./x')`, `exports.x = require('./x')`,
    `Object.assign(module.exports, require('./x'))`, and
    `const x = require('./x'); module.exports = {...x}`."""
    up = call.parent
    for _ in range(_CJS_DEPTH):
        if up is None or up.type not in _CJS_HOLDERS:
            break
        if up.type == "call_expression":
            fn, args = up.child_by_field_name("function"), up.child_by_field_name("arguments")
            first = args.named_children[0] if args is not None and args.named_children else None
            if (
                fn is not None
                and _text(src, fn) == "Object.assign"
                and first is not None
                and _text(src, first) in _CJS_EXPORT_TARGETS
            ):
                return "module.exports"
        up = up.parent
    else:
        return "module.exports"  # too deep to tell: a missed test is worse than an extra one
    if up is not None and up.type == "variable_declarator":
        name = up.child_by_field_name("name")
        if (
            name is not None
            and name.type == "identifier"
            and _exported_later(src, _text(src, name))
        ):
            return "module.exports"
        return None
    if up is None or up.type != "assignment_expression":
        return None
    left = up.child_by_field_name("left")
    lhs = _text(src, left) if left is not None else ""
    if lhs in _CJS_EXPORT_TARGETS or lhs.startswith(("exports.", "module.exports.")):
        return lhs
    return None


_EXPORT_HEAD_RE = re.compile(
    r"(?:module\.)?exports(?:\.\w+)?\s*=\s*|Object\.assign\(\s*(?:module\.)?exports\s*,"
)
_WORD_RE = re.compile(r"\w+")


@lru_cache(maxsize=2)
def _exported_names(src: bytes) -> frozenset[str]:
    """Every word `_exported_later` can find, collected in one pass over the file."""
    text = src.decode("utf8", "replace")
    names: set[str] = set()
    done = {"}": 0, ")": 0}  # a region starting inside a scanned one ends where it did
    for m in _EXPORT_HEAD_RE.finditer(text):
        if m[0].startswith("Object"):
            close = ")"
        elif text.startswith("{", m.end()):
            close = "}"
        else:
            if word := _WORD_RE.match(text, m.end()):
                names.add(word[0])
            continue
        if m.end() < done[close]:
            continue
        end = text.find(close, m.end())
        done[close] = len(text) if end < 0 else end
        names.update(_WORD_RE.findall(text, m.end(), done[close]))
    return frozenset(names)


def _exported_later(src: bytes, name: str) -> bool:
    """Whether the file hands `name` on: `module.exports = {...name}`, `= name`,
    `exports.x = name`, `Object.assign(module.exports, name)`."""
    if _WORD_RE.fullmatch(name):
        return name in _exported_names(src)
    n = re.escape(name)  # `$x`: `\b` does not bound it as a word, so search the text
    return (
        re.search(
            rf"(?:module\.)?exports(?:\.\w+)?\s*=\s*(?:{n}\b|\{{[^}}]*\b{n}\b)"
            rf"|Object\.assign\(\s*(?:module\.)?exports\s*,[^)]*\b{n}\b",
            src.decode("utf8", "replace"),
        )
        is not None
    )


def _import_statement(
    src: bytes, node: Node, lang: str, import_types: set[str], owner: Symbol | None
) -> str:
    """The stripped text of `node` if it is an import statement, else ""."""
    ntype = node.type
    if ntype in import_types:
        return _text(src, node).strip()
    if lang == "php" and ntype in _IMPORTS_BY_TEXT["php"]:
        return _php_include(src, node)
    if lang == "ruby" and ntype == "call":
        if _callee_name(src, node) in ("require", "require_relative", "load"):
            return _text(src, node).strip()
    elif ntype == "call_expression" and lang in ("javascript", "typescript", "tsx"):
        args = node.child_by_field_name("arguments")
        fn = node.child_by_field_name("function")
        literal = args is not None and [c.type for c in args.named_children] == ["string"]
        # A bare `require` only: `registry.require('./m')` is an application method.
        is_require = fn is not None and fn.type == "identifier" and _text(src, fn) == "require"
        # `await import('../x.js')` too.
        if literal and fn is not None and (is_require or fn.type == "import"):
            decl = node.parent
            if decl is not None and decl.type == "await_expression":
                decl = decl.parent
            name = decl.child_by_field_name("name") if decl is not None else None
            if decl is not None and decl.type == "variable_declarator" and name is not None:
                if name.type == "object_pattern":  # `const { add } = require('./math')`
                    return _text(src, decl).strip()
            if is_require and (forward := _cjs_forwarding(src, node)) is not None:
                # This `require` alone: `_cap_import` would cut the last ones of a long barrel.
                return f"{forward} = {_text(src, node).strip()}"
            if is_require and (bound := _require_member(src, node)):
                return bound
            return _text(src, node).strip()
    elif lang == "bash" and ntype == "command":
        cmd_name = _callee_name(src, node)
        if not cmd_name and node.children and _text(src, node.children[0]).strip() == ".":
            cmd_name = "."
        if cmd_name in ("source", "."):
            return _text(src, node).strip()
    elif (
        lang == "hcl"
        and ntype == "attribute"
        and owner is not None
        and owner.kind == "module"
        and node.named_children
        and _text(src, node.named_children[0]) == "source"
    ):
        return _text(src, node).strip()
    return ""


def _require_member(src: bytes, call: Node) -> str:
    """`var up = require('./u').up` as `const { up: up } = require('./u')`, which binds it."""
    member = call.parent
    if member is None or member.type != "member_expression":
        return ""
    prop, decl = member.child_by_field_name("property"), member.parent
    if prop is None or decl is None or decl.type != "variable_declarator":
        return ""
    name = decl.child_by_field_name("name")
    if name is None or name.type != "identifier":
        return ""
    return f"const {{ {_text(src, prop)}: {_text(src, name)} }} = {_text(src, call)}"


def _import_statements(
    src: bytes, node: Node, lang: str, import_types: set[str], owner: Symbol | None
) -> list[str]:
    """`node`'s import statements: none, one, or one per name of a PHP `use` list."""
    if node.type == "namespace_use_declaration" and (split := _php_use_clauses(src, node)):
        return split
    raw = _import_statement(src, node, lang, import_types, owner)
    return [raw] if raw else []


def _qualified_callee(node: Node, lang: str) -> Node | None:
    """The namespaced name a PHP call or `new`, or a JS `new`, writes: `\\A\\f()`,
    `new Lib\\A`, `new Sentry.Client()`."""
    if lang == "php":
        fn = node.child_by_field_name("function") or next(
            (c for c in node.named_children if node.type == "object_creation_expression"), None
        )
        return fn if fn is not None and fn.type == "qualified_name" else None
    if lang not in ("javascript", "typescript", "tsx") or node.type != "new_expression":
        return None
    fn = node.child_by_field_name("constructor")
    return fn if fn is not None and fn.type == "member_expression" else None


def _record_call(
    src: bytes,
    node: Node,
    owner: Symbol,
    lang: str,
    self_names: frozenset[str],
    binds: Bindings,
    local_names: LocalNames,
    redact: bool = False,
) -> None:
    callee = _callee_name(src, node)
    if not callee or (lang == "ruby" and callee == "super"):  # see `_record_super`
        return
    callee = _safe_name(callee, redact)
    call_kind = "static"
    if node.type in ("macro_invocation", "macro_call"):
        call_kind = "possible"
    elif callee in DYNAMIC_CALLEES.get(lang, frozenset()):
        call_kind = "dynamic"
    owner.calls.append(callee)
    recv_head, recv_static = _receiver_of(src, node)
    detail = {
        "name": callee,
        "kind": call_kind,
        "line": node.start_point[0] + 1,
        **_receiver_fields(recv_head, recv_static, self_names, lang),
    }
    if node.type == "macro_invocation":
        detail["macro"] = True  # `m!()` may name a `macro_rules!`; `m()` never does
    if recv_head == "" and (written := _qualified_callee(node, lang)) is not None:
        detail["qualified"] = _safe_name(_text(src, written)[:200], redact)
    if lang == "swift" and src[node.start_byte : node.start_byte + 1] == b".":
        # `.delay(1)` is a member of the expected type, which `self = .delay(1)` names.
        before = src[max(node.start_byte - 40, 0) : node.start_byte]
        detail["implicit_member"] = re.search(rb"\bself\s*=\s*$", before) is None
    if (
        lang == "lua"
        and (target := node.child_by_field_name("name")) is not None
        and (table := target.child_by_field_name("table")) is not None
    ):
        # Its own key: `receiver` stays "none", so name resolution is otherwise unchanged.
        detail["lua_table"] = _text(src, table)[:200]
    elif (
        recv_head == ""
        and "macro" not in detail  # `vec![]` is no call of a local `vec`
        and src[node.start_byte : node.start_byte + 1] not in (b".", b":")  # `.zz()`, `::zz()`
        and node.type not in ("new_expression", "object_creation_expression")
        and local_names.covers(callee, node.start_byte)
    ):
        detail["local"] = True  # calls that value, whatever else has the name
    owner.call_details.append(detail)
    binds.call(owner, detail, node)
    if node.type == "macro_invocation":
        _record_macro_calls(src, node, owner, local_names, redact)


def _record_super(node: Node, owner: Symbol | None, lang: str) -> None:
    """Ruby `super`, with or without arguments, calls the ancestor's method of this name."""
    if node.type != "super" or lang != "ruby" or owner is None or owner.kind != "method":
        return
    owner.calls.append(owner.name)
    owner.call_details.append(
        {"name": owner.name, "kind": "static", "line": node.start_point[0] + 1}
        | _receiver_fields("super", False)
    )


_JSX_ELEMENTS = frozenset({"jsx_self_closing_element", "jsx_opening_element"})


def _is_call(src: bytes, node: Node, call_types: set[str]) -> bool:
    """A call node, or a React component rendered as `<Button />`: a call of `Button`."""
    return node.type in call_types or (node.type in _JSX_ELEMENTS and _is_component(src, node))


def _is_component(src: bytes, node: Node) -> bool:
    """`<Button>` or `<ui.Card>`, not an HTML tag (`<div>`)."""
    name = node.child_by_field_name("name")
    return name is not None and _text(src, name).rpartition(".")[2][:1].isupper()


def _generic_opens(toks: list[Node]) -> dict[int, int]:
    """Index of each `>`/`>>` -> the token that opened the outermost group it closes, in one
    pass (a comparison's stray `>` closes nothing)."""
    opens: list[int] = []
    out: dict[int, int] = {}
    for i, tok in enumerate(toks):
        if tok.type in ("<", "<<"):
            opens += [i] * len(tok.type)
        elif tok.type in (">", ">>"):
            for _ in tok.type:
                if opens:
                    out[i] = opens.pop()
    return out


def _record_macro_calls(
    src: bytes, node: Node, owner: Symbol, local_names: LocalNames, redact: bool = True
) -> None:
    """Calls inside a Rust macro's arguments (`assert_eq!(tokenize("a").len(), 1)`), which
    tree-sitter leaves as an unparsed token tree: `name(`, `path::name(`, `recv.name(`."""
    stack = [c for c in node.children if c.type == "token_tree"]
    while stack:
        toks = stack.pop().children
        opens = _generic_opens(toks)
        for i, tok in enumerate(toks):
            if tok.type == "token_tree":
                stack.append(tok)
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if tok.type != "identifier" or nxt is None or nxt.type != "token_tree":
                continue
            if not _text(src, nxt).startswith("("):
                continue
            j = i
            head: list[str] = []
            while j >= 2 and toks[j - 1].type in ("::", "."):
                k = j - 2
                if toks[j - 1].type == "::" and toks[k].type in (">", ">>"):
                    # `Stack::<u8>::new`; -1 for `<T as Tr>::new`
                    k = opens.get(k, -1)
                    k -= 2 if k > 0 and toks[k - 1].type == "::" else 1
                if k < 0 or toks[k].type not in ("identifier", "self", "crate", "super"):
                    break
                head[:0] = [_text(src, toks[k]), toks[j - 1].type]
                j = k
            if not head and i >= 2 and toks[i - 1].type == ".":
                # `Rect::square(1).scaled(2)`: a method on an expression, never a free fn.
                # Redacted before the cut, as `_clip` does: `Client::new("ghp_...").send()`.
                recv = _text(src, toks[i - 2])
                head = [(redact_content(recv)[0] if redact else recv)[:80], "."]
            sep = head[-1] if head else ""
            detail = {
                "name": _text(src, tok),
                "kind": "static",
                "line": tok.start_point[0] + 1,
                **_receiver_fields("".join(head[:-1]), sep == "::", frozenset({"self"}), "rust"),
            }
            if not sep and local_names.covers(detail["name"], tok.start_byte):
                detail["local"] = True
            owner.calls.append(detail["name"])
            owner.call_details.append(detail)


_FUNCTION_VALUES = ("arrow_function", "function", "function_expression")
_VALUE_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
)


def _unwrap_function(node: Node | None, allow_call: bool = False, depth: int = 3) -> Node | None:
    """The function value under `(f) as T`, `f!`, and (if `allow_call`) `memo(f)`; else None."""
    while node is not None and depth > 0:
        if node.type in _FUNCTION_VALUES:
            return node
        depth -= 1
        if node.type in _VALUE_WRAPPERS:
            node = node.named_children[0] if node.named_children else None
        elif allow_call and node.type == "call_expression":
            fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            if fn is None or args is None or not args.named_children:
                return None
            if fn.type != "identifier" and not (
                fn.type == "member_expression"
                and all(
                    c.type in ("identifier", "property_identifier", "member_expression")
                    for c in fn.named_children
                )
            ):
                return None
            node = args.named_children[0]
        else:
            return None
    return None


#: Symbol kinds whose member functions are methods (Python, C++, Rust `impl`, Kotlin, ...).
_METHOD_OWNERS = frozenset(
    {"class", "struct", "interface", "trait", "impl", "object", "protocol", "enum", "extension"}
)


#: The only place each grammar's signature node is a member of an interface or
#: trait (not an `extern` block or an object type literal): (parent, grandparent).
_SIGNATURE_HOMES = {
    "go": ("interface_type", "type_spec"),
    "rust": ("declaration_list", "trait_item"),
    "typescript": ("interface_body", "interface_declaration"),
    "tsx": ("interface_body", "interface_declaration"),
}


_C_SPECIFIERS = frozenset(
    {"struct_specifier", "union_specifier", "enum_specifier", "class_specifier"}
)


def _resolve_kind(
    src: bytes,
    node: Node,
    lang: str,
    kind: str,
    name: str | None,
    owner: Symbol | None,
    rs: _RefState | None,
) -> tuple[str | None, str | None]:
    """Settle a provisional `maybe_*` / `hcl` kind into a real kind (or None) and name."""
    if node.type in _C_SPECIFIERS and node.child_by_field_name("body") is None:
        return None, name  # `struct T *x;`, `enum E f(void)`: a use of the type, not its definition
    if kind == "method_signature" or (lang == "go" and kind == "maybe_function"):
        return _declaration_kind(node, lang, kind, owner), name
    if node.type == "preproc_function_def":
        return kind, name  # a macro is never a method, wherever it is written
    if kind == "maybe_default":
        return (_function_kind(owner) if _is_default_export(node) else None), name
    if kind == "maybe_function":
        if lang == "lua":
            return _lua_function_kind(node, owner), name
        if node.type == "pair":
            # Only an object a file binds or exports: a callback in an options
            # literal stays part of the function that passes it.
            fn = _unwrap_function(node.child_by_field_name("value"))
            if owner is None and fn is not None and _is_bound_object(node.parent):
                return "function", name
            return None, name
        if node.type == "assignment_expression":
            return (_function_kind(owner), name) if name else (None, name)
        value = node.child_by_field_name("value")
        if value is not None and value.type == "class":
            return None, name  # the class itself is the symbol
        if _unwrap_function(value, owner is None or owner.kind in _METHOD_OWNERS):
            return _function_kind(owner), name
        # An exported binding to a bare reference aliases an existing definition.
        if _exported_declarator_alias(src, node):
            return "alias", name
        if rs is not None and name:
            return _js_value_kind(node, owner, name), name
        return None, name
    if kind == "maybe_alias":
        # The specifier's `name` field is the target; the symbol is the alias.
        alias_name = _export_specifier_alias(src, node)
        return ("alias", alias_name) if alias_name else (None, name)
    if kind == "hcl":
        return _hcl_symbol(src, node) if owner is None else (None, None)
    if lang == "kotlin" and node.type == "class_declaration":
        if any(c.type == "interface" for c in node.children):
            return "interface", name
    if lang == "swift" and node.type == "class_declaration":
        if any(c.type == "extension" for c in node.children):
            return "extension", name  # adds members to a type; declares none
    return (_function_kind(owner) if kind == "function" else kind), name


def _lua_function_kind(node: Node, owner: Symbol | None) -> str | None:
    """A Lua assignment or field whose single value is a function literal."""
    value = node.child_by_field_name("value")
    if node.type == "assignment_statement" and node.named_child_count == 2:
        values = node.named_children[1].named_children
        value = values[0] if len(values) == 1 else None
    is_function = value is not None and value.type == "function_definition"
    return _function_kind(owner) if is_function else None


def _declaration_kind(node: Node, lang: str, kind: str, owner: Symbol | None) -> str | None:
    """A member signature of an interface/trait, or a Go `var F = func(){}`; else None."""
    if kind == "method_signature" and node.parent is not None and node.parent.type == "class_body":
        return "signature"  # an ambient class member: `declare class C { m(): void }`
    if kind == "method_signature":
        up = node.parent
        home = (up.type, up.parent.type if up.parent else "") if up is not None else None
        return kind if home == _SIGNATURE_HOMES.get(lang) else None
    # shortcut: package-level, one name and one value; `var a, b = f, g` is skipped.
    value = node.child_by_field_name("value")
    is_function = (
        owner is None
        and len(node.children_by_field_name("name")) == 1
        and value is not None
        and [c.type for c in value.named_children] == ["func_literal"]
    )
    return "function" if is_function else None


def _is_bound_object(obj: Node | None) -> bool:
    """`const x = {...}`, `module.exports = {...}`, `export default {...}`."""
    parent = obj.parent if obj is not None else None
    while parent is not None and parent.type in _VALUE_WRAPPERS:
        parent = parent.parent
    return parent is not None and parent.type in (
        "variable_declarator",
        "assignment_expression",
        "export_statement",
    )


def _function_kind(owner: Symbol | None) -> str:
    """A function defined in a type is a method, in every language."""
    return "method" if owner is not None and owner.kind in _METHOD_OWNERS else "function"


def _add_decorator_call(src: bytes, sym: Symbol, dec: Node, text: str, binds: Bindings) -> None:
    sym.calls.append(text)
    sym.call_details.append(
        detail := {
            "name": text,
            "kind": "decorator",
            "line": dec.start_point[0] + 1,
            **_decorator_receiver(src, dec),
        }
    )
    expr = dec.named_children[0] if dec.named_children else None
    if binds.python and expr is not None and detail["receiver"] == "other":
        binds.call(sym, detail, expr)


def _add_routes(src: bytes, sym: Symbol, dec: Node, lang: str, redact: bool) -> None:
    facts = route_from_decorator(src, dec, lang)
    prefix = mount_prefix(src, dec)
    if prefix is not None:
        facts.append({"kind": "mount", "path": prefix, "line": dec.start_point[0] + 1})
    if redact:  # a URL path can hold a token, and these facts go to the parse cache
        for fact in facts:
            for key in ("path", "prefix"):
                if key in fact:
                    fact[key] = redact_content(fact[key])[0]
    sym.frameworks.extend(facts)


def _add_decorators(
    src: bytes,
    node: Node,
    sym: Symbol,
    lang: str,
    want_fw: bool,
    binds: Bindings,
    redact: bool,
) -> None:
    """Record `node`'s decorators/annotations as decorator calls (and routes, if wanted)."""
    # The two branches must stay exclusive: a decorated Python function's
    # prev_sibling is its decorator, which would otherwise be recorded twice.
    if node.parent is not None and node.parent.type == "decorated_definition":
        for child in node.parent.children:
            if child.type != "decorator":
                continue
            # `@a.b(x)` wraps a call: name its callee, not the call's whole text,
            # whose last "." can sit inside an argument string.
            expr = child.named_children[0] if child.named_children else None
            dec_text = (
                _callee_name(src, expr if expr is not None and expr.type == "call" else child)
                or _text(src, child).strip().lstrip("@").split("(")[0].strip()
            )
            if dec_text:
                _add_decorator_call(src, sym, child, dec_text, binds)
            if want_fw:
                _add_routes(src, sym, child, lang, redact)
        return
    # Java annotations and JS/TS decorators are the previous sibling.
    prev = node.prev_sibling
    if prev is not None and prev.type in ("annotation", "decorator"):
        ann_text = _text(src, prev).strip().lstrip("@").split("(")[0].strip()
        if ann_text:
            _add_decorator_call(src, sym, prev, ann_text, binds)
    if not want_fw:
        return
    # Routes come from every stacked decorator (NestJS `@UseGuards` above
    # `@Get`), skipping anonymous tokens such as `export` between them.
    walk = node.prev_sibling
    while walk is not None:
        if walk.is_named:
            if walk.type not in ("annotation", "decorator"):
                break
            _add_routes(src, sym, walk, lang, redact)
        walk = walk.prev_sibling


def _lua_table_name(src: bytes, field_node: Node) -> str | None:
    """`t` (or `t.sub`) for a field of `t = {...}`; None for a table no name is bound to."""
    names: list[str] = []
    node = field_node.parent  # the table_constructor
    for _ in range(8):
        up = node.parent if node is not None else None
        if node is None or up is None:
            break
        if up.type == "field" and (key := up.child_by_field_name("name")) is not None:
            names.append(_text(src, key))
            node = up.parent
            continue
        stmt = up.parent
        if up.type == "expression_list" and stmt is not None:
            if stmt.type == "assignment_statement" and stmt.named_child_count == 2:
                targets = stmt.named_children[0].named_children
                values = up.named_children
                i = values.index(node)
                if i < len(targets):
                    names.append(_text(src, targets[i]).strip())
                    return ".".join(reversed(names))
        break
    return None


#: Subtrees before a declaration's name that may repeat it.
_BEFORE_NAME = ("annotation", "attribute", "decorator", "modifiers", "comment", "type_parameters")


def _name_line(src: bytes, node: Node, name: str) -> int:
    """The 1-based line of the declared name inside the definition `node`, or 0."""
    named = node.child_by_field_name("name")
    if named is None:
        # C and C++: `name` is at the end of the declarator chain.
        named = node.child_by_field_name("declarator")
        while named is not None:
            inner = named.child_by_field_name("declarator") or named.child_by_field_name("name")
            if inner is None:
                break
            named = inner
    if named is not None and named.type != "parenthesized_declarator":
        return named.start_point[0] + 1
    # Grammars without a `name` field (Kotlin, ...): the first leaf spelling it.
    wanted = name.rsplit(".", 1)[-1].encode("utf8", "surrogateescape")
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.child_count == 0:
            if src[cur.start_byte : cur.end_byte] == wanted:
                return cur.start_point[0] + 1
        elif not any(kind in cur.type for kind in _BEFORE_NAME):
            stack.extend(reversed(cur.children))
    return 0


def _new_symbol(
    src: bytes,
    node: Node,
    lang: str,
    kind: str,
    name: str,
    scope: tuple[str, ...],
    owner: Symbol | None,
    used_keys: set[str],
    redact: bool = False,
) -> tuple[Symbol, tuple[str, ...]]:
    """The Symbol for a definition node, and the scope it is qualified in."""
    ntype = node.type
    bases_list, base_details = _bases_with_details(src, node, lang)
    for bd in base_details:
        bd["line"] = node.start_point[0] + 1
    # A Go method or Kotlin extension is declared outside its type; qualify it
    # `<ReceiverType>.<name>` so same-named methods of two types do not collide.
    recv_type = None
    if lang == "go" and ntype == "method_declaration":
        recv_type = _go_receiver_type(src, node)
    elif lang == "kotlin" and ntype == "function_declaration" and not scope:
        recv_type = _kotlin_receiver_type(src, node)
    elif lang == "lua" and ntype == "field":
        recv_type = _lua_table_name(src, node)  # `t.insert`, never a bare `insert`
    elif ntype == "assignment_expression" and (t := _js_member_assignment(src, node)):
        recv_type = t[0]
    elif lang in ("c", "cpp", "objc") and ntype == "function_definition":
        # `void C::f() {}` out of line: `C.f`, so a call to `f` can find it.
        decl = _c_declared(node)
        if decl is not None:
            recv_type = ".".join(_c_split_name(src, decl)[0]) or None
    sym_scope = (*scope, clean_identifier(recv_type)) if recv_type else scope
    qualname = clean_identifier(".".join((*sym_scope, name)), MAX_QUALNAME_CHARS)
    start_line = node.start_point[0] + 1
    # An extension never takes the plain key: that id belongs to the type it extends.
    taken = used_keys | {qualname} if kind == "extension" else used_keys
    key = disambiguate_key(qualname, start_line, taken)
    if kind == "extension":
        used_keys.add(key)
    end_line = node.end_point[0] + 1
    if ntype == "preproc_function_def" and node.end_point[1] == 0:
        end_line = max(start_line, end_line - 1)  # the node holds its trailing newline
    sym = Symbol(
        name=name,
        qualname=qualname,
        kind=kind,
        start_line=start_line,
        end_line=end_line,
        parent=".".join(sym_scope) or None,
        key=key,
        parent_key=(owner.key if owner is not None and owner.key and not recv_type else ""),
        signature=_signature(src, node, redact).replace("\r\n", "\n"),
        docstring=_docstring(src, node, lang, redact).replace("\r\n", "\n"),
        bases=bases_list,
        base_details=base_details,
    )
    if lang in ("java", "csharp"):
        sym.ctor = ntype in ("constructor_declaration", "compact_constructor_declaration")
    elif lang == "cpp" and ntype == "function_definition":
        # A constructor writes no return type; `int H::H()` in namespace `H` does.
        sym.ctor = (
            node.child_by_field_name("type") is None and qualname.split(".")[-2:] == [name] * 2
        )
    line = _name_line(src, node, name)
    if line > start_line:
        sym.name_line = line
    if ntype == "assignment_expression":
        # `exports.f = X.prototype.f = function` is one `f`, not two candidates.
        sym.aliases = [a for a in dict.fromkeys(_js_chain_names(src, node)) if a != name]
    if lang in BINDING_LANGS:
        ret = node.child_by_field_name("return_type")
        if ret is not None:
            sym.returns = annotation_type(_text(src, ret), ts=lang != "python")
    return sym, sym_scope


_STUB_TYPES = ("decorated_definition", "function_signature", "method_signature")


def _skip_or_note(
    src: bytes,
    node: Node,
    lang: str,
    owner: Symbol | None,
    bare: list[tuple[Symbol, Node | None, str, int]],
    stubs: _Siblings,
    statements: set[int],
) -> bool:
    """True for a redundant stub, whose parameters must not bind in the enclosing scope
    either. Also notes a Ruby identifier that may be a call."""
    if node.type in _STUB_TYPES:
        return _is_redundant_stub(src, node, stubs)
    if lang == "ruby":
        _note_ruby_statements(node, statements)
    if (
        lang == "ruby"
        and node.type == "identifier"
        and owner is not None
        and owner.kind == "method"
        and node.id in statements
    ):
        bare.append((owner, node, _text(src, node), node.start_point[0] + 1))
    return False


def _symbol_of(
    src: bytes,
    node: Node,
    lang: str,
    kind: str,
    value_name: str | None,
    owner: Symbol | None,
    rs: _RefState | None,
) -> tuple[str | None, str | None, str]:
    """(kind, name, Ruby aliased method) of a `kind_map` node."""
    if kind == "ruby_dsl":
        return _ruby_dsl(src, node)
    name = value_name or _name_of(src, node, lang)
    if name in _KEYWORD_NAMES.get(lang, ()):
        name = None
    return (*_resolve_kind(src, node, lang, kind, name, owner, rs), "")


#: What names the target at the end of a JS/TS import: `} from '...'`, `} = require('...')`.
_JS_FROM_TAIL_RE = re.compile(
    r"\}\s*(?:from\s*|=\s*(?:await\s+)?(?:require|import)\s*\(\s*)"
    r"(['\"])[^'\"\n]{1,200}\1[ \t]*\)?[ \t]*;?\s*\Z"
)


def _cap_import(raw: str, lang: str) -> str:
    """An import statement cut to the artifact's size, keeping what names its target."""
    # A grouped Rust `use` names a file per item: a short cut would drop edges.
    cap = 4000 if lang == "rust" else 300
    if len(raw) > cap and lang in ("javascript", "typescript", "tsx"):
        if tail := _JS_FROM_TAIL_RE.search(raw, len(raw) - 260):
            return raw[: cap - len(tail[0])] + tail[0]
    return raw[:cap]


def parse_source(
    source: bytes,
    lang: str,
    filepath: Path | str | None = None,
    refs: bool = False,
    frameworks: bool = False,
    redact: bool = False,
) -> ParsedFile:
    """Symbols, imports and calls of one file.

    `redact` removes secrets from signatures, docstrings and imports, which are
    stored as text in the graph and in the parse cache.
    """
    cfg = LANG_CFG.get(lang)
    parser = parser_for(lang)
    if cfg is None or parser is None:
        # No cfg: a language we do not extract from. No parser with a cfg: a
        # supported grammar failed to load, which must stay visible.
        return ParsedFile(
            lang=lang,
            symbols=[],
            imports=[],
            grammar_unavailable=cfg is not None and parser is None,
        )
    source = normalize_source_bytes(source)
    tree = _parse_tree(parser, source, lang)
    used_cpp = (
        lang in ("c", "cpp")
        and filepath is not None
        and _cpp_retry_helps(parser, tree.root_node, source, filepath)
    )

    kind_map, call_types, import_types = cfg["kind_map"], cfg["call_types"], cfg["import_types"]
    symbols: list[Symbol] = []
    imports: list[str] = []
    # `imports` is capped for artifact size; import details need the full text.
    imports_full: list[tuple[str, int]] = []
    declaration_exports: list[ImportDetail] = []
    final_errors = 0

    # Explicit stack: tree-sitter trees can nest past the recursion limit.
    stack: list[tuple[Node, tuple[str, ...], Symbol | None]] = [(tree.root_node, (), None)]
    # id(Go method symbol) -> its receiver identifier, Go's `self`.
    go_self: dict[int, frozenset[str]] = {}
    used_keys: set[str] = set()
    rs = _RefState() if refs and lang in REF_LANGS else None
    want_fw = frameworks and lang in FRAMEWORK_LANGS
    ref_of = _py_ref if lang == "python" else _js_ref
    binds = Bindings(source, lang)
    local_names = LocalNames(tree.root_node, lang)
    importing = import_types | _IMPORTS_BY_TEXT.get(lang, set())
    # Ruby `helper`: (caller, identifier or None for an alias, name, line).
    bare: list[tuple[Symbol, Node | None, str, int]] = []
    stubs: _Siblings = {}
    statements: set[int] = set()  # Ruby: ids of nodes that are a statement of their parent
    while stack:
        node, scope, owner = stack.pop()
        ntype = node.type
        if _skip_or_note(source, node, lang, owner, bare, stubs, statements):
            continue
        final_errors += ntype == "ERROR"
        raws = (
            _import_statements(source, node, lang, import_types, owner)
            if ntype in importing
            else []
        )
        for raw in raws:
            raw = _safe_import(raw, lang) if redact else raw
            # A grouped Rust `use` names a file per item: a short cut would drop edges.
            imports.append(_cap_import(raw, lang))
            imports_full.append((raw, node.start_point[0] + 1))
        if (
            lang == "hcl"
            and owner is not None
            and ntype == "variable_expr"
            and (ref := _hcl_reference(source, node))
        ):
            # A reference between blocks is Terraform's dependency edge;
            # recorded as a call so it resolves like one.
            owner.calls.append(ref)
            owner.call_details.append(
                {"name": ref, "kind": "static", "line": node.start_point[0] + 1}
                | _receiver_fields("", False)
            )
        if owner is not None and _is_call(source, node, call_types):
            # File-scope calls produce no edge, so are not recorded.
            self_names = go_self.get(id(owner), frozenset())
            _record_call(source, node, owner, lang, self_names, binds, local_names, redact)
        _record_super(node, owner, lang)
        binds.visit(ntype, node, owner)
        if rs is not None and owner is not None:
            ref_of(source, node, owner, rs)
        kind = kind_map.get(ntype)
        value_name = None
        if rs is not None and kind is None and ntype == "assignment" and lang == "python":
            kind, value_name = _py_value_symbol(source, node, owner)
        child_scope, child_owner = scope, owner
        if kind is not None:
            kind, name, aliased = _symbol_of(source, node, lang, kind, value_name, owner, rs)
            if kind and name:
                sym, sym_scope = _new_symbol(
                    source,
                    node,
                    lang,
                    kind,
                    _safe_name(clean_identifier(name), redact),
                    scope,
                    owner,
                    used_keys,
                    redact,
                )
                _add_decorators(source, node, sym, lang, want_fw, binds, redact)
                if want_fw:
                    # `Depends(...)` sits in the parameters, an ORM relation in the body.
                    sym.frameworks.extend(injected_dependencies(source, node))
                    if kind not in VALUE_KINDS:
                        sym.frameworks.extend(model_relations(source, node, lang))
                if lang == "go" and ntype == "method_declaration":
                    go_recv = _go_receiver_name(source, node)
                    if go_recv:
                        go_self[id(sym)] = frozenset({go_recv})
                symbols.append(sym)
                bare.extend([(sym, None, aliased, sym.start_line)] if aliased else [])
                declaration_exports.extend(_declaration_export(lang, node, sym))
                if kind not in VALUE_KINDS:
                    child_scope, child_owner = (*sym_scope, sym.name), sym
                    binds.enter(sym, owner)
        # named_children: no configured node type is anonymous. Reversed so
        # the stack pops in source order.
        for c in reversed(node.named_children):
            stack.append((c, child_scope, child_owner))

    _add_ruby_bare_calls(source, symbols, bare)
    if rs is not None:
        _finish_refs(symbols, rs)
    binds.finish(symbols)
    _scrub_facts(symbols, redact, lang)

    import_details: list[ImportDetail] = list(declaration_exports)
    for raw, raw_line in imports_full:
        for detail in parse_import_details(raw, lang):
            detail.line = raw_line
            import_details.append(detail)

    parsed = ParsedFile(
        import_lines=[line for _raw, line in imports_full],
        lang=lang,
        symbols=symbols,
        imports=imports,
        parse_errors=final_errors,
        used_cpp=used_cpp,
        import_details=import_details,
    )
    return _scrub_parsed(parsed, source, redact)


# `discover` and `explain_path` moved to discovery.py (#315). Kept importable
# from here, lazily, because discovery builds on the definitions above.
_MOVED_TO_DISCOVERY = frozenset(
    {
        "_count_gitignored",
        "_git_files",
        "_glob_re",
        "_is_index_dir",
        "_output_rel_prefix",
        "_walk_files",
        "discover",
        "explain_path",
        "is_binary",
        "is_lfs_pointer",
        "matches_any",
    }
)


def __getattr__(name: str) -> object:
    if name in _MOVED_TO_DISCOVERY:
        from . import discovery

        return getattr(discovery, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --- The incremental parse cache: one file's parse result to JSON and back (#315).


@dataclass
class ChunkedParsedFile(ParsedFile):
    """What `_chunk_and_parse` produces: a `ParsedFile` plus what it could not read.

    `undecodable_slices` does not belong on `ParsedFile` itself -- it is
    meaningless for the whole-file reader, which either decodes a file or does
    not. Every reader of the field uses `getattr(pf, ..., 0)`, the same way
    `build()` already reads `is_chunked` and `used_cpp`.
    """

    undecodable_slices: int = 0


# Bump whenever extraction output or a cache entry's shape changes: an older
# cache is ignored wholesale, never half-read, so an incremental build can never
# differ from a full one. The per-version history is in git.
# Also in 39: a called function literal is no longer recorded as a call named by its body text.
# Also in 39: imports and literals of malformed input (unclosed quotes and comments) are read once.
# Also in 39: a JS/TS export without a `from` names no module, and import details drop quoted
# copies of a secret that is also a name.
# Also in 39: redaction of wrapped call arguments, accessor and ObjC getters, `smtp_pass`-style
# names in code, and arrays and profile files of a shell.
# Also in 39: a wrapped `else` value, a method chain before `.unwrap_or`, more getter shapes and
# shell array elements are redacted.
# Also in 39: a Rust block closure that logs or comments before its literal is redacted.
# Also in 39: values holding the other quote, cmd `set "K=v"` and `curl -u` passwords are redacted
# in literals; what redacting a whole file finds leaves every parsed string, and `has_secrets`
# marks a file whose chunks are scrubbed; HCL block names take no strings from a block's body.
# Also in 39: each `require` of a `module.exports = {..}` is an import of its own.
# Also in 39: a password under a service name with `pw` (`dbpw`) is redacted like `dbpass`.
# Also in 39: an `import * as` name with a `$` is one name, not the part before the `$`.
PARSE_CACHE_FORMAT = 39  # 39: `struct LIB_EXPORT X {` is a struct, not a function; a header whose only C++ sign is a struct base or a virtual member is C++; a C/C++ file that does not parse is also tried without its `#if` lines; a chained `a.x = a.y = function` answers to both names; TypeScript `{ type Foo }` and `import type Foo from` bind `Foo`; a JS `var x = require(m).y` is an import of `y`; a JS import attribute (`with {..}`) names no module; also constructors are marked, no CR in signatures and docstrings, Ruby block parameters bind in their block, route paths keep their quotes, no call name that is source text, HCL docstrings no longer cross an earlier attribute, shadowed and function-local-import receivers, Ruby super, no names from exported bodies, a long JS/TS import keeps its `from`, the line of a symbol's name when below its first line; Scala `new X()` is a call of `X`, Kotlin `import a.b as c` records its alias, PHP calls and JS `new` record a namespaced name as written, C# `a?.M()` records its receiver, Swift `.x()` is marked an implicit member (not after `self =`), a JS chain alias equal to its own name is dropped, line-based redaction rules for config, data and document files, `local` on a call of a declared local (compiled languages), Rust turbofish qualifiers inside macros, redaction of C array secrets, Jenkins parameter and Jinja defaults, SDK SecureString, wrapped kubernetes_secret maps, secrets passed by position (password fields, hash, HMAC and account calls), vendor-prefixed tokens, pairs, paren-less calls, decorated literals, comparisons, annotations, column defaults and getter bodies; 38: redaction of dotted and XML qualified keys, kubernetes_secret maps, camelCase flags, more secret-store commands, commented JWT calls; 37: redaction of qualified key names, #define, Terraform secret blocks, JWT calls, secret-manager commands, test Stripe keys, DSN passwords with @; 36: redaction of any secret-named flag, XML name/value attributes, Windows setters, pipes into secret stores, more escapes; 35: structural secret redaction (defaults, YAML subtrees, escaped tokens); 34: Kotlin `object : X by y() {}` reparse; 33: Rust lifetimes are no literal when redacting; 32: C++ `new X()` is a call of `X`; 31: C macro end_line; 30: string literals emptied in receiver heads, bases and other call facts; tokens inside names redacted; 29: preprocessor-blanked reparse (Swift/C# #if, C/C++ export macros), no keyword names; 28: default exports, TS ambient, PHP ?->, Ruby bare calls/DSL, @overload; 27: review round 3 (Swift extension kind; Rust generic impl names, type/union/macro_rules; C macros, `a::b` namespaces; Go/TS/Rust method signatures; Go func vars; Scala type/given); 26: route paths redacted, more secret rules; 25: review round 2 extraction (C/C++ operators, includes, typedefs; C# ctors, enums, members; PHP traits, enums, grouped use, include; Ruby mixins; Bash source; Swift init, protocols, modules; Java/Kotlin/Scala imports, annotations, Scala defs, Lua assigned functions); 24: 23's restriction undone (it dropped `got.extend` and zod's `inst._zod.parse`); 23: JS member-assignment functions only at top level or on a prototype; 22: JS functions wrapped in as/satisfies/!/memo()/forwardRef() are symbols; 21: JS member-assignment functions, C type uses not symbols; 20: CJS forwarding via member, pair, variable; 19: CommonJS barrels forward their require(); 18: redacted receiver heads; 17: destructured require(); 16: a function defined in a type is kind "method"; 15: CommonJS require()


def cache_entry(
    lang: str | None, size: int, lines: int, pf: ParsedFile | None, digest: str
) -> dict[str, Any]:
    """Serialise one file's parse result for `parse.cache.json`.

    Args:
        lang: Language id the file was parsed as, or None for a non-code file.
        size: Length in bytes of the file as indexed.
        lines: Newline count + 1, as recorded on the file node.
        pf: The `ParsedFile` for this file, or None if it was not parsed.
        digest: sha256 hex digest of the bytes this entry describes.

    Returns:
        A JSON-serialisable dict holding everything `build()` needs to rebuild
        this file's nodes and edges without re-reading or re-parsing it.
    """
    return {
        "sha256": digest,
        "lang": lang or "",
        "size": size,
        "lines": lines,
        "parsed": None
        if pf is None
        else {
            "lang": pf.lang,
            "parse_errors": pf.parse_errors,
            "used_cpp": pf.used_cpp,
            "is_chunked": getattr(pf, "is_chunked", False),
            # Only the chunked reader can lose a slice, and only it sets this.
            "undecodable_slices": getattr(pf, "undecodable_slices", 0),
            "imports": list(pf.imports),
            # `refs` and `frameworks` only when there are some: a default
            # build's cache is byte-unchanged by either feature existing.
            "symbols": [
                {
                    k: v
                    for k, v in asdict(s).items()
                    if k
                    not in (
                        "refs",
                        "frameworks",
                        "returns",
                        "attr_types",
                        "name_line",
                        "ctor",
                        "aliases",
                    )
                    or v
                }
                for s in pf.symbols
            ],
            "import_details": [asdict(d) for d in getattr(pf, "import_details", [])],
            # Index-aligned with "imports"; the IMPORTS edge's evidence.
            "import_lines": list(getattr(pf, "import_lines", []) or []),
            **({"has_secrets": True} if pf.has_secrets else {}),
        },
    }


def entry_read(entry: dict[str, Any]) -> tuple[int, int, ParsedFile | None, str] | None:
    """Rebuild `_read_and_parse`'s result tuple from a cache entry.

    Args:
        entry: One record out of `parse.cache.json`.

    Returns:
        The `(size, lines, ParsedFile | None, digest)` tuple the build loop
        consumes, or None if the entry is malformed. A malformed entry is a
        cache miss, never an exception: a corrupt cache must cost a re-parse,
        not the build.
    """
    try:
        size, lines = int(entry["size"]), int(entry["lines"])
        digest = str(entry["sha256"])
        raw = entry.get("parsed")
        if raw is None:
            return size, lines, None, digest
        symbols = [Symbol(**s) for s in raw["symbols"]]
        import_details = [ImportDetail(**d) for d in raw.get("import_details", [])]
        import_lines = [int(n) for n in raw.get("import_lines", [])]
        pf: ParsedFile
        # Same class as a fresh chunked read, so the two compare equal.
        if raw.get("is_chunked"):
            pf = ChunkedParsedFile(
                lang=str(raw["lang"]),
                symbols=symbols,
                imports=[str(i) for i in raw["imports"]],
                parse_errors=int(raw.get("parse_errors") or 0),
                used_cpp=bool(raw.get("used_cpp") or False),
                is_chunked=True,
                undecodable_slices=int(raw.get("undecodable_slices") or 0),
                import_details=import_details,
                import_lines=import_lines,
            )
        else:
            pf = ParsedFile(
                lang=str(raw["lang"]),
                symbols=symbols,
                imports=[str(i) for i in raw["imports"]],
                parse_errors=int(raw.get("parse_errors") or 0),
                used_cpp=bool(raw.get("used_cpp") or False),
                is_chunked=False,
                import_details=import_details,
                import_lines=import_lines,
            )
        pf.has_secrets = bool(raw.get("has_secrets"))
        return size, lines, pf, digest
    except (KeyError, TypeError, ValueError):
        return None
