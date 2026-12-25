"""Import resolution: an import statement's text to the in-repo file it names (#315)."""

from __future__ import annotations

import builtins
import os
import posixpath
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from . import safeio
from .bindings import BINDING_LANGS, SELF_NAMES
from .events import diagnostic
from .parse import (
    _JS_STRING_OR_COMMENT_RE,
    JAVA_IMPORT_RE,
    JS_ATTRIBUTES_RE,
    JS_REGEX_LITERAL,
    PHP_INCLUDE_RE,
    PY_FROM_IMPORT_RE,
    PY_IMPORT_RE,
    RUBY_REQUIRE_RE,
    ImportDetail,
    ParsedFile,
    Symbol,
    bash_source_target,
    scala_import_paths,
    symbol_key,
    symbol_parent_key,
    without_comments,
)

if TYPE_CHECKING:
    from .graph import Graph


_IMPORT_RE = {
    # `from` branch splits module (group 1) from the imported-names list (group
    # 2): a dots-only module ("from . import X") has no name of its own, so
    # import_targets() below appends each imported name to the dots instead of
    # discarding it (#160). The bare `import a, b` form is group 3, unchanged.
    "python": re.compile(
        rf"^(?:{PY_FROM_IMPORT_RE.pattern.lstrip('^')}|{PY_IMPORT_RE.pattern.lstrip('^')})"
    ),
    "js": re.compile(r"""['"]([^'"]+)['"]"""),
    "go": re.compile(r"""['"]([^'"]+)['"]"""),
    "rust": re.compile(r"\buse\s+([^;]+)"),
    "java": JAVA_IMPORT_RE,
    "c": re.compile(r"""[<"]([^<>"]+)[>"]"""),
    # C# `using System.Text;` / `using static System.Math;` / `using J = A.B.C;`
    "csharp": re.compile(r"using\s+(?:static\s+)?(?:[\w.]+\s*=\s*)?([\w.]+)"),
    # PHP `use App\Models\User;` / `use function App\f;` / `use App\U as U;`
    "php": re.compile(r"use\s+(?:function\s+|const\s+)?([\w\\]+)"),
    # Swift `import Foundation` / `import class UIKit.UIView`
    "swift": re.compile(
        r"import\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?([\w.]+)"
    ),
    # Ruby `require "foo"` / `require_relative "bar"` / `load "baz.rb"`
    "ruby": RUBY_REQUIRE_RE,
    # Terraform `source = "./modules/vpc"` inside a `module` block
    "hcl": re.compile(r'source\s*=\s*"([^"]+)"'),
}


_RUST_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.S)


def _rust_use_paths(tree: str, prefix: str = "", level: int = 0) -> list[str]:
    """Every full path of a `use` tree: `a::{b, c::{self, d as e}}` -> `a::b`, `a::c`, `a::c::d`."""
    head, brace, rest = tree.partition("{")
    if not brace:
        path = re.split(r"(?<!\s)\s+as\s", tree)[0]
        path = prefix + "".join(path.split()).removesuffix("*").strip(":")
        path = path.removesuffix("::self").rstrip(":")
        return [path] if path else []
    prefix += "".join(head.split()).lstrip(":")
    inner = rest.rpartition("}")[0]
    out: list[str] = []
    depth = start = 0
    for i, ch in enumerate(inner + ","):
        depth += (ch == "{") - (ch == "}")
        if ch == "," and depth == 0:
            item = inner[start:i].strip()
            start = i + 1
            if item == "self":
                out.append(prefix.rstrip(":"))
            # shortcut: 16 nested groups; no real `use` comes near it.
            elif item and level < 16:
                out += _rust_use_paths(item, prefix, level + 1)
    return out


def import_targets(raw: str, lang: str) -> list[str]:
    if lang == "python":
        m = _IMPORT_RE["python"].match(without_comments(raw.strip()))
        if not m:
            return []
        module = m.group(1)
        if module is not None:
            names = [
                p.strip().split(" as ")[0].strip()
                for p in m.group(2).replace("(", " ").replace(")", " ").split(",")
            ]
            names = [n for n in names if n and n != "*" and re.fullmatch(r"\w+", n)]
            if module and set(module) <= {"."}:
                # "from . import X" / "from .. import X, Y": no module name after
                # the dots, so the imported names ARE the submodule targets (#160).
                return [module + n for n in names] or [module]
            if module.startswith("."):
                # "from .routers import users": as #161, each name may be a submodule
                # (`routers/users.py`); one that is not resolves to `.routers` itself.
                return [f"{module}.{n}" for n in names] or [module]
            # "from pkg import a, b as c" -- capture the imported names so
            # resolve_import() can prefer pkg/a.py over pkg/__init__.py (#161).
            if names:
                return [f"{module}.{n}" for n in names]
            return [module]
        return [p.strip().split(" as ")[0].strip() for p in m.group(3).split(",") if p.strip()]
    if lang in ("javascript", "typescript", "tsx"):
        raw = JS_ATTRIBUTES_RE.sub("", _js_uncomment(raw))  # `{ a, // don't` opens no string
        # `module.exports = {a: require("./a"), b: "text"}`: all it loads, and no other string.
        if not re.match(r"\s*(?:import|export)\b", raw) and (loads := _JS_LOAD_RE.findall(raw)):
            return list(dict.fromkeys(loads))
    if lang == "ruby":
        raw_stripped = raw.strip()
        m = _IMPORT_RE["ruby"].search(raw_stripped)
        if not m:
            m_quote = re.search(r"""['"]([^'"]+)['"]""", raw_stripped)
            if not m_quote:
                return []
            mod = m_quote.group(1)
        else:
            mod = m.group(1)
        if raw_stripped.startswith("require_relative") and not mod.startswith((".", "/")):
            return [f"./{mod}"]
        return [mod]
    if lang in ("bash", "sh"):
        source = bash_source_target(raw)
        return [source] if source else []
    if lang == "php" and (m := PHP_INCLUDE_RE.match(raw.strip())):
        return [m.group(1)]
    if lang == "scala":
        return [path for path, _ in scala_import_paths(raw)]
    if lang == "rust":
        m = _IMPORT_RE["rust"].search(_RUST_COMMENT_RE.sub(" ", raw))
        return list(dict.fromkeys(_rust_use_paths(m.group(1))))[:64] if m else []
    # Kotlin/Scala import with `import a.b.C`, like Java; C# uses
    # `using`, PHP uses `use A\B` — both need their own pattern, not Java's.
    key = {
        "javascript": "js",
        "typescript": "js",
        "tsx": "js",
        "kotlin": "java",
        "cpp": "c",
        "objc": "c",
    }.get(lang, lang)
    rx = _IMPORT_RE.get(key)
    if rx is None:
        return []
    # `export ... from`, never `exports.x = require('./x')` (a CommonJS barrel line).
    if key == "js" and re.match(r"export\b", raw.lstrip()):
        # Only `export ... from "x"` names a module: `export default function f()`
        # is kept for its export, and its body's string literals are not imports.
        code = raw.lstrip()
        m = _JS_EXPORT_RE.match(code)
        q = rx.search(code, m.end("src")) if m is not None and m["src"] else None
        return [q.group(1)] if q else []
    return [m.group(1) for m in rx.finditer(raw)][:4]


def path_index(file_index: Iterable[str]) -> dict[str, Any]:
    """Lookup tables so import resolution never rescans the whole file list.

    by_name: basename -> sorted paths.  by_dir: directory -> sorted paths.
    Sorted so a repo with several same-named files resolves deterministically.
    """
    by_name: dict[str, list[str]] = defaultdict(list)
    by_dir: dict[str, list[str]] = defaultdict(list)
    for p in sorted(file_index):
        pp = Path(p)
        parent = pp.parent.as_posix()
        by_name[pp.name].append(p)
        by_dir["" if parent == "." else parent].append(p)
    return {"by_name": by_name, "by_dir": by_dir}


def _go_dir_by_tail(ctx: dict[str, Any]) -> dict[str, str]:
    """Last directory name -> the first directory holding .go files, in sorted order.

    Built once per `ctx` rather than once per import: without go.mod, every Go
    import used to sort and walk all directories (#456 P2).
    """
    table = ctx.get("go_dir_by_tail")
    if table is None:
        table = {}
        for d, paths in sorted(ctx["by_dir"].items()):
            if any(p.endswith(".go") for p in paths):
                table.setdefault(d.split("/")[-1], d)
        ctx["go_dir_by_tail"] = table
    return table


def _relative_base(src_dir: Path, target: str) -> str:
    """`./x` / `../x` / `..` against the importing file's directory, `..` collapsed."""
    return posixpath.normpath(Path(src_dir, target).as_posix())


def _nested(ctx: dict[str, Any], filename: str, suffix: str = "") -> list[str]:
    """The first file called `filename` in some directory, whose path ends with `suffix`."""
    for p in ctx["by_name"].get(filename, ()):
        if "/" in p and p.endswith(suffix):
            return [p]
    return []


#: Keyed by `id(files)`, holding the set itself: a released set's id can be reused by the
#: next repository's, so a hit must be that very object.
_HOLDER_CACHE: dict[int, tuple[set[str], int, list[str]]] = {}


def _package_holders(files: set[str]) -> list[str]:
    """Top-level folders that hold a package without being one (`lib/` of `lib/sqlalchemy/`):
    the `where = ["lib"]` a setuptools project declares, found from the files themselves."""
    hit = _HOLDER_CACHE.get(id(files))
    if hit is not None and hit[0] is files and hit[1] == len(files):
        return hit[2]
    holders = sorted(
        {
            p.split("/", 1)[0]
            for p in files
            if p.count("/") == 2
            and p.endswith("/__init__.py")
            and f"{p.split('/', 1)[0]}/__init__.py" not in files
        }
        - {"src", "tests", "test", "docs", "examples"}
    )
    _HOLDER_CACHE.clear()  # one repo at a time
    _HOLDER_CACHE[id(files)] = (files, len(files), holders)
    return holders


def _python_roots(src_dir: str, files: set[str]) -> list[str]:
    """Import roots visible to a Python file in `src_dir`, repository root first."""
    here = src_dir
    ancestors: list[str] = []
    while here:
        if f"{here}/__init__.py" not in files:
            ancestors += [here, f"{here}/src"]
        here = here.rpartition("/")[0]
    # The file's own folders beat other holders: `python3/test_x.py` imports `python3/pkg`.
    return list(dict.fromkeys(["", "src", *ancestors, *_package_holders(files)]))


def _python_cands(target: str, src_dir: Path, files: set[str], ctx: dict[str, Any]) -> list[str]:
    dots = len(target) - len(target.lstrip("."))
    if dots:  # relative import: walk up (dots - 1) packages from the source dir
        base_dir = src_dir
        for _ in range(dots - 1):
            base_dir = base_dir.parent
        rest = target[dots:].replace(".", "/")
        base = (base_dir / rest).as_posix() if rest else base_dir.as_posix()
        cands = [f"{base}/__init__.py", f"{base}.py"]
        if "/" in rest:  # `.mod.x` where `x` is a symbol of `mod`, not a file
            parent = (base_dir / rest.rpartition("/")[0]).as_posix()
            cands += [f"{parent}/__init__.py", f"{parent}.py"]
        return cands
    base = target.replace(".", "/")
    # `from pkg import name` (#161): `name` is a submodule if such a file exists,
    # else a symbol of `pkg` itself, so the parent comes after every exact match.
    stems = [base]
    if "/" in base:
        stems.append(base.rsplit("/", 1)[0])
    # Import roots: the repository, `src/`, then each non-package ancestor dir.
    src_dir_str = "" if src_dir == Path(".") else src_dir.as_posix()
    prefixes = [f"{r}/" if r else "" for r in _python_roots(src_dir_str, files)]
    cands = [
        f"{prefix}{stem}{end}"
        for stem in stems
        for prefix in prefixes
        for end in ("/__init__.py", ".py")
    ]
    for stem in stems:
        parts = stem.split("/")
        if len(parts) > 1:
            # A dotted path has to agree on its last two segments: `x.cli.main`
            # is not whichever `main.py` sorts first.
            cands += _nested(ctx, f"{parts[-1]}.py", "/".join(parts[-2:]) + ".py")
        elif stem not in sys.stdlib_module_names:
            cands += _nested(ctx, f"{stem}.py")
    return cands


_JS_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".d.ts",
    ".vue",
    ".svelte",
    ".mts",
    ".cts",
    ".cjs",
)


def js_alias_paths(target: str, ctx: dict[str, Any] | None) -> list[str]:
    """Repo paths a tsconfig/jsconfig `paths` alias maps `target` to (`@/lib/a` -> `lib/a`).

    As TypeScript does: an exact key wins, else the wildcard key with the longest
    prefix; only that key's targets are tried, and only `*` in them is filled.
    """
    best: tuple[str, list[str]] | None = None
    for prefix, suffix, star, templates in (ctx or {}).get("js_paths", ()):
        if not star:
            if target == prefix:
                return [posixpath.normpath(t) for t in templates]
        elif (
            best is None
            and target.startswith(prefix)
            and target.endswith(suffix)
            and len(target) >= len(prefix) + len(suffix)
        ):  # rows are longest-prefix first, so the first wildcard match is best
            best = (target[len(prefix) : len(target) - len(suffix)], templates)
    if best is None:
        return []
    middle, templates = best
    return [posixpath.normpath(t.replace("*", middle, 1)) for t in templates]


