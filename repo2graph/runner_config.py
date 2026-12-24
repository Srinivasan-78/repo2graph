"""Tests a runner's configuration reaches with no edge in the graph.

pytest plugins (`pytest_plugins`, `-p`) and `--doctest-glob`, jest/vitest setup files,
jest module paths and vite aliases, files any runner config references (bootstrap, global
setup, require hooks, Django settings), custom test patterns and `load_tests`. Select where the config says which tests; else
return a reason, which marks the selection incomplete.
"""

from __future__ import annotations

import ast
import configparser
import fnmatch
import posixpath
import re
import shlex
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import safeio
from .graphdiff import (
    _JS_SOURCE_EXTS,
    _JUNIT_RE,
    _JVM_TEST_CLASS_RE,
    _JVM_TEST_SET_RE,
    _TEST_SUPPORT_RE,
    _addopts_args,
    _looks_like_code,
    _repo_files,
    _source,
    _starts_program,
    _TestWalk,
    pytest_options,
)
from .imports import _js_stem_cands, _js_uncomment
from .runner_options import (
    OPTIONS,
    RUNNER_EXTS,
    glob_hit,
    glob_matchers,
    read_args,
    safe_regex,
)

_PYTEST_CONFIGS = frozenset(
    {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"}
    | {"pyproject.toml", "tox.ini", "setup.cfg"}
)
_SETUP_KEYS = ("setupFiles", "setupFilesAfterEnv", "globalSetup", "globalTeardown")
_PATH_KEYS = ("modulePaths", "moduleDirectories", "roots")
#: Keys naming folders to search or write: a folder there is not a module to load.
_DIR_KEYS = frozenset(
    "roots modulePaths moduleDirectories rootDir testDir root dir srcDir basePath base outDir "
    "publicDir cacheDir cacheDirectory coverageDirectory outputDir".split()
)
# Not after a `\`: in `"\"\"\"..` with no closer, each quote rescanned the rest.
_STRING_RE = re.compile(r"""(?<!\\)(['"`])((?:\\.|(?!\1)[^\\\n])*)\1""")
_STR = r"""(?:'[^'\n]*'|"[^"\n]*")"""
_QUOTED = r"""(?:'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`[^`\\\n]*`)"""
#: Ways a config spells a path beside itself.
_PATH_CALL_RE = re.compile(
    r"(?<![\w.])(?:path\.)?(?:resolve|join)\(\s*(?:__dirname|import\.meta\.dirname)\s*"
    rf"((?:,\s*{_STR}\s*)+),?\s*\)"
)
_PATH_URL_RE = re.compile(
    r"(?P<wrap>\bfileURLToPath\(\s*)?\bnew\s+URL\(\s*"
    rf"(?P<path>{_STR})\s*,\s*import\.meta\.url\s*\)"
    r"(?(wrap)\s*\)|(?:\.pathname\b)?)"
)
_REQUIRE_RESOLVE_RE = re.compile(rf"require\.resolve\(\s*({_STR})\s*\)")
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
    limits = _setup_limits(files, root)
    reasons += _referenced_files(index, walk, changed, reached, files, root, limits)
    reasons += _load_tests(index, changed, reached, files, root)
    reasons += _karma_globals(index, walk, changed, files, root)
    if any(p.endswith(_JS_SOURCE_EXTS) for p in reached):
        reasons += _js_configs(index, walk, changed, reached, files, root, limits)
    return reasons


#: Strings side by side, as `path.join(dir, 'fixtures', 'pm')` or pathlib take them.
_PATH_RUN_RE = re.compile(rf"{_QUOTED}(?:\s*[,/+]\s*{_QUOTED})*")
#: A folder only running knows, at the start of a path: `${dir}/x`, `{HERE}/x`, `$dir/x`.
_VAR_DIR_RE = re.compile(r"^(?:\$?\{[^{}]*\}|\$\w+)/")


def spawn_links(index: Any, walk: _TestWalk, root: Any) -> None:
    """A test that starts `fixtures/pm` rests on it and on what it imports, with no import
    edge to say so: add one for each script a process-starting test names by path."""
    files = {str(n.get("path") or "").replace("\\", "/") for n in index.nodes.values()}
    imports: dict[str, set[str]] = defaultdict(set)
    for e in index.edges:
        src, dst = str(e.get("src")), str(e.get("dst"))
        if e.get("type") == "IMPORTS" and src[:5] == dst[:5] == "file:":
            imports[src[5:]].add(dst[5:])
    test_side = {
        f
        for f in files
        if _looks_like_code(f) and (walk._test_like(f) or _TEST_SUPPORT_RE.search(f))
    }
    starting = {f for f in test_side if _starts_program(root, f)}
    walk.starts_unknown |= starting
    for test in sorted(test_side):
        if not (
            walk._test_like(test) and (test in starting or imports.get(test, set()) & starting)
        ):
            continue
        folders = [posixpath.dirname(test)]  # where the script may be named from
        while folders[-1]:
            folders.append(posixpath.dirname(folders[-1]))
        targets: set[str] = set()
        for run in _PATH_RUN_RE.findall(_source(root, test) or ""):
            parts = [s[1] for s in _STRING_RE.findall(run)]
            for named in dict.fromkeys(("/".join(parts), *parts)):
                named = _VAR_DIR_RE.sub("", named)
                script = next((p for f in folders if (p := _JsConfig.join(f, named)) in files), "")
                if not script or script == test or script in targets:
                    continue
                source = _source(root, script) or ""
                bare = not posixpath.splitext(script)[1]
                if not (_looks_like_code(script) or (bare and source.startswith("#!"))):
                    continue
                targets |= {script} | imports.get(script, set())
                if bare:  # not parsed, so the graph holds none of its imports
                    here = [posixpath.dirname(script)]
                    found = (
                        _resolve(v, here, files, True) for v in _LOCAL_IMPORT_RE.findall(source)
                    )
                    targets |= {f for f in found if f}
        if targets:
            walk.starts_unknown.discard(test)
        for dst in sorted(targets - {test}):
            edge = {"type": "IMPORTS", "src": f"file:{test}", "dst": f"file:{dst}"}
            walk.reverse_edges[edge["dst"]].append(edge)


def _plain_paths(text: str) -> str:
    """`path.resolve(__dirname, "x")`, `new URL("x", import.meta.url)` and the like as the
    literal they name."""

    def joined(m: re.Match[str]) -> str:
        return f"'./{posixpath.join(*(s[1:-1] for s in re.findall(_STR, m[1])))}'"

    text = _PATH_CALL_RE.sub(joined, text)
    text = _PATH_URL_RE.sub(lambda m: f"'./{m['path'][1:-1].removeprefix('./')}'", text)
    return _REQUIRE_RESOLVE_RE.sub(r"\1", text)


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
        yield folder, _addopts_args(value)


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
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_plugin":
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                names.append(arg.value)
            else:
                unsure = True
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
    for folder, runner, args, words in _commands(root, files):
        if runner == "pytest":
            wanted += [(n, folder) for n in _option_values(args, "-p") if not n.startswith("no:")]
        for word in words:
            if word.startswith("PYTEST_PLUGINS="):
                wanted += [(n, folder) for n in word.partition("=")[2].split(",") if n]
    unsure: list[str] = []
    for f in files:
        base = posixpath.basename(f)
        if not f.endswith(".py") or not (base == "conftest.py" or walk._test_like(f)):
            continue
        src = _source(root, f) or ""
        if "pytest_plugins" not in src and "import_plugin" not in src:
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
            walk.config_loaded[mod] = None
            src = _source(root, mod) or ""
            if "pytest_plugins" in src:
                names, dynamic = _declared_plugins(src)
                wanted += [(n, folder) for n in names]
                if dynamic:
                    unsure.append(mod)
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
    unsure = sorted(set(unsure))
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
        if ">>> " in text:
            walk.docs.add(f)
        if ">>> " in text and (f in changed or (modules and _doc_uses(text, modules))):
            walk.tests.add(f)


# --- jest / vitest / vite


def _json_values(data: Any, key: str) -> Iterator[Any]:
    stack: list[tuple[Any, Any]] = [(None, data)]  # no recursion: the file sets the depth
    while stack:
        k, node = stack.pop()
        if k == key:
            yield node
        if isinstance(node, dict):
            stack.extend(reversed(node.items()))
        elif isinstance(node, list):
            stack.extend((None, v) for v in reversed(node))


@lru_cache(maxsize=1024)
def _config_text(src: str) -> str:
    return _plain_paths(_js_uncomment(src))


class _JsConfig:
    def __init__(self, rel: str, root: Any) -> None:
        self.rel = rel
        self.folder = posixpath.dirname(rel)
        self.data: Any = None
        self.text = ""
        self.base, self.bases = self.folder, [self.folder]  # kept when unreadable
        src = _source(root, rel) or ""
        if rel.endswith(".json"):
            try:
                # Mocha reads its JSON config as JSONC.
                if posixpath.basename(rel).startswith(".mocharc"):
                    src = _js_uncomment(src)
                self.data = safeio.loads(src)
            except (ValueError, RecursionError):
                return
            if posixpath.basename(rel) == "package.json":
                self.data = self.data.get("jest") if isinstance(self.data, dict) else None
        else:
            self.text = _config_text(src)
        roots, _ = self.values("rootDir")
        if posixpath.basename(rel).startswith(("vite.", "vitest.")):
            roots = roots or self.values("root")[0]
        # One context per `rootDir`: each project of `projects` has its own.
        self.bases = list(dict.fromkeys(self.join(self.folder, r) for r in roots))
        if not self.bases or len(self.bases) > 1 or self.has("projects"):
            self.bases = list(dict.fromkeys([*self.bases, self.folder]))
        self.base = self.bases[0] if len(self.bases) == 1 else self.folder

    def has(self, key: str) -> bool:
        if self.text:
            return re.search(rf"\b{key}\b", self.text) is not None
        return next(_json_values(self.data, key), None) is not None

    def unread_projects(self) -> bool:
        """Whether `projects` is built by code, so some project's settings are unseen."""
        m = re.search(r"\bprojects\b['\"]?\s*(?::\s*(?![\[\s])|(?=[,}]))", self.text)
        if m:
            return True
        return re.search(r"\bprojects\b['\"]?\s*:\s*\[[^\]]*\.\.\.", self.text) is not None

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
    runners = ("jest", "vitest", "vite", "playwright")
    return stem in runners and (".config." in name or ".workspace." in name)


def _js_configs(
    index: Any,
    walk: _TestWalk,
    changed: set[str],
    reached: set[str],
    files: list[str],
    root: Any,
    limits: dict[str, dict[str, set[str]]],
) -> list[str]:
    named = dict.fromkeys(f for f in files if _is_js_config(f))
    named.update(dict.fromkeys(_followed_configs(files, root)))
    configs = [_JsConfig(f, root) for f in named]
    configs = [c for c in configs if c.data is not None or c.text]
    reasons = _setup_files(index, walk, configs, changed, reached, set(files), limits)
    return reasons + _bare_imports(index, walk, configs, reached, files, root)


#: Beside a `setupFiles` and its `include`, what can widen or move what `include` names.
_WIDENS_INCLUDE_RE = re.compile(r"(?<![\w$.])(?:projects|dir|root|includeSource)\b|\.\.\.")
_CONFIG_STRING_RE = re.compile(rf"{_QUOTED}")


def _closing(masked: str, at: int) -> int:
    """The offset of the bracket closing the one at `at`, else the end of `masked`."""
    depth = 0
    for i in range(at, len(masked)):
        depth += (masked[i] in "([{") - (masked[i] in ")]}")
        if not depth:
            return i
    return len(masked)


def _include_beside(text: str, masked: str, at: int) -> tuple[list[str], int] | None:
    """The literal `include` of the object holding offset `at`, and where that object starts."""
    depth, start = 0, -1
    for i in range(at, -1, -1):
        depth += (masked[i] == "}") - (masked[i] == "{")
        if depth < 0:
            start = i
            break
    if start < 0:
        return None
    end = _closing(masked, start)
    own, level = [], 0  # the object without what its values hold
    for i in range(start + 1, end):
        level -= masked[i] in ")]}"
        own.append(text[i] if not level else " ")
        level += masked[i] in "([{"
    keys = "".join(own)
    m = re.search(r"(?<![\w$.])include\b['\"]?\s*:\s*", keys)
    if m is None or _WIDENS_INCLUDE_RE.search(keys):
        return None
    begin = start + 1 + m.end()
    if masked[begin : begin + 1] != "[":
        return None
    value = text[begin : _closing(masked, begin) + 1]
    if re.sub(r"[\[\],\s]", "", _STRING_RE.sub("", value)):
        return None
    return [s[1] for s in _STRING_RE.findall(value)], start


def _setup_limits(files: list[str], root: Any) -> dict[str, dict[str, set[str]]]:
    """Per vitest config, the only tests each of its set-up files runs for: those the literal
    `include` beside the key names. A file not listed may run for every test."""
    listed = set(files)
    sources = [f for f in files if f.endswith(_JS_SOURCE_EXTS)]
    configs = {
        f: _JsConfig(f, root)
        for f in files
        if _is_js_config(f) and posixpath.basename(f).startswith(("vite.", "vitest."))
    }
    others = "\n".join(_source(root, f) or "" for f in files if _is_js_config(f))
    limits: dict[str, dict[str, set[str]]] = {}
    for rel, c in configs.items():
        masked = _CONFIG_STRING_RE.sub(lambda m: m[0][0] + "_" * (len(m[0]) - 2) + m[0][0], c.text)
        # A config that another one imports or extends passes its own keys on.
        stem = re.escape(posixpath.splitext(posixpath.basename(rel))[0])
        shared = re.search(
            r"""(?:\bfrom\s+|\brequire\(\s*|\bextends['"]?\s*:\s*)['"][^'"\n]*"""
            rf"""{stem}(?:\.\w+)?['"]""",
            others,
        )
        inside = [
            (m.end() - 1, _closing(masked, m.end() - 1))
            for m in re.finditer(r"\bprojects\b['\"]?\s*:\s*\[", masked)
        ]
        own: dict[str, set[str]] = defaultdict(set)
        here = [posixpath.dirname(rel)]  # what the config imports runs for every test
        unlimited = {_resolve(v, here, listed, True) for v in _LOCAL_IMPORT_RE.findall(c.text)}
        for m in re.finditer(rf"\b(?:{'|'.join(_SETUP_KEYS)})\b['\"]?\s*:\s*", c.text):
            if masked[m.end() : m.end() + 1] == "[":
                value = c.text[m.end() : _closing(masked, m.end()) + 1]
            else:
                value = c.text[m.end() :].partition("\n")[0]
            found = {
                s
                for _, entry in _STRING_RE.findall(value)
                for base in (*c.bases, c.folder)
                for s in _js_stem_cands(c.join(base, entry.replace("<rootDir>", ".")), "")
                if s in listed
            }
            beside = _include_beside(c.text, masked, m.start())
            if beside and shared and not any(a < beside[1] < b for a, b in inside):
                beside = None
            # Relative to the folder vitest runs from: the config's, or the root.
            globbed = [
                _apply_glob(folder, glob.removeprefix("./"), sources)
                for glob in (beside[0] if beside else ())
                for folder in {c.folder, ""}
            ]
            if beside is None or None in globbed:
                unlimited |= found
                continue
            for f in found:
                own[f].update(*(g for g in globbed if g))
        limits[rel] = {f: tests for f, tests in own.items() if f not in unlimited}
    return limits


def _setup_files(
    index: Any,
    walk: _TestWalk,
    configs: list[_JsConfig],
    changed: set[str],
    reached: set[str],
    files: set[str],
    limits: dict[str, dict[str, set[str]]],
) -> list[str]:
    """A setup file runs before every test of its project and is itself no test."""
    imports = _imports(index)
    setups: set[str] = set()
    projects: set[str] = set()
    scopes: list[tuple[str, set[str] | None]] = []  # (folder, the only tests in it)
    unsure: list[str] = []
    for c in configs:
        if c.unread_projects():
            unsure.append(c.rel)
        for key in _SETUP_KEYS:
            entries, dynamic = c.values(key)
            if dynamic:
                unsure.append(c.rel)
            for entry in entries:
                local = entry.startswith((".", "<rootDir>"))
                beside = c.join(c.folder, entry.replace("<rootDir>", "."))  # `__dirname`
                matched = False
                for base in c.bases:
                    target = c.join(base, entry.replace("<rootDir>", "."))
                    cands = _js_stem_cands(target, "") + _js_stem_cands(beside, "")
                    found = next((s for s in cands if s in files), None)
                    if found is None:
                        continue
                    matched = True
                    setups.add(found)
                    only = limits.get(c.rel, {}).get(found)
                    walk.loaded_by_config(found, only)
                    if _loads_change(found, imports, changed, reached):
                        projects.add(base)
                        scopes.append((base, only))
                if not matched and local:  # else a package: `jest-extended/all`
                    unsure.append(c.rel)
    selected = False
    for n in index.nodes.values():
        path = str(n.get("path") or "").replace("\\", "/")
        if (
            n.get("type") == "file"
            and path.endswith(_JS_SOURCE_EXTS)
            and path not in setups
            and any(_under(path, p) and (only is None or path in only) for p, only in scopes)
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
            data = safeio.loads(_source(root, f) or "{}")
        except (ValueError, RecursionError):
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


# --- files a runner's configuration references

_RUNNER_CONFIG_RE = re.compile(
    r"(?:jest|vitest|vite|playwright|cypress|ava)\.(?:config|workspace)\.[\w.]+"
    r"|\.mocharc(?:\.\w+)?|karma\.conf\.\w+|cypress\.json"
)
#: Keys naming the tests themselves or the code built, not what every test loads.
_NOT_LOADED_KEYS = frozenset(
    "spec testMatch testRegex include exclude coverage collectCoverageFrom alias build "
    "entry input".split()
)


def _keys_re(keys: frozenset[str]) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(sorted(keys))})\b['\"]?\s*:\s*")


_NOT_LOADED_RE = _keys_re(_NOT_LOADED_KEYS)
_NOT_MODULE_RE = _keys_re(_NOT_LOADED_KEYS | _DIR_KEYS)
_DJANGO_RE = re.compile(
    r"""(?:DJANGO_SETTINGS_MODULE['"]?\s*[\]),=:]+|--ds[= ])\s*(?:=\s*)?['"]?([A-Za-z_][\w.]*)"""
)
_PHP_BOOTSTRAP_RE = re.compile(
    r"""\b(?:bootstrap|file)\s*=\s*["']([^"'<>]+)["']"""
    r"""|name\s*=\s*["']auto_prepend_file["']\s+value\s*=\s*["']([^"'<>]+)["']"""
)
_PHP_EXTENSION_RE = re.compile(r"""<bootstrap\s+class\s*=\s*["']([\w\\]+)["']""")
_PHPUNIT_CONFIGS = ("phpunit.xml", "phpunit.xml.dist", "phpunit.dist.xml")
_SKIP_DIRS = _NOT_LOADED_KEYS | _DIR_KEYS


def _drop_values(text: str, keys: re.Pattern[str] = _NOT_LOADED_RE) -> str:
    """`text` without the values of `keys`, whole bracketed blocks included."""
    out, last = [], 0
    for m in keys.finditer(text):
        if m.start() < last:
            continue
        i, depth = m.end(), 0
        while i < len(text):
            c = text[i]
            if c in "[{(":
                depth += 1
            elif c in "]})":
                if not depth:
                    break
                depth -= 1
            elif c in ",\n" and not depth and i > m.end():
                break
            i += 1
        out.append(text[last : m.end()])
        last = i
    return "".join(out) + text[last:]


def _strings(data: Any, skip: frozenset[str] = _NOT_LOADED_KEYS) -> Iterator[str]:
    stack = [data]  # no recursion: the file sets the depth
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            yield node
        elif isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            stack.extend(reversed([v for k, v in node.items() if k not in skip]))


def _load_json(root: Any, rel: str) -> dict[str, Any]:
    try:
        data = safeio.loads(_source(root, rel) or "{}")
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _is_yaml(rel: str) -> bool:
    return rel.endswith((".yml", ".yaml")) or posixpath.basename(rel) == ".mocharc"


_YAML_SPEC_RE = re.compile(r"(?m)^spec\s*:(.*(?:\n[ \t]*-.*)*)")


def _yaml_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[^\s'\",\[\]{}:]+", text) if w != "-"]


_RUNNERS = {"mocha": "mocha", "_mocha": "mocha", "ts-mocha": "mocha", "electron-mocha": "mocha"}
_RUNNERS |= {r: r for r in ("jest", "vitest", "playwright", "cypress", "karma", "ava")}
_RUNNERS |= {"pytest": "pytest", "py.test": "pytest", "phpunit": "phpunit", "rspec": "rspec"}
#: The subcommands that run tests; `playwright install` and the like do not.
_SUBCOMMANDS = {
    "playwright": ("test",),
    "cypress": ("run", "open"),
    "karma": ("start", "run"),
    "vitest": ("run", "watch", "dev", "related", "list", "bench"),
}
#: Words that run the command after them.
_WRAPPERS = frozenset(
    "npx pnpm yarn bun exec dlx cross-env cross-env-shell env env-cmd dotenv nyc c8 istanbul "
    "cover node ts-node tsx babel-node time xvfb-run xvfb-maybe python python3 coverage run uv "
    "poetry pipenv pdm hatch rye bundle php composer npm bunx timeout nice".split()
)


def _segments(command: str) -> list[list[str]]:
    """The words of each command in a script line: split on the shell operators outside
    quotes, redirections dropped. ValueError on an unbalanced quote."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    out: list[list[str]] = [[]]
    redirect = False
    for word in lexer:
        if redirect:
            redirect = False
        elif word.startswith("#"):
            break
        elif not set(word) <= set("();<>|&"):
            out[-1].append(word)
        elif "<" in word or ">" in word:
            if out[-1] and out[-1][-1].isdigit():
                out[-1].pop()  # the `2` of `2>&1`
            redirect = True
        else:
            out.append([])
    return out


def _runner_of(words: list[str]) -> tuple[str, list[str]]:
    """(runner, its arguments) when a runner is the command word, past env assignments and
    wrappers; a runner named elsewhere (`eslint --env mocha`) is not run.

    shortcut: a wrapper not in `_WRAPPERS` hides its runner; add it there."""
    wrapped = flagged = False
    for i, word in enumerate(words):
        stem = re.sub(r"\.(?:[cm]?js|cmd|phar)$", "", posixpath.basename(word))
        stem = re.sub(r"^python3\.\d+$", "python3", stem)
        rest = words[i + 1 :]
        if re.match(r"\w+=", word):
            continue
        if word == "-m" and rest[:1] in (["pytest"], ["unittest"]):
            return rest[0], rest[1:]
        if stem in _RUNNERS:
            runner = _RUNNERS[stem]
            if runner in ("playwright", "cypress") and not set(rest) & set(_SUBCOMMANDS[runner]):
                return "", []
            return runner, rest
        if stem == "react-scripts" and rest[:1] == ["test"]:
            return "jest", rest[1:]
        if stem == "node" and "--test" in rest:
            return stem, rest
        if stem in _WRAPPERS:
            wrapped, flagged = True, False
        elif wrapped and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", word):
            flagged = False  # `timeout 60`
        elif wrapped and word.startswith("-"):
            flagged = "=" not in word and word != "-m"
        elif flagged:
            flagged = False  # a wrapper flag's value: `nyc --reporter lcov mocha`
        else:
            break
    return "", []


def _script_commands(lines: list[str]) -> Iterator[tuple[str, list[str], list[str]]]:
    """(runner, arguments, all words) of each command in `lines` that starts a test
    runner; ("", [line], []) for a line naming one that cannot be read."""
    for command in lines:
        try:
            segments = _segments(command)
        except ValueError:
            if re.search(r"\b(?:jest|vitest|mocha)\b", command):
                yield "", [command], []
            continue
        for words in segments:
            if "-c" in words[:-1] and {posixpath.basename(w) for w in words} & _SHELLS:
                yield from _script_commands([words[words.index("-c") + 1]])
                continue
            if script := _script_named(words):
                yield "sh", [script], words
            runner, args = _runner_of(words)
            if runner:
                yield runner, args, words
                for word in words[: len(words) - len(args)]:
                    if word.startswith("PYTEST_ADDOPTS="):
                        yield "pytest", _addopts_args(word.partition("=")[2]), []


_SHELLS = frozenset({"sh", "bash", "zsh"})
_RUN_SCRIPT_RE = re.compile(
    r"\b(?:(?:npm|pnpm|bun) run|yarn(?: run)?) ([\w:.-]+) (?:-- )?([^&|;]+)"
)


def _indirect(lines: list[str], scripts: dict[str, Any]) -> list[str]:
    """`npm run unit -- --require x`: the command of `unit` with those arguments."""
    out = []
    for line in lines:
        for name, args in _RUN_SCRIPT_RE.findall(line):
            if isinstance(target := scripts.get(name), str):
                out.append(f"{target} {args}")
    return out


def _is_command_file(rel: str) -> bool:
    """A Makefile or CI workflow: read for the code its commands load."""
    name = posixpath.basename(rel)
    if name in ("Makefile", "makefile", "GNUmakefile") or name.endswith(".mk"):
        return True
    return rel.startswith(".github/workflows/") and name.endswith((".yml", ".yaml"))


def _recipe_lines(name: str, text: str) -> list[str]:
    """The shell lines of a Makefile's recipes or a workflow's `run:` steps, variables dropped."""
    text = re.sub(r"\$\{\{[^{}\n]*\}\}|\$[({][^(){}\n]*[)}]", "", text.replace("\\\n", " "))
    if not name.endswith((".yml", ".yaml")):
        return [line.lstrip("\t @+-") for line in text.split("\n") if line.startswith("\t")]
    out: list[str] = []
    block: int | None = None  # indent of the `run: |` whose lines are being read
    for line in text.split("\n"):
        indent = len(line) - len(line.lstrip(" "))
        if block is not None and (indent > block or not line.strip()):
            out.append(line.strip())
            continue
        block = None
        if m := re.match(r"( *(?:- +)?)run: *(.*)", line):
            if m[2].startswith(("|", ">")):
                block = len(m[1])
            else:
                out.append(m[2].strip("'\""))
    return out


def _script_named(words: list[str]) -> str:
    """The shell script a command runs: `sh x`, `source x`, `./x`, `x.sh`."""
    head = [w for w in words if not re.match(r"\w+=", w)]
    while head and head[0] in _WRAPPERS:
        head = head[1:]
    if head and posixpath.basename(head[0]) in _SHELLS | {"source", "."}:
        return next((w for w in head[1:] if not w.startswith("-")), "")
    return head[0] if head and (head[0].endswith((".sh", ".bash")) or head[0][:2] == "./") else ""


def _nox_lines(text: str) -> list[str]:
    """The commands of a noxfile's `session.run(...)` calls; `$VAR` for an argument that
    is not a literal, so an option or path it hides is reported unread."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return ["pytest $NOXFILE"] if "pytest" in text else []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or getattr(node.func, "attr", "") != "run":
            continue
        words = [
            a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else "$VAR"
            for a in node.args
            if not (isinstance(a, ast.Starred) and ast.unparse(a).endswith("posargs"))
        ]
        if words[:1] == ["$VAR"] and "pytest" in text:
            words = ["pytest", "$VAR"]
        out.append(shlex.join(words))
    return out


def _tox_lines(text: str) -> list[str]:
    """The command lines of a tox.ini's test environments, `{placeholders}` dropped."""
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(text)
    except (configparser.Error, ValueError):
        return []
    out: list[str] = []
    for section in cp.sections():
        if section.startswith("testenv"):
            joined = cp[section].get("commands_pre", "") + "\n" + cp[section].get("commands", "")
            out += joined.replace("\\\n", " ").split("\n")
            env = cp[section].get("setenv", "")
            out += [f"pytest {v}" for v in re.findall(r"PYTEST_ADDOPTS *= *(.+)", env)]
    return [re.sub(r"\{[^{}]*\}", "", line).strip().removeprefix("- ") for line in out]


@lru_cache(maxsize=4096)
def _file_commands(name: str, text: str) -> tuple[tuple[str, list[str], list[str]], ...]:
    """The test commands one file writes down. Keyed on its text: never stale."""
    if name in (".rspec", "mocha.opts"):
        words = text.split()
        return ((name.lstrip(".").removesuffix(".opts"), words, words),)
    if name == "tox.ini":
        return tuple(_script_commands(_tox_lines(text)))
    if name == "noxfile.py":
        return tuple(_script_commands(_nox_lines(text)))
    if name not in _COMMAND_FILES:
        return tuple(_script_commands(_recipe_lines(name, text)))
    try:
        data = safeio.loads(text or "{}")
    except (ValueError, RecursionError):
        return ()
    scripts = data.get("scripts") if isinstance(data, dict) else None
    lines = list(_strings(scripts if isinstance(scripts, dict) else {}, frozenset()))
    if isinstance(scripts, dict):
        lines += _indirect(lines, scripts)
    return tuple(_script_commands(lines))


_COMMAND_FILES = frozenset(
    {"package.json", "composer.json", "tox.ini", ".rspec", "mocha.opts", "noxfile.py"}
)


def _commands(root: Any, files: list[str]) -> Iterator[tuple[str, str, list[str], list[str]]]:
    """(folder, runner, arguments, all words) of every test command the repo writes down:
    package.json and composer.json scripts, tox.ini, `mocha.opts`, `.rspec`, Makefile
    recipes, GitHub workflow steps and noxfiles, with the shell scripts they run and the
    `addopts` of a `pytest -c` file. The runner "unread" names what could not be read.

    shortcut: other CI systems are not read."""
    for rel in files:
        name = posixpath.basename(rel)
        if "node_modules" in rel.split("/") or not (
            name in _COMMAND_FILES or _is_command_file(rel)
        ):
            continue
        folder = "" if rel.startswith(".github/") else posixpath.dirname(rel)
        if name == "mocha.opts":
            folder = posixpath.dirname(folder)
        text = _source(root, rel) or ""
        yield from _expand(root, folder, _file_commands(name, text), set())


def _expand(
    root: Any,
    folder: str,
    commands: Iterable[tuple[str, list[str], list[str]]],
    seen: set[str],
) -> Iterator[tuple[str, str, list[str], list[str]]]:
    """`commands` run from `folder`, followed into the files they name."""
    for runner, args, words in commands:
        if runner != "sh":
            yield folder, runner, args, words
            if runner == "pytest":
                for kind, _flag, value in read_args(runner, args):
                    if kind != "config":
                        continue
                    path = _JsConfig.join(folder, value)
                    addopts = _named_addopts(root, path)
                    if addopts is None:
                        yield folder, "unread", [f"`pytest -c {value}`"], []
                    else:
                        yield folder, "pytest", _addopts_args(addopts), []
            continue
        path = _JsConfig.join(folder, args[0])
        if path in seen or path.startswith(("..", "/")) or "$" in path:
            continue
        seen.add(path)
        text = _source(root, path)
        if text is None:
            if (Path(root or ".") / path).is_file():
                yield folder, "unread", [f"the script {path}"], []
        elif path.endswith((".sh", ".bash")) or re.match(r"#!.*\b(?:ba|z)?sh\b", text):
            # `"$@"` passes on what the caller gave, which was read there.
            text = re.sub(r"""["']?\$\{?[@*\d]\}?["']?""", "", text.replace("\\\n", " "))
            lines = [line.strip() for line in text.split("\n")]
            yield from _expand(root, folder, _script_commands(lines), seen)


def _named_addopts(root: Any, path: str) -> str | None:
    """The `addopts` of a config given to `pytest -c`; None when it cannot be read, or
    names the tests itself."""
    text = _source(root, path)
    if text is None:
        return None
    try:
        if path.endswith(".toml"):
            data = tomllib.loads(text)
            tool = data.get("tool", {}).get("pytest", {})
            section = data.get("pytest") or tool.get("ini_options", tool)
        else:
            cp = configparser.ConfigParser(interpolation=None)
            cp.read_string(text)
            name = next((n for n in ("pytest", "tool:pytest") if cp.has_section(n)), "")
            section = dict(cp.items(name)) if name else {}
        if any(k in section for k in ("python_files", "python_classes", "python_functions")):
            return None
        value = section.get("addopts", "")
    except (ValueError, AttributeError, RecursionError, configparser.Error):
        return None
    return " ".join(map(str, value)) if isinstance(value, list) else str(value)


def _package_refs(root: Any, rel: str) -> tuple[list[str], list[str]]:
    """(words, folders named by `--rootDir` and the like) of a package.json's or
    composer.json's test settings and commands."""
    data = _load_json(root, rel)
    out = list(_strings([data.get("jest"), data.get("mocha"), data.get("ava")], _SKIP_DIRS))
    bases: list[str] = []
    for _, runner, args, words in _commands(root, [rel]):
        out += [part for word in words for part in re.split(r"[\s=]+", word)]
        if runner in OPTIONS:
            bases += [v for kind, _, v in read_args(runner, args) if kind == "base"]
    if "react-scripts" in _declared_packages([rel], root):  # CRA's setup file, no config
        out += [f"src/setupTests.{e}" for e in ("js", "ts", "jsx", "tsx")]
    return out, bases


def _angular_refs(root: Any, rel: str) -> list[str]:
    out: list[str] = []
    projects = _load_json(root, rel).get("projects")
    for project in projects.values() if isinstance(projects, dict) else ():
        if isinstance(project, dict):
            targets = project.get("architect") or project.get("targets")
            test = targets.get("test") if isinstance(targets, dict) else None
            out += _strings(test.get("options") if isinstance(test, dict) else None)
    return out


def _js_literals(root: Any, rel: str) -> tuple[list[str], set[str], list[str]]:
    """(literals, those a folder's index may answer, rootDir folders) of a JS/TS, JSON
    or YAML runner config."""
    if _is_yaml(rel):
        text = re.sub(r"(?m)#.*$", "", _source(root, rel) or "")
        words = _yaml_words(_YAML_SPEC_RE.sub("", text))
        return words, set(words), [posixpath.dirname(rel)]
    config = _JsConfig(rel, root)
    if config.data is not None:
        modules = set(_strings(config.data, _SKIP_DIRS))
        return list(_strings(config.data)), modules, config.bases
    modules = {m[2] for m in _STRING_RE.finditer(_drop_values(config.text, _NOT_MODULE_RE))}
    literals = [m[2] for m in _STRING_RE.finditer(_drop_values(config.text))]
    return literals, modules, config.bases


def _resolve(literal: str, starts: list[str], files: set[str], index: bool = False) -> str | None:
    """The repo file a config literal names: as written, with a JS extension, or, where
    `index` allows and the literal is spelled as a path, the index of that folder."""
    if not literal or any(c in literal for c in "*\n$"):
        return None
    if literal.startswith("<rootDir>"):
        literal, starts = "." + literal.removeprefix("<rootDir>"), starts[1:] or starts
    index &= literal.startswith(".") or ("/" in literal and not literal.startswith("@"))
    for start in dict.fromkeys(starts):
        target = _JsConfig.join(start, literal)
        for found in (target, *_js_stem_cands(target, "")):
            if found in files and (
                found == target
                or found.startswith(f"{target}.")
                or (index and found.startswith(f"{target}/index." if target else "index."))
            ):
                return found
    return None


def _config_refs(
    rel: str,
    root: Any,
    files: set[str],
    ordered: list[str],
    followed: bool = False,
    cwd: str | None = None,
) -> tuple[str, tuple[str, ...], set[str]]:
    """(scope folder, test extensions, referenced files) of one config; no files if none.
    `followed`: a command names it as its runner's config; `cwd`: the folder mocha runs it
    from, which its paths are relative to."""
    name = posixpath.basename(rel)
    folder = posixpath.dirname(rel)
    bases = [folder]
    literals: list[str] = []
    modules: set[str] | None = None  # literals that may name a folder's index
    found: set[str] = set()
    also: list[str] = []  # more folders a literal may be relative to
    exts: tuple[str, ...] = _JS_SOURCE_EXTS
    if name == "manage.py" or name in _PYTEST_CONFIGS:
        exts = (".py",)
        for module in _DJANGO_RE.findall(_source(root, rel) or ""):
            found |= set(_module_files(module, ordered))
    elif name in _PHPUNIT_CONFIGS:
        exts = (".php",)
        text = _source(root, rel) or ""
        literals = [a or b for a, b in _PHP_BOOTSTRAP_RE.findall(text)]
        for cls in _PHP_EXTENSION_RE.findall(text):
            tail = f"{cls.rsplit(chr(92), 1)[-1]}.php"
            found |= {f for f in ordered if f == tail or f.endswith(f"/{tail}")}
    elif name == "mocha.opts":
        folder = posixpath.dirname(folder)
        bases = [folder]
        literals = (_source(root, rel) or "").split()
    elif _is_command_file(rel):
        folder = "" if rel.startswith(".github/") else folder
        bases = [folder]
        for _, runner, _args, words in _commands(root, [rel]):
            exts += RUNNER_EXTS.get(runner, ())
            literals += [part for word in words for part in re.split(r"[\s=]+", word)]
            for module in _DJANGO_RE.findall(" ".join(words)):
                found |= set(_module_files(module, ordered))
    elif name in ("package.json", "composer.json"):
        literals, named = _package_refs(root, rel)
        bases += [_JsConfig.join(folder, b) for b in named]
        for _, runner, _args, _words in _commands(root, [rel]):
            exts += RUNNER_EXTS.get(runner, ())
        for module in _DJANGO_RE.findall(_source(root, rel) or ""):
            found |= set(_module_files(module, ordered))
    elif name == ".rspec":
        exts = (".rb",)
        literals = (_source(root, rel) or "").split()
        literals += [f"{x}.rb" for x in literals]
    elif name == "angular.json":
        literals = _angular_refs(root, rel)
    elif followed or _RUNNER_CONFIG_RE.fullmatch(name):
        literals, modules, rootdirs = _js_literals(root, rel)
        bases += rootdirs
        if cwd is not None:  # mocha's cwd, though a path beside the config is taken too
            also, folder, bases = [folder], cwd, [cwd]
        # `webServer: {command: 'node server.js'}`
        literals += [w for x in literals if " " in x for w in x.split()]
    for x in literals:
        ok = x in modules if modules is not None else x.startswith(".")
        x = re.sub(r"^(?:import|require|loader)=", "", x)  # mocha's `node-option`
        preset = (
            _resolve(f"{x}/jest-preset", bases, files)
            if name.startswith("jest") or name == "package.json"
            else None
        )
        if f := preset or _resolve(x, [*bases, *also], files, ok):
            found.add(f)
    scopes = list(dict.fromkeys(bases[1:]))
    return (scopes[0] if len(scopes) == 1 else folder), exts, found - {rel}


def _cypress_entries(files: list[str], root: Any) -> Iterator[tuple[str, str]]:
    """(entry, project folder) of Cypress's default support files, named by no config."""
    for f in files:
        name = posixpath.basename(f)
        if not (name.startswith("cypress.config.") or name == "cypress.json"):
            continue
        folder = posixpath.dirname(f)
        if "supportFile" in (_source(root, f) or ""):
            continue  # named there: an ordinary reference
        stems = [
            _JsConfig.join(folder, f"cypress/support/{s}") for s in ("e2e", "component", "index")
        ]
        for entry in files:
            if entry.rsplit(".", 1)[0] in stems and entry.endswith(_JS_SOURCE_EXTS):
                yield entry, folder


def _angular_entries(files: list[str], root: Any) -> Iterator[tuple[str, str]]:
    """(entry, project folder) of the Angular CLI's `src/test.ts`, named by no config."""
    listed = set(files)
    for f in files:
        if f != "src/test.ts" and not f.endswith("/src/test.ts"):
            continue
        folder = f.removesuffix("src/test.ts").rstrip("/")
        text = _source(root, f) or ""
        if posixpath.join(folder, "angular.json") in listed or "zone.js/testing" in text:
            yield f, folder


def _referenced_files(
    index: Any,
    walk: _TestWalk,
    changed: set[str],
    reached: set[str],
    files: list[str],
    root: Any,
    limits: dict[str, dict[str, set[str]]],
) -> list[str]:
    """A file a runner config references runs for every test of that runner: when it runs
    the change, select every test under the config's folder, else say they are unknown."""
    own = [f for f in files if "node_modules" not in f.split("/")]
    listed = set(own)
    imports = _imports(index)
    hits: list[tuple[str, str, tuple[str, ...], set[str]]] = []
    followed = set(_followed_configs(own, root))
    mocha = {
        config: folder
        for folder, runner, args, _ in _commands(root, own)
        if runner == "mocha"
        for kind, _flag, value in read_args(runner, args)
        if kind == "config" and (config := _config_file(folder, value, listed))
    }
    for rel in own:
        folder, exts, refs = _config_refs(rel, root, listed, own, rel in followed, mocha.get(rel))
        for f in refs:
            walk.loaded_by_config(f, limits.get(rel, {}).get(f))
        if loaded := {f for f in refs if _loads_change(f, imports, changed, reached)}:
            hits.append((rel, folder, exts, loaded))
    for entry, folder in [*_angular_entries(own, root), *_cypress_entries(own, root)]:
        if _loads_change(entry, imports, changed, reached):
            hits.append((entry, folder, _JS_SOURCE_EXTS, {entry}))
    if not hits:
        return []
    paths = [
        str(n.get("path") or "").replace("\\", "/")
        for n in index.nodes.values()
        if n.get("type") == "file"
    ]
    empty: list[str] = []
    for rel, folder, exts, loaded in hits:
        tests = {
            p
            for p in paths
            if p.endswith(exts)
            and p not in loaded
            and posixpath.basename(p) != "conftest.py"
            and _under(p, folder)
            and walk._test_like(p)
        }
        only = limits.get(rel, {})
        if loaded <= only.keys():
            tests &= set().union(*(only[f] for f in loaded))
        for p in tests:
            walk.record_test_path(p)
        if not tests & walk.tests:
            empty.append(rel)
    if not empty:
        return []
    return [
        f"{', '.join(empty[:5])} loads changed code for every test it runs, and none of "
        "those tests could be told"
    ]


_LOAD_TESTS_RE = re.compile(r"(?m)^def load_tests\s*\(")


def _load_tests(
    index: Any, changed: set[str], reached: set[str], files: list[str], root: Any
) -> list[str]:
    """unittest's `load_tests` picks its tests in code: a file list cannot follow it."""
    imports = _imports(index)
    hits = []
    for f in files:
        # unittest only calls it from what discovery imports: a test module or package.
        if not (f.endswith(".py") and "test" in f.lower()):
            continue
        if not _LOAD_TESTS_RE.search(_source(root, f) or ""):
            continue
        package = f.removesuffix("__init__.py") if f.endswith("/__init__.py") else None
        if _loads_change(f, imports, changed, reached) or (
            package and any(p.startswith(package) for p in reached)
        ):
            hits.append(f)
    if not hits:
        return []
    return [
        f"`load_tests` in {', '.join(hits[:5])} chooses the tests it runs, so those reaching "
        "the change may be missing"
    ]


# --- custom test patterns


def _runner_of_config(rel: str) -> str:
    """The runner a config file's name says it is for; "" for none."""
    name = posixpath.basename(rel)
    if name.startswith(".mocharc"):
        return "mocha"
    if name.startswith("karma.conf."):
        return "karma"
    stem = re.split(r"[.-]", name)[0]
    return stem if stem in ("jest", "vitest", "vite", "playwright", "cypress", "ava") else ""


def _config_patterns(
    runner: str, rel: str, root: Any, files: list[str], inherited: list[str] | None = None
) -> tuple[set[str], bool]:
    """The test files a runner config's own patterns name, and whether some pattern
    could not be applied."""
    folder = posixpath.dirname(rel)
    sources = [f for f in files if f.endswith(_JS_SOURCE_EXTS)]
    name = posixpath.basename(rel)
    keys = {
        "jest": ("testMatch", "testRegex"),
        "mocha": ("spec",),
        "playwright": ("testMatch",),
        "cypress": ("specPattern", "testFiles"),
        "ava": ("files",),
        "karma": ("files",),
    }.get(runner, ())
    values: dict[str, list[str]] = {}
    unsure = False
    config: _JsConfig | None = None
    if _is_yaml(rel):
        m = _YAML_SPEC_RE.search(_source(root, rel) or "")
        values = {"spec": _yaml_words(m[1]) if m else []}
    else:
        config = _JsConfig(rel, root)
        if name == "package.json" and runner != "jest":
            config.data = _load_json(root, rel).get(runner)
        if config.data is None and not config.text:
            return set(), name != "package.json"
        for key in keys:
            values[key], dynamic = config.values(key)
            unsure |= dynamic
    # vitest's `include` is not applied: it shares its name with coverage's.
    if runner in ("vitest", "vite") and config is not None:
        # A `vite(st).config.*` above the change is flagged by `_custom_js_matchers`.
        if ".workspace." in name or not name.startswith(("vite.config.", "vitest.config.")):
            included = re.search(r"\binclude(?:Source)?\b['\"]?\s*:", config.text) is not None
            unsure |= included and not js_named_tests(rel, root, files)[1]
    found: set[str] = set()
    bases = inherited or (config.bases if config else [folder])
    for key, entries in values.items():
        for entry in entries:
            matched: set[str] | None = set()
            if runner == "jest":
                for base in bases:
                    part = _jest_pattern(base, key, entry, sources)
                    matched = None if part is None or matched is None else matched | part
            elif runner == "mocha":
                matched = _script_path("mocha", folder, entry, sources)
            elif runner == "playwright" and config is not None:
                dirs = config.values("testDir")[0]
                # Playwright matches `testMatch` against the absolute path.
                glob = entry if entry.startswith("**/") else f"**/{entry}"
                for base in [config.join(folder, d) for d in dirs] or [folder]:
                    part = _apply_glob(base, glob, sources)
                    matched = None if part is None or matched is None else matched | part
            elif not entry.startswith("!"):
                base = folder
                if key == "testFiles":
                    named = config.values("integrationFolder")[0] if config else []
                    base = _JsConfig.join(folder, next(iter(named), "cypress/integration"))
                elif runner == "karma" and config is not None:
                    base = _JsConfig.join(folder, next(iter(config.values("basePath")[0]), "."))
                matched = _apply_glob(base, entry.removeprefix("./"), sources)
                if runner == "karma" and matched:  # its `files` list the sources too
                    matched = {f for f in matched if _SPEC_CALL_RE.search(_source(root, f) or "")}
            unsure |= matched is None
            found |= matched or set()
    return found, unsure


_SPEC_CALL_RE = re.compile(r"(?m)^[ \t]*(?:QUnit\.(?:test|module)|describe|it|test|suite)\s*\(")


def _apply_glob(base: str, glob: str, sources: list[str]) -> set[str] | None:
    """The `sources` a glob (or folder) under `base` names; None if it cannot be applied."""
    while glob.startswith("../") and base:
        base, glob = posixpath.dirname(base), glob[3:]
    matchers = glob_matchers(glob)
    if matchers is None:
        return None
    named = _JsConfig.join(base, glob)  # an entry that is a folder
    return {
        f
        for f in sources
        if _under(f, base)
        and (glob_hit(matchers, f[len(base) + 1 if base else 0 :]) or f.startswith(f"{named}/"))
    }


# --- runner arguments


#: A glob over build output that keeps the `.test.` / `.spec.` of its sources' names.
_COMPILED_TESTS_RE = re.compile(r"(?:out|dist|build)/(?:[^/]+/)*[^/]*\.(?:test|spec)\.[cm]?js")


def _script_path(runner: str, folder: str, value: str, sources: list[str]) -> set[str] | None:
    """The test files a positional argument names; None when it cannot be told."""
    value = value.removeprefix("./").partition("::")[0]
    if "$" in value:
        return None
    named = _JsConfig.join(folder, value)
    if named in sources:
        return {named}
    globbing = runner in ("jest", "vitest", "mocha", "ava", "node", "cypress")
    if globbing and any(c in value for c in "*?{"):
        matched = _apply_glob(folder, value, sources)
        if matched == set() and _COMPILED_TESTS_RE.fullmatch(value):
            return matched  # built from `*.test.ts` sources, which are tests by name
        return matched or None
    if runner not in ("mocha", "ava", "node", "cypress"):
        return set()  # a filter on, or a folder of, what the patterns already collect
    found = {f for f in sources if _under(f, named)}
    if not found and ("/" in value or value.endswith(_JS_SOURCE_EXTS)):
        return None
    return found


#: The longest path a repository's regex is run on: its cost grows with the cube of it.
_MAX_MATCHED_PATH = 300


def _jest_pattern(base: str, key: str, value: str, sources: list[str]) -> set[str] | None:
    if key == "testRegex":
        rx = safe_regex(value)
        under = [f for f in sources if _under(f, base)]
        if rx is None or any(len(f) > _MAX_MATCHED_PATH for f in under):
            return None
        return {f for f in under if rx.search(f"/{f}")}
    if value.startswith("!"):
        return set()
    return _apply_glob(base, value.removeprefix("<rootDir>/"), sources)


def _runner_sources(runner: str, files: list[str]) -> list[str]:
    exts = RUNNER_EXTS[runner]
    return [f for f in files if f.endswith(exts)]


def _config_file(folder: str, value: str, listed: set[str]) -> str | None:
    """The repo file a command's config argument names (phpunit also takes its folder)."""
    path = _JsConfig.join(folder, value)
    for cand in (path, *(_JsConfig.join(path, n) for n in _PHPUNIT_CONFIGS)):
        if cand in listed:
            return cand
    return None


_Matched = set[str] | None  # None: could not be applied


def _union(parts: Iterable[_Matched]) -> _Matched:
    out: set[str] = set()
    for part in parts:
        if part is None:
            return None
        out |= part
    return out


class _Command:
    """One test command read against the checkout."""

    def __init__(
        self, folder: str, runner: str, words: list[str], root: Any, files: list[str]
    ) -> None:
        self.folder, self.runner, self.root, self.files = folder, runner, root, files
        self.listed = set(files)
        self.sources = _runner_sources(runner, files)
        args = list(read_args(runner, words))
        self.bases = [_JsConfig.join(folder, v) for kind, _, v in args if kind == "base"]
        self.bases = self.bases or [folder]
        positional = [v for kind, _, v in args if kind == "path"]
        if runner == "unittest" and positional[:1] == ["discover"]:
            start, pattern = [*positional[1:], "", ""][:2]
            args = [a for a in args if a[0] != "path"]
            self.bases = [_JsConfig.join(folder, start)] if start else self.bases
            args += [("glob", "-p", pattern)] if pattern else []
        self.args = args
        self.unread: list[str] = []

    def tests(self) -> tuple[set[str], list[str]]:
        """The test files the arguments name, and the arguments not applied."""
        found: set[str] = set()
        for kind, flag, value in self.args:
            matched = self.apply(kind, value)
            if matched is None:
                self.unread.append(f"`{flag if kind in ('lost', 'affects') else value or flag}`")
            found |= matched or set()
        return found, self.unread

    def apply(self, kind: str, value: str) -> _Matched:
        if kind in ("lost", "affects"):
            return None
        if kind == "load":
            return self.loaded(value)
        if kind == "config" or (kind == "path" and self.runner == "karma"):
            return self.config(kind, value)
        if kind == "path":
            return self.positional(value)
        if kind in ("testMatch", "testRegex"):
            return _union(_jest_pattern(b, kind, value, self.sources) for b in self.bases)
        if kind == "glob":
            return self.globbed(value)
        if kind == "override" and value.partition("=")[0] == "usefixtures":
            return None
        return set()

    def loaded(self, value: str) -> _Matched:
        """A module the run imports: `_referenced_files` follows the file it resolves to."""
        if value.startswith(("{", "[")) or "$" in value:
            return None
        local = value.startswith(("./", "../", "<rootDir>")) and "node_modules" not in value
        if local and not _resolve(value, [self.folder, *self.bases], self.listed, True):
            return None
        return set()

    def positional(self, value: str) -> _Matched:
        if value in _SUBCOMMANDS.get(self.runner, ()) or (self.runner == "pytest" and "{" in value):
            return set()
        return _union(_script_path(self.runner, b, value, self.sources) for b in self.bases)

    def globbed(self, value: str) -> _Matched:
        """rspec `--pattern`, unittest `-p`."""
        parts: list[_Matched] = []
        for glob in re.split(r",(?![^{}]*\})", value):
            glob = glob.strip("'\"")
            if self.runner == "unittest":
                parts += [_apply_glob(b, f"**/{glob}", self.sources) for b in self.bases]
            else:
                parts.append(_apply_glob(self.folder, glob, self.sources))
        return _union(parts)

    def config(self, kind: str, value: str) -> _Matched:
        """What the config file an argument names adds."""
        if kind == "path" and value in _SUBCOMMANDS["karma"]:
            return set()
        config = _config_file(self.folder, value, self.listed)
        if config is None:
            return set() if value in ("/dev/null", "NONE") else None
        if self.runner == "pytest":
            known = posixpath.basename(config) in _PYTEST_CONFIGS
            return set() if known or _named_addopts(self.root, config) is not None else None
        if self.runner == "phpunit":
            return _php_patterns(config, self.root, self.files)
        if self.runner == "rspec":
            nested = (_source(self.root, config) or "").split()
            words = [w for w in nested if w not in ("-O", "--options")]
            found, more = _Command(self.folder, "rspec", words, self.root, self.files).tests()
            self.unread += more
            return found
        found, unsure = _config_patterns(self.runner, config, self.root, self.files)
        if unsure:
            self.unread.append(f"`{value}`")
        return found


def _followed_configs(files: list[str], root: Any) -> Iterator[str]:
    """The repo files commands pass to a runner as its config."""
    listed = set(files)
    for folder, runner, args, _ in _commands(root, files):
        if runner not in OPTIONS or runner in ("pytest", "rspec"):
            continue
        for kind, _flag, value in read_args(runner, args):
            if kind == "config" or (kind == "path" and runner == "karma"):
                if found := _config_file(folder, value, listed):
                    yield found
    for path, _ in _inherited_configs(files, root):
        yield path
    yield from _required_configs(files, root)


_LOCAL_IMPORT_RE = re.compile(r"""(?:\brequire\(\s*|\bfrom\s+)["'](\.[^"'\n]*)["']""")


def _required_configs(files: list[str], root: Any) -> Iterator[str]:
    """The files a runner config imports that hold its set-up keys: `...require('./base')`."""
    listed = set(files)
    for rel in files:
        if not _is_js_config(rel) or rel.endswith("package.json"):
            continue
        for value in _LOCAL_IMPORT_RE.findall(_source(root, rel) or ""):
            found = _resolve(value, [posixpath.dirname(rel)], listed, True)
            if found and any(k in (_source(root, found) or "") for k in _SETUP_KEYS):
                yield found


def _inherited_configs(files: list[str], root: Any) -> Iterator[tuple[str, list[str]]]:
    """(file, folders its patterns apply to) for each repo file a jest config names as a
    `preset` (which reads them from the config's own `rootDir`) or as a project."""
    listed = set(files)
    for rel in files:
        if not _is_js_config(rel):
            continue
        config = _JsConfig(rel, root)
        for key in ("preset", "projects"):
            for entry in config.values(key)[0]:
                path = _JsConfig.join(config.folder, entry.replace("<rootDir>", "."))
                beside = _JsConfig.join(path, "jest-preset")
                for cand in (path, *_js_stem_cands(path, ""), f"{beside}.json", beside):
                    found = [c for c in (cand, *_js_stem_cands(cand, "")) if c in listed]
                    if found:
                        own = [posixpath.dirname(found[0])]
                        yield found[0], config.bases if key == "preset" else own
                        break


# --- other runners' declared tests

_SRC_DIR_RE = re.compile(r"\b(?:srcDirs?|setSrcDirs)\b")
# A string (brackets in one count for nothing), a bracket, a line end or `;`, a word.
_GRADLE_PART_RE = re.compile(
    r"""(?<!\\)(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|[()\[\]{};\n]|[^\s"'()\[\]{};]+|["']"""
)
_LEADING_DOT_RE = re.compile(r"\s*\.")
# What may stand around the literal folders of a source-dir declaration.
_SRC_DIR_WRAPPER_RE = re.compile(
    r"(?<![\w.])(?:(?:project\.)?files?|(?:list|set|array|arrayList|mutableList|mutableSet)Of)(?![\w.])|\.add(?:All)?(?=\()|\+=|[\s=+,()\[\]]"
)
# `src/main/`, `src/commonMain/`: a production set's folder, whichever set declares it.
_PRODUCTION_DIR_RE = re.compile(r"\bmain\b|[a-z0-9]Main\b")
_BLOCK_RE = re.compile(
    r"""(?:(?:create|named|register|getByName|maybeCreate)\s*\(\s*["'](\w+)["']\s*\)"""
    r"""|\b(\w+)\s+by\s+(?:getting|creating|registering)(?:\s*\([^)]*\))?|\b(\w+))\s*\{"""
)
_SUITES_RE = re.compile(r"\bsuites\s*\{")
_NOT_SET_NAMES = frozenset("java kotlin groovy scala resources proto aidl sourceSets".split())


def _suite_names(text: str) -> set[str]:
    """Every word inside `testing { suites { ... } }`: the declared test suites among them."""
    names: set[str] = set()
    for m in _SUITES_RE.finditer(text):
        i, depth = m.end(), 1
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        names |= set(re.findall(r"\w+", text[m.end() : i]))
    return names


def _statement(text: str, start: int) -> str:
    """The rest of the Gradle statement from `start`: over the line ends inside brackets,
    after a trailing `,`, `=` or `+`, and before a leading `.`."""
    depth, last = 0, ""
    for m in _GRADLE_PART_RE.finditer(text, start):
        part = m[0]
        if part in ("(", "[", "{"):
            depth += 1
        elif part in (")", "]", "}"):
            if not depth:
                return text[start : m.start()]
            depth -= 1
        elif not depth:
            ends = part == "\n" and last not in (",", "=", "+")
            if part == ";" or (ends and not _LEADING_DOT_RE.match(text, m.end())):
                return text[start : m.start()]
        if part != "\n":
            last = part[-1]
    return text[start:]


def _gradle_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The files under source directories a build declares for a test set (named `*test*`
    or a declared suite; `commonMain`, `debug` are not), and whether some directory is not
    a literal."""
    text = _js_uncomment(_source(root, rel) or "")  # Gradle's comments are JavaScript's
    found, unsure = _class_patterns(
        [s[1] for m in _GRADLE_INCLUDE_RE.finditer(text) for s in _STRING_RE.findall(m[1])],
        posixpath.dirname(rel),
        files,
    )
    if "sourceSets" not in text:
        return found, unsure
    suites = _suite_names(text)
    for m in _SRC_DIR_RE.finditer(text):
        prefix = text[text.rfind("\n", 0, m.start()) + 1 : m.start()]
        names = [a or b or c for a, b, c in _BLOCK_RE.findall(text[: m.start()])]
        owner = next((n for n in reversed(names) if n not in _NOT_SET_NAMES), "")
        if re.search(r"\bmain\b|\bresources\b", prefix):
            continue
        if not (owner in suites or "test" in f"{owner} {prefix}".lower()):
            continue
        value = _statement(text, m.end())
        dirs = [s[1] for s in _STRING_RE.findall(value)]
        unsure |= not dirs or any("$" in d for d in dirs)
        unsure |= bool(_SRC_DIR_WRAPPER_RE.sub("", _STRING_RE.sub("", value)))
        for d in dirs:
            if re.search(r"\bresources\b", d):
                continue
            base = _JsConfig.join(posixpath.dirname(rel), d)
            inside = {f for f in files if f.startswith(f"{base}/")}
            if _PRODUCTION_DIR_RE.search(d):  # a test set may compile it: take only its tests
                inside = {
                    f for f in inside if _JUNIT_RE.search(_js_uncomment(_source(root, f) or ""))
                }
            found |= inside
    return found, unsure


_GRADLE_INCLUDE_RE = re.compile(
    r"""\b(?:include|includes|setIncludes)\b[ \t=(+]*(?:\[|listOf\(|setOf\()?"""
    r"""((?:["'][^"'\n]*["'][ \t]*,?[ \t]*)+)"""
)
_JVM_EXTS = (".java", ".kt", ".groovy", ".scala")


def _class_patterns(globs: list[str], folder: str, files: list[str]) -> tuple[set[str], bool]:
    """The JVM test sources that Gradle or Surefire class patterns (`**/*Check.class`)
    name, and whether some pattern could not be applied."""
    found: set[str] = set()
    unsure = False
    tests = [
        f
        for f in files
        if f.endswith(_JVM_EXTS) and _under(f, folder) and _JVM_TEST_SET_RE.search(f)
    ]
    for glob in globs:
        stem, dot, ext = glob.rpartition(".")
        if "/" in ext or not dot:
            stem, ext = glob, ""
        if "*" not in glob or ext not in ("", "class", "java", "kt", "*"):
            continue  # a resource pattern, a module name, a filter
        matchers = glob_matchers(f"**/{stem.removeprefix('**/')}")
        if matchers is None or "${" in glob or glob.startswith("%"):
            unsure = True
            continue
        found |= {f for f in tests if glob_hit(matchers, f.rsplit(".", 1)[0])}
    return found, unsure


def _maven_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The tests a pom's Surefire/Failsafe `<include>` and test source folders name."""
    text = re.sub(r"<!--(?:[^-]|-(?!->))*(?:-->|\Z)", "", _source(root, rel) or "")
    folder = posixpath.dirname(rel)
    globs: list[str] = []
    unsure = False
    folders: list[str] = []
    for part in text.split("<plugin>")[1:]:
        block = part.split("</plugin>")[0]
        if re.search(r"<artifactId>\s*maven-(?:surefire|failsafe)-plugin\s*<", block):
            globs += re.findall(r"<include>([^<]*)</include>", block)
            unsure |= re.search(r"<(?:includesFile|suiteXmlFiles)>", block) is not None
        elif "add-test-source" in block:
            folders += re.findall(r"<source>([^<]*)</source>", block)
    folders += re.findall(r"<testSourceDirectory>([^<]*)</testSourceDirectory>", text)
    found, unread = _class_patterns([g.strip() for g in globs], folder, files)
    for entry in folders:
        entry = entry.strip()
        for prefix in ("${project.basedir}/", "${basedir}/"):
            entry = entry.removeprefix(prefix)
        unsure |= "$" in entry
        base = _JsConfig.join(folder, entry)
        found |= {
            f
            for f in files
            if f.endswith(_JVM_EXTS)
            and f.startswith(f"{base}/")
            # An added folder holds helpers too: take what a runner would.
            and (
                _JVM_TEST_CLASS_RE.fullmatch(posixpath.basename(f).rsplit(".", 1)[0])
                or _JUNIT_RE.search(_source(root, f) or "")
            )
        }
    return found, unsure or unread


def _cargo_patterns(rel: str, root: Any) -> set[str]:
    """The files of `[[test]]` targets, and of examples, bins and benches with `test = true`."""
    try:
        data = tomllib.loads(_source(root, rel) or "")
    except (ValueError, RecursionError):
        return set()
    found: set[str] = set()
    for kind, home in (
        ("test", ""),
        ("example", "examples"),
        ("bin", "src/bin"),
        ("bench", "benches"),
    ):
        targets = data.get(kind)
        for t in targets if isinstance(targets, list) else ():
            if not isinstance(t, dict) or not (kind == "test" or t.get("test") is True):
                continue
            path = t.get("path")
            if not isinstance(path, str) and home and isinstance(t.get("name"), str):
                path = f"{home}/{t['name']}.rs"
            if isinstance(path, str):
                found.add(_JsConfig.join(posixpath.dirname(rel), path))
    return found


def _php_patterns(rel: str, root: Any, files: list[str]) -> set[str]:
    """The test files of PHPUnit `<directory suffix= prefix=>` and testsuite `<file>` entries."""
    found: set[str] = set()
    text = _source(root, rel) or ""
    # `<file>` and `<directory>` outside a testsuite are coverage configuration.
    for suite in re.findall(r"<testsuite\b[^>]*>(.*?)</testsuite>", text, re.S):
        for name in re.findall(r"<file\b[^>]*>\s*([^<]*?)\s*</file>", suite):
            found.add(_JsConfig.join(posixpath.dirname(rel), name))
        for attrs, folder in re.findall(r"<directory\b([^>]*)>\s*([^<]*?)\s*</directory>", suite):
            suffix = re.search(r"""\bsuffix\s*=\s*["']([^"']+)""", attrs)
            prefix = re.search(r"""\bprefix\s*=\s*["']([^"']+)""", attrs)
            if suffix or prefix:
                base = _JsConfig.join(posixpath.dirname(rel), folder)
                found |= {
                    f
                    for f in files
                    if _under(f, base)
                    and f.endswith(suffix[1] if suffix else "Test.php")
                    and posixpath.basename(f).startswith(prefix[1] if prefix else "")
                }
    return found


_RAKE_RE = re.compile(r"(?:\.pattern\s*=|\.test_files\s*=)\s*(.*)")


def _rake_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The files a Rake test task's `pattern` or `test_files` name."""
    text = re.sub(r"(?m)^\s*#.*$", "", _source(root, rel) or "")
    if "TestTask" not in text and "RakeTask" not in text:
        return set(), False
    found: set[str] = set()
    unsure = False
    sources = [f for f in files if f.endswith(".rb")]
    for m in _RAKE_RE.finditer(text):
        globs = [s[1] for s in _STRING_RE.findall(m[1])]
        unsure |= not globs or any("#{" in g for g in globs)
        for glob in globs:
            matched = _apply_glob(posixpath.dirname(rel), glob.removeprefix("./"), sources)
            unsure |= matched is None
            found |= matched or set()
    return found, unsure


def _karma_globals(
    index: Any, walk: _TestWalk, changed: set[str], files: list[str], root: Any
) -> list[str]:
    """Karma concatenates its `files`: a source listed there that nothing imports is a
    global, which its specs use with no edge to follow."""
    imported = set().union(*_imports(index).values())
    sources = [f for f in changed if f.endswith(_JS_SOURCE_EXTS) and f not in imported]
    sources = [f for f in sources if not walk._test_like(f)]
    hits: set[str] = set()
    for rel in files if sources else ():
        if not posixpath.basename(rel).startswith("karma.conf.") or "node_modules" in rel:
            continue
        config = _JsConfig(rel, root)
        entries, dynamic = config.values("files")
        base = posixpath.dirname(rel)
        for path in config.values("basePath")[0][:1]:
            base = config.join(base, path)
        for entry in entries:
            matched = _apply_glob(base, entry.removeprefix("./"), sources)
            dynamic |= matched is None
            hits |= matched or set()
        if dynamic:
            hits |= set(sources)
    if not hits:
        return []
    return [
        f"karma loads {', '.join(sorted(hits)[:5])} as a global script, so the tests using "
        "it cannot be told"
    ]


_WHAT = {
    "options": "test patterns or options that could not be applied",
    "gradle": "source set directories or test patterns that could not be applied",
}


def _command_patterns(
    files: list[str], root: Any
) -> tuple[set[str], list[tuple[tuple[str, ...], str]]]:
    """Files the test commands name, and (source suffixes, why) for what was not applied.

    A recipe's or workflow's variables make most of its options unreadable: take the tests
    it names, and do not flag what it does not."""
    found: set[str] = set()
    lost: list[tuple[tuple[str, ...], str]] = []
    scripted = [f for f in files if not _is_command_file(f)]
    for folder, runner, args, _ in _commands(root, [f for f in files if _is_command_file(f)]):
        if runner == "unread":
            lost.append(((".py", *_JS_SOURCE_EXTS), args[0]))
        elif runner in OPTIONS:
            found |= _Command(folder, runner, args, root, files).tests()[0]
    for folder, runner, args, _ in _commands(root, scripted):
        if runner == "unread":
            lost.append(((".py", *_JS_SOURCE_EXTS), args[0]))
        elif not runner:
            lost.append((_JS_SOURCE_EXTS, args[0][:80]))
        elif runner in OPTIONS:
            matched, unread = _Command(folder, runner, args, root, files).tests()
            found |= matched
            where = folder or "."
            lost += [
                (RUNNER_EXTS[runner], f"the {runner} command in {where} ({a})") for a in unread
            ]
    return found, lost


#: A file that holds tests, whatever its name.
_JS_TEST_CALL_RE = re.compile(r"(?<![\w.])(?:it|test|describe)(?:\.\w+)*\s*[(`]")


def js_named_tests(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The test files a jest `testRegex` / `testMatch` or vitest `include` names, and
    whether that is all of them: every value a literal that applies, naming some file."""
    stem = posixpath.basename(rel).split(".")[0]
    if not (rel.endswith("package.json") or stem in ("jest", "vitest", "vite")):
        return set(), False
    config = _JsConfig(rel, root)
    if stem in ("vitest", "vite"):
        # Coverage's `include` names sources; `root` and `dir` move the base.
        config.text = re.sub(r"coverage\s*:\s*\{[^{}]*\}", "", config.text)
        if re.search(r"\b(?:root|dir)\b['\"]?\s*:", config.text):
            return set(), False
        keys: tuple[str, ...] = ("include", "includeSource")
    else:
        if re.search(r"\bprojects\b", config.text or str(config.data)):
            return set(), False  # each project has its own base
        keys = ("testMatch", "testRegex")
    sources = [f for f in files if f.endswith(_JS_SOURCE_EXTS)]
    found: set[str] = set()
    complete = True
    for key in keys:
        entries, dynamic = config.values(key)
        complete &= not dynamic
        for entry in entries:
            if config.text:
                entry = entry.replace("\\\\", "\\")
            kind = "testRegex" if key == "testRegex" else "testMatch"
            matched = _union(_jest_pattern(b, kind, entry, sources) for b in config.bases)
            complete &= matched is not None
            found |= matched or set()
    found = {f for f in found if _JS_TEST_CALL_RE.search(_source(root, f) or "")}
    return found, complete and bool(found)


def custom_tests(spans: Any, root: Any) -> tuple[set[str], list[str]]:
    """Files the runner configs' own patterns and commands call tests, and why some may
    be missed."""
    files = [f for f in _repo_files(root) if "node_modules" not in f.split("/")]
    found: set[str] = set()
    unsure: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
    exts: tuple[str, ...]
    for rel in files:
        name = posixpath.basename(rel)
        matched: set[str] = set()
        unread, what, exts = False, "options", _JS_SOURCE_EXTS
        if name in _PHPUNIT_CONFIGS:
            matched = _php_patterns(rel, root, files)
        elif name == "Cargo.toml":
            matched = _cargo_patterns(rel, root)
        elif name in ("build.gradle", "build.gradle.kts"):
            matched, unread = _gradle_patterns(rel, root, files)
            what, exts = "gradle", _JVM_EXTS
        elif name == "pom.xml":
            matched, unread = _maven_patterns(rel, root, files)
            what, exts = "gradle", _JVM_EXTS
        elif name == "Rakefile" or name.endswith(".rake"):
            matched, unread = _rake_patterns(rel, root, files)
            exts = (".rb",)
        elif name == "package.json":
            for runner in ("jest", "mocha", "ava"):
                part, more = _config_patterns(runner, rel, root, files)
                matched |= part
                unread |= more
        elif _RUNNER_CONFIG_RE.fullmatch(name):
            matched, unread = _config_patterns(_runner_of_config(rel), rel, root, files)
            matched |= js_named_tests(rel, root, files)[0]
        found |= matched
        if unread:
            unsure[what, exts].append(rel)
    for rel, bases in _inherited_configs(files, root):
        matched, unread = _config_patterns("jest", rel, root, files, bases)
        found |= matched
        if unread:
            unsure["options", _JS_SOURCE_EXTS].append(rel)
    for folder, args in _addopts(root, files):
        matched, args_unread = _Command(folder, "pytest", args, root, files).tests()
        found |= matched
        unsure["options", (".py",)] += [f"pytest `addopts` ({a})" for a in args_unread]
    matched, lost = _command_patterns(files, root)
    found |= matched
    for suffixes, why in lost:
        unsure["options", suffixes].append(why)
    reasons = []
    for (kind, suffixes), named in unsure.items():
        if named and any(p.endswith(suffixes) for p in spans):
            reasons.append(
                f"{', '.join(list(dict.fromkeys(named))[:5])} sets {_WHAT[kind]}, so tests it "
                "names may be missing"
            )
    return found, reasons
