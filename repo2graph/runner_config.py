"""Tests a runner's configuration reaches with no edge in the graph.

pytest plugins (`pytest_plugins`, `-p`) and `--doctest-glob`, jest/vitest setup files,
jest module paths and vite aliases, files any runner config references (bootstrap, global
setup, require hooks, Django settings), custom test patterns and `load_tests`. Select where the config says which tests; else
return a reason, which marks the selection incomplete.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import posixpath
import re
import shlex
import tomllib
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .graphdiff import (
    _JS_SOURCE_EXTS,
    _addopts_args,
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
# Not after a `\`: in `"\"\"\"..` with no closer, each quote rescanned the rest.
_STRING_RE = re.compile(r"""(?<!\\)(['"`])((?:\\.|(?!\1)[^\\\n])*)\1""")
_STR = r"""(?:'[^'\n]*'|"[^"\n]*")"""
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
    reasons += _referenced_files(index, walk, changed, reached, files, root)
    reasons += _load_tests(index, changed, reached, files, root)
    reasons += _karma_globals(index, walk, changed, files, root)
    if any(p.endswith(_JS_SOURCE_EXTS) for p in reached):
        reasons += _js_configs(index, walk, changed, reached, files, root)
    return reasons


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
    stack: list[tuple[Any, Any]] = [(None, data)]  # no recursion: the file sets the depth
    while stack:
        k, node = stack.pop()
        if k == key:
            yield node
        if isinstance(node, dict):
            stack.extend(reversed(node.items()))
        elif isinstance(node, list):
            stack.extend((None, v) for v in reversed(node))


class _JsConfig:
    def __init__(self, rel: str, root: Any) -> None:
        self.rel = rel
        self.folder = posixpath.dirname(rel)
        self.data: Any = None
        self.text = ""
        self.base = self.folder
        src = _source(root, rel) or ""
        if rel.endswith(".json"):
            try:
                self.data = json.loads(src)
            except (ValueError, RecursionError):
                return
            if posixpath.basename(rel) == "package.json":
                self.data = self.data.get("jest") if isinstance(self.data, dict) else None
        else:
            self.text = _plain_paths(_js_uncomment(src))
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
    runners = ("jest", "vitest", "vite", "playwright")
    return stem in runners and (".config." in name or ".workspace." in name)


def _js_configs(
    index: Any,
    walk: _TestWalk,
    changed: set[str],
    reached: set[str],
    files: list[str],
    root: Any,
) -> list[str]:
    named = dict.fromkeys(f for f in files if _is_js_config(f))
    named.update(dict.fromkeys(_followed_configs(files, root)))
    configs = [_JsConfig(f, root) for f in named]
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
                beside = c.join(c.folder, entry.replace("<rootDir>", "."))  # `__dirname`
                cands = _js_stem_cands(target, "") + _js_stem_cands(beside, "")
                found = next((s for s in cands if s in files), None)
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
    r"(?:jest|vitest|vite|playwright|cypress)\.(?:config|workspace)\.[\w.]+"
    r"|\.mocharc(?:\.\w+)?|karma\.conf\.\w+"
)
#: Keys naming the tests themselves or the code built, not what every test loads.
_NOT_LOADED_KEYS = frozenset(
    "spec testMatch testRegex include exclude coverage collectCoverageFrom alias build "
    "entry input".split()
)
_NOT_LOADED_RE = re.compile(rf"\b(?:{'|'.join(sorted(_NOT_LOADED_KEYS))})\b['\"]?\s*:\s*")
_DJANGO_RE = re.compile(
    r"""(?:DJANGO_SETTINGS_MODULE['"]?\s*[\]),=:]+|--ds[= ])\s*(?:=\s*)?['"]?([A-Za-z_][\w.]*)"""
)
_PHP_BOOTSTRAP_RE = re.compile(r"""\bbootstrap\s*=\s*["']([^"']+)["']""")
_PHPUNIT_CONFIGS = ("phpunit.xml", "phpunit.xml.dist", "phpunit.dist.xml")


def _drop_values(text: str) -> str:
    """`text` without the values of `_NOT_LOADED_KEYS`, whole bracketed blocks included."""
    out, last = [], 0
    for m in _NOT_LOADED_RE.finditer(text):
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


def _strings(data: Any) -> Iterator[str]:
    stack = [data]  # no recursion: the file sets the depth
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            yield node
        elif isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            stack.extend(reversed([v for k, v in node.items() if k not in _NOT_LOADED_KEYS]))


def _load_json(root: Any, rel: str) -> dict[str, Any]:
    try:
        data = json.loads(_source(root, rel) or "{}")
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
#: Words that run the command after them.
_WRAPPERS = frozenset(
    "npx pnpm yarn bun exec dlx cross-env cross-env-shell env env-cmd dotenv nyc c8 istanbul "
    "cover node ts-node tsx babel-node time xvfb-run xvfb-maybe".split()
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
        stem = re.sub(r"\.(?:[cm]?js|cmd)$", "", posixpath.basename(word))
        rest = words[i + 1 :]
        if re.match(r"\w+=", word):
            continue
        if stem in _RUNNERS:
            return _RUNNERS[stem], rest
        if stem == "react-scripts" and rest[:1] == ["test"]:
            return stem, rest[1:]
        if stem == "node" and "--test" in rest:
            return stem, rest
        if stem in _WRAPPERS:
            wrapped, flagged = True, False
        elif wrapped and word.startswith("-"):
            flagged = "=" not in word
        elif flagged:
            flagged = False  # a wrapper flag's value: `nyc --reporter lcov mocha`
        else:
            break
    return "", []


def _script_commands(data: dict[str, Any]) -> Iterator[tuple[str, list[str]]]:
    """(runner, arguments) of each command in a package.json's scripts that starts a test
    runner; ("", [script]) for a script naming one that cannot be read."""
    scripts = data.get("scripts")
    for command in _strings(scripts if isinstance(scripts, dict) else {}):
        try:
            segments = _segments(command)
        except ValueError:
            if re.search(r"\b(?:jest|vitest|mocha)\b", command):
                yield "", [command]
            continue
        for words in segments:
            runner, args = _runner_of(words)
            if runner:
                yield runner, args


def _package_refs(root: Any, rel: str) -> list[str]:
    data = _load_json(root, rel)
    out = list(_strings([data.get("jest"), data.get("mocha")]))
    for _, args in _script_commands(data):
        out += [part for word in args for part in re.split(r"[\s=]+", word)]
    if "react-scripts" in _declared_packages([rel], root):  # CRA's setup file, no config
        out += [f"src/setupTests.{e}" for e in ("js", "ts", "jsx", "tsx")]
    return out


def _angular_refs(root: Any, rel: str) -> list[str]:
    out: list[str] = []
    projects = _load_json(root, rel).get("projects")
    for project in projects.values() if isinstance(projects, dict) else ():
        if isinstance(project, dict):
            targets = project.get("architect") or project.get("targets")
            test = targets.get("test") if isinstance(targets, dict) else None
            out += _strings(test.get("options") if isinstance(test, dict) else None)
    return out


def _js_literals(root: Any, rel: str) -> tuple[list[str], str]:
    """(literals, rootDir folder) of a JS/TS, JSON or YAML runner config."""
    if _is_yaml(rel):
        text = re.sub(r"(?m)#.*$", "", _source(root, rel) or "")
        return _yaml_words(_YAML_SPEC_RE.sub("", text)), posixpath.dirname(rel)
    config = _JsConfig(rel, root)
    if config.data is not None:
        return list(_strings(config.data)), config.base
    return [m[2] for m in _STRING_RE.finditer(_drop_values(config.text))], config.base


def _resolve(literal: str, folder: str, base: str, files: set[str]) -> str | None:
    """The repo file a config literal names: as written, or with a JS extension."""
    if not literal or any(c in literal for c in "*\n$"):
        return None
    if literal.startswith("<rootDir>"):
        literal, folder = "." + literal.removeprefix("<rootDir>"), base
    for start in dict.fromkeys((folder, base)):
        target = _JsConfig.join(start, literal)
        for found in (target, *_js_stem_cands(target, "")):
            # A folder's index is not taken: `alias: './src'` names a folder.
            if found in files and (found == target or found.startswith(f"{target}.")):
                return found
    return None


def _config_refs(
    rel: str, root: Any, files: set[str], ordered: list[str]
) -> tuple[str, tuple[str, ...], set[str]]:
    """(scope folder, test extensions, referenced files) of one config; no files if none."""
    name = posixpath.basename(rel)
    folder = base = posixpath.dirname(rel)
    literals: list[str] = []
    found: set[str] = set()
    exts: tuple[str, ...] = _JS_SOURCE_EXTS
    if name == "manage.py" or name in _PYTEST_CONFIGS:
        exts = (".py",)
        for module in _DJANGO_RE.findall(_source(root, rel) or ""):
            found |= set(_module_files(module, ordered))
    elif name in _PHPUNIT_CONFIGS:
        exts = (".php",)
        literals = _PHP_BOOTSTRAP_RE.findall(_source(root, rel) or "")
    elif name == "package.json":
        literals = _package_refs(root, rel)
    elif name == "angular.json":
        literals = _angular_refs(root, rel)
    elif _RUNNER_CONFIG_RE.fullmatch(name):
        literals, base = _js_literals(root, rel)
    found |= {f for x in literals if (f := _resolve(x, folder, base, files))}
    return base, exts, found - {rel}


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
) -> list[str]:
    """A file a runner config references runs for every test of that runner: when it runs
    the change, select every test under the config's folder, else say they are unknown."""
    own = [f for f in files if "node_modules" not in f.split("/")]
    listed = set(own)
    imports = _imports(index)
    hits: list[tuple[str, str, tuple[str, ...], set[str]]] = []
    for rel in own:
        folder, exts, refs = _config_refs(rel, root, listed, own)
        if loaded := {f for f in refs if _loads_change(f, imports, changed, reached)}:
            hits.append((rel, folder, exts, loaded))
    for entry, folder in _angular_entries(own, root):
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


def _glob_re(glob: str) -> re.Pattern[str] | None:
    """A path glob (`**`, `*`, `?`, `{a,b}`) as a regex; None for extglobs and the like."""
    if any(c in glob for c in "()[]!+@|"):
        return None
    wild = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    out, depth = [], 0
    for part in re.findall(r"\*\*/|\*\*|.", glob):
        if part in wild:
            out.append(wild[part])
        elif part == "{":
            depth += 1
            out.append("(?:")
        elif part == "}" and depth:
            depth -= 1
            out.append(")")
        else:
            out.append("|" if part == "," and depth else re.escape(part))
    return None if depth else re.compile("".join(out))


def _spec_values(rel: str, root: Any) -> tuple[list[str], bool]:
    """(values, unreadable) of a mocha `spec` or playwright `testMatch`."""
    name = posixpath.basename(rel)
    if name == "package.json":
        mocha = _load_json(root, rel).get("mocha")
        return list(_strings(mocha.get("spec") if isinstance(mocha, dict) else None)), False
    if name.startswith("playwright.config."):
        return _JsConfig(rel, root).values("testMatch")
    if not name.startswith(".mocharc"):
        return [], False
    if _is_yaml(rel):
        m = _YAML_SPEC_RE.search(_source(root, rel) or "")
        return (_yaml_words(m[1]) if m else []), False
    return _JsConfig(rel, root).values("spec")


def _js_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The test files a mocha `spec` or playwright `testMatch` names, and whether some
    pattern could not be applied."""
    values, unsure = _spec_values(rel, root)
    if not (values or unsure):
        return set(), False
    folder = posixpath.dirname(rel)
    if posixpath.basename(rel).startswith("playwright."):
        dirs, _ = _JsConfig(rel, root).values("testDir")
        folders = [_JsConfig.join(folder, d) for d in dirs] or [folder]
        # Playwright matches `testMatch` against the absolute path.
        patterns = [(f, v if v.startswith("**/") else f"**/{v}") for f in folders for v in values]
    else:
        patterns = [(folder, v.removeprefix("./")) for v in values]
    sources = [f for f in files if f.endswith(_JS_SOURCE_EXTS)]
    found: set[str] = set()
    for base, glob in patterns:
        matched = _apply_glob(base, glob, sources)
        unsure |= matched is None
        found |= matched or set()
    return found, unsure


def _apply_glob(base: str, glob: str, sources: list[str]) -> set[str] | None:
    """The `sources` a glob (or folder) under `base` names; None if it cannot be applied."""
    rx = _glob_re(glob)
    if rx is None:
        return None
    named = _JsConfig.join(base, glob)  # an entry that is a folder
    return {
        f
        for f in sources
        if _under(f, base)
        and (rx.fullmatch(f[len(base) + 1 if base else 0 :]) or f.startswith(f"{named}/"))
    }


# --- runner arguments in package.json scripts

_SCRIPT_RUNNERS = frozenset({"mocha", "jest", "vitest"})
#: Node's own: a module loaded before the tests, never a test path.
_NODE_VALUE_FLAGS = frozenset("-r --require --import --loader --experimental-loader".split())
#: Flags whose next word is not a test path.
_VALUE_FLAGS = {
    "mocha": frozenset(
        "-R --reporter -t --timeout -g --grep -f --fgrep -u --ui -s --slow -n "
        "--node-option -j --jobs -O --reporter-option --reporter-options --extension "
        "--ignore --exclude --package --retries --watch-files --watch-ignore --global".split()
    ),
    "jest": frozenset(
        "-t --testNamePattern -w --maxWorkers --env --testEnvironment --reporters "
        "--testPathPattern --testPathPatterns --testPathIgnorePatterns --coverageDirectory "
        "--collectCoverageFrom --coveragePathIgnorePatterns --coverageReporters "
        "--coverageProvider --coverageThreshold --changedSince --ignoreProjects "
        "--rootDir --selectProjects --shard --testTimeout".split()
    ),
    "vitest": frozenset(
        "-t --testNamePattern -r --root --dir --environment --reporter --pool --project "
        "--exclude --shard --testTimeout --outputFile --mode".split()
    ),
}
#: Flags that take no value, so the word after them is a test path. Any flag in neither
#: list is taken to have one.
_BOOL_FLAGS = {
    "mocha": frozenset(
        "--exit -b --bail --recursive -w --watch -c --colors --color -S --sort -p --parallel "
        "--forbid-only --forbid-pending --check-leaks --full-trace --inline-diffs --diff "
        "--dry-run --allow-uncaught -A --async-only --delay --growl -G -i --invert "
        "--trace-warnings --trace-deprecation --enable-source-maps --inspect --inspect-brk "
        "--expose-gc --list-files".split()
    ),
    "jest": frozenset(
        "--coverage --ci --watch --watchAll -i --runInBand --verbose --silent -b --bail "
        "--detectOpenHandles --forceExit --passWithNoTests --clearCache --colors "
        "-u --updateSnapshot -o --onlyChanged --lastFailed --json --useStderr --debug "
        "-e --expand --noStackTrace --logHeapUsage --errorOnDeprecated --detectLeaks --cache "
        "--listTests --showConfig --injectGlobals --runTestsByPath --findRelatedTests --all "
        "--notify".split()
    ),
    "vitest": frozenset(
        "--coverage --watch -w --run --ui --globals --silent --passWithNoTests -u --update "
        "--threads --typecheck --isolate --allowOnly --clearScreen --open "
        "--hideSkippedTests --logHeapUsage".split()
    ),
}
_ARG_KEYS = {
    "-c": "config",
    "--config": "config",
    "--spec": "path",
    "--testMatch": "testMatch",
    "--testRegex": "testRegex",
}


def _flag_kind(runner: str, flag: str) -> str:
    """What the word after `flag` is; "" for none, "lost" for an unknown flag's value."""
    if flag == "--" or flag.startswith("--no-") or flag in _BOOL_FLAGS[runner]:
        return ""
    if kind := _ARG_KEYS.get(flag):
        return kind
    skipped = flag in _VALUE_FLAGS[runner] or flag in _NODE_VALUE_FLAGS
    return "skip" if skipped or flag.startswith("--coverage.") else "lost"


def _script_args(runner: str, words: list[str]) -> Iterator[tuple[str, str, str]]:
    """(runner, "path" | "config" | "testMatch" | "testRegex" | "lost" | "unread", value).
    "lost" is a word an unknown flag may have taken."""
    if not runner:
        yield "jest", "unread", words[0]
    if runner not in _SCRIPT_RUNNERS:
        return
    pending = ""
    for word in words:
        if word.startswith("-"):
            flag, eq, value = word.partition("=")
            kind = _flag_kind(runner, flag)
            pending = "" if eq else kind
            if eq and kind not in ("", "skip", "lost"):
                yield runner, kind, value
        elif pending:
            if pending != "skip":
                yield runner, pending, word
            pending = ""
        elif not (runner == "vitest" and word in ("run", "watch", "dev", "related", "list")):
            yield runner, "path", word


def _script_path(runner: str, folder: str, value: str, sources: list[str]) -> set[str] | None:
    """The test files a positional argument names; None when it cannot be told."""
    value = value.removeprefix("./")
    if "$" in value:
        return None
    named = _JsConfig.join(folder, value)
    if named in sources:
        return {named}
    if any(c in value for c in "*?{"):
        return _apply_glob(folder, value, sources) or None
    if runner != "mocha":
        return set()  # jest and vitest: a filter on what their patterns already collect
    found = {f for f in sources if _under(f, named)}
    if not found and ("/" in value or value.endswith(_JS_SOURCE_EXTS)):
        return None
    return found


def _jest_pattern(base: str, key: str, value: str, sources: list[str]) -> set[str] | None:
    if key == "testRegex":
        try:
            rx = re.compile(value)
        except re.error:
            return None
        return {f for f in sources if _under(f, base) and rx.search(f"/{f}")}
    if value.startswith("!"):
        return set()
    return _apply_glob(base, value.removeprefix("<rootDir>/"), sources)


def _followed_patterns(
    runner: str, folder: str, rel: str, root: Any, sources: list[str]
) -> tuple[set[str], bool]:
    """The tests a config passed with `--config` names, and whether that may not be all."""
    if _is_yaml(rel):
        m = _YAML_SPEC_RE.search(_source(root, rel) or "")
        config, values = None, {"spec": (_yaml_words(m[1]) if m else [], False)}
    else:
        config = _JsConfig(rel, root)
        if config.data is None and not config.text:
            return set(), True
        keys = ("spec",) if runner == "mocha" else ("testMatch", "testRegex")
        values = {key: config.values(key) for key in keys}
    found: set[str] = set()
    # vitest's `include` is not applied: it shares its name with coverage's.
    unsure = (
        runner == "vitest"
        and config is not None
        and re.search(r"\binclude(?:Source)?\b['\"]?\s*:", config.text) is not None
        and not js_named_tests(rel, root, sources)[1]
    )
    for key, (entries, dynamic) in values.items():
        unsure |= dynamic
        for entry in entries:
            if key == "spec":
                matched = _script_path("mocha", folder, entry, sources)
            else:
                base = config.base if config else folder
                matched = _jest_pattern(base, key, entry, sources)
            unsure |= matched is None
            found |= matched or set()
    return found, unsure


def _followed_configs(files: list[str], root: Any) -> Iterator[str]:
    """The repo files package.json scripts pass to a runner as its config."""
    listed = set(files)
    for rel in files:
        if posixpath.basename(rel) != "package.json" or "node_modules" in rel.split("/"):
            continue
        for command in _script_commands(_load_json(root, rel)):
            for _, kind, value in _script_args(*command):
                found = _JsConfig.join(posixpath.dirname(rel), value)
                if kind == "config" and found in listed:
                    yield found


def _script_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], list[str]]:
    """The test files a package.json's runner arguments name, and the arguments not
    understood."""
    folder = posixpath.dirname(rel)
    sources = [f for f in files if f.endswith(_JS_SOURCE_EXTS)]
    listed = set(files)
    found: set[str] = set()
    unread: list[str] = []
    for command in _script_commands(_load_json(root, rel)):
        for runner, kind, value in _script_args(*command):
            matched: set[str] | None = None
            unsure = False
            if kind == "lost":
                # Only a word that could name tests matters; it is not selected on a guess.
                unsure = _script_path(runner, folder, value, sources) != set()
                matched = set()
            elif kind == "path":
                matched = _script_path(runner, folder, value, sources)
            elif kind == "config":
                config = _JsConfig.join(folder, value)
                if config in listed:
                    matched, unsure = _followed_patterns(runner, folder, config, root, sources)
            elif kind != "unread":
                matched = _jest_pattern(folder, kind, value, sources)
            if matched is None or unsure:
                unread.append(f"{rel} (`{value}`)")
            found |= matched or set()
    return found, unread


