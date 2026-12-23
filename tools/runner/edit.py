import re
p = "repo2graph/runner_config.py"
s = open(p).read()

def sub(old, new, count=1):
    global s
    assert s.count(old) >= 1, old[:60]
    s = s.replace(old, new, count)

def region(start, end, new):
    global s
    i, j = s.index(start), s.index(end)
    s = s[:i] + new + s[j:]

sub("import ast\nimport fnmatch\n", "import ast\nimport configparser\nimport fnmatch\n")
sub("from .imports import _js_stem_cands, _js_uncomment\n",
    "from .imports import _js_stem_cands, _js_uncomment\n"
    "from .runner_options import RUNNER_EXTS, glob_hit, glob_matchers, read_args, safe_regex\n")
sub('_PATH_KEYS = ("modulePaths", "moduleDirectories", "roots")\n',
    '''_PATH_KEYS = ("modulePaths", "moduleDirectories", "roots")
#: Keys naming folders to search or write: a folder there is not a module to load.
_DIR_KEYS = frozenset(
    "roots modulePaths moduleDirectories rootDir testDir root dir srcDir basePath base outDir "
    "publicDir cacheDir cacheDirectory coverageDirectory outputDir".split()
)
''')

# --- nested pytest_plugins (T19) and `-p` from scripts
sub('''    wanted: list[tuple[str, str]] = []  # (module, folder whose tests it serves)
    for folder, args in _addopts(root, files):
        wanted += [(n, folder) for n in _option_values(args, "-p") if not n.startswith("no:")]
''', '''    wanted: list[tuple[str, str]] = []  # (module, folder whose tests it serves)
    for folder, args in _addopts(root, files):
        wanted += [(n, folder) for n in _option_values(args, "-p") if not n.startswith("no:")]
    for folder, runner, args, words in _commands(root, files):
        if runner == "pytest":
            wanted += [(n, folder) for n in _option_values(args, "-p") if not n.startswith("no:")]
        for word in words:
            if word.startswith("PYTEST_PLUGINS="):
                wanted += [(n, folder) for n in word.partition("=")[2].split(",") if n]
''')
sub('''            wanted += [(n, folder) for n in _declared_plugins(_source(root, mod) or "")[0]]
''', '''            src = _source(root, mod) or ""
            if "pytest_plugins" in src:
                names, dynamic = _declared_plugins(src)
                wanted += [(n, folder) for n in names]
                if dynamic:
                    unsure.append(mod)
''')
sub('''    if not unsure:
        return []
    return [
        f"`pytest_plugins` in {', '.join(unsure[:5])}''', '''    if not unsure:
        return []
    unsure = sorted(set(unsure))
    return [
        f"`pytest_plugins` in {', '.join(unsure[:5])}''')

# --- contexts per rootDir / project
sub('''        roots, _ = self.values("rootDir")
        self.base = self.join(self.folder, roots[0]) if roots else self.folder
''', '''        roots, _ = self.values("rootDir")
        if posixpath.basename(rel).startswith(("vite.", "vitest.")):
            roots = roots or self.values("root")[0]
        # One context per `rootDir`: each project of `projects` has its own.
        self.bases = list(dict.fromkeys(self.join(self.folder, r) for r in roots))
        if not self.bases or len(self.bases) > 1 or self.has("projects"):
            self.bases = list(dict.fromkeys([*self.bases, self.folder]))
        self.base = self.bases[0] if len(self.bases) == 1 else self.folder

    def has(self, key: str) -> bool:
        if self.text:
            return re.search(rf"\\b{key}\\b", self.text) is not None
        return next(_json_values(self.data, key), None) is not None

    def unread_projects(self) -> bool:
        """Whether `projects` is built by code, so some project's settings are unseen."""
        m = re.search(r"\\bprojects\\b['\\"]?\\s*(?::\\s*(?![\\[\\s])|(?=[,}]))", self.text)
        if m:
            return True
        return re.search(r"\\bprojects\\b['\\"]?\\s*:\\s*\\[[^\\]]*\\.\\.\\.", self.text) is not None
''')

sub('''    stem = re.split(r"[.-]", name)[0]
    if "node_modules" in rel.split("/"):''', '''    stem = re.split(r"[.-]", name)[0]
    if "node_modules" in rel.split("/"):''')

