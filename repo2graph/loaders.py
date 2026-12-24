"""Which tests can load a file at all.

A step the walk cannot follow (a function held as a value, a framework's call) can only have
cost a test that loads the file it is in. Where every such test is selected anyway, the step
cost nothing, and the selection is not incomplete because of it. This errs towards "may load":
a file whose imports cannot be told loads everything."""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import cached_property

from .graphdiff import _JS_ALIAS_RE, _JS_SOURCE_EXTS, _source, _TestWalk
from .runner_config import _NODE_BUILTINS, _declared_packages, _load_json, _resolve

_JS_EXTS = (*_JS_SOURCE_EXTS, ".vue", ".svelte")
_PY_EXTS = (".py", ".pyi")
#: A file of another language may be loaded in ways not known here.
_KNOWN_EXTS = (*_PY_EXTS, ".go", *_JS_EXTS)
#: Code that loads a module by a name it computes.
_PY_COMPUTED_RE = re.compile(
    r"\b(?:import_module|__import__|run_module|run_path|spec_from_file_location)\(\s*(?!['\"])"
    r"|\b(?:exec|entry_points)\("
)
_JS_COMPUTED_RE = re.compile(
    r"\b(?:require|import)\(\s*(?!['\"])[^)\s]|\bimport\.meta\.glob|\brequire\.context\b"
)
_JS_TEST_RE = re.compile(r"\b(?:describe|it|test|suite)(?:\.\w+)*\(")
_JS_METHOD_CALL_RE = re.compile(r"\.\s*([A-Za-z_$][\w$]*)\s*(?:<[^<>()\n]*>)?\(")
_PY_STRING_RE = re.compile(r"['\"](\.?\w+(?:[./:]\w+)*)['\"]")
_JS_PATH_RE = re.compile(r"['\"`](\.{1,2}/[^'\"`\n$*]+)['\"`]")
#: Django loads the apps and URL modules its settings list, for tests that import none of them.
_DJANGO_RE = re.compile(r"\b(?:INSTALLED_APPS|ROOT_URLCONF|urlpatterns)\b")
#: Where a package may name itself a pytest plugin (`pytest11`), loaded for every test.
_PACKAGING = ("pyproject.toml", "setup.cfg", "setup.py")
_ASSET_RE = re.compile(
    r"\.(?:json5?|css|s[ac]ss|less|svg|png|jpe?g|gif|html?|graphql|gql|md|txt|ya?ml|wasm|node)$"
)