# --- other runners' declared tests

_SRC_DIR_RE = re.compile(r"\bsrcDirs?\b(.*)")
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


def _gradle_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The files under source directories a build declares for a test set (named `*test*`
    or a declared suite; `commonMain`, `debug` are not), and whether some directory is not
    a literal."""
    text = re.sub(r"(?m)^\s*//.*$", "", _source(root, rel) or "")
    if "sourceSets" not in text:
        return set(), False
    found: set[str] = set()
    unsure = False
    suites = _suite_names(text)
    for m in _SRC_DIR_RE.finditer(text):
        start = text.rfind("\n", 0, m.start()) + 1
        line, prefix = text[start : m.end()], text[start : m.start()]
        names = [a or b or c for a, b, c in _BLOCK_RE.findall(text[: m.start()])]
        owner = next((n for n in reversed(names) if n not in _NOT_SET_NAMES), "")
        if re.search(r"\bmain\b|\bresources\b", line):
            continue
        if not (owner in suites or "test" in f"{owner} {prefix}".lower()):
            continue
        dirs = [s[1] for s in _STRING_RE.findall(m[1])]
        unsure |= not dirs or any("$" in d for d in dirs)
        for d in dirs:
            base = _JsConfig.join(posixpath.dirname(rel), d)
            found |= {f for f in files if f.startswith(f"{base}/")}
    return found, unsure


def _cargo_patterns(rel: str, root: Any) -> set[str]:
    """The files `[[test]] path` names as integration test targets."""
    try:
        targets = tomllib.loads(_source(root, rel) or "").get("test")
    except (ValueError, RecursionError):
        return set()
    return {
        _JsConfig.join(posixpath.dirname(rel), t["path"])
        for t in (targets if isinstance(targets, list) else ())
        if isinstance(t, dict) and isinstance(t.get("path"), str)
    }


def _php_patterns(rel: str, root: Any, files: list[str]) -> set[str]:
    """The test files of PHPUnit `<directory suffix="...">` and testsuite `<file>` entries."""
    found: set[str] = set()
    text = _source(root, rel) or ""
    # `<file>` and `<directory>` outside a testsuite are coverage configuration.
    for suite in re.findall(r"<testsuite\b[^>]*>(.*?)</testsuite>", text, re.S):
        for name in re.findall(r"<file\b[^>]*>\s*([^<]*?)\s*</file>", suite):
            found.add(_JsConfig.join(posixpath.dirname(rel), name))
        for attrs, folder in re.findall(r"<directory\b([^>]*)>\s*([^<]*?)\s*</directory>", suite):
            if m := re.search(r"""\bsuffix\s*=\s*["']([^"']+)""", attrs):
                base = _JsConfig.join(posixpath.dirname(rel), folder)
                found |= {f for f in files if _under(f, base) and f.endswith(m[1])}
    return found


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
            matched = _jest_pattern(config.base, kind, entry, sources)
            complete &= matched is not None
            found |= matched or set()
    found = {f for f in found if _JS_TEST_CALL_RE.search(_source(root, f) or "")}
    return found, complete and bool(found)


def custom_tests(spans: Any, root: Any) -> tuple[set[str], list[str]]:
    """Files the runner configs' own patterns call tests, and why some may be missed."""
    files = [f for f in _repo_files(root) if "node_modules" not in f.split("/")]
    found: set[str] = set()
    unsure: list[str] = []
    gradle: list[str] = []
    for rel in files:
        name = posixpath.basename(rel)
        if name in _PHPUNIT_CONFIGS:
            found |= _php_patterns(rel, root, files)
        elif name == "Cargo.toml":
            found |= _cargo_patterns(rel, root)
        elif name in ("build.gradle", "build.gradle.kts"):
            matched, unread = _gradle_patterns(rel, root, files)
            found |= matched
            if unread:
                gradle.append(rel)
        elif name == "package.json" or _RUNNER_CONFIG_RE.fullmatch(name):
            matched, unread = _js_patterns(rel, root, files)
            found |= matched | js_named_tests(rel, root, files)[0]
            if unread:
                unsure.append(rel)
            if name == "package.json":
                matched, args = _script_patterns(rel, root, files)
                found |= matched
                unsure += args
    reasons = []
    for named, exts, what in (
        (unsure, _JS_SOURCE_EXTS, "test patterns"),
        (gradle, (".java", ".kt", ".groovy", ".scala"), "source set directories"),
    ):
        if named and any(p.endswith(exts) for p in spans):
            reasons.append(
                f"{', '.join(named[:5])} sets {what} that could not be applied, so tests "
                "it names may be missing"
            )
    return found, reasons