def _read_jsonc(path: Path) -> Any:
    text = safeio.read_text(path)
    if text is None:
        return None
    # JSONC: drop comments outside strings, then trailing commas.
    text = _JSONC_RE.sub(lambda m: m.group(1) or "", text)
    try:
        return safeio.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (ValueError, RecursionError):
        return None


def _ts_paths_chain(root: Path, rel: str, depth: int = 0) -> tuple[Any, str | None, str | None]:
    """(paths, dir of the config holding them, resolved baseUrl) of tsconfig `rel`, following
    a relative `extends`, as TypeScript inherits both from the config it extends."""
    data = _read_jsonc(root / rel)
    if not isinstance(data, dict):
        return None, None, None
    opts = data.get("compilerOptions")
    opts = opts if isinstance(opts, dict) else {}
    here = posixpath.dirname(rel)
    paths = opts.get("paths") if isinstance(opts.get("paths"), dict) else None
    paths_dir = here if paths is not None else None
    base_url = opts.get("baseUrl")
    base = posixpath.normpath(posixpath.join(here, base_url)) if isinstance(base_url, str) else None
    parents = data.get("extends")
    for ext in reversed(parents if isinstance(parents, list) else [parents]):
        if paths is not None and base is not None:
            break
        if isinstance(ext, str) and ext.startswith(".") and depth < 5:
            ext = ext if ext.endswith(".json") else f"{ext}.json"
            p_paths, p_dir, p_base = _ts_paths_chain(
                root, posixpath.normpath(posixpath.join(here, ext)), depth + 1
            )
            if paths is None:
                paths, paths_dir = p_paths, p_dir
            base = base or p_base
    return paths, paths_dir, base


def _ts_table(paths: Any, base: str) -> list[tuple[str, str, bool, list[str]]]:
    table = []
    for pattern, targets in paths.items():
        if not isinstance(pattern, str) or not isinstance(targets, list):
            continue
        prefix, star, suffix = pattern.partition("*")
        repo_targets = [posixpath.join(base, t) for t in targets if isinstance(t, str)]
        if repo_targets:  # a wildcard key may map to a fixed target, as TS allows
            table.append((prefix, suffix, bool(star), repo_targets))
    return table


def _tsconfig_paths(root: Path, rel_dir: str = "") -> list[tuple[str, str, bool, list[str]]]:
    """`rel_dir`'s tsconfig/jsconfig `compilerOptions.paths`, made repo-relative: through
    `extends`, through the `references` of a solution config (Vite's `tsconfig.app.json`),
    and from an Nx-style `tsconfig.base.json`."""
    for name in ("tsconfig.json", "jsconfig.json", "tsconfig.base.json"):
        rel = posixpath.join(rel_dir, name) if rel_dir else name
        configs = [rel]
        data = _read_jsonc(root / rel)
        if isinstance(data, dict) and isinstance(data.get("references"), list):
            for ref in data["references"]:
                ref_path = ref.get("path") if isinstance(ref, dict) else None
                if isinstance(ref_path, str):
                    ref_rel = posixpath.normpath(posixpath.join(rel_dir, ref_path))
                    configs.append(
                        ref_rel if ref_rel.endswith(".json") else f"{ref_rel}/tsconfig.json"
                    )
        table = []
        for cfg in configs:
            paths, paths_dir, base = _ts_paths_chain(root, cfg)
            if paths is not None:
                table += _ts_table(paths, base or paths_dir or rel_dir or ".")
            if base is not None:  # `baseUrl` alone resolves `components/App` under it (CRA)
                table.append(("", "", True, [posixpath.join(base, "*")]))
        if table:
            # Longest prefix first, as TypeScript picks the most specific pattern.
            return sorted(table, key=lambda row: -len(row[0]))
    return []


_JSONC_RE = re.compile(r'("(?:\\.|[^"\\])*(?:"|\\?\Z))|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)')


_TS_CONFIGS = frozenset({"tsconfig.json", "jsconfig.json", "tsconfig.base.json"})


def _js_cands(
    target: str, src_dir: Path, lang: str = "", ctx: dict[str, Any] | None = None
) -> list[str]:
    if not target.startswith("."):
        here = src_dir.as_posix()
        own = next(
            (
                rows
                for d, rows in (ctx or {}).get("js_scoped_paths", ())
                if here == d or here.startswith(d + "/")
            ),
            None,
        )
        aliased = (own and js_alias_paths(target, {"js_paths": own})) or js_alias_paths(target, ctx)
        if aliased:
            return [c for a in aliased for c in _js_stem_cands(a, lang)]
        return []  # a bare specifier is a package, never a same-stem repo file
    return _js_stem_cands(_relative_base(src_dir, target), lang)


def _js_stem_cands(base: str, lang: str) -> list[str]:
    stems = [base]
    for js in (".js", ".jsx", ".mjs", ".cjs"):
        if base.endswith(js):  # TS sources are imported with .js specifiers
            stems.append(base[: -len(js)])
    cands = [c for s in stems for ext in _JS_EXTENSIONS for c in (s + ext, f"{s}/index{ext}")]
    if base == ".":  # `require('..')` from a top-level folder: the repo root's index
        cands = [f"index{ext}" for ext in _JS_EXTENSIONS]
    if lang == "javascript" and base != stems[-1]:
        return [base, *cands]
    return [*cands, base]


#: A Go import names a package (a directory); this bounds the files linked per import.
GO_PACKAGE_MAX_FILES = 100


#: First path element of the standard library's packages (and cgo's `C`).
_GO_STDLIB = frozenset(
    "C archive bufio builtin bytes cmp compress container context crypto database debug "
    "embed encoding errors expvar flag fmt go hash html image index io iter log maps math "
    "mime net os path plugin reflect regexp runtime slices sort strconv strings structs sync "
    "syscall testing text time unicode unique unsafe weak".split()
)


def go_package_files(target: str, ctx: dict[str, Any]) -> list[str]:
    """The non-test .go files of the package an import path names (first N, sorted)."""
    modules, module = ctx.get("go_modules", {}), target
    while module and module not in modules:  # the longest module path wins, as in Go
        module = module.rpartition("/")[0]
    if not module and "" not in modules.values():
        # The standard library's `net/http` is never a repo `http/` folder.
        if target.split("/")[0] in _GO_STDLIB:
            return []
        # Without go.mod the directory is a guess by last segment: one file, as before,
        # not a fan-out over a namesake directory.
        d = _go_dir_by_tail(ctx).get(target.split("/")[-1])
        return [p for p in ctx["by_dir"].get(d, []) if p.endswith(".go")][:1] if d else []
    if not module:
        return []  # outside the known module paths: a third-party package
    folder = posixpath.join(modules[module], target[len(module) :].strip("/")).rstrip("/")
    files = ctx["by_dir"].get(folder, [])
    return [p for p in files if p.endswith(".go") and not p.endswith("_test.go")][
        :GO_PACKAGE_MAX_FILES
    ]


def _go_cands(target: str, ctx: dict[str, Any]) -> list[str]:
    return go_package_files(target, ctx)[:1]


def _hcl_cands(target: str, src_dir: Path, ctx: dict[str, Any]) -> list[str]:
    """A local module is a directory: its `main.tf`, else its first `.tf`."""
    if not target.startswith("."):
        return []
    base = _relative_base(src_dir, target).removeprefix("./").rstrip("/")
    tf = [p for p in ctx["by_dir"].get(base, []) if p.endswith(".tf")]
    return [f"{base}/main.tf", *tf[:1]]


def _rust_stem(stem: str) -> list[str]:
    return [f"{stem}.rs", f"{stem}/mod.rs"]


def _rust_under(base_dir: Path, parts: list[str]) -> list[str]:
    """`parts` below a directory: the module file, then its parent's (an item in it)."""
    cands = _rust_stem((base_dir / "/".join(parts)).as_posix())
    if len(parts) > 1:
        cands += _rust_stem((base_dir / "/".join(parts[:-1])).as_posix())
    return cands


def rust_outside_inline_mods(target: str, depth: int) -> str:
    """`super::x` written inside `depth` inline `mod {}` blocks, as seen from the file:
    each block absorbs one `super` (`mod tests { use super::*; }` is this file)."""
    parts = target.split("::")
    if not depth or parts[0] != "super":
        return target
    while depth and parts and parts[0] == "super":
        parts, depth = parts[1:], depth - 1
    if parts[:1] != ["super"]:
        parts = ["self", *parts]
    return "::".join(parts)


def _rust_module_dir(from_path: str) -> Path:
    """The folder a file's child modules live in: `a/b.rs` -> `a/b`, `a/mod.rs` -> `a`."""
    p = Path(from_path)
    crate_root = p.parent.name == "bin" or (
        p.parent.name in ("tests", "examples", "benches") and "src" not in p.parts
    )
    if crate_root or p.name in ("mod.rs", "lib.rs", "main.rs"):
        return p.parent
    return p.parent / p.stem


def _rust_relative(parts: list[str], from_path: str) -> list[str]:
    """`self::` / `super::`, resolved from the importing module."""
    base = _rust_module_dir(from_path)
    at_self = parts[0] == "self"
    if at_self:
        parts = parts[1:]
    while parts and parts[0] == "super":
        base, parts, at_self = base.parent, parts[1:], False
    cands = _rust_under(base, parts) if parts else []
    if len(parts) <= 1:  # an item of `base` itself, or `base` named whole
        if at_self:
            cands.append(from_path)
        else:
            cands += _rust_stem(base.as_posix())
            cands += [(base / "lib.rs").as_posix(), (base / "main.rs").as_posix()]
    return cands


def _rust_cands(target: str, from_path: str, ctx: dict[str, Any]) -> list[str]:
    parts = target.rstrip(":").split("::")
    crate_name = ctx.get("rust_crate")
    src_dir = Path(from_path).parent
    if parts[0] in ("self", "super"):
        return _rust_relative(parts, from_path)
    crates: dict[str, str] = ctx.get("rust_crates") or {}
    here = src_dir.as_posix()
    own = max(
        (d for d in crates.values() if not d or here == d or here.startswith(f"{d}/")),
        key=len,
        default="",
    )
    in_crate = parts[0] in ("crate", crate_name) or parts[0] in crates
    if in_crate:
        # A workspace member's paths are below its own folder: `crates/app/src/...`.
        base = crates.get(parts[0], "") if parts[0] in crates else own
        pre = f"{base}/" if base else ""
        parts = parts[1:]
        if not parts:
            return []
    else:
        pre = ""
    rel = "/".join(parts)
    cands = _rust_stem(f"{pre}src/{rel}") + _rust_stem(f"{pre}{rel}")
    if not in_crate:
        cands += [str(src_dir / f"{rel}.rs"), str(src_dir / f"{rel}/mod.rs")]
    if len(parts) > 1:
        parent = "/".join(parts[:-1])
        cands += _rust_stem(f"{pre}src/{parent}") + _rust_stem(f"{pre}{parent}")
    elif in_crate:  # `use my_geo::area`: an item of the crate root, re-exported or defined there
        cands += [f"{pre}src/lib.rs"]
    if not in_crate:
        for tail in parts[-1:-3:-1]:
            cands += _nested(ctx, f"{tail}.rs")
    return cands


def _csharp_cands(target: str, ctx: dict[str, Any]) -> list[str]:
    parts = target.split(".")
    cands = []
    for stem in ["/".join(parts)] + (["/".join(parts[:-1])] if len(parts) > 1 else []):
        cands += [f"{stem}.cs", f"src/{stem}.cs"]
    for tail in parts[-1:-3:-1]:
        cands += _nested(ctx, f"{tail}.cs")
    return cands


def _php_cands(target: str, src_dir: Path, ctx: dict[str, Any]) -> list[str]:
    if "/" in target or "." in target:  # an include path; a `use` name has neither
        if target.startswith("/"):
            return []
        # `./x` is only the includer's directory; a bare path may also be the root's.
        local = _relative_base(src_dir, target)
        return [local] if target.startswith(".") else [local, target]
    clean = target.replace("\\", "/").strip("/")
    cands = []
    for stem in [clean] + ([clean.rsplit("/", 1)[0]] if "/" in clean else []):
        cands += [f"{stem}.php", f"src/{stem}.php"]
        if stem.startswith("App/"):  # PSR-4's usual root
            cands += [f"app/{stem[4:]}.php", f"src/{stem[4:]}.php"]
    return cands + _nested(ctx, f"{clean.split('/')[-1]}.php")


