"""Build the repository graph: nodes + edges."""

import hashlib
import os
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Iterator, Sequence
from functools import cached_property, lru_cache
from itertools import islice
from pathlib import Path
from typing import IO, Any, NamedTuple, TypeVar

# Re-exported so `from repo2graph.graph import X` keeps working.
from .bindings import BINDING_LANGS, LOCAL_CALL_LANGS
from .cochange import (  # noqa: F401
    COCHANGE_TIMEOUT,
    MAX_COCHANGE_BYTES,
    MAX_COCHANGE_COMMITS,
    MAX_FILE_AUTHORS,
    add_cochange,
)
from .derived import (  # noqa: F401
    ENTRY_KINDS,
    REFERENCE_EDGES,
    TESTS_MAX_HOPS,
    add_framework_edges,
    add_reference_edges,
    add_tests_edges,
    add_url_pattern_edges,
    mark_entrypoints,
)
from .discovery import discover
from .edgemeta import (
    METHOD_FILESYSTEM,
    METHOD_NAME_RESOLVER,
    OVERVIEW_MIN_CALL_CONFIDENCE,
    SCOPED_CALL_KINDS,
    is_test_path,
    tree_sitter_method,
)
from .edgemeta import (
    evidence as make_evidence,
)
from .edgemeta import (
    normalize as normalize_edge,
)
from .events import diagnostic
from .imports import (
    ReceiverResolver,
    Verdict,
    cjs_requires,
    go_package_files,
    import_targets,
    js_condition_targets,
    js_pair,
    jvm_import_files,
    package_manifests,
    path_index,
    repo_context,
    resolve_import,
    rust_outside_inline_mods,
    swift_module_files,
)
from .parse import (  # noqa: F401
    CONFIG_EXT,
    DOC_EXT,
    EMBEDDED_LANGS,
    EXT_LANG,
    PARSE_CACHE_FORMAT,
    SUPER_RECEIVERS,
    BuildConfig,
    ChunkedParsedFile,
    ParsedFile,
    ParseError,
    Symbol,
    cache_entry,
    disambiguate_key,
    entry_read,
    parse_source,
    refine_lang,
    symbol_key,
    symbol_parent_key,
)
from .parsepool import (
    CRASH,
    INPROCESS_MAX_BYTES,
    PARSE_TIMEOUT_S,
    TIMEOUT,
    claim_slot,
    supervised_map,
)
from .scip import ScipResolver

# Under this many files a process pool costs more to start than it saves.
PARALLEL_MIN_FILES = 64
#: One node or edge before `export.py` serialises it (same shape as `store.Record`).
Record = dict[str, Any]

#: `(size, line count, parse result, sha256 of exactly those bytes)`.
ParseMeasurement = tuple[int, int, ParsedFile | None, str]

#: `(relative path, language, measurement)`; must pickle (process pool).
ReadResult = tuple[str, str | None, ParseMeasurement | None]

# Past this many nodes or edges a build warns on stderr. The 50,000-file perf run
# (benchmarks/perf/README.md) peaks at 1.6 GB with 600k edges; at 50k, a 400-file
# repo with a test suite warned about memory it never came close to using.
LARGE_GRAPH_WARN_THRESHOLD = 500_000
# How many CALLS edges an ambiguous name may fan out to, each at 1/n
# confidence. Per build, so the Graph carries and the manifest reports it (#245).
DEFAULT_MAX_CALL_CANDIDATES = 5

# What happens when `--max-edges` or `--max-bytes` binds. Every policy cuts at
# the limit and records it in stats.json; `truncate` only skips the stderr notice.
LIMIT_POLICIES = ("warn", "truncate", "fail")
DEFAULT_LIMIT_POLICY = "warn"
# Built-in collection/string/promise method names. An in-repo match for one on
# an untyped receiver (`x.get()`) is recorded at UNTYPED_RECEIVER_CONFIDENCE,
# split across candidates, not 1.0. `self.get()` and bare `get()` are unaffected.
UNTYPED_RECEIVER_BUILTIN_METHODS = frozenset(
    {
        # mappings / sets
        "get", "set", "setdefault", "pop", "popitem", "update", "keys", "values",
        "items", "clear", "copy", "add", "discard", "has", "delete", "put",
        "containsKey", "getOrDefault", "putIfAbsent", "entries",
        # sequences
        "append", "extend", "insert", "remove", "index", "count", "sort",
        "reverse", "push", "shift", "unshift", "slice", "splice", "concat",
        "map", "filter", "reduce", "forEach", "find", "findIndex", "some",
        "every", "includes", "indexOf", "contains", "size", "length", "isEmpty",
        # strings
        "join", "split", "strip", "lstrip", "rstrip", "replace", "format",
        "startswith", "endswith", "startsWith", "endsWith", "lower", "upper",
        "trim", "encode", "decode", "toString", "toLowerCase", "toUpperCase",
        # I/O, streams, regex, concurrency
        "read", "write", "close", "flush", "start", "stop", "end",
        "group", "groups", "seek", "tell", "poll", "terminate", "kill",
        "run", "send", "recv", "wait", "cancel", "result", "submit", "release",
        "acquire", "match", "search", "sub", "finditer", "findall", "fullmatch",
        # paths and files
        "open", "exists", "is_file", "is_dir", "mkdir", "rmdir", "unlink", "touch",
        "resolve", "rename", "stat", "chmod", "glob", "rglob", "iterdir", "joinpath",
        "with_suffix", "with_name", "relative_to", "as_posix", "read_text",
        "write_text", "read_bytes", "write_bytes", "readline", "readlines",
        "writelines", "truncate",
        # databases, sockets, argument parsing, logging
        "execute", "executemany", "fetchone", "fetchall", "commit", "rollback",
        "cursor", "connect", "bind", "listen", "accept", "parse_args",
        "add_argument", "debug", "info", "warning", "error", "exception", "log",
        # promises / objects / functions / DOM events
        "then", "catch", "finally", "equals", "hashCode", "call", "apply",
        "addEventListener", "removeEventListener", "dispatchEvent",
        # JVM / Kotlin / Swift collections and strings
        "addAll", "removeAll", "containsAll", "removeAt", "removeLast",
        "removeFirst", "lastIndexOf", "substring", "charAt", "flatMap",
        "sorted", "toList",
        # .NET: collections, strings, LINQ and Task are PascalCase
        "Add", "AddRange", "Remove", "RemoveAt", "RemoveAll", "Insert", "Clear",
        "Contains", "ContainsKey", "ContainsValue", "TryGetValue", "TryAdd",
        "TryRemove", "GetValueOrDefault", "IndexOf", "Count", "Any", "All",
        "Where", "Select", "First", "FirstOrDefault", "Last", "LastOrDefault",
        "Single", "SingleOrDefault", "ToList", "ToArray", "ToDictionary",
        "OrderBy", "Sort", "Reverse", "Find", "Exists", "Push", "Pop", "Peek",
        "Enqueue", "Dequeue", "CopyTo", "ToString", "Equals", "GetHashCode",
        "Split", "Join", "Trim", "Replace", "StartsWith", "EndsWith", "ToLower",
        "ToUpper", "Substring", "Format", "Wait", "ContinueWith",
        "ConfigureAwait", "GetAwaiter", "Read", "Write", "Close", "Flush",
        "Start", "Stop",
        # Ruby Hash/Enumerable/Object
        "respond_to?", "fetch", "merge", "merge!", "key?", "include?", "empty?",
        "each", "to_s", "to_h", "to_a", "dup",
        # Fetch API Response, JVM iterators
        "clone", "text", "json", "blob", "arrayBuffer", "iterator", "next", "hasNext",
        # Rust Option/Result/iterators/strings
        "as_ref", "as_mut", "unwrap", "expect", "unwrap_or", "map_err", "ok",
        "is_some", "is_none", "iter", "iter_mut", "into_iter", "to_string",
        "to_owned", "len", "is_empty",
        # Go: `error`, `fmt.Stringer`, `sort.Interface`, `text/template`
        "Error", "String", "Unwrap", "Len", "Less", "Swap", "Execute", "ExecuteTemplate",
    }
)  # fmt: skip
UNTYPED_RECEIVER_CONFIDENCE = 0.2

# Builtin free functions: a bare `super()` or `len()` names the language's
# builtin. Demoted only when the name resolved globally; a scoped match
# (`edgemeta.SCOPED_CALL_KINDS`: same file/class/base, imported) is a real target.
BUILTIN_FREE_FUNCTIONS = frozenset(
    {
        # Python builtins
        "abs", "aiter", "all", "anext", "any", "ascii", "bin", "bool", "breakpoint",
        "bytearray", "bytes", "callable", "chr", "classmethod", "compile", "complex",
        "delattr", "dict", "dir", "divmod", "enumerate", "eval", "exec", "filter",
        "float", "format", "frozenset", "getattr", "globals", "hasattr", "hash",
        "help", "hex", "id", "input", "int", "isinstance", "issubclass", "iter",
        "len", "list", "locals", "map", "max", "memoryview", "min", "next",
        "object", "oct", "open", "ord", "pow", "print", "property", "range",
        "repr", "reversed", "round", "set", "setattr", "slice", "sorted",
        "staticmethod", "str", "sum", "super", "tuple", "type", "vars", "zip",
        # Go builtins (`len`, `max`, `min`, `print` overlap with the above)
        "append", "cap", "clear", "close", "copy", "delete", "imag", "make",
        "new", "panic", "println", "real", "recover",
        # JS/TS globals reached as bare calls
        "decodeURI", "decodeURIComponent", "encodeURI", "encodeURIComponent",
        "isFinite", "isNaN", "parseFloat", "parseInt", "queueMicrotask",
        "require", "setInterval", "setTimeout", "structuredClone",
    }
)  # fmt: skip

# Tiers that reached the candidate through the calling file's own imports.
#: Static .NET types a C# call names (`Task.FromResult()`), never a repo method's home.
_CSHARP_BCL_TYPES = frozenset(
    "Task ValueTask Math Console String Guid DateTime DateTimeOffset TimeSpan Enumerable Array"
    " Convert Path File Directory Environment Interlocked Volatile Debug Trace Activator Encoding"
    " Regex Thread Monitor Buffer BitConverter Uri Stopwatch GC Marshal Nullable Tuple"
    " ValueTuple Enum Object Int32 Int64 Double Decimal Boolean Char Delegate Expression"
    " ArgumentNullException ArgumentException ObjectDisposedException ImmutableArray Random"
    " TimeProvider Activity CancellationTokenSource".split()
)
#: Rust std types a `Type::f()` path names when the repo defines none of that name.
_RUST_STD_TYPES = frozenset(
    "File Path PathBuf HashMap HashSet BTreeMap BTreeSet Vec VecDeque BinaryHeap String Box Rc"
    " Arc Mutex RwLock Cell RefCell OnceCell Command Duration Instant SystemTime Option Result"
    " Cow OsString OsStr Ordering Wrapping NonNull PhantomData Weak Condvar Barrier".split()
)
#: Receivers that still name the caller's own class, though not classified "self".
_OWN_CLASS_HEADS = frozenset(
    {"self.class", "self.__class__", "type(self)", "this.constructor", "$self", "that", "_this"}
)
_RUBY_CONSTANT_RE = re.compile(r"(?:::)?(?:[A-Z]\w*::)*([A-Z]\w*)")
# Declarations that are no call target and no base, in any tier.
_NEVER_CALLED = frozenset({"property", "extension", "method_signature", "macro"})


# Languages whose receivers no binding analysis types: a declaration in the file does.
_DECLARED_TYPE_LANGS = frozenset(
    {"java", "csharp", "kotlin", "go", "swift", "scala", "cpp", "php", "rust", "ruby"}
)


# Wrappers whose type argument is what `x.m()` / `x->m()` calls on.
_WRAPPER_RE = re.compile(
    r"(?<![\w$.:])(?:\w+(?:::|\.))*(\w+)[ \t]*<[ \t]*(?:dyn[ \t]+)?"
    r"((?:[^<>;{}=\n]|<[^<>;{}\n]{0,100}>)*?)[ \t]*>"
)
#: Each wrapper's own API: `weak_ptr.expired()` is not the pointee's `expired`. Rust's
#: `Arc`/`Rc`/`Box` keep most of theirs as `Arc::f(&a)`, so `a.f()` is the pointee's.
_WRAPPER_API = {
    wrapper: frozenset(methods.split())
    for wrapper, methods in {
        "unique_ptr": "get release reset swap get_deleter",
        "shared_ptr": "get reset swap use_count unique owner_before owner_hash owner_equal",
        "weak_ptr": "lock expired use_count reset swap owner_before owner_hash owner_equal",
        "Arc": "clone as_ref borrow downcast to_owned",
        "Rc": "clone as_ref borrow downcast to_owned",
        "Box": "clone as_ref as_mut borrow borrow_mut downcast to_owned",
        "RefCell": "borrow borrow_mut try_borrow try_borrow_mut try_borrow_unguarded into_inner"
        " replace replace_with swap take get_mut as_ptr undo_leak clone",
        "Cell": "get set swap replace take into_inner get_mut as_ptr update as_slice_of_cells clone",
        "Mutex": "lock try_lock unlock into_inner get_mut is_poisoned clear_poison",
        "RwLock": "read write try_read try_write into_inner get_mut is_poisoned clear_poison",
        "Option": "is_some is_some_and is_none is_none_or as_ref as_mut as_pin_ref as_pin_mut"
        " as_slice as_mut_slice as_deref as_deref_mut expect unwrap unwrap_or unwrap_or_else"
        " unwrap_or_default unwrap_unchecked map map_or map_or_else inspect ok_or ok_or_else iter"
        " iter_mut and and_then filter or or_else xor insert get_or_insert get_or_insert_default"
        " get_or_insert_with take take_if replace zip zip_with unzip copied cloned transpose"
        " flatten clone isEmpty isDefined nonEmpty get getOrElse orElse orNull foreach flatMap"
        " fold exists forall contains toList filterNot collect",
        "Optional": "isPresent isEmpty get orElse orElseGet orElseThrow ifPresent ifPresentOrElse"
        " map flatMap filter or stream equals hashCode toString",
        "Lazy": "value isInitialized getValue force force_mut get get_mut into_value",
        "LazyLock": "force force_mut get get_mut",
        "OnceCell": "get set get_or_init get_or_try_init get_mut take into_inner try_insert wait"
        " clone",
        "OnceLock": "get set get_or_init get_or_try_init get_mut take into_inner try_insert wait"
        " clone",
        "Readonly": "",  # a TypeScript type: no methods of its own
    }.items()
}


def _wrappers_owning(method: str) -> frozenset[str]:
    """The wrappers not to unwrap for a call of `method`: it is their own."""
    return frozenset(w for w, api in _WRAPPER_API.items() if method in api)


_ARROW_LANGS = frozenset({"java", "kotlin", "csharp", "scala", "javascript", "typescript", "tsx"})
_CALLABLE_KINDS = frozenset({"function", "method"})
#: Languages that write the return type before the function's name, not after its parameters.
_TYPE_FIRST_LANGS = frozenset({"java", "csharp", "cpp", "c"})


# The patterns built around a name outnumber `re`'s own cache, which then recompiles
# them, and every other pattern, over and over.
_compiled = lru_cache(maxsize=4096)(re.compile)


def _line_hits(pattern: str, text: str, literal: str) -> Iterator[re.Match[str]]:
    """`finditer` for a pattern that needs `literal` and never matches across a newline:
    only the lines holding `literal` are tried."""
    found = _compiled(pattern)
    if not literal:
        yield from found.finditer(text)
        return
    at = text.find(literal)
    while at >= 0:
        end = text.find("\n", at)
        end = len(text) if end < 0 else end
        yield from found.finditer(text, text.rfind("\n", 0, at) + 1, end)
        at = text.find(literal, end)


@lru_cache(maxsize=1 << 16)  # asked of a candidate at every call of its name
def _modifiers(signature: str, name: str) -> tuple[str, str]:
    """(signature without annotations, the part of it before the name): a class's signature
    runs on into its body."""
    signature = re.sub(r"@[\w.]+(\([^()]*\))?", "", signature)
    return signature, re.split(rf"(?<![\w.]){re.escape(name)}(?![\w])|\{{", signature)[0]


def _scopes(sym: Symbol) -> set[str]:
    """The qualified names of `sym` and each of its enclosing scopes."""
    parts = sym.qualname.split(".")
    return {".".join(parts[:i]) for i in range(1, len(parts) + 1)}


def _declaration_re(lang: str, name: str) -> str:
    """What makes `name` a local of the function it is found in, typed or not."""
    h = re.escape(name.lstrip("$"))
    if lang == "php":
        return rf"\${h}(?![\w$])[ \t]*=(?![=>])|(?:\bas|=>)[ \t]*&?\${h}(?![\w$])"
    v = rf"(?<![\w$@.]){re.escape(name)}(?![\w$])"
    alts = [
        rf"\b(?:var|val|let|const|auto)\b[ \t*&]*(?:mut[ \t]+)?(?:[\w$]{{1,100}}[ \t]*,[ \t]*){{0,50}}{v}",
        rf"\b(?:var|val|let|const|auto)\b[ \t*&]*[(\[{{][^=;\n]{{0,500}}{v}",
        rf"\bfor\b[ \t]*\(?[^;\n=]{{0,500}}?{v}[^;\n=]{{0,500}}?\b(?:in|of)\b",
    ]
    if lang == "go":
        alts.append(rf"{v}(?:[ \t]*,[ \t]*\w+){{0,50}}[ \t]*:=")
    if lang in _ARROW_LANGS:
        alts.append(rf"{v}(?:[ \t]*,[ \t]*\w+){{0,50}}[ \t]*\)?[ \t]*(?:->|=>|<-)")
    if lang in ("python", "ruby"):
        alts.append(
            rf"(?m:^)[ \t]*(?:\w+[ \t]*,[ \t]*){{0,50}}{v}(?:[ \t]*,[ \t]*\w+){{0,50}}[ \t]*=(?!=)"
        )
        alts.append(rf"\bas[ \t]+{v}")
    return "|".join(alts)


# Shell names that are the system's unless a sourced script redefines them.
_SHELL_COMMANDS = frozenset(
    "apt awk basename cat cd chmod chown cp curl cut date diff dirname docker echo env exec "
    "exit export find git grep gzip head install kill kubectl ln ls make mkdir mktemp mv node "
    "npm pip printf ps pwd python python3 read rm rmdir sed sleep sort ssh stat sudo tail tar "
    "tee test touch tr trap uname uniq wait wc wget which xargs".split()
)
#: Rust prelude names callable bare: another file's `struct Some;` needs a `use` to be meant.
_RUST_PRELUDE_CALLS = frozenset({"Some", "Ok", "Err", "drop"})
_BLOCK_OR_LINE_RE = re.compile(r"/\*[\s\S]*?(?:\*/|(?P<open>\Z))|(?<![:\\])//[^\n]*")
_LINE_ONLY_RE = re.compile(r"(?<![:\\])//[^\n]*")
_BLOCK_OR_TEMPLATE_RE = re.compile(r"/\*[\s\S]*?(?:\*/|(?P<open>\Z))|`[^`]*`")
_TEMPLATE_RE = re.compile(r"`[^`]*`")


def _sub_comments(
    pattern: re.Pattern[str],
    rest: re.Pattern[str],
    repl: Callable[[re.Match[str]], str],
    text: str,
) -> str:
    """`pattern.sub(repl, text)`, where `pattern` has a `/*..*/` branch with an `open` group,
    reading each character once. No comment after an unclosed `/*` can be closed either,
    so what follows it is left to `rest`, the other branches, rather than searching for
    `*/` again from every later `/*`."""

    def one(m: re.Match[str]) -> str:
        if m["open"] is None:
            return repl(m)
        return "/*" + rest.sub(repl, m[0][2:])

    return pattern.sub(one, text)


_CS_NAMESPACE_RE = re.compile(r"^[ \t]*namespace[ \t]+([\w.]+)", re.M)


def _after_parens(text: str, start: int) -> str:
    """What follows the parenthesis group opening at `text[start]`; "" if it never closes."""
    depth = 0
    for i in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if not depth:
            return text[i + 1 :].lstrip()
    return ""


def _signature_lines(lines: list[str]) -> int:
    """How many of a function's lines its parameter list takes."""
    if "(" not in lines[0]:
        return 1
    text = "\n".join(lines)
    return text[: len(text) - len(_after_parens(text, text.index("(")))].rstrip().count("\n") + 1


def _return_type(lang: str, signature: str, name: str) -> str:
    """The type a signature says `name` returns, or "": not written, several, or qualified."""
    m = re.search(
        rf"(?<![\w$]){re.escape(name)}[ \t]*(?:[<\[][^()]{{0,200}}[>\]][ \t]*)?\(", signature
    )
    if not m:
        return ""
    if lang in _TYPE_FIRST_LANGS:
        found = re.search(r"(?<![\w.:])(\w+)(?:<[^()]*>)?[ \t\n*&?]+$", signature[: m.start()])
    else:
        rest = _after_parens(signature, m.end() - 1)
        # Go's several results: the first, `(*Context, *Engine)` or `(c *Context, ...)`.
        lead = r"(?:\((?:\w+[ \t]+)?)?\*?" if lang == "go" else r"(?::|->)[ \t]*[?&]?(?:mut[ \t]+)?"
        found = re.match(rf"{lead}(\w+)(?![\w.\\]|::|[ \t]*\|)", rest)
    return found[1] if found else ""


_RUST_UNWRAPPING_RE = re.compile(
    r"(?:\.(?:lock|unwrap|borrow|borrow_mut|as_ref|as_mut|expect)\((?:\"\"|'')?\)|\?|\.await)+$"
)


def _rust_opened(chain: str) -> set[str]:
    """The wrapper layers `.lock().unwrap()` or `?` takes off; the ones under them stay."""
    opened: set[str] = set()
    result = False  # `lock()` hands out a Result, which the next `unwrap` consumes
    for op in re.findall(r"\.(\w+)\(|(\?)", chain):
        name = op[0] or op[1]
        if name == "lock":
            opened.add("Mutex")
            result = True
        elif name in ("borrow", "borrow_mut"):
            opened.add("RefCell")
        elif name in ("unwrap", "expect", "?"):
            if not result:
                opened |= {"Option", "Optional"}
            result = False
    return opened


#: Languages where a bare name in a method may be a field of its class.
_IMPLICIT_FIELD_LANGS = frozenset({"java", "csharp", "kotlin", "swift", "scala", "cpp"})
_CONSTRUCTORS = frozenset({"__init__", "__construct", "constructor", "init", "new", "initialize"})


#: Words that precede a name in running code and declare nothing (`return app`, `with app:`).
_NOT_TYPES = frozenset(
    "mut let var val const auto final static range return yield in not with if and or await else elif while for case del assert raise throw go"
    " defer is as lambda typeof print echo nil null none None true false True False".split()
)


def _untemplated(name: str) -> str:
    """`SkipList<Key, Cmp>.Insert` -> `SkipList.Insert`."""
    n = 1
    while n:
        name, n = re.subn(r"<[^<>]*>", "", name)
    return name


def _blank_lines(lines: list[str], spans: Iterable[tuple[int, int]]) -> list[str]:
    """`lines` with the 1-based, inclusive `spans` emptied."""
    out = list(lines)
    for start, end in spans:
        out[start - 1 : end] = [""] * len(out[start - 1 : end])
    return out


def _std_group_names(imports: Iterable[str]) -> set[str]:
    """The names a grouped Rust `use std::{env, io::{self}}` binds: its details hold none."""
    found: set[str] = set()
    for raw in imports:
        if m := re.search(r"\buse\s+(?:::)?std::\{(.*)\}", raw, re.S):
            found.update(re.findall(r"\b(\w+)(?:::\{\s*self\b|(?=\s*(?:[,}]|$)))", m[1]))
    return found - {"self"}


def _owner_name(node: Record) -> str:
    """The simple name of the class (or module) that declares `node`; "" for a free one."""
    return _qualname_owner(str(node.get("qualname") or ""))


@lru_cache(maxsize=1 << 18)  # asked of every candidate at every call of its name
def _qualname_owner(qualname: str) -> str:
    parts = re.split(r"\.|::", qualname)
    return parts[-2] if len(parts) > 1 else ""


def _constructed_type(head: str) -> str:
    """The class a receiver expression visibly constructs: `new A<T>(x)`, `A{}`, `A.new`."""
    if head.startswith("(new "):  # PHP, Java: `(new A())->m()`
        head = head[1:-1]
        if re.fullmatch(r"new\s+[\w\\]+", head):  # PHP `(new A)`
            head += "()"
    flat, n = head, 1
    while n:  # empty every argument list, innermost first
        flat, n = re.subn(
            r"\((?:[^()]|\(\))+\)|\{(?:[^{}]|\{\})+\}", lambda m: m[0][0] + m[0][-1], flat
        )
    m = re.fullmatch(
        r"\(?(?:new\s+)?(?:\w+(?:\.|::))*?([A-Z]\w*)(?:<[^()]*>)?"
        r"(?:(?:\.|::)new(?:\(\))?|\(\)|\{\})\)?",
        flat,
    )
    return m[1] if m else ""


def _rust_owner(name: str) -> str:
    """`&'de mut Value` -> `Value`: the type whose methods `self.m()` can name."""
    return re.sub(r"^&\s*(?:'\w+\s+)?(?:mut\s+)?", "", name)


def _never_called(kind: str | None, lang: str | None, ctor: object) -> bool:
    # `new X()` is one call of the class `X`, not a split with its constructors.
    # A Go type is called (a conversion); a Rust or Scala type alias never is.
    return bool(ctor) or kind in _NEVER_CALLED or (kind == "type" and lang in ("rust", "scala"))


_JS_LANGS = ("javascript", "typescript", "tsx")
#: Languages whose functions read module- or package-level names.
_MODULE_SCOPE_LANGS = frozenset({"go", "python", "rust", "c", "cpp", "swift", "kotlin", "scala"})
#: How deep `x = a.f()` may need `a = b.g()` resolved first.
_MAX_RETURN_CHAIN = 8
#: JDK methods whose result is a JDK stream, view or string.
_JDK_PRODUCERS = frozenset(
    "stream parallelStream map filter flatMap sorted collect keySet entrySet values iterator"
    " toString getClass asList".split()
)
#: Rust kinds that define a type a `T::m()` path can name.
_RUST_TYPE_KINDS = frozenset({"struct", "enum", "trait", "type", "union"})
_GO_TYPE_KINDS = frozenset({"class", "struct", "interface", "type"})
IMPORT_RESOLUTION_KINDS = ("import_alias", "imported_symbol")
# File stems that stand for their directory (`pkg/__init__.py` is `pkg`).
PACKAGE_STEMS = frozenset({"__init__", "index", "mod", "lib"})


_GO_MAJOR_RE = re.compile(r"v\d+")
#: JS/TS globals whose methods are the runtime's (`JSON.parse`, `Promise.all`), never a repo class's.
_JS_GLOBALS = frozenset(
    "JSON Math Object Array Promise Reflect Date Number String Symbol Boolean BigInt Intl "
    "Map Set WeakMap WeakSet RegExp Error URL URLSearchParams Buffer console process "
    "globalThis window document navigator crypto performance Atomics Proxy".split()
)
#: Ruby core and stdlib constants; one the repository itself defines is checked first.
_RUBY_CORE_CLASSES = frozenset(
    "Array Class Exception File Hash IO Logger Module Mutex Object Proc Queue Range Regexp "
    "Set String Struct Thread Time Date Dir".split()
)
_RUBY_STDLIB_CONSTANTS = frozenset(
    "JSON YAML CSV ERB URI File Dir IO Time Date Math Kernel Process Digest Base64 "
    "SecureRandom FileUtils Marshal Logger Shellwords Zlib".split()
)
_RECEIVER_ROOT_RE = re.compile(r"(?:new\s+)?([A-Za-z_$][\w$]*)")


def _external_names(
    g: "Graph", parsed: dict[str, Any], files: Iterable[str]
) -> dict[str, set[str]]:
    """Per JS/TS or Go file, the names its imports of modules outside the repository bind."""
    # A package importing itself by name (`import {NetworkError} from 'ky'`) is not outside.
    own = _package_names(Path(g.root), files)
    external_specs: dict[str, set[str]] = defaultdict(set)
    for e in g.edges:
        if e["type"] == "IMPORTS" and str(e["dst"]).startswith("module:"):
            spec = str(e.get("target") or "")
            if spec not in own and not any(spec.startswith(f"{n}/") for n in own):
                external_specs[e["src"].split(":", 1)[1]].add(spec)
    names: dict[str, set[str]] = defaultdict(set)
    # (owner class, name) of every Java/Kotlin symbol: a static import of one is the repo's.
    jvm_defs = {
        (s.qualname.rpartition(".")[0].rpartition(".")[2], s.name)
        for pf in parsed.values()
        if pf.lang in ("java", "kotlin")
        for s in pf.symbols
    }
    # A Kotlin `fun T.name()` is imported as a top-level `name`.
    jvm_defs |= {
        ("", s.name)
        for pf in parsed.values()
        if pf.lang == "kotlin"
        for s in pf.symbols
        if re.search(rf"\bfun\b[^{{=(]*\.{re.escape(s.name)}\b", s.signature)
    }
    for rel, pf in parsed.items():
        if pf.lang == "go":
            # `encoding/json` binds `json`; `gopkg.in/yaml.v3` `yaml`; `.../cobra/v2` `cobra`;
            # `stdjson "encoding/json"` binds `stdjson`, and `_` or `.` bind no name.
            aliases = {i.module: i.alias for i in getattr(pf, "import_details", []) if i.alias}
            for spec in external_specs.get(rel, ()):
                if spec in aliases:
                    if aliases[spec] not in ("_", "."):
                        names[rel].add(aliases[spec])
                    continue
                parts = spec.split("/")
                leaf = (
                    parts[-2] if len(parts) > 1 and _GO_MAJOR_RE.fullmatch(parts[-1]) else parts[-1]
                )
                names[rel].add(leaf.split(".", 1)[0])
        if pf.lang == "python":
            names[rel] |= _python_external_names(pf, external_specs.get(rel, ()))
        if pf.lang in ("java", "kotlin"):
            # `import static com.google.common.truth.Truth.assertThat;` binds `assertThat`.
            for imp in getattr(pf, "import_details", []):
                if (
                    imp.name
                    and imp.name != "*"
                    and f"{imp.module}.{imp.name}" in external_specs.get(rel, ())
                    and (imp.module.rpartition(".")[2], imp.name) not in jvm_defs
                    and ("", imp.name) not in jvm_defs  # a Kotlin top-level function
                ):
                    names[rel].add(imp.alias or imp.name)
        if pf.lang not in ("javascript", "typescript", "tsx"):
            continue
        for imp in getattr(pf, "import_details", []):
            bound = imp.alias or (imp.name if imp.name not in (None, "*", "default") else None)
            if bound and imp.module in external_specs.get(rel, ()):
                names[rel].add(bound)
        names[rel] |= _required_names(Path(g.root) / rel, pf, external_specs.get(rel, ()))
    return names


_GO_DOT_IMPORT_RE = re.compile(r'(?:^|[\s(;])\.\s+["`]([^"`\n]+)["`]')
_CPP_USING_NAME_RE = re.compile(
    r"\busing\s+(?:namespace\s+)?(?:\w+::)*?(\w+)(?=\s*(?:;|::\w+\s*;))"
)


def _swift_module(path: str) -> str:
    """The SwiftPM target a file is in (`Sources/X/`, `Tests/X/`), else its directory."""
    found = re.match(r"(?:.*?/)?(?:Sources|Tests)/[^/]+/", path)
    return found[0] if found else path.rpartition("/")[0]


def _required_names(path: Path, pf: Any, external_specs: Iterable[str]) -> set[str]:
    """`const Client = require('pg')`: names a whole external module is bound to."""
    wanted = set(external_specs)
    if not wanted or not any("require" in r for r in pf.imports):
        return set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return {name for name, modules in cjs_requires(text).items() if wanted.intersection(modules)}


def _python_external_names(pf: Any, external_specs: Iterable[str]) -> set[str]:
    """The names a Python file's imports of modules outside the repository bind
    (`import urllib.request` binds `urllib`), less any it also binds, or defines, itself."""
    specs = set(external_specs)
    ext: set[str] = set()
    internal = {s_.name for s_ in pf.symbols}
    for imp in getattr(pf, "import_details", []):
        if not imp.module or imp.module.startswith(".") or not imp.name:
            continue
        whole = imp.name == imp.module  # `import a.b`, not `from a import b`
        bound = imp.alias or (imp.name.split(".")[0] if whole else imp.name)
        is_ext = imp.module in specs or f"{imp.module}.{imp.name}" in specs
        (ext if is_ext and imp.name != "*" else internal).add(bound)
    return ext - internal


_RUST_USE_HEAD_RE = re.compile(r"(?:pub(?:\([^)]*\))?\s+)?use\s+(?:::)?(\w+)")
_RUST_USE_ALIAS_RE = re.compile(r"\b([A-Za-z_]\w*)\s+as\s+([A-Za-z_]\w*)")


def _rust_use_module(prefix: str) -> str:
    """The module segment before an aliased name: `calc` in `use calc::x` and `calc::{y, x`."""
    if not prefix.endswith("::"):
        depth = 0
        for i in range(len(prefix) - 1, -1, -1):
            if prefix[i] == "}":
                depth += 1
            elif prefix[i] == "{":
                if not depth:
                    prefix = prefix[:i].rstrip()
                    break
                depth -= 1
    m = re.search(r"(?<!\w)(\w+)\s*::$", prefix)
    return m[1] if m else ""


def _rust_aliases(
    parsed: dict[str, Any],
) -> tuple[dict[str, dict[str, str]], dict[str, tuple[str, str, str]]]:
    """`use path::name as alias` renames: per file (alias -> name), and the crate's
    `pub use` re-exports (alias -> name, module), which other files and tests reach by the alias."""
    per_file: dict[str, dict[str, str]] = defaultdict(dict)
    public: dict[str, tuple[str, str, str]] = {}
    rust = [rel for rel, pf in parsed.items() if pf.lang == "rust"]
    # Only paths into this crate: `use serde_json::to_string as json` names no repo function.
    local = {"crate", "self", "super"} | {
        p for rel in rust for p in Path(rel).with_suffix("").parts
    }
    for rel in rust:
        for raw in parsed[rel].imports:
            head = _RUST_USE_HEAD_RE.match(raw)
            if head is None or head[1] not in local:
                continue
            for m in _RUST_USE_ALIAS_RE.finditer(raw):
                if m[1] not in ("self", "super", "crate") and m[2] != "_":
                    per_file[rel][m[2]] = m[1]
                    if raw.lstrip().startswith("pub"):
                        public.setdefault(m[2], (m[1], _rust_use_module(raw[: m.start()]), rel))
    return per_file, public


_JS_LITERAL_RE = re.compile(r"""(["'`])(?:\\.|(?!\1)[^\\\n])*\1""")


def _object_literals(text: str, names: Iterable[str]) -> Iterator[str]:
    """The own-level text of each object literal bound to one of `names` (`default` also
    covers `module.exports`): brackets and everything nested in them dropped."""
    text = _sub_comments(_BLOCK_OR_LINE_RE, _LINE_ONLY_RE, lambda m: "", text)
    text = _JS_LITERAL_RE.sub(r"\1\1", text)  # `label: "}"` closes nothing
    heads = [
        rf"\b(?:const|let|var)\s+{re.escape(n)}\s*(?::[^=;]+)?=|\bexports\.{re.escape(n)}\s*="
        for n in names
        if n != "default"
    ]
    if "default" in names:
        heads.append(r"\bexport\s+default\b|\bmodule\.exports\s*=")
    for m in re.finditer(rf"(?:{'|'.join(heads)})\s*(?:Object\.freeze\(\s*)?\{{", text):
        depth, own = 0, []
        for ch in text[m.end() :]:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                if not depth:
                    break
                depth -= 1
            elif not depth:
                own.append(ch)
        yield "".join(own)


@lru_cache(maxsize=256)  # asked again for every `head.x()` that may name the same literals
def _literal_bodies(text: str, names: frozenset[str]) -> tuple[str, ...]:
    return tuple(_object_literals(text, names))