# --- setup files per context
start = s.index("        for key in _SETUP_KEYS:\n            entries, dynamic")
end = s.index("    selected = False\n    for n in index.nodes.values():")
s = s[:start] + '''        if c.unread_projects():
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
                    if _loads_change(found, imports, changed, reached):
                        projects.add(base)
                if not matched and local:  # else a package: `jest-extended/all`
                    unsure.append(c.rel)
''' + s[end:]

# --- literals a config references
sub('''_RUNNER_CONFIG_RE = re.compile(
    r"(?:jest|vitest|vite|playwright|cypress)\\.(?:config|workspace)\\.[\\w.]+"
    r"|\\.mocharc(?:\\.\\w+)?|karma\\.conf\\.\\w+"
)''', '''_RUNNER_CONFIG_RE = re.compile(
    r"(?:jest|vitest|vite|playwright|cypress|ava)\\.(?:config|workspace)\\.[\\w.]+"
    r"|\\.mocharc(?:\\.\\w+)?|karma\\.conf\\.\\w+|cypress\\.json"
)''')
sub('_NOT_LOADED_RE = re.compile(rf"\\b(?:{\'|\'.join(sorted(_NOT_LOADED_KEYS))})\\b[\'\\"]?\\s*:\\s*")\n',
    '''

def _keys_re(keys: frozenset[str]) -> re.Pattern[str]:
    return re.compile(rf"\\b(?:{'|'.join(sorted(keys))})\\b['\\"]?\\s*:\\s*")


_NOT_LOADED_RE = _keys_re(_NOT_LOADED_KEYS)
_NOT_MODULE_RE = _keys_re(_NOT_LOADED_KEYS | _DIR_KEYS)
''')
sub('_PHP_BOOTSTRAP_RE = re.compile(r"""\\bbootstrap\\s*=\\s*["\']([^"\']+)["\']""")\n',
    '''_PHP_BOOTSTRAP_RE = re.compile(
    r"""\\b(?:bootstrap|file)\\s*=\\s*["']([^"'<>]+)["']"""
    r"""|name\\s*=\\s*["']auto_prepend_file["']\\s+value\\s*=\\s*["']([^"'<>]+)["']"""
)
_PHP_EXTENSION_RE = re.compile(r"""<bootstrap\\s+class\\s*=\\s*["']([\\w\\\\]+)["']""")
''')
sub('''def _drop_values(text: str) -> str:
    """`text` without the values of `_NOT_LOADED_KEYS`, whole bracketed blocks included."""
    out, last = [], 0
    for m in _NOT_LOADED_RE.finditer(text):''', '''def _drop_values(text: str, keys: re.Pattern[str] = _NOT_LOADED_RE) -> str:
    """`text` without the values of `keys`, whole bracketed blocks included."""
    out, last = [], 0
    for m in keys.finditer(text):''')
sub('''def _strings(data: Any) -> Iterator[str]:''', '''def _strings(data: Any, skip: frozenset[str] = _NOT_LOADED_KEYS) -> Iterator[str]:''')
sub('''            stack.extend(reversed([v for k, v in node.items() if k not in _NOT_LOADED_KEYS]))''',
    '''            stack.extend(reversed([v for k, v in node.items() if k not in skip]))''')

# --- commands
start = s.index("_RUNNERS = {\"mocha\": \"mocha\"")
end = s.index("#: Words that run the command after them.")
s = s[:start] + '''_RUNNERS = {"mocha": "mocha", "_mocha": "mocha", "ts-mocha": "mocha", "electron-mocha": "mocha"}
_RUNNERS |= {r: r for r in ("jest", "vitest", "playwright", "cypress", "karma", "ava")}
_RUNNERS |= {"pytest": "pytest", "py.test": "pytest", "phpunit": "phpunit", "rspec": "rspec"}
#: The subcommands that run tests; `playwright install` and the like do not.
_SUBCOMMANDS = {
    "playwright": ("test",),
    "cypress": ("run", "open"),
    "karma": ("start", "run"),
    "vitest": ("run", "watch", "dev", "related", "list", "bench"),
}
''' + s[end:]
sub('''    "cover node ts-node tsx babel-node time xvfb-run xvfb-maybe".split()''',
    '''    "cover node ts-node tsx babel-node time xvfb-run xvfb-maybe python python3 coverage run uv "
    "poetry pipenv pdm hatch bundle php composer".split()''')

