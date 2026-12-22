"""Tests a runner's configuration reaches with no edge in the graph.

pytest plugins (`pytest_plugins`, `-p`) and `--doctest-glob`, jest/vitest setup files,
jest module paths and vite aliases. Select where the config says which tests; else
return a reason, which marks the selection incomplete.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import posixpath
import re
import shlex
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .graphdiff import (
    _JS_SOURCE_EXTS,
    _repo_files,
    _source,
    _TestWalk,
    pytest_options,
)
from .imports import _js_stem_cands, _js_uncomment

_PYTEST_CONFIGS = frozenset(
    {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"}
    | {"pyproject.toml", "tox.ini", "setup.cfg"}
)
_SETUP_KEYS = ("setupFiles", "setupFilesAfterEnv", "globalSetup", "globalTeardown")
_PATH_KEYS = ("modulePaths", "moduleDirectories", "roots")
_STRING_RE = re.compile(r"""(['"`])((?:\\.|(?!\1)[^\\\n])*)\1""")
_NODE_BUILTINS = frozenset(
    "assert assert/strict async_hooks buffer child_process cluster console constants crypto "
    "dgram dns dns/promises events fs fs/promises http http2 https module net os path "
    "path/posix perf_hooks process querystring readline readline/promises repl stream "
    "stream/promises stream/web string_decoder timers timers/promises tls tty url util "
    "util/types v8 vm worker_threads zlib".split()
)


def config_reasons(index: Any, walk: _TestWalk, spans: Any, root: Any) -> list[str]:
    """Add the tests the runner configs name to `walk.tests`; return why that may not be all."""
    changed = {p.replace("\\", "/") for p in spans}
    if not changed:
        return []
    reached = changed | walk.tests
    reached |= {walk._path_of(n) for n in walk.visited | walk.impacted}
    files = _repo_files(root)
    reasons: list[str] = []
    if any(p.endswith(".py") for p in reached):
        reasons += _pytest_plugins(index, walk, changed, reached, files, root)
    _doctest_globs(walk, changed, reached, files, root)
    if any(p.endswith(_JS_SOURCE_EXTS) for p in reached):
        reasons += _js_configs(index, walk, changed, reached, files, root)
    return reasons


def _under(path: str, folder: str) -> bool:
    return not folder or path.startswith(f"{folder}/")


def _imports(index: Any) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for e in index.edges:
        src, dst = str(e.get("src", "")), str(e.get("dst", ""))
        if e.get("type") == "IMPORTS" and dst.startswith("file:"):
            out[src.removeprefix("file:")].add(dst.removeprefix("file:"))
    return out


def _loads_change(
    start: str, imports: dict[str, set[str]], changed: set[str], reached: set[str]
) -> bool:
    """Whether running `start` runs changed code: it was reached, or imports a changed file."""
    seen, queue = {start}, [start]
    while queue:
        for dst in imports.get(queue.pop(), ()):
            if dst not in seen:
                seen.add(dst)
                queue.append(dst)
    return start in reached or bool(seen & changed)


# --- pytest


def _addopts(root: Any, files: list[str]) -> Iterator[tuple[str, list[str]]]:
    """(folder, arguments) of every pytest config's `addopts`."""
    folders = {posixpath.dirname(f) for f in files if posixpath.basename(f) in _PYTEST_CONFIGS}
    for folder in sorted(folders):
        value = pytest_options(Path(root or ".") / folder).get("addopts", "")
        if isinstance(value, str):
            try:
                value = shlex.split(value)
            except ValueError:
                value = value.split()
        yield folder, [str(v) for v in value]


def _option_values(args: list[str], flag: str) -> Iterator[str]:
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            yield args[i + 1]
        elif arg.startswith(f"{flag}="):
            yield arg[len(flag) + 1 :]
        elif len(flag) == 2 and arg.startswith(flag) and len(arg) > 2:
            yield arg[2:]


def _declared_plugins(src: str) -> tuple[list[str], bool]:
    """The modules `pytest_plugins` names, and whether some value is not a literal."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return [], True
    names: list[str] = []
    unsure = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets: list[ast.expr] = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            continue
        if node.value is None or not any(
            isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in targets
        ):
            continue
        try:
            value = ast.literal_eval(node.value)
            names += [value] if isinstance(value, str) else [str(v) for v in value]
        except (ValueError, TypeError):
            unsure = True
    return names, unsure


def _module_files(name: str, files: list[str]) -> list[str]:
    tail = name.replace(".", "/")
    wanted = (f"{tail}.py", f"{tail}/__init__.py")
    return [f for f in files if f in wanted or f.endswith(tuple(f"/{w}" for w in wanted))]


def _pytest_plugins(
    index: Any,
    walk: _TestWalk,
    changed: set[str],
    reached: set[str],
    files: list[str],
    root: Any,
) -> list[str]:
    """Select every test in scope of a config or file loading a plugin that runs the change:
    its fixtures and hooks reach them by injection."""
    wanted: list[tuple[str, str]] = []  # (module, folder whose tests it serves)
    for folder, args in _addopts(root, files):
        wanted += [(n, folder) for n in _option_values(args, "-p") if not n.startswith("no:")]
    unsure: list[str] = []
    for f in files:
        base = posixpath.basename(f)
        if not f.endswith(".py") or not (base == "conftest.py" or walk._test_like(f)):
            continue
        src = _source(root, f) or ""
        if "pytest_plugins" not in src:
            continue
        names, dynamic = _declared_plugins(src)
        # A plugin is registered globally; only a conftest narrows what we take it to serve.
        folder = posixpath.dirname(f) if base == "conftest.py" else ""
        wanted += [(n, folder) for n in names]
        if dynamic:
            unsure.append(f)
    imports = _imports(index)
    scopes: set[str] = set()
    seen: set[tuple[str, str]] = set()
    while wanted:
        name, folder = wanted.pop()
        if (name, folder) in seen:
            continue
        seen.add((name, folder))
        for mod in _module_files(name, files):
            wanted += [(n, folder) for n in _declared_plugins(_source(root, mod) or "")[0]]
            package = mod.removesuffix("__init__.py") if mod.endswith("/__init__.py") else None
            if _loads_change(mod, imports, changed, reached) or (
                package and any(p.startswith(package) for p in reached)
            ):
                scopes.add(folder)
    if scopes:
        for n in index.nodes.values():
            path = str(n.get("path") or "").replace("\\", "/")
            if (
                n.get("type") == "file"
                and path.endswith(".py")
                and posixpath.basename(path) != "conftest.py"
                and any(_under(path, s) for s in scopes)
                and walk._test_like(path)
            ):
                walk.record_test_path(path)
    if not unsure:
        return []
    return [
        f"`pytest_plugins` in {', '.join(unsure[:5])} is not a literal, so the plugins it "
        "loads and the tests using their fixtures cannot be told"
    ]


_DOC_IMPORT_RE = re.compile(
    r"^[ \t]*>>> [ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+\(?([\w., \t]+)|import[ \t]+([\w.]+))",
    re.M,
)


def _doc_uses(text: str, modules: set[str]) -> bool:
    """Whether a doctest document imports one of `modules` (or a package above it). One
    with no import gets its names from elsewhere (`doctest_namespace`): take it."""
    names: set[str] = set()
    for m in _DOC_IMPORT_RE.finditer(text):
        base = m[1] or m[3]
        names.add(base)
        for item in (m[2] or "").split(","):
            if words := item.split():
                names.add(f"{base}.{words[0]}")
    if not names:
        return True
    return any(mod == n or mod.startswith(f"{n}.") for mod in modules for n in names)


def _doctest_globs(
    walk: _TestWalk, changed: set[str], reached: set[str], files: list[str], root: Any
) -> None:
    """Select the `--doctest-glob` documents that are changed or import reached modules."""
    globs: list[tuple[str, str]] = []
    for folder, args in _addopts(root, files):
        globs += [(folder, g.strip("'\"")) for g in _option_values(args, "--doctest-glob")]
    if not globs:
        return
    modules: set[str] = set()
    for p in reached:
        if p.endswith(".py"):
            parts = p[:-3].removesuffix("/__init__").split("/")
            modules |= {".".join(parts[i:]) for i in range(len(parts))}
    for f in files:
        if not any(
            _under(f, folder)
            and (fnmatch.fnmatch(posixpath.basename(f), g) or fnmatch.fnmatch(f, g))
            for folder, g in globs
        ):
            continue
        text = _source(root, f) or ""
        if ">>> " in text and (f in changed or (modules and _doc_uses(text, modules))):
            walk.tests.add(f)


# --- jest / vitest / vite


def _json_values(data: Any, key: str) -> Iterator[Any]:
    if isinstance(data, dict):
        for k, v in data.items():
            if k == key:
                yield v
            yield from _json_values(v, key)
    elif isinstance(data, list):
        for v in data:
            yield from _json_values(v, key)


class _JsConfig:
    def __init__(self, rel: str, root: Any) -> None:
        self.rel = rel
        self.folder = posixpath.dirname(rel)
        self.data: Any = None
        self.text = ""
        src = _source(root, rel) or ""
        if rel.endswith(".json"):
            try:
                self.data = json.loads(src)
            except ValueError:
                return
            if posixpath.basename(rel) == "package.json":
                self.data = self.data.get("jest") if isinstance(self.data, dict) else None
        else:
            self.text = _js_uncomment(src)
        roots, _ = self.values("rootDir")
        self.base = self.join(self.folder, roots[0]) if roots else self.folder

    @staticmethod
    def join(folder: str, entry: str) -> str:
        path = posixpath.normpath(posixpath.join(folder, entry))
        return "" if path == "." else path

    def values(self, key: str) -> tuple[list[str], bool]:
        """The strings `key` is set to, and whether part of its value is not a literal."""
        out: list[str] = []
        unsure = False
        if not self.text:
            for value in _json_values(self.data, key):
                out += [v for v in (value if isinstance(value, list) else [value]) if _is_str(v)]
            return out, unsure
        for m in re.finditer(rf"\b{key}\b['\"]?\s*:\s*(\[[^\]]*\]|[^,\n}}]+)", self.text):
            out += [s[1] for s in _STRING_RE.findall(m[1])]
            unsure |= re.sub(r"[\[\],\s]", "", _STRING_RE.sub("", m[1])) != ""
        unsure |= re.search(rf"[{{,]\s*{key}\s*(?=[,}}])", self.text) is not None  # shorthand
        return out, unsure


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _is_js_config(rel: str) -> bool:
    name = posixpath.basename(rel)
    stem = re.split(r"[.-]", name)[0]
    if "node_modules" in rel.split("/"):
        return False
    if name == "package.json" or (stem == "jest" and name.endswith(".json")):
        return True
    return stem in ("jest", "vitest", "vite") and (".config." in name or ".workspace." in name)


def _js_configs(
    index: Any,
    walk: _TestWalk,
    changed: set[str],
    reached: set[str],
    files: list[str],
    root: Any,
) -> list[str]:
    configs = [_JsConfig(f, root) for f in files if _is_js_config(f)]
    configs = [c for c in configs if c.data is not None or c.text]
    reasons = _setup_files(index, walk, configs, changed, reached, set(files))
    return reasons + _bare_imports(index, walk, configs, reached, files, root)


def _setup_files(
    index: Any,
    walk: _TestWalk,
    configs: list[_JsConfig],
    changed: set[str],
    reached: set[str],
    files: set[str],
) -> list[str]:
    """A setup file runs before every test of its project and is itself no test."""
    imports = _imports(index)
    setups: set[str] = set()
    projects: set[str] = set()
    unsure: list[str] = []
    for c in configs:
        for key in _SETUP_KEYS:
            entries, dynamic = c.values(key)
            if dynamic:
                unsure.append(c.rel)
            for entry in entries:
                local = entry.startswith((".", "<rootDir>"))
                target = c.join(c.base, entry.replace("<rootDir>", "."))
                found = next((s for s in _js_stem_cands(target, "") if s in files), None)
                if found is None:
                    if local:
                        unsure.append(c.rel)
                    continue  # a package: `jest-extended/all`
                setups.add(found)
                if _loads_change(found, imports, changed, reached):
                    projects.add(c.base)
    selected = False
    for n in index.nodes.values():
        path = str(n.get("path") or "").replace("\\", "/")
        if (
            n.get("type") == "file"
            and path.endswith(_JS_SOURCE_EXTS)
            and path not in setups
            and any(_under(path, p) for p in projects)
            and walk._test_like(path)
        ):
            walk.record_test_path(path)
            selected = True
    walk.tests.difference_update(setups)
    reasons = []
    if projects and not selected:
        reasons.append(
            "a changed test setup file applies to every test of its project, and none "
            "of them could be told"
        )
    if unsure:
        reasons.append(
            f"setup files named by {', '.join(sorted(set(unsure))[:5])} could not all be "
            "read, so the tests they apply to are unknown"
        )
    return reasons


def _declared_packages(files: list[str], root: Any) -> set[str]:
    out: set[str] = set()
    for f in files:
        if posixpath.basename(f) != "package.json" or "node_modules" in f.split("/"):
            continue
        try:
            data = json.loads(_source(root, f) or "{}")
        except ValueError:
            continue
        for key, value in data.items() if isinstance(data, dict) else ():
            if key.lower().endswith("dependencies") and isinstance(value, dict):
                out |= set(value)
    return out


def _aliased(name: str, aliases: str) -> bool:
    """Whether the alias text has `name` as a key or `find`: it overrides the package."""
    n = re.escape(name)
    return re.search(rf"(?<![\w@/.-]){n}['\"]?\s*:|find\s*:\s*['\"]{n}['\"]", aliases) is not None


def _bare_imports(
    index: Any,
    walk: _TestWalk,
    configs: list[_JsConfig],
    reached: set[str],
    files: list[str],
    root: Any,
) -> list[str]:
    """Under a jest module path or a vite alias, a bare import the index left unresolved
    may name a repo file: select the tests whose specifier matches a reached one, and
    say the selection is a guess."""
    scopes: dict[str, str] = {}  # folder -> the alias text that applies there
    for c in configs:
        stem = re.split(r"[.-]", posixpath.basename(c.rel))[0]
        alias = ""
        if stem in ("vite", "vitest") and (m := re.search(r"\balias\b", c.text)):
            alias = c.text[m.start() :]
        if alias or any(any(c.values(k)) for k in _PATH_KEYS):
            scopes[c.base] = scopes.get(c.base, "") + alias
    if not scopes:
        return []
    packages = _declared_packages(files, root)
    stems = {
        p.rsplit(".", 1)[0].removesuffix("/index") for p in reached if p.endswith(_JS_SOURCE_EXTS)
    }
    unresolved: set[str] = set()
    for e in index.edges:
        target = str(e.get("target") or "")
        src = str(e.get("src", "")).removeprefix("file:")
        if e.get("type") != "IMPORTS" or e.get("internal") is not False:
            continue
        if not src.endswith(_JS_SOURCE_EXTS) or target.startswith(".") or ":" in target:
            continue
        applying = [text for folder, text in scopes.items() if _under(src, folder)]
        parts = target.split("/")
        package = "/".join(parts[:2] if target.startswith("@") else parts[:1])
        if not applying or target in _NODE_BUILTINS:
            continue
        if package in packages and not _aliased(package, "".join(applying)):
            continue
        unresolved.add(target)
        tail = target.rsplit(".", 1)[0] if target.endswith(_JS_SOURCE_EXTS) else target
        if walk._test_like(src) and any(s == tail or s.endswith(f"/{tail}") for s in stems):
            walk.record_test_path(src)
    if not unresolved:
        return []
    return [
        f"a jest module path or vite alias is configured and {len(unresolved)} import(s) stay "
        f"unresolved ({', '.join(sorted(unresolved)[:5])}), so tests reaching the change "
        "through them may be missing"
    ]
