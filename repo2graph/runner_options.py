"""What each test runner's command-line options do to the tests it runs, and matching a
repository's own test patterns in bounded time.

An option is inert only when it cannot add a test or load code: reporting, timing, and
filters (a narrower run is covered by a wider selection). Every option not listed is
unknown, and an unknown option marks the selection incomplete.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from re import _parser  # type: ignore[attr-defined]
from typing import Any

from .discovery import _glob_walk

_JS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
JS_RUNNERS = ("jest", "vitest", "mocha", "karma", "cypress", "playwright", "ava", "node")
#: The source files a change to which a runner's unread option can matter for.
RUNNER_EXTS: dict[str, tuple[str, ...]] = dict.fromkeys(JS_RUNNERS, _JS) | {
    "pytest": (".py",),
    "unittest": (".py",),
    "phpunit": (".php",),
    "rspec": (".rb",),
}


def _w(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _table(
    bool_: str = "",
    value: str = "",
    load: str = "",
    config: str = "",
    base: str = "",
    affects: str = "",
    tests: dict[str, str] | None = None,
) -> dict[str, str]:
    """flag -> kind: "" takes no value, "skip" an inert value, "load" a module the run
    imports, "config", "base" (the folder patterns are relative to), "affects" (changes
    the tests in a way not applied), else the kind of test pattern its value is."""
    out: dict[str, str] = {}
    for kind, flags in (
        ("", bool_),
        ("skip", value),
        ("load", load),
        ("config", config),
        ("base", base),
        ("affects", affects),
    ):
        out |= dict.fromkeys(flags.split(), kind)
    return out | (tests or {})


#: Node's own options that load a module before the tests.
_NODE_LOAD = "-r --require --import --loader --experimental-loader"

OPTIONS: dict[str, dict[str, str]] = {
    "jest": _table(
        bool_="--all --automock --bail -b --cache --changedFilesWithAncestor --ci --clearCache "
        "--clearMocks --collectCoverage --color --colors --coverage --debug --detectLeaks "
        "--detectOpenHandles --errorOnDeprecated --expand -e --findRelatedTests --forceExit "
        "--help --injectGlobals --json --lastFailed --listTests --logHeapUsage --noStackTrace "
        "--notify --onlyChanged -o --onlyFailures -f --passWithNoTests --randomize "
        "--resetMocks --resetModules --restoreMocks --runInBand -i --runTestsByPath "
        "--showConfig --showSeed --silent --testLocationInResults --updateSnapshot -u "
        "--useStderr --verbose --version -v --watch --watchAll --watchman --workerThreads",
        value="--changedSince --collectCoverageFrom --coverageDirectory "
        "--coveragePathIgnorePatterns --coverageProvider --coverageReporters "
        "--coverageThreshold --fakeTimers --ignoreProjects --maxConcurrency --maxWorkers -w "
        "--moduleFileExtensions --openHandlesTimeout --outputFile --seed --selectProjects "
        "--shard --slowTestThreshold --testFailureExitCode --testNamePattern -t "
        "--testPathIgnorePatterns --testPathPattern --testPathPatterns --testTimeout "
        "--watchPathIgnorePatterns --testEnvironmentOptions --globals",
        load="--env --testEnvironment --filter --setupFiles --setupFilesAfterEnv --globalSetup "
        "--globalTeardown --preset --resolver --runner --testRunner --testSequencer "
        "--snapshotResolver --snapshotSerializers --reporters --watchPlugins --prettierPath",
        config="-c --config",
        base="--rootDir --roots",
        affects="--projects --transform --moduleNameMapper --modulePaths --moduleDirectories "
        "--haste",
        tests={"--testMatch": "testMatch", "--testRegex": "testRegex"},
    ),
    "vitest": _table(
        bool_="--allowOnly --api --bail --browser --changed --clearMocks --clearScreen --color "
        "--coverage --disableConsoleIntercept --dom --expandSnapshotDiff --fileParallelism "
        "--globals --help -h --hideSkippedTests --inspect --inspect-brk --isolate "
        "--logHeapUsage --mockReset --open --passWithNoTests --restoreMocks --run --silent "
        "--threads --typecheck --ui --unstubEnvs --unstubGlobals --update -u --version -v "
        "--watch -w",
        value="--exclude --hookTimeout --maxConcurrency --maxWorkers --minWorkers --mode "
        "--outputFile --pool --project --reporter --retry --shard --slowTestThreshold "
        "--teardownTimeout --testNamePattern -t --testTimeout --cache",
        load="--environment --globalSetup",
        config="-c --config --workspace",
        base="-r --root --dir",
        affects="--alias --typecheck.include --benchmark.include --includeSource --related",
    ),
    "mocha": _table(
        bool_="--allow-uncaught --async-only -A --bail -b --check-leaks --color --colors -c "
        "--delay --diff --dry-run --exit --fail-zero --forbid-only --forbid-pending "
        "--full-trace --growl -G --help -h --inline-diffs --inspect --inspect-brk --invert -i "
        "--list-files --list-interfaces --list-reporters --no-config --parallel -p --recursive "
        "--sort -S --version -V --watch -w --expose-gc --enable-source-maps",
        value="--exclude --extension --fgrep -f --global --grep -g --ignore --jobs -j "
        "--reporter -R --reporter-option --reporter-options -O --retries --slow -s "
        "--timeout -t --watch-files --watch-ignore --node-option -n",
        load=f"{_NODE_LOAD} --file --ui -u",
        config="--config --opts --package",
        tests={"--spec": "path"},
    ),
    "karma": _table(
        bool_="--single-run --no-single-run --auto-watch --no-auto-watch --colors --no-colors "
        "--fail-on-empty-test-suite --fail-on-failing-test-suite --help --version",
        value="--browsers --reporters --log-level --port --grep --report-slower-than "
        "--capture-timeout --concurrency --tags",
        affects="--files",
    ),
    "playwright": _table(
        bool_="--headed --debug --ui --list --pass-with-no-tests --quiet --update-snapshots -u "
        "--forbid-only --fully-parallel -x --last-failed --no-deps --fail-on-flaky-tests "
        "--ignore-snapshots --help",
        value="--grep -g --grep-invert --project --workers -j --reporter --trace --retries "
        "--timeout --max-failures --shard --output --repeat-each --global-timeout --browser "
        "--only-changed --tsconfig --ui-host --ui-port",
        config="-c --config",
        affects="--test-list",
    ),
    "cypress": _table(
        bool_="--headless --headed --record --parallel --e2e --component --quiet --no-exit "
        "--exit --help --auto-cancel-after-failures --no-runner-ui",
        value="--browser -b --key -k --reporter -r --reporter-options -o --tag -t --group "
        "--ci-build-id --env -e --port -p",
        config="--config-file -C",
        base="--project -P",
        affects="--config -c --testing-type",
        tests={"--spec": "path", "-s": "path"},
    ),
    "ava": _table(
        bool_="--fail-fast --tap -t --verbose -v --serial -s --update-snapshots -u --watch -w "
        "--color --no-color --worker-threads --no-worker-threads --reset-cache "
        "--fail-without-assertions --help",
        value="--match -m --concurrency -c --timeout -T",
        config="--config",
        affects="--node-arguments",
    ),
    "node": _table(
        bool_="--test --test-only --test-force-exit --watch --enable-source-maps "
        "--test-update-snapshots --expose-gc --trace-warnings",
        value="--test-name-pattern --test-skip-pattern --test-reporter "
        "--test-reporter-destination --test-concurrency --test-timeout --test-shard "
        "--test-coverage-exclude --test-coverage-include --env-file --env-file-if-exists "
        "--conditions -C",
        load=f"{_NODE_LOAD} --test-global-setup",
    ),
    "pytest": _table(
        bool_="-x --exitfirst -v --verbose -q --quiet -s -l --showlocals --no-showlocals "
        "--strict --strict-markers --strict-config --disable-warnings --disable-pytest-warnings "
        "--no-header --no-summary --lf --last-failed --ff --failed-first --nf --new-first "
        "--sw --stepwise --stepwise-skip --cache-clear --noconftest --trace --pdb "
        "--setup-show --full-trace --runxfail --no-cov --no-cov-on-fail --cov-branch "
        "--doctest-modules --doctest-continue-on-failure --doctest-ignore-import-errors "
        "--continue-on-collection-errors --collect-only --co --instafail --forked --flake8 "
        "--mypy --black --ruff --pylint --isort --benchmark-only --benchmark-skip "
        "--benchmark-disable --snapshot-update --snapshot-warn-unused --self-contained-html "
        "--reuse-db --create-db --no-migrations --nomigrations --disable-socket "
        "--enable-socket --allow-unix-socket --sugar --no-sugar --headed --help -h --version "
        "--inline-snapshot --mpl --force-sugar",
        value="-k -m --tb -r --maxfail --durations --durations-min --capture --color "
        "--code-highlight --junitxml --junit-xml --junit-prefix --log-level --log-cli-level "
        "--log-cli-format --log-cli-date-format --log-file --log-file-level "
        "--log-file-format --log-format --log-date-format -W --pythonwarnings --import-mode "
        "--confcutdir --ignore --ignore-glob --deselect --basetemp --assert --show-capture "
        "--cov --cov-report --cov-config --cov-fail-under --cov-context -n --numprocesses "
        "--dist --tx --maxprocesses --timeout --timeout-method --session-timeout --reruns "
        "--reruns-delay --only-rerun --count --repeat-scope --asyncio-mode --html "
        "--hypothesis-profile --hypothesis-seed --hypothesis-show-statistics --randomly-seed "
        "--doctest-report --allow-hosts --rootdir --browser --tracing --video --screenshot "
        "--mpl-baseline-path --benchmark-json --inline-snapshot --pdbcls",
        load="-p --ds",
        config="-c --config-file",
        affects="--pyargs --doctest-rst --doctest-cython --codeblocks --markdown-docs --dc",
        tests={"--doctest-glob": "skip", "-o": "override", "--override-ini": "override"},
    ),
    "unittest": _table(
        bool_="-v --verbose -q --quiet -f --failfast -b --buffer -c --catch --locals -h --help",
        value="-k --durations -t --top-level-directory",
        base="-s --start-directory",
        tests={"-p": "glob", "--pattern": "glob"},
    ),
    "phpunit": _table(
        bool_="-v --verbose --debug --testdox --stop-on-failure --stop-on-error "
        "--stop-on-warning --stop-on-risky --stop-on-skipped --stop-on-incomplete "
        "--stop-on-defect --fail-on-warning --fail-on-risky --fail-on-empty-test-suite "
        "--process-isolation --no-coverage --no-configuration --no-logging --colors "
        "--do-not-cache-result --strict-coverage --teamcity --coverage-text --no-progress "
        "--no-output --display-deprecations --display-warnings --display-errors "
        "--display-notices --display-skipped --display-incomplete --help --version",
        value="--filter --testsuite --exclude-testsuite --group --exclude-group --covers "
        "--uses --coverage-clover --coverage-html --coverage-xml --coverage-cobertura "
        "--coverage-php --coverage-crap4j --coverage-filter --log-junit --log-teamcity "
        "--testdox-html --testdox-text --order-by --random-order-seed --cache-directory "
        "--cache-result-file --columns --default-time-limit",
        load="--bootstrap --printer --prepend --extension",
        config="-c --configuration",
        affects="--test-suffix --include-path -d",
    ),
    "rspec": _table(
        bool_="--color --no-color --colour --fail-fast --no-fail-fast --dry-run --backtrace -b "
        "--warnings -w --only-failures --next-failure -n --bisect --profile -p --no-profile "
        "--force-color --help -h --version -v --deprecation-out",
        value="--format -f --out -o --example -e --tag -t --seed --order --exclude-pattern "
        "--example-matches -E --failure-exit-code --drb-port",
        load="-r --require",
        config="-O --options",
        base="--default-path",
        affects="-I",
        tests={"-P": "glob", "--pattern": "glob"},
    ),
}
#: Prefixes of options that only tune node, V8 or a reporter.
_INERT_PREFIXES = (
    "--trace-",
    "--max-",
    "--stack-",
    "--harmony",
    "--report-",
    "--reporter.",
    "--coverage.",
    "--sequence.",
    "--poolOptions.",
    "--browser.",
    "--typecheck.",
    "--inspect",
    "--log-",
)
_NODE_PREFIX = ("--experimental-", "--no-", "--preserve-symlinks", "--unhandled-rejections")


def flag_kind(runner: str, flag: str) -> str:
    """The kind of `flag` (see `_table`), or "lost" for one this module does not know."""
    table = OPTIONS[runner]
    if (kind := table.get(flag)) is not None:
        return kind
    if flag == "--" or flag.startswith(_INERT_PREFIXES + _NODE_PREFIX):
        return ""
    return "lost"


def read_args(runner: str, words: list[str]) -> Iterator[tuple[str, str, str]]:
    """(kind, flag, value) of each option that matters and each positional ("path")."""
    table = OPTIONS[runner]
    pending: tuple[str, str] | None = None
    for word in words:
        if word.startswith("-") and len(word) > 1:
            if pending and pending[0] != "skip":
                yield "lost", pending[1], ""
            pending = None
            flag, eq, value = word.partition("=")
            if not flag.startswith("--") and len(flag) > 2 and flag not in table:
                if all(table.get(f"-{c}") == "" for c in flag[1:]):
                    continue  # `-xvs`
                if table.get(flag[:2]) not in (None, ""):
                    flag, eq, value = flag[:2], "=", word[2:]  # `-r./setup`, `-n4`
            kind = flag_kind(runner, flag)
            if not eq:
                if kind == "lost":
                    yield kind, flag, ""
                    pending = ("skip", flag)  # its value, if it has one, is unknown too
                elif kind or "." in flag:  # `--coverage.include 'src/**'`
                    pending = (kind or "skip", flag)
            elif kind not in ("", "skip"):
                yield kind, flag, value
        elif pending:
            if pending[0] != "skip":
                yield pending[0], pending[1], word
            pending = None
        else:
            yield "path", "", word


# --- patterns from the repository, matched in bounded time

_MAX_PATTERN = 300
_MAX_WAYS = 256
_MAX_STARS = 2


def _regex_cost(tree: Any) -> tuple[int, int] | None:
    """(backtracking choices, unbounded repeats in a row) of a parsed regex; None for
    one whose matching time cannot be bounded that way (nested or ambiguous repeats)."""
    ways, stars = 1, 0
    for op, av in tree:
        name = str(op)
        if name in ("LITERAL", "NOT_LITERAL", "ANY", "IN", "AT", "CATEGORY", "RANGE"):
            continue
        if name in ("MAX_REPEAT", "MIN_REPEAT"):
            low, high, child = av
            cost = _regex_cost(child)
            if cost is None:
                return None
            cw, cs = cost
            if high - low > 16:  # unbounded, or as good as
                if cs or cw > 1:
                    return None
                stars += 1
            elif high <= 1:
                ways *= cw + (high - low)
                stars += cs
            else:
                if cs or (cw > 1 and high > 8):
                    return None
                ways *= (high - low + 1) * cw**high
        else:
            if name == "SUBPATTERN":
                children = [av[3]]
            elif name == "BRANCH":
                children = av[1]
            elif name in ("ASSERT", "ASSERT_NOT"):
                children = [av[1]]
            else:
                return None  # a back-reference and the like
            costs = [c for c in map(_regex_cost, children) if c is not None]
            if len(costs) < len(children):
                return None
            ways *= sum(w for w, _ in costs)
            stars += max(s for _, s in costs)
        if ways > _MAX_WAYS or stars > _MAX_STARS:
            return None
    return ways, stars


def safe_regex(pattern: str) -> re.Pattern[str] | None:
    """`pattern` compiled, or None when it is invalid or could backtrack for a long time."""
    if len(pattern) > _MAX_PATTERN:
        return None
    try:
        rx = re.compile(pattern)
        tree = _parser.parse(pattern)
    except (re.error, RecursionError, OverflowError):
        return None
    return rx if _regex_cost(tree) is not None else None


_WILD = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*"}


def glob_matchers(glob: str) -> list[tuple[str | re.Pattern[str], ...]] | None:
    """A path glob (`**`, `*`, `?`, `{a,b}`) as `_glob_walk` pieces, one set per brace
    alternative; None for extglobs, character classes and oversized patterns."""
    if len(glob) > _MAX_PATTERN or any(c in glob for c in "()[]!+@|"):
        return None
    alternatives = [glob]
    while any("{" in a or "}" in a for a in alternatives):
        expanded: list[str] = []
        for a in alternatives:
            m = re.search(r"\{([^{}]*)\}", a)
            if m is None:
                if "{" in a or "}" in a:
                    return None
                expanded.append(a)
                continue
            expanded += [f"{a[: m.start()]}{part}{a[m.end() :]}" for part in m[1].split(",")]
            if len(expanded) > 64:
                return None
        alternatives = expanded
    out = []
    for a in alternatives:
        parts: list[str | re.Pattern[str]] = []
        for piece in re.findall(r"\*\*/|\*\*|\*|\?|[^*?]+", a):
            if piece in _WILD:
                parts.append(_WILD[piece])
            else:
                parts.append(re.compile("[^/]" if piece == "?" else re.escape(piece)))
        out.append(tuple(parts))
    return out


def glob_hit(matchers: list[tuple[str | re.Pattern[str], ...]], rel: str) -> bool:
    return any(_glob_walk(parts, rel) for parts in matchers)