start = s.index("def _runner_of(words")
end = s.index("def _package_refs(root")
s = s[:start] + '''def _runner_of(words: list[str]) -> tuple[str, list[str]]:
    """(runner, its arguments) when a runner is the command word, past env assignments and
    wrappers; a runner named elsewhere (`eslint --env mocha`) is not run.

    shortcut: a wrapper not in `_WRAPPERS` hides its runner; add it there."""
    wrapped = flagged = False
    for i, word in enumerate(words):
        stem = re.sub(r"\\.(?:[cm]?js|cmd|phar)$", "", posixpath.basename(word))
        rest = words[i + 1 :]
        if re.match(r"\\w+=", word):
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
            if re.search(r"\\b(?:jest|vitest|mocha)\\b", command):
                yield "", [command], []
            continue
        for words in segments:
            runner, args = _runner_of(words)
            if runner:
                yield runner, args, words
                for word in words[: len(words) - len(args)]:
                    if word.startswith("PYTEST_ADDOPTS="):
                        yield "pytest", _addopts_args(word.partition("=")[2]), []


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
            joined = cp[section].get("commands_pre", "") + "\\n" + cp[section].get("commands", "")
            out += joined.replace("\\\\\\n", " ").split("\\n")
    return [re.sub(r"\\{[^{}]*\\}", "", line).strip().removeprefix("- ") for line in out]


def _commands(root: Any, files: list[str]) -> Iterator[tuple[str, str, list[str], list[str]]]:
    """(folder, runner, arguments, all words) of every test command the repo writes down:
    package.json and composer.json scripts, tox.ini, `mocha.opts` and `.rspec`.

    shortcut: Makefiles, shell scripts and CI workflows are not read."""
    for rel in files:
        name = posixpath.basename(rel)
        folder = posixpath.dirname(rel)
        if "node_modules" in rel.split("/"):
            continue
        if name in ("package.json", "composer.json"):
            scripts = _load_json(root, rel).get("scripts")
            lines = list(_strings(scripts if isinstance(scripts, dict) else {}, frozenset()))
        elif name == "tox.ini":
            lines = _tox_lines(_source(root, rel) or "")
        elif name in (".rspec", "mocha.opts"):
            words = (_source(root, rel) or "").split()
            if name == "mocha.opts":
                folder = posixpath.dirname(folder)
            yield folder, name.lstrip(".").removesuffix(".opts"), words, words
            continue
        else:
            continue
        for runner, args, words in _script_commands(lines):
            yield folder, runner, args, words


''' + s[end:]

# --- references
start = s.index("def _package_refs(root")
end = s.index("def _angular_refs(root")
s = s[:start] + '''def _package_refs(root: Any, rel: str) -> tuple[list[str], list[str]]:
    """(words, folders named by `--rootDir` and the like) of a package.json's or
    composer.json's test settings and commands."""
    data = _load_json(root, rel)
    out = list(_strings([data.get("jest"), data.get("mocha"), data.get("ava")], _SKIP_DIRS))
    bases: list[str] = []
    for _, runner, args, words in _commands(root, [rel]):
        out += [part for word in words for part in re.split(r"[\\s=]+", word)]
        if runner in OPTIONS:
            bases += [v for kind, _, v in read_args(runner, args) if kind == "base"]
    if "react-scripts" in _declared_packages([rel], root):  # CRA's setup file, no config
        out += [f"src/setupTests.{e}" for e in ("js", "ts", "jsx", "tsx")]
    return out, bases


''' + s[end:]
sub("_PHPUNIT_CONFIGS = (\"phpunit.xml\", \"phpunit.xml.dist\", \"phpunit.dist.xml\")\n",
    "_PHPUNIT_CONFIGS = (\"phpunit.xml\", \"phpunit.xml.dist\", \"phpunit.dist.xml\")\n"
    "_SKIP_DIRS = _NOT_LOADED_KEYS | _DIR_KEYS\n")