#: Language -> (extension, conventional source root).
_JVM_LAYOUT = {
    "java": ("java", "src/main/java"),
    "kotlin": ("kt", "src/main/kotlin"),
    "scala": ("scala", "src/main/scala"),
}


def _path_hits(parts: list[str], ext: str, ctx: dict[str, Any]) -> list[str]:
    """`a/b/C.ext` itself, else the first file ending in that whole path."""
    rel = f"{'/'.join(parts)}.{ext}"
    named = ctx["by_name"].get(f"{parts[-1]}.{ext}", [])
    return [rel, *[p for p in named if p.endswith(f"/{rel}")][:1]]


def _java_cands(target: str, ctx: dict[str, Any]) -> list[str]:
    """The type's own file; for a static member or nested type, its enclosing type's."""
    parts = target.split(".")
    cands = _path_hits(parts, "java", ctx)
    while len(parts) > 1 and parts[-2][:1].isupper():  # a type name, never a package
        parts = parts[:-1]
        cands += _path_hits(parts, "java", ctx)
    return cands


def jvm_import_files(target: str, lang: str, files: set[str], ctx: dict[str, Any]) -> list[str]:
    """What a Java/Kotlin/Scala import names: a type's file, else every file of a package
    (`a.b.*`, or a Kotlin/Scala top-level declaration `a.b.helper`)."""
    ext, source_root = _JVM_LAYOUT[lang]
    parts = target.split(".")
    wildcard = parts[-1] in ("*", "_")
    if wildcard:
        parts = parts[:-1]
    if not parts:
        return []
    if lang == "java":
        cands = _java_cands(".".join(parts), ctx)
    elif wildcard:  # `a.b.Obj.*`; never the loose basename guess for a package
        cands = _path_hits(parts, ext, ctx)
    else:
        cands = _jvm_cands(".".join(parts), ctx, ext, source_root)
    hit = next((c for c in cands if c in files), None)
    if hit:
        return [hit]
    if not wildcard:
        if lang == "java":
            return []
        parts = parts[:-1]
    if len(parts) < 2:  # one segment would match any folder of that name
        return []
    if "dirs_by_tail" not in ctx:
        tails: dict[str, list[str]] = defaultdict(list)
        for d in sorted(ctx["by_dir"]):
            tails[d.rsplit("/", 1)[-1]].append(d)
        ctx["dirs_by_tail"] = tails
    package = "/" + "/".join(parts)
    return [
        p
        for d in ctx["dirs_by_tail"].get(parts[-1], [])
        if f"/{d}".endswith(package)
        for p in ctx["by_dir"][d]
        if p.endswith(f".{ext}")
    ][:GO_PACKAGE_MAX_FILES]


def _jvm_cands(target: str, ctx: dict[str, Any], ext: str, source_root: str) -> list[str]:
    """Kotlin and Scala: the type's own file, then its package's."""
    parts = target.split(".")
    cands = []
    for stem in ["/".join(parts)] + (["/".join(parts[:-1])] if len(parts) > 1 else []):
        cands += [f"{stem}.{ext}", f"{source_root}/{stem}.{ext}", f"src/{stem}.{ext}"]
    for tail in parts[-1:-3:-1]:
        cands += ctx["by_name"].get(f"{tail}.{ext}", [])[:1]
    return cands


def swift_module_files(target: str, resolved: str, ctx: dict[str, Any]) -> list[str]:
    """Every .swift file of the `Sources/<Module>` an import resolved into (first N)."""
    root = f"Sources/{target.split('.')[0]}"
    if not resolved.startswith(root + "/"):
        return []
    return sorted(
        p
        for d, files in ctx["by_dir"].items()
        if d == root or d.startswith(root + "/")
        for p in files
        if p.endswith(".swift")
    )[:GO_PACKAGE_MAX_FILES]


def _swift_cands(target: str, ctx: dict[str, Any]) -> list[str]:
    clean = target.split(".")[0]
    in_module = [p for p in ctx["by_dir"].get(f"Sources/{clean}", []) if p.endswith(".swift")]
    return [
        f"{target}.swift",
        f"{clean}.swift",
        f"Sources/{clean}/{clean}.swift",
        f"Sources/{clean}.swift",
        f"Sources/{clean}/main.swift",
        *in_module[:1],
        *_nested(ctx, f"{target.split('.')[-1]}.swift"),
    ]


def _ruby_cands(target: str, src_dir: Path, ctx: dict[str, Any]) -> list[str]:
    if target.startswith("."):
        base = _relative_base(src_dir, target)
        return [f"{base}.rb", base]
    stem = target.removesuffix(".rb")
    return [
        str(src_dir / f"{stem}.rb"),
        f"lib/{stem}.rb",
        f"{stem}.rb",
        f"src/{stem}.rb",
        *_nested(ctx, f"{stem.split('/')[-1]}.rb"),
    ]


def _bash_cands(target: str, src_dir: Path, ctx: dict[str, Any]) -> list[str]:
    if target.startswith((".", "/")):
        return [_relative_base(src_dir, target)]
    # `"$DIR/x"` is most often the script's own directory.
    head, sep, rest = target.partition("/")
    if sep and head.startswith("$"):
        target = rest
    return [
        str(src_dir / target),
        target,
        f"bin/{target}",
        f"scripts/{target}",
        *_nested(ctx, target.split("/")[-1]),
    ]


# C standard and POSIX headers: `<string.h>` is not some repo's `lib/x/string.h`.
_C_SYSTEM_HEADERS = frozenset(
    f"{n}.h"
    for n in (
        "assert complex ctype errno fenv float inttypes iso646 limits locale math setjmp "
        "signal stdalign stdarg stdatomic stdbool stddef stdint stdio stdlib stdnoreturn "
        "string tgmath threads time uchar wchar wctype "
        "dirent dlfcn fcntl netdb pthread sched semaphore strings termios unistd"
    ).split()
)


def _c_cands(target: str, src_dir: Path, angle: bool, ctx: dict[str, Any]) -> list[str]:
    """Includer's directory (quoted form), then the whole path, then the basename."""
    path = posixpath.normpath(target)
    tail = re.sub(r"^(?:\.\./)+", "", path)
    named = ctx["by_name"].get(path.rsplit("/", 1)[-1], [])
    suffixed = [p for p in named if p == tail or p.endswith("/" + tail)]
    if angle:
        if tail in _C_SYSTEM_HEADERS:
            return [tail, f"include/{tail}"]
        return suffixed[:1]
    local = posixpath.normpath(posixpath.join(src_dir.as_posix(), path))
    return [local, *suffixed[:1], *named[:1]]


def resolve_import(
    target: str,
    from_path: str,
    lang: str,
    file_index: set[str],
    ctx: dict[str, Any] | None = None,
    raw: str = "",
) -> str | None:
    """Map an import target to an in-repo file path when possible."""
    if ctx is None:
        ctx = path_index(file_index)
    src_dir = Path(from_path).parent
    cands: list[str] = []
    if lang == "python":
        cands = _python_cands(target, src_dir, file_index, ctx)
    elif lang in ("javascript", "typescript", "tsx"):
        cands = _js_cands(target, src_dir, lang, ctx)
    elif lang == "go":
        cands = _go_cands(target, ctx)
    elif lang in ("c", "cpp", "objc"):
        angle = re.match(r"\s*#\s*\w+\s*<", raw) is not None
        cands = _c_cands(target, src_dir, angle, ctx)
    elif lang == "hcl":
        cands = _hcl_cands(target, src_dir, ctx)
    elif lang in _JVM_LAYOUT:
        cands = jvm_import_files(target, lang, file_index, ctx)[:1]
    elif lang == "rust":
        cands = _rust_cands(target, from_path, ctx)
    elif lang == "csharp":
        cands = _csharp_cands(target, ctx)
    elif lang == "php":
        cands = _php_cands(target, src_dir, ctx)
    elif lang == "swift":
        cands = _swift_cands(target, ctx)
    elif lang == "ruby":
        cands = _ruby_cands(target, src_dir, ctx)
    elif lang in ("bash", "sh"):
        cands = _bash_cands(target, src_dir, ctx)
    for c in cands:
        # Normalising through Path is the slow part, so only where it can matter.
        if c.startswith(".") or c.endswith("/") or "//" in c or "/." in c or "\\" in c:
            c = Path(c).as_posix().removeprefix("./")
        if c in file_index:
            return c
    return None


def package_manifests(root: Path, files: Iterable[str]) -> list[tuple[str, dict[str, Any]]]:
    """(directory, parsed JSON) of every `package.json` among `files`."""
    out = []
    for rel in files:
        if rel == "package.json" or rel.endswith("/package.json"):
            try:
                data = safeio.loads(safeio.read_text(root / rel) or "")
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict):
                out.append((posixpath.dirname(rel), data))
    return out


#: Build output folders whose sources usually sit in `src/` or `source/`.
_BUILD_DIRS = ("dist", "distribution", "build", "out", "lib", "esm", "cjs")


def _entry_targets(pkg_dir: str, spec: Any) -> list[str]:
    """Repo paths an `exports`/`imports`/`main` value names, plus its likely sources.

    A pattern target (`./dist/helpers/*.js`) keeps its `*` for `js_alias_paths` to fill.
    """
    out: list[str] = []
    stack = [spec]  # no recursion: the file sets the depth
    while stack:
        node = stack.pop()
        if isinstance(node, dict):  # conditions: `{"types": ..., "import": ..., "default": ...}`
            stack.extend(reversed(node.values()))
        elif isinstance(node, list):  # fallbacks, tried in order
            stack.extend(reversed(node))
        elif isinstance(node, str) and node.startswith("."):
            out += _path_targets(pkg_dir, node)
    return out


def _path_targets(pkg_dir: str, spec: str) -> list[str]:
    rel = posixpath.normpath(posixpath.join(pkg_dir, spec)).removesuffix(".d.ts")
    head, _, tail = posixpath.normpath(spec).partition("/")
    if head in _BUILD_DIRS and tail:  # `./dist/index.js` built from `src/index.ts`
        return [
            rel,
            *(posixpath.normpath(posixpath.join(pkg_dir, d, tail)) for d in ("src", "source")),
        ]
    return [rel]


#: Folders whose `package.json` is a copy, not the package: a test fixture or an example
#: may reuse the real package's name.
_NOT_THE_PACKAGE_RE = re.compile(
    r"(?i)fixture|example|sample|demo|(?:^|/)(?:tests?|e2e|node_modules)(?:/|$)"
)


def _dot_relative(spec: Any) -> Any:
    return f"./{spec}" if isinstance(spec, str) and spec and not spec.startswith(".") else spec


def _subpath_row(key: str, targets: list[str]) -> tuple[str, str, bool, list[str]]:
    """An alias row for one `exports`/`imports` key: exact, or a `*` pattern."""
    prefix, star, suffix = key.partition("*")
    return (prefix, suffix, bool(star), targets)


def _package_paths(
    root: Path,
    files: Iterable[str],
    alternates: dict[str, list[str]] | None = None,
    scoped: dict[str, list[tuple[str, str, bool, list[str]]]] | None = None,
) -> list[tuple[str, str, bool, list[str]]]:
    """Each package's own name as an alias (`import {x} from 'mylib'`), as Node resolves it,
    and its `imports` field (`#internal/*`). A nested package's `imports` also go into
    `scoped[pkg_dir]`: `#internal` names a file of the importer's own package."""
    rows = []
    seen: set[str] = set()
    # The root package first, then real ones before fixture and example copies of the same name.
    manifests = sorted(
        package_manifests(root, files),
        key=lambda m: (m[0] != "", bool(_NOT_THE_PACKAGE_RE.search(m[0])), m[0].count("/"), m[0]),
    )
    for pkg_dir, data in manifests:
        imports = data.get("imports")
        if isinstance(imports, dict):
            for key, spec in imports.items():
                if isinstance(key, str) and key.startswith("#") and pkg_dir and scoped is not None:
                    scoped.setdefault(pkg_dir, []).append(
                        _subpath_row(key, _entry_targets(pkg_dir, spec))
                    )
                if isinstance(key, str) and key.startswith("#") and key not in seen:
                    seen.add(key)
                    rows.append(_subpath_row(key, _entry_targets(pkg_dir, spec)))
                    if alternates is not None and isinstance(spec, (dict, list)):
                        alternates[key] = _entry_targets(pkg_dir, spec)
        name = data.get("name")
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        fallbacks = [
            posixpath.normpath(posixpath.join(pkg_dir, d)) for d in ("src", "source", "lib", ".")
        ]
        exports = data.get("exports")
        if not isinstance(exports, dict) or not any(str(k).startswith(".") for k in exports):
            exports = {".": exports} if exports is not None else {}
        main = [
            t
            for k in ("source", "module", "main", "types")
            # `"main": "index.js"` is a path; only `exports`/`imports` insist on `./`.
            for t in _entry_targets(pkg_dir, _dot_relative(data.get(k)))
        ]
        for key, spec in exports.items():
            sub = str(key).removeprefix(".")
            targets = _entry_targets(pkg_dir, spec) + (main + fallbacks if not sub else [])
            rows.append(_subpath_row(name + sub, targets))
            if alternates is not None and isinstance(spec, (dict, list)) and "*" not in sub:
                alternates[name + sub] = _entry_targets(pkg_dir, spec)
        if "." not in exports:
            rows.append((name, "", False, main + fallbacks))
        rows.append((f"{name}/", "", True, [posixpath.join(f, "*") for f in fallbacks]))
    return rows


