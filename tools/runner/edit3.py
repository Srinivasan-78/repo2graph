p = "repo2graph/runner_config.py"
s = open(p).read()

start = s.index("def _command_tests(")
end = s.index("def _followed_configs(")
s = s[:start] + '''_Matched = set[str] | None  # None: could not be applied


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
        if value.startswith(("{", "[")):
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
        for glob in re.split(r",(?![^{}]*\\})", value):
            glob = glob.strip("'\\"")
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
            return set() if posixpath.basename(config) in _PYTEST_CONFIGS else None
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


''' + s[end:]

s = s.replace('''        matched, args_unread = _command_tests(folder, "pytest", args, root, files)''',
'''        matched, args_unread = _Command(folder, "pytest", args, root, files).tests()''')
s = s.replace('''            matched, args_unread = _command_tests(folder, runner, args, root, files)''',
'''            matched, args_unread = _Command(folder, runner, args, root, files).tests()''')

a = "_GRADLE_INCLUDE_RE = re.compile("
s = s.replace(a, a, 1)
s = s.replace("from .graphdiff import (\n    _JS_SOURCE_EXTS,\n", "from .graphdiff import (\n    _JS_SOURCE_EXTS,\n    _JVM_TEST_SET_RE,\n")
s = s.replace('''    for (what, exts), named in unsure.items():''', '''    for (kind, suffixes), named in unsure.items():''')
s = s.replace('''        if named and any(p.endswith(exts) for p in spans):
            reasons.append(
                f"{', '.join(dict.fromkeys(named[:5]))} sets {_WHAT[what]}, so tests it "''',
'''        if named and any(p.endswith(suffixes) for p in spans):
            reasons.append(
                f"{', '.join(list(dict.fromkeys(named))[:5])} sets {_WHAT[kind]}, so tests it "''')
s = s.replace('''    unsure: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
    for rel in files:
        name = posixpath.basename(rel)
        matched: set[str] = set()
        unread, what, exts = False, "options", _JS_SOURCE_EXTS''', '''    unsure: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
    exts: tuple[str, ...]
    for rel in files:
        name = posixpath.basename(rel)
        matched: set[str] = set()
        unread, what, exts = False, "options", _JS_SOURCE_EXTS''')
open(p, "w").write(s)
