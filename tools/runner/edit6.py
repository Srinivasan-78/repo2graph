def edit(p, pairs):
    s = open(p).read()
    for a, b in pairs:
        assert a in s, a[:70]
        s = s.replace(a, b, 1)
    open(p, "w").write(s)
edit("repo2graph/runner_config.py", [
    ('''        workspace = ".workspace." in name or config.has("projects")
        if workspace or config.rel != name:''', '''        # A `vite(st).config.*` above the change is flagged by `_custom_js_matchers`.
        workspace = ".workspace." in name or config.has("projects")
        if workspace or not name.startswith(("vite.config.", "vitest.config.")):'''),
    ('''        rx = safe_regex(value)
        if rx is None:
            return None
        return {f for f in sources if _under(f, base) and len(f) < 300 and rx.search(f"/{f}")}''',
     '''        rx = safe_regex(value)
        under = [f for f in sources if _under(f, base)]
        if rx is None or any(len(f) > _MAX_MATCHED_PATH for f in under):
            return None
        return {f for f in under if rx.search(f"/{f}")}'''),
    ('def _jest_pattern(', '''#: The longest path a repository's regex is run on: its cost grows with the cube of it.
_MAX_MATCHED_PATH = 300


def _jest_pattern('''),
])
s = open("repo2graph/runner_config.py").read()
i = s.index("_GRADLE_INCLUDE_RE = re.compile(")
j = s.index("_JVM_EXTS = (", i)
s = s[:i] + '''_GRADLE_INCLUDE_RE = re.compile(
    r"""\\b(?:include|includes|setIncludes)\\b[ \\t=(+]*(?:\\[|listOf\\(|setOf\\()?"""
    r"""((?:["'][^"'\\n]*["'][ \\t]*,?[ \\t]*)+)"""
)
''' + s[j:]
a = 'text = re.sub(r"(?s)<!--.*?-->", "", _source(root, rel) or "")'
assert a in s
s = s.replace(a, 'text = re.sub(r"<!--(?:[^-]|-(?!->))*(?:-->|\\Z)", "", _source(root, rel) or "")')
open("repo2graph/runner_config.py", "w").write(s)
edit("repo2graph/runner_options.py", [
    ('tests={"--doctest-glob": "", "-o": "override", "--override-ini": "override"},', 'tests={"--doctest-glob": "skip", "-o": "override", "--override-ini": "override"},'),
    ('"--snapshotResolver --snapshotSerializers --reporters --watchPlugins --prettierPath",', '"--snapshotResolver --snapshotSerializers --reporters --watchPlugins --prettierPath",'),
    ('"--watchPathIgnorePatterns",', '"--watchPathIgnorePatterns --testEnvironmentOptions --globals",'),
    ('''        affects="--projects --transform --moduleNameMapper --modulePaths --moduleDirectories "
        "--testEnvironmentOptions --globals --haste",''', '''        affects="--projects --transform --moduleNameMapper --modulePaths --moduleDirectories "
        "--haste",'''),
])
edit("tests/test_cr14_runner.py", [
    ('if kind not in ("", "skip", "override") and flag != "--doctest-glob"', 'if kind not in ("", "skip", "override")'),
])
edit("tests/test_cr6_typed.py", [
    ("runner_config._js_patterns(name, tmp_path, names)", 'runner_config._config_patterns("jest", name, tmp_path, names)'),
])