def js_condition_targets(target: str, lang: str, files: set[str], ctx: dict[str, Any]) -> list[str]:
    """Every existing file a conditional `exports`/`imports` entry can load
    (`{"import": "./src/index.js", "require": "./lib/index.cjs"}`): each is a real dependency."""
    out: list[str] = []
    for t in ctx.get("js_alias_alternates", {}).get(target, ()):
        hit = next((c for c in _js_stem_cands(t, lang) if c in files), None)
        if hit and hit not in out:
            out.append(hit)
    return out


def _js_alias_tables(
    root: Path, files: list[str], alternates: dict[str, list[str]], ctx: dict[str, Any]
) -> None:
    """`js_paths`, the repo-wide alias rows, and `js_scoped_paths`: per monorepo package,
    deepest first, its own tsconfig paths and `package.json` `imports`, which `_js_cands`
    asks before the repo-wide table."""
    by_dir: dict[str, list[tuple[str, str, bool, list[str]]]] = {}
    for d in sorted(
        {posixpath.dirname(f) for f in files if posixpath.basename(f) in _TS_CONFIGS} - {""}
    ):
        if "node_modules" not in d.split("/") and (rows := _tsconfig_paths(root, d)):
            by_dir[d] = rows
    nested = [row for rows in by_dir.values() for row in rows]
    pkg_imports: dict[str, list[tuple[str, str, bool, list[str]]]] = {}
    package_rows = _package_paths(root, files, alternates, pkg_imports)
    for d, rows in pkg_imports.items():  # a package's `#internal` beside its tsconfig paths
        if "node_modules" not in d.split("/"):
            by_dir[d] = sorted(by_dir.get(d, []) + rows, key=lambda row: -len(row[0]))
    if by_dir:
        ctx["js_scoped_paths"] = sorted(by_dir.items(), key=lambda kv: -kv[0].count("/"))
    if js_paths := _tsconfig_paths(root) + package_rows + nested:
        ctx["js_paths"] = sorted(js_paths, key=lambda row: -len(row[0]))


def _manifest_text(path: Path) -> str:
    """The text of a root manifest, "" when there is none; says so if one cannot be read."""
    text = safeio.read_text(path)
    if text is None and os.path.lexists(path):
        diagnostic(f"warning: {path.name} is not a readable file; its settings are not used")
    return text or ""


def repo_context(root: Path, files: Iterable[str] = ("package.json",)) -> dict[str, Any]:
    """Repo-level facts used to resolve imports (Go module paths, Rust crate name, JS aliases)."""
    ctx: dict[str, Any] = {}
    # Module path -> its folder; the root's first, then those nearest to it.
    nested = {f for f in files if f.endswith("/go.mod")}
    modules: dict[str, str] = {}
    for f in ["go.mod", *sorted(nested, key=lambda f: (f.count("/"), f))]:
        for line in _manifest_text(root / f).split("\n"):
            parts = line.split(None, 2)
            if line.startswith("module ") and len(parts) > 1:
                modules.setdefault(parts[1].strip('"'), posixpath.dirname(f))
                break
    if modules:
        ctx["go_modules"] = modules
    if cargo := _manifest_text(root / "Cargo.toml"):
        in_pkg = False
        for line in cargo.split("\n"):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_pkg = stripped == "[package]"
            elif in_pkg and stripped.startswith("name"):
                parts = stripped.split("=", 1)
                if len(parts) == 2:
                    crate_name = parts[1].strip().strip('"').strip("'")
                    ctx["rust_crate"] = crate_name.replace("-", "_")
                    break
    # tsconfig aliases first: an exact key returns on the first match.
    alternates: dict[str, list[str]] = {}
    files = sorted(
        files
    )  # a set arrives in hash order; duplicate crate/alias winners must not depend on it
    # Every crate of a Cargo workspace, `my_core` -> `crates/my-core`, for `use my_core::x`.
    crates = {}
    for f in files:
        if posixpath.basename(f) == "Cargo.toml":
            toml = safeio.read_text(root / f) or ""
            m = re.search(r"^\[package\][^\[]*?^[ \t]*name\s*=\s*[\"']([^\"']+)", toml, re.M | re.S)
            if m:
                crates[m.group(1).replace("-", "_")] = posixpath.dirname(f)
    if crates:
        ctx["rust_crates"] = crates
    # A monorepo package's own tsconfig (`apps/web/tsconfig.json`), deepest first, so
    # `_js_cands` asks the importer's package before the repo-wide table.
    _js_alias_tables(root, files, alternates, ctx)
    if alternates:
        ctx["js_alias_alternates"] = alternates
    return ctx


# --- Call targets the source itself proves: typed receivers and imported names.

KIND_TYPED = "receiver_typed"
# Declared as a `Protocol`, so several unrelated classes may be what runs.
KIND_PROTOCOL = "protocol_member"
KIND_MODULE = "module_member"
KIND_OUTSIDE = "external_receiver"

CLASS_KINDS = frozenset(
    {"class", "interface", "struct", "enum", "protocol", "trait", "object", "type"}
)
# "signature": a TS ambient declaration, reachable by import or typed receiver only.
_FUNC_KINDS = frozenset({"function", "method", "signature"})
# The `export` statements that name a module or a default: `export * [as x] [from]`,
# `export {...} [from]`. Any other declares what its own file defines.


# Kept (group 1): a regex, a template and what `_JS_STRING_OR_COMMENT_RE` keeps.
_JS_CODE_OR_COMMENT_RE = re.compile(
    rf"({JS_REGEX_LITERAL}|`(?:\\.|[^`\\])*(?:`|\\?\Z))|{_JS_STRING_OR_COMMENT_RE.pattern}", re.S
)


def _js_uncomment(code: str) -> str:
    r"""Drop JS comments, keeping literals: `"./a//b"` and `/^https:\/\//` hold no comment."""
    return _JS_CODE_OR_COMMENT_RE.sub(lambda m: m[1] or m[2] or " ", code)


_JS_LOAD_RE = re.compile(
    r"""(?:(?<![\w$.])|(?<=\.\.\.))(?:require|import)\s*\(\s*['"]([^'"\n]+)['"]"""
)
_REQUIRE = r"""(?<![\w$.])require\(\s*['"]([^'"\n]+)['"]\s*\)"""
_CJS_REQUIRE_RE = re.compile(
    rf"(?:\b(?:const|let|var|import)\s+|^[ \t]*)([\w$]+)[ \t]*=\s*{_REQUIRE}(?![ \t]*[.(\[])", re.M
)
# `const f = require('./m').f`
_CJS_REQUIRE_MEMBER_RE = re.compile(
    rf"\b(?:const|let|var)\s+([\w$]+)[ \t]*=\s*{_REQUIRE}[ \t]*\.[ \t]*([A-Za-z_$][\w$]*)"
    r"(?![\w$]|\s*[.(\[])"
)
# TypeScript `export = f`
_TS_EXPORT_EQ_RE = re.compile(r"^export[ \t]*=[ \t]*([\w$]+)", re.M)
# An object literal's own method or function-valued property.
_CJS_METHOD_RE = re.compile(
    r"(?:(?:async|get|set)\s+)?\*?\s*([\w$]+)\s*"
    r"(?:\(|:\s*(?:async\s+)?(?:function\b|\([^()]*\)\s*=>|[\w$]+\s*=>))"
)
# `module.exports = X`, `exports.f = X`, `const api = module.exports = {}`, at the top level.
_CJS_EXPORT_RE = re.compile(
    r"^(?:(?:const|let|var)\s+(?P<alias>[\w$]+)\s*=\s*)?(?:exports\s*=\s*)?"
    r"(?P<lhs>module\.exports|(?:module\.)?exports\.(?P<prop>[\w$]+))\s*=(?![=>])[ \t]*",
    re.M,
)
_CJS_FUNCTION_RE = re.compile(r"(?:async\s+)?function\b|(?:async\s*)?(?:\([^()]*\)|[\w$]+)\s*=>")
_CJS_CLASS_RE = re.compile(r"class\s+(?!extends\b)([\w$]+)")
_CJS_NAME_RE = re.compile(r"(?!require\b)([\w$]+)[ \t\r]*(?:;|$)", re.M)
_CJS_DOTTED_RE = re.compile(r"([\w$]+\.[\w$]+)[ \t\r]*(?:;|$)", re.M)
_CJS_FORWARD_RE = re.compile(rf"{_REQUIRE}(?:\.([\w$]+))?[ \t\r]*(?:;|$)", re.M)
# `Object.assign(module.exports, require('./m'))`: every name of `./m`, like `export *`.
_CJS_ASSIGN_RE = re.compile(
    rf"^Object\.assign\(\s*(?:module\.)?exports\s*,\s*{_REQUIRE}\s*\)", re.M
)

# A module-level `name = value`, at column 0; `{n}` is the escaped name.
_PY_VALUE = (
    r"^(?:[\w.]+[ \t]*,[ \t]*)*(?:\([ \t]*)?{n}(?![\w.])[ \t]*(?:,[ \t]*\*?[\w.]+[ \t]*)*,?\)?"
    r"[ \t]*(?::[^=\n]*)?=(?!=)"
)
_JS_VALUE = (
    r"^(?:export[ \t]+)?(?:const|let|var)\s+(?:{n}(?![\w$])[ \t]*(?::[^=\n]+)?"
    r"|\{[^}=]*(?<![\w$]){n}(?![\w$])[^}=]*\}|\[[^\]=]*(?<![\w$]){n}(?![\w$])[^\]=]*\])"
    r"\s*=(?![=>])|^(?:module\.)?exports\.{n}[ \t]*=(?![=>])"
)
_JS_DEFAULT_VALUE = (
    r"^export[ \t]+default[ \t]+(?!(?:async[ \t]+)?function\b|(?:abstract[ \t]+)?class\b)"
    r"(?=\(|[\w$.]+(?:[ \t]*<[^()=;]*>)?[ \t]*\(|[\w$]+[ \t]+(?:as|satisfies)\b)"
)
_JS_WHOLE_VALUE = r"^module\.exports[ \t]*=(?![=>])(?=[ \t]*[\w$.]+[ \t]*\()"
# The first argument of a call, or what `(B)` and `B as T` hold; never an arrow's parameter.
_JS_GIVEN_RE = re.compile(
    r"(?:^\s*|\(\s*)([A-Za-z_$][\w$]*)\s*(?![^()]*\)\s*(?::[^=()]*)?=>)(?=[),]|\s(?:as|satisfies)\b)"
)
_JS_MODULE_VALUE_RE = re.compile(
    r"^(?:export[ \t]+)?(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)", re.M
)
_JS_CALL_HEAD_RE = re.compile(r"\s*(?:(?:new|await)\s+)?([A-Za-z_$][\w$]*)(?:\.[\w$]*)*\s*\(")
_QUOTED_RE = re.compile("'[^'\\n]*'|\"[^\"\\n]*\"")
# A module that can make up names at run time.
_DYNAMIC_PY = re.compile(r"\b__getattr__\b|\bglobals\(\)|\bsetattr\(|\bsys\.modules\b")
_DYNAMIC_JS = re.compile(r"\bexports\[|Object\.(?:assign|defineProperty)\(\s*(?:module\.)?exports")


def _value_of(text: str, pattern: str, name: str) -> str | None:
    """The right side of the module-level statement `pattern` finds for `name`: its first
    line and the indented or closing lines after it."""
    found = re.search(
        pattern.replace("{{", "{").replace("}}", "}").replace("{n}", re.escape(name)), text, re.M
    )
    if found is None:
        return None
    first, *rest = text[found.end() : found.end() + 2000].split("\n")
    for line in rest:
        if line and line[0] not in " \t)]}":
            break
        first += "\n" + line
    return first


def _object_members(text: str, start: int) -> list[str]:
    """The top-level entries of the object literal opening at `text[start]`."""
    depth, piece, out = 0, "", []
    for ch in text[start:]:
        depth += 1 if ch in "([{" else -1 if ch in ")]}" else 0
        if not depth:
            break
        if ch == "," and depth == 1:
            out.append(piece)
            piece = ""
        elif depth > 1 or ch != "{":
            piece += ch
    return [p.strip() for p in [*out, piece] if p.strip()]


def js_pair(line: str, name: str) -> bool:
    """`{ name: () => .. }`: an object's property, which parse.py lists as a function."""
    return re.search(rf"(?:^|[{{,])\s*{re.escape(name)}\s*:", line) is not None