start = s.index("def _js_literals(root")
end = s.index("def _angular_entries(files")
s = s[:start] + '''def _js_literals(root: Any, rel: str) -> tuple[list[str], set[str], list[str]]:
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


def _resolve(
    literal: str, starts: list[str], files: set[str], index: bool = False
) -> str | None:
    """The repo file a config literal names: as written, with a JS extension, or, where
    `index` allows and the literal is spelled as a path, the index of that folder."""
    if not literal or any(c in literal for c in "*\\n$"):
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
    rel: str, root: Any, files: set[str], ordered: list[str], followed: bool = False
) -> tuple[str, tuple[str, ...], set[str]]:
    """(scope folder, test extensions, referenced files) of one config; no files if none.
    `followed`: a command names it as its runner's config."""
    name = posixpath.basename(rel)
    folder = posixpath.dirname(rel)
    bases = [folder]
    literals: list[str] = []
    modules: set[str] | None = None  # literals that may name a folder's index
    found: set[str] = set()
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
    elif name in ("package.json", "composer.json"):
        literals, named = _package_refs(root, rel)
        bases += [_JsConfig.join(folder, b) for b in named]
        if name == "composer.json":
            exts = (".php",)
    elif name == "angular.json":
        literals = _angular_refs(root, rel)
    elif followed or _RUNNER_CONFIG_RE.fullmatch(name):
        literals, modules, rootdirs = _js_literals(root, rel)
        bases += rootdirs
    for x in literals:
        ok = x in modules if modules is not None else x.startswith(".")
        if f := _resolve(x, bases, files, ok):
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
        stems = [_JsConfig.join(folder, f"cypress/support/{s}") for s in ("e2e", "component", "index")]
        for entry in files:
            if entry.rsplit(".", 1)[0] in stems and entry.endswith(_JS_SOURCE_EXTS):
                yield entry, folder


''' + s[end:]
sub('''    hits: list[tuple[str, str, tuple[str, ...], set[str]]] = []
    for rel in own:
        folder, exts, refs = _config_refs(rel, root, listed, own)''', '''    hits: list[tuple[str, str, tuple[str, ...], set[str]]] = []
    followed = set(_followed_configs(own, root))
    for rel in own:
        folder, exts, refs = _config_refs(rel, root, listed, own, rel in followed)''')
sub('''    for entry, folder in _angular_entries(own, root):''', '''    for entry, folder in [*_angular_entries(own, root), *_cypress_entries(own, root)]:''')

