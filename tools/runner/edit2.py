p = "repo2graph/runner_config.py"
s = open(p).read()

def sub(old, new, count=1):
    global s
    assert s.count(old) >= 1, old[:60]
    s = s.replace(old, new, count)

sub("from .runner_options import RUNNER_EXTS, glob_hit, glob_matchers, read_args, safe_regex\n",
    "from .runner_options import (\n    OPTIONS,\n    RUNNER_EXTS,\n    glob_hit,\n    glob_matchers,\n    read_args,\n    safe_regex,\n)\n")

# gradle: test-task include patterns
sub('''    text = re.sub(r"(?m)^\\s*//.*$", "", _source(root, rel) or "")
    if "sourceSets" not in text:
        return set(), False
    found: set[str] = set()
    unsure = False
''', '''    text = re.sub(r"(?m)^\\s*//.*$", "", _source(root, rel) or "")
    found, unsure = _class_patterns(
        [s[1] for m in _GRADLE_INCLUDE_RE.finditer(text) for s in _STRING_RE.findall(m[1])],
        posixpath.dirname(rel),
        files,
    )
    if "sourceSets" not in text:
        return found, unsure
''')

start = s.index("def _cargo_patterns(rel")
end = s.index("def _karma_globals(")
s = s[:start] + '''_GRADLE_INCLUDE_RE = re.compile(
    r"""\\b(?:include|includes|setIncludes)\\b[ \\t]*[=(+]*[ \\t]*(?:\\[|listOf\\(|setOf\\()?"""
    r"""((?:[ \\t]*["'][^"'\\n]*["'][ \\t]*,?)+)"""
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
    text = re.sub(r"(?s)<!--.*?-->", "", _source(root, rel) or "")
    folder = posixpath.dirname(rel)
    globs: list[str] = []
    unsure = False
    folders: list[str] = []
    for part in text.split("<plugin>")[1:]:
        block = part.split("</plugin>")[0]
        if re.search(r"<artifactId>\\s*maven-(?:surefire|failsafe)-plugin\\s*<", block):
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
        found |= {f for f in files if f.endswith(_JVM_EXTS) and f.startswith(f"{base}/")}
    return found, unsure or unread


def _cargo_patterns(rel: str, root: Any) -> set[str]:
    """The files of `[[test]]` targets, and of examples, bins and benches with `test = true`."""
    try:
        data = tomllib.loads(_source(root, rel) or "")
    except (ValueError, RecursionError):
        return set()
    found: set[str] = set()
    for kind, home in (("test", ""), ("example", "examples"), ("bin", "src/bin"), ("bench", "benches")):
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
    for suite in re.findall(r"<testsuite\\b[^>]*>(.*?)</testsuite>", text, re.S):
        for name in re.findall(r"<file\\b[^>]*>\\s*([^<]*?)\\s*</file>", suite):
            found.add(_JsConfig.join(posixpath.dirname(rel), name))
        for attrs, folder in re.findall(r"<directory\\b([^>]*)>\\s*([^<]*?)\\s*</directory>", suite):
            suffix = re.search(r"""\\bsuffix\\s*=\\s*["']([^"']+)""", attrs)
            prefix = re.search(r"""\\bprefix\\s*=\\s*["']([^"']+)""", attrs)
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


_RAKE_RE = re.compile(r"(?:\\.pattern\\s*=|\\.test_files\\s*=)\\s*(.*)")


def _rake_patterns(rel: str, root: Any, files: list[str]) -> tuple[set[str], bool]:
    """The files a Rake test task's `pattern` or `test_files` name."""
    text = re.sub(r"(?m)^\\s*#.*$", "", _source(root, rel) or "")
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


''' + s[end:]

start = s.index("def custom_tests(spans")
s = s[:start] + '''_WHAT = {
    "options": "options or test patterns that could not be applied",
    "gradle": "source set directories or test patterns that could not be applied",
}


def custom_tests(spans: Any, root: Any) -> tuple[set[str], list[str]]:
    """Files the runner configs' own patterns and commands call tests, and why some may
    be missed."""
    files = [f for f in _repo_files(root) if "node_modules" not in f.split("/")]
    found: set[str] = set()
    unsure: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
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
        found |= matched
        if unread:
            unsure[what, exts].append(rel)
    for folder, args in _addopts(root, files):
        matched, args_unread = _command_tests(folder, "pytest", args, root, files)
        found |= matched
        unsure["options", (".py",)] += [f"pytest `addopts` ({a})" for a in args_unread]
    for folder, runner, args, _ in _commands(root, files):
        if not runner:
            unsure["options", _JS_SOURCE_EXTS].append(args[0][:80])
        elif runner in OPTIONS:
            matched, args_unread = _command_tests(folder, runner, args, root, files)
            found |= matched
            where = folder or "."
            unsure["options", RUNNER_EXTS[runner]] += [
                f"the {runner} command in {where} ({a})" for a in args_unread
            ]
    reasons = []
    for (what, exts), named in unsure.items():
        if named and any(p.endswith(exts) for p in spans):
            reasons.append(
                f"{', '.join(dict.fromkeys(named[:5]))} sets {_WHAT[what]}, so tests it "
                "names may be missing"
            )
    return found, reasons
'''
open(p, "w").write(s)