def _split_nested(
    pf: ParsedFile,
    defs: Mapping[str, list[Symbol]],
    imports: dict[str, list[ImportDetail]],
) -> dict[str, list[tuple[tuple[int, int], ImportDetail]]]:
    """Take the imports written inside a function out of a file's module bindings, and
    return them with that function's lines. A name nothing binds at module level keeps them:
    they are all the file says about it."""
    spans = [(s.start_line, s.end_line) for s in pf.symbols if s.kind in _FUNC_KINDS]
    nested: dict[str, list[tuple[tuple[int, int], ImportDetail]]] = defaultdict(list)
    for name, details in list(imports.items()):
        top = []
        for d in details:
            line = d.line or 0
            inside = [span for span in spans if span[0] <= line <= span[1]]
            if inside:
                nested[name].append((min(inside, key=lambda s: s[1] - s[0]), d))
            else:
                top.append(d)
        if top:
            imports[name] = top
        elif defs.get(name):
            del imports[name]
    return nested


def cjs_requires(text: str) -> dict[str, dict[str, int]]:
    """name -> module -> line of every `name = require('module')`."""
    code = _js_uncomment(text)
    required: dict[str, dict[str, int]] = defaultdict(dict)
    line, at_line = 1, 0
    for m in _CJS_REQUIRE_RE.finditer(code):
        line += code.count("\n", at_line, m.start(1))
        at_line = m.start(1)
        required[m[1]].setdefault(m[2], line)
    return required


def _cjs_bind(code: str, imports: dict[str, list[ImportDetail]]) -> dict[str, dict[str, int]]:
    """Add what `require()` binds to the import table; return the whole-module ones."""
    required = cjs_requires(code)
    for name, modules in required.items():
        if name not in imports:
            imports[name] = [
                ImportDetail("", module, "=", line=at) for module, at in sorted(modules.items())
            ]
    line, at_line = 1, 0
    for m in _CJS_REQUIRE_MEMBER_RE.finditer(code):
        line += code.count("\n", at_line, m.start(1))
        at_line = m.start(1)
        imports.setdefault(m[1], [ImportDetail("", m[2], m[3], line=line)])
    _cjs_bind_members(code, required, imports)
    return required


def _cjs_bind_members(
    code: str,
    required: dict[str, dict[str, int]],
    imports: dict[str, list[ImportDetail]],
) -> None:
    """`const up = u.up` and `const { up } = u`, where `u` is a whole required or
    namespace-imported module."""
    modules = {name: sorted(found) for name, found in required.items()}
    for name, details in imports.items():
        modules.setdefault(name, [d.module for d in details if d.name == "*"])
    heads = "|".join(re.escape(n) for n, found in modules.items() if len(found) == 1)
    if not heads:
        return
    member = re.compile(
        rf"\b(?:const|let|var)\s+([\w$]+)[ \t]*=[ \t]*({heads})[ \t]*\.[ \t]*([\w$]+)"
        r"(?![\w$]|\s*[.(\[])"
    )
    line, at = 1, 0
    for m in member.finditer(code):
        line, at = line + code.count("\n", at, m.start()), m.start()
        imports.setdefault(m[1], [ImportDetail("", modules[m[2]][0], m[3], line=line)])
    taken = re.compile(
        rf"\b(?:const|let|var)\s*\{{([^{{}}=]*)\}}\s*=\s*({heads})(?![\w$]|\s*[.(\[])"
    )
    line, at = 1, 0
    for m in taken.finditer(code):
        line, at = line + code.count("\n", at, m.start()), m.start()
        for part in m[1].split(","):
            key, _, alias = part.partition(":")
            key, alias = key.strip(), alias.strip() or key.strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", key) and re.fullmatch(r"[A-Za-z_$][\w$]*", alias):
                imports.setdefault(alias, [ImportDetail("", modules[m[2]][0], key, line=line)])


def _cjs_object(
    entries: list[str],
    member: Callable[[str], ImportDetail | None],
    symbols: list[Symbol],
    defs: dict[str, list[Symbol]],
    found: dict[str, set[str]],
    forwards: dict[str, list[ImportDetail]],
) -> None:
    """What `module.exports = {..}` hands out: names, a required module's, its own methods."""
    for entry in entries:
        if spread := re.fullmatch(r"""\.\.\.\s*require\(\s*['"]([^'"\n]+)['"]\s*\)""", entry):
            forwards["*"].append(ImportDetail("", spread[1], "*"))
        elif taken := re.fullmatch(rf"([\w$]+)\s*:\s*{_REQUIRE}(?:\.([\w$]+))?", entry):
            forwards[taken[1]].append(ImportDetail("", taken[2], taken[3] or "="))
        elif pair := re.fullmatch(r"([\w$]+)(?:\s*:\s*([\w$]+(?:\.[\w$]+)?))?", entry):
            if through := member(pair[2] or ""):
                forwards[pair[1]].append(through)
            else:
                found[pair[1]].add(pair[2] or pair[1])
        elif method := _CJS_METHOD_RE.match(entry):
            found[method[1]].add(method[1])
            if not defs.get(method[1]):
                defs[method[1]].extend(
                    s
                    for s in symbols
                    # `{ f: function () {} }` is kind "function": no name of the module,
                    # but the one `const { f } = require(..)` takes from this export.
                    if s.qualname == method[1] and s.kind in ("method", "function")
                )


def _load_commonjs(
    text: str,
    symbols: list[Symbol],
    defs: dict[str, list[Symbol]],
    imports: dict[str, list[ImportDetail]],
    exports: dict[str, list[ImportDetail]],
) -> None:
    """Add a file's CommonJS bindings to its tables: `const m = require('./m')`, and what
    `module.exports` / `exports.f` hand out ("=" is the whole `module.exports` value).

    shortcut: textual, so only statements at the start of a line are exports."""
    if "require(" not in text and "export" not in text:
        return
    code = _js_uncomment(text)
    required = _cjs_bind(code, imports)

    def member(value: str) -> ImportDetail | None:
        head, _, attr = value.partition(".")
        if attr and len(required.get(head, ())) == 1:  # `impl.f` of a required `impl`
            return ImportDetail("", next(iter(required[head])), attr)
        return None

    found: dict[str, set[str]] = defaultdict(set)
    forwards: dict[str, list[ImportDetail]] = defaultdict(list)
    aliases = set()
    for name in _TS_EXPORT_EQ_RE.findall(code):
        found["="].add(name)
    for m in _CJS_EXPORT_RE.finditer(code):
        key, lhs, at = m["prop"] or "=", m["lhs"], m.end()
        if m["alias"]:
            aliases.add(m["alias"])
        dotted_value = _CJS_DOTTED_RE.match(code, at)
        if dotted_value and (through := member(dotted_value[1])):
            forwards[key].append(through)
        elif forward := _CJS_FORWARD_RE.match(code, at):
            forwards[key].append(ImportDetail("", forward[1], forward[2] or "="))
        elif named := _CJS_CLASS_RE.match(code, at) or _CJS_NAME_RE.match(code, at):
            found[key].add(named[1])
            # `const api = {..}; module.exports = api` hands out what the object holds.
            held = rf"^(?:const|let|var)\s+{re.escape(named[1])}\s*=\s*(?=\{{)"
            if key == "=" and (literal := re.search(held, code, re.M)):
                entries = _object_members(code, literal.end())
                _cjs_object(entries, member, symbols, defs, found, forwards)
        elif _CJS_FUNCTION_RE.match(code, at):
            found[key].add(lhs)
        elif key == "=" and code.startswith("{", at):
            _cjs_object(_object_members(code, at), member, symbols, defs, found, forwards)
    forwards["*"] += [ImportDetail("", module, "*") for module in _CJS_ASSIGN_RE.findall(code)]
    aliases |= set(found.get("=", ()))  # .. or before `module.exports = api`
    for alias in aliases:  # `api.f = ..` after `const api = module.exports = {}`
        for m in re.finditer(rf"^{re.escape(alias)}\.([\w$]+)\s*=(?![=>])[ \t]*", code, re.M):
            named = _CJS_NAME_RE.match(code, m.end())
            found[m[1]].add(named[1] if named else f"{alias}.{m[1]}")
    dotted = {n for names in found.values() for n in names if "." in n}
    for s in symbols:
        if s.qualname in dotted:
            defs[s.qualname].append(s)
    for key in {*found, *forwards}:
        if key not in exports:
            local = [ImportDetail("", "", n) for n in sorted(found.get(key, ()))]
            exports[key] = [*local, *forwards.get(key, ())]


_JS_EXPORT_RE = re.compile(
    r"export\s*(?:type\s*)?(?:(?P<star>\*)(?P<ns>\s*as\s+\S+)?|\{[^{}]*\})\s*(?P<src>from\b)?"
)
# `export default Name` and `export default function|class Name`.
# `export class Worker`, `export function run`, `export const x`: a declaration
# that is also the file's explicit export of that name.
_JS_DECL_EXPORT_RE = re.compile(
    r"export\s+(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(?:function(?:\s*\*\s*|\s+)|(?:class|interface|enum|const|let|var)\s+)"
    r"(?P<name>[A-Za-z_$][\w$]*)"
)
_JS_DEFAULT_RE = re.compile(
    r"export\s+default\s+(?:"
    r"(?:(?:async\s+)?function\b\s*\*?\s*|(?:abstract\s+)?class\s+|interface\s+)"
    r"(?!(?:extends|implements)\b)(?P<def>[A-Za-z_$][\w$]*)"
    r"|(?P<ref>[A-Za-z_$][\w$]*)\s*;?\s*\Z)"
)
_DOTTED = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\Z")
# Builtin types whose instances a literal or annotation can name.
_BUILTIN_TYPES = frozenset(
    {
        "bool", "bytearray", "bytes", "complex", "dict", "float", "frozenset", "int", "list",
        "memoryview", "range", "set", "str", "tuple",
    }
)  # fmt: skip
# `typing` names that stand for a real container; the rest are not types.
_TYPING = {
    "Dict": "dict", "List": "list", "Set": "set", "Tuple": "tuple", "FrozenSet": "frozenset",
    "Text": "str", "DefaultDict": "defaultdict", "OrderedDict": "OrderedDict", "Deque": "deque",
    "Counter": "Counter", "Mapping": "Mapping", "MutableMapping": "MutableMapping",
    "Sequence": "Sequence", "MutableSequence": "MutableSequence", "IO": "IO", "TextIO": "TextIO",
    "BinaryIO": "BinaryIO", "Pattern": "Pattern", "Match": "Match",
}  # fmt: skip
_TYPING_MODULES = ("typing", "typing_extensions", "types", "_typeshed")
# Lower-case callables that are classes, so calling one yields an instance of it.
_LOWER_CLASSES = _BUILTIN_TYPES | {"defaultdict", "deque", "open"}
# Decorators that leave the return annotation true of the call's value.
_PLAIN_DECORATORS = frozenset(
    {"staticmethod", "classmethod", "abstractmethod", "cache", "lru_cache", "override", "wraps"}
)
_PROPERTY_DECORATORS = frozenset({"property", "cached_property"})
# Builtin classes not every platform or Python version has.
_SOME_BUILTINS = frozenset({"WindowsError", "PythonFinalizationError"})
_KEYWORD = re.compile(r"\w+\s*=")
MAX_DEPTH = 8


class Value(NamedTuple):
    """What a name or expression denotes."""

    kind: str  # "class" | "inst" | "func" | "mod" | "ext" | "extinst"
    ref: str  # node id, file path, or the outside name
    # inst/extinst: the class is certain, not merely declared.
    # ext: one attribute may still be read off it (`os.environ`).
    exact: bool = True


class Verdict(NamedTuple):
    """Where a call goes: nodes of this repository, or (no targets) outside it."""

    targets: tuple[str, ...]
    kind: str


# Names and attributes followed to resolve one receiver, so a long chain of
# re-exports cannot exhaust the stack.
MAX_CHAIN = 40


class _ResolutionBudgetExceeded(Exception):
    """The current lookup ran out of depth before it could decide."""