class Loaders:
    """The tests that may load a file, in Python, Go and JavaScript/TypeScript."""

    def __init__(self, walk: _TestWalk, edited: Iterable[str]) -> None:
        self.walk = walk
        self.edited = frozenset(p.replace("\\", "/") for p in edited)
        nodes = walk.index.nodes.values()
        self.files = {
            str(n.get("path") or "").replace("\\", "/") for n in nodes if n.get("type") == "file"
        }

    def missed(self, files: Iterable[str]) -> bool:
        """Whether a test left out may load one of `files` and an edited file."""
        if self.left is None:
            return True
        found = self._loading(frozenset(files)) if self.left else frozenset()
        return found is None or bool(found & self.left)

    def left_out(self, tests: set[str]) -> bool:
        """Whether one of `tests` is left out and may load an edited file."""
        return bool(tests - self.walk.tests if self.left is None else tests & self.left)

    @property
    def left(self) -> frozenset[str] | None:
        """The tests left out that may load an edited file; None where that cannot be told."""
        return None if self._reaching is None else self._reaching - self.walk.tests

    @cached_property
    def _reaching(self) -> frozenset[str] | None:
        root = self.walk.root
        plugin = any("pytest11" in (_source(root, f) or "") for f in _PACKAGING)
        return None if root is None or plugin else self._loading(self.edited)

    def callers(self) -> set[str]:
        """The JS/TS tests left out that call a reached function by its name and may load it.
        A test's body is a callback, no symbol of the graph, so no edge holds its calls: only
        its imports lead to it, and `builder.build().addError()` needs none of `addError`'s."""
        walk, called = self.walk, {}
        for t in self.left if self.left is not None else self.tests - self.walk.tests:
            if t.endswith(_JS_EXTS):
                called[t] = frozenset(_JS_METHOD_CALL_RE.findall(_source(walk.root, t) or ""))
        said = frozenset().union(*called.values())
        reached: dict[str, set[str]] = defaultdict(set)  # name -> the files of such functions
        for nid in walk.visited:
            kind = (walk.index.store.node(nid) or {}).get("kind")
            if kind in ("function", "method") and (name := walk._name(nid)) in said:
                if (path := walk._path_of(nid)).endswith(_JS_EXTS) and not walk._test_like(path):
                    reached[name].add(path)
        out: set[str] = set()
        for name, paths in reached.items():
            loading = self._loading(frozenset(paths))
            out |= {t for t in called if name in called[t] and (loading is None or t in loading)}
        return out

    @cached_property
    def tests(self) -> frozenset[str]:
        """What a runner starts, by itself or as doc tests."""
        walk = self.walk
        return frozenset(
            f
            for f in self.files | walk.docs
            if walk.collects(f)
            or f in walk.docs
            or walk.doctests(f)
            or (f.endswith(_JS_EXTS) and "import.meta.vitest" in (_source(walk.root, f) or ""))
        )

    def _loading(self, files: frozenset[str]) -> frozenset[str] | None:
        """The tests that may load one of `files`; None where that cannot be told."""
        if not all(f.endswith(_KNOWN_EXTS) and "__mocks__/" not in f for f in files):
            return None
        importers, anything, nearby = self._imports
        seen = {*files, *anything}
        seen |= {f for f in nearby if any(p.startswith(_folder(f)) for p in files)}
        queue = [*seen]
        while queue:
            f = queue.pop()
            if f in self.walk.config_loaded:
                return self.tests
            more = set(importers.get(f, ()))
            if posixpath.basename(f) in ("__init__.py", "conftest.py"):
                # Runs before any module, or any test, below its folder.
                more |= {p for p in self.files if p.endswith(_PY_EXTS) and p.startswith(_folder(f))}
            elif f.endswith(".go"):
                more |= self._go_packages[_folder(f)]
            queue += more - seen
            seen |= more
        return self.tests & seen

    @cached_property
    def _go_packages(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for f in self.files:
            if f.endswith(".go"):
                out[_folder(f)].add(f)
        return out

    @cached_property
    def _imports(self) -> tuple[dict[str, set[str]], set[str], set[str]]:
        """(file -> the files that load it, those that may load anything, those that may load
        anything in their own folder)."""
        walk = self.walk
        importers: dict[str, set[str]] = defaultdict(set)
        anything = set(walk.starts_unknown | walk.docs)
        nearby: set[str] = set()
        importing: set[str] = set()
        for dst, edges in walk.reverse_edges.items():
            for e in edges:
                if e.get("type") != "IMPORTS":
                    continue
                src = str(e.get("src") or "").removeprefix("file:")
                importing.add(src)
                if dst.startswith("file:"):
                    importers[dst[5:]].add(src)
                elif (named := self._unresolved(src, str(e.get("target") or ""))) is None:
                    anything.add(src)
                else:
                    for f in named:
                        importers[f].add(src)
        for f in self.files:
            test = walk._test_like(f)
            if (text := _source(walk.root, f)) is None:
                anything.add(f)
                continue
            if f.endswith(_PY_EXTS):
                computed = bool(_PY_COMPUTED_RE.search(text))
                if _DJANGO_RE.search(text):
                    anything |= {t for t in self.tests if t.endswith(".py")}
                for name in set(_PY_STRING_RE.findall(text)):
                    if test or "." in name:
                        for target in self._python_files(re.split(r"[./:]", name)):
                            importers[target].add(f)
            elif f.endswith(_JS_EXTS):
                computed = bool(_JS_COMPUTED_RE.search(text))
                for path in set(_JS_PATH_RE.findall(text)):
                    if found := _resolve(path, [posixpath.dirname(f)], self.files, True):
                        importers[found].add(f)
                if f not in importing and _JS_TEST_RE.search(text):
                    # Its page or its bundle loads the code.
                    anything.add(f)
            else:
                continue
            if computed:
                (anything if test else nearby).add(f)
        return importers, anything, nearby

    def _unresolved(self, src: str, target: str) -> Iterable[str] | None:
        """The files an import the graph did not resolve may name; None if any."""
        if src.endswith(_PY_EXTS):
            return self._python_files(target.lstrip(".").split("."))
        if src.endswith(".go"):
            parts = target.split("/")
            tails = ("/".join(parts[i:]) + "/" for i in range(len(parts)))
            return next((self._go_packages[t] for t in tails if t in self._go_packages), ())
        if not src.endswith(_JS_EXTS) or _ASSET_RE.search(target):
            return ()
        if target.startswith("."):
            return None  # a build's output, or a file not indexed
        parts = target.split("/")
        package = "/".join(parts[: 2 if target.startswith("@") else 1])
        if package in self._own_packages:
            return {f for f in self.files if f.startswith(self._own_packages[package])}
        if ":" in target or target in _NODE_BUILTINS or package in self._declared:
            return ()
        alias = _JS_ALIAS_RE.match(target)
        found = self._by_tail["js"].get(_js_stem(alias[2] if alias else target))
        return found or (None if alias else ())

    def _python_files(self, parts: list[str]) -> Iterable[str]:
        """The files a dotted name may mean: `pkg.mod.attr` is `pkg/mod.py`."""
        tails = ("/".join(parts[:n]) for n in range(len(parts), 0, -1))
        return next((self._by_tail["py"][t] for t in tails if t in self._by_tail["py"]), ())

    @cached_property
    def _by_tail(self) -> dict[str, dict[str, set[str]]]:
        """Per language, the end of a module's path, however long -> its files."""
        out: dict[str, dict[str, set[str]]] = {"py": defaultdict(set), "js": defaultdict(set)}
        for f in self.files:
            if f.endswith(_PY_EXTS):
                kind, stem = "py", re.sub(r"/(?:__init__|__main__)$", "", f.rpartition(".")[0])
            elif f.endswith(_JS_EXTS):
                kind, stem = "js", _js_stem(f)
            else:
                continue
            for tail in _tails(stem):
                out[kind][tail].add(f)
        return out

    @cached_property
    def _package_files(self) -> list[str]:
        folders = {posixpath.dirname(f) for f in self.files}
        folders |= {t for d in folders for t in _parents(d)}
        return [posixpath.join(d, "package.json") for d in sorted(folders)]

    @cached_property
    def _declared(self) -> set[str]:
        return _declared_packages(self._package_files, self.walk.root)

    @cached_property
    def _own_packages(self) -> dict[str, str]:
        """The name of each package in the repository -> its folder."""
        named = {
            str(_load_json(self.walk.root, f).get("name") or ""): _folder(f)
            for f in self._package_files
        }
        named.pop("", None)
        return named


def _folder(path: str) -> str:
    """The folder of `path` with its slash, "" at the root: what paths in it start with."""
    return path[: path.rfind("/") + 1]


def _js_stem(path: str) -> str:
    if path.endswith(_JS_EXTS):
        path = path.rpartition(".")[0]
    return path.removesuffix("/index")


def _tails(path: str) -> Iterator[str]:
    parts = path.split("/")
    return ("/".join(parts[i:]) for i in range(len(parts)))


def _parents(folder: str) -> Iterator[str]:
    while folder:
        folder = posixpath.dirname(folder)
        yield folder