@lru_cache(maxsize=256)
def _default_exports(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\bexport\s+default\s+([\w$]+)\s*;?\s*$", text, re.M))


def _in_module(path: str, module: str) -> bool:
    """Whether `path` is the file of Rust module `module`: `calc.rs` or `calc/mod.rs`."""
    p = Path(path)
    return (p.parent.name if p.stem == "mod" else p.stem) == module


def _package_names(root: Path, files: Iterable[str]) -> set[str]:
    """The `name` of every `package.json` in the repository."""
    return {
        n
        for _d, data in package_manifests(root, files)
        if isinstance(n := data.get("name"), str) and n
    }


def _jvm_package(path: str) -> str:
    """A Java/Kotlin file's package as a folder: `src/test/java/com/a/ATest.java` -> `com/a`."""
    folder = path.replace("\\", "/").rpartition("/")[0]
    return re.sub(r"^(?:.*?/)?(?:java|kotlin)/", "", folder)


class _AllExcept:
    """A container holding every symbol id but the excluded ones."""

    __slots__ = ("excluded",)

    def __init__(self, excluded: set[str]) -> None:
        self.excluded = excluded

    def __contains__(self, item: object) -> bool:
        return item not in self.excluded


class _FreeNames:
    """What a bare call can name: everything in `pool` that is not a type's method."""

    __slots__ = ("methods", "pool")

    def __init__(self, pool: Container[str], methods: set[str]) -> None:
        self.pool, self.methods = pool, methods

    def __contains__(self, item: object) -> bool:
        return item not in self.methods and item in self.pool


def _module_leaves(target: str) -> set[str]:
    """Last-segment names an import target can be referred to by.

    `pkg.store` -> {"store"}; `./store.js` -> {"store"}; a Go path
    `example.com/m/cache` -> {"cache"}.
    """
    seg = target.strip().rstrip("/").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lstrip(".")
    return {x for x in (seg.split(".")[0], seg.rsplit(".", 1)[-1], seg.rsplit("::", 1)[-1]) if x}


def _home_names(node: Record) -> set[str]:
    """Names a receiver could use for the module/type a candidate lives in."""
    path = node.get("path", "")
    stem = Path(path).stem
    names = {stem}
    if stem in PACKAGE_STEMS or node.get("lang") == "go":
        names.add(path.rpartition("/")[0].rsplit("/", 1)[-1])
    owner = node.get("qualname", "").rpartition(".")[0]
    if owner:
        names.add(owner.rsplit(".", 1)[-1])
        # Kotlin's `fun Foo.Companion.x()` is written `Foo.x()`.
        names.add(owner.removesuffix(".Companion").rsplit(".", 1)[-1])
    return names


# Base names too common to link by a repo-wide name match (language roots,
# Django's Model, React's Component). Only the global fallback tier is blocked;
# same-file and imported bases still link.
COMMON_STDLIB_BASES = frozenset(
    {
        "object",
        "Object",
        "Exception",
        "BaseException",
        "Error",
        "StandardError",
        "Throwable",
        "Record",
        "Any",
        "Interface",
        "Model",
        "Component",
        "Base",
    }
)


class GraphLimitExceeded(RuntimeError):
    """Raised when the graph exceeds a configured resource limit."""


class CleanTexts:
    """Texts the secret scan found nothing in, by digest.

    Keyed by the exact text, so a build can never skip scanning text it has not
    seen. `digests` holds what this build met; `known` what an earlier one did.
    """

    def __init__(self, known: Iterable[str] = ()) -> None:
        self.known = frozenset(known)
        self.digests: set[str] = set()

    @staticmethod
    def _digest(kind: str, text: str) -> str:
        raw = f"{kind}\0{text}".encode("utf8", "surrogatepass")
        return hashlib.blake2b(raw, digest_size=16).hexdigest()

    def add(self, kind: str, text: str) -> None:
        self.digests.add(self._digest(kind, text))

    def knows(self, kind: str, text: str) -> bool:
        if not self.known:
            return False
        digest = self._digest(kind, text)
        if digest in self.known:
            self.digests.add(digest)
            return True
        return False


class Graph:
    def __init__(
        self,
        root: Path,
        name: str,
        max_files: int = 0,
        max_call_candidates: int = DEFAULT_MAX_CALL_CANDIDATES,
        max_edges: int = 0,
        limit_policy: str | None = None,
        max_memory_mb: float = 0.0,
        max_build_seconds: float = 0.0,
    ):
        self.root, self.name = root, name
        self.max_files = max_files
        self.max_edges = max_edges
        self.limit_policy = limit_policy
        self.max_memory_mb = max_memory_mb
        self.max_build_seconds = max_build_seconds
        self.start_time = time.monotonic()
        # Wall clock before any source is read: index-status hashes every file
        # touched after it, whatever later rewrites the manifest (`map`, `embed`).
        self.started_at = time.time()
        self.bytes_indexed: int = 0
        # Which resource limits bound this build, and by how much. Recorded under
        # every policy, so a partial index always says it is partial.
        self.limits_hit: dict[str, Any] = {}
        # The fan-out limit this graph was resolved under, for manifest.json (#245).
        self.max_call_candidates = max_call_candidates
        self.config: BuildConfig | None = None
        # The discovery filters used, persisted in index.state.json so a
        # freshness check does not report excluded files as newly added.
        self.include_globs: list[str] | None = None
        self.exclude_globs: list[str] | None = None
        # --max-bytes, for index.state.json: index-status re-applies both caps,
        # or a capped index reads as stale forever.
        self.max_bytes = 0
        # The remote a `repo2graph github` build came from; manifest `source_remote`.
        self.source_remote: str | None = None
        self.nodes: dict[str, Record] = {}
        self.edges: list[Record] = []
        self._edge_seen: set[tuple[Any, ...]] = set()
        self.stats: Counter[str] = Counter()
        # {relative path: sha256 of the indexed bytes}, for index.state.json.
        self.file_hashes: dict[str, str] = {}
        # {relative path: cache entry}, for parse.cache.json; every build fills it.
        self.parse_cache: dict[str, Record] = {}
        # The texts the secret scan found nothing in.
        self.clean_texts = CleanTexts()
        # {relative path: language} of the parsed files redaction found a secret in.
        self.secret_files: dict[str, str] = {}
        # Incremental builds only: {"cached": n, "reparsed": m}. Kept out of
        # `stats` so incremental artifacts stay byte-identical to a full build's.
        self.incremental: dict[str, int] | None = None
        self._warned_large = False
        self._limits_announced: set[str] = set()
        self.build_id: str | None = None

    def _check_memory_and_duration(self) -> None:
        if (
            self.max_build_seconds > 0
            and (time.monotonic() - self.start_time) > self.max_build_seconds
        ):
            if self.limit_policy == "fail":
                raise GraphLimitExceeded(
                    f"Build duration limit exceeded: reached {time.monotonic() - self.start_time:.1f}s "
                    f"(max_build_seconds={self.max_build_seconds}). Use --max-build-seconds to increase."
                )
            self.limits_hit["build_duration_exceeded"] = round(
                time.monotonic() - self.start_time, 2
            )
            self._note_limit(
                "build_duration",
                f"repo2graph: warning: build duration ceiling reached at {self.max_build_seconds}s; "
                f"further elements are dropped and the graph is partial",
            )
        if self.max_memory_mb > 0:
            est_mb = (
                len(self.nodes) * 500 + len(self.edges) * 200 + getattr(self, "bytes_indexed", 0)
            ) / 1_000_000
            if est_mb >= self.max_memory_mb:
                if self.limit_policy == "fail":
                    raise GraphLimitExceeded(
                        f"Graph memory limit exceeded: estimated {est_mb:.1f} MB "
                        f"(max_memory_mb={self.max_memory_mb}). Use --max-memory-mb to increase."
                    )
                self.limits_hit["memory_dropped"] = self.limits_hit.get("memory_dropped", 0) + 1
                self._note_limit(
                    "memory",
                    f"repo2graph: warning: memory ceiling reached at {self.max_memory_mb} MB; "
                    f"further elements are dropped and the graph is partial",
                )

    def add_node(self, nid: str, **attrs: Any) -> str:
        self._check_memory_and_duration()
        if "build_duration_exceeded" in self.limits_hit or "memory_dropped" in self.limits_hit:
            return nid
        if nid in self.nodes:
            # Preserve legitimate 0 and False values on re-add:
            self.nodes[nid].update(
                {
                    k: v
                    for k, v in attrs.items()
                    if v is not None
                    and v != ""
                    and (not isinstance(v, (list, tuple)) or len(v) > 0)
                }
            )
        else:
            max_nodes = getattr(self.config, "max_nodes", 0) if self.config else 0
            if max_nodes > 0 and len(self.nodes) >= max_nodes:
                if self.limit_policy == "fail" or self.limit_policy is None:
                    raise GraphLimitExceeded(
                        f"Graph node limit exceeded: graph reached {len(self.nodes)} nodes (max_nodes={max_nodes}). "
                        "Use --max-nodes to increase the limit or filter with --include/--exclude."
                    )
                self.limits_hit["nodes_dropped"] = self.limits_hit.get("nodes_dropped", 0) + 1
                self._note_limit(
                    "nodes",
                    f"repo2graph: warning: node ceiling reached at {max_nodes} nodes; "
                    f"further nodes are dropped and the graph is partial",
                )
                return nid
            self.nodes[nid] = dict(id=nid, **attrs)
        self._warn_if_large()
        return nid

    def add_edge(self, src: str, dst: str, etype: str, **attrs: Any) -> None:
        key = (src, dst, etype)
        if key in self._edge_seen:
            return
        # Recorded before the ceiling test ("already decided"), so `edges_dropped`
        # counts distinct dropped edges, not attempts.
        self._edge_seen.add(key)
        self._check_memory_and_duration()
        if "build_duration_exceeded" in self.limits_hit or "memory_dropped" in self.limits_hit:
            return
        if self.max_edges > 0 and len(self.edges) >= self.max_edges:
            if self.limit_policy == "fail":
                raise GraphLimitExceeded(
                    f"Graph edge limit exceeded: graph reached {len(self.edges)} edges (max_edges={self.max_edges}). "
                    "Use --max-edges to increase the limit or filter with --include/--exclude."
                )
            self.limits_hit["edges_dropped"] = self.limits_hit.get("edges_dropped", 0) + 1
            self._note_limit(
                "edges",
                f"repo2graph: warning: edge ceiling reached at {self.max_edges} edges; "
                f"further edges are dropped and the graph is partial",
            )
            return
        # The one chokepoint: every edge gets the standard trust metadata.
        self.edges.append(normalize_edge(dict(src=src, dst=dst, type=etype, **attrs)))
        self.stats[f"edge:{etype}"] += 1
        self._warn_if_large()

    def _note_limit(self, which: str, message: str) -> None:
        """Announce a limit once per build, the first time it binds, under `warn`."""
        # No policy given means the default, `warn`.
        if (self.limit_policy or DEFAULT_LIMIT_POLICY) != "warn":
            return
        if which in self._limits_announced:
            return
        self._limits_announced.add(which)
        diagnostic(message)
        try:
            from .events import emit

            emit("resource_limit_reached", level="warning", limit=which)
        except Exception:  # noqa: BLE001 - resilience boundary: event emission failure
            pass

    def _warn_if_large(self) -> None:
        if self._warned_large:
            return
        if (
            len(self.nodes) > LARGE_GRAPH_WARN_THRESHOLD
            or len(self.edges) > LARGE_GRAPH_WARN_THRESHOLD
        ):
            self._warned_large = True
            msg = (
                f"repo2graph: warning: graph has grown past {LARGE_GRAPH_WARN_THRESHOLD} "
                f"nodes/edges ({len(self.nodes)} nodes, {len(self.edges)} edges)"
            )
            if self.max_files > 0:
                msg += f" (max_files={self.max_files})."
            else:
                msg += (
                    " with no size limit set; pass --max-files (CLI) or max_files= (build())"
                    " to bound memory use."
                )
            diagnostic(msg)


# ---------- parsing ----------
# The longest UTF-8 sequence is four bytes, so at most three bytes of one can be
# left dangling at the end of a slice cut at an arbitrary byte offset.
_UTF8_MAX_SEQ = 4


def _incomplete_utf8_tail(buf: bytes) -> int:
    """Length of the *truncated* UTF-8 sequence at the end of `buf`, else 0.

    The caller carries those bytes into the next slice, so a character that
    straddles a slice boundary does not make both slices undecodable. Only a
    genuinely truncated sequence counts: a complete character, a stray
    continuation byte and a never-lead byte (0xF8..0xFF) all return 0, so
    invalid bytes are still reported rather than carried forever.
    """
    for back in range(1, _UTF8_MAX_SEQ):
        if back > len(buf):
            return 0
        b = buf[-back]
        if b < 0x80:
            return 0  # ASCII: nothing is dangling
        if b < 0xC0:
            continue  # continuation byte: its lead byte is further back
        need = 2 if b < 0xE0 else 3 if b < 0xF0 else 4 if b < 0xF8 else 0
        return back if need > back else 0
    return 0


def _chunk_and_parse(
    rel: str, abspath: Path, lang: str | None, config: BuildConfig, size: int
) -> ReadResult:
    chunk_size = config.max_file_bytes
    # One list per parsed slice: keys are only unique within a slice.
    slice_symbols: list[list[Symbol]] = []
    all_imports = []
    total_parse_errors = 0
    used_cpp = False
    has_secrets = False
    undecodable_slices = 0
    grammar_unavailable = False
    # `.h` (#377) and `.m` (#398) are settled from the first decodable slice,
    # which holds any real header's preamble.
    sniff_header = (lang, abspath.suffix.lower()) in (("c", ".h"), ("objc", ".m"))

    line_offset = 0
    # Streamed, never accumulated: this path exists to bound memory.
    hasher = hashlib.sha256()
    total_bytes = 0
    newlines = 0
    # Bytes of a character that ran off the end of the previous slice: at most
    # three, never a newline, so `line_offset` is unaffected.
    carry = b""
    eof = False

    with _safe_open(abspath) as f:
        while not eof:
            # Short by the carry, so each parsed slice is chunk_size bytes;
            # max(1, ...) keeps a tiny chunk_size making progress.
            chunk = f.read(max(1, chunk_size - len(carry)))
            if chunk:
                hasher.update(chunk)
                total_bytes += len(chunk)
                newlines += chunk.count(b"\n")
            else:
                eof = True
            buf, carry = carry + chunk, b""
            if not eof:
                tail = _incomplete_utf8_tail(buf)
                if tail:
                    buf, carry = buf[:-tail], buf[-tail:]
            # At EOF a dangling sequence is truly truncated and is reported below.
            if not buf:
                continue

            try:
                buf.decode("utf-8")
            except UnicodeDecodeError:
                # Counted so a file that loses slices is visible in stats.json.
                undecodable_slices += 1
                line_offset += buf.count(b"\n")
                continue

            if sniff_header:
                lang = refine_lang(lang, abspath.suffix.lower(), buf)[0]
                sniff_header = False

            pf = (
                parse_source(
                    buf,
                    lang,
                    filepath=None,
                    refs=config.reference_edges,
                    frameworks=config.framework_edges,
                    redact=config.secret_policy in REDACTING_POLICIES,
                )
                if lang
                else None
            )
            if pf is None:
                line_offset += buf.count(b"\n")
                continue

            for sym in pf.symbols:
                sym.start_line += line_offset
                sym.end_line += line_offset
                if sym.name_line:
                    sym.name_line += line_offset
            slice_symbols.append(pf.symbols)

            all_imports.extend(pf.imports)
            total_parse_errors += pf.parse_errors
            if pf.used_cpp:
                used_cpp = True
            has_secrets = has_secrets or pf.has_secrets
            # Carried out so `build`'s total-failure guard sees chunked files too.
            if pf.grammar_unavailable:
                grammar_unavailable = True

            line_offset += buf.count(b"\n")

    # `(name, start_line)` -> the global key the winning definition was given; a
    # skipped duplicate must still rekey, or its children lose their parent.
    seen: dict[tuple[str, int], str] = {}
    deduped_symbols = []
    # Re-key across the whole file with `parse_source`'s `@L<line>` scheme.
    used_keys: set[str] = set()

    for symbols in slice_symbols:
        # slice-local key -> global key. Per slice: a child's empty `parent_key`
        # must follow its own slice's same-named parent.
        rekeyed: dict[str, str] = {}
        for sym in symbols:
            old_key = symbol_key(sym)
            old_parent = symbol_parent_key(sym)
            seen_key = (sym.name, sym.start_line)
            if seen_key in seen:
                rekeyed[old_key] = seen[seen_key]
                continue

            sym.key = disambiguate_key(sym.qualname, sym.start_line, used_keys)
            new_key = symbol_key(sym)
            seen[seen_key] = new_key
            rekeyed[old_key] = new_key
            if old_parent is not None:
                new_parent = rekeyed.get(old_parent, old_parent)
                sym.parent_key = "" if new_parent == sym.parent else new_parent

            deduped_symbols.append(sym)

    # `lang` is None for a large file no grammar claims; "" as in `_abandoned`.
    pf = ChunkedParsedFile(
        lang=lang or "",
        symbols=deduped_symbols,
        imports=sorted(set(all_imports)),
        parse_errors=total_parse_errors,
        used_cpp=used_cpp,
        is_chunked=True,
        has_secrets=has_secrets,
        undecodable_slices=undecodable_slices,
        grammar_unavailable=grammar_unavailable,
    )

    return rel, lang, (total_bytes, newlines + 1, pf, hasher.hexdigest())


def _safe_read_bytes(path: Path) -> bytes:
    """Read file bytes, refusing a symlinked final component where O_NOFOLLOW exists.

    Guards the race where a discovered file is swapped for a symlink to a
    sensitive one before it is opened. Windows has no O_NOFOLLOW.
    """
    with _safe_open(path) as fh:
        return fh.read()


def _reread_as_parsed(g: Graph, root: Path) -> Callable[[Path], bytes]:
    """A reader that refuses a file whose bytes no longer match the hash this
    build recorded for it, so a second read never publishes facts about
    content the manifest does not describe."""

    def read(path: Path) -> bytes:
        rel = path.relative_to(root).as_posix()
        try:
            raw = _safe_read_bytes(path)
        except OSError as exc:
            g.stats["files_changed_during_build"] += 1
            raise ParseError(f"{rel} could not be read: {exc}") from exc
        known = g.file_hashes.get(rel)
        if known is not None and hashlib.sha256(raw).hexdigest() != known:
            g.stats["files_changed_during_build"] += 1
            raise OSError(f"{rel} changed since it was parsed")
        return raw

    return read


def _safe_open(path: Path, mode: str = "rb") -> IO[bytes]:
    """Open a file with O_NOFOLLOW where supported (see `_safe_read_bytes`).

    `fd` is closed by hand only while it is still ours: once `os.fdopen`
    succeeds it owns the descriptor, and a second close could hit a number a
    concurrent thread has since reused.
    """
    o_nofollow = getattr(os, "O_NOFOLLOW", None)
    if o_nofollow is not None:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | o_nofollow
        fd = os.open(path, flags)
        try:
            return os.fdopen(fd, mode)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    return open(path, mode)


#: `--secret-policy` values under which no secret may be stored.
REDACTING_POLICIES = ("redact-match", "exclude-file")


def _redact_metadata(text: str, g: Graph) -> str:
    """Redact secrets in a signature or docstring before it enters the graph.

    These fields reach every export without the chunk-body scan, so this is the
    one place that covers them. `warn-only` and `off` leave the text alone.
    """
    if not text or g.clean_texts.knows("metadata", text):
        return text
    policy = getattr(getattr(g, "config", None), "secret_policy", "redact-match")
    if policy not in REDACTING_POLICIES:
        return text
    from .security import redact_content

    redacted = redact_content(text, policy="redact-match")[0]
    # Counted from the text: the parser, or an earlier build, already redacted some.
    n = redacted.count("[REDACTED:")
    if n:
        g.stats["redacted_secret_metadata"] += n
    else:
        g.clean_texts.add("metadata", text)
    return redacted


def _read_and_parse(item: tuple[str, Path, str | None, BuildConfig | None]) -> ReadResult:
    """Read one file and parse it if it is code.

    Top level and picklable, for the process pool. The digest is taken here
    because this is the only place that holds the bytes.
    """
    rel, abspath, lang, config = item
    config = config or BuildConfig()

    try:
        st = abspath.lstat()
        size = st.st_size
        if size > config.max_file_bytes and config.chunk_large_files and lang not in EMBEDDED_LANGS:
            return _chunk_and_parse(rel, abspath, lang, config, size)
    except OSError:
        pass

    try:
        raw = _safe_read_bytes(abspath)
    except OSError:
        return rel, lang, None
    lang, code = refine_lang(lang, abspath.suffix.lower(), raw)
    policy = config.parse_policy
    pf = None
    try:
        pf = (
            parse_source(
                code,
                lang,
                filepath=abspath,
                refs=config.reference_edges,
                frameworks=config.framework_edges,
                redact=config.secret_policy in REDACTING_POLICIES,
            )
            if lang
            else None
        )
    except Exception as exc:
        if policy == "strict":
            raise ParseError(
                f"Strict parse policy: failed to parse '{rel}' as {lang}: {exc}"
            ) from exc
        # Counted and warned like a crashed worker, not dropped in silence.
        pf = ParsedFile(lang=lang or "", symbols=[], imports=[], parse_skipped=CRASH)

    if pf is not None and pf.parse_errors > 0:
        if policy == "strict":
            raise ParseError(
                f"Strict parse policy: '{rel}' produced {pf.parse_errors} syntax error(s) under language '{lang}'"
            )
        if policy == "warn":
            diagnostic(
                f"repo2graph: warning: '{rel}' produced {pf.parse_errors} syntax error(s) ({lang})"
            )

    return rel, lang, (len(raw), raw.count(b"\n") + 1, pf, hashlib.sha256(raw).hexdigest())


# Languages where a bare call inside a method is a call on the implicit
# `this` (`g()` inside `A.g` is `this.g()`). Elsewhere (Python, JS, Go, Rust,
# PHP) a bare call inside a method names a free function, never the method.
IMPLICIT_THIS_LANGS = frozenset({"java", "csharp", "kotlin", "swift", "scala", "cpp", "ruby"})


def _last_segment(name: str) -> str:
    """`pkg.mod.Base` / `ns::Base` / `Base<T>` -> `Base`."""
    return name.rsplit(".", 1)[-1].rsplit("::", 1)[-1].split("<", 1)[0].split("[", 1)[0].strip()


def parse_incremental(
    files: Iterable[tuple[str, Path]],
    jobs: int,
    cache: dict[str, Record],
    counts: dict[str, int],
    config: BuildConfig | None = None,
    hits: dict[str, Record] | None = None,
) -> list[ReadResult]:
    """Read every file, but re-parse only the ones whose bytes changed.

    A `ParsedFile` is a pure function of a file's bytes and language, so reuse
    on a matching sha256 is exact; everything downstream is recomputed by
    `build()`, keeping an incremental build byte-identical to a full one.

    Args:
        files: The `(relpath, abspath)` pairs discovery produced, in order.
        jobs: Parser process count, passed through to `parse_all`.
        cache: `{relpath: entry}` loaded from a previous build's parse cache.
        counts: Mutated in place with "cached" and "reparsed" tallies.
        config: BuildConfig
        hits: Mutated in place with the cache entries that were used.

    Returns:
        The same list of `(rel, lang, read)` tuples `parse_all` returns, in
        discovery order, so the build loop cannot tell the two apart.
    """
    file_list = list(files)
    results: dict[str, ReadResult] = {}
    order: list[str] = []
    stale: list[tuple[str, Path]] = []

    for rel, abspath in file_list:
        order.append(rel)
        ext = abspath.suffix.lower()
        lang = EXT_LANG.get(ext)
        try:
            raw = _safe_read_bytes(abspath)
        except OSError:
            results[rel] = (rel, lang, None)
            continue
        lang = refine_lang(lang, ext, raw)[0]
        digest = hashlib.sha256(raw).hexdigest()
        entry = cache.get(rel)
        read = None
        # The language must match too: a renamed extension keeps the hash.
        if (
            isinstance(entry, dict)
            and entry.get("sha256") == digest
            and entry.get("lang") == (lang or "")
        ):
            read = entry_read(entry)
        if read is None:
            stale.append((rel, abspath))
        else:
            results[rel] = (rel, lang, read)
            counts["cached"] = counts.get("cached", 0) + 1
            if hits is not None and entry is not None:
                hits[rel] = entry
    counts["reparsed"] = len(stale)
    for rel, lang, read in parse_all(stale, jobs, config=config):
        results[rel] = (rel, lang, read)
    return [results[rel] for rel in order]


def resolve_jobs(jobs: int) -> int:
    """0 means one worker per core, capped so the parent keeps up with results."""
    if jobs > 0:
        return jobs
    return max(1, min(os.cpu_count() or 1, 8))


# Win32 std handle slots: os.dup2 rewrites the CRT fd table but not these, so
# `silence_worker_io` repoints them too.
_STD_INPUT_HANDLE = 0xFFFFFFF6  # (DWORD)-10
_STD_OUTPUT_HANDLE = 0xFFFFFFF5  # (DWORD)-11


def silence_worker_io(watch: Any = None) -> None:
    """Detach a parse worker from the stdin/stdout it inherited (#90).

    The pool initializer. Under `repo2graph-mcp`, fd 0/1 are the client's
    JSON-RPC pipes, and a worker reading fd 0 would consume the client's
    requests. `os.dup2` onto devnull (not a `sys.stdout` swap) also covers
    C-level writes. Best effort and never raises: a raising initializer breaks
    the pool. `watch` is parsepool's shared slot array (#81).
    """
    if watch is not None:
        claim_slot(watch)
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
    except OSError:
        return
    try:
        for fd in (0, 1):
            try:
                os.dup2(devnull, fd)
            except OSError:
                pass
    finally:
        if devnull > 2:
            try:
                os.close(devnull)
            except OSError:
                pass
    for name, fd, mode in (("stdin", 0, "r"), ("stdout", 1, "w")):
        try:
            setattr(sys, name, open(fd, mode, closefd=False))
        except OSError:
            pass
    if sys.platform == "win32":
        try:
            import ctypes
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            kernel32.SetStdHandle.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            kernel32.SetStdHandle.restype = ctypes.c_int
            kernel32.SetStdHandle(_STD_INPUT_HANDLE, msvcrt.get_osfhandle(0))
            kernel32.SetStdHandle(_STD_OUTPUT_HANDLE, msvcrt.get_osfhandle(1))
        except (AttributeError, OSError, ValueError):
            pass


def parse_all(
    files: Iterable[tuple[str, Path]], jobs: int, config: BuildConfig | None = None
) -> list[ReadResult]:
    """Read and parse every file, in discovery order, across `jobs` processes.

    Order is preserved, so output is identical to a serial run. Workers are
    supervised (parsepool.py, #81): a parse over `config.parse_timeout` or one
    that kills its worker is skipped and counted. A serial build still sends
    files over INPROCESS_MAX_BYTES to a worker, unless `parse_timeout=0`.
    """
    jobs = resolve_jobs(jobs)
    timeout = PARSE_TIMEOUT_S if config is None else config.parse_timeout
    items = [(rel, abspath, EXT_LANG.get(abspath.suffix.lower()), config) for rel, abspath in files]
    if jobs > 1 and len(items) >= PARALLEL_MIN_FILES:
        pooled = list(range(len(items)))
    elif timeout > 0:
        # The Swift grammar takes cubic time on unclosed nested comments: 2 KB runs
        # for seconds, 16 KB for over an hour, so no Swift file is small enough.
        pooled = [
            i
            for i, (_, abspath, lang, _) in enumerate(items)
            if lang == "swift" or _size(abspath) > INPROCESS_MAX_BYTES
        ]
    else:
        pooled = []  # no budget to enforce: a serial build stays in-process
    results: list[Any] = [None] * len(items)
    if pooled:
        try:
            outcomes = supervised_map(
                _read_and_parse,
                [items[i] for i in pooled],
                min(jobs, len(pooled)),
                timeout,
                silence_worker_io,
            )
            for i, outcome in zip(pooled, outcomes, strict=True):
                results[i] = _settle(items[i], outcome, timeout)
        except ParseError:
            # A strict-policy failure, not a broken pool: do not re-parse serially.
            raise
        except Exception as exc:  # noqa: BLE001 - resilience boundary: process pool execution failure falls back to serial
            from .events import reraise_if_debug

            reraise_if_debug(exc)
            # Pool unavailable or broken: parse in-process, where the budget can
            # only discard a slow parse afterwards, not stop it.
            diagnostic(
                f"repo2graph: warning: parse workers unavailable ({type(exc).__name__}); "
                "parsing in-process, where the per-file parse budget cannot interrupt a parse"
            )
            results = [None] * len(items)
    for i, item in enumerate(results):
        if item is None:
            started = time.thread_time()  # CPU, as the workers count it
            res = _read_and_parse(items[i])
            results[i] = _settle(items[i], (res, time.thread_time() - started), timeout)
    if config is not None and config.parse_policy == "strict":
        for rel, _lang, read in results:
            if read is not None and read[2] is not None and read[2].parse_skipped:
                raise ParseError(
                    f"Strict parse policy: {_skip_reason(read[2], timeout)} on '{rel}'"
                )
    return results


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def _settle(
    item: tuple[str, Path, str | None, BuildConfig | None],
    outcome: tuple[ReadResult, float] | str,
    timeout: float,
) -> ReadResult:
    """`parse_all`'s result for one file, from what its parse came back with.

    `outcome` is `(result, CPU seconds)` or parsepool's TIMEOUT / CRASH marker. A
    parse that finished but over budget is discarded the same as one that had
    to be killed, so where the deadline is noticed never changes the output.
    """
    if isinstance(outcome, str):
        # The only strings parsepool returns are its TIMEOUT / CRASH markers.
        return _abandoned(item, outcome)
    res, elapsed = outcome
    rel, lang, read = res
    if timeout > 0 and elapsed > timeout and read is not None and read[2] is not None:
        skipped = ParsedFile(lang=read[2].lang, symbols=[], imports=[], parse_skipped=TIMEOUT)
        return rel, lang, (read[0], read[1], skipped, read[3])
    return res


def _abandoned(item: tuple[str, Path, str | None, BuildConfig | None], reason: str) -> ReadResult:
    """The result for a file whose worker was killed or died under it (#81).

    Re-read so size, line count and digest match what a finished parse reports.
    """
    rel, abspath, lang, config = item
    block = getattr(config, "max_file_bytes", 0) or 1_500_000
    hasher = hashlib.sha256()
    size = newlines = 0
    head = b""
    try:
        with _safe_open(abspath) as fh:
            while chunk := fh.read(block):
                head = head or chunk
                hasher.update(chunk)
                size += len(chunk)
                newlines += chunk.count(b"\n")
    except OSError:
        return rel, lang, None
    lang = refine_lang(lang, abspath.suffix.lower(), head)[0]
    pf = ParsedFile(lang=lang or "", symbols=[], imports=[], parse_skipped=reason)
    return rel, lang, (size, newlines + 1, pf, hasher.hexdigest())


def _skip_reason(pf: ParsedFile, timeout: float) -> str:
    if pf.parse_skipped == TIMEOUT:
        return f"parse exceeded the {timeout:g}s budget (--parse-timeout)"
    return "parse crashed or exhausted its worker's memory"


def byte_budget_prefix(
    files: Sequence[tuple[str, Path]], budget: int
) -> tuple[list[tuple[str, Path]], int, int]:
    """(the leading files whose cumulative size fits in `budget` bytes, their
    total, the size of the first file that did not fit or 0).

    Stops at the first file that does not fit rather than skipping it, so the
    selection is always a reproducible prefix of the discovery order. Shared
    with index-status, which re-applies the cap the build recorded.
    """
    kept = []
    used = 0
    for rel, absolute in files:
        try:
            size = absolute.stat().st_size
        except OSError:
            # Left for the normal path to record as unreadable.
            kept.append((rel, absolute))
            continue
        if used + size > budget:
            return kept, used, size
        used += size
        kept.append((rel, absolute))
    return kept, used, 0


def _within_byte_budget(
    files: Sequence[tuple[str, Path]], budget: int, g: "Graph"
) -> list[tuple[str, Path]]:
    """`byte_budget_prefix`, recording the cut on `g` (or raising under "fail")."""
    kept, used, size = byte_budget_prefix(files, budget)
    if len(kept) < len(files):
        if g.limit_policy == "fail":
            raise GraphLimitExceeded(
                f"Graph byte budget exceeded: {used + size} > {budget} bytes (max_bytes={budget}). "
                "Use --max-bytes to increase the limit or filter with --include/--exclude."
            )
        dropped = len(files) - len(kept)
        g.limits_hit["files_dropped_over_max_bytes"] = dropped
        g._note_limit(
            "bytes",
            f"repo2graph: warning: byte budget reached at {used} of {budget} bytes; "
            f"{dropped} discovered file(s) were not indexed and the graph is partial",
        )
    g.stats["bytes_indexed"] = used
    return kept


def _symbol_finder(symbols: list[Symbol]) -> Callable[[str, str | None, int], Symbol | None]:
    """Look a symbol up by (name, parent, start line), falling back to the enclosing one."""
    by_full: dict[tuple[str, str | None, int], Symbol] = {}
    by_name: dict[tuple[str, str | None], list[Symbol]] = defaultdict(list)
    for s in symbols:
        by_full[(s.name, s.parent, s.start_line)] = s
        by_name[(s.name, s.parent)].append(s)

    def find(name: str, parent: str | None, line: int) -> Symbol | None:
        if (name, parent, line) in by_full:
            return by_full[(name, parent, line)]
        cands = by_name.get((name, parent), [])
        if len(cands) == 1:
            return cands[0]
        for c in cands:
            if c.start_line <= line <= c.end_line:
                return c
        return cands[0] if cands else None

    return find


_FixtureIndex = dict[str, list[dict[str, Any]]]


def _pytest_facts_by_file(
    g: Graph, root: Path, parsed: dict[str, ParsedFile]
) -> tuple[_FixtureIndex, _FixtureIndex, dict[str, dict[str, dict[str, Any]]]]:
    """Fixtures, tests and `usefixtures` classes per Python file, matched to their symbols."""
    from .bindings import extract_pytest_facts

    fixtures_by_file: _FixtureIndex = defaultdict(list)
    tests_by_file: _FixtureIndex = defaultdict(list)
    classes_by_file: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for rel, pf in parsed.items():
        if getattr(pf, "lang", None) != "python":
            continue
        try:
            raw = _safe_read_bytes(root / rel)
        except OSError:
            continue
        facts = extract_pytest_facts(raw)
        find = _symbol_finder(pf.symbols)

        for f in facts.get("fixtures", []):
            sym = find(f["fn_name"], f.get("parent"), f["start_line"])
            if sym is None:
                continue
            sid = f"sym:{rel}::{symbol_key(sym)}"
            if sid in g.nodes:
                g.nodes[sid]["is_fixture"] = True
                g.nodes[sid]["fixture_name"] = f["name"]
            fixtures_by_file[rel].append(
                {
                    "name": f["name"],
                    "parent": f.get("parent"),
                    "sid": sid,
                    "autouse": f["autouse"],
                    "params": f["params"],
                    "usefixtures": f["usefixtures"],
                    "line": f["line"],
                    "rel": rel,
                }
            )

        for cls_name, use_fixes in facts.get("classes", {}).items():
            sym = find(cls_name, None, 0)
            if sym is not None:
                classes_by_file[rel][cls_name] = {
                    "sid": f"sym:{rel}::{symbol_key(sym)}",
                    "fixtures": use_fixes,
                    "line": sym.start_line,
                }

        for t in facts.get("tests", []):
            sym = find(t["name"], t["parent"], t["start_line"])
            if sym is not None:
                tests_by_file[rel].append(
                    {
                        "name": t["name"],
                        "parent": t["parent"],
                        "sid": f"sym:{rel}::{symbol_key(sym)}",
                        "params": t["params"],
                        "usefixtures": t["usefixtures"],
                        "line": t["line"],
                    }
                )
    return fixtures_by_file, tests_by_file, classes_by_file


def _emit_fixture_edge(
    g: Graph, consumer_sid: str, fixture_sid: str, how: str, line: int, rel: str
) -> None:
    if consumer_sid not in g.nodes or fixture_sid not in g.nodes:
        return
    before = len(g.edges)
    g.add_edge(
        consumer_sid,
        fixture_sid,
        "USES_FIXTURE",
        confidence=1.0,
        resolution_kind=how,
        method="framework-resolver",
        evidence=make_evidence(rel, line),
    )
    if len(g.edges) > before:
        g.stats["framework_edges_fixtures"] += 1


def _module_fixtures_visible(
    rel: str, fixtures_by_file: _FixtureIndex
) -> dict[str, dict[str, Any]]:
    """Module-level fixtures visible in `rel`: every ancestor conftest, then the file itself."""
    parts = rel.split("/")[:-1]
    dirs = [""] + ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    visible: dict[str, dict[str, Any]] = {}
    for path in [f"{d}/conftest.py" if d else "conftest.py" for d in dirs] + [rel]:
        for fix in fixtures_by_file.get(path, []):
            if fix.get("parent") is None:
                visible[fix["name"]] = fix
    return visible


def _link_fixtures_in_file(
    g: Graph,
    rel: str,
    fixtures_by_file: _FixtureIndex,
    tests_by_file: _FixtureIndex,
    classes_by_file: dict[str, dict[str, dict[str, Any]]],
) -> None:
    base_visible = _module_fixtures_visible(rel, fixtures_by_file)
    cls_fixtures: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for fix in fixtures_by_file.get(rel, []):
        if fix.get("parent") is not None:
            cls_fixtures[fix["parent"]][fix["name"]] = fix

    def visible_in(parent: str | None) -> dict[str, dict[str, Any]]:
        if parent is None:
            return base_visible
        return {**base_visible, **cls_fixtures.get(parent, {})}

    # Fixture -> fixture. A class fixture requesting its own name gets the
    # module-level fixture it overrides.
    for fix in fixtures_by_file.get(rel, []):
        csid, parent = fix["sid"], fix.get("parent")
        visible = visible_in(parent)
        for names, how in ((fix["params"], "param"), (fix["usefixtures"], "usefixtures")):
            for name in names:
                own = parent is not None and name == fix["name"]
                target = base_visible.get(name) if own else visible.get(name)
                if target and target["sid"] != csid:
                    _emit_fixture_edge(g, csid, target["sid"], how, fix["line"], rel)

    cls_map = classes_by_file.get(rel, {})
    for cls_name, cls_info in cls_map.items():
        visible = {**base_visible, **cls_fixtures.get(cls_name, {})}
        for uf in cls_info["fixtures"]:
            if uf in visible and visible[uf]["sid"] != cls_info["sid"]:
                _emit_fixture_edge(
                    g, cls_info["sid"], visible[uf]["sid"], "usefixtures", cls_info["line"], rel
                )

    for t in tests_by_file.get(rel, []):
        tsid, parent = t["sid"], t["parent"]
        visible = visible_in(parent)
        all_uf = list(t["usefixtures"])
        if parent and parent in cls_map:
            all_uf.extend(cls_map[parent]["fixtures"])
        for p in t["params"]:
            if p in visible and visible[p]["sid"] != tsid:
                _emit_fixture_edge(g, tsid, visible[p]["sid"], "param", t["line"], rel)
        # dict.fromkeys, not set(): edge order must not depend on string hashing.
        for uf in dict.fromkeys(all_uf):
            if uf in visible and visible[uf]["sid"] != tsid:
                _emit_fixture_edge(g, tsid, visible[uf]["sid"], "usefixtures", t["line"], rel)
        for fix in visible.values():
            if fix.get("autouse") and fix["sid"] != tsid:
                _emit_fixture_edge(g, tsid, fix["sid"], "autouse", t["line"], rel)


def add_pytest_fixture_edges(
    g: Graph,
    root: Path,
    parsed: dict[str, ParsedFile],
) -> None:
    """Connect pytest fixtures to test consumers and dependent fixtures with USES_FIXTURE edges."""
    for key in ("fixtures", "unresolved"):
        g.stats[f"framework_edges_{key}"] += 0
    fixtures_by_file, tests_by_file, classes_by_file = _pytest_facts_by_file(g, root, parsed)
    all_files = set(fixtures_by_file) | set(tests_by_file) | set(classes_by_file)
    for rel in sorted(all_files):
        _link_fixtures_in_file(g, rel, fixtures_by_file, tests_by_file, classes_by_file)


# ---------- build ----------
_Num = TypeVar("_Num", int, float)


def _config_default(explicit: _Num, configured: _Num) -> _Num:
    """`configured` when the caller left `explicit` at its 0 default and it is set."""
    return configured if explicit == 0 and configured > 0 else explicit


_ASIDE_DIRS = frozenset({"examples", "example", "docs", "doc", "benchmarks", "scripts"})


def _cap_file_count(
    g: Graph, files: list[tuple[str, Path]], max_files: int, limit_policy: str | None
) -> list[tuple[str, Path]]:
    if max_files <= 0 or len(files) <= max_files:
        return files
    if limit_policy == "fail":
        raise GraphLimitExceeded(
            f"Graph file limit exceeded: found {len(files)} files (max_files={max_files}). "
            "Rebuild with `repo2graph build --max-files N` to raise the limit or filter with --include/--exclude."
        )
    g.limits_hit["files_dropped_over_max_files"] = len(files) - max_files
    g._note_limit(
        "files",
        f"repo2graph: warning: file ceiling reached at {max_files} files; "
        f"further files are dropped and the graph is partial",
    )
    return first_files(files, max_files)


def first_files(files: list[tuple[str, Path]], max_files: int) -> list[tuple[str, Path]]:
    """The `max_files` files a capped build keeps, in discovery order. Shared with the
    freshness check, which must cut the same files the build cut."""
    if max_files <= 0 or len(files) <= max_files:
        return files
    from .parse import EXT_LANG

    # Library source first: in path order a cap of 20 kept flask's dotfiles, docs
    # and examples, and none of `src/flask`.
    def rank(i: int) -> tuple[bool, bool]:
        rel = files[i][0]
        parts = rel.lower().split("/")
        aside = any(p in _ASIDE_DIRS or p.startswith(".") for p in parts[:-1])
        return Path(rel).suffix.lower() not in EXT_LANG, aside or is_test_path(rel)

    keep = set(sorted(range(len(files)), key=rank)[:max_files])
    return [f for i, f in enumerate(files) if i in keep]


def _add_file(
    g: Graph,
    repo_id: str,
    rel: str,
    lang: str | None,
    read: ParseMeasurement,
    config: BuildConfig | None,
    cached: Record | None = None,
) -> ParsedFile | None:
    """Add a file's node and directory chain; return its ParsedFile if it has symbols to index."""
    size, lines, pf, digest = read
    g.file_hashes[rel] = digest
    if pf is not None and pf.has_secrets:
        g.secret_files[rel] = pf.lang
    skipped = pf is not None and pf.parse_skipped
    if not skipped:
        # Never cached: a later build, maybe with a bigger budget, retries it.
        g.parse_cache[rel] = cached or cache_entry(lang, size, lines, pf, digest)
    *parts, name = rel.split("/")
    ext = Path(name).suffix.lower()
    if ext == ".h":
        # How many `.h` files the #377 sniff kept on C vs. promoted to cpp.
        g.stats["header_files_as_cpp" if lang == "cpp" else "header_files_as_c"] += 1
    ftype = (
        "code"
        if lang
        else ("doc" if ext in DOC_EXT else "config" if ext in CONFIG_EXT else "other")
    )
    fid = f"file:{rel}"
    g.add_node(
        fid,
        type="file",
        name=name,
        path=rel,
        lang=lang or ext.lstrip("."),
        file_type=ftype,
        size=size,
        lines=lines,
        parse_errors=pf.parse_errors if pf else 0,
        chunked=getattr(pf, "is_chunked", False) if pf else False,
    )
    g.stats["files"] += 1

    parent = repo_id
    for i, part in enumerate(parts, 1):
        dpath = "/".join(parts[:i])
        did = f"dir:{dpath}"
        g.add_node(did, type="dir", name=part, path=dpath)
        g.add_edge(parent, did, "CONTAINS", method=METHOD_FILESYSTEM)
        parent = did
    g.add_edge(parent, fid, "CONTAINS", method=METHOD_FILESYSTEM)

    if pf is None:
        return None
    if skipped:
        # Like an oversized file: a file node, no symbols, and a count (#81).
        g.stats[f"skipped_parse_{pf.parse_skipped}"] += 1
        diagnostic(
            f"repo2graph: warning: '{rel}' indexed without symbols: "
            + _skip_reason(pf, getattr(config, "parse_timeout", PARSE_TIMEOUT_S))
        )
        return None
    if getattr(pf, "grammar_unavailable", False):
        # Tallied apart so `_require_a_grammar` can tell a broken install from an empty repo.
        g.stats["grammar_unavailable"] += 1
        return None
    g.stats["parsed"] += 1
    g.stats["parse_errors"] += pf.parse_errors
    if pf.parse_errors > 0:
        g.stats["files_with_parse_errors"] += 1
    if getattr(pf, "used_cpp", False):
        g.stats["cpp_fallback_files"] += 1
    # The only signal that a chunked file lost undecodable slices.
    undecodable = getattr(pf, "undecodable_slices", 0)
    if undecodable:
        g.stats["chunk_slices_undecodable"] += undecodable
        g.stats["files_with_undecodable_chunks"] += 1
    return pf


def _add_symbols(g: Graph, rel: str, lang: str | None, pf: ParsedFile) -> None:
    fid = f"file:{rel}"
    file_keys = {symbol_key(s_) for s_ in pf.symbols}
    for sym in pf.symbols:
        sid = f"sym:{rel}::{symbol_key(sym)}"
        g.add_node(
            sid,
            type="symbol",
            name=sym.name,
            qualname=sym.qualname,
            kind=sym.kind,
            path=rel,
            lang=lang,
            start_line=sym.start_line,
            end_line=sym.end_line,
            # Secret-bearing text: redacted here, where it enters every export.
            signature=_redact_metadata(sym.signature, g),
            docstring=_redact_metadata(sym.docstring, g),
            **({"ctor": True} if sym.ctor else {}),
        )
        g.stats[f"symbol:{sym.kind}"] += 1
        # A Go method / Kotlin extension names a receiver type that may be
        # declared in another file: DEFINES then comes from the file.
        pkey = symbol_parent_key(sym)
        owner = f"sym:{rel}::{pkey}" if pkey and pkey in file_keys else fid
        g.add_edge(
            owner,
            sid,
            "DEFINES",
            method=tree_sitter_method(lang),
            evidence=make_evidence(rel, sym.start_line),
        )


def _add_imports(
    g: Graph, rel: str, lang: str, pf: ParsedFile, file_index: set[str], ctx: dict[str, Any]
) -> None:
    fid = f"file:{rel}"
    import_lines = getattr(pf, "import_lines", None) or []
    for i, raw_imp in enumerate(pf.imports):
        # An older cache format has no lines: no evidence rather than a guess.
        imp_line = import_lines[i] if i < len(import_lines) else None
        imp_evidence = make_evidence(rel, imp_line)
        # A JS/TS barrel's `export * from './x'` forwards x to whoever imports the barrel.
        # Rust's `pub use geo::shapes::area;` in `lib.rs` does the same for `use my_geo::area`.
        forwards = (
            {"reexport": True}
            if (
                lang in ("javascript", "typescript", "tsx")
                and raw_imp.lstrip().startswith(("export", "module.exports", "Object.assign"))
            )
            or (lang == "rust" and re.match(r"pub(?:\([^)]*\))?\s+use\b", raw_imp.lstrip()))
            else {}
        )
        inline_mods = 0
        if lang == "rust" and imp_line is not None:
            inline_mods = sum(
                s.kind == "module"
                and s.start_line <= imp_line <= s.end_line
                and not s.signature.endswith(";")  # `mod child;` has no body to be inside
                for s in pf.symbols
            )
        for target in import_targets(raw_imp, lang):
            path = rust_outside_inline_mods(target, inline_mods)
            resolved = resolve_import(path, rel, lang, file_index, ctx, raw_imp)
            if resolved == rel:
                continue  # a file never imports itself
            # A conditional export loads one of several files: each is a dependency.
            # A Go, Swift-module or JVM package import names every file of it, not one.
            if lang == "go":
                alts = go_package_files(target, ctx)
            elif lang == "swift" and resolved:
                alts = swift_module_files(target, resolved, ctx)
            elif lang in ("java", "kotlin", "scala"):
                alts = jvm_import_files(target, lang, file_index, ctx)
            else:
                alts = js_condition_targets(target, lang, file_index, ctx)
            for alt in alts if resolved else ():
                if alt != resolved and alt != rel:
                    g.add_edge(
                        fid,
                        f"file:{alt}",
                        "IMPORTS",
                        target=target,
                        internal=True,
                        method=METHOD_NAME_RESOLVER,
                        evidence=imp_evidence,
                        **forwards,
                        # Calls bind to one condition's file; the walk must not stop here.
                        # A Go/Swift/JVM package's files are each plainly imported: no `alternate`.
                        **(
                            {}
                            if lang in ("go", "swift", "java", "kotlin", "scala")
                            else {"alternate": True}
                        ),
                    )
            if resolved:
                g.add_edge(
                    fid,
                    f"file:{resolved}",
                    "IMPORTS",
                    target=target,
                    internal=True,
                    **forwards,
                    # Mapping the module onto a file is the resolver's judgement.
                    method=METHOD_NAME_RESOLVER,
                    evidence=imp_evidence,
                )
                g.stats["imports_resolved"] += 1
            else:
                mid = f"module:{target}"
                g.add_node(mid, type="module", name=target, external=True)
                g.add_edge(
                    fid,
                    mid,
                    "IMPORTS",
                    target=target,
                    internal=False,
                    method=tree_sitter_method(lang),
                    evidence=imp_evidence,
                )
                g.stats["imports_unresolved"] += 1


def _require_a_grammar(g: Graph, parsed: dict[str, ParsedFile]) -> None:
    """Fail rather than publish an empty graph when no grammar loaded at all.

    That is a broken environment, never best-effort: an empty graph would pass
    every check downstream and be cached by `--incremental`.
    """
    unavailable = g.stats.get("grammar_unavailable", 0)
    if unavailable and not parsed:
        raise ParseError(
            f"no tree-sitter grammar could be loaded for any of the {unavailable} "
            "supported source file(s) found, so the graph would contain no symbols, "
            "calls or imports. This is an installation or network problem, not a "
            "property of the repository.\n"
            "       Check it with `repo2graph doctor`, and reinstall grammars with "
            "`pip install -U 'tree-sitter-language-pack>=0.7,<1.0'` -- the 1.x line "
            "ships a loader that downloads grammars on first use, which cannot work "
            "offline or behind a restricted proxy."
        )


class _CallFacts(NamedTuple):
    """What one symbol's call_details say about each called name."""

    kinds: dict[str, str]
    # name -> first line it is called on; one edge (with `count`) covers every call.
    lines: dict[str, int]
    details: dict[str, list[Record]]
    # Names called through super/base, and names called bare or on self/this.
    super_calls: set[str]
    self_calls: set[str]
    # Names with a call that can target the caller itself: bare (in a function,
    # or with implicit `this`) or on self/this. `cli.main()` inside `main` is not.
    may_recurse: set[str]


def _call_facts(
    call_details: Iterable[Record],
    parent_sym: Symbol | None,
    in_type: bool,
    implicit_this: bool,
) -> _CallFacts:
    # `dict.__repr__(self)` inside `Config(dict).__repr__` names the base's implementation.
    parent_bases = (
        {_last_segment(b) for b in parent_sym.bases}
        if in_type and parent_sym is not None
        else set()
    )
    facts = _CallFacts({}, {}, defaultdict(list), set(), set(), set())
    for cd in call_details:
        name = cd["name"]
        facts.kinds[name] = cd.get("kind", "static")
        facts.details[name].append(cd)
        head = cd.get("receiver_head", "")
        recv = cd.get("receiver")
        if recv == "self" and (head in SUPER_RECEIVERS or head.startswith("super(")):
            facts.super_calls.add(name)
        elif recv == "other" and parent_bases and _last_segment(head) in parent_bases:
            # `Base.method(self)` is a super call spelled out.
            facts.super_calls.add(name)
        elif recv != "other":
            facts.self_calls.add(name)
            if recv == "self" or not in_type or implicit_this:
                facts.may_recurse.add(name)
        cd_line = cd.get("line")
        if isinstance(cd_line, int) and cd_line > 0:
            prev = facts.lines.get(name)
            if prev is None or cd_line < prev:
                facts.lines[name] = cd_line
    return facts


_JS_DEF_BEFORE_RE = re.compile(
    r"(?P<export>\bexport\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*$"
    r"|(?P<export2>\bexport\s+)?\b(?:const|let|var)\s+$"
)


# A JS string (kept: `obj["read"]` is a use) or a comment (dropped: prose is not).
_JS_TEXT_OR_COMMENT_RE = re.compile(
    # Unterminated template or comment runs to the end, so it is scanned once.
    r"((?<!\\)\"(?:\\.|[^\"\\\n])*\"|(?<!\\)'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*(?:`|\\?\Z))"
    r"|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
)


_JS_IDENT_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")


def _name_escapes(text: str | None, idents: dict[str, list[re.Match[str]]], name: str) -> bool:
    """Whether `name` is used in `text` (a file with strings kept and comments blanked;
    `idents` its bare identifiers by name) other than where a non-exported function
    defines it and where it is called. Unreadable (None), or in doubt: it escapes."""
    if text is None or not name or not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        return True
    for m in idents.get(name, ()):
        after = text[m.end() : m.end() + 40].lstrip()
        before = _JS_DEF_BEFORE_RE.search(text[max(0, m.start() - 60) : m.start()])
        if before is not None:
            if before["export"] or before["export2"]:
                return True  # `export function f`
            if before.group(0).lstrip().startswith(
                ("const", "let", "var")
            ) and not after.startswith("="):
                return True
            continue  # its own definition
        if after.startswith("("):
            continue  # a call by name, inside the file
        return True
    return False


_LUA_STDLIB = frozenset({"table", "string", "math", "os", "io", "coroutine", "utf8", "debug"})


#: Languages where a bare name inside a type may mean a member of it or of its bases.
_MEMBER_SCOPE_LANGS = frozenset({"java", "csharp", "kotlin", "scala", "swift", "cpp"})
#: Symbol kinds that are no type to own a member.
_NOT_OWNER_KINDS = frozenset({"function", "method", "namespace", "module"})
_C_SOURCES = (".c", ".cc", ".cpp", ".cxx", ".m", ".mm")
_ANON_NAMESPACE_RE = re.compile(r"\bnamespace\s*\{")
#: A quote after a `\` opens no literal: unclosed, `"\"\"..` rescanned the line per quote.
_LINE_COMMENT_OR_STRING = r"//[^\n]*|(?<!\\)\"(?:\\.|[^\"\\\n])*\"|(?<!\\)'(?:\\.|[^'\\\n])'"
_COMMENT_OR_STRING_RE = re.compile(rf"/\*[\s\S]*?(?:\*/|(?P<open>\Z))|{_LINE_COMMENT_OR_STRING}")
_NO_BLOCK_OR_STRING_RE = re.compile(_LINE_COMMENT_OR_STRING)
# `new Base(x) {`, `object : Base() {`, a Scala self type, `extension P where Self: Base`:
# a bare call in that file may name a member of `Base`.
_IMPLICIT_BASE_RE = {
    "anonymous": re.compile(
        r"\bnew\s+([\w.]+)\s*(?:<[^;{}()]*>)?\s*(?:\((?:[^(){};]|\([^(){};]*\))*\))?\s*"
        r"(?:with\s+[\w.\[\]]+\s*)*\{"
    ),
    "kotlin": re.compile(r"\bobject\s*:\s*([\w.]+)"),
    "scala": re.compile(r"\{\s*\w+\s*:\s*([A-Z][\w.]*)[^={}]*=>"),
    "swift": re.compile(r"\bSelf\s*(?::|==)\s*([\w.]+)"),
}
_PACKAGE_RE = re.compile(r"^[ \t]*package[ \t]+(?!object\b)([\w.`]+)", re.M)
_QUALIFIED_NAME_RE = {
    "php": re.compile(r"(?<![\w\\$])(?:\\\w+|\w+(?:\\\w+)+)(?:\\\w+)*"),
    "ruby": re.compile(r"(?<![\w:])(?:::)?[A-Z]\w*(?:::[A-Z]\w*)+"),
}
_PHP_NAMESPACE_RE = re.compile(r"^[ \t]*(?:<\?php[ \t]+)?namespace[ \t]+([\w\\]+)", re.M)
_CPP_USING_RE = re.compile(r"^[ \t]*using[ \t]+(?:::)?((?:\w+::)+)(\w+)[ \t]*;", re.M)
_RUST_PATH_ATTR_RE = re.compile(r'''(?:#\[path\s*=|\binclude!\s*\()\s*"([^"]+)"''')


#: Types every class extends: a call on one may dispatch to any repo override.
_TOP_TYPES = frozenset({"Object", "Any", "object"})


def _uncallable_and_rust_types(
    g: "Graph", parsed: dict[str, Any]
) -> tuple[set[str], dict[str, set[str]]]:
    """(ids never called: Rust modules and traits, though they stay bases and receivers
    (a Terraform `module` block is referenced, so other languages keep theirs);
    Rust names that declare a type -> their kinds)."""
    uncallable = {
        nid
        for nid, n in g.nodes.items()
        if n.get("lang") == "rust" and n.get("kind") in ("module", "trait")
    }
    rust_types: dict[str, set[str]] = defaultdict(set)
    for pf in parsed.values():
        for s in pf.symbols if pf.lang == "rust" else ():
            if s.kind in _RUST_TYPE_KINDS:
                rust_types[s.name].add(s.kind)
    return uncallable, rust_types


_ONE_SUPERCLASS_LANGS = frozenset({"php", "java", "csharp", "kotlin", "scala", "swift"})


class _RepoType(str):
    """A type written with its repository package (`a.b.Document d`): this one is the
    repository's even when the file imports an external type of the same name."""


class _Decision(NamedTuple):
    """What the tiers say about one called name in one symbol."""

    all_cands: list[str]
    chosen: list[str]
    res_kind: str
    scope_dist: int
    untyped: bool  # a builtin-collection method on an untyped receiver
    shadowed: bool  # a builtin function matched only globally
    guessed: bool
    unknown: bool  # a lone match only a guessed or borrowed receiver type supports


class _CallResolver:
    """Name indexes over every parsed symbol, and the tiers that resolve calls and bases."""

    def __init__(
        self,
        g: Graph,
        parsed: dict[str, ParsedFile],
        max_call_candidates: int,
        file_index: set[str],
        ctx: dict[str, Any],
    ):
        self.g, self.parsed, self.max_call_candidates = g, parsed, max_call_candidates
        self.ctx = ctx
        # (file, receiver) -> its library types
        self._declared_types: dict[tuple[str, str], frozenset[str] | None] = {}
        self._implicit: dict[str, set[str]] = {}  # file -> types it may name members of
        self._include_closure: dict[str, set[str]] = {}
        self._anon_spans: dict[str, list[tuple[int, int]]] = {}  # C++ `namespace {`
        self._claims: dict[str, set[str]] = {}  # file -> names bound to external imports
        self._doubtful: set[str] = set()  # candidates of the call in hand, reachable only maybe
        self._head_types: dict[tuple[str, str], set[str]] = {}  # (file, receiver) -> its types
        # The same, scoped to the calling symbol: (file, receiver, its key, wrappers kept).
        self._receiver_memo: dict[tuple[str, str, str, frozenset[str]], tuple[set[str], bool]] = {}
        # (file, callee, qualifier, lines) -> the sure target; `_resolving` counts the open ones.
        self._callees: dict[tuple[str, str, str, tuple[int, int]], str | None] = {}
        self._resolving = 0
        self._module_texts: dict[str, str] = {}
        self._module_scans: dict[tuple[str, str, frozenset[str]], set[str]] = {}
        self._pytest: dict[str, dict[str, Any]] = {}
        # file -> callee -> (calling symbol, its parent, its calls of that name)
        self._sites: dict[str, dict[str, list[tuple[Symbol, Symbol | None, list[Record]]]]] = {}
        # Receiver typing reads each file once per build, not once per calling function.
        # One cache per kind of scope, so their keys cannot collide.
        self._lines: dict[str, list[str]] = {}
        self._prepared: dict[tuple[str, frozenset[str]], str] = {}  # whole files
        self._file_scans: dict[tuple[str, str, frozenset[str]], set[str]] = {}
        self._span_scans: dict[tuple[str, int, int, str, frozenset[str]], set[str]] = {}
        self._field_memo: dict[tuple[str, str, str, frozenset[str]], set[str]] = {}
        self._class_bodies: dict[str, tuple[list[str], list[str], set[int]]] = {}  # per class
        self._spans: dict[str, list[tuple[int, int, str]]] = {}  # file -> its functions
        self.imported_files: dict[str, set[str]] = defaultdict(set)
        for e in g.edges:
            if (
                e["type"] == "IMPORTS"
                and e["src"].startswith("file:")
                and e["dst"].startswith("file:")
            ):
                self.imported_files[e["src"].split(":", 1)[1]].add(e["dst"].split(":", 1)[1])

        # Per JS/TS file: names bound by an import of a module outside the repository
        # (`import {join} from 'node:path'`): a bare call of one is that module's, never a repo
        # function of the same name.
        self.external_names = _external_names(g, parsed, file_index)
        self.rust_aliases, self.rust_pub_aliases = _rust_aliases(parsed)

        # Per file: alias -> (module, original name).
        self.import_aliases: dict[str, dict[str, tuple[str, str | None]]] = defaultdict(dict)
        for rel, pf in parsed.items():
            for imp in getattr(pf, "import_details", []):
                if imp.alias:
                    self.import_aliases[rel][imp.alias] = (imp.module, imp.name)

        # Per file: name bound by an import -> the module leaf names it can mean,
        # so `store.get()` is module-qualified when the candidate is in `store.py`.
        self.import_bound: dict[str, dict[str, set[str]]] = defaultdict(dict)
        for rel, pf in parsed.items():
            for imp in getattr(pf, "import_details", []):
                target = imp.name if imp.name and imp.name not in ("*", "default") else imp.module
                if not target:
                    continue
                leaves = _module_leaves(target)
                bound = self.import_bound[rel]
                for b in {imp.alias} if imp.alias else {target, *leaves}:
                    bound.setdefault(b, set()).update(leaves)

        self.by_name: dict[str, list[str]] = defaultdict(list)
        # class id -> (file, raw base names), for `super().m()` resolution.
        self.class_bases: dict[str, tuple[str, list[str]]] = {}
        self._last_subtypes: tuple[frozenset[str], set[str]] = (frozenset(), set())
        self._nested: dict[str, bool] = {}
        self._kotlin_packages: dict[str, str | None] = {}
        self._kotlin_imports: dict[str, tuple[dict[str, set[str]], set[str]]] = {}
        for rel, pf in parsed.items():
            for s_ in pf.symbols:
                if s_.bases:
                    sid = f"sym:{rel}::{symbol_key(s_)}"
                    if sid in g.nodes:
                        self.class_bases[sid] = (rel, list(s_.bases))
        # member scope -> name -> every member id with that name (an overload set
        # whole). The scope is the enclosing qualname, so several `impl A` blocks
        # share one; for Go, the receiver type within the package directory.
        self.members: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.declared_members: dict[str, set[str]] = defaultdict(set)
        for rel, pf in parsed.items():
            for s_ in pf.symbols:
                sid = f"sym:{rel}::{symbol_key(s_)}"
                # A signature is not even declared: `self.m()` resolves as without it.
                scope = None if s_.kind == "method_signature" else s_.parent
                if (scope_id := self.scope_of(rel, scope)) is not None:
                    self.declared_members[scope_id].add(s_.name)
                    # A C# property is never called: `new Color()` is not `Color Color`.
                    if sid in g.nodes and not _never_called(s_.kind, pf.lang, s_.ctor):
                        self.members[scope_id][s_.name].append(sid)
        # Same-named symbols per file and per directory, so the scoped tiers
        # never filter every same-named symbol in the repo (#456).
        self.by_name_path: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.by_name_dir: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.sym_order: dict[str, int] = {}
        for nid, n in g.nodes.items():
            # By name alone, never an ambient declaration or an anonymous default export.
            if (
                n["type"] == "symbol"
                and not _never_called(n.get("kind"), n.get("lang"), n.get("ctor"))
                and n.get("kind") != "signature"
                and not (
                    n["name"] == "default" and n.get("lang") in ("javascript", "typescript", "tsx")
                )
            ):
                self.by_name[n["name"]].append(nid)
                path = n.get("path", "")
                self.by_name_path[(n["name"], path)].append(nid)
                self.by_name_dir[(n["name"], path.rpartition("/")[0])].append(nid)
                self.sym_order[nid] = len(self.sym_order)
        self._index_aliases(parsed)
        self.uncallable, self.rust_types = _uncallable_and_rust_types(g, parsed)
        # (file, name) -> whether a JS/TS function's name leaves its file.
        self._escapes: dict[tuple[str, str], bool] = {}
        # Per-build file text, read once through the hash-checked reader (None: unreadable).
        self._reader = _reread_as_parsed(g, Path(g.root))
        self._texts: dict[str, str | None] = {}
        self._pkg_names: dict[str, list[str]] = {}
        self._mixed: dict[str, set[str]] = {}
        self._written: dict[str, dict[str, set[str]]] = {}
        # file -> ((owners of any name, owners by name), the same for inherited members, unsure)
        self._import_owners: dict[str, tuple[Any, Any, bool]] = {}
        self._stripped: dict[str, tuple[str | None, dict[str, list[re.Match[str]]]]] = {}
        # target -> the ambiguous CALLS edge to it from the symbol being resolved.
        self._maybes: dict[str, Record] = {}
        # external node -> the CALLS_EXTERNAL edge to it from that symbol.
        self._externals: dict[str, Record] = {}
        self._base_memo: dict[
            tuple[str, str | None, str, str | None], tuple[list[str], list[str]]
        ] = {}
        self._cand_homes: dict[str, set[str]] = {}
        self._merge_partials()
        self.receivers = ReceiverResolver(
            g,
            parsed,
            file_index,
            ctx,
            self.members,
            self.match_bases,
            self._file_text,
            self.external_names,
            _package_names(Path(g.root), file_index),
        )
        self._js_member_memo: dict[str, bool] = {}
        self._shell_groups: dict[str, set[str]] | None = None
        self._js_assigned_memo: dict[str, bool] = {}
        self._lua_memo: dict[str, tuple[dict[str, tuple[str, str]], set[str]]] = {}
        self._lua_export_memo: dict[tuple[str, str], list[str]] = {}
        # Members of a type: what a bare call can never name in BINDING_LANGS.
        # A TS `namespace`'s functions are not: its own code calls them bare.
        self.methods = {
            m
            for scope, named in self.members.items()
            if g.nodes.get(scope, {}).get("kind") not in ("function", "method", "namespace")
            for ids in named.values()
            for m in ids
        }
        # A JS/TS object literal's methods (`const worker = { fetch() {} }`) have
        # no type scope, and a bare `fetch()` elsewhere is the global, never them.
        self.methods.update(
            nid
            for nid, n in g.nodes.items()
            if n.get("type") == "symbol"
            and n.get("kind") == "method"
            and n.get("lang") in ("javascript", "typescript", "tsx")
        )

    def _index_aliases(self, parsed: dict[str, ParsedFile]) -> None:
        """A function with two names, `res.set = res.header = function`, is found by both."""
        for rel, pf in parsed.items():
            for s_ in pf.symbols:
                nid = f"sym:{rel}::{symbol_key(s_)}"
                scope = self.scope_of(rel, s_.parent)
                for name in s_.aliases if nid in self.sym_order else ():
                    if scope is not None and nid in self.members[scope].get(s_.name, ()):
                        self.members[scope][name].append(nid)
                    self.by_name[name].append(nid)
                    self.by_name_path[(name, rel)].append(nid)
                    self.by_name_dir[(name, rel.rpartition("/")[0])].append(nid)

    def _cjs_export(self, nid: str) -> bool:
        """`exports.up = function ..`: no member of a type, an import binds it by name."""
        qual = self.g.nodes[nid].get("qualname", "")
        return qual.rpartition(".")[0] in ("exports", "module.exports")

    @cached_property
    def macros(self) -> dict[str, list[str]]:
        """Rust `macro_rules!` by name: only `name!()` reaches them."""
        found: dict[str, list[str]] = defaultdict(list)
        for nid, n in self.g.nodes.items():
            if n["type"] == "symbol" and n.get("kind") == "macro":
                found[n["name"]].append(nid)
        return found

    def _drop_nested(self, cands: list[str], attr_only: bool) -> list[str]:
        """`cands` without functions nested in a function, for an attribute call."""
        return [c for c in cands if not self._nested_in_function(c)] if attr_only else cands

    def _nested_in_function(self, nid: str) -> bool:
        """Whether `nid` is a `def` inside a function or method body."""
        found = self._nested.get(nid)
        if found is None:
            found = self._nested[nid] = self._inside_function(nid)
        return found

    def _inside_function(self, nid: str) -> bool:
        node = self.g.nodes[nid]
        if node.get("lang") in _JS_LANGS and self._js_assigned(nid):
            return False  # `View.prototype.paint = ..` is a member, wherever `View` comes from
        parent = node.get("qualname", "").rpartition(".")[0]
        if not parent:
            return False
        holder = f"sym:{node.get('path')}::{parent}"
        return self.g.nodes.get(holder, {}).get("kind") in ("function", "method")

    def _js_assigned(self, nid: str) -> bool:
        """Whether a symbol is written `X.name = ..`."""
        if nid not in self._js_assigned_memo:
            node = self.g.nodes[nid]
            name = re.escape(str(node.get("name") or ""))
            found = re.search(rf"\.{name}\s*=(?!=)", self._start_line(node)) is not None
            self._js_assigned_memo[nid] = found
        return self._js_assigned_memo[nid]

    def _start_line(self, node: Record) -> str:
        lines = self._file_lines(str(node.get("path") or ""))
        start = int(node.get("start_line") or 0)
        return lines[start - 1] if 0 < start <= len(lines) else ""

    def scope_of(self, rel: str, qualname: str | None) -> str | None:
        if not qualname:
            return None
        if self.parsed[rel].lang == "go":
            return f"go:{rel.rpartition('/')[0]}::{qualname}"
        return f"sym:{rel}::{qualname}"

    def named_in(self, name: str, paths: Iterable[str]) -> list[str]:
        """Symbols called `name` defined in any of `paths`, in `by_name` order."""
        found = [c for p in paths for c in self.by_name_path.get((name, p), ())]
        found.sort(key=self.sym_order.__getitem__)
        return found

    def match_bases(
        self, rel: str, base: str, scope: str | None = None, exclude_sid: str | None = None
    ) -> tuple[list[str], list[str]]:
        """(matched base class ids, all same-named candidates) for one base."""
        key = (rel, scope, base, exclude_sid)
        if key not in self._base_memo:
            self._base_memo[key] = self._match_bases(rel, base, scope, exclude_sid)
        return self._base_memo[key]

    def _match_bases(
        self,
        rel: str,
        base: str,
        scope: str | None = None,
        exclude_sid: str | None = None,
    ) -> tuple[list[str], list[str]]:
        # Strip generics and every scope separator (`NS::Base`, `\App\Base`, #341).
        clean_base = (
            base.split("[")[0].split("<")[0].split("::")[-1].split("\\")[-1].split(".")[-1].strip()
        )
        base_cands = [c for c in self.by_name.get(clean_base, []) if c != exclude_sid]
        if (
            (pf := self.parsed.get(rel)) is not None
            and pf.lang == "php"
            and (alias := self.import_aliases.get(rel, {}).get(base))
        ):  # `use A\B as C; extends C`: the imported class, or one outside the repository
            aliased = [c for c in self.by_name.get(alias[1] or "", []) if c != exclude_sid]
            return self._php_base(rel, base, [], [])[: self.max_call_candidates], aliased
        if (pf := self.parsed.get(rel)) is not None and pf.lang == "ruby":
            # `< Clearance.configuration.parent_controller` is a value, not a class name.
            if not _RUBY_CONSTANT_RE.fullmatch(base.strip()):
                return [], []
            if full := [c for c in self._ruby_classes(clean_base, base, scope, exclude_sid)]:
                return full[: self.max_call_candidates], full
        # `Base = declarative_base()` elsewhere, imported here: no other file's `Base`.
        if (
            (pf := self.parsed.get(rel)) is not None
            and pf.lang in BINDING_LANGS
            and (simple := re.split(r"[\[<(]", base)[0].strip()).isidentifier()
            and self.receivers.imported(rel, None, simple) == ([], True)
        ):
            return [], base_cands
        # `urllib.request.Request` names the package's class, never a repo `Request`.
        head, dot, _ = base.partition(".")
        if dot and head in self.external_names.get(rel, ()):
            return [], base_cands
        if self._bound_outside(rel, base.strip()):
            return [], base_cands
        if scope and (pf := self.parsed.get(rel)) is not None and pf.lang == "python":
            text = base.split("[", 1)[0].strip()
            if text and all(part.isidentifier() for part in text.split(".")):
                head, _, tail = text.rpartition(".")
                cur: str | None = scope
                while cur:
                    cur_id = self.scope_of(rel, cur)
                    if cur == scope or self.g.nodes.get(cur_id or "", {}).get("kind") in (
                        "function",
                        "method",
                    ):
                        owner_qual = f"{cur}.{head}" if head else cur
                        scope_id = self.scope_of(rel, owner_qual)
                        scoped = [
                            c
                            for c in self.members.get(scope_id or "", {}).get(tail, ())
                            if c != exclude_sid and self.g.nodes.get(c, {}).get("kind") == "class"
                        ]
                        if scoped:
                            return scoped[:1], base_cands
                    cur = cur.rpartition(".")[0] or None
        if (named := self.receivers.base(rel, base)) is not None:
            if named.kind != "class":
                return [], base_cands
            resolved_name = self.g.nodes.get(named.ref, {}).get("name")
            cands = self.by_name.get(resolved_name, []) if resolved_name else []
            return [named.ref], (cands or [named.ref])
        local_base = [c for c in base_cands if self.g.nodes[c].get("path") == rel]
        imported = self.imported_files.get(rel, set())
        imp_base = [c for c in base_cands if self.g.nodes[c].get("path") in imported]
        if local_base:
            return local_base[:1], base_cands
        if imp_base:
            return imp_base[:1], base_cands
        if clean_base not in COMMON_STDLIB_BASES:
            return base_cands[: self.max_call_candidates], base_cands
        near = self._same_package(rel, base_cands)
        if base.split("<")[0].strip() == clean_base:
            # Another file's nested type is not what a bare `Error` or `Base` names.
            near = [
                c
                for c in near
                if not (owner := _owner_name(self.g.nodes[c])) or not self._is_type(owner)
            ]
        return near[:1], base_cands

    @cached_property
    def _ruby_by_leaf(self) -> dict[str, list[tuple[str, str]]]:
        """Last segment -> (full `A::B` name, id) of every Ruby class and module, however
        it was written (`class A::B` or nested)."""
        found: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for nid, n in self.g.nodes.items():
            if n.get("lang") == "ruby" and n.get("kind") in ("class", "module"):
                full = str(n.get("qualname", "")).replace(".", "::")
                found[full.rpartition("::")[2]].append((full, nid))
        return found

    def _ruby_classes(
        self, leaf: str, base: str, scope: str | None, exclude_sid: str | None
    ) -> list[str]:
        want = base.strip().removeprefix("::")
        named = [x for x in self._ruby_by_leaf.get(leaf, []) if x[1] != exclude_sid]
        # Ruby looks a constant up in the enclosing modules first, innermost outwards.
        parts = scope.split(".") if scope and not base.strip().startswith("::") else []
        for depth in range(len(parts), 0, -1):
            inner = "::".join([*parts[:depth], want])
            if found := [nid for full, nid in named if full == inner]:
                return found
        exact = [nid for full, nid in named if full == want]
        return exact or [nid for full, nid in named if full.endswith(f"::{want}")]

    def _same_package(self, rel: str, cands: list[str]) -> list[str]:
        """Java/Kotlin/C#/Scala/Swift see their own package (namespace, module) with no
        import, whatever the class is called."""
        if (pf := self.parsed.get(rel)) is None:
            return []
        if pf.lang == "csharp":
            spaces = {
                *_CS_NAMESPACE_RE.findall(self._file_text(rel) or ""),
                *(i.module for i in getattr(pf, "import_details", [])),
            }
            return [
                c
                for c in cands
                if (ns := self._cs_namespace(c)) in spaces
                or any(s.startswith(f"{ns}.") for s in spaces)
                or not ns
            ]
        if pf.lang == "swift":
            found = re.match(r".*?Sources/[^/]+/", rel)
            module = found[0] if found else rel.rpartition("/")[0]
            return [c for c in cands if str(self.g.nodes[c].get("path")).startswith(module)]
        if pf.lang == "scala":
            own_names = set(_PACKAGE_RE.findall(self._file_text(rel) or ""))
            return [
                c
                for c in cands
                if set(_PACKAGE_RE.findall(self._file_text(str(self.g.nodes[c].get("path"))) or ""))
                == own_names
            ]
        if pf.lang not in ("java", "kotlin"):
            return []
        own = _jvm_package(rel)
        return [c for c in cands if _jvm_package(str(self.g.nodes[c].get("path") or "")) == own]

    def _has_unresolved_base(self, cls_id: str) -> bool:
        """Whether `cls_id` or an ancestor declares a base the graph cannot see into."""
        seen, stack = {cls_id}, [cls_id]
        while stack:
            cid = stack.pop()
            crel, bases = self.class_bases.get(cid, ("", []))
            pscope = self.g.nodes.get(cid, {}).get("qualname", "").rpartition(".")[0] or None
            for base in bases:
                matched = self.match_bases(crel, base, pscope, exclude_sid=cid)[0]
                if not matched:
                    return True
                stack += [m for m in matched if m not in seen]
                seen.update(matched)
        return False

    def _scope_methods(self, cls_id: str, callee: str) -> list[str]:
        node = self.g.nodes.get(cls_id, {})
        scope_id = self.scope_of(node.get("path", ""), node.get("qualname"))
        return self.members.get(scope_id or "", {}).get(callee, [])

    def _has_earlier_external_base(self, chain: list[str], target_base: str) -> bool:
        """Whether an uninspectable base precedes `target_base` in `chain`'s MRO."""
        for cls_id in chain:
            if cls_id == target_base:
                break
            crel, bases = self.class_bases.get(cls_id, ("", []))
            pscope = self.g.nodes.get(cls_id, {}).get("qualname", "").rpartition(".")[0] or None
            for base in bases:
                if "=" in base.split("(", 1)[0]:  # e.g. metaclass=Meta
                    continue
                matched = self.match_bases(crel, base, pscope, exclude_sid=cls_id)[0]
                if not matched:
                    return True
                if target_base in matched or any(
                    target_base in self.receivers._chain(m)[0] for m in matched
                ):
                    break
        return False

    def _base_methods_with_uncertainty(self, cls_id: str, callee: str) -> tuple[list[str], bool]:
        """(same-named methods on `cls_id`'s bases, whether an earlier external base may shadow)."""
        if self.g.nodes.get(cls_id, {}).get("lang") == "python":
            return self._python_base_methods(cls_id, callee)
        seen, level = {cls_id}, [cls_id]
        php = self.g.nodes.get(cls_id, {}).get("lang") == "php"
        declared: list[str] = []  # by a PHP interface: a signature, not what runs
        for _depth in range(10):
            # A class's own traits come before anything it inherits.
            if php and (used := self._trait_methods(level, callee)):
                return used, False
            nxt: list[str] = []
            for cid in level:
                crel, bases = self.class_bases.get(cid, ("", []))
                pscope = self.g.nodes.get(cid, {}).get("qualname", "").rpartition(".")[0] or None
                for b in bases:
                    for bid in self.match_bases(crel, b, pscope)[0]:
                        if bid not in seen:
                            seen.add(bid)
                            nxt.append(bid)
            found = []
            for b in nxt:
                methods = self._scope_methods(b, callee)
                if php and self.g.nodes[b].get("kind") == "interface":
                    declared += methods
                else:
                    found += methods
            if found:
                return found, False
            if not nxt:
                break
            level = nxt
        return declared, False

    def _trait_methods(self, classes: list[str], callee: str) -> list[str]:
        """`callee` as a trait that one of `classes` uses (at any depth) declares it."""
        todo, seen = list(classes), set(classes)
        found: list[str] = []
        while todo:
            cid = todo.pop()
            rel = str(self.g.nodes.get(cid, {}).get("path"))
            for name in sorted(self._mixins(cid)):
                for trait in self._class_ids(rel, name):
                    if trait not in seen:
                        seen.add(trait)
                        found += self._scope_methods(trait, callee)
                        todo.append(trait)
        return found

    def _python_base_methods(self, cls_id: str, callee: str) -> tuple[list[str], bool]:
        """`_base_methods_with_uncertainty` along Python's MRO."""
        chain, complete = self.receivers._chain(cls_id)
        if complete:
            for b in chain[1:]:
                if found := self._scope_methods(b, callee):
                    return found, self._has_earlier_external_base(chain, b)
            return [], False
        # First resolved direct base comes first in MRO even when later bases are incomplete.
        crel, bases = self.class_bases.get(cls_id, ("", []))
        if bases:
            pscope = self.g.nodes.get(cls_id, {}).get("qualname", "").rpartition(".")[0] or None
            direct = self.match_bases(crel, bases[0], pscope, exclude_sid=cls_id)[0]
            if len(direct) == 1:
                if found := self._scope_methods(direct[0], callee):
                    return found, False
        all_found: list[str] = []
        seen_m: set[str] = set()
        for b in chain[1:]:
            for m in self._scope_methods(b, callee):
                if m not in seen_m:
                    seen_m.add(m)
                    all_found.append(m)
        return (all_found, True) if all_found else ([], False)

    def base_methods(self, cls_id: str, callee: str) -> list[str]:
        """Same-named methods on `cls_id`'s resolved bases, in Python MRO or BFS."""
        return self._base_methods_with_uncertainty(cls_id, callee)[0]

    def _cand_home(self, cand: str) -> set[str]:
        home = self._cand_homes.get(cand)
        if home is None:
            home = _home_names(self.g.nodes[cand])
            self._cand_homes[cand] = home
        return home

    def _stays_external(
        self, rel: str, callee: str, sites: Iterable[Record], free_only: bool
    ) -> bool:
        """A bare call of an externally imported name, or every receiver outside the repository."""
        # JVM calls are never `free_only`, but a bare one of a static-imported name is free too.
        bare = free_only or (
            self.parsed[rel].lang in ("java", "kotlin")
            and bool(sites)
            and all(cd.get("receiver") == "none" for cd in sites)
            and not self.by_name_path.get((callee, rel))  # an own method shadows the import
        )
        if bare and callee in self.external_names.get(rel, ()):
            return True
        return bool(sites) and all(self._outside_receiver(rel, cd) for cd in sites)

    def _outside_receiver(self, rel: str, cd: Record) -> bool:
        """`JSON.parse()`, `yaml.load()` from 'js-yaml', Go `json.Marshal()`: the runtime's or a package's."""
        # A parameter or local of the same name is that value, not the module it shadows.
        if cd.get("receiver") != "other" or cd.get("shadowed"):
            return False
        if not cd.get("local") and self._bound_outside(rel, str(cd.get("receiver_head") or "")):
            return True
        if self.parsed[rel].lang == "rust" and re.match(
            r"(?:::)?std(?:::|$)", str(cd.get("receiver_head") or "")
        ):
            return True  # `std::mem::replace`: never a `replace` of the repository
        m = _RECEIVER_ROOT_RE.match(cd.get("receiver_head", ""))
        if not m or m.group(1) in self.by_name:  # the repository defines that name itself
            return False
        root = m.group(1)
        lang = self.parsed[rel].lang
        if lang in ("javascript", "typescript", "tsx") and root in _JS_GLOBALS:
            return True
        if lang == "ruby" and root in _RUBY_STDLIB_CONSTANTS:
            return True
        head = cd.get("receiver_head", "")
        if re.fullmatch(r"[A-Z][a-z]\w*", root) and (
            lang in ("java", "kotlin")
            or (lang == "csharp" and (head.startswith("new ") or root in _CSHARP_BCL_TYPES))
        ):
            return True  # `List.of(...)`, `new List<int>().Add(1)`: a type the repo never defines
        return lang in (
            "javascript",
            "typescript",
            "tsx",
            "go",
            "python",
        ) and root in self.external_names.get(rel, ())

    def _jvm_neighbour_guess(
        self, rel: str, cands: list[str], sites: Iterable[Record], attr_only: bool
    ) -> bool:
        """A Java/Kotlin/C#/JS/TS `x.m()` whose receiver names no home for any same-directory
        method `m` only guesses at it."""
        return (
            attr_only
            and self.parsed[rel].lang
            in ("java", "kotlin", "csharp", "javascript", "typescript", "tsx")
            and all("." in self.g.nodes[c].get("qualname", "") for c in cands)
            and not any(
                self.names_home(rel, cd, c)
                or self._declared_names(rel, str(cd.get("receiver_head") or ""))
                & self._cand_home(c)
                for cd in sites
                for c in cands
            )
        )

    def _file_text(self, rel: str) -> str | None:
        """`rel` as parsed, decoded once per build, with LF line ends (the patterns here
        look for `\\n`); None when it vanished or changed."""
        if rel not in self._texts:
            try:
                text = self._reader(Path(self.g.root) / rel).decode("utf-8", "replace")
                self._texts[rel] = text.replace("\r\n", "\n")
            except (OSError, ParseError):
                self._texts[rel] = None
        return self._texts[rel]

    def _declared_names(self, rel: str, head: str) -> set[str]:
        """Types `head` is declared or built with in `rel`: `Helper _helper;`, `pet: Pet`,
        `var s = new ParseStatus()`. Scope is not tracked: every declaration in the file."""
        key = (rel, head)
        if key not in self._head_types:
            types: set[str] = set()
            if head.isidentifier():
                text = self._file_text(rel) or ""
                h = re.escape(head)
                for m in _line_hits(
                    rf"\b([A-Z]\w*)[ \t]*(?:<[^;(){{}}=\n]{{0,200}}>)?[ \t]+{h}[ \t]*[=;,)]"
                    rf"|\b{h}[ \t]*:[ \t]*([A-Z]\w*)|\b{h}[ \t]*=[ \t]*new[ \t]+([A-Z]\w*)",
                    text,
                    head,
                ):
                    a, b, c = m.groups("")
                    types.add(a or b or c)
            self._head_types[key] = types
        return self._head_types[key]

    def _named_target(
        self,
        rel: str,
        sym: Symbol,
        callee: str,
        sites: Sequence[Record],
        free_only: bool,
        all_cands: list[str],
    ) -> tuple[list[str], str, int, bool] | None:
        """The verdict when the call's own text settles it: a local value, external, or a named
        type's members."""
        if (bound := self._bare_value(rel, sym, callee, sites, all_cands)) is not None:
            return bound
        if callee == "new" and (made := self._ruby_new(rel, sym, sites, all_cands)) is not None:
            return made, "static_type" if made else "", 0, False
        if self._stays_external(rel, callee, sites, free_only):
            return [], "", 0, False
        typed = (
            self._ruby_lexical(rel, sym, callee, sites, all_cands)
            or self._php_named(rel, sites, all_cands)
            or self._type_qualified(rel, callee, sites, all_cands, sym)
        )
        return None if typed is None else (typed, "static_type", 0, False)

    def _receiver_types(
        self, rel: str, head: str, sym: Symbol, keep: frozenset[str] = frozenset()
    ) -> tuple[set[str], bool]:
        """(names the receiver `head` of a call in `sym` is declared, assigned or constructed
        as, whether they are borrowed): `Pool p`, `p: Pool`, `p = new Pool()`,
        `p := &pkg.Pool{}`, `new Pool().m()`. `keep` names the wrappers that are themselves
        the receiver's type. Borrowed types were not found in the caller's own scope (its
        functions, its class's fields), so they never make a call certain.

        shortcut: textual; a scope is the enclosing functions, then the class's fields
        (in any file), then, borrowed, the whole file. No block scopes."""
        if self.parsed[rel].lang == "php":
            head = self._php_leaves(rel, head)
        key = (rel, head, symbol_key(sym), keep)
        if key not in self._receiver_memo and self.parsed[rel].lang == "ruby":
            if held := self._ruby_held(rel, head, sym):
                self._receiver_memo[key] = held, False
        if key not in self._receiver_memo:
            types, borrowed = {_constructed_type(head)}, False
            if factory := re.fullmatch(r"\$this->(\w+)\(\)", head):  # PHP `$this->make()->m()`
                span = sym.start_line, sym.end_line
                types.add(self._returned_type(factory[1], "this", "", keep, rel, span))
            if self.parsed[rel].lang == "rust":
                m_head = head
                head, unwrapped = _RUST_UNWRAPPING_RE.subn("", head)
                if unwrapped:  # `m.lock().unwrap().get_mut()` is past the wrapper
                    keep -= _rust_opened(m_head[len(head) :])
            if m := re.fullmatch(r"((?:[$@]?\w+(?:\.|->))*)([$@]?\w+)(?:!!)?", head):
                named, borrowed = self._name_types(rel, m[1].rstrip("->."), m[2], sym, keep)
                types |= named
            self._receiver_memo[key] = types - {""}, borrowed
        return self._receiver_memo[key]

    def _php_named(self, rel: str, sites: Sequence[Record], cands: list[str]) -> list[str]:
        """`\\App\\Lib\\f()`, `new Lib\\A()`, `Lib\\A::s()`: the candidates the written namespace
        holds. Empty when the call writes none, or no candidate is there."""
        if self.parsed[rel].lang != "php" or not sites:
            return []
        static = [str(cd.get("receiver_head") or "") for cd in sites]
        written = {str(cd.get("qualified") or cd.get("receiver_head") or "") for cd in sites}
        name = next(iter(written))
        if len(written) != 1 or not re.fullmatch(r"\\?\w+(?:\\\w+)*", name):
            return []
        if "\\" not in name:
            return self._php_static_own(rel, name, sites, cands)
        text = self._file_text(rel) or ""
        head, _, rest = name.removeprefix("\\").partition("\\")
        imported = {
            imp.alias or imp.module.strip("\\").rpartition("\\")[2]: imp.module.strip("\\")
            for imp in getattr(self.parsed[rel], "import_details", [])
        }
        if not name.startswith("\\"):
            space = _PHP_NAMESPACE_RE.findall(text)
            if head in imported:
                head = imported[head]
            elif space:
                head = f"{space[0]}\\{head}"
        fqn = f"{head}\\{rest}" if rest else head
        space_of, _, leaf = fqn.rpartition("\\")
        member = any(static) and not any(cd.get("qualified") for cd in sites)
        found = []
        for c in cands:
            node = self.g.nodes[c]
            if self._php_namespace(str(node.get("path"))) != space_of:
                continue
            owner = _owner_name(node)
            if (owner == leaf) if member else (node.get("name") == leaf and c not in self.methods):
                found.append(c)
        return found

    def _php_static_own(
        self, rel: str, name: str, sites: Sequence[Record], cands: list[str]
    ) -> list[str]:
        """`C::f()` where the one class called `C` declares `f`: that one, not a parent's."""
        if name in self.import_aliases.get(rel, {}) or not all(
            cd.get("receiver_static") for cd in sites
        ):
            return []
        classes = [
            c
            for c in self.by_name.get(name, ())
            if self.g.nodes[c].get("lang") == "php" and self.g.nodes[c].get("kind") == "class"
        ]
        if len(classes) != 1:
            return []
        return [m for m in self._scope_methods(classes[0], str(sites[0]["name"])) if m in cands]

    def _ruby_lexical(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], cands: list[str]
    ) -> list[str]:
        """`A.s` inside `module P`: Ruby looks `A` up in the lexical scope first, so `P::A`."""
        if self.parsed[rel].lang != "ruby" or callee == "new":
            return []
        heads = {str(cd.get("receiver_head") or "") for cd in sites}
        head = next(iter(heads), "")
        if len(heads) != 1 or not re.fullmatch(r"[A-Z]\w*", head):
            return []
        scope = re.split(r"\.|::", sym.qualname)[:-1]
        for depth in range(len(scope), 0, -1):
            want = ".".join([*scope[:depth], head, callee])
            if found := [c for c in cands if self.g.nodes[c].get("qualname") == want]:
                return found
        return []

    def _ruby_held(self, rel: str, head: str, sym: Symbol) -> set[str]:
        """The class a Ruby receiver surely holds: `self.class`; `@x`, a constant or a
        memoising reader that is only ever assigned `A.new` (or nil); else nothing."""
        if head == "self.class":
            return {_last_segment(sym.parent)} if sym.parent else set()
        span = 1, len(self._file_lines(rel))
        for cid in self.by_name.get(_last_segment(sym.parent or ""), ()):
            node = self.g.nodes[cid]
            if node.get("path") == rel and node.get("start_line", 0) <= sym.start_line:
                span = int(node.get("start_line") or 1), int(node.get("end_line") or 0)
        lines = self._file_lines(rel)
        if head.isidentifier() and head[:1].islower():  # `def a; @a ||= A.new; end`
            if any(self._declares(rel, a, b, head) for a, b in self._enclosing(rel, sym)) or not (
                reader := re.search(
                    rf"^[ \t]*def[ \t]+{head}[ \t]*(?:\(\))?[ \t]*\n\s*(@\w+)[ \t]*\|\|=[^\n]*\n[ \t]*end\b",
                    "\n".join(lines[span[0] - 1 : span[1]]),
                    re.M,
                )
            ):
                return set()
            head = reader[1]
        if not re.fullmatch(r"@\w+|[A-Z]\w*", head):
            return set()
        text = self._prepare(rel, "\n".join(lines[span[0] - 1 : span[1]]), frozenset())
        values = re.findall(
            rf"(?<![\w@$.:]){re.escape(head)}[ \t]*(?:\|\||&&)?=(?![=~>])[ \t]*([^\n#;]*)", text
        )
        found: set[str] = set()
        for value in values:
            made = re.fullmatch(
                r"(?:[A-Z]\w*::)*([A-Z]\w*)\.new(?:[ \t]*\((?:[^()]|\([^()]*\))*\))?[ \t]*"
                r"(?:(?:if|unless)\b.*)?",
                value.strip(),
            )
            if made:
                found.add(made[1])
            elif value.strip() != "nil":
                return set()
        return found

    def _enclosing(self, rel: str, sym: Symbol) -> list[tuple[int, int]]:
        """The lines of the functions `sym` is, or is nested in, innermost first."""
        spans = [(a, b) for a, b, _ in self._functions(rel) if a <= sym.start_line <= b]
        return sorted(spans, key=lambda s: s[1] - s[0])

    def _name_types(
        self, rel: str, prefix: str, name: str, sym: Symbol, keep: frozenset[str]
    ) -> tuple[set[str], bool]:
        """Declared types of `name` (`prefix` empty) or of the field `prefix.name`, and
        whether they are borrowed."""
        lang = self.parsed[rel].lang
        borrowed = False
        if prefix:
            # A field is typed by its owner's declarations only, never by a function's local.
            if prefix in ("self", "this", "$this"):
                owners = {_rust_owner(_last_segment(_untemplated(sym.parent or "")))} - {""}
            else:
                owners, borrowed = self._receiver_types(rel, prefix, sym)
                # `Registry.pool`: the prefix may be the class itself, unless it is a local.
                root = re.split(r"\.|->", prefix)[0]
                if not owners and not any(
                    self._declares(rel, a, b, root) or self._span_scan(rel, a, b, root, keep)
                    for a, b in self._enclosing(rel, sym)
                ):
                    owners, borrowed = {prefix}, False
            return set().union(*(self._field_types(rel, o, name, keep) for o in owners)), borrowed
        implicit = lang in _IMPLICIT_FIELD_LANGS
        local: set[str] = set()
        declared = False
        for a, b in self._enclosing(rel, sym):
            local = self._span_scan(rel, a, b, name, keep)
            declared = self._declares(rel, a, b, name)
            if local or declared:
                break
        # `node_ = x;` declares nothing where a bare name may be a field: the field's
        # type then says, unless the function itself names a repo or external type.
        # A declared local is never a field, nor another function's local, typed or not.
        if declared or (local and (not implicit or any(not t or t in self.by_name for t in local))):
            return local, False
        if implicit:
            for owner in reversed(re.split(r"\.|::", _untemplated(sym.qualname))[:-1]):
                if found := self._field_types(rel, owner, name, keep):
                    return found, False
        if local:
            return local, False
        if not declared:  # the function binds no such name itself: a fixture, or a global
            found = self._fixture_types(rel, name, sym, keep) or self._module_types(
                rel, name, sym, keep
            )
            if found:
                return found, False
        # Nothing in scope says: a fixture or a call result, typed as elsewhere in the file.
        return self._file_scan(rel, name, keep), True

    def _module_types(self, rel: str, name: str, sym: Symbol, keep: frozenset[str]) -> set[str]:
        """Types of the module or package binding `name`, declared outside every function,
        when the calling functions only read members through it (`v.Get()`), never bind it."""
        lang = self.parsed[rel].lang
        if lang not in _MODULE_SCOPE_LANGS and lang not in _JS_LANGS:
            return set()
        lines = self._file_lines(rel)
        other_use = rf"(?<![\w$@.])(?<!->){re.escape(name)}(?![\w$])(?![ \t]*(?:\.|->|\?\.|!!\.))"
        if any(
            re.search(other_use, "\n".join(lines[a - 1 : b])) for a, b in self._enclosing(rel, sym)
        ):
            return set()
        files = [rel]
        if lang == "go":
            files = self._go_packages[rel.rpartition("/")[0], rel.endswith("_test.go")]
        types: set[str] = set()
        for f in files:
            key = (f, name, keep)
            if key not in self._module_scans:
                self._module_scans[key] = self._scan(f, self._module_text(f), name, keep, (0, 0))
            types |= self._module_scans[key]
        return types

    @cached_property
    def _go_packages(self) -> dict[tuple[str, bool], list[str]]:
        """(directory, seen from a test) -> the Go files whose package-level names are visible."""
        found: dict[tuple[str, bool], list[str]] = defaultdict(list)
        for f, pf in self.parsed.items():
            if pf.lang == "go":
                home = f.rpartition("/")[0]
                found[home, True].append(f)
                if not f.endswith("_test.go"):
                    found[home, False].append(f)
        return found

    def _module_text(self, rel: str) -> str:
        """`rel`'s unindented lines outside every function, plus Go's `var (...)` blocks."""
        if rel not in self._module_texts:
            spans = [(a, b) for a, b, _ in self._functions(rel)]
            text = "\n".join(_blank_lines(self._file_lines(rel), spans))
            if self.parsed[rel].lang == "python":
                text = re.sub(r"(\"\"\"|''')[\s\S]*?\1", "", text)
            else:
                text = _sub_comments(_BLOCK_OR_TEMPLATE_RE, _TEMPLATE_RE, lambda m: "", text)
            kept, block = [], False
            for line in text.split("\n"):
                if block or not line[:1].isspace():
                    kept.append(line)
                block = (
                    not line.startswith(")")
                    if block
                    else bool(re.match(r"(?:var|const)[ \t]*\(", line))
                )
            self._module_texts[rel] = "\n".join(kept)
        return self._module_texts[rel]

    def _pytest_facts(self, rel: str) -> dict[str, Any]:
        if rel not in self._pytest:
            from .bindings import extract_pytest_facts

            self._pytest[rel] = extract_pytest_facts((self._file_text(rel) or "").encode())
        return self._pytest[rel]

    def _fixture_types(self, rel: str, name: str, sym: Symbol, keep: frozenset[str]) -> set[str]:
        """The repo class of the pytest fixture the calling test's parameter `name` binds to:
        the one such fixture visible here, typed by its annotation or what it constructs."""
        if self.parsed[rel].lang != "python":
            return set()
        lines, h = self._file_lines(rel), re.escape(name)
        for a, b, fn in self._functions(rel):
            if not a <= sym.start_line <= b:
                continue
            for test in self._pytest_facts(rel)["tests"]:
                if test["name"] != fn or not a <= test["start_line"] <= b:
                    continue
                if name not in test["params"]:
                    continue
                text = "\n".join(lines[a - 1 : b])
                body = _after_parens(text, text.find("(", text.find(f"def {fn}")))
                decorators = "\n".join(lines[max(0, a - 12) : b]).split(f"def {fn}")[0]
                if re.search(  # a nested parameter or an assignment rebinds it
                    rf"(?:\bdef[ \t]+\w+[ \t]*\(|\blambda\b)[^\n]*\b{h}\b"
                    rf"|(?m:^)(?:[ \t]*\()?[\w \t,*]{{0,200}}\b{h}\b[\w \t,*)]{{0,200}}=(?!=)",
                    body,
                ) or re.search(rf"parametrize\(\s*(?:\(\s*)?[\"'][^\"']*\b{h}\b", decorators):
                    return set()
                return self._fixture_value(rel, name, test["parent"], keep)
        return set()

    def _fixture_value(
        self, rel: str, name: str, cls: str | None, keep: frozenset[str]
    ) -> set[str]:
        parts = rel.split("/")[:-1]
        paths = ["/".join([*parts[:i], "conftest.py"]) for i in range(len(parts) + 1)]
        found = [
            (path, fix)
            for path in dict.fromkeys([*paths, rel])
            if path in self.parsed
            for fix in self._pytest_facts(path)["fixtures"]
            if fix["name"] == name
            and fix.get("parent") in ((None, cls) if path == rel else (None,))
        ]
        if len(found) != 1:
            return set()
        path, fix = found[0]
        for a, b, fn in self._functions(path):
            if fn != fix["fn_name"] or not a <= fix["start_line"] <= b:
                continue
            body = "\n".join(self._file_lines(path)[a - 1 : b])
            made = _return_type("python", body, fn)
            returns = [
                r.rstrip(" \t\r")
                for r in re.findall(r"(?m)^[ \t]*(?:return|yield)\b[ \t]*(.*)$", body)
            ]
            if not made and len(returns) == 1:
                call = re.match(r"((?:\w+\.)*)([A-Z]\w*)\(", returns[0])
                if call and not _after_parens(returns[0], call.end() - 1):
                    made = "" if self._external_qualifier(path, call[1]) else call[2]
                elif returns[0].isidentifier():
                    types = self._span_scan(path, a, b, returns[0], keep) - {"def"}
                    made = next(iter(types)) if len(types) == 1 else ""
            named = [c for c in self.by_name.get(made, ()) if self.g.nodes[c]["kind"] == "class"]
            classes = self._drop_nested(named, True)  # not a test-local namesake
            external = made in self.external_names.get(path, ())
            return {made} if len(classes) == 1 and not external else set()
        return set()

    def _file_lines(self, rel: str) -> list[str]:
        if rel not in self._lines:
            self._lines[rel] = (self._file_text(rel) or "").split("\n")
        return self._lines[rel]

    def _span_scan(
        self, rel: str, first: int, last: int, name: str, keep: frozenset[str]
    ) -> set[str]:
        """`_scan` of one function's lines."""
        key = (rel, first, last, name, keep)
        if key not in self._span_scans:
            text = "\n".join(self._file_lines(rel)[first - 1 : last])
            self._span_scans[key] = self._scan(rel, text, name, keep, (first, last))
        return self._span_scans[key]

    def _declares(self, rel: str, first: int, last: int, name: str) -> bool:
        """Whether the function on those lines declares `name` itself."""
        text = "\n".join(self._file_lines(rel)[first - 1 : last])
        pattern = _declaration_re(self.parsed[rel].lang, name)
        return any(_line_hits(pattern, text, name.lstrip("$@")))

    def _file_scan(self, rel: str, name: str, keep: frozenset[str]) -> set[str]:
        """`_scan` of the whole file."""
        key = (rel, name, keep)
        if key not in self._file_scans:
            text = self._file_text(rel) or ""
            found: set[str] = set()
            if name.lstrip("$@") in text:
                if (rel, keep) not in self._prepared:
                    self._prepared[rel, keep] = self._prepare(rel, text, keep)
                text = self._prepared[rel, keep]
                found = self._declarations(rel, text, name, keep, (1, len(self._file_lines(rel))))
            self._file_scans[key] = found
        return self._file_scans[key]

    def _functions(self, rel: str) -> list[tuple[int, int, str]]:
        """(first line, last line, name) of every function and method in `rel`."""
        if rel not in self._spans:
            self._spans[rel] = [
                (s.start_line, s.end_line, s.name)
                for s in self.parsed[rel].symbols
                if s.kind in ("function", "method")
            ]
        return self._spans[rel]

    def _class_ids(self, rel: str, name: str) -> list[str]:
        """Types called `name` whose fields code in `rel` may mean."""
        ids = [
            c
            for c in self.by_name.get(name, ())
            if self.g.nodes[c].get("kind") not in ("function", "method", "impl", "extension")
        ]
        if self.parsed[rel].lang == "go":  # one package is one directory
            home = rel.rpartition("/")[0]
            return [c for c in ids if str(self.g.nodes[c].get("path")).rpartition("/")[0] == home]
        return [c for c in ids if self.g.nodes[c].get("path") == rel] or ids

    def _field_types(self, rel: str, owner: str, name: str, keep: frozenset[str]) -> set[str]:
        """Declared types of the field `name` of `owner` or its bases, wherever those are
        declared (a C++ header, another Go file, a Rust struct)."""
        key = (rel, owner, name, keep)
        if key not in self._field_memo:
            todo, seen = [owner], set()
            found: set[str] = set()
            while todo and not found:
                cls = todo.pop()
                if cls in seen:
                    continue
                seen.add(cls)
                for cid in self._class_ids(rel, cls):
                    node = self.g.nodes[cid]
                    lines = int(node.get("start_line") or 1), int(node.get("end_line") or 0)
                    text = self._class_text(cid, name)
                    found |= self._scan(str(node.get("path")), text, name, keep, lines)
                    todo += [
                        _last_segment(re.split(r"[<(\[]", b)[0].strip())
                        for b in self.class_bases.get(cid, ("", []))[1]
                    ]
            self._field_memo[key] = found
        return self._field_memo[key]

    def _class_text(self, cid: str, name: str) -> str:
        """The class's declaration without its methods' bodies (constructors kept), plus
        every `self.name =` in it."""
        if cid not in self._class_bodies:
            node = self.g.nodes[cid]
            rel = str(node.get("path"))
            first, last = int(node.get("start_line") or 1), int(node.get("end_line") or 0)
            lines = self._file_lines(rel)
            keep = _CONSTRUCTORS | {str(node.get("name"))}
            inner = [
                (a, b)
                for a, b, fn in self._functions(rel)
                if first <= a and b <= last and fn not in keep
            ]
            built = {
                n - first
                for a, b, fn in self._functions(rel)
                if first <= a and b <= last and fn in keep
                for n in range(a + _signature_lines(lines[a - 1 : b]), b + 1)
            }
            self._class_bodies[cid] = (
                _blank_lines(lines, inner)[first - 1 : last],
                lines[first - 1 : last],
                built,
            )
        kept, body, built = self._class_bodies[cid]
        lang = self.parsed[str(self.g.nodes[cid].get("path"))].lang
        # A constructor's own local is no field: `Wrong db = ...`, `var db`, `db = X()`.
        # A line with a modifier declares a field there (`public Level $level = x`).
        pattern = _declaration_re(lang, name)
        if lang in _TYPE_FIRST_LANGS:
            pattern += rf"|[\w>\]*&][ \t]+[*&]?{re.escape(name)}[ \t]*[=;]"
        local = _compiled(rf"(?!.*\b(?:public|private|protected|readonly)\b).*?(?:{pattern})")
        literal = name.lstrip("$")  # both patterns need it, and most lines lack it
        kept = [
            "" if i in built and literal in ln and local.match(ln) else ln
            for i, ln in enumerate(kept)
        ]
        assigned = _compiled(rf"(?:self|this)(?:\.|->){re.escape(literal)}\s*[:=]")
        return "\n".join(kept + [ln for ln in body if literal in ln and assigned.search(ln)])

    def _scan(
        self, rel: str, text: str, name: str, keep: frozenset[str], span: tuple[int, int]
    ) -> set[str]:
        """Types `name` is declared or built with in `text` (lines `span` of `rel`). A qualified external
        type (`strings.Builder`) yields "": declared, but no repo type."""
        if name.lstrip("$@") not in text:
            return set()
        return self._declarations(rel, self._prepare(rel, text, keep), name, keep, span)

    def _prepare(self, rel: str, text: str, keep: frozenset[str]) -> str:
        """`text` without what hides a declared type: `const`, lifetimes, wrappers."""
        lang = self.parsed[rel].lang
        if lang == "cpp":
            text = re.sub(r"\bconst\b", " ", text)
        elif lang == "rust":
            text = re.sub(r"&[ \t]*'\w+", "&", text)

        if lang == "ruby":  # `Ext::Client.new`: no repo class
            text = _QUALIFIED_NAME_RE[lang].sub(
                lambda m: "ExternalType__" if self._bound_outside(rel, m[0]) else m[0], text
            )
        elif lang == "php":
            text = self._php_leaves(rel, text)

        def unwrap(m: re.Match[str]) -> str:
            """`Arc<Repo>` -> `Repo`, unless the repo declares its own `Arc`."""
            known = m[1] in _WRAPPER_API and m[1] not in self.by_name
            return m[2] if known and m[1] not in keep else m[0]

        while "<" in text:  # innermost wrappers first, until none is left
            text, before = _WRAPPER_RE.sub(unwrap, text), text
            if text == before:
                break
        return text

    def _php_leaves(self, rel: str, text: str) -> str:
        """`Lib\\A $x` declares an `A`; `\\Vendor\\A $x` declares no repository class."""
        return _QUALIFIED_NAME_RE["php"].sub(
            lambda m: (
                "ExternalType__" if self._bound_outside(rel, m[0]) else m[0].rpartition("\\")[2]
            ),
            text,
        )

    def _call_result(self, name: str) -> bool:
        """Whether `x = name()` leaves `x` untyped: a repo function's result. A class is a
        construction; an unknown name may be one, and still shadows the file's other `x`."""
        kinds = {self.g.nodes[c].get("kind") for c in self.by_name.get(name, ())}
        return bool(kinds) and kinds <= {"function", "method", "impl", "extension"}

    def _declarations(
        self, rel: str, text: str, name: str, keep: frozenset[str], span: tuple[int, int]
    ) -> set[str]:
        """The type names declaring or building `name` in prepared `text`."""
        lang = self.parsed[rel].lang
        h = re.escape(name.removeprefix("$")) if lang == "php" else re.escape(name)
        var = rf"\$?{h}" if lang == "php" else h
        # Go writes `p Pool` with nothing between; elsewhere that is prose.
        sep = "?" if lang == "go" else ""
        # `p, q *DB`, `var a, b T`: every name of a Go group has the type (not `a, b := f()`).
        group = r"(?:(?:[ \t]*,[ \t]*\w+)+(?=[ \t]+[*&\[\w]))?" if lang == "go" else ""
        types: set[str] = set()
        pattern = (
            rf"\b(?<!\w\.)(?<!\w::)((?:\w+(?:\.|::))*)((?:\w+[ \t]*\|[ \t]*){{0,50}}\w+)(?:<[^;(){{}}=\n]{{0,200}}>)?"
            rf"[ \t&*?\[\]]+(?={var}(?![\w$]|[ \t]*(?:\.|->)))"  # `T x`, never `&& x.m()`
            rf"|(?<![\w$@]){var}(?![\w$]){group}[ \t]*(?::[ \t]*|:?=[ \t]*|[ \t](?=[*&])){sep}"
            rf"((?:(?:new|mut)[ \t]+|[&*])*)((?:\w+(?:\.(?!new\b)|::(?!new\b)))*)(\w+)(?!\w|->|\.(?!new\b)|::(?!new\b))"
            # `T::new()` is a `T`; `T::new().build()` is whatever `build` returns.
            rf"(?!::new\((?:[^()]|\([^()]*\))*\)\s*\.)"
        )
        literal = name.removeprefix("$") if lang == "php" else name
        # Only the `T::new(..)` lookahead reads past the line.
        hits = (
            _compiled(pattern).finditer(text)
            if "::new(" in text and literal in text
            else _line_hits(pattern, text, literal)
        )
        for m in hits:
            q1, a, prefix, q2, b = m.groups("")
            qualifier, names = (q1, a.split("|")) if a else (q2, [b])
            if self._external_qualifier(rel, qualifier):
                types.add("")
                continue
            elif (
                b and "new" not in prefix and text.startswith("(", m.end()) and self._call_result(b)
            ):
                rest = _after_parens(text, m.end())
                if made := self._returned_type(b, qualifier, rest, keep, rel, span):
                    types.add(made)
            else:
                found = {t.strip() for t in names} - _NOT_TYPES
                types |= {
                    _RepoType(t) if self._repo_qualified(rel, qualifier, t) else t for t in found
                }
        types |= self._more_results(rel, lang, var, text, keep, span)
        return types

    def _more_results(
        self,
        rel: str,
        lang: str,
        var: str,
        text: str,
        keep: frozenset[str],
        span: tuple[int, int],
    ) -> set[str]:
        """Go's `c, engine := f()` (`c` is `f`'s first result) and `c := x.(*T)`; PHP's
        `$c = $this->f()`."""
        found: set[str] = set()
        call = ""
        if lang == "go":
            lhs = rf"(?<![\w.,])(?<!, ){var}"
            call = rf"{lhs}(?:[ \t]*,[ \t]*\w+){{1,50}}[ \t]*:?=[ \t]*((?:\w+\.)?)(\w+)(?=\()"
            asserted = rf"{lhs}(?:[ \t]*,[ \t]*\w+)?[ \t]*:?=[ \t]*[\w.]+\.\(\*?(\w+)\)"
            found = set(re.findall(asserted, text)) - _NOT_TYPES
        elif lang == "php":
            call = rf"{var}[ \t]*=[ \t]*\$(this)->(\w+)(?=\()"
        for m in re.finditer(call, text) if call else ():
            rest = _after_parens(text, m.end())
            if made := self._returned_type(m[2], m[1], rest, keep, rel, span):
                found.add(made)
        return found

    def _returned_type(
        self,
        name: str,
        qualifier: str,
        rest: str,
        keep: frozenset[str],
        caller: str,
        span: tuple[int, int],
    ) -> str:
        """The repo type `x = name()` gets from the function that call surely reaches, else ""."""
        if rest.startswith((".", "->", "?", "!", "::")):
            return ""  # `name().build()`
        target = self._sure_callee(caller, name, qualifier, span)
        node = self.g.nodes.get(target or "", {})
        if node.get("kind") not in _CALLABLE_KINDS:
            return ""
        rel, lang = str(node.get("path")), str(node.get("lang"))
        signature = self._prepare(rel, str(node.get("signature") or ""), keep)
        made = _return_type(lang, signature, name)
        kinds = {self.g.nodes[c].get("kind") for c in self.by_name.get(made, ())}
        return made if kinds - _NEVER_CALLED - _CALLABLE_KINDS else ""

    def _sure_callee(
        self, rel: str, name: str, qualifier: str, span: tuple[int, int]
    ) -> str | None:
        """The one function every `qualifier.name()` on those lines of `rel` gets a certain
        CALLS edge to, by the same resolution that emits the edges."""
        head = qualifier.rstrip(".:->").lstrip("$")
        key = (rel, name, head, span)
        if key in self._callees:
            return self._callees[key]
        if self._resolving >= _MAX_RETURN_CHAIN:
            return None
        self._callees[key] = None  # `x = x.next()` asks for itself
        self._resolving += 1
        found: set[str | None] = set()
        for sym, parent, calls in self._call_sites(rel).get(name, ()):
            sites = [
                cd
                for cd in calls
                if span[0] <= (cd.get("line") or 0) <= span[1]
                and str(cd.get("receiver_head") or "").rpartition("\\")[2].lstrip("$") == head
            ]
            if sites:
                found.add(self._sure_target(rel, sym, parent, name, sites))
        self._resolving -= 1
        self._callees[key] = found.pop() if len(found) == 1 else None
        return self._callees[key]

    def _call_sites(self, rel: str) -> dict[str, list[tuple[Symbol, Symbol | None, list[Record]]]]:
        if rel not in self._sites:
            symbols = self.parsed[rel].symbols
            by_key = {symbol_key(s): s for s in symbols}
            index: dict[str, list[tuple[Symbol, Symbol | None, list[Record]]]] = defaultdict(list)
            for sym in symbols:
                named: dict[str, list[Record]] = defaultdict(list)
                for cd in getattr(sym, "call_details", []):
                    named[cd["name"]].append(cd)
                parent = by_key.get(symbol_parent_key(sym) or "")
                for name, calls in named.items():
                    index[name].append((sym, parent, calls))
            self._sites[rel] = index
        return self._sites[rel]

    def _sure_target(
        self,
        rel: str,
        sym: Symbol,
        parent: Symbol | None,
        name: str,
        sites: list[Record],
    ) -> str | None:
        lang = self.parsed[rel].lang
        verdicts = [
            self.receivers.resolve(rel, sym, cd) if lang in BINDING_LANGS else None for cd in sites
        ]
        if any(verdicts):
            targets = {t for v in verdicts for t in (v.targets if v else ("",))}
        else:
            in_type = bool(sym.parent) and not (
                parent is not None and parent.kind in ("function", "method")
            )
            facts = _call_facts(sites, parent, in_type, lang in IMPLICIT_THIS_LANGS)
            sid = f"sym:{rel}::{symbol_key(sym)}"
            d = self._decide(rel, sym, sid, name, facts, in_type)
            targets = set() if d.guessed or d.unknown else set(d.chosen)
        target = targets.pop() if len(targets) == 1 else ""
        return target if target and self._reaches(rel, sym, name, target, sites) else None

    def _reaches(
        self, rel: str, sym: Symbol, name: str, target: str, sites: Sequence[Record]
    ) -> bool:
        """A `self.f()`, `this.f()` or bare call of a member reaches only the caller's own
        class, or a base when every base is the repo's."""
        receivers = {cd.get("receiver") for cd in sites}
        node = self.g.nodes[target]
        if "self" not in receivers:
            if "none" not in receivers or target not in self.methods:
                return True
            if self.parsed[rel].lang not in IMPLICIT_THIS_LANGS:
                return False  # a bare call never names a method there
        if _owner_name(node) == _rust_owner(_last_segment(_untemplated(sym.parent or ""))):
            return True
        cls_id = f"sym:{rel}::{symbol_parent_key(sym)}"
        if target not in self.base_methods(cls_id, name):
            return False
        # With one superclass, the repo class that declares it overrides anything an unseen
        # ancestor has. An interface's default does not.
        if self.parsed[rel].lang in _ONE_SUPERCLASS_LANGS and not any(
            self.g.nodes[c].get("kind") in ("interface", "protocol")
            for c in self.by_name.get(_owner_name(node), ())
        ):
            return True
        return not self._has_unresolved_base(cls_id)

    def _external_qualifier(self, rel: str, qualifier: str) -> bool:
        """`strings.` in a Go file, `std::` in C++, another crate's path in Rust."""
        if not qualifier:
            return False
        root = re.split(r"\.|::", qualifier)[0]
        lang = self.parsed[rel].lang
        if lang == "cpp":
            return root == "std"
        if lang == "rust":
            return self._rust_external_path(rel, f"{qualifier}_")
        return root in self.external_names.get(rel, ())

    def _repo_qualified(self, rel: str, qualifier: str, name: str) -> bool:
        """Whether `qualifier` is the package of a repository `name` that the bare name, in
        `rel`, would not mean."""
        if not qualifier or not self._bound_outside(rel, name):
            return False
        return any(
            qualifier.rstrip(".")
            in _PACKAGE_RE.findall(self._file_text(str(self.g.nodes[c].get("path"))) or "")
            for c in self.by_name.get(name, ())
        )

    def _members_of(
        self, types: set[str], callee: str, cands: list[str], rel: str = ""
    ) -> list[str]:
        """`cands` that a value of one of `types` has: declared there or inherited."""
        outside: set[str] = set()
        if rel:
            # An external type has no repo members, but the repo may extend it.
            gone = {
                t for t in types if not isinstance(t, _RepoType) and self._bound_outside(rel, t)
            }
            outside = {t for t in gone if not self._is_type(t)}
            types = types - gone
            aliases = self.import_aliases.get(rel, {})
            types |= {  # `use a.Client as Base`: a `Base` here is a `Client`
                aliases[t][1] or "" for t in types if t in aliases and t not in self.by_name
            }
        inherited = {
            m
            for t in types
            for cid in self.by_name.get(t, ())
            if self.g.nodes[cid].get("kind") not in ("function", "method")
            for m in self._unhidden(cid, callee)
        }
        return [
            c for c in cands if c in inherited or _owner_name(self.g.nodes[c]) in types | outside
        ]

    def _unhidden(self, cid: str, callee: str) -> list[str]:
        """The inherited `callee`s a value of class `cid` can still run: PHP and Ruby have no
        overloads, so the class's own method hides them. Ruby keeps them where the text leaves
        room: a `prepend` comes first, and `def self.x` is another method."""
        inherited = self._base_methods_with_uncertainty(cid, callee)[0]
        lang = self.g.nodes.get(cid, {}).get("lang")
        if lang not in ("php", "ruby") or not (own := self._scope_methods(cid, callee)):
            return inherited
        if lang == "php":
            return []

        def plain(nid: str) -> bool:
            node = self.g.nodes[nid]
            text = self._file_text(str(node.get("path"))) or ""
            return not re.search(r"\bprepend\b|<<[ \t]*self\b", text) and bool(
                re.match(rf"\s*def[ \t]+{re.escape(callee)}(?![\w?!=.])", self._start_line(node))
            )

        return [m for m in inherited if not (all(map(plain, own)) and plain(m))]

    def _declared_target(
        self,
        rel: str,
        sym: Symbol,
        callee: str,
        chosen: list[str],
        sites: Sequence[Record],
        all_cands: list[str],
    ) -> tuple[list[str], bool]:
        """`pool.Return()` after `var pool = new Pool()`: that type's method, not a same-named
        one that only sits in the caller's file, class or directory. Empty keeps `chosen`: the
        source does not say, or `chosen` already is that type's (or a subtype's) method.
        With it, whether that type is borrowed."""
        if self.parsed[rel].lang not in _DECLARED_TYPE_LANGS or not sites:
            return [], False
        heads = {str(cd.get("receiver_head") or "") for cd in sites}
        if not all(cd.get("receiver") == "other" for cd in sites):
            return [], False
        ruby = self.parsed[rel].lang == "ruby"
        types: set[str] = set()
        borrowed = False
        guards = False
        for head in sorted(heads):  # `x.m(); y.m()`: every receiver must say its type
            if self.parsed[rel].lang == "php":
                head = self._php_leaves(rel, head)
            if (
                head[:1].isupper() and not _constructed_type(head) and not ruby  # Ruby `X = A.new`
            ) or not (
                _constructed_type(head)
                or (ruby and head == "self.class")
                or re.fullmatch(r"(?:[$@]?\w+(?:\.|->))?[$@]?\w+", head)
                or re.fullmatch(r"\$this->\w+\(\)", head)
            ):
                return [], False
            found, far = self._receiver_types(rel, head, sym, _wrappers_owning(callee))
            if guarded := self._php_instanceof(rel, head, sym, sites):
                found, far, guards = (set() if far else found) | guarded, False, True
            if not found:
                return [], False
            types |= found
            borrowed = borrowed or far
        typed = self._members_of(types, callee, all_cands, rel)
        if (
            self.parsed[rel].lang == "cpp"
            and not (typed and set(typed) & set(chosen))
            and self._declares_virtual(types, callee)
        ):
            # Any subclass's may run: all of them, not the one that sits in this file. A pure
            # virtual has no definition of its own.
            subs = [c for c in all_cands if self._is_subtype_member(c, types)]
            if set(chosen) <= set(subs):
                return list(dict.fromkeys([*chosen, *typed, *subs])), borrowed
            typed = typed or subs
        if not typed:
            return [], False
        fits = [c for c in chosen if c in typed or self._is_subtype_member(c, types)]
        # A Go interface's implementations declare no base: any match keeps them all.
        structural = self.parsed[rel].lang == "go" and any(
            self.g.nodes[c].get("kind") == "interface"
            for t in types
            for c in self.by_name.get(t, ())
        )
        # A guard types the call for this question only: say so even when nothing narrows.
        # A borrowed type is a hint: it never takes a candidate away.
        if fits and (structural or borrowed or (len(fits) == len(chosen) and not guards)):
            return [], False
        return list(dict.fromkeys([*typed, *fits])), borrowed

    def _php_instanceof(
        self, rel: str, head: str, sym: Symbol, sites: Sequence[Record]
    ) -> set[str]:
        """The classes `if ($x instanceof A) { .. }`, `assert(..)` or a returning guard make
        `$x` hold at every one of `sites`; else nothing."""
        if self.parsed[rel].lang != "php" or not re.fullmatch(r"\$\w+", head):
            return set()
        lines = self._file_lines(rel)[sym.start_line - 1 : sym.end_line]
        text = self._php_leaves(rel, "\n".join(lines))
        if "instanceof" not in text:
            return set()
        test = rf"{re.escape(head)}[ \t]+instanceof[ \t]+(\w+)"
        spans: list[tuple[str, int, int]] = []  # (class, first line, last line) of the body
        for m in re.finditer(rf"\bif\s*\(\s*{test}(?![^{{]*\|\|)[^{{;]*\{{", text):
            depth, end = 1, len(text)
            for brace in re.finditer(r"[{}]", text[m.end() :]):
                depth += 1 if brace[0] == "{" else -1
                if not depth:
                    end = m.end() + brace.start()
                    break
            spans.append((m[1], text.count("\n", 0, m.end()), text.count("\n", 0, end)))
        guard = (
            rf"\bassert\s*\(\s*{test}\s*\)"
            rf"|\bif\s*\(\s*!\s*\(?\s*{test}\s*\)?\s*\)\s*\{{?\s*(?:return|throw|continue)\b"
        )
        for m in re.finditer(guard, text):
            spans.append((m[1] or m[2], text.count("\n", 0, m.end()), len(lines)))
        found: set[str] = set()
        for cd in sites:
            line = int(cd.get("line") or 0) - sym.start_line
            holding = {name for name, first, last in spans if first <= line <= last}
            if not holding:
                return set()
            found |= holding
        return found

    def _is_subtype_member(self, nid: str, types: set[str]) -> bool:
        """Whether `nid`'s class extends or implements one of `types`, at any depth."""
        return _owner_name(self.g.nodes[nid]) in self._subtype_names(frozenset(types))

    def _subtype_names(self, types: frozenset[str]) -> set[str]:
        """The names of the classes below `types`. Walked down from `types`, once per run of
        asks: walking up from every same-named method is cubic in a deep hierarchy."""
        if types != self._last_subtypes[0]:
            todo, found = list(types), set[str]()
            while todo:
                for name in self._subclasses.get(todo.pop(), ()):
                    if name not in found:
                        found.add(name)
                        todo.append(name)
            self._last_subtypes = (types, found)
        return self._last_subtypes[1]

    @cached_property
    def _subclasses(self) -> dict[str, list[str]]:
        """Base name -> the names of the classes that list it."""
        found: dict[str, list[str]] = defaultdict(list)
        for cid, (_rel, bases) in self.class_bases.items():
            for base in bases:
                found[_last_segment(re.split(r"[<(\[]", base)[0].strip())].append(
                    str(self.g.nodes[cid].get("name"))
                )
        return found

    def _typed_receiver(
        self, rel: str, sym: Symbol, callee: str, cd: Record, cands: list[str]
    ) -> bool:
        """Whether something in the caller's scope says what the receiver of `cd` is, for one
        of `cands`."""
        if cd.get("receiver") != "other" or cd.get("receiver_static"):
            return True
        # A parameter or local of the same name is not the module or class it shadows.
        head = str(cd.get("receiver_head") or "")
        shadowed = bool(cd.get("shadowed"))
        # `inst.run = ..; inst.run()` on a parameter: that very object's member.
        sibling = bool(cd.get("local")) and sym.qualname.startswith(f"{head}.")
        if (shadowed or sibling) and any(
            self.g.nodes[c].get("path") == rel
            and self.g.nodes[c].get("qualname") == f"{head}.{callee}"
            for c in cands
        ):
            return True
        if not shadowed and any(self.names_home(rel, cd, c) for c in cands):
            return True
        if head in _OWN_CLASS_HEADS:
            return True
        hint = str(cd.get("receiver_type") or "").partition(":")[2].rpartition(".")[2]
        types, borrowed = self._receiver_types(rel, head, sym, _wrappers_owning(callee))
        types = (set() if borrowed else types) | ({hint} - {""})
        # `class Index(View)` inside a function, then `Index.as_view()`: the head is a class.
        if any(
            self.g.nodes[c].get("kind") not in ("function", "method")
            and (not shadowed or self._in_scope(sym, [c]))  # a local class is itself
            for c in self.by_name_path.get((head, rel), ())
        ):
            types.add(head)
        if self._members_of(types, callee, cands, rel):
            return True
        return (
            not shadowed
            and self.parsed[rel].lang in _JS_LANGS
            and any(self._js_object_member(rel, self.g.nodes[c], cd) for c in cands)
        )

    def _unknown_receiver(
        self,
        rel: str,
        sym: Symbol,
        callee: str,
        chosen: list[str],
        res_kind: str,
        sites: Sequence[Record],
    ) -> bool:
        """Every call is `x.m()` on a value nothing types: matching it by name is a guess."""
        return (
            bool(chosen)
            and bool(sites)
            and res_kind not in ("static_type", "base_class", "self_recursive")
            # A Lua candidate is already held to the table the call names (`_lua_reachable`).
            and self.parsed[rel].lang != "lua"
            and not any(self._typed_receiver(rel, sym, callee, cd, chosen) for cd in sites)
        )

    def _only_named(self, callee: str, sites: Sequence[Record]) -> bool:
        """Swift `.x()` where the repository has one `x`, function or enum case: a member of
        a type only the compiler knows, but no other is in the running."""
        if not all(cd.get("implicit_member") for cd in sites):
            return False
        owners = {
            self.g.nodes[c].get("qualname", "").rpartition(".")[0]
            for c in self.by_name.get(callee, ())
        }
        return len(owners) == 1 and callee not in self._swift_cases

    def _is_static(self, target: str) -> bool:
        signature = str(self.g.nodes[target].get("signature") or "")
        return re.search(r"\b(?:static|class)\b[^(\n]*\bfunc\b", signature) is not None

    @cached_property
    def _swift_cases(self) -> set[str]:
        """The enum cases with values, which `.x(..)` also builds and no symbol records."""
        form = r"^[ \t]*(?:indirect[ \t]+)?case[ \t]+(\w+)[ \t]*\("
        return {
            name
            for rel, pf in self.parsed.items()
            if pf.lang == "swift"
            for name in re.findall(form, self._file_text(rel) or "", re.M)
        }

    def _past_external_embed(
        self, rel: str, sym: Symbol, target: str, sites: Sequence[Record]
    ) -> bool:
        """Go `s.Lock()` where `s`'s struct embeds `sync.Mutex`: the method promoted from
        outside may well be the one, not another type's `Lock`."""
        if self.parsed[rel].lang != "go":
            return False
        owner = _owner_name(self.g.nodes[target])
        heads = {str(cd.get("receiver_head") or "") for cd in sites} - {""}
        typed = [self._receiver_types(rel, head, sym) for head in sorted(heads)]
        if ({owner}, False) in typed:
            return False  # a site calls it on the type that declares it
        for types, _ in typed:
            for cid in (c for t in types - {owner} for c in self.by_name.get(t, ())):
                node = self.g.nodes[cid]
                path = str(node.get("path"))
                first, last = int(node.get("start_line") or 1), int(node.get("end_line") or 0)
                body = "\n".join(self._file_lines(path)[first - 1 : last])
                embedded = re.findall(
                    r"(?:^|[{;])[ \t]*\*?(\w+)\.\w+[ \t]*(?=$|[;}`/\[])", body, re.M
                )
                if self.external_names.get(path, set()).intersection(embedded):
                    return True
        return False

    def _past_external_base(
        self, rel: str, sym: Symbol, callee: str, target: str, sites: Sequence[Record]
    ) -> bool:
        """`self.m()` or a bare member call that neither the class nor its repo bases define,
        under a base the graph cannot see: that base's `m` may well be the one."""
        receivers = {cd.get("receiver") for cd in sites}
        bare_member = (
            receivers == {"none"}
            and not self._only_named(callee, sites)  # `.x()` is no `self.x()`
            and self.parsed[rel].lang in IMPLICIT_THIS_LANGS
            and target in self.methods
            and self.g.nodes[target].get("kind") in _CALLABLE_KINDS  # not `new X()`
            and callee not in self.import_bound.get(rel, {})  # a static import names it
        )
        # `self.class.m` and `U.m` inside `U` ask the same chain as `self.m`.
        own_class = ("self.class", _last_segment(_untemplated(sym.parent or "")) or "self.class")
        receivers = {
            "self" if cd.get("receiver_head") in own_class else cd.get("receiver") for cd in sites
        }
        if receivers != {"self"} and not bare_member:
            return False
        cls_id = f"sym:{rel}::{symbol_parent_key(sym)}"
        return (
            _owner_name(self.g.nodes[target]) not in _untemplated(sym.qualname).split(".")
            and not self._extends_own(sym, target)
            and self._past_lineage(cls_id, target, callee)
        )

    def _past_lineage(self, cls_id: str, target: str, callee: str) -> bool:
        """Whether `cls_id` has a base outside the repository and `target` is in none of the
        repo classes, traits (`use HasEvents;`) or modules (`include X`) it is made of."""
        owner = _owner_name(self.g.nodes[target])
        todo, seen, external = [cls_id, *self._rust_sibling_impls(cls_id)], set(), False
        while todo:
            cid = todo.pop()
            if cid in seen:
                continue
            seen.add(cid)
            if target in self._scope_methods(cid, callee):
                return False
            node = self.g.nodes.get(cid, {})
            rel, lang = str(node.get("path")), node.get("lang")
            mixed = self._mixins(cid) if lang in ("php", "ruby") else set()
            if owner in mixed:
                return False
            todo += [c for name in sorted(mixed) for c in self._class_ids(rel, name)]
            crel, bases = self.class_bases.get(cid, ("", []))
            for base in bases:
                matched, named = self.match_bases(crel, base, exclude_sid=cid)
                if lang == "php":
                    matched = self._php_base(crel, base, matched, named)
                external = external or not matched
                todo += matched
        return external

    def _rust_sibling_impls(self, cls_id: str) -> list[str]:
        """The other blocks of an impl's type: `self.m()` in `impl Display for Foo` may be a
        default method of the trait in `impl Greet for Foo`."""
        node = self.g.nodes.get(cls_id, {})
        if node.get("lang") != "rust" or node.get("kind") != "impl":
            return []
        same = self.by_name.get(node["name"], ())
        # Two types of one name: only the blocks of this file are known to be this one's.
        if sum(self.g.nodes[c].get("kind") in ("struct", "enum", "union") for c in same) > 1:
            return [c for c in same if self.g.nodes[c].get("path") == node.get("path")]
        return list(same)

    def _php_base(self, rel: str, base: str, matched: list[str], named: list[str]) -> list[str]:
        """A PHP base for lineage: `use A\\B\\Model as Eloquent;` names its file, and a name
        with no alias is first its own namespace's (directory's) class."""
        if self._bound_outside(rel, base.strip()):
            return []
        if alias := self.import_aliases.get(rel, {}).get(base):
            fqn = str(alias[0]).strip("\\")
            tail = "/".join(fqn.split("\\")[-2:]) + ".php"
            space = fqn.rpartition("\\")[0]
            return matched or [
                c
                for c in self.by_name.get(alias[1] or "", ())
                # PSR-4 need not mirror the namespace in directories; the file declares it.
                if str(self.g.nodes[c].get("path")).endswith(tail)
                or (space and self._php_namespace(str(self.g.nodes[c].get("path"))) == space)
            ]
        home = rel.rpartition("/")[0]
        near = [c for c in named if str(self.g.nodes[c].get("path")).rpartition("/")[0] == home]
        return near or matched or named

    def _php_namespace(self, rel: str) -> str:
        for line in self._file_lines(rel):
            if m := re.match(r"\s*(?:<\?php\s+)?namespace\s+([\w\\]+)\s*[;{]", line):
                return m[1]
        return ""

    def _mixins(self, cid: str) -> set[str]:
        if cid not in self._mixed:
            self._mixed[cid] = self._read_mixins(cid)
        return self._mixed[cid]

    def _read_mixins(self, cid: str) -> set[str]:
        node = self.g.nodes[cid]
        body = self._file_lines(str(node.get("path")))[
            int(node.get("start_line") or 1) - 1 : int(node.get("end_line") or 0)
        ]
        found = re.findall(
            r"(?m)^[ \t]+(?:use|include|extend|prepend)[ \t]+((?:[\\\w:]+[ \t]*,\s*)*[\\\w:]+)",
            "\n".join(body),
        )
        rel = str(node.get("path"))
        return {
            _last_segment(n.strip().rpartition("\\")[2])
            for m in found
            for n in m.split(",")
            if not self._bound_outside(rel, n.strip())  # `include Ext::M` is no repo `M`
        } - {""}

    def _not_a_member(self, rel: str, cands: list[str], sites: Sequence[Record]) -> set[str]:
        """Candidates the receiver rules out. Java/C# `x.Retry()` is a method call: never a class
        (or constructor) called `Retry`. Rust `fs::read()` names a module or a primitive: never
        a method of some other type."""
        if self.parsed[rel].lang == "rust" and sites:
            paths = [
                str(cd.get("receiver_head") or "") for cd in sites if cd.get("receiver_static")
            ]
            leaves = {path.rpartition("::")[2] for path in paths}
            if len(paths) < len(sites) or not all(leaf[:1].islower() for leaf in leaves):
                return set()
            out = {
                c
                for c in cands
                if self.g.nodes[c].get("kind") == "method"
                and _owner_name(self.g.nodes[c]) not in leaves
            }
            # `server::run()` beside a `run` of this file: the named module's, when it has one.
            if any(
                _owner_name(self.g.nodes[c]) in leaves
                or any(_in_module(str(self.g.nodes[c].get("path")), leaf) for leaf in leaves)
                for c in cands
                if c not in out
            ):
                out |= {
                    c
                    for c in cands
                    if self.g.nodes[c].get("path") == rel
                    and self.g.nodes[c].get("kind") == "function"
                    and _owner_name(self.g.nodes[c]) not in leaves
                    and not any(_in_module(rel, leaf) for leaf in leaves)
                }
            return out
        if (
            self.parsed[rel].lang not in ("java", "csharp")
            or not sites
            or not all(cd.get("receiver") == "other" for cd in sites)
        ):
            return set()
        return {
            c
            for c in cands
            if self.g.nodes[c].get("kind") not in ("function", "method")
            and not any(self.names_home(rel, cd, c) for cd in sites)
        }

    def _kotlin_package(self, rel: str) -> str | None:
        if rel not in self._kotlin_packages:  # once a file: every bare call asks
            found = None
            if (text := self._file_text(rel)) is not None:
                m = re.search(r"^[ \t]*package[ \t]+([\w.`]+)", text, re.M)
                found = m[1] if m else ""
            self._kotlin_packages[rel] = found
        return self._kotlin_packages[rel]

    def _kotlin_import_table(self, rel: str) -> tuple[dict[str, set[str]], set[str]]:
        """What the file's imports name, worked out once: simple name -> the packages it is
        imported from, and every dotted prefix of an imported path (`a`, `a.b`, `a.b.*`)."""
        table = self._kotlin_imports.get(rel)
        if table is None:
            named: dict[str, set[str]] = defaultdict(set)
            prefixes: set[str] = set()
            lines = "\n".join(self.parsed[rel].imports)
            for path in re.findall(r"\bimport\s+([\w.]+\*?)", lines):
                head, _, last = path.rpartition(".")
                if head and last not in ("", "*"):
                    named[last].add(head)
                parts = path.split(".")
                prefixes.update(".".join(parts[: i + 1]) for i in range(len(parts)))
            table = self._kotlin_imports[rel] = (named, prefixes)
        return table

    def _kotlin_unimported(
        self, rel: str, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> set[str]:
        """Top-level functions a bare Kotlin call cannot name: another package, not imported."""
        if (
            self.parsed[rel].lang != "kotlin"
            or not sites
            or not all(cd.get("receiver") == "none" for cd in sites)
        ):
            return set()
        named, imported = self._kotlin_import_table(rel)
        # `import a.load` beats `import b.*`, and a same-package `load`.
        if packages := named.get(callee, set()):
            tops = {
                c: self._kotlin_package(str(self.g.nodes[c].get("path")))
                for c in all_cands
                if self.g.nodes[c].get("kind") == "function"
                and "." not in self.g.nodes[c].get("qualname", "")
            }
            if packages & set(tops.values()):
                return {c for c, pkg in tops.items() if pkg not in packages}
        if callee in self.import_bound.get(rel, {}) or (own := self._kotlin_package(rel)) is None:
            return set()
        out = set()
        for c in all_cands:
            node = self.g.nodes[c]
            if node.get("kind") != "function" or "." in node.get("qualname", ""):
                continue
            pkg = self._kotlin_package(str(node.get("path")))
            if pkg is None or pkg == own:
                continue
            prefix = f"{pkg}." if pkg else ""
            if f"{prefix}*" not in imported and f"{prefix}{callee}" not in imported:
                out.add(c)
        return out

    def _ruby_new(
        self, rel: str, sym: Symbol, sites: Sequence[Record], all_cands: list[str]
    ) -> list[str] | None:
        """Ruby `new`: a constant's own or inherited `self.new`, or for a bare or `self.class`
        call the caller's; `klass.new` names no class. None when this is not Ruby."""
        if self.parsed[rel].lang != "ruby" or not sites:
            return None
        consts = [
            cd
            for cd in sites
            if cd.get("receiver") == "other"
            and _RUBY_CONSTANT_RE.fullmatch(str(cd.get("receiver_head") or ""))
        ]
        found = list(self._ruby_constant("new", consts, all_cands, sym) or ())
        # With no `self.new` of its own, `Money.new` is a call of `Money`, as `Money()` is.
        for cd in () if found else consts:
            written = str(cd.get("receiver_head") or "")
            head = written.removeprefix("::")
            scope = (sym.parent or "").replace("::", ".")
            found += [
                c
                for c in self._ruby_classes(head.rpartition("::")[2], written, scope, None)
                if self.g.nodes[c]["kind"] == "class"
                # `File.new` is Ruby's own unless the repository has a top-level `File`.
                and (head not in _RUBY_CORE_CLASSES or self.g.nodes[c].get("qualname") == head)
            ]
        if any(
            cd.get("receiver") != "other" or cd.get("receiver_head") == "self.class" for cd in sites
        ):
            own = f"sym:{rel}::{symbol_parent_key(sym)}"
            # By full name: `B::Factory.new` is not what `A::Factory` calls.
            full = (sym.parent or "").replace("::", ".")
            found += [
                c
                for c in all_cands
                if self.g.nodes[c].get("qualname", "").rpartition(".")[0].replace("::", ".") == full
            ] or self._base_methods_with_uncertainty(own, "new")[0]
        return list(dict.fromkeys(found))

    def _type_qualified(
        self,
        rel: str,
        callee: str,
        sites: Sequence[Record],
        all_cands: list[str],
        sym: Symbol | None = None,
    ) -> list[str] | None:
        """`Response.success()` in Java/Kotlin/C# names its type: only that type's members
        qualify, never a same-named method of the caller's class or directory. None when the
        call is not of that form; an empty list (external) when the type has no such member."""
        if self.parsed[rel].lang == "rust":
            return self._rust_type_path(rel, sites, all_cands)
        if self.parsed[rel].lang == "cpp":
            if (std := self._cpp_std_path(sites, all_cands)) is not None:
                return std
            return self._cpp_qualified(sites, all_cands)
        if self.parsed[rel].lang == "ruby":
            return self._ruby_constant(callee, sites, all_cands, sym)
        if self.parsed[rel].lang not in ("java", "kotlin", "csharp") or not sites:
            return None
        heads = {str(cd.get("receiver_head") or "") for cd in sites}
        if len(heads) != 1 or not all(cd.get("receiver") == "other" for cd in sites):
            return None
        head = heads.pop()
        if self.parsed[rel].lang == "kotlin" and head not in self.by_name:  # `import a.B as C`
            head = self.import_aliases.get(rel, {}).get(head, ("", None))[1] or head
        if self.parsed[rel].lang == "csharp" and (
            m := re.fullmatch(r"([A-Z][\w.]*)\.([A-Z]\w*)", head)
        ):
            named = [
                c
                for c in all_cands
                if _owner_name(self.g.nodes[c]) == m[2] and self._cs_namespace(c) == m[1]
            ]
            if len(named) == 1:
                return named
        if not re.fullmatch(r"[A-Z]\w*", head) or head not in self.by_name:
            return None
        if own := [c for c in all_cands if head in self._cand_home(c)]:
            return self._own_package_first(rel, head, own)
        # `Child.parentStatic()`: a member `Child` inherits from a repo base.
        types = [
            cid
            for cid in self.by_name[head]
            if self.g.nodes[cid].get("kind") in ("class", "interface", "object", "struct")
        ]
        if inherited := [
            m for cid in types for m in self._base_methods_with_uncertainty(cid, callee)[0]
        ]:
            return inherited
        if self.parsed[rel].lang == "kotlin" and (
            held := [m for cid in types for m in self._companion_inherits(cid, callee)]
        ):
            return held
        # External only when every base is the repo's: an unresolved one may hold it.
        for cid in types:
            crel, bases = self.class_bases.get(cid, ("", []))
            if any(not self.match_bases(crel, b, exclude_sid=cid)[0] for b in bases):
                return None
        return []

    def _companion_inherits(self, cid: str, callee: str) -> list[str]:
        """`Foo.make()` where `Foo`'s `companion object : Factory()` inherits `make`."""
        node = self.g.nodes[cid]
        lines = self._file_lines(str(node.get("path")))
        body = "\n".join(
            lines[int(node.get("start_line") or 1) - 1 : int(node.get("end_line") or 0)]
        )
        return [
            m
            for base in re.findall(r"\bcompanion\s+object(?:\s+\w+)?\s*:\s*([\w.]+)", body)
            for bid in self.by_name.get(_last_segment(base), ())
            for m in self._scope_methods(bid, callee)
            or self._base_methods_with_uncertainty(bid, callee)[0]
        ]

    def _cpp_qualified(self, sites: Sequence[Record], all_cands: list[str]) -> list[str] | None:
        """`a::helper()`, `Base::util()`: the one candidate whose owner ends with the written
        path. None (the name tiers decide) for none or several."""
        heads = {_untemplated(str(cd.get("receiver_head") or "")) for cd in sites}
        if len(heads) != 1 or not all(cd.get("receiver_static") for cd in sites):
            return None
        path = "." + heads.pop().lstrip(":").replace("::", ".")
        named = [
            c
            for c in all_cands
            if (
                "." + _untemplated(self.g.nodes[c].get("qualname", "")).rpartition(".")[0]
            ).endswith(path)
        ]
        return named if path != "." and len(named) == 1 else None

    def _cs_namespace(self, nid: str) -> str:
        """The C# namespace a symbol is declared in: the last `namespace` line before it.

        shortcut: nested `namespace A { namespace B {` blocks read as `B`."""
        node = self.g.nodes[nid]
        lines = self._file_lines(str(node.get("path")))
        found = _CS_NAMESPACE_RE.findall("\n".join(lines[: int(node.get("start_line") or 0)]))
        return found[-1] if found else ""

    def _merge_partials(self) -> None:
        """The parts of a C# `partial` type, and a Swift type and its extensions, are one class:
        each part gets all its members and all its bases."""
        parts: dict[tuple[str, str, str], dict[str, str]] = defaultdict(dict)  # part -> scope
        for rel, pf in self.parsed.items():
            if pf.lang not in ("csharp", "swift"):
                continue
            for s_ in pf.symbols:
                sid = f"sym:{rel}::{symbol_key(s_)}"
                signature = s_.signature or ""
                if sid not in self.g.nodes or s_.kind in ("function", "method"):
                    continue
                if pf.lang == "csharp":
                    if not re.search(r"\bpartial\b", signature):
                        continue
                    space = self._cs_namespace(sid)
                elif re.match(r"(?:file)?private\b", signature):
                    continue  # another file's same-named private type is another type
                else:
                    space = _swift_module(rel)
                if scope_id := self.scope_of(rel, s_.qualname):
                    parts[pf.lang, space, s_.qualname][sid] = scope_id
        for part in parts.values():
            if len(part) < 2:
                continue
            merged: dict[str, list[str]] = defaultdict(list)
            declared: set[str] = set()
            scopes = sorted(set(part.values()))
            for scope in scopes:
                declared |= self.declared_members.get(scope, set())
                for name, ids in self.members.get(scope, {}).items():
                    merged[name] += ids
            for scope in scopes:
                self.declared_members[scope] = declared
                self.members[scope] = merged
            bases = [b for sid in sorted(part) for b in self.class_bases.get(sid, ("", []))[1]]
            if bases:
                for sid in part:
                    self.class_bases[sid] = (
                        str(self.g.nodes[sid]["path"]),
                        [*dict.fromkeys(bases)],
                    )

    def _cpp_std_path(self, sites: Sequence[Record], all_cands: list[str]) -> list[str] | None:
        """`std::move()` is the standard library's: only what the repo itself declares inside
        `namespace std` qualifies."""
        if not sites or not all(
            cd.get("receiver_static")
            and str(cd.get("receiver_head") or "").lstrip(":").split("::")[0] == "std"
            for cd in sites
        ):
            return None
        return [c for c in all_cands if self.g.nodes[c].get("qualname", "").startswith("std.")]

    def _ruby_constant(
        self,
        callee: str,
        sites: Sequence[Record],
        all_cands: list[str],
        sym: Symbol | None = None,
    ) -> list[str] | None:
        """`IndifferentHash.new` names its class: only that constant's own or inherited methods,
        never an enclosing class's `self.new`. None when the receiver is no one constant."""
        found = [
            _RUBY_CONSTANT_RE.fullmatch(str(cd.get("receiver_head") or ""))
            for cd in sites
            if cd.get("receiver") == "other"
        ]
        consts = [m.group(1) for m in found if m]
        if not sites or len(consts) != len(sites):
            return None
        # `Billing::Invoice.build` is not `Shipping::Invoice`'s.
        heads = {str(cd.get("receiver_head") or "").lstrip(":") for cd in sites}
        path = "." + heads.pop().replace("::", ".") if len(heads) == 1 else ""
        if path.count(".") > 1:
            named = [
                c
                for c in all_cands
                if ("." + self.g.nodes[c].get("qualname", "").replace("::", "."))
                .rpartition(".")[0]
                .endswith(path)
            ]
            if len(named) == 1:
                return named
        targets: dict[str, None] = {}
        for const in dict.fromkeys(consts):
            types = [
                c
                for c in self.by_name.get(const, ())
                if self.g.nodes[c]["kind"] in ("class", "module")
            ]
            if not types and const.isupper():
                return None  # `LOGGER.info`: a constant holding a value of unknown type
            # The one Ruby's lookup means, when it has the method.
            written = {str(cd.get("receiver_head") or "") for cd in sites}
            seen = self._ruby_visible(sym, written.pop(), types) if len(written) == 1 else []
            if seen:
                full = {self._ruby_full(c) for c in seen}
                picked = [c for c in all_cands if self._ruby_full(c).rpartition(".")[0] in full]
                picked = picked or [
                    m for c in seen for m in self._base_methods_with_uncertainty(c, callee)[0]
                ]
                if picked:
                    targets.update(dict.fromkeys(picked))
                    continue
            own = [
                c
                for c in all_cands
                if re.split(r"\.|::", self.g.nodes[c].get("qualname", ""))[-2:-1] == [const]
            ]
            inherited = [
                m for c in types for m in self._base_methods_with_uncertainty(c, callee)[0]
            ]
            if seen and (own or inherited):
                return None  # only a namesake has it: a guess, for the name tiers
            targets.update(dict.fromkeys(own or inherited))
        return list(targets)

    def _ruby_full(self, nid: str) -> str:
        return str(self.g.nodes[nid].get("qualname", "")).replace("::", ".")

    def _ruby_visible(self, sym: Symbol | None, head: str, types: list[str]) -> list[str]:
        """Those of `types` the constant written `head` means in `sym`: the innermost lexical
        scope that has one, else the top-level one or one nested in the class's superclass."""
        if sym is None:
            return []
        written = head.removeprefix("::").replace("::", ".")
        scope = [] if head.startswith("::") else re.split(r"\.|::", sym.qualname)[:-1]
        for depth in range(len(scope), 0, -1):
            want = ".".join([*scope[:depth], written])
            if found := [c for c in types if self._ruby_full(c) == want]:
                return found
        wanted = {written}
        for cid in self.by_name.get(_last_segment(sym.parent or ""), ()):
            for base in self.class_bases.get(cid, ("", []))[1]:
                wanted.add(f"{base.removeprefix('::').replace('::', '.')}.{written}")
        return [c for c in types if self._ruby_full(c) in wanted]

    def _names_own_class(self, rel: str, owner: str, cd: Record) -> bool:
        """Whether a receiver visibly is the class `owner`: `Owner.m()`, `new Owner().m()`,
        `self.class.m`, or a name the file declares with that type (`Owner other`)."""
        head = str(cd.get("receiver_head") or "")
        o = re.escape(owner)
        if head in _OWN_CLASS_HEADS or head.endswith(".this"):
            return True
        if re.fullmatch(rf"(?:new\s+)?(?:[\w$]+(?:\.|::))*{o}(?:<.*>)?(?:\(\))?", head):
            return True
        if not head.isidentifier():
            return False
        h = re.escape(head)
        text = self._file_text(rel) or ""
        return owner in text and any(
            _line_hits(
                rf"\b{o}(?:<[^;(){{}}=\n]{{0,200}}>)?[ \t&*?\[\]]+{h}\b"
                rf"|\b{h}[ \t]*(?:(?::=?|=)[ \t]*)?(?:new[ \t]+|mut[ \t]+|[&*])*{o}\b",
                text,
                head,
            )
        )

    def _foreign_receiver(self, rel: str, sym: Symbol, sites: Sequence[Record]) -> bool:
        """Every call is on an expression that does not visibly name the caller's own class."""
        owner = _last_segment(sym.parent or "")
        return bool(sites) and all(
            cd.get("receiver") == "other" and not self._names_own_class(rel, owner, cd)
            for cd in sites
        )

    def _own_or_any(
        self,
        rel: str,
        sites: Sequence[Record],
        scope_members: list[str],
        all_cands: list[str],
        pool: Container[str],
    ) -> tuple[list[str], str, int, bool] | None:
        """For a receiver that may be the caller's own class: every definition, own first,
        none sure. None when it is visibly another object."""
        if self._keeps_own_as_guess(sites, scope_members, all_cands, pool):
            return [], "same_class", 0, True  # [] stands for the caller's own tier
        if all(self._visibly_elsewhere(rel, cd) for cd in sites):
            return None
        own = [c for c in scope_members if c in pool]
        others = [
            c
            for c in all_cands
            if c in pool and c not in scope_members and not self._sealed_in_module(rel, c)
        ]
        return [*own, *others], "ambiguous_global_name", 5, not others

    def _visibly_elsewhere(self, rel: str, cd: Record) -> bool:
        """A receiver that is visibly another object: a constructor call, a name of a
        declared type, an attribute chain. An untyped name or a call result is not."""
        head = str(cd.get("receiver_head") or "")
        if (
            head.startswith("new ")
            or _constructed_type(head)
            or re.match(r"(?:\w+(?:\.|::))*[A-Z]\w*(?:<[^()]*>)?\(", head)
        ):
            return True
        # `ann:T` is declared; `new:fn` is an object only when `fn` is a class, not `copy.copy`.
        kind, _, hint = str(cd.get("receiver_type") or "").partition(":")
        built = hint.rpartition(".")[2][:1].isupper() or hint in (
            "str",
            "list",
            "dict",
            "set",
            "tuple",
        )
        if kind == "ann" or built or self._declared_names(rel, head):
            return True
        return "." in head and not head.endswith(")")

    @staticmethod
    def _keeps_own_as_guess(
        sites: Sequence[Record],
        scope_members: list[str],
        all_cands: list[str],
        pool: Container[str],
    ) -> bool:
        """Whether a foreign-receiver call still possibly means the caller's own method: there
        is no other definition, or `$this->a()->b()` may well return the caller's class."""
        heads = [str(cd.get("receiver_head", "")) for cd in sites]
        fluent = all(h.startswith(("$this->", "this.", "self.")) and h.endswith(")") for h in heads)
        return fluent or all(c in scope_members or c not in pool for c in all_cands)

    def _closure(self, names: Iterable[str]) -> tuple[set[str], bool]:
        """`names` and every base of the types so named; whether one of those bases is not
        a type of the repository."""
        todo, seen, unresolved = list(names), set(names), False
        while todo:
            for cid in self.by_name.get(todo.pop(), ()):
                for base in self.class_bases.get(cid, ("", []))[1]:
                    head = re.split(r"[<(\[]", base)[0].strip()
                    name = re.split(r"\.|::", head)[-1]
                    if not self._is_type(name) and name not in _TOP_TYPES:
                        unresolved = True
                    if name not in seen:
                        seen.add(name)
                        todo.append(name)
        return seen, unresolved

    def _is_type(self, name: str) -> bool:
        """Whether the repository declares a type called `name` (an alias is not one)."""
        return any(
            self.g.nodes[c].get("kind") not in _NOT_OWNER_KINDS | {"type"}
            for c in self.by_name.get(name, ())
        )

    def _implicit_bases(self, rel: str) -> set[str]:
        """Types whose members `rel` may name bare without a named subclass of them."""
        if rel not in self._implicit:
            lang, text = self.parsed[rel].lang, self._file_text(rel) or ""
            found = []
            if lang in ("java", "csharp", "scala"):
                found += _IMPLICIT_BASE_RE["anonymous"].findall(text)
            if lang in _IMPLICIT_BASE_RE:
                found += _IMPLICIT_BASE_RE[lang].findall(text)
            self._implicit[rel] = {f.rpartition(".")[2] for f in found}
        return self._implicit[rel]

    @cached_property
    def _cs_global_statics(self) -> list[str]:
        return [
            raw
            for pf in self.parsed.values()
            if pf.lang == "csharp"
            for raw in pf.imports
            if re.match(r"global\s+using\s+static\b", raw.lstrip())
        ]

    def _packages_in(self, rel: str) -> list[str]:
        """The `package` clauses of `rel`, read once per build."""
        if rel not in self._pkg_names:
            self._pkg_names[rel] = _PACKAGE_RE.findall(self._file_text(rel) or "")
        return self._pkg_names[rel]

    def _written_qualifiers(self, rel: str) -> dict[str, set[str]]:
        """name -> everything `rel` writes it after (`Outer.name`, `Outer<T>::name`), read
        once per build."""
        if rel not in self._written:
            text = self._file_text(rel) or ""
            if self.parsed[rel].lang == "kotlin":
                text = re.sub(r"\bfun\b[^\n(=]*\(", "(", text)  # `fun T.name(`: declared, not used
            found: dict[str, set[str]] = {}
            for q, name in re.findall(r"\b(\w+)(?:<[^<>()]*>)?(?:\.|::)(?=(\w+))", text):
                found.setdefault(name, set()).add(q)
            self._written[rel] = found
        return self._written[rel]

    def _imported_owners(self, rel: str, callee: str) -> tuple[set[str], set[str], bool]:
        """Types an import of `rel` makes `callee` a bare name from (`import static a.B.m`,
        `using static B`, `import a.Obj._`); those of them whose inherited members it names
        too; whether a wildcard names no type we can see."""
        lang = self.parsed[rel].lang
        if lang not in ("java", "kotlin", "scala", "csharp"):
            return set(), set(), False
        if rel not in self._import_owners:  # indexed by name: a file has many calls
            raws = list(self.parsed[rel].imports)
            if lang == "csharp":
                raws = [*raws, *self._cs_global_statics]
                raws = [r for r in raws if re.search(r"\bstatic\b|=", r)]
            every: set[str] = set()  # whatever the callee is
            by_name: dict[str, set[str]] = {}
            heirs: set[str] = set()
            heirs_by_name: dict[str, set[str]] = {}
            unsure = False
            for raw in raws:
                alias = re.search(r"\b(\w+)\s*=|\bas\s+(\w+)|=>\s*(\w+)", raw)
                named = {g for g in alias.groups() if g} if alias else set()
                # `import static U.m` also names what `U` inherits; a plain Java type import
                # and C# `using static` do not.
                inherits = lang in ("kotlin", "scala") or (
                    lang == "java" and bool(re.match(r"\s*import\s+static\b", raw))
                )
                for target in import_targets(raw, lang):
                    parts = target.split(".")
                    owner = parts[-2:-1] if inherits else []
                    if parts[-1] in ("*", "_"):
                        every.update(parts[:-1])
                        heirs.update(owner)
                        # `import ctx.universe._`: a value's members, of a type not named here.
                        if lang == "scala" and len(parts) > 1 and parts[-2][:1].islower():
                            unsure = unsure or parts[-2] not in self._package_parts
                    elif lang == "csharp":
                        every.update(parts)
                    else:
                        for name in {parts[-1], *named}:
                            by_name.setdefault(name, set()).update(parts)
                            heirs_by_name.setdefault(name, set()).update(owner)
            self._import_owners[rel] = (every, by_name), (heirs, heirs_by_name), unsure
        (every, by_name), (heirs, heirs_by_name), unsure = self._import_owners[rel]
        return every | by_name.get(callee, set()), heirs | heirs_by_name.get(callee, set()), unsure

    def _unreachable_members(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> tuple[set[str], set[str]]:
        """Members and nested types a name cannot mean from `sym`: a bare one reaches those of
        the enclosing types, their bases and imports only; `H.m()` not those of a type `H`
        nested in an unrelated type. (hidden, doubtful): doubtful when a base or an import
        the graph cannot see into may provide them."""
        none: tuple[set[str], set[str]] = (set(), set())
        if self.parsed[rel].lang not in _MEMBER_SCOPE_LANGS or not sites:
            return none
        bare = all(
            cd.get("receiver") == "none" and not cd.get("local") and not cd.get("implicit_member")
            for cd in sites
        )
        heads = {str(cd.get("receiver_head") or "") for cd in sites}
        head = next(iter(heads))
        qualified = (
            len(heads) == 1
            and head[:1].isupper()
            and head.isidentifier()
            and all(cd.get("receiver") == "other" for cd in sites)
        )
        if not bare and not qualified:
            return none
        parts = [re.sub(r"<.*", "", p) for p in re.split(r"\.|::", sym.qualname)]
        enclosing = set(parts)  # a class initializer is its own caller
        reach, unresolved = self._closure(enclosing | self._implicit_bases(rel))
        imported, heirs, unsure = self._imported_owners(rel, callee if bare else head)
        lang = self.parsed[rel].lang
        # What a type declares itself hides what it inherits under that name.
        own = {_owner_name(self.g.nodes[c]) for c in self.by_name.get(callee if bare else head, ())}
        reach |= imported | self._closure(heirs - own)[0]
        if qualified:
            # `Result.Ok()`: only where every `Result` is nested in a type out of reach.
            types = [
                self.g.nodes[c]
                for c in self.by_name.get(head, ())
                if self.g.nodes[c].get("kind") not in _NOT_OWNER_KINDS
            ]
            if not types or not all(
                (owner := _owner_name(n)) and self._is_type(owner) and owner not in reach
                for n in types
            ):
                return none
        # `new Outer.Item()` is recorded bare: a name the file writes qualified reaches.
        reach |= self._written_qualifiers(rel).get(callee, set())
        out = set()
        for c in all_cands:
            if c not in self.methods:
                continue
            node = self.g.nodes[c]
            owner = _owner_name(node)
            # A C++ namespace's or a Scala package object's, not a class's.
            if owner == "`package`" or not owner or not self._is_type(owner):
                continue
            if self.parsed[rel].lang == "scala" and self._in_package_object(rel, node, owner):
                continue
            if self.parsed[rel].lang == "kotlin":
                visible = self._kotlin_extension(rel, node)
                if visible == "imported":
                    continue
                if visible == "hidden" and bare:
                    out.add(c)
                    continue
            if qualified:
                if owner == head:
                    out.add(c)
            elif (
                owner not in reach
                and not enclosing & set(node.get("qualname", "").split(".")[:-1])
                and not self._is_friend(node)
                # `m()` in a base runs a subclass's override of a pure virtual.
                and not (
                    lang == "cpp"
                    and bare
                    and owner in self._subtype_names(frozenset(enclosing))
                    and self._declares_virtual(enclosing, callee)
                )
            ):
                out.add(c)
        return (set(), out) if unresolved or unsure else (out, set())

    def _declares_virtual(self, types: Iterable[str], name: str) -> bool:
        """Whether a C++ class of `types`, or a base of one, declares `virtual name(`: a pure
        virtual has no definition of its own to link."""
        form = re.compile(rf"\bvirtual\b[^;{{}}]*?\b{re.escape(name)}\s*\(")
        for cid in (c for t in self._closure(types)[0] for c in self.by_name.get(t, ())):
            node = self.g.nodes[cid]
            if node.get("lang") == "cpp" and node.get("kind") not in _NOT_OWNER_KINDS:
                lines = self._file_lines(str(node.get("path")))
                first, last = int(node.get("start_line") or 1), int(node.get("end_line") or 0)
                if form.search("\n".join(lines[first - 1 : last])):
                    return True
        return False

    def _is_friend(self, node: Record) -> bool:
        """A C++ `friend` defined in a class is no member of it: argument lookup finds it."""
        if node.get("lang") != "cpp":
            return False
        at = int(node.get("start_line") or 0)
        lines = self._file_lines(str(node.get("path")))[max(at - 2, 0) : at + 2]
        name = re.escape(str(node.get("name") or ""))
        # Of this declaration: a `friend class B;` above a member ends at its `;`.
        form = rf"\bfriend\b[^;{{}}]*?(?<![\w~]){name}\s*(?:<[^;{{}}()]*>)?\s*\("
        return bool(re.search(form, "\n".join(lines)))

    def _in_package_object(self, rel: str, node: Record, owner: str) -> bool:
        """Whether `node` is in `package object owner`, whose members `rel` names bare
        because it is in that package or one below."""
        path = str(node.get("path"))
        text = self._file_text(path) or ""
        if not re.search(rf"\bpackage[ \t]+object[ \t]+{re.escape(owner)}\b", text):
            return False
        home = ".".join([*self._packages_in(path), owner])
        here = ".".join(self._packages_in(rel))
        return f"{here}.".startswith(f"{home}.")

    def _kotlin_extension(self, rel: str, node: Record) -> str:
        """How `rel` sees `node`, a Kotlin `fun T.name()`: "imported" by name (a `this` of
        type `T` calls it bare, so it is no member of `T`), "hidden" when it is another
        package's and nothing imports it, else "" (also when it is no extension)."""
        name = str(node.get("name") or "")
        if not re.search(rf"\bfun\b[^{{=(]*\.{re.escape(name)}\b", str(node.get("signature"))):
            return ""
        if name in self.import_bound.get(rel, {}):
            return "imported"
        there = self._packages_in(str(node.get("path")))[:1]
        if there == self._packages_in(rel)[:1]:
            return ""
        wildcard = rf"\b{re.escape(there[0])}\.\*" if there else r"(?!)"
        return "" if re.search(wildcard, " ".join(self.parsed[rel].imports)) else "hidden"

    def _includes(self, rel: str) -> set[str]:
        """Every file `rel` includes, at any depth."""
        if rel not in self._include_closure:
            seen, todo = {rel}, [rel]
            while todo:
                new = self.imported_files.get(todo.pop(), set()) - seen
                seen |= new
                todo += new
            self._include_closure[rel] = seen
        return self._include_closure[rel]

    def _in_anonymous_namespace(self, path: str, line: int) -> bool:
        if path not in self._anon_spans:
            text = _sub_comments(
                _COMMENT_OR_STRING_RE,
                _NO_BLOCK_OR_STRING_RE,
                lambda m: "\n" * m[0].count("\n"),
                self._file_text(path) or "",
            )
            spans = []
            for m in _ANON_NAMESPACE_RE.finditer(text):
                depth, end = 1, m.end()
                for brace in re.finditer(r"[{}]", text[m.end() :]):
                    depth += 1 if brace[0] == "{" else -1
                    if not depth:
                        end = m.end() + brace.end()
                        break
                spans.append((text.count("\n", 0, m.start()) + 1, text.count("\n", 0, end) + 1))
            self._anon_spans[path] = spans
        return any(a <= line <= b for a, b in self._anon_spans[path])

    @cached_property
    def _rust_path_files(self) -> set[str]:
        """File names a `#[path]` or `include!` places somewhere else in the module tree."""
        return {
            m.rpartition("/")[2]
            for rel, pf in self.parsed.items()
            if pf.lang == "rust"
            for m in _RUST_PATH_ATTR_RE.findall(self._file_text(rel) or "")
        }

    def _invisible(
        self, rel: str, sites: Sequence[Record], all_cands: list[str]
    ) -> tuple[set[str], set[str]]:
        """(hidden, doubtful): candidates of another file that are private to it, to their
        module (Rust) or to their package (Go)."""
        hidden: set[str] = set()
        doubtful: set[str] = set()
        bare = bool(sites) and all(cd.get("receiver") == "none" for cd in sites)
        for c in all_cands:
            node = self.g.nodes[c]
            path, lang = str(node.get("path") or ""), node.get("lang")
            if path == rel or (lang != self.parsed[rel].lang and lang not in ("c", "cpp")):
                continue
            if lang == "go":
                if path.rpartition("/")[0] != rel.rpartition("/")[0] and (
                    node.get("name", "")[:1].islower()
                    # A bare name of another package needs a dot import of it.
                    or (bare and path not in self.imported_files.get(rel, ()))
                ):
                    hidden.add(c)
                continue
            if lang not in ("c", "cpp", "rust", "swift", "java", "kotlin", "scala"):
                continue  # no modifier hides it
            signature, modifiers = _modifiers(
                str(node.get("signature") or ""), str(node.get("name") or "")
            )
            if lang in ("c", "cpp"):
                if (
                    self.parsed[rel].lang in ("c", "cpp", "objc")
                    and path.lower().endswith(_C_SOURCES)
                    and c not in self.methods
                    and (
                        re.search(r"\bstatic\b", modifiers)
                        or (
                            lang == "cpp"
                            and self._in_anonymous_namespace(path, node.get("start_line", 0))
                        )
                    )
                    and path not in self._includes(rel)
                    and rel not in self._includes(path)
                ):
                    hidden.add(c)
            elif lang == "rust":
                if (
                    node.get("kind") == "function"
                    and c not in self.methods
                    and re.search(r"\bfn\b", signature)
                    and not re.search(r"\bpub\b", modifiers)
                ):
                    p = Path(path)
                    top = p.parent if p.stem in ("mod", "lib", "main") else p.parent / p.stem
                    if top.as_posix() == "." or rel.startswith(f"{top.as_posix()}/"):
                        continue
                    moved = {p.name, rel.rpartition("/")[2]} & self._rust_path_files
                    (doubtful if moved else hidden).add(c)
            elif lang == "swift":
                if re.search(r"\b(?:file)?private\b(?!\s*\()", modifiers):
                    hidden.add(c)
            elif lang in ("java", "kotlin", "scala") and re.search(
                r"\bprivate\b(?!\s*[\[(])", modifiers
            ):
                hidden.add(c)
        return hidden, doubtful

    @cached_property
    def _packages(self) -> set[str]:
        """Every package the repository's JVM files declare."""
        found: set[str] = set()
        for rel, pf in self.parsed.items():
            if pf.lang not in ("java", "kotlin", "scala"):
                continue
            names = [n.replace("`", "") for n in _PACKAGE_RE.findall(self._file_text(rel) or "")]
            # Scala `package a` then `package b` is `a.b`.
            found.update(".".join(names[: i + 1]) for i in range(len(names)))
            found.update(names)
        return found

    @cached_property
    def _package_parts(self) -> set[str]:
        return {part for p in self._packages for part in p.split(".")}

    @cached_property
    def _namespace_roots(self) -> set[str]:
        """First segment of every C# / C++ namespace the repository declares."""
        return {
            m.split(".")[0]
            for rel, pf in self.parsed.items()
            if pf.lang in ("csharp", "cpp")
            for m in _CS_NAMESPACE_RE.findall(self._file_text(rel) or "")
        }

    def _claimed(self, rel: str) -> set[str]:
        """Names an explicit single-name import of `rel` binds to something outside the
        repository: no repository symbol is meant by one. (JS/TS, Python and Go module
        names are `external_names`.)"""
        if rel not in self._claims:
            pf = self.parsed[rel]
            found: set[str] = set()
            details = getattr(pf, "import_details", [])
            if pf.lang in ("java", "kotlin", "scala"):
                for imp in details:
                    if not imp.name or imp.name in ("*", "_"):
                        continue
                    parts = [*imp.module.split("."), imp.name]
                    cut = next((i for i, p in enumerate(parts) if p[:1].isupper()), len(parts) - 1)
                    package = ".".join(parts[:cut])
                    if (
                        package
                        and parts[0] not in self._repo_names
                        and not any(f".{p}".endswith(f".{package}") for p in self._packages)
                    ):
                        name = imp.alias or imp.name
                        # Kotlin's `@Timeout` import cannot be constructed (a Java annotation),
                        # so `Timeout()` is still the package's class.
                        if pf.lang != "kotlin" or not re.search(
                            rf"@{re.escape(name)}\b", self._file_text(rel) or ""
                        ):
                            found.add(name)
            elif pf.lang == "rust":
                for imp in details:
                    path = f"{imp.module}::{imp.name}" if imp.name else imp.module
                    if imp.name != "*" and self._rust_external_path(rel, path):
                        found.add(imp.alias or imp.name or imp.module.rpartition("::")[2])
                found |= _std_group_names(pf.imports)
            elif pf.lang == "csharp":
                for imp in details:
                    root = imp.module.split(".")[0]
                    if (
                        imp.alias
                        and "." in imp.module
                        and root not in self._namespace_roots
                        and root not in self._repo_names
                    ):
                        found.add(imp.alias)
            elif pf.lang == "php":
                for imp in details:
                    module = imp.module.strip("\\")
                    if (
                        "\\" in module
                        and module not in self._php_namespaces
                        and module.rpartition("\\")[0] not in self._php_namespaces
                    ):
                        found.add(imp.alias or module.rpartition("\\")[2])
            elif pf.lang == "cpp":
                for head, name in _CPP_USING_RE.findall(self._file_text(rel) or ""):
                    root = head.split("::")[0]
                    if root == "std" or (
                        root not in self._namespace_roots and root not in self._repo_names
                    ):
                        found.add(name)
            self._claims[rel] = found
        return self._claims[rel]

    @cached_property
    def _php_namespaces(self) -> set[str]:
        """Every namespace the repository's PHP files declare, and each of its parents."""
        found: set[str] = set()
        for rel, pf in self.parsed.items():
            if pf.lang == "php":
                for ns in _PHP_NAMESPACE_RE.findall(self._file_text(rel) or ""):
                    parts = ns.strip("\\").split("\\")
                    found.update("\\".join(parts[: i + 1]) for i in range(len(parts)))
        return found

    @cached_property
    def _ruby_names(self) -> set[str]:
        """Every segment of every Ruby class and module name (`class A::B` names both)."""
        return {
            part
            for n in self.g.nodes.values()
            if n.get("lang") == "ruby" and n.get("kind") in ("class", "module")
            for part in str(n.get("qualname", "")).replace("::", ".").split(".")
        }

    def _bound_outside(self, rel: str, written: str) -> bool:
        """Whether the name `written` in `rel` (possibly qualified) means something outside
        the repository: an import from there, a PHP name in a namespace no file declares, or
        a Ruby `Ext::X` under a module the repository never opens. No name match may follow.
        A definition of the root name in `rel` itself wins."""
        if not written or (pf := self.parsed.get(rel)) is None:
            return False
        if pf.lang == "php" and written.startswith("\\"):
            namespace = written.strip("\\").rpartition("\\")[0]
            if namespace:
                return namespace not in self._php_namespaces
            # `\A` is the global namespace's `A`, never `App\Lib\A`.
            return not any(
                self._php_namespace(str(self.g.nodes[c].get("path"))) == ""
                for c in self.by_name.get(written.strip("\\"), ())
            )
        root = re.split(r"\.|::|\\|<|\(", written.removeprefix("new ").removeprefix("::"))[0]
        if pf.lang == "ruby":
            qualified = "::" in written and root[:1].isupper()
            return qualified and root not in self._ruby_names
        names = self._claimed(rel)
        if pf.lang in _JS_LANGS:
            names = names | self.external_names.get(rel, set())
        return root in names and not self.by_name_path.get((root, rel))

    def _claimed_call(self, rel: str, callee: str, sites: Sequence[Record]) -> bool:
        """Whether every site names, bare or as the receiver's root, something bound outside
        the repository."""
        return bool(sites) and all(
            not cd.get("local")
            and self._bound_outside(
                rel,
                str(cd.get("qualified") or callee)
                if cd.get("receiver") == "none"
                else str(cd.get("receiver_head") or ""),
            )
            for cd in sites
        )

    def _go_types_on_attr(self, rel: str, cands: list[str], sites: Sequence[Record]) -> set[str]:
        """Go types a member call names no home for: `r.Context()` never calls a `Context`."""
        if self.parsed[rel].lang != "go":
            return set()
        return {
            c
            for c in cands
            if self.g.nodes[c].get("kind") in _GO_TYPE_KINDS and self._free_on_attr(rel, c, sites)
        }

    def _rust_std_module(self, rel: str, head: str) -> bool:
        """`io::Error` after `use std::io;` (or `use std::{fs, io}`): a std module's type."""
        first, sep, _ = head.partition("::")
        return bool(sep) and any(
            re.match(
                rf"\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(?:std|core|alloc)::[\w:{{}}, ]*\b{re.escape(first)}\b",
                raw,
            )
            for raw in self.parsed[rel].imports
        )

    @cached_property
    def _rust_local_roots(self) -> set[str]:
        """Names a Rust path may start with and stay in this repository."""
        roots = {"crate", "self", "super", *self.ctx.get("rust_crates", ())}
        roots.add(str(self.ctx.get("rust_crate", "")))
        for rel, pf in self.parsed.items():
            if pf.lang == "rust":
                roots.update(Path(rel).with_suffix("").parts)
                roots.update(s.name for s in pf.symbols if s.kind == "module")
        return roots

    def _rust_external_path(self, rel: str, path: str) -> bool:
        """`fnv::HashMap`: a lowercase first segment that is no module or crate of the repo."""
        first, sep, _ = path.removeprefix("::").partition("::")
        return (
            bool(sep)
            and first[:1].islower()
            and first not in self._rust_local_roots
            and first not in self.rust_aliases.get(rel, {})
        )

    def _rust_external_alias(self, rel: str, name: str) -> bool:
        """Every repo `type name = ...` stands for a std or other crate's type."""
        targets = []
        decls = (
            (rel_, sym)
            for rel_, pf in self.parsed.items()
            if pf.lang == "rust"
            for sym in pf.symbols
            if sym.name == name and sym.kind == "type"
        )
        for path, sym in decls:
            lines = (self._file_text(path) or "").split("\n")
            decl = "\n".join(lines[sym.start_line - 1 : sym.end_line])
            m = re.search(rf"\btype\s+{name}\b[^=;]*=\s*((?:::)?[\w:]*\w)", decl)
            targets.append(m[1].removeprefix("::") if m else "")
        return bool(targets) and all(
            t.startswith(("std::", "core::", "alloc::"))
            or self._rust_external_path(rel, t)
            or ("::" not in t and len(t) > 2 and t not in self.rust_types)
            for t in targets
        )

    def _rust_type_path(
        self, rel: str, sites: Sequence[Record], all_cands: list[str]
    ) -> list[str] | None:
        """`File::open()`, `Walker::new()`: each site names a type, so only that type's members
        qualify; a std path or std type the repo never defines (`HashSet::new`) is external.
        None (the name tiers decide) when a site names no type (`crate::util::f()`,
        `Self::new()`), an alias, a crate's type, or a repo type lacking it."""
        # `Vec::<u8>::default` names `Vec`.
        heads = {re.sub(r"::<.*>", "", str(cd.get("receiver_head") or "")) for cd in sites}
        types = {h.rpartition("::")[2] for h in heads}
        if (
            not sites
            or not all(cd.get("receiver_static") and cd.get("receiver") == "other" for cd in sites)
            or not all(re.fullmatch(r"[A-Z]\w*", t) and t != "Self" for t in types)
        ):
            return None
        # A std or other crate's path names no repo type, also beside a call that does.
        local = {
            h
            for h in heads
            if not h.startswith(("std::", "core::", "alloc::"))
            and not self._rust_std_module(rel, h)
            and not self._rust_external_path(rel, h)
        }
        if not local:
            return []
        types = {h.rpartition("::")[2] for h in local}
        if own := [c for c in all_cands if self._cand_home(c) & types]:
            # `Config::default()` beside its own `struct Config`: that one, not a namesake.
            return [c for c in own if self.g.nodes[c].get("path") == rel] or own
        return self._rust_type_lacking(rel, sites[0]["name"], types)

    def _rust_type_lacking(self, rel: str, callee: str, types: set[str]) -> list[str] | None:
        """`T::m()` with no `impl` of T holding `m`: only a trait T implements may supply it.
        None (the name tiers decide) for a type alias, a renamed import or a generic parameter."""
        renamed = self.rust_aliases.get(rel, {}).keys() | self.rust_pub_aliases.keys()
        for t in types:
            kinds = self.rust_types.get(t, set())
            if kinds == {"type"} and self._rust_external_alias(rel, t):
                continue
            # shortcut: a generic parameter is told by its short name (`T`, `De`).
            if "type" in kinds or t in renamed or (not kinds and len(t) <= 2):
                return None
        return list(
            dict.fromkeys(
                m
                for t in types
                if t in self.rust_types
                for cid in self.by_name.get(t, ())
                for m in self._base_methods_with_uncertainty(cid, callee)[0]
            )
        )

    def _rust_self_call(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> list[str] | None:
        """`self.m()` in a Rust impl: only the type's own methods, in any file, or those of a
        trait it implements. None when this is not such a call."""
        owner = _rust_owner(_last_segment(sym.parent or ""))
        if (
            self.parsed[rel].lang != "rust"
            or not sites
            or not all(cd.get("receiver_head") == "self" for cd in sites)
            or "trait" in self.rust_types.get(owner, ())
        ):
            return None
        if own := [
            c
            for c in all_cands
            if _rust_owner(_last_segment(self.g.nodes[c].get("qualname", "").rpartition(".")[0]))
            == owner
        ]:
            return own
        impls = [f"sym:{rel}::{symbol_parent_key(sym)}", *self.by_name.get(owner, ())]
        return list(
            dict.fromkeys(
                m for c in impls for m in self._base_methods_with_uncertainty(c, callee)[0]
            )
        )

    def _jvm_external_this(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> tuple[list[str], bool] | None:
        """`this.m()` that the class neither declares nor inherits from the repository, under a
        base the graph cannot see (`ArrayList`): it is that base's `m`, or in C# and Kotlin an
        extension the repository adds. (those extensions, whether unsure); None when this is no
        such call. Not PHP, where a package's base class uses the repository's own traits
        (Testbench and Laravel)."""
        lang = self.parsed[rel].lang
        scope_id = self.scope_of(rel, sym.parent) or ""
        cls_id = f"sym:{rel}::{symbol_parent_key(sym)}"
        if not (
            lang in ("java", "kotlin", "csharp")
            and sites
            and all(cd.get("receiver_head") == "this" for cd in sites)
            and callee not in self.declared_members.get(scope_id, ())
            and self._has_unresolved_base(cls_id)
            and not self._base_methods_with_uncertainty(cls_id, callee)[0]
        ):
            return None
        if lang == "java":
            return [], False
        if lang == "kotlin" and self._this_is_rebound(rel, sym):
            return None
        added = [c for c in all_cands if self._extended_type(c)]
        fits = [c for c in added if self._extends_own(sym, c)]
        return (fits, False) if len(fits) == 1 else (added, bool(added))

    def _extends_own(self, sym: Symbol, nid: str) -> bool:
        """Whether `nid` is an extension of the class around `sym` or of a base it lists."""
        if not (extended := self._extended_type(nid)):
            return False
        lineage = self._closure({_last_segment(sym.parent or "")})[0]
        # shortcut: a type parameter is told by its short name (`this T`).
        return extended in lineage or extended in _TOP_TYPES or len(extended) <= 2

    def _extended_type(self, nid: str) -> str:
        """The type a C# or Kotlin extension function adds `nid` to; "" when it is none."""
        node = self.g.nodes.get(nid, {})
        name = re.escape(str(node.get("name") or ""))
        if node.get("lang") == "csharp":
            form = rf"\b{name}\s*(?:<[^()]*>)?\s*\(\s*(?:\[[^\]]*\]\s*)*this\s+(?:(?:ref|in|scoped)\s+)*([\w.]+)"
        elif node.get("lang") == "kotlin":
            form = rf"\bfun\b(?:\s*<.*?>)?\s*(?:[\w.]+\.)?(\w+)(?:<[^()]*>)?\??\.{name}\b"
        else:
            return ""
        found = re.search(form, str(node.get("signature") or ""), re.S)
        return found[1].rpartition(".")[2] if found else ""

    def _this_is_rebound(self, rel: str, sym: Symbol) -> bool:
        """Whether a Kotlin `this` in `sym` may be other than its class: in an extension
        function, a receiver lambda (`apply`, `run`, `with`) or an anonymous object."""
        if self._extended_type(f"sym:{rel}::{symbol_key(sym)}"):
            return True
        body = "\n".join(self._file_lines(rel)[sym.start_line - 1 : sym.end_line])
        return bool(re.search(r"\b(?:apply|run)\s*\{|\bwith\s*\(|\bobject\s*:", body))

    def _jvm_chained(self, rel: str, chosen: list[str], sites: Sequence[Record]) -> bool:
        """Java/Kotlin/C# `a.stream().map(f).collect()`: the receiver is a JDK or library
        call's result, so a match by name is a guess."""
        return (
            self.parsed[rel].lang in ("java", "kotlin", "csharp")
            and bool(sites)
            and all(
                cd.get("receiver") == "other"
                and self._library_result(str(cd.get("receiver_head") or ""))
                and not any(self.names_home(rel, cd, c) for c in chosen)
                for cd in sites
            )
        )

    def _library_result(self, head: str) -> bool:
        """Whether the last call of a receiver chain is a JDK producer or nothing the repo
        defines, or a JDK producer comes earlier in the chain."""
        if not head.endswith(")"):
            return False
        flat, n = head, 1
        while n:  # empty every argument list, innermost first
            flat, n = re.subn(r"\((?:[^()]|\(\))+\)", "()", flat)
        calls = re.findall(r"(?<!new )\b(\w+)\(\)", flat)
        return bool(calls) and (
            calls[-1] not in self._repo_names or not _JDK_PRODUCERS.isdisjoint(calls)
        )

    def names_home(self, rel: str, cd: Record, cand: str) -> bool:
        """Whether a call's receiver visibly names where `cand` lives.

        `Util.remove()` -> a method of `Util`; `store.get()` with `store`
        imported -> a function in `store.py`; `Config::get()` -> a `::` scope.
        """
        if cd.get("receiver_static"):
            return True
        head = cd.get("receiver_head", "")
        if not head:
            return False
        home = self._cand_home(cand)
        if head.rsplit(".", 1)[-1] in home and head.rsplit(".", 1)[-1][:1].isupper():
            return True  # a type name: Util.remove(), models.User.get()
        return bool(self.import_bound.get(rel, {}).get(head, set()) & home)

    def tier3_imported(self, rel: str, callee: str, pool: Container[str]) -> tuple[list[str], str]:
        """Candidates reachable through `rel`'s own imports, and how they matched."""
        imported = self.imported_files.get(rel)
        if not imported:
            return [], ""
        alias = self.import_aliases.get(rel, {}).get(callee)
        if alias is not None:
            cands = self.named_in(alias[1] or callee, imported)
            return (cands, "import_alias") if cands else ([], "")
        cands = [c for c in self.named_in(callee, imported) if c in pool or self._cjs_export(c)]
        # A JS barrel's `export *` makes another file's `callee` importable
        # from it too, beside (or instead of) a same-named local declaration.
        cands += [
            c
            for c in self.receivers.star_targets(rel, callee)
            if c in self.g.nodes and c in pool and c not in cands  # a node the limit kept
        ]
        return (cands, "imported_symbol") if cands else ([], "")

    def resolve_file(self, rel: str, pf: ParsedFile, scip: ScipResolver | None) -> None:
        """Emit the CALLS / CALLS_EXTERNAL / INHERITS edges of every symbol in `rel`."""
        by_key = {symbol_key(s): s for s in pf.symbols}
        implicit_this = pf.lang in IMPLICIT_THIS_LANGS
        typed = pf.lang in BINDING_LANGS
        for sym in pf.symbols:
            sid = f"sym:{rel}::{symbol_key(sym)}"
            parent_sym = by_key.get(symbol_parent_key(sym) or "")
            # A method (enclosed by a type, or by one not in this file: a Go
            # receiver type) vs a top-level or nested function.
            in_type = bool(sym.parent) and not (
                parent_sym is not None and parent_sym.kind in ("function", "method")
            )
            details: list[Record] = getattr(sym, "call_details", [])
            # Grouped once: SCIP pairs a line's occurrences against the calls
            # the symbol had before settlement, per callee.
            original_by_name: dict[str, list[Record]] = defaultdict(list)
            if scip is not None:
                for cd in details:
                    original_by_name[cd["name"]].append(cd)
            settled: dict[str, list[tuple[Verdict, Record]]] = {}
            self._maybes.clear()
            self._externals.clear()
            if typed or pf.lang == "ruby":
                details = self._settle(rel, sym, details, settled, scip)
            facts = _call_facts(details, parent_sym, in_type, implicit_this)
            for callee, count in Counter(sym.calls).items():
                exact: dict[str, Record] = {}
                if callee in settled:
                    exact = self._emit_settled(rel, sid, callee, settled[callee])
                    count -= len(settled[callee])
                if count > 0:
                    self._resolve_call(
                        rel,
                        sym,
                        sid,
                        callee,
                        count,
                        facts,
                        scip,
                        exact,
                        in_type,
                        original_by_name.get(callee, []),
                    )
            self._resolve_bases(rel, sym, sid, scip)

    def _settle(
        self,
        rel: str,
        sym: Symbol,
        details: list[Record],
        settled: dict[str, list[tuple[Verdict, Record]]],
        scip: ScipResolver | None,
    ) -> list[Record]:
        """Fill `settled` with the calls the source itself resolves; return the rest.

        A site a SCIP index answers is left to it: the index has the better
        answer there, and the captured bindings still cover the sites it skips.
        """
        rest = []
        sites = Counter((cd.get("line"), cd["name"]) for cd in details)
        # Decided once per (line, name): a function with thousands of same-line
        # calls must not rescan the line's references for each of them.
        scip_sites = {
            site for site, n in sites.items() if scip is not None and scip.resolves(rel, *site, n)
        }
        for cd in details:
            if (cd.get("line"), cd["name"]) in scip_sites:
                rest.append(cd)
                continue
            verdict = (
                self._ruby_super(rel, sym, cd)
                if self.parsed[rel].lang == "ruby"
                else self.receivers.resolve(rel, sym, cd)
            )
            if verdict is None:
                rest.append(cd)
            else:
                settled.setdefault(cd["name"], []).append((verdict, cd))
        return rest

    def _ruby_super(self, rel: str, sym: Symbol, cd: Record) -> Verdict | None:
        """Ruby `super`, settled apart: `@app.call(env) : super` has a second `call` that the
        name tiers must still see. None for any other call."""
        if cd.get("receiver_head") != "super" or not symbol_parent_key(sym):
            return None
        cls_id = f"sym:{rel}::{symbol_parent_key(sym)}"
        if self.g.nodes.get(cls_id, {}).get("kind") == "module":
            found = self._ruby_mixed_super(cls_id, cd["name"])
        else:
            found, _ = self._resolve_super_sites(rel, sym, cls_id, cd["name"], [cd])
        return Verdict(tuple(found), "base_class" if found else "unresolved_external")

    def _ruby_mixed_super(self, module_id: str, callee: str) -> list[str]:
        """`super` in a module runs what comes after it in each includer: another module or
        the superclass, or for a `prepend` the class's own method."""
        found: dict[str, None] = {}
        for cls_id, (crel, bases) in sorted(self.class_bases.items()):
            if not any(
                module_id in self.match_bases(crel, b, exclude_sid=cls_id)[0] for b in bases
            ):
                continue
            text = self._file_text(crel) or ""
            name = re.escape(str(self.g.nodes[module_id].get("name") or ""))
            if re.search(rf"\bprepend[ \t(]+(?:[\w:]*::)?{name}\b", text) and (
                own := self._scope_methods(cls_id, callee)
            ):
                found.update(dict.fromkeys(own))
                continue
            for base in bases:
                for bid in self.match_bases(crel, base, exclude_sid=cls_id)[0]:
                    if bid != module_id:
                        found.update(
                            dict.fromkeys(
                                self._scope_methods(bid, callee)
                                or self._base_methods_with_uncertainty(bid, callee)[0]
                            )
                        )
        return list(found)

    @staticmethod
    def _merge_evidence(edge: Record, candidate: Record | None) -> None:
        """Keep the earliest valid evidence line on `edge`."""
        if not isinstance(candidate, dict):
            return
        new_line = candidate.get("line")
        if not isinstance(new_line, int) or new_line < 1:
            return
        cur = edge.get("evidence")
        cur_line = cur.get("line") if isinstance(cur, dict) else None
        if not isinstance(cur_line, int) or cur_line < 1 or new_line < cur_line:
            edge["evidence"] = candidate

    def _add_external(self, sid: str, callee: str, **attrs: Any) -> None:
        """Add a CALLS_EXTERNAL edge, or fold `count` into the one `sid` already has.

        The settled pass and the tiers can each meet `callee` with no definition
        in the repository; one edge carries every site, counted once in stats.
        """
        g = self.g
        eid = f"external:{callee}"
        g.add_node(eid, type="external", name=callee)
        held = self._externals.get(eid)
        if held is not None:
            held["count"] += attrs.get("count", 1)
            self._merge_evidence(held, attrs.get("evidence"))
            return
        before = len(g.edges)
        g.add_edge(sid, eid, "CALLS_EXTERNAL", **attrs)
        if len(g.edges) > before:
            self._externals[eid] = g.edges[-1]
            g.stats["calls_external"] += 1

    def _add_call(self, sid: str, target: str, **attrs: Any) -> Record | None:
        """Add a CALLS edge; None when `target` already has one as good.

        A certain call replaces an ambiguous edge to the same target, and a
        stronger ambiguous call replaces a weaker one, so the order the calls
        are written in never decides the confidence.
        """
        g, ambiguous = self.g, attrs.get("ambiguous", False)
        before = len(g.edges)
        g.add_edge(sid, target, "CALLS", **attrs)
        if len(g.edges) > before:
            if ambiguous:
                self._maybes[target] = g.edges[-1]
            return g.edges[-1]
        edge = self._maybes.get(target)
        if edge is None or (
            ambiguous and attrs.get("confidence", 0.0) <= edge.get("confidence", 0.0)
        ):
            return None
        if not ambiguous:
            self._maybes.pop(target)
        edge.clear()
        edge.update(normalize_edge(dict(src=sid, dst=target, type="CALLS", **attrs)))
        return edge

    def _emit_settled(
        self, rel: str, sid: str, callee: str, hits: list[tuple[Verdict, Record]]
    ) -> dict[str, Record]:
        """Edges for settled calls of `callee`.

        Returns the single-target CALLS edges added, by target, so a call of
        the same name the tiers send to the same place adds to its `count`.
        """
        g = self.g
        by_verdict: dict[Verdict, list[Record]] = {}
        for verdict, cd in hits:
            by_verdict.setdefault(verdict, []).append(cd)
        named = len(self.by_name.get(callee, ()))
        exact: dict[str, Record] = {}
        for verdict, sites in by_verdict.items():
            n = len(verdict.targets)
            common: dict[str, Any] = dict(
                count=len(sites),
                resolution_kind=verdict.kind,
                call_kind=sites[-1].get("kind", "static"),
                method=METHOD_NAME_RESOLVER,
                evidence=make_evidence(rel, min(cd.get("line") or 0 for cd in sites)),
            )
            if not n:
                self._add_external(sid, callee, candidate_count=0, confidence=1.0, **common)
                continue
            common.update(candidate_count=max(named, n), scope_distance=0)
            if n > 1:
                common["ambiguous"] = True
                if n > self.max_call_candidates:
                    common["capped_candidates"] = True
                g.stats["calls_ambiguous"] += 1
                g.stats["ambiguous_calls"] += 1
            else:
                g.stats["calls_scoped"] += 1
            for target in verdict.targets[: self.max_call_candidates]:
                if target in exact:  # reached by another kind of verdict
                    if n == 1:
                        exact[target]["count"] += len(sites)
                        self._merge_evidence(exact[target], common["evidence"])
                    continue
                edge = self._add_call(sid, target, confidence=round(1.0 / n, 3), **common)
                if n == 1 and edge is not None:
                    exact[target] = edge
        return exact

    def _resolve_super_sites(
        self, rel: str, sym: Symbol, cls_id: str, callee: str, sites: Sequence[Record]
    ) -> tuple[list[str], bool]:
        """Resolve `super().m()` via C3 MRO and `Base.m(self)` against `Base`."""
        pscope = sym.parent.rpartition(".")[0] or None if sym.parent else None
        _, cls_bases = self.class_bases.get(cls_id, ("", []))
        found: list[str] = []
        seen: set[str] = set()
        uncertain = False
        for cd in sites:
            recv = cd.get("receiver")
            head = cd.get("receiver_head", "")
            if recv == "self" and (head in SUPER_RECEIVERS or head.startswith("super(")):
                cands, unc = self._base_methods_with_uncertainty(cls_id, callee)
                uncertain = uncertain or unc
            elif recv == "other":
                base_expr = (
                    head
                    if "." in head
                    else next(
                        (b for b in cls_bases if _last_segment(b) == _last_segment(head)), head
                    )
                )
                target_bases = self.match_bases(rel, base_expr, pscope, exclude_sid=cls_id)[0]
                cands = []
                for bid in target_bases:
                    if direct := self._scope_methods(bid, callee):
                        cands.extend(direct)
                    else:
                        inh, unc = self._base_methods_with_uncertainty(bid, callee)
                        cands.extend(inh)
                        uncertain = uncertain or unc
            else:
                continue
            for m in cands:
                if m not in seen:
                    seen.add(m)
                    found.append(m)
        return found, uncertain

    def _sealed_in_module(self, rel: str, cand: str) -> bool:
        """Whether no other file can reach `cand` by its name: a function local
        to another function, or a JS/TS function no other file can reach by any name.

        Only for an ES module (a script's functions are globals) and only when
        the name never escapes its file: no export, no `{ f }`, no `return f`,
        no use as a value, not even a mention in a comment. Then a call from
        `rel` is a name collision (`reader.read()`), never this function.
        """
        head, _, qual = cand.partition("::")
        path = head[4:]
        node = self.g.nodes.get(cand) or {}
        pf = self.parsed.get(path)
        if path == rel or pf is None:
            return False
        if is_test_path(path) and not is_test_path(rel):
            return True  # library code never calls into a test file (ky: `test/fetch.ts::text`)
        parts = qual.split(".")
        for i in range(len(parts) - 1, 0, -1):
            outer = (self.g.nodes.get(f"{head}::{'.'.join(parts[:i])}") or {}).get("kind")
            if outer in ("function", "method") and not (
                pf.lang in _JS_LANGS and self._js_assigned(cand)
            ):
                # `def test_x(): def log(...)` or `class Doubling: def convert` inside it.
                return True
        if node.get("kind") != "function":
            return False
        if pf.lang not in ("javascript", "typescript", "tsx") or not pf.imports:
            return False
        key = (path, node.get("name") or "")
        if key not in self._escapes:
            if path not in self._stripped:  # strip and tokenise once per file, not per name
                raw = self._file_text(path)
                text = (
                    None
                    if raw is None
                    else _JS_TEXT_OR_COMMENT_RE.sub(lambda m: m.group(1) or " ", raw)
                )
                idents: dict[str, list[re.Match[str]]] = defaultdict(list)
                for m in _JS_IDENT_RE.finditer(text or ""):
                    idents[m.group(0)].append(m)
                self._stripped[path] = (text, idents)
            self._escapes[key] = _name_escapes(*self._stripped[path], key[1])
        return not self._escapes[key]

    def _in_scope(self, sym: Symbol, cands: Iterable[str]) -> list[str]:
        """Those of `cands` defined directly in `sym` or one of its enclosing scopes."""
        scopes = _scopes(sym)
        return [
            c for c in cands if self.g.nodes[c].get("qualname", "").rpartition(".")[0] in scopes
        ]

    def _bare_value(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], cands: list[str]
    ) -> tuple[list[str], str, int, bool] | None:
        """The answer for a bare call the name tiers must not see: of a local binding or a
        Rust prelude name. None for any other."""
        if not sites or not all(cd.get("receiver") == "none" for cd in sites):
            return None
        same_file = self.by_name_path.get((callee, rel), ())
        # A called local or parameter is that value: only a nested function can be it. Python
        # and JS/TS are answered after the class tier (`load = self.load` may be the method).
        if all(cd.get("local") for cd in sites):
            if self.parsed[rel].lang not in LOCAL_CALL_LANGS:
                return None
            here = [
                c for c in self._in_scope(sym, same_file) if c in cands and c not in self.methods
            ]
        elif (
            self.parsed[rel].lang == "rust"
            and callee in _RUST_PRELUDE_CALLS
            and callee not in self.import_bound.get(rel, {})
        ):
            here = [c for c in same_file if c in cands]
        else:
            return None
        return (here, "same_file", 1, False) if here else ([], "", 0, False)

    def _uncallable_bare(self, rel: str, sites: Sequence[Record], cands: list[str]) -> set[str]:
        """Go and Rust cannot call a method bare: those of `cands` a bare call cannot name."""
        if (
            self.parsed[rel].lang not in ("go", "rust")
            or not sites
            or not all(cd.get("receiver") == "none" and not cd.get("macro") for cd in sites)
        ):
            return set()
        return {c for c in cands if self.g.nodes[c].get("kind") == "method"}

    def _js_member(self, nid: str) -> bool:
        """An object literal's or a class's method, or `inst.f = function`: a property, never
        what a bare `f()` or `import {f}` names."""
        if nid not in self._js_member_memo:
            node = self.g.nodes[nid]
            found = node.get("kind") == "method" and node.get("lang") in _JS_LANGS
            name, qualname = str(node.get("name") or ""), str(node.get("qualname") or "")
            if not found and node.get("lang") in _JS_LANGS:
                line = self._start_line(node)
                n = re.escape(name)
                pair = node.get("kind") == "function" and js_pair(line, name)
                found = pair or (
                    qualname.endswith(f".{name}")
                    and re.search(rf"\.{n}\s*=(?!=)", line) is not None
                    # `function f`, `const f = o.f = ..`, `window.f =`: bare names too.
                    and not re.search(
                        rf"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\b|"
                        rf"\b(?:const|let|var)\s+{n}(?![\w$])",
                        line,
                    )
                    and qualname.partition(".")[0] not in ("window", "globalThis", "self", "global")
                )
            self._js_member_memo[nid] = found
        return self._js_member_memo[nid]

    def _declares_itself(self, nid: str) -> bool:
        node = self.g.nodes[nid]
        line = self._start_line(node)
        name = re.escape(str(node.get("name")))
        return re.search(rf"\bfunction\s*\*?\s*{name}(?![\w$])", line) is not None

    def _php_used_function(
        self, rel: str, callee: str, sites: Sequence[Record]
    ) -> tuple[list[str], str, int, bool] | None:
        """`use function Y\\collect as c; c()`: that namespace's function."""
        if not sites or not all(cd.get("receiver") == "none" for cd in sites):
            return None
        for imp in self.parsed[rel].import_details:
            if imp.alias != callee or not re.match(r"use\s+function\b", imp.raw.lstrip()):
                continue
            space, _, name = imp.module.strip("\\").rpartition("\\")
            found = [
                c
                for c in self.by_name.get(name, ())
                if self.g.nodes[c].get("kind") == "function"
                and self._php_namespace(str(self.g.nodes[c].get("path"))) == space
            ]
            if found:
                return found, "import_alias", 0, False
        return None

    def _value_owners(
        self, rel: str, sym: Symbol, sites: Sequence[Record], cands: list[str]
    ) -> tuple[set[str], bool]:
        """(candidates that are members of a namesake of an imported value, whether such a
        name may or may not be that class). `Client = make()` elsewhere, imported here:
        `Client.send()` is no call of some other `class Client`."""
        if self.parsed[rel].lang not in BINDING_LANGS:
            return set(), False
        roots: set[str] = set()
        for cd in sites:
            if cd.get("receiver") != "other":
                return set(), False
            head = str(cd.get("receiver_head") or "").strip("()! ")
            if m := re.match(r"(?:new\s+)?([A-Za-z_$][\w$]*)", head):
                roots.add(m[1])
            roots.add(str(cd.get("receiver_type") or "").partition(":")[2].partition(".")[0])
        excluded: set[str] = set()
        unsure = False
        for root in roots - {""}:
            owned = {
                c
                for c in cands
                if _owner_name(self.g.nodes[c]) == root and self.g.nodes[c].get("path") != rel
            }
            if owned and (reach := self.receivers.imported(rel, sym, root)) is not None:
                if reach[0]:
                    continue
                if reach[1]:
                    excluded |= owned
                else:
                    unsure = True
        return excluded, unsure

    def _not_that_name(
        self, rel: str, sym: Symbol, sites: Sequence[Record], cands: list[str]
    ) -> set[str]:
        """Candidates the call's names cannot mean: a member of a class named like an
        imported value, or another file's `local function` in Lua."""
        found = self._value_owners(rel, sym, sites, cands)[0]
        if self.parsed[rel].lang == "lua":
            found |= {
                c for c in cands if self.g.nodes[c].get("path") != rel and self._lua_is_local(c)
            }
        return found

    def _property_guess(
        self, rel: str, callee: str, chosen: list[str], sites: Sequence[Record]
    ) -> bool:
        """`this.f()` reaching another file's `obj.f = function`: only a guess when this file
        does not import that one, or keeps data of its own in `this.f`."""
        if (
            self.parsed[rel].lang not in _JS_LANGS
            or not sites
            or not all(cd.get("receiver") == "self" for cd in sites)
        ):
            return False
        others = [
            c
            for c in chosen
            if self.g.nodes[c].get("path") != rel
            and self.g.nodes[c].get("kind") == "function"
            and self._js_member(c)
        ]
        if not others:
            return False
        data = re.search(
            rf"\bthis\.{re.escape(callee)}\s*=(?!=)(?!\s*(?:async\s+)?(?:function\b|\([^()]*\)\s*=>))",
            self._file_text(rel) or "",
        )
        imported = self.imported_files.get(rel, set())
        return bool(data) or any(self.g.nodes[c].get("path") not in imported for c in others)

    def _shell_group(self, rel: str) -> set[str]:
        """The scripts joined to `rel` by `source`, either way round."""
        if self._shell_groups is None:
            near: dict[str, set[str]] = defaultdict(set)
            for src, targets in self.imported_files.items():
                for dst in targets:
                    near[src].add(dst)
                    near[dst].add(src)
            self._shell_groups = {}
            for start in near:
                if start in self._shell_groups:
                    continue
                group, todo = {start}, [start]
                while todo:
                    for other in near[todo.pop()] - group:
                        group.add(other)
                        todo.append(other)
                self._shell_groups.update(dict.fromkeys(group, group))
        return self._shell_groups.get(rel, {rel})

    def _out_of_scope(
        self, rel: str, sym: Symbol, sites: Sequence[Record], cands: list[str]
    ) -> set[str]:
        """Those of `cands` a bare Python/JS/TS call cannot see: a function nested in another
        function, or a module-level def a function-local import replaces; all of them when
        that import is of a module outside the repository."""
        if (
            self.parsed[rel].lang not in BINDING_LANGS
            or not sites
            or not all(cd.get("receiver") == "none" for cd in sites)
        ):
            return set()
        nodes, scopes = self.g.nodes, _scopes(sym)  # once, not once per candidate
        hidden = {
            c
            for c in cands
            if nodes[c].get("kind") == "function"
            and self._nested_in_function(c)
            and not (
                nodes[c].get("path") == rel
                and nodes[c].get("qualname", "").rpartition(".")[0] in scopes
            )
        }
        if self.parsed[rel].lang in _JS_LANGS:
            own = f"sym:{rel}::{symbol_key(sym)}"
            hidden |= {
                c
                for c in cands
                if self._js_member(c)
                # `o.f = function f() { f() }` does name itself.
                and not (c == own and self._declares_itself(c))
            }
        if all(cd.get("local_import") for cd in sites):
            if all(self.receivers._is_outside(str(cd["local_import"])) for cd in sites):
                return set(cands)
            hidden |= {
                c
                for c in cands
                if self.g.nodes[c].get("path") == rel and not self._nested_in_function(c)
            }
        return hidden

    def _out_of_reach(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> set[str]:
        """Candidates these sites cannot name; `_doubtful` keeps those they only maybe can."""
        hidden, doubtful = self._unreachable_members(rel, sym, callee, sites, all_cands)
        private, moved = self._invisible(rel, sites, all_cands)
        self._doubtful = doubtful | moved
        return hidden | private | self._shadowed_by_own(rel, sym, callee, sites, all_cands)

    def _shadowed_by_own(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> set[str]:
        """Candidates an import cannot put ahead of the caller's own package: a bare Go name
        is its package's, a dot import's or a builtin; a Swift module's and a C++ namespace's
        own declaration wins over an imported or included one."""
        lang = self.parsed[rel].lang
        if lang not in ("go", "swift", "cpp") or not sites:
            return set()
        bare = all(cd.get("receiver") == "none" for cd in sites)
        if lang == "go":
            if not bare:
                return set()
            home = rel.rpartition("/")[0]
            homes = {home, *self._go_dot_dirs(rel)}
            return {
                c
                for c in all_cands
                if str(self.g.nodes[c].get("path")).rpartition("/")[0] not in homes
            }
        if lang == "swift":
            if not bare and not all(
                str(cd.get("receiver_head") or "")[:1].isupper() for cd in sites
            ):
                return set()
            module = _swift_module(rel)
            own = {
                c for c in all_cands if _swift_module(str(self.g.nodes[c].get("path"))) == module
            }
            return set(all_cands) - own if own else set()
        if not bare:
            return set()
        # Unqualified lookup stops at the innermost enclosing namespace declaring the name.
        around = sym.qualname.split(".")[:-1]
        spaces = {
            c: str(self.g.nodes[c].get("qualname", "")).split(".")[:-1]
            for c in all_cands
            if c not in self.methods or not self._is_type(_owner_name(self.g.nodes[c]))
        }
        near = [ns for ns in spaces.values() if ns and ns == around[: len(ns)]]
        if not near:
            return set()
        used = set(_CPP_USING_NAME_RE.findall(self._file_text(rel) or ""))
        return {
            c
            for c, ns in spaces.items()
            if ns and ns != around[: len(ns)] and not used.intersection(ns)
        }

    def _go_dot_dirs(self, rel: str) -> set[str]:
        """Directories `rel` dot-imports, whose names it writes bare."""
        specs = [m for raw in self.parsed[rel].imports for m in _GO_DOT_IMPORT_RE.findall(raw)]
        if not specs:
            return set()
        dirs = {f.rpartition("/")[0] for f in self.imported_files.get(rel, ())}
        return {d for d in dirs if any(not d or f"{spec}/".endswith(f"/{d}/") for spec in specs)}

    def _own_package_first(self, rel: str, head: str, cands: list[str]) -> list[str]:
        """`Foo.go()` where several packages declare `Foo`: the one `rel` imports by name,
        else its own package's (C#: namespace), ahead of any wildcard import."""
        if len(cands) < 2:
            return cands
        lang = self.parsed[rel].lang

        def space(c: str) -> str:
            if lang == "csharp":
                return self._cs_namespace(c)
            return "".join(self._packages_in(str(self.g.nodes[c].get("path")))[:1])

        imports = "\n".join(self.parsed[rel].imports)
        if lang == "csharp":
            own = set(_CS_NAMESPACE_RE.findall(self._file_text(rel) or ""))
            named = set(re.findall(rf"\b{re.escape(head)}\s*=\s*([\w.]+)\.\w+", imports))
        else:
            own = {"".join(self._packages_in(rel)[:1])}
            named = set(re.findall(rf"\bimport\s+([\w.]+)\.{re.escape(head)}(?![\w.])", imports))
        return [c for c in cands if space(c) in (named or own)] or cands

    def _may_inherit(self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record]) -> bool:
        """Whether every site is a `self.m()`, or a bare `m()` where members need no `this.`
        and no nested function takes the name."""
        if not sites:
            return False
        bare = [cd for cd in sites if cd.get("receiver") != "self"]
        if not bare:
            return True
        return (
            self.parsed[rel].lang in _MEMBER_SCOPE_LANGS
            and all(cd.get("receiver") == "none" and not cd.get("local") for cd in bare)
            and not self._in_scope(sym, self.by_name_path.get((callee, rel), ()))
        )

    def _choose(
        self,
        rel: str,
        sym: Symbol,
        sid: str,
        callee: str,
        facts: _CallFacts,
        all_cands: list[str],
        in_type: bool,
    ) -> tuple[list[str], str, int, bool]:
        """(candidates, resolution kind, scope distance, uncertain_base) for one called name."""
        # Without receiver details only a top-level function may recurse.
        recurse_ok = callee in facts.may_recurse if callee in facts.details else not sym.parent
        # The caller is a candidate only when one of its calls can be a self-call.
        sites = facts.details.get(callee, ())
        excluded = self._go_types_on_attr(rel, all_cands, sites)
        excluded |= self._out_of_reach(rel, sym, callee, sites, all_cands)
        excluded |= self._kotlin_unimported(rel, callee, sites, all_cands)
        no_member = self._not_a_member(rel, all_cands, sites)
        excluded |= no_member
        recurse_ok = recurse_ok and sid not in no_member
        excluded |= self.uncallable
        bare_methods = self._uncallable_bare(rel, sites, all_cands)
        excluded |= bare_methods
        recurse_ok = recurse_ok and sid not in bare_methods
        hidden = self._out_of_scope(rel, sym, sites, all_cands)
        excluded |= hidden
        recurse_ok = recurse_ok and sid not in hidden
        excluded |= self._not_that_name(rel, sym, sites, all_cands)
        all_cands = [c for c in all_cands if c not in excluded or c == sid]
        pool: Container[str] = _AllExcept(excluded if recurse_ok else {sid, *excluded})
        # Bare, and not through a local alias, so never one of a type's methods.
        # A bare PHP `substr()` is a function, never a method.
        free_only = self.parsed[rel].lang in BINDING_LANGS | {"php"} and bool(sites)
        free_only = free_only and all(
            cd.get("receiver") == "none" and not cd.get("local") for cd in sites
        )
        if free_only:
            pool = _FreeNames(pool, self.methods)
        if (early := self._named_target(rel, sym, callee, sites, free_only, all_cands)) is not None:
            return early
        scope_id = self.scope_of(rel, sym.parent)
        scope_members = self.members.get(scope_id, {}).get(callee, []) if scope_id else []
        scope_members = [c for c in scope_members if c not in bare_methods]
        if callee in facts.super_calls and callee not in facts.self_calls:
            return self._super_choice(rel, sym, callee, sites)
        if recurse_ok and sid in all_cands:
            # Tier 0: direct recursion; inside a type an overload set comes back whole.
            if sym.parent and len(scope_members) > 1 and sid in scope_members:
                return scope_members, "same_class", 0, False
            return [sid], "self_recursive", 0, False
        tier1 = [c for c in scope_members if c != sid]
        if in_type and tier1 and self._foreign_receiver(rel, sym, sites):
            # `new X().A().M()` is no call of the caller's own `M`: other definitions win.
            if guess := self._own_or_any(rel, sites, scope_members, all_cands, pool):
                return guess[0] or tier1, *guess[1:]
            pool = _AllExcept({sid, *excluded, *scope_members})
            tier1 = []
        if scope_id and tier1:
            # Tier 1: same class / enclosing scope (Go: the receiver type's package).
            if not (free_only and in_type):
                return tier1, "same_class", 0, False
        elif (
            in_type
            and self._may_inherit(rel, sym, callee, sites)
            and callee not in self.declared_members.get(scope_id or "", ())
        ):
            # `self.m()` where the class inherits `m`.
            inherited, uncertain = self._base_methods_with_uncertainty(
                f"sym:{rel}::{symbol_parent_key(sym)}", callee
            )
            if inherited:
                return self._own_actual(rel, inherited), "base_class", 0, uncertain
        if (own := self._own_type_only(rel, sym, callee, sites, all_cands, in_type)) is not None:
            return own
        tier2 = [c for c in self.by_name_path.get((callee, rel), ()) if c in pool]
        # A bare call of a name a function binds itself (assignment, parameter,
        # loop or `with` target, nested `def`) calls that value, never a
        # same-named definition elsewhere: only a function nested in the caller
        # or one of its enclosing scopes qualifies, else it stays unresolved.
        if sites and all(cd.get("receiver") == "none" and cd.get("local") for cd in sites):
            tier2 = self._in_scope(sym, tier2)
            return (tier2, "same_file", 1, False) if tier2 else ([], "", 0, False)
        # `app.before_request` is never a `def` nested in another function: only its own
        # enclosing function can name that (two tests each decorating a `before_request`).
        attr_only = bool(sites) and all(cd.get("receiver") == "other" for cd in sites)
        tier2 = self._drop_nested(tier2, attr_only)
        if tier2:
            tier2 += self._other_homes(rel, callee, sites, tier2, all_cands, pool)
            tier2 += self._go_package_funcs(rel, sym, callee, sites, pool)
            return tier2, "same_file", 1, False
        # A call through a local binding (a parameter shadowing the import) is
        # not a call of the import, so the imported file's symbols are no tier.
        # Nor is a Python name no import binds: it falls to the name-only tiers.
        tier3, how = (
            ([], "")
            if (sites and all(cd.get("local") for cd in sites))
            or self._unbound_python_name(rel, callee, sites)
            else self.tier3_imported(rel, callee, pool)
        )
        tier3 = self._drop_js_free(rel, tier3, sites)
        if tier3 and sites and all(cd.get("receiver") == "other" for cd in sites):
            # `s.area()` on a `dyn Shape`: an imported file's `Circle.area` is one implementation
            # among several, not the target, unless the receiver names its type.
            # Kept, and first so the candidate cap never cuts it (`var c zz.Client` looks the same).
            methods = [c for c in tier3 if "." in self.g.nodes[c].get("qualname", "")]
            if methods and not any(self.names_home(rel, cd, c) for cd in sites for c in methods):
                others = [
                    c
                    for c in self._drop_js_free(rel, all_cands, sites)
                    if c in pool and c not in tier3 and not self._sealed_in_module(rel, c)
                ]
                tier3 = [*tier3, *others]
        if tier3:
            return tier3, how, 2, False
        rel_dir = rel.rpartition("/")[0]
        if tier4 := [
            c
            for c in self._drop_nested(self.by_name_dir.get((callee, rel_dir), []), attr_only)
            if c in pool
            and not self._sealed_in_module(rel, c)
            and not self._free_on_attr(rel, c, sites)
        ]:
            # `client.newBuilder()` is no call of a neighbouring class's `newBuilder`.
            return tier4, "same_module", 3, self._jvm_neighbour_guess(rel, tier4, sites, attr_only)
        globals_ = [
            c
            for c in self._drop_nested(all_cands, attr_only)
            if c in pool
            and not self._sealed_in_module(rel, c)
            and not self._free_on_attr(rel, c, sites)
        ]
        if len(globals_) == 1:
            return self._lone_global(rel, callee, globals_, all_cands, sites, attr_only)
        several = self._jvm_visible(rel, globals_) if globals_ else []
        return several, "ambiguous_global_name" if several else "", 5 if several else 0, False

    def _go_package_funcs(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], pool: Container[str]
    ) -> list[str]:
        """Go `store.Open()` in a file with a method `Open`: the imported package's `Open`
        may as well be meant."""
        if self.parsed[rel].lang != "go":
            return []
        called = []
        for cd in sites:
            head = str(cd.get("receiver_head") or "")
            if cd.get("receiver") != "other" or head not in self.import_bound.get(rel, {}):
                continue
            types, borrowed = self._receiver_types(rel, head, sym)
            # `import st "x/pkg"` reads as a declaration of type `import`.
            if borrowed or not types - {"import"}:  # else a variable of that name
                called.append(cd)
        if not called:
            return []
        return [
            c
            for c in self.tier3_imported(rel, callee, pool)[0]
            if c not in self.methods and any(self.names_home(rel, cd, c) for cd in called)
        ]

    def _other_homes(
        self,
        rel: str,
        callee: str,
        sites: Sequence[Record],
        same_file: list[str],
        all_cands: list[str],
        pool: Container[str],
    ) -> list[str]:
        """Methods of other files a JS/Python/Go `x.m()` may as well mean as this file's `m`,
        when nothing says what `x` is."""
        if self.parsed[rel].lang not in (*_JS_LANGS, "python", "go") or not sites:
            return []
        if any(cd.get("receiver") != "other" for cd in sites):
            return []
        for cd in sites:
            head = str(cd.get("receiver_head") or "")
            for c in same_file:
                node = self.g.nodes[c]
                if (
                    node.get("qualname") == f"{head}.{callee}"
                    or self.names_home(rel, cd, c)
                    or (node.get("lang") in _JS_LANGS and self._js_object_member(rel, node, cd))
                ):
                    return []
        others = (
            c
            for c in all_cands
            if c in pool
            and c not in same_file
            and "." in self.g.nodes[c].get("qualname", "")
            and not self._nested_in_function(c)
            and not self._sealed_in_module(rel, c)
            and not self._free_on_attr(rel, c, sites)
        )
        # Lazily: a name many classes share costs no more than the edges it may get.
        return list(islice(others, self.max_call_candidates))

    def _drop_js_free(self, rel: str, cands: list[str], sites: Sequence[Record]) -> list[str]:
        if self.parsed[rel].lang not in _JS_LANGS:
            return cands
        return [c for c in cands if not self._free_on_attr(rel, c, sites)]

    def _own_type_only(
        self,
        rel: str,
        sym: Symbol,
        callee: str,
        sites: Sequence[Record],
        all_cands: list[str],
        in_type: bool,
    ) -> tuple[list[str], str, int, bool] | None:
        """The answer for a self call the name tiers must not widen (no candidate: external)."""
        if not in_type:
            return None
        if (added := self._jvm_external_this(rel, sym, callee, sites, all_cands)) is not None:
            found, unsure = added
            kind = "ambiguous_global_name" if len(found) > 1 else "unique_global_name"
            return found, kind if found else "", 5 if found else 0, unsure
        if (own := self._rust_self_call(rel, sym, callee, sites, all_cands)) is not None:
            return own, "same_class" if own else "", 0, False
        return None

    def _own_actual(self, rel: str, cands: list[str]) -> list[str]:
        """Kotlin `expect`/`actual`: one method, declared once per source set. A caller
        beside one of them means that one; else all stay."""
        if len(cands) < 2 or self.parsed[rel].lang != "kotlin":
            return cands
        nodes = [self.g.nodes[c] for c in cands]
        if len({n.get("qualname") for n in nodes}) != 1:
            return cands
        here = rel.rpartition("/")[0]
        near = [
            c
            for c, n in zip(cands, nodes, strict=True)
            if str(n.get("path")).rpartition("/")[0] == here
        ]
        return near or cands

    def _super_choice(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record]
    ) -> tuple[list[str], str, int, bool]:
        """`super().m()` names an ancestor's implementation: only a method on a resolved
        base qualifies, never the name tiers; else CALLS_EXTERNAL."""
        pkey = symbol_parent_key(sym)
        if pkey:
            inherited, uncertain = self._resolve_super_sites(
                rel, sym, f"sym:{rel}::{pkey}", callee, sites
            )
            if inherited:
                return inherited, "base_class", 0, uncertain
        return [], "", 0, False

    def _unbound_python_name(self, rel: str, callee: str, sites: Sequence[Record]) -> bool:
        """A bare Python call of a name no import binds: importing `other_b` from `b`
        does not make `b.dup` callable as `dup()`. A star import may bind anything."""
        pf = self.parsed[rel]
        return (
            pf.lang == "python"
            and bool(sites)
            and all(cd.get("receiver") == "none" for cd in sites)
            and callee not in self.import_bound.get(rel, {})
            and not any(imp.name == "*" for imp in getattr(pf, "import_details", []))
        )

    def _free_on_attr(self, rel: str, cand: str, sites: Iterable[Record]) -> bool:
        """`x.solo()` on a receiver that names no home for it never calls a top-level function
        in Python, Go or Rust (Kotlin extension functions and JS object properties can be);
        `rs::solo()` and an imported `mod.solo()` name one."""
        node = self.g.nodes[cand]
        if self.parsed[rel].lang in _JS_LANGS:
            return self._js_free_on_member(rel, node, sites)
        return (
            self.parsed[rel].lang in ("python", "go", "rust")
            and (
                node.get("kind") == "function"
                # Go has no constructors: `r.Context()` is never a call of a `Context` struct.
                or (self.parsed[rel].lang == "go" and node.get("kind") in _GO_TYPE_KINDS)
            )
            and "." not in node.get("qualname", "")
            and bool(sites)
            and all(
                cd.get("receiver") == "other" and not self.names_home(rel, cd, cand) for cd in sites
            )
        )

    def _js_free_on_member(self, rel: str, node: Record, sites: Iterable[Record]) -> bool:
        """`this.get()` / `z.string().optional()` never calls another file's `function get`:
        only a receiver that is that file's module does. Methods, object-literal and
        member-assigned functions stay reachable."""
        path, name = str(node.get("path") or ""), str(node.get("name") or "")
        if node.get("kind") != "function" or path == rel or not sites:
            return False
        if not all(
            cd.get("receiver") != "none" and not self._names_module(rel, cd, node) for cd in sites
        ):
            return False
        if any(self._js_object_member(rel, node, cd) for cd in sites):
            return False
        lines = (self._file_text(path) or "").split("\n")
        start = int(node.get("start_line") or 0)
        line = lines[start - 1] if 0 < start <= len(lines) else ""
        n = re.escape(name)
        if re.search(rf"(?<![\w$.]){n}\s*:", line):
            # An object literal's property: `obj.x()` may hold that object, `this.x()`
            # only where the caller imports it (`Object.assign(proto, require(...))`).
            return path not in self.imported_files.get(rel, ()) and all(
                cd.get("receiver") == "self" for cd in sites
            )
        declared = re.search(
            rf"(?:\bfunction\s*(?:\*\s*)?|\b(?:const|let|var)\s*){n}(?![\w$])", line
        )
        return bool(declared) and not re.search(rf"\.{n}\s*=", line)

    def _js_object_member(self, rel: str, node: Record, cd: Record) -> bool:
        """`helpers.wrap()` where `helpers`, local or imported, is an object literal holding
        `wrap` (`{ wrap }`, `{ wrap: wrap }`) in a file that has that function."""
        head, name = str(cd.get("receiver_head") or ""), str(node.get("name") or "")
        if not re.fullmatch(r"[A-Za-z_$][\w$]*", head):
            return False
        files, names = {rel}, {head}
        if head in self.import_bound.get(rel, {}):
            files |= self.imported_files.get(rel, set())
            original = self.import_aliases.get(rel, {}).get(head, ("", None))[1]
            names |= {original or "default", "default"}
        member = re.compile(rf"(?:^|,)\s*(?:{re.escape(name)}\s*:\s*)?{re.escape(name)}\s*(?=,|$)")
        for f in files:
            if f != node.get("path") and node.get("path") not in self.imported_files.get(f, ()):
                continue
            text = self._file_text(f) or ""
            if name not in text:
                continue  # no literal of it holds the property
            # `const api = {..}; export default api;`
            bound = names
            if f != rel and "default" in names:
                bound = names | set(_default_exports(text))
            if any(member.search(body) for body in _literal_bodies(text, frozenset(bound))):
                return True
        return False

    def _js_unknown_receiver(
        self, rel: str, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> bool:
        """A JS member call dropped from a repo function on a receiver nothing proves external:
        "no definition here" is then a guess."""
        return (
            getattr(self.parsed.get(rel), "lang", None) in _JS_LANGS
            and any(cd.get("receiver") == "other" for cd in sites)
            and not self._stays_external(rel, callee, sites, False)
            and any(self._free_on_attr(rel, c, sites) for c in all_cands)
        )

    def _names_module(self, rel: str, cd: Record, node: Record) -> bool:
        head = str(cd.get("receiver_head") or "")
        home = _home_names(node)
        return bool(self.import_bound.get(rel, {}).get(head, set()) & home) or (
            head.rsplit(".", 1)[-1] in home and head.rsplit(".", 1)[-1][:1].isupper()
        )

    def _lone_global(
        self,
        rel: str,
        callee_name: str,
        globals_: list[str],
        all_cands: list[str],
        sites: Iterable[Record],
        attr_only: bool,
    ) -> tuple[list[str], str, int, bool]:
        """One name-only match: unique when the name has one definition. One survivor of several
        is not unique, and a call on a receiver that names no home for it is a guess among them
        (`session.request()`). Nested functions are no definitions an attribute call can reach:
        `app.before_request()` with tests' local `def before_request()` stays unique."""
        # A bare Go/Rust name that methods share (a macro may declare them) is not unique.
        if self._uncallable_bare(rel, list(sites), self.by_name.get(callee_name, [])):
            return globals_, "ambiguous_global_name", 5, True
        if len(self._drop_nested(all_cands, attr_only)) == 1:
            # `factory.init(null)` on a javax type is no call of the repo's lone `CipherSuite.init`.
            guess = self._jvm_neighbour_guess(rel, globals_, sites, attr_only)
            return globals_, "unique_global_name", 4, guess
        guess = attr_only and not any(self.names_home(rel, cd, globals_[0]) for cd in sites)
        return globals_, "ambiguous_global_name", 5, guess

    @cached_property
    def _jvm_bases(self) -> set[str]:
        """The simple names of every class a Java/Kotlin/C# class extends or implements."""
        return {
            re.split(r"[<(]", b)[0].strip().rpartition(".")[2]
            for pf in self.parsed.values()
            if pf.lang in ("java", "kotlin", "csharp")
            for sym in pf.symbols
            for b in sym.bases
        } - {""}

    def _jvm_visible(self, rel: str, cands: list[str]) -> list[str]:
        """Of same-named Java/Kotlin candidates, those `rel` can see without a qualified name:
        its own package or an import (`import com.b.B;`, `com.b.*`). `a.run(1)` in `com.a`
        is never `com.b.B.run` unless `com.b` is imported. With them, a class some JVM class
        extends is kept too: its methods run on a subclass with no import. All, when none
        qualifies."""
        if self.parsed[rel].lang not in ("java", "kotlin"):
            return cands
        imports = " ".join(self.parsed[rel].imports)
        own = _jvm_package(rel)
        seen = [
            c
            for c in cands
            if (path := str(self.g.nodes[c].get("path") or "").replace("\\", "/"))
            and (
                _jvm_package(path) == own
                or re.search(
                    rf"\b{re.escape(_jvm_package(path).replace('/', '.'))}\."
                    rf"(?:\*|{re.escape(str(self.g.nodes[c].get('qualname') or '').partition('.')[0])}\b)",
                    imports,
                )
            )
        ]
        if not seen:  # an inherited method alone must not switch the filter on
            return cands
        return [
            c
            for c in cands
            if c in seen
            or str(self.g.nodes[c].get("qualname") or "").rpartition(".")[0].rpartition(".")[2]
            in self._jvm_bases
        ]

    @cached_property
    def _repo_names(self) -> set[str]:
        return {sym.name for pf in self.parsed.values() for sym in pf.symbols} | {""}

    def _library_receiver(self, rel: str, details: Sequence[Record]) -> set[str]:
        """The types of the receivers when every one is a Java/C#/Kotlin variable declared
        with a type that is no repo class and that no repo class extends (`List<String> xs`,
        `xs: List<Int>`), else empty. An undeclared or `var` receiver is unknown, never
        library."""
        found: set[str] = set()
        if self.parsed[rel].lang not in ("java", "kotlin", "csharp"):
            return found
        for cd in details:
            head = str(cd.get("receiver_head") or "")
            if cd.get("receiver") != "other" or not head.isidentifier():
                return set()
            key = (rel, head)
            if key not in self._declared_types:
                text = self._file_text(rel) or ""
                h = re.escape(head)
                # Every declaration of the name in the file, since scope is not tracked;
                # an inferred one (`val x =`, `var x =`) is unknown.
                decls = [
                    m.groups("")
                    for m in _line_hits(
                        rf"\b([A-Z]\w*)[ \t]*(?:<[^;(){{}}=\n]{{0,200}}>)?[ \t]*(?:\[[ \t]*\])?[ \t]+{h}[ \t]*[=;,)]"
                        rf"|\b{h}[ \t]*:[ \t]*([A-Z]\w*)|\b(?:val|var|let|auto|dynamic)[ \t]+({h})[ \t]*=",
                        text,
                        head,
                    )
                ]
                types = {a or b or "" for a, b, inferred in decls if not inferred}
                known = bool(decls) and all(not inferred for _, _, inferred in decls)
                self._declared_types[key] = (
                    None
                    if not known or types & (self._repo_names | self._jvm_bases | _TOP_TYPES)
                    else frozenset(types)
                )
            if (declared := self._declared_types[key]) is None:
                return set()
            found |= declared
        return found

    def _guesses(
        self, rel: str, callee: str, chosen: list[str], res_kind: str, facts: _CallFacts
    ) -> tuple[bool, bool]:
        """(untyped_receiver, shadowed_builtin): whether the match is only a name collision."""
        if not chosen:
            return False, False
        details = facts.details.get(callee, [{}])
        # `os.environ.get(k)`: every call of a builtin-collection method name is on
        # a receiver of unknown type that names neither the candidate's module nor
        # its type. An imported top-level function is never called on a `dict`.
        untyped = False
        if res_kind != "self_recursive" and callee in UNTYPED_RECEIVER_BUILTIN_METHODS:
            # Only a name the file imports: `context_map.get(k)` in a file importing `runtime`
            # for other names is a builtin `get`, not `runtime.get`.
            is_imported_free = (
                res_kind in IMPORT_RESOLUTION_KINDS
                and callee in self.import_bound.get(rel, {})
                and all(
                    self.g.nodes[c].get("kind") == "function"
                    and "." not in self.g.nodes[c].get("qualname", "")
                    for c in chosen
                )
            )
            if not is_imported_free:
                seen_recv: dict[tuple[bool, str], bool] = {}
                untyped = True
                for cd in details:
                    if cd.get("receiver") != "other":
                        untyped = False
                        break
                    rkey = (bool(cd.get("receiver_static")), cd.get("receiver_head", ""))
                    matched_home = seen_recv.get(rkey)
                    if matched_home is None:
                        matched_home = any(self.names_home(rel, cd, c) for c in chosen)
                        seen_recv[rkey] = matched_home
                    if matched_home:
                        untyped = False
                        break
        # A bare call to a language builtin that matched only globally.
        shadowed = (
            callee in BUILTIN_FREE_FUNCTIONS
            and res_kind not in SCOPED_CALL_KINDS
            and all(cd.get("receiver") == "none" for cd in details)
        )
        return untyped, shadowed

    @cached_property
    def _lua_modules(self) -> list[str]:
        return [rel for rel, pf in self.parsed.items() if pf.lang == "lua"]

    @cached_property
    def _lua_methods(self) -> dict[str, list[str]]:
        """Method name -> every `function T:m` and `function T.m` of the Lua files."""
        out: dict[str, list[str]] = {}
        for rel in self._lua_modules:
            for name in dict.fromkeys(s.name for s in self.parsed[rel].symbols):
                if m := re.search(r"[.:](\w+)$", name):
                    out.setdefault(m[1], []).extend(self.by_name_path.get((name, rel), ()))
        return out

    def _lua_module(self, spec: str) -> str | None:
        stem = spec.replace(".", "/")
        ends = (f"{stem}.lua", f"{stem}/init.lua")
        found = [
            p for p in self._lua_modules if p in ends or p.endswith(tuple(f"/{e}" for e in ends))
        ]
        return found[0] if len(found) == 1 else None

    def _lua_exports(self, module: str, name: str) -> list[str]:
        key = (module, name)
        if key not in self._lua_export_memo:
            self._lua_export_memo[key] = self._read_lua_exports(module, name)
        return self._lua_export_memo[key]

    def _read_lua_exports(self, module: str, name: str) -> list[str]:
        """What `require` of `module` calls `name`: `function M.name`, `M.name = f` or
        `return { name = f }`; with no name, the function the module returns."""
        text = self._file_text(module) or ""
        returned = re.findall(r"^return[ \t]+(\w+)[ \t]*$", text, re.M)
        table = returned[-1] if returned else ""
        if not name:
            wanted = {table}
        else:
            n = re.escape(name)
            wanted = {f"{table}.{name}", f"{table}:{name}"} if table else set()
            if table:
                wanted |= set(
                    re.findall(rf"^{re.escape(table)}\.{n}[ \t]*=[ \t]*(\w+)[ \t]*$", text, re.M)
                )
            for body in re.findall(r"^return[ \t]*\{([^{}]*)\}", text, re.M):
                wanted |= set(re.findall(rf"(?<![\w.]){n}[ \t]*=[ \t]*(\w+)", body))
        return [
            f"sym:{module}::{symbol_key(s)}"
            for s in self.parsed[module].symbols
            if s.qualname in wanted and f"sym:{module}::{symbol_key(s)}" in self.g.nodes
        ]

    def _lua_bindings(self, rel: str) -> tuple[dict[str, tuple[str, str]], set[str]]:
        """(name -> required module and field, every `local name =`) of a Lua file, read once."""
        if rel not in self._lua_memo:
            text = self._file_text(rel) or ""
            requires = {
                m[1]: (m[2], m[3] or "")
                for m in re.finditer(
                    r"""^[ \t]*local[ \t]+(\w+)[ \t]*=[ \t]*require[ \t]*\(?[ \t]*['"]([\w./-]+)['"]"""
                    r"""[ \t]*\)?(?:\.(\w+))?""",
                    text,
                    re.M,
                )
            }
            locals_ = set(re.findall(r"^[ \t]*local[ \t]+(\w+)[ \t]*=", text, re.M))
            self._lua_memo[rel] = requires, locals_
        return self._lua_memo[rel]

    def _lua_is_local(self, nid: str) -> bool:
        return self._start_line(self.g.nodes[nid]).lstrip().startswith("local ")

    def _lua_choice(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record], cands: list[str]
    ) -> tuple[list[str], tuple[list[str], str, int, bool] | None, bool]:
        """(candidates, the choice if the file's own text settles it, whether what is left is
        only a guess) for a Lua call: locals are the file's own, `require` names a file."""
        lines = self._file_lines(rel)
        tables = {str(cd.get("lua_table") or "") for cd in sites}
        head = tables.pop() if len(tables) == 1 else ""
        name = callee.rpartition(":")[2]
        if ":" in callee or head == "self":
            # `x:m()` is recorded as written, and the method as `T:m`.
            cands = cands or self._lua_methods.get(name, [])
            table = re.split(r"[.:](?=\w+$)", sym.qualname)[0] if head == "self" else ""
            for method in (f"{table}:{name}", f"{table}.{name}"):
                if table and (found := self.by_name_path.get((method, rel))):
                    return cands, (list(found), "same_class", 0, False), False
        requires, locals_ = self._lua_bindings(rel)
        params = re.search(
            r"function\b[^(\n]*\(([^)\n]*)\)", "\n".join(lines[sym.start_line - 1 : sym.start_line])
        )
        parameters = set(re.findall(r"\w+", params[1])) if params else set()
        word = head or callee
        if word in parameters:
            # A parameter is whatever was passed in.
            return cands, None if head else ([], "", 0, False), bool(head)
        if word in requires and (not head or not requires[word][1]):
            spec, attr = requires[word]
            module = self._lua_module(spec)
            if module is None:
                return cands, ([], "", 0, False), False  # a module from outside
            if found := self._lua_exports(module, name if head else attr):
                return cands, (found, "imported_symbol", 2, False), False
            return [c for c in cands if self.g.nodes[c].get("path") == module], None, True
        here = self.by_name_path
        if head:
            own = [c for q in (f"{head}.{name}", f"{head}:{name}") for c in here.get((q, rel), ())]
            if own:
                return cands, (own, "same_file", 1, False), False
            # `M.go()` is no call of a global `go`, short of proof.
            tableless = any(
                self.g.nodes[c].get("qualname") == self.g.nodes[c].get("name") for c in cands
            )
            return cands, None, head != "_G" and tableless
        if not here.get((callee, rel)) and callee in locals_:
            return cands, ([], "", 0, False), False  # `local log = ngx.log`
        return cands, None, False

    def _lua_reachable(
        self, rel: str, sym: Symbol, cands: list[str], sites: Sequence[Record]
    ) -> list[str]:
        """`cands` a Lua call can name: a table's field only through that table, and a
        stdlib table (`table.insert`) only when the repo defines that very table."""

        def allows(nid: str, cd: Record) -> bool:
            node = self.g.nodes[nid]
            name, qualname = node["name"], node.get("qualname", "")
            table = qualname[: -len(name) - 1] if qualname != name else ""
            head = cd.get("lua_table", "")
            outer = self.g.nodes.get(nid.rpartition(".")[0], {})
            if table and outer.get("kind") in _CALLABLE_KINDS:  # nested in a function, no table
                if not head and self._lua_is_local(nid):
                    inside = f"{sym.qualname}.".startswith(f"{table}.")
                    return inside and nid.startswith(f"sym:{rel}::")
                table = ""
            if head == "self":
                return not table or table == sym.parent
            if head.split(".")[0] in _LUA_STDLIB:
                return bool(table == head)
            return not table or (bool(head) and (table == head or table.endswith(f".{head}")))

        return [c for c in cands if not sites or any(allows(c, cd) for cd in sites)]

    def _rust_choice(
        self, rel: str, callee: str, sites: Sequence[Record], all_cands: list[str]
    ) -> tuple[list[str], tuple[list[str], str, int, bool] | None]:
        """A Rust `m!()` macro or `use ... as` alias target; None leaves it to the tiers."""
        g = self.g
        # The file's own `use ... as op` names `op` even over a same-named repo function;
        # a crate `pub use ... as dbl` only when nothing else is called that.
        orig = self.rust_aliases.get(rel, {}).get(callee)
        module = source = None
        if orig is None and not all_cands:
            orig, module, source = self.rust_pub_aliases.get(callee, (None, None, None))
        macros = self.macros.get(callee, [])
        if macros and sites and all(cd.get("macro") for cd in sites):
            here = [m for m in macros if g.nodes[m]["path"] == rel]
            chosen = here or macros
            res_kind = "same_file" if here else "unique_global_name"
            if len(chosen) > 1:
                res_kind = "ambiguous_global_name"
            return chosen, (chosen, res_kind, 1 if here else 4, False)
        if not orig:
            return all_cands, None
        # `pub use calc::double_it as dbl;` then `rsone::dbl(3)`: the alias names `double_it`.
        all_cands = self.by_name.get(orig, [])
        # Prefer the module the `use` names over every same-named function (and the cap).
        if module is None:
            via_use = self.named_in(orig, self.imported_files.get(rel) or ())
        else:  # the caller's imports say nothing about what a crate re-export names
            # An inline `mod calc {}` of the re-exporting file comes before any `calc.rs`.
            via_use = [
                c
                for c in all_cands
                if g.nodes[c]["path"] == source
                and f".{g.nodes[c]['qualname']}".endswith(f".{module}.{orig}")
            ] or [c for c in all_cands if _in_module(g.nodes[c]["path"], module)]
        return all_cands, (list(via_use or all_cands), "import_alias", 0, False)

    def _imported_answer(
        self, rel: str, sym: Symbol, callee: str, sites: Sequence[Record]
    ) -> tuple[tuple[list[str], str, int, bool] | None, bool] | None:
        """(the answer the import gives, whether it leaves the name open) for a bare call of
        an imported name: `from .mod import f; f()` is what `mod` calls `f`, never a namesake
        elsewhere."""
        if not sites or not all(
            cd.get("receiver") == "none" and not cd.get("local") for cd in sites
        ):
            return None
        if (reach := self.receivers.imported(rel, sym, callee)) is None:
            return None
        found, proof = reach
        if targets := [c for c in found if c in self.sym_order]:
            kind = (
                "import_alias" if callee in self.import_aliases.get(rel, {}) else "imported_symbol"
            )
            return (targets, kind, 2, False), False
        if proof and not found:
            return ([], "", 0, False), False
        return None, True

    def _decide(
        self,
        rel: str,
        sym: Symbol,
        sid: str,
        callee: str,
        facts: _CallFacts,
        in_type: bool,
    ) -> _Decision:
        """The candidates for `callee` in `sym`, and how sure they are."""
        all_cands = self.by_name.get(callee, [])
        choice = None
        unproven = False
        sites = facts.details.get(callee, [])
        if len(sites) > 1:
            # A call into a package (`Ext::build()`) says nothing about its neighbour `$x->build()`.
            inside = [cd for cd in sites if not self._outside_receiver(rel, cd)]
            if inside and len(inside) < len(sites):
                facts = facts._replace(details={**facts.details, callee: inside})
        lang = getattr(self.parsed.get(rel), "lang", None)
        if lang == "lua":
            all_cands, choice, unproven = self._lua_choice(rel, sym, callee, sites, all_cands)
        elif lang == "php":
            choice = self._php_used_function(rel, callee, sites)
        elif self._value_owners(rel, sym, sites, all_cands)[1]:
            unproven = True
        if (found := self._imported_answer(rel, sym, callee, sites)) is not None:
            choice, unproven = found[0] or choice, unproven or found[1]
        # Rust callers only: a JS `import {dbl} from 'pkg'` is no Rust `pub use ... as dbl`.
        if getattr(self.parsed.get(rel), "lang", None) == "rust":
            all_cands, choice = self._rust_choice(
                rel, callee, facts.details.get(callee, []), all_cands
            )
        elif not all_cands and getattr(self.parsed.get(rel), "lang", None) == "kotlin":
            # `import a.b as c` then `c()`: the alias names `b` of the imported file.
            original = self.import_aliases.get(rel, {}).get(callee, ("", None))[1]
            all_cands = self.by_name.get(original or "", [])
            if named := self.named_in(original or "", self.imported_files.get(rel) or ()):
                choice = list(named), "import_alias", 0, False
        if self._claimed_call(rel, callee, facts.details.get(callee, [])):
            choice = [], "", 0, False  # bound outside the repository: no name may match
        if choice is None:
            choice = self._choose(rel, sym, sid, callee, facts, all_cands, in_type)
        chosen, res_kind, scope_dist, uncertain_base = choice
        chosen = list(dict.fromkeys(chosen))  # same-named classes share a method's id
        if self._property_guess(rel, callee, chosen, sites):
            unproven = True
        if lang == "bash" and chosen:
            group = self._shell_group(rel)
            if not any(self.g.nodes[c].get("path") in group for c in chosen):
                # A script nothing sources: `git`, `test` there are the commands.
                if callee in _SHELL_COMMANDS:
                    chosen = []
                unproven = True
        borrowed = False
        fan_out = res_kind in ("unique_global_name", "ambiguous_global_name")
        if fan_out or res_kind in (
            "same_file",
            "same_class",
            "same_module",
            *IMPORT_RESOLUTION_KINDS,
        ):
            typed, from_elsewhere = self._declared_target(
                rel, sym, callee, chosen, facts.details.get(callee, []), all_cands
            )
            # A fan-out keeps every candidate unless the source itself names the type
            # (implementations of it are kept by `_declared_target`).
            if typed and not (fan_out and from_elsewhere):
                chosen, res_kind, scope_dist = typed, "static_type", 0
                borrowed = from_elsewhere
                uncertain_base = False  # the declared type, not the base, picked these
        if lang == "lua" and res_kind != "imported_symbol":
            chosen = self._lua_reachable(rel, sym, chosen, facts.details.get(callee, []))
        untyped_builtin, shadowed_builtin = self._guesses(rel, callee, chosen, res_kind, facts)
        if untyped_builtin and (
            library := self._library_receiver(rel, facts.details.get(callee, [{}]))
        ):
            # `List<String> xs; xs.add(s)` is no call of a repo `Calc.add`; it may be one of an
            # extension the repository adds to that very type.
            chosen = [c for c in all_cands if self._extended_type(c) in library]
        chained = res_kind not in ("same_class", "base_class", "static_type") and (
            self._jvm_chained(rel, chosen, facts.details.get(callee, []))
        )
        guessed_call = untyped_builtin or shadowed_builtin or uncertain_base or chained
        # A lone match for `x.m()` on a value nothing types, or only a borrowed type: still
        # counted as a call (the repo map, TESTS, affected tests), never a certain one.
        # Fan-outs are unsure already.
        unknown = (
            len(chosen) == 1
            and not guessed_call
            and (
                borrowed
                or unproven
                or chosen[0] in self._doubtful
                or self._past_external_embed(rel, sym, chosen[0], facts.details.get(callee, []))
                or (
                    # `.init()` builds the expected type, seldom this one; `.x()` is a static
                    # member or an enum case, never an instance method.
                    all(cd.get("implicit_member") for cd in facts.details.get(callee, [{}]))
                    and (callee == "init" or not self._is_static(chosen[0]))
                )
                or self._past_external_base(
                    rel, sym, callee, chosen[0], facts.details.get(callee, [])
                )
                or self._unknown_receiver(
                    rel, sym, callee, chosen, res_kind, facts.details.get(callee, [])
                )
            )
        )
        return _Decision(
            all_cands,
            chosen,
            res_kind,
            scope_dist,
            untyped_builtin,
            shadowed_builtin,
            guessed_call,
            unknown,
        )

    def _resolve_call(
        self,
        rel: str,
        sym: Symbol,
        sid: str,
        callee: str,
        count: int,
        facts: _CallFacts,
        scip: ScipResolver | None,
        exact: dict[str, Record],
        in_type: bool,
        original_details: Sequence[Record] = (),
    ) -> None:
        g = self.g
        call_kind = facts.kinds.get(callee, "static")
        call_evidence = make_evidence(rel, facts.lines.get(callee))
        if scip is not None:
            # Emits the sites SCIP resolves; the tiers get the rest.
            count, rest = scip.calls(
                rel,
                sid,
                callee,
                count,
                call_kind,
                facts.details.get(callee, []),
                exact=exact,
                original_details=list(original_details),
                emit_external=lambda s, c, attrs: self._add_external(s, c, **attrs),
            )
            if not count:
                return
            call_evidence = make_evidence(rel, rest) if rest else call_evidence
        d = self._decide(rel, sym, sid, callee, facts, in_type)
        all_cands, chosen, res_kind, scope_dist = d.all_cands, d.chosen, d.res_kind, d.scope_dist
        untyped_builtin, shadowed_builtin = d.untyped, d.shadowed
        guessed_call, unknown = d.guessed, d.unknown
        common: dict[str, Any] = dict(
            count=count,
            call_kind=call_kind,
            method=METHOD_NAME_RESOLVER,
            evidence=call_evidence,
        )

        if not chosen:
            # Confidence 1.0: "no definition in this repository" is certain.
            unsure = self._js_unknown_receiver(
                rel, callee, facts.details.get(callee, []), all_cands
            )
            self._add_external(
                sid,
                callee,
                resolution_kind="unresolved_external",
                candidate_count=0,
                confidence=0.5 if unsure else 1.0,
                **({"ambiguous": True} if unsure else {}),
                **common,
            )
            return
        common.update(
            resolution_kind=res_kind, candidate_count=len(all_cands), scope_distance=scope_dist
        )
        if len(chosen) == 1 and not guessed_call and not unknown:
            if chosen[0] in exact:
                exact[chosen[0]]["count"] += count
                self._merge_evidence(exact[chosen[0]], common["evidence"])
                return
            self._add_call(sid, chosen[0], confidence=1.0, **common)
            if res_kind == "unique_global_name":
                g.stats["calls_unique_global"] += 1
            else:
                g.stats["calls_scoped"] += 1
            return
        limit = min(len(chosen), self.max_call_candidates)
        # The guesses mean "kept as a possibility, not asserted"; confidence
        # reflects the whole candidate set, never inflated by the cap.
        ceiling = UNTYPED_RECEIVER_CONFIDENCE if guessed_call else 1.0
        if unknown:
            ceiling = OVERVIEW_MIN_CALL_CONFIDENCE
        conf = round(ceiling / len(chosen), 3)
        if len(chosen) > limit:
            common["capped_candidates"] = True
        if untyped_builtin:
            common["untyped_receiver"] = True
        if shadowed_builtin:
            common["shadowed_builtin"] = True
        for c in chosen[:limit]:
            self._add_call(sid, c, confidence=conf, ambiguous=True, **common)
        g.stats["calls_ambiguous"] += 1
        g.stats["ambiguous_calls"] += 1
        if scip is not None:
            scip.note_ambiguous(rel)
        if untyped_builtin:
            g.stats["calls_untyped_receiver"] += 1
        if shadowed_builtin:
            g.stats["calls_shadowed_builtin"] += 1

    def _resolve_bases(self, rel: str, sym: Symbol, sid: str, scip: ScipResolver | None) -> None:
        base_details_map = {bd["name"]: bd for bd in getattr(sym, "base_details", [])}
        for base in sym.bases:
            bd = base_details_map.get(base, {})
            raw_base = bd.get("raw", base)
            subtype = bd.get("subtype", "INHERITS")
            if scip is not None and scip.base(rel, sid, sym, base, subtype, raw_base):
                continue
            reach = None
            if (simple := re.split(r"[\[<(]", base)[0].strip()).isidentifier():
                reach = self.receivers.imported(rel, sym, simple)
            if reach == ([], True):
                self.g.stats["unresolved_bases"] += 1
                continue
            guess = reach is not None and not reach[0]
            matched_base, base_cands = self.match_bases(rel, base, sym.parent, exclude_sid=sid)
            matched_base = [c for c in matched_base if c != sid]  # a class never inherits itself
            if not matched_base:
                self.g.stats["unresolved_bases"] += 1
                continue
            for c in matched_base:
                self.g.add_edge(
                    sid,
                    c,
                    "INHERITS",
                    subtype=subtype,
                    raw_base=raw_base,
                    method=METHOD_NAME_RESOLVER,
                    candidate_count=len(base_cands),
                    confidence=round((0.5 if guess else 1.0) / len(matched_base), 3),
                    ambiguous=guess or len(matched_base) > 1,
                    # The class header line; the symbol's start line is the same
                    # wherever the base clause sits in the header.
                    evidence=make_evidence(rel, bd.get("line") or sym.start_line),
                )


def build(
    root: Path,
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    git_history: int = 0,
    max_files: int = 0,
    jobs: int = 0,
    cache: dict[str, Record] | None = None,
    max_call_candidates: int = DEFAULT_MAX_CALL_CANDIDATES,
    config: BuildConfig | None = None,
    cochange_min: int = 3,
    max_bytes: int = 0,
    max_edges: int = 0,
    limit_policy: str | None = None,
    max_memory_mb: float = 0.0,
    max_build_seconds: float = 0.0,
    git_authors: bool = False,
    clean: Iterable[str] = (),
) -> Graph:
    """Parse `root` into a Graph.

    Args:
        root: Repository directory to index.
        include: Optional glob(s) restricting discovery.
        exclude: Optional glob(s) removing paths from discovery.
        git_history: When non-zero, add CO_CHANGE edges from the last N commits.
        git_authors: With git_history, also record on each file node who
            changed it in those commits (display names, never emails).
        max_files: When positive, index only the first N discovered files.
        jobs: Parser processes; 0 means one per core, 1 means serial.
        cache: A previous build's `{relpath: entry}` parse cache. When given,
            files whose sha256 and language both still match are not re-parsed.
            Resolution is recomputed in full either way, so the resulting Graph
            is identical to one built with `cache=None`.
        clean: Digests from `status.scan_clean`: texts already scanned for secrets.
        max_call_candidates: An ambiguous call name fans out to at most this
            many CALLS edges, each at 1/n confidence. Clamped to >= 1, and the
            clamped value is recorded on the returned Graph so the writers can
            state the limit this build actually used.
        config: BuildConfig
        max_bytes: When positive, stop adding files once their cumulative
            on-disk size would exceed this many bytes. Applied over the
            deterministic discovery order, so the same repository and the same
            limit select the same files.
        max_edges: When positive, the graph holds at most this many edges;
            later ones are dropped.
        limit_policy: `warn` (default) announces a bound on stderr the first
            time it binds; `truncate` cuts silently; `fail` aborts immediately
            with GraphLimitExceeded. All record the cut in `stats.json`.
        max_memory_mb: Maximum estimated RAM usage in MB before triggering limit_policy.
        max_build_seconds: Maximum wall-clock build time in seconds before triggering limit_policy.

    Returns:
        The populated Graph. `parse_cache` holds the cache for the *next*
        build; `incremental` holds hit/miss counts when `cache` was supplied.
    """
    if config:
        max_edges = _config_default(max_edges, getattr(config, "max_edges", 0))
        max_bytes = _config_default(max_bytes, getattr(config, "max_bytes", 0))
        max_memory_mb = _config_default(max_memory_mb, getattr(config, "max_memory_mb", 0.0))
        max_build_seconds = _config_default(
            max_build_seconds, getattr(config, "max_build_seconds", 0.0)
        )
        if limit_policy is None and getattr(config, "limit_policy", None) in LIMIT_POLICIES:
            limit_policy = config.limit_policy

    max_call_candidates = max(1, max_call_candidates)
    root = Path(root).resolve()
    if limit_policy is not None and limit_policy not in LIMIT_POLICIES:
        raise ValueError(f"limit_policy must be one of {LIMIT_POLICIES}, not {limit_policy!r}")
    g = Graph(
        root,
        root.name,
        max_files=max_files,
        max_call_candidates=max_call_candidates,
        max_edges=max_edges,
        limit_policy=limit_policy,
        max_memory_mb=max_memory_mb,
        max_build_seconds=max_build_seconds,
    )
    g.config = config
    g.include_globs = list(include) if include else None
    g.exclude_globs = list(exclude) if exclude else None
    repo_id = f"repo:{root.name}"
    g.add_node(repo_id, type="repo", name=root.name, path=".")

    files = list(discover(root, include, exclude, stats=g.stats, config=config))
    files = _cap_file_count(g, files, max_files, limit_policy)
    g.max_bytes = max_bytes
    if max_bytes > 0:
        files = _within_byte_budget(files, max_bytes, g)
    file_index = {rel for rel, _ in files}
    ctx = repo_context(root, file_index)
    ctx.update(path_index(file_index))
    # Only ParsedFile, never the raw bytes, which would hold the whole repo in memory.
    parsed: dict[str, ParsedFile] = {}
    hits: dict[str, Record] = {}
    g.clean_texts = CleanTexts(clean)

    if cache is None:
        results = parse_all(files, resolve_jobs(jobs), config=config)
    else:
        counts: dict[str, int] = {"cached": 0, "reparsed": 0}
        results = parse_incremental(files, resolve_jobs(jobs), cache, counts, config, hits)
        g.incremental = counts

    for rel, lang, read in results:
        if "build_duration_exceeded" in g.limits_hit:
            break
        if read is None:  # unreadable file
            continue
        pf = _add_file(g, repo_id, rel, lang, read, config, hits.get(rel))
        if pf is None:
            continue
        parsed[rel] = pf
        _add_symbols(g, rel, lang, pf)
        # A chunked file no grammar claims has a ParsedFile but no language.
        if lang:
            _add_imports(g, rel, lang, pf, file_index, ctx)

    _require_a_grammar(g, parsed)

    resolver = _CallResolver(g, parsed, max_call_candidates, file_index, ctx)
    # `build --scip` (#380): exact targets where a SCIP index covers the site.
    scip = ScipResolver.for_build(getattr(config, "scip_index", None), g, parsed)
    if scip is not None:
        scip.emit_call = resolver._add_call  # an exact edge upgrades an ambiguous one
    for rel, pf in parsed.items():
        resolver.resolve_file(rel, pf, scip)

    if getattr(config, "reference_edges", False):
        add_reference_edges(
            g, parsed, resolver.imported_files, resolver.import_aliases, resolver.named_in
        )

    if getattr(config, "framework_edges", False):
        add_framework_edges(
            g, parsed, resolver.imported_files, resolver.import_aliases, resolver.named_in
        )
        changes_before = g.stats["files_changed_during_build"]
        add_url_pattern_edges(g, root, parsed, resolver.receivers, _reread_as_parsed(g, root))
        if g.stats["files_changed_during_build"] > changes_before:
            raise ParseError("A Django URL file changed during indexing. Retry the build.")
        add_pytest_fixture_edges(g, root, parsed)

    if git_history:
        add_cochange(g, root, git_history, file_index, min_pairs=cochange_min, authors=git_authors)

    # Every edge endpoint must be a node: a file skipped as unreadable is still
    # in file_index, and a dangling edge becomes a phantom node in GraphML.
    before = len(g.edges)
    g.edges = [e for e in g.edges if e["src"] in g.nodes and e["dst"] in g.nodes]
    if len(g.edges) != before:
        g.stats["edges_pruned_dangling"] += before - len(g.edges)

    # After the prune, so every CALLS edge walked has both ends.
    add_tests_edges(g)
    mark_entrypoints(g)
    g.stats["nodes"] = len(g.nodes)
    g.stats["edges"] = len(g.edges)
    # The one prose entry in a Counter of counts.
    parse_errors_summary = (
        f"Files with parse errors: {g.stats.get('files_with_parse_errors', 0)}  "
        f"({g.stats.get('cpp_fallback_files', 0)} C/C++ files used cpp fallback)"
    )
    g.stats["parse_errors_summary"] = parse_errors_summary  # type: ignore[assignment]
    return g