class ReceiverResolver:
    """Resolves calls from captured bindings; one per build."""

    def __init__(
        self,
        g: Graph,
        parsed: Mapping[str, ParsedFile],
        file_index: set[str],
        ctx: dict[str, Any],
        members: Mapping[str, Mapping[str, list[str]]],
        match_bases: Callable[[str, str, str | None, str | None], tuple[list[str], list[str]]],
        text: Callable[[str], str | None],
        external_names: Mapping[str, set[str]],
        own_packages: set[str],
    ) -> None:
        self.own_packages = own_packages
        self.text = text
        self.external_names = external_names
        self.g = g
        self.parsed = parsed
        self.files = file_index
        self.ctx = ctx
        self.members = members
        self.match_bases = match_bases
        self._by_key: dict[str, dict[str, Symbol]] = {}
        # file -> name -> ((first, last line of the function), its import) for imports in one
        self._nested: dict[str, dict[str, list[tuple[tuple[int, int], ImportDetail]]]] = {}
        self._at: tuple[str, Symbol] | None = None  # the symbol whose call is being resolved
        self._defs: dict[str, dict[str, list[Symbol]]] = {}
        self._imports: dict[str, dict[str, list[ImportDetail]]] = {}
        self._stars: dict[str, list[ImportDetail]] = {}
        # JS/TS: exported name -> where it comes from ("*": a star). A detail
        # with no module names something of the file itself.
        self._exports: dict[str, dict[str, list[ImportDetail]]] = {}
        self._names: dict[tuple[str, str, bool], Value | None] = {}
        self._active_names: dict[tuple[str, str, bool], int] = {}
        self._cycle_min: list[int] = []
        self._modules: dict[tuple[str, str], str | None] = {}
        self._outside: dict[str, bool] = {}
        self._members: dict[tuple[str, str], Value | None] = {}
        self._depth = 0
        self._chains: dict[str, tuple[list[str], bool]] = {}
        self._module_values: dict[str, set[str]] = {}  # JS/TS file -> its `const` names
        self._subs: dict[str, list[str]] | None = None
        self._sub_names: dict[str, set[str]] = {}
        self._subs_memo: dict[str, list[str]] = {}
        # Every name an absolute import could reach this repository under.
        self._tops = {part for p in file_index for part in PurePosixPath(p).with_suffix("").parts}

    # ---- per-file tables ----
    def _drop_pairs(self, rel: str, defs: dict[str, list[Symbol]]) -> None:
        """Object properties are no names of the module."""
        lines = (self.text(rel) or "").split("\n")
        for name, found in list(defs.items()):
            defs[name] = [
                s
                for s in found
                if not (
                    s.kind == "function"
                    and 0 < s.start_line <= len(lines)
                    and js_pair(lines[s.start_line - 1], name)
                )
            ]
            if not defs[name]:
                del defs[name]

    def _load(self, rel: str) -> None:
        if rel in self._defs:
            return
        defs: dict[str, list[Symbol]] = defaultdict(list)
        imports: dict[str, list[ImportDetail]] = defaultdict(list)
        stars: list[ImportDetail] = []
        exports: dict[str, list[ImportDetail]] = defaultdict(list)
        keys: dict[str, Symbol] = {}
        pf = self.parsed.get(rel)
        if pf is not None:
            for s in pf.symbols:
                keys[symbol_key(s)] = s
                # A JS object literal's method is no name of the file.
                if s.qualname == s.name and not (
                    s.kind == "method" and pf.lang in ("javascript", "typescript", "tsx")
                ):
                    defs[s.name].append(s)
            python = pf.lang == "python"
            if pf.lang in ("javascript", "typescript", "tsx"):
                self._drop_pairs(rel, defs)
            for d in pf.import_details:
                if python:
                    if d.name == "*":
                        stars.append(d)
                    elif d.alias or d.name:
                        bound = d.alias or (d.name or "")
                        imports[bound.split(".", 1)[0]].append(d)
                elif d.raw.startswith(("import", "{")):  # `{ add } = require(...)` too
                    if d.alias or d.name:
                        imports[d.alias or (d.name or "")].append(d)
                elif m := _JS_EXPORT_RE.match(_js_uncomment(d.raw)):
                    if m["star"] and not m["ns"]:
                        exports["*"].append(d)
                    elif named := d.alias or d.name:
                        # Every named clause, `export { run }` included: a local
                        # export must beat a star re-export of the same name.
                        exports[named].append(d)
            for raw in () if python else pf.imports:
                if m := _JS_DEFAULT_RE.match(raw):
                    exports["default"].append(ImportDetail(raw, "", m["def"] or m["ref"]))
                elif m := _JS_DECL_EXPORT_RE.match(_js_uncomment(raw)):
                    # `export /* note */ function run`: comments are kept in the raw text.
                    exports[m["name"]].append(ImportDetail(raw, "", m["name"]))
        if pf is not None and pf.lang in ("javascript", "typescript", "tsx"):
            _load_commonjs(self.text(rel) or "", pf.symbols, defs, imports, exports)
        self._nested[rel] = _split_nested(pf, defs, imports) if pf is not None else {}
        self._defs[rel], self._imports[rel], self._stars[rel] = defs, imports, stars
        self._exports[rel] = exports
        self._by_key[rel] = keys

    def own_imports(self, rel: str, sym: Symbol, name: str) -> list[ImportDetail]:
        """The imports of `name` inside `sym` or a function around it, innermost only."""
        self._load(rel)
        around = [
            (span, d)
            for span, d in self._nested[rel].get(name, ())
            if span[0] <= sym.start_line <= span[1]
        ]
        if not around:
            return []
        inner = min((s for s, _ in around), key=lambda s: s[1] - s[0])
        return [d for span, d in around if span == inner]

    def _here(self, rel: str, name: str) -> Value | None:
        """What `name` is where the call being resolved is written."""
        if self._at is not None and self._at[0] == rel:
            if own := self.own_imports(rel, self._at[1], name):
                pf = self.parsed[rel]
                resolve = self._py_import if pf.lang == "python" else self._js_import
                found = {resolve(rel, d) for d in own}
                return found.pop() if len(found) == 1 else None
        return self.name(rel, name)

    def _symbol(self, sid: str) -> tuple[str, Symbol] | None:
        rel, _, key = sid[4:].partition("::")
        self._load(rel)
        sym = self._by_key[rel].get(key)
        return (rel, sym) if sym is not None else None

    def _class_of(self, rel: str, sym: Symbol) -> str | None:
        """The class whose method (or a function nested in one) `sym` is."""
        self._load(rel)
        keys = self._by_key[rel]
        cur: Symbol | None = sym
        for _ in range(MAX_DEPTH):
            if cur is None or cur.kind not in _FUNC_KINDS:
                break
            cur = keys.get(symbol_parent_key(cur) or "")
        if cur is None or cur.kind not in CLASS_KINDS:
            return None
        return f"sym:{rel}::{symbol_key(cur)}"

    # ---- modules ----
    def module_file(self, rel: str, dotted: str) -> str | None:
        """The file a Python module path names, when the import rules prove it.

        Stricter than `resolve_import`: a relative path is exact, and an
        absolute one must sit under a directory that is an import root of `rel`
        (an ancestor that is not itself a package, or its `src/`).
        """
        src_dir = rel.rpartition("/")[0]
        key = (src_dir, dotted)
        if key not in self._modules:
            self._modules[key] = self._find_module(src_dir, dotted)
        return self._modules[key]

    def _find_module(self, src_dir: str, dotted: str) -> str | None:
        rest = dotted.lstrip(".")
        dots = len(dotted) - len(rest)
        base = rest.replace(".", "/")
        roots: list[str] = []
        if dots:
            parts = src_dir.split("/") if src_dir else []
            if dots - 1 > len(parts):
                return None
            roots.append("/".join(parts[: len(parts) - (dots - 1)]))
        else:
            roots = _python_roots(src_dir, self.files)
        hits: list[str] = []
        for root in roots:
            stem = "/".join(p for p in (root, base) if p)
            cands = (f"{stem}/__init__.py", f"{stem}.py") if base else (f"{stem}/__init__.py",)
            for cand in cands:
                norm = cand.lstrip("/")
                if norm in self.files:
                    hits.append(norm)
                    break
        return hits[0] if len(hits) == 1 else None

    def _is_outside(self, module: str) -> bool:
        """No file or directory of this repository could be this module."""
        top = module.split(".", 1)[0]
        if top not in self._outside:
            self._outside[top] = bool(top) and top not in self._tops
        return self._outside[top]

    # ---- names ----
    def name(
        self, rel: str, name: str, exported: bool = False, *, builtins: bool = True
    ) -> Value | None:
        """What `name` denotes in `rel`'s own namespace: a definition or an import.

        With `exported`, what importing `name` from `rel` gives: JS/TS
        re-exports bind nothing in the file itself.
        """
        pf = self.parsed.get(rel)
        exported = exported and pf is not None and pf.lang != "python"
        key = (rel, name, exported)
        if key in self._names:
            val = self._names[key]
        elif key in self._active_names:
            self._cycle_min[-1] = min(self._cycle_min[-1], self._active_names[key])
            return None
        else:
            if self._depth >= MAX_CHAIN:
                raise _ResolutionBudgetExceeded
            idx = len(self._active_names)
            self._active_names[key] = idx
            self._cycle_min.append(idx)
            self._depth += 1
            try:
                val = (self._find_export if exported else self._find_name)(rel, name)
            except _ResolutionBudgetExceeded:
                if self._depth != 1:
                    raise
                return None
            finally:
                self._depth -= 1
                dep_idx = self._cycle_min.pop()
                del self._active_names[key]
            if self._cycle_min and (val is None or dep_idx < idx):
                self._cycle_min[-1] = min(self._cycle_min[-1], dep_idx)
            if val is not None or dep_idx >= idx:
                self._names[key] = val
        if val is None and builtins and not exported and pf is not None and pf.lang == "python":
            self._load(rel)
            if name in _BUILTIN_TYPES and not self._stars[rel]:
                return Value("ext", name, False)
        return val

    def star_targets(self, rel: str, name: str) -> list[str]:
        """Definitions `rel`'s own `import { name }` reaches through a barrel's `export *`."""
        pf = self.parsed.get(rel)
        if pf is None or pf.lang == "python":
            return []
        self._load(rel)
        out: list[str] = []
        for d in self._imports[rel].get(name, ()):
            barrel = self._js_file(rel, d.module)
            if barrel is None:
                continue
            self._load(barrel)
            if self._exports[barrel].get(d.name or name):
                continue  # an explicit export (even one we cannot follow) beats a star
            for star in self._exports[barrel].get("*", ()):
                f = self._js_file(barrel, star.module)
                v = self.name(f, d.name or name, True) if f else None
                if v is not None and v.kind in ("class", "func") and v.ref not in out:
                    out.append(v.ref)
        return out

    def _find_export(self, rel: str, name: str) -> Value | None:
        self._load(rel)
        exports = self._exports[rel]
        if found := {self._js_import(rel, d) for d in exports.get(name, ())}:
            return found.pop() if len(found) == 1 else None
        if name == "default":  # an anonymous one, perhaps; a star never carries it
            return self.name(rel, "=", True) if "=" in exports else None
        # Explicit exports (declarations included) were handled above; a star
        # re-export is consulted before a local binding, which at this point is
        # a private declaration or an import the file never exported by name.
        stars = [f for d in exports.get("*", ()) if (f := self._js_file(rel, d.module))]
        through = {v for f in stars if (v := self.name(f, name, True))}
        if len(through) == 1:
            return through.pop()
        if through:
            return None
        if name != "=" and "=" in exports:  # `module.exports = require('./m')`: its names
            whole = self.name(rel, "=", True)
            if whole is not None and whole.kind == "mod":
                return self.name(whole.ref, name, True)
        if self._defs[rel].get(name) or self._imports[rel].get(name):
            return self.name(rel, name)  # CommonJS and forms the regexes miss
        return None

    def _in_function(self, rel: str, d: ImportDetail) -> bool:
        """A Python import inside a function binds no module name: `def pager():
        from ._impl import pager` leaves the module's `pager` the function."""
        pf = self.parsed[rel]
        return pf.lang == "python" and any(
            s.kind in _FUNC_KINDS and s.start_line < (d.line or 0) <= s.end_line for s in pf.symbols
        )

    def _find_name(self, rel: str, name: str) -> Value | None:
        self._load(rel)
        defs = self._defs[rel].get(name, [])
        imports = self._imports[rel].get(name, [])
        if defs:
            if len(defs) > 1 or any(not self._in_function(rel, d) for d in imports):
                return None  # a fallback or a conditional definition: either one
            sid = f"sym:{rel}::{symbol_key(defs[0])}"
            if defs[0].kind in CLASS_KINDS:
                return Value("class", sid)
            return Value("func", sid) if defs[0].kind in _FUNC_KINDS else None
        pf = self.parsed.get(rel)
        if pf is None:
            return None
        resolve = self._py_import if pf.lang == "python" else self._js_import
        if imports:
            found = {resolve(rel, d) for d in imports}
            return found.pop() if len(found) == 1 else None
        stars = [resolve(rel, d) for d in self._stars[rel]]
        through = {
            v
            for s in stars
            if s is not None and s.kind == "mod"
            if (v := self.name(s.ref, name, builtins=False))
        }
        if len(through) == 1:
            return through.pop()
        return None

    def _py_import(self, rel: str, d: ImportDetail) -> Value | None:
        if d.raw.startswith("import"):
            module = d.module if d.alias else d.module.split(".", 1)[0]
            path = self.module_file(rel, module)
            if path is not None:
                return Value("mod", path)
            return Value("ext", module) if self._is_outside(module) else None
        path = self.module_file(rel, d.module)
        if d.name == "*":
            return Value("mod", path) if path is not None else None
        sub = f"{d.module}{d.name}" if d.module.endswith(".") else f"{d.module}.{d.name}"
        if (
            path is not None
            and (value := self.name(path, d.name or "", builtins=False)) is not None
        ):
            return value
        if (sub_path := self.module_file(rel, sub)) is not None:
            return Value("mod", sub_path)
        if path is None and not d.module.startswith(".") and self._is_outside(d.module):
            return Value("ext", sub)
        return None

    def _js_file(self, rel: str, module: str) -> str | None:
        # Only a relative specifier or a tsconfig `paths` alias names a file for
        # certain; any other bare one may be a package.
        if not module.startswith(".") and not js_alias_paths(module, self.ctx):
            return None
        return resolve_import(module, rel, self.parsed[rel].lang, self.files, self.ctx)

    def _js_import(self, rel: str, d: ImportDetail) -> Value | None:
        if not d.module:
            return self.name(rel, d.name or "")
        path = self._js_file(rel, d.module)
        if path is None:
            return None
        if d.name == "=":  # `require()`: what `module.exports` is, else its names
            self._load(path)
            whole = self.name(path, "=", True) if "=" in self._exports[path] else None
            return whole or Value("mod", path)
        if d.name is None or d.name == "*":
            return Value("mod", path)
        return self.name(path, d.name, True)

    # ---- what an import can reach ----
    def imported(self, rel: str, sym: Symbol | None, name: str) -> tuple[list[str], bool] | None:
        """For a `name` that `rel` binds by an import where `sym` is written: (the
        definitions that import can reach, whether an empty list is proof that no
        definition of the repository is meant). None when the question does not arise."""
        pf = self.parsed.get(rel)
        if pf is None or pf.lang not in BINDING_LANGS:
            return None
        self._load(rel)
        # A function's own import wins over the module's names, and over another function's.
        own = self.own_imports(rel, sym, name) if sym is not None else []
        imports = own
        if not imports:
            if self._defs[rel].get(name):
                return None
            imports = self._imports[rel].get(name, [])
        if not imports:
            return None
        if not any(self._import_file(rel, d) for d in imports):
            if pf.lang == "python":
                # `def f(): from ext import Base`: that package's, not the module's `Base`.
                gone = own and all(
                    not d.module.startswith(".") and self._is_outside(d.module) for d in own
                )
                return ([], True) if gone else None
            missing = [d for d in imports if d.module and not self._js_outside(rel, d.module)]
            if not missing:
                return [], True
            # `require('./missing')`, `require('../dist/x')`: perhaps built from the source.
            return ([], False) if any(d.module.startswith(".") for d in missing) else None
        found: list[str] = []
        closed = True
        seen: set[tuple[str, str]] = set()
        todo: list[tuple[str, str]] = []
        for d in imports:
            closed &= self._follow(rel, name, d, todo, found)
        while todo and len(seen) < 200:
            key = todo.pop()
            if key not in seen:
                seen.add(key)
                closed &= self._binding(*key, todo, found)
        return sorted(set(found)), closed and not todo

    def _js_outside(self, rel: str, module: str) -> bool:
        """A bare specifier that is a package's, not an alias or the repository's own."""
        if module.startswith((".", "#", "~", "@/", "/")) or js_alias_paths(module, self.ctx):
            return False
        if resolve_import(module, rel, self.parsed[rel].lang, self.files, self.ctx):
            return False
        return not any(module == n or module.startswith(f"{n}/") for n in self.own_packages)

    def _import_file(self, rel: str, d: ImportDetail) -> str | None:
        """The repository file an import statement of `rel` reads."""
        lang = self.parsed[rel].lang
        if not d.module:
            return None
        if lang != "python":
            return resolve_import(d.module, rel, lang, self.files, self.ctx)
        return self.module_file(rel, d.module)

    def _follow(
        self,
        rel: str,
        name: str,
        d: ImportDetail,
        todo: list[tuple[str, str]],
        found: list[str],
    ) -> bool:
        """Queue what one import of `name` in `rel` reads; False if that cannot be told."""
        python = self.parsed[rel].lang == "python"
        if not d.module:  # `export { a as b }`: a name of this file
            todo.append((rel, d.name or name))
            return True
        if python and d.raw.startswith("import"):
            return True  # a module is no function
        path = self._import_file(rel, d)
        if path is None:
            if python:
                return not d.module.startswith(".") and self._is_outside(d.module)
            return name in self.external_names.get(rel, ())
        if python:
            sub = f"{d.module}{d.name}" if d.module.endswith(".") else f"{d.module}.{d.name}"
            self._load(path)
            bound = self._defs[path].get(d.name or "") or self._imports[path].get(d.name or "")
            if bound or self.module_file(rel, sub) is None:
                todo.append((path, d.name or name))
            return True
        if d.name in (None, "*"):
            return True
        self._load(path)
        if d.name == "=" and "=" not in self._exports[path]:
            todo.append((path, "="))
            return _value_of(self.text(path) or "", _JS_WHOLE_VALUE, "=") is not None
        todo.append((path, d.name or name))
        return True

    def _binding(self, rel: str, name: str, todo: list[tuple[str, str]], found: list[str]) -> bool:
        """One step of `imported`: what `rel` binds to `name`. False if that cannot be told."""
        self._load(rel)
        pf = self.parsed.get(rel)
        if pf is None:
            return False
        python = pf.lang == "python"
        text = self.text(rel) or ""
        defs = self._defs[rel].get(name, [])
        found.extend(f"sym:{rel}::{symbol_key(s)}" for s in defs)
        bound, closed = bool(defs), True
        for d in self._imports[rel].get(name, []):
            bound = True
            closed &= self._follow(rel, name, d, todo, found)
        exports = [] if python else self._exports[rel].get(name, [])
        for d in exports:
            if d.module:
                bound = True
                closed &= self._follow(rel, name, d, todo, found)
            elif d.name and d.name != name:
                bound = True
                todo.append((rel, d.name))
        value = None
        if python:
            value = _value_of(text, _PY_VALUE, name)
        elif name == "default":
            value = _value_of(text, _JS_DEFAULT_VALUE, name)
        elif name == "=":
            value = _value_of(text, _JS_WHOLE_VALUE, name)
        else:
            value = _value_of(text, _JS_VALUE, name)
        if value is not None:
            bound = True
            # `f = wraps(other.f)` may hand out that very function.
            again = rf"(?<![\w$]){re.escape(name)}(?![\w$])|\brequire\(|\bimport\("
            code = _QUOTED_RE.sub("", value)
            closed &= re.search(again, code) is None
            if not python:
                head = _JS_CALL_HEAD_RE.match(code)
                known = head is None or head[1] == "Object" or self._of_repo(rel, head[1])
                package = not known and bool(head and self._imports[rel].get(head[1]))
                # `const { f } = api`, `ok ? f : g`: made of the repository's own things,
                # it may hand out any of them. A package's call (`axios.create({..})`) does not.
                if name not in ("default", "=") and not package:
                    words = set(re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", code)) - {name}
                    closed &= not any(self._of_repo(rel, w) for w in words)
                # `export default memo(B)` hands out `B`, whatever it is imported as. A call
                # of a name nothing binds says nothing.
                if known or package:
                    given = _JS_GIVEN_RE.findall(code.split(";", 1)[0])
                    held = [g for g in given if self._defs[rel].get(g) or self._imports[rel].get(g)]
                    if held and held[-1] != name:  # `memo(map)(B)`: the last one
                        todo.append((rel, held[-1]))
        if not defs and not exports:
            stars = self._stars[rel] if python else self._exports[rel].get("*", [])
            for d in stars:
                path = self._import_file(rel, d)
                if path is not None:
                    todo.append((path, name))
                elif not (python and self._is_outside(d.module)):
                    closed = False
            if stars and not bound:
                return closed  # the star targets answer
        if not bound:
            return False
        dynamic = _DYNAMIC_PY if python else _DYNAMIC_JS
        return closed and (bool(defs) or dynamic.search(text) is None)

    def _of_repo(self, rel: str, name: str) -> bool:
        """Whether the JS/TS module `rel` holds `name` as its own or another repository file's."""
        if rel not in self._module_values:
            self._module_values[rel] = set(_JS_MODULE_VALUE_RE.findall(self.text(rel) or ""))
        return (
            name in self._module_values[rel]
            or bool(self._defs[rel].get(name))
            or any(self._import_file(rel, d) for d in self._imports[rel].get(name, ()))
        )

    # ---- expressions ----
    def step(self, value: Value, attr: str) -> Value | None:
        """`value.attr`."""
        if value.kind == "mod":
            got = self.name(value.ref, attr, True, builtins=False)
            if got is None and value.ref.endswith("__init__.py"):
                path = self.module_file(value.ref, f".{attr}")
                got = Value("mod", path) if path is not None else None
            return got
        if value.kind in ("class", "inst"):
            return self._member(value, attr)
        if value.kind == "ext" and value.exact:
            return Value("ext", f"{value.ref}.{attr}", False)
        return None

    def _member(self, value: Value, attr: str) -> Value | None:
        """`attr` of a class or instance."""
        key = (value.ref, attr)
        if key not in self._members:
            if self._depth >= MAX_CHAIN:
                raise _ResolutionBudgetExceeded
            self._members[key] = None  # `self.x = self.x.next` resolves to nothing
            self._depth += 1
            try:
                self._members[key] = self._find_member(value, attr)
            except _ResolutionBudgetExceeded:
                del self._members[key]
                if self._depth != 1:
                    raise
                return None
            finally:
                self._depth -= 1
        return self._members[key]

    def _find_member(self, value: Value, attr: str) -> Value | None:
        for cid in self._chain(value.ref)[0]:
            found = self._methods(cid, attr)
            if found:
                fn = self._symbol(found[0])
                if len(found) != 1 or fn is None:
                    return None
                if fn[1].kind == "class":
                    return Value("class", found[0])
                if self._decorators(fn[1]) & _PROPERTY_DECORATORS:
                    return self._returned(*fn, cid)
                return Value("func", found[0])
            owner = self._symbol(cid)
            if owner is not None and attr in owner[1].attr_types:
                return self._hint(owner[0], cid, owner[1].attr_types[attr])
        return None

    @staticmethod
    def _decorators(sym: Symbol) -> set[str]:
        return {cd["name"] for cd in sym.call_details if cd.get("kind") == "decorator"}

    def _returned(self, rel: str, sym: Symbol, cls: str | None) -> Value | None:
        if sym.returns == "Self":
            return Value("inst", cls, False) if cls else None
        return self._instance(rel, sym.returns) if sym.returns else None

    def _called(self, value: Value) -> Value | None:
        """The value of calling `value`."""
        if value.kind == "class":
            return Value("inst", value.ref)
        if value.kind == "func":
            fn = self._symbol(value.ref)
            if fn is None or self._decorators(fn[1]) - _PLAIN_DECORATORS:
                return None
            return self._returned(*fn, self._class_of(*fn))
        if value.kind == "ext":
            last = value.ref.rsplit(".", 1)[-1]
            if last in _LOWER_CLASSES or (last[:1].isupper() and not last.isupper()):
                if value.ref.split(".", 1)[0] not in _TYPING_MODULES:
                    return Value("extinst", last)
        return None

    def _instance(self, rel: str, annotation: str) -> Value | None:
        """An instance of the class `annotation` names in `rel`."""
        value = self._path(rel, None, annotation)
        if value is None:
            return None
        if value.kind == "class":
            return Value("inst", value.ref, False)
        if value.kind == "ext":
            top, _, last = value.ref.rpartition(".")
            if top.split(".", 1)[0] in _TYPING_MODULES:
                last = _TYPING.get(last, "")
            return Value("extinst", last, False) if last else None
        return None

    def _path(self, rel: str, cls: str | None, dotted: str) -> Value | None:
        root, *rest = dotted.split(".")
        value: Value | None
        if root in SELF_NAMES:
            value = Value("class" if root == "cls" else "inst", cls, False) if cls else None
        else:
            value = self._here(rel, root)
        for attr in rest:
            if value is None:
                return None
            value = self.step(value, attr)
        return value

    def _hint(self, rel: str, cls: str | None, hint: str) -> Value | None:
        kind, _, text = hint.partition(":")
        if kind == "ann":
            return self._instance(rel, text)
        value = self._path(rel, cls, text) if text else None
        return self._called(value) if kind == "new" and value is not None else value

    # ---- classes ----
    def _kind(self, sid: str) -> str:
        return str(self.g.nodes.get(sid, {}).get("kind", ""))

    def _is_protocol(self, cid: str) -> bool:
        found = self._symbol(cid)
        return found is not None and "Protocol" in {_last(b) for b in found[1].bases}

    def _scope(self, cid: str) -> Mapping[str, list[str]]:
        node = self.g.nodes.get(cid, {})
        return self.members.get(f"sym:{node.get('path')}::{node.get('qualname')}", {})

    def _methods(self, cid: str, name: str) -> list[str]:
        return [m for m in self._scope(cid).get(name, ()) if self._is_callable(m)]

    def _has_attr_shadow(self, cid: str, name: str) -> bool:
        """Whether `cid` assigns `name` as an instance/class attribute."""
        found = self._symbol(cid)
        return found is not None and name in found[1].attr_types

    def _may_hold(self, cid: str, name: str) -> bool:
        """Whether an instance could answer to `name` some way other than a method."""
        return bool(self._methods(cid, "__getattr__")) or self._has_attr_shadow(cid, name)

    def _attr_shadow_target(self, cid: str, name: str) -> list[str]:
        found = self._symbol(cid)
        if found is None or name not in found[1].attr_types:
            return []
        hint = found[1].attr_types[name]
        val = self._hint(found[0], cid, hint) if hint else None
        if val is not None and val.kind in ("class", "func"):
            return [val.ref]
        return []

    def _found(self, cid: str, name: str, *, instance: bool = False) -> list[str]:
        """The methods a lookup of `name` on `cid` finds, its own or inherited."""
        for c in self._chain(cid)[0]:
            if instance and self._has_attr_shadow(c, name):
                return self._attr_shadow_target(c, name)
            if m := self._methods(c, name):
                return m
            if self._has_attr_shadow(c, name):
                return []
        return []

    def _is_callable(self, sid: str) -> bool:
        return self._kind(sid) in _FUNC_KINDS or self._kind(sid) == "class"

    def _chain(self, cid: str) -> tuple[list[str], bool]:
        """(`cid` and its in-repository ancestors nearest first, all of them known).

        An ancestor known to be outside the repository counts; one that could
        not be resolved does not.
        """
        if cid in self._chains:
            return self._chains[cid]
        # Iterative preflight: a hierarchy past 64 ancestors keeps its own methods
        # and leaves inherited calls to the tiers, before the recursion below.
        pending, ancestors = [cid], set()
        while pending:
            cur = pending.pop()
            if cur in ancestors:
                continue
            ancestors.add(cur)
            if len(ancestors) > 64:
                self._chains[cid] = ([cid], False)
                return self._chains[cid]
            owner = self._symbol(cur)
            if owner is not None:
                pending += [
                    m
                    for b in owner[1].bases
                    for m in self.match_bases(owner[0], b, owner[1].parent, cur)[0]
                ]
        self._chains[cid] = ([cid], False)  # what a cycle through `cid` sees
        found = self._symbol(cid)
        if found is None:
            return self._chains[cid]
        rel, sym = found
        complete, bases = True, []
        for base in sym.bases:
            matched = self.match_bases(rel, base, sym.parent, cid)[0]
            complete = complete and self._known_base(rel, base, matched)
            bases += [m for m in matched if m not in bases and m != cid]
        seqs = []
        for b in bases:
            order, ok = self._chain(b)
            complete = complete and ok
            seqs.append(list(order))
        # Python's own order (C3), so `C(A, B)` finds `A`'s ancestors before `B`.
        linear = _c3(cid, seqs, bases)
        if linear is None:  # a hierarchy Python itself would reject
            linear = list(dict.fromkeys([cid, *(c for s in seqs for c in s)]))
            complete = False
        order = linear
        if len(order) > 64:
            order, complete = order[:64], False
        self._chains[cid] = (order, complete)
        return order, complete

    def _known_base(self, rel: str, base: str, matched: list[str]) -> bool:
        """Whether a Python base is resolved here, or known to be outside."""
        pf = self.parsed.get(rel)
        if pf is None or pf.lang != "python":
            return False
        if _KEYWORD.match(base):  # `metaclass=Meta`, not a base
            return True
        if matched:  # else only a guess by name
            local = all(m.startswith(f"sym:{rel}::") for m in matched)
            return local or self.base(rel, base) is not None
        head = re.split(r"[\[(]", base, maxsplit=1)[0].strip()
        if "(" in base and _last(head) != "namedtuple":
            return False  # `with_metaclass(Meta, Base)`: a class built from who knows what
        root = head.split(".", 1)[0]
        if (value := self.name(rel, root)) is not None:
            return value.kind == "ext"
        self._load(rel)
        if self._defs[rel].get(root) or self._stars[rel]:
            return False
        if imports := self._imports[rel].get(root):  # `try: .. except ImportError: ..`
            found = [self._py_import(rel, d) for d in imports]
            return all(v is not None and v.kind == "ext" for v in found)
        return head in _SOME_BUILTINS or isinstance(getattr(builtins, head, None), type)

    def _subclasses(self, cid: str) -> list[str]:
        """Every in-repository class below `cid`."""
        if self._subs is None:
            subs: dict[str, list[str]] = defaultdict(list)
            self._subs = subs
            for rel, pf in self.parsed.items():
                for s in pf.symbols:
                    for base in s.bases:
                        sid = f"sym:{rel}::{symbol_key(s)}"
                        for parent in self.match_bases(rel, base, s.parent, sid)[0]:
                            subs[parent].append(sid)
                        self._sub_names.setdefault(_last(base), set()).add(sid)
        subclasses = self._subs
        out = [cid]
        seen = {cid}
        for cur in out:  # grows while iterating
            for sub in subclasses.get(cur, ()):
                if sub not in seen:
                    seen.add(sub)
                    out.append(sub)
        return out[1:]

    def _substitutes(self, cid: str) -> list[str]:
        """Classes whose instances may stand in for a declared `cid`.

        Its subclasses; for a `Protocol`, also every class with all its methods.
        """
        if cid not in self._subs_memo:
            out = self._subclasses(cid)
            if self._is_protocol(cid) and (
                wanted := {n for n, _ids in self._scope(cid).items() if self._methods(cid, n)}
            ):
                cands: list[str] = []
                seen_cands: set[str] = set()
                for scope, named in self.members.items():
                    if wanted.isdisjoint(named):
                        continue
                    for cand in (scope, *self._subclasses(scope)):
                        if cand not in seen_cands:
                            seen_cands.add(cand)
                            cands.append(cand)
                for scope in cands:
                    if scope == cid or scope in out:
                        continue
                    if self._kind(scope) == "class" and all(
                        self._found(scope, n, instance=True) for n in wanted
                    ):
                        out.append(scope)
            self._subs_memo[cid] = out
        return self._subs_memo[cid]

    def _subclass_defines(self, outside: str, name: str) -> bool:
        """Whether an in-repository subclass of an outside class defines `name`."""
        self._subclasses("")  # builds the tables
        for sid in self._sub_names.get(outside, ()):
            if any(self._methods(c, name) for c in (sid, *self._subclasses(sid))):
                return True
        return False

    def symbol_named(self, rel: str, dotted: str) -> str | None:
        """The class or function a dotted name denotes in `rel`, or None."""
        value = self._path(rel, None, dotted)
        return value.ref if value is not None and value.kind in ("class", "func") else None

    def base(self, rel: str, base: str) -> Value | None:
        """The class a base-class expression names, or the outside name it is."""
        pf = self.parsed.get(rel)
        text = re.split(r"[\[<(]", base, maxsplit=1)[0].strip()
        if pf is None or pf.lang not in BINDING_LANGS or not _DOTTED.match(text):
            return None
        root, *rest = text.split(".")
        value = self.name(rel, root)
        for attr in rest:
            # Never through a class: that would ask for *its* bases, and may not end.
            if value is None or value.kind not in ("mod", "ext"):
                return None
            value = self.step(value, attr)
        return value if value is not None and value.kind in ("class", "ext") else None

    # ---- verdicts ----
    def resolve(self, rel: str, sym: Symbol, cd: Mapping[str, Any]) -> Verdict | None:
        """Where one call goes, or None when the source does not say."""
        self._at = rel, sym
        try:
            return self._resolve(rel, sym, cd)
        finally:
            self._at = None

    def _resolve(self, rel: str, sym: Symbol, cd: Mapping[str, Any]) -> Verdict | None:
        if cd.get("local"):
            return None
        receiver = cd.get("receiver")
        if receiver == "none":
            return self._bare(rel, cd["name"])
        if receiver != "other":
            return None
        head = str(cd.get("receiver_head", "")).rstrip("!")
        if head.startswith("require(") and head.endswith(")"):
            return self._required_call(rel, cd)
        if head.startswith("(") and head.endswith(")"):
            head = head[1:-1].strip()
        cls = self._class_of(rel, sym)
        owner = self._symbol(cls) if cls else None
        if owner is not None and _last(head) in {_last(b) for b in owner[1].bases}:
            return None  # `Base.method(self)`: a super call spelled out
        hint = cd.get("receiver_type")
        dotted = _DOTTED.match(head) is not None
        value: Value | None
        if hint:
            value = self._hint(rel, cls, hint)
            for attr in head.split(".")[1:] if dotted else ():
                value = self.step(value, attr) if value is not None else None
        else:
            value = self._path(rel, cls, head) if dotted else None
        return self._method(value, cd["name"]) if value is not None else None

    def _required_call(self, rel: str, cd: Mapping[str, Any]) -> Verdict | None:
        """`require('./m').f()`. The head's string is emptied, so the line is read."""
        lines = (self.text(rel) or "").split("\n")
        line = int(cd.get("line") or 0)
        if not 0 < line <= len(lines):
            return None
        call = rf"{_REQUIRE}\s*\.\s*{re.escape(cd['name'])}\s*\("
        found = set(re.findall(call, lines[line - 1]))
        if len(found) != 1:
            return None
        value = self._js_import(rel, ImportDetail("", found.pop(), "="))
        return self._method(value, cd["name"]) if value is not None else None

    def _bare(self, rel: str, name: str) -> Verdict | None:
        if not self._imports_name(rel, name):
            return None
        value = self._here(rel, name)
        if value is None:
            return None
        if value.kind in ("class", "func"):
            aliased = any(d.alias for d in self._imports[rel].get(name, ()))
            return Verdict((value.ref,), "import_alias" if aliased else "imported_symbol")
        return Verdict((), KIND_OUTSIDE) if value.kind == "ext" else None

    def _imports_name(self, rel: str, name: str) -> bool:
        """`name` comes from an import; a same-file definition is the tiers' to find."""
        self._load(rel)
        if self._at is not None and self.own_imports(rel, self._at[1], name):
            return True
        if self._defs[rel].get(name):
            return False
        return bool(self._imports[rel].get(name) or self._stars[rel]) and (
            name not in _BUILTIN_TYPES
        )

    def _method(self, value: Value, name: str) -> Verdict | None:
        if value.kind == "mod":
            got = self.step(value, name)
            if got is None:
                return None
            if got.kind in ("class", "func"):
                return Verdict((got.ref,), KIND_MODULE)
            return Verdict((), KIND_OUTSIDE) if got.kind == "ext" else None
        if value.kind == "ext":
            return Verdict((), KIND_OUTSIDE)
        if value.kind == "extinst":
            if not value.exact and self._subclass_defines(value.ref, name):
                return None
            return Verdict((), KIND_OUTSIDE)
        if value.kind in ("class", "inst"):
            return self._class_method(value, name)
        return None

    def _class_method(self, value: Value, name: str) -> Verdict | None:
        if value.ref not in self.g.nodes:
            return None  # a class the node limit dropped: the tiers decide, no verdict
        is_inst = value.kind == "inst"
        chain, complete = self._chain(value.ref)
        found = self._found(value.ref, name, instance=is_inst)
        if (
            self.g.nodes[value.ref].get("lang") == "python"  # _known_base is Python-only
            and found
            and not complete
            and not (is_inst and self._has_attr_shadow(value.ref, name))
            and found != self._methods(value.ref, name)
        ):
            # Inherited through an order we cannot trust: not an exact answer.
            return None
        below: list[str] = []
        if not value.exact and (found or self.g.nodes[value.ref].get("kind") != "class"):
            # Declared, not constructed: a subclass's override may be what runs.
            below = [
                m
                for c in self._substitutes(value.ref)
                for m in self._found(c, name, instance=is_inst)
            ]
        targets = tuple(dict.fromkeys([*found, *below]))
        if targets:
            return Verdict(targets, KIND_PROTOCOL if self._is_protocol(value.ref) else KIND_TYPED)
        if not value.exact and any(
            self._found(c, name, instance=is_inst) for c in self._substitutes(value.ref)
        ):  # an isinstance-narrowed call, most likely
            return None
        python = self.g.nodes[value.ref].get("lang") == "python"
        if not python or not complete or any(self._may_hold(c, name) for c in chain):
            return None
        return Verdict((), KIND_OUTSIDE)


def _c3(head: str, seqs: list[list[str]], bases: list[str]) -> list[str] | None:
    """C3 linearization: `head` then the merge of its bases' orders and the base list."""
    todo = [list(s) for s in seqs if s] + ([list(bases)] if bases else [])
    out = [head]
    while todo:
        for seq in todo:
            cand = seq[0]
            if not any(cand in other[1:] for other in todo):
                break
        else:
            return None
        out.append(cand)
        todo = [s[1:] if s[0] == cand else s for s in todo]
        todo = [s for s in todo if s]
    return out


def _last(base: str) -> str:
    return re.split(r"[\[<(]", base, maxsplit=1)[0].rsplit(".", 1)[-1].strip()