# --- patterns
start = s.index("def _glob_re(glob")
end = s.index("# --- other runners' declared tests")
s = s[:start] + '''def _runner_of_config(rel: str) -> str:
    """The runner a config file's name says it is for; "" for none."""
    name = posixpath.basename(rel)
    if name.startswith(".mocharc"):
        return "mocha"
    if name.startswith("karma.conf."):
        return "karma"
    stem = re.split(r"[.-]", name)[0]
    return stem if stem in ("jest", "vitest", "vite", "playwright", "cypress", "ava") else ""


def _config_patterns(
    runner: str, rel: str, root: Any, files: list[str]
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
        workspace = ".workspace." in name or config.has("projects")
        if workspace or config.rel != name:
            unsure |= re.search(r"\\binclude(?:Source)?\\b['\\"]?\\s*:", config.text) is not None
    found: set[str] = set()
    bases = config.bases if config else [folder]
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
                    base = _JsConfig.join(folder, "cypress/integration")
                elif runner == "karma" and config is not None:
                    base = _JsConfig.join(folder, next(iter(config.values("basePath")[0]), "."))
                matched = _apply_glob(base, entry.removeprefix("./"), sources)
                if runner == "karma" and matched:  # its `files` list the sources too
                    matched = {f for f in matched if _SPEC_CALL_RE.search(_source(root, f) or "")}
            unsure |= matched is None
            found |= matched or set()
    return found, unsure


_SPEC_CALL_RE = re.compile(r"(?m)^[ \\t]*(?:describe|it|test|suite)\\s*\\(")


def _apply_glob(base: str, glob: str, sources: list[str]) -> set[str] | None:
    """The `sources` a glob (or folder) under `base` names; None if it cannot be applied."""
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


def _script_path(runner: str, folder: str, value: str, sources: list[str]) -> set[str] | None:
    """The test files a positional argument names; None when it cannot be told."""
    value = value.removeprefix("./").partition("::")[0]
    if "$" in value:
        return None
    named = _JsConfig.join(folder, value)
    if named in sources:
        return {named}
    if runner not in ("mocha", "ava", "node", "cypress"):
        return set()  # a filter on, or a folder of, what the patterns already collect
    if any(c in value for c in "*?{"):
        return _apply_glob(folder, value, sources) or None
    found = {f for f in sources if _under(f, named)}
    if not found and ("/" in value or value.endswith(_JS_SOURCE_EXTS)):
        return None
    return found


def _jest_pattern(base: str, key: str, value: str, sources: list[str]) -> set[str] | None:
    if key == "testRegex":
        rx = safe_regex(value)
        if rx is None:
            return None
        return {f for f in sources if _under(f, base) and len(f) < 300 and rx.search(f"/{f}")}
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


def _command_tests(
    folder: str, runner: str, words: list[str], root: Any, files: list[str]
) -> tuple[set[str], list[str]]:
    """The test files one command's arguments name, and the arguments not applied."""
    listed = set(files)
    sources = _runner_sources(runner, files)
    args = list(read_args(runner, words))
    bases = [_JsConfig.join(folder, v) for kind, _, v in args if kind == "base"] or [folder]
    found: set[str] = set()
    unread: list[str] = []
    positional = [v for kind, _, v in args if kind == "path"]
    if runner == "unittest" and positional[:1] == ["discover"]:
        start, pattern = (positional[1:] + ["", ""])[:2]
        args = [a for a in args if a[0] != "path"]
        bases = [_JsConfig.join(folder, start)] if start else bases
        args += [("glob", "-p", pattern)] if pattern else []
    for kind, flag, value in args:
        matched: set[str] | None = set()
        if kind in ("lost", "affects"):
            matched = None
            value = flag
        elif kind == "load":
            local = value.startswith(("./", "../", "<rootDir>")) and "node_modules" not in value
            if value.startswith(("{", "[")) or (
                local and not _resolve(value, [folder, *bases], listed, True)
            ):
                matched = None
        elif kind == "config" or (kind == "path" and runner == "karma"):
            if kind == "path" and value in _SUBCOMMANDS["karma"]:
                continue
            config = _config_file(folder, value, listed)
            if config is None:
                matched = None if value not in ("/dev/null", "NONE") else set()
            elif runner == "pytest":
                if posixpath.basename(config) not in _PYTEST_CONFIGS:
                    matched = None
            elif runner == "rspec":
                nested = (_source(root, config) or "").split()
                matched, more = _command_tests(
                    folder, runner, [w for w in nested if w != "-O"], root, files
                )
                unread += more
            elif runner == "phpunit":
                matched = _php_patterns(config, root, files)
            else:
                matched, unsure = _config_patterns(runner, config, root, files)
                matched |= found
                if unsure:
                    unread.append(f"`{value}`")
        elif kind == "path":
            if value in _SUBCOMMANDS.get(runner, ()) or "{" in value and runner == "pytest":
                continue
            matched = set()
            for base in bases:
                part = _script_path(runner, base, value, sources)
                matched = None if part is None else (matched or set()) | part
                if part is None:
                    break
        elif kind in ("testMatch", "testRegex"):
            for base in bases:
                part = _jest_pattern(base, kind, value, sources)
                matched = None if part is None or matched is None else matched | part
        elif kind == "glob":  # rspec `--pattern`, unittest `-p`
            for glob in re.split(r",(?![^{}]*\\})", value):
                glob = glob.strip("'\\"")
                if runner == "unittest":
                    glob = f"**/{glob}"
                for base in bases if runner == "unittest" else [folder]:
                    part = _apply_glob(base, glob, sources)
                    matched = None if part is None or matched is None else matched | part
        elif kind == "override":
            if value.partition("=")[0] == "usefixtures":
                matched = None
        if matched is None:
            unread.append(f"`{value or flag}`")
        found |= matched or set()
    return found, unread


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
    for rel in files:
        if _is_js_config(rel) and posixpath.basename(rel) != "package.json":
            config = _JsConfig(rel, root)
            for entry in config.values("projects")[0] + config.values("preset")[0]:
                path = _JsConfig.join(config.folder, entry.replace("<rootDir>", "."))
                for cand in (path, *_js_stem_cands(path, "")):
                    if cand in listed and cand.startswith(path):
                        yield cand
                        break


''' + s[end:]
open(p, "w").write(s)
