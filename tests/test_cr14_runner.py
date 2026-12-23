"""Round 14: runner options, config keys and contexts that decide which tests run or what
they load, and repository patterns that must not backtrack."""

from __future__ import annotations

import json
import shutil
import time

import pytest
from test_cr7_tw import _git

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.runner_config import custom_tests
from repo2graph.runner_options import OPTIONS, glob_hit, glob_matchers, safe_regex

J = json.dumps
#: One checkout: `lib` is used only by a test no runner default collects (`checks/`),
#: `setup` is used by nothing, and `test/a.test.js` uses neither.
SOURCES = {
    "lib.js": "export function f() {\n  return 1;\n}\n",
    "checks/one.js": "import { f } from '../lib.js';\nit('o', () => f());\n",
    "setup.js": "globalThis.X = 1;\n",
    "hooks/index.js": "export const hooks = 1;\n",
    "test/a.test.js": "it('a', () => {});\n",
    "lib.py": "def f():\n    return 1\n",
    "plug.py": "def pytest_runtest_setup(item):\n    pass\n",
    "checks/check_one.py": "from lib import f\ndef test_o():\n    f()\n",
    "tests/test_a.py": "def test_a():\n    pass\n",
    "lib.php": "<?php\nfunction g() {\n    return 1;\n}\n",
    "boot.php": "<?php\n$x = 1;\n",
    "checks/OneCheck.php": "<?php\nclass OneCheck { function testO() { g(); } }\n",
    "tests/ATest.php": "<?php\nclass ATest { function testA() {} }\n",
    "lib.rb": "def h\n  1\nend\n",
    "boot.rb": "X = 1\n",
    "checks/one_check.rb": "require_relative '../lib'\ndef test_o\n  h()\nend\n",
    "spec/a_spec.rb": "describe 'a' do\nend\n",
}
HIDDEN = {"js": "checks/one.js", "py": "checks/check_one.py"}
HIDDEN |= {"php": "checks/OneCheck.php", "rb": "checks/one_check.rb"}
PLAIN = {"js": "test/a.test.js", "py": "tests/test_a.py"}
PLAIN |= {"php": "tests/ATest.php", "rb": "spec/a_spec.rb"}
LANG = {"pytest": "py", "unittest": "py", "phpunit": "php", "rspec": "rb"}
EDITED = {"js": "lib.js", "py": "lib.py", "php": "lib.php", "rb": "lib.rb"}
SETUP = {"js": "setup.js", "py": "plug.py", "php": "boot.php", "rb": "boot.rb"}
COMMAND = {"jest": "jest", "vitest": "vitest run", "mocha": "mocha", "karma": "karma start"}
COMMAND |= {"playwright": "playwright test", "cypress": "cypress run", "ava": "ava"}
COMMAND |= {"node": "node --test", "pytest": "pytest", "unittest": "python -m unittest"}
COMMAND |= {"phpunit": "phpunit", "rspec": "rspec"}


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    top = tmp_path_factory.mktemp("matrix")
    for name, text in SOURCES.items():
        (top / "r" / name).parent.mkdir(parents=True, exist_ok=True)
        (top / "r" / name).write_text(text, encoding="utf-8")
    assert main(["build", str(top / "r"), "-o", str(top / "i")]) == 0
    return top


def _run(checkout, tmp_path, configs, edited):
    """(selected, reasons) for an edit of `edited` with `configs` written over the checkout."""
    repo = tmp_path / "r"
    shutil.copytree(checkout / "r", repo)
    for name, text in configs.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    res = find_affected_tests(checkout / "i", modified_files=[edited], repo_path=repo)
    return set(res["affected_tests"]), res["incomplete_reason"]


def _script(command):
    return {"package.json": J({"scripts": {"test": command}})}


def _value(runner, flag, kind):
    """(option text, "tests" | "setup", extra files) that makes `flag` of `kind` matter."""
    lang = LANG.get(runner, "js")
    hidden, setup = HIDDEN[lang], SETUP[lang]
    if kind == "load":
        value = "plug" if flag == "-p" else "conf.settings" if flag == "--ds" else f"./{setup}"
        return f"{flag} {value}", "setup", {}
    if kind == "testMatch":
        return f"{flag} '**/{hidden}'", "tests", {}
    if kind == "testRegex":
        return f"{flag} 'checks/.*'", "tests", {}
    if kind == "path":
        return f"{flag} '{hidden}'", "tests", {}
    if kind == "glob":
        return f"{flag} '{hidden.rpartition('/')[2]}'", "tests", {}
    if kind == "base":
        return f"{flag} checks", "tests", {}
    if kind == "config":
        return f"{flag} other/conf.json", "tests", {"other/conf.json": "{}"}
    return f"{flag} something", "tests", {}


MATRIX = [
    (runner, flag, kind)
    for runner, table in OPTIONS.items()
    for flag, kind in table.items()
    if kind not in ("", "skip", "override")
]


@pytest.mark.parametrize("runner", sorted(OPTIONS))
def test_every_option_that_changes_the_tests_is_applied_or_flagged(checkout, tmp_path, runner):
    lang = LANG.get(runner, "js")
    cases = [(f, k) for r, f, k in MATRIX if r == runner] + [("--brand-new-option", "lost")]
    silent = []
    for n, (flag, kind) in enumerate(cases):
        option, what, extra = _value(runner, flag, kind)
        edited = SETUP[lang] if what == "setup" else EDITED[lang]
        want = PLAIN[lang] if what == "setup" else HIDDEN[lang]
        configs = _script(f"{COMMAND[runner]} {option}") | extra
        selected, flagged = _run(checkout, tmp_path / str(n), configs, edited)
        # `--roots`, `--root` and the like name where the default patterns look, and a
        # base alone adds no test; `-c`/`--config` of an empty file adds none either.
        narrows = kind == "base" or (kind == "config" and runner != "pytest")
        if not (want in selected or flagged or narrows or flag == "--ds"):
            silent.append(option)
    assert not silent
    # The control: without an option the same edit neither selects the test nor flags.
    selected, reasons = _run(checkout, tmp_path / "ctl", _script(COMMAND[runner]), EDITED[lang])
    assert HIDDEN[lang] not in selected and "could not be" not in reasons


@pytest.mark.parametrize(
    "command",
    [
        "jest --ci --coverage --runInBand --forceExit --maxWorkers=2 -t name --env=jsdom",
        "cross-env NODE_ENV=test node --experimental-vm-modules node_modules/.bin/jest -i",
        "mocha --exit -R spec -t 5000 --no-warnings --require ts-node/register",
        "vitest run --coverage --silent --pool=forks --reporter verbose",
        "playwright test --workers 2 --project chromium --headed",
        "pytest -xvs -n4 --cov=lib --cov-report=xml -W error -rxXs",
        "phpunit --coverage-text --testsuite unit",
        "rspec --format documentation --seed 1",
    ],
)
def test_ordinary_commands_are_not_flagged(checkout, tmp_path, command):
    for lang, edited in EDITED.items():
        reasons = _run(checkout, tmp_path / lang, _script(command), edited)[1]
        assert "could not be" not in reasons, (lang, reasons)


CONFIG_TESTS = [
    ("js", {"package.json": J({"jest": {"projects": [{"testMatch": ["**/checks/*.js"]}]}})}),
    ("js", {"package.json": J({"ava": {"files": ["checks/*.js"]}})}),
    ("js", {"ava.config.mjs": "export default { files: ['checks/*.js'] };\n"}),
    ("js", {"cypress.config.js": "module.exports = { e2e: { specPattern: 'checks/*.js' } };\n"}),
    ("js", {"cypress.json": J({"integrationFolder": "checks", "testFiles": "*.js"})}),
    ("js", {"karma.conf.js": "module.exports = (c) => c.set({ files: ['checks/*.js'] });\n"}),
    ("js", {**_script("karma start ci/k.js"), "ci/k.js": "x({ files: ['../checks/*.js'] });\n"}),
    ("js", {**_script("mocha --config ci/m.json"), "ci/m.json": J({"spec": "checks/*.js"})}),
    ("js", {"test/mocha.opts": "checks/one.js\n"}),
    ("js", {"vitest.workspace.ts": "export default [{ test: { include: ['checks/*.js'] } }];\n"}),
    (
        "js",
        {
            "package.json": J({"jest": {"preset": "./p"}}),
            "p/jest-preset.js": "x({ testMatch: ['**/checks/*.js'] });\n",
        },
    ),
    ("js", {"jest.config.js": "module.exports = { projects: makeProjects() };\n"}),
    ("js", _script("node --test 'checks/*.js'")),
    ("js", _script("ava 'checks/*.js'")),
    ("js", _script("cypress run --spec checks/one.js")),
    ("py", _script("pytest checks/check_one.py")),
    ("py", {"tox.ini": "[testenv]\ncommands = python -m unittest discover -p 'check_*.py'\n"}),
    (
        "php",
        {
            "phpunit.xml": '<p><testsuite><directory prefix="One" suffix=".php">checks'
            "</directory></testsuite></p>\n"
        },
    ),
    ("rb", {".rspec": "--pattern checks/**/*_check.rb\n"}),
    ("rb", {"Rakefile": "Rake::TestTask.new do |t|\n  t.pattern = 'checks/*_check.rb'\nend\n"}),
]


@pytest.mark.parametrize(("lang", "configs"), CONFIG_TESTS)
def test_config_keys_naming_tests_are_applied_or_flagged(checkout, tmp_path, lang, configs):
    selected, flagged = _run(checkout, tmp_path, configs, EDITED[lang])
    assert HIDDEN[lang] in selected or flagged


CONFIG_SETUP = [
    ("js", {".mocharc.json": J({"require": ["./hooks"]})}, "hooks/index.js"),
    ("js", _script("mocha --require ./hooks"), "hooks/index.js"),
    ("js", _script("jest --setupFiles=./hooks"), "hooks/index.js"),
    ("js", {"jest.config.js": "module.exports = { testEnvironment: './hooks' };\n"},
     "hooks/index.js"),
    ("js", {**_script("mocha --config ci/m.json"), "ci/m.json": J({"require": "../setup.js"})},
     "setup.js"),
    ("js", _script("node -r ./setup.js node_modules/.bin/jest"), "setup.js"),
    ("py", {"tox.ini": "[testenv]\ncommands = pytest -p plug {posargs}\n"}, "plug.py"),
    ("py", _script("PYTEST_PLUGINS=plug pytest"), "plug.py"),
    ("php", {"phpunit.xml": '<p><listeners><listener class="L" file="boot.php"/>'
             "</listeners></p>\n"}, "boot.php"),
    ("php", {"phpunit.xml": '<p><php><ini name="auto_prepend_file" value="boot.php"/></php></p>\n'},
     "boot.php"),
    ("php", {"composer.json": J({"scripts": {"test": "phpunit --bootstrap boot.php"}})},
     "boot.php"),
    ("rb", {".rspec": "--require ./boot\n"}, "boot.rb"),
]  # fmt: skip


@pytest.mark.parametrize(("lang", "configs", "edited"), CONFIG_SETUP)
def test_set_up_code_a_command_or_config_loads(checkout, tmp_path, lang, configs, edited):
    selected, flagged = _run(checkout, tmp_path, configs, edited)
    assert PLAIN[lang] in selected or flagged


def _affected(tmp_path, files, path, build=()):
    for name, text in files.items():
        (tmp_path / "r" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "r" / name).write_text(text, encoding="utf-8")
    assert main(["build", str(tmp_path / "r"), "-o", str(tmp_path / "i"), *build]) == 0
    return find_affected_tests(tmp_path / "i", modified_files=[path], repo_path=tmp_path / "r")


def test_a_nested_dynamic_pytest_plugins_is_flagged(tmp_path):
    files = {
        "lib.py": "def f():\n    return 1\n",
        "conftest.py": "pytest_plugins = ['testing.first']\n",
        "testing/__init__.py": "",
        "testing/first.py": "import os\npytest_plugins = os.environ.get('P', 'testing.second')\n",
        "testing/second.py": "from lib import f\ndef pytest_runtest_setup(item):\n    f()\n",
        "tests/test_x.py": "def test_x():\n    assert True\n",
    }
    res = _affected(tmp_path, files, "lib.py")
    assert res["truncated"] is True and "testing/first.py" in res["incomplete_reason"]


@pytest.mark.parametrize("name", ["a", "b"])
def test_each_jest_project_has_its_own_setup_file(tmp_path, name):
    projects = [{"rootDir": d, "setupFiles": ["<rootDir>/setup.js"]} for d in ("a", "b")]
    files = {"package.json": J({"jest": {"projects": projects}})}
    for d in ("a", "b"):
        files |= {f"{d}/setup.js": "globalThis.X = 1;\n", f"{d}/x.test.js": "it('x', () => {});\n"}
    assert _affected(tmp_path, files, f"{name}/setup.js")["affected_tests"] == [f"{name}/x.test.js"]


def test_a_root_dir_argument_is_the_base_of_the_patterns(tmp_path):
    files = {
        "package.json": J(
            {"scripts": {"test": "jest --rootDir packages/a --testMatch '<rootDir>/checks/*.js'"}}
        ),
        "packages/a/lib.js": "export function f() {\n  return 1;\n}\n",
        "packages/a/checks/one.js": "import { f } from '../lib.js';\nit('a', () => f());\n",
    }
    res = _affected(tmp_path, files, "packages/a/lib.js")
    assert res["affected_tests"] == ["packages/a/checks/one.js"]


@pytest.mark.parametrize("marker", ["agent/manifest.json", "manifest"])
def test_a_planted_index_marker_hides_no_source(tmp_path, marker):
    files = {
        "pkg/m.py": "def f():\n    return 1\n",
        "tests/test_m.py": "from pkg.m import f\ndef test_m():\n    f()\n",
        "pkg/agent/manifest.json": '{"format":"repo2graph/1"}',
        "pkg/agent/chunks.jsonl": "",
        "pkg/agent/tool.py": "def t():\n    return 1\n",
    }
    res = _affected(tmp_path, files, "pkg/m.py")
    assert res["affected_tests"] == ["tests/test_m.py"]
    paths = (tmp_path / "i" / "agent" / "nodes.jsonl").read_text(encoding="utf-8")
    assert "pkg/agent/tool.py" in paths and "pkg/agent/manifest.json" not in paths


def test_a_test_an_include_rescued_is_not_reported_as_left_out(tmp_path):
    files = {
        "a.py": "def f():\n    return 1\n",
        "generated/test_x.py": "from a import f\ndef test_x():\n    f()\n",
    }
    build = ["--include", "**/*.py", "--include", "generated/**", "--exclude-dir", "generated"]
    res = _affected(tmp_path, files, "a.py", build)
    assert res["affected_tests"] == ["generated/test_x.py"] and not res["truncated"]


def test_the_build_lock_is_not_a_skipped_file(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
    _git(repo, "init", "-q")
    for _ in range(2):
        assert main(["build", str(repo), "-o", str(repo / ".r2g")]) == 0
        stats = json.loads((repo / ".r2g" / "agent" / "stats.json").read_text(encoding="utf-8"))
        assert not stats.get("skipped_dotfile")


# --- patterns from the repository


@pytest.mark.parametrize(
    "pattern",
    [
        r"(/__tests__/.*|(\.|/)(test|spec))\.[jt]sx?$",
        r".*\.(test|spec)\.(js|jsx|ts|tsx)$",
        r"(/(test|tests)/.*)?\.test\.tsx?$",
        r"^.+\.spec\.ts$",
    ],
)
def test_ordinary_test_regexes_are_applied(pattern):
    assert safe_regex(pattern) is not None


def _cpu(pattern: str, n: int) -> float:
    start = time.process_time()
    rx = safe_regex(pattern)
    if rx is not None:
        rx.search("/" + "a" * n + "b")
    matchers = glob_matchers(pattern)
    if matchers is not None:
        glob_hit(matchers, "a/" * n + "b")
    return time.process_time() - start


@pytest.mark.parametrize(
    "pattern",
    [
        "(a+)+$",
        "(a|a)*$",
        "(a|ab)*c",
        "(.*a){20}$",
        "a*a*a*a*a*a*c",
        "a?" * 40 + "a" * 40 + "$",
        "(a|a)" * 40 + "c",
        "**/" * 40 + "x",
        "*a" * 40 + "x",
        "{a,a}" * 40 + "x",
    ],
)
def test_repository_patterns_do_not_backtrack(pattern):
    small, large = _cpu(pattern, 60), _cpu(pattern, 240)
    assert large < 1 or large < 20 * small  # 4x the input


def test_a_backtracking_test_regex_is_flagged(tmp_path):
    files = _script("jest --testRegex '(a+)+$'") | {
        "a" * 40 + "b.js": "1;\n",
        "x.js": "export const a = 1;\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    found, reasons = custom_tests(["x.js"], tmp_path)
    assert not found and "(a+)+$" in reasons[0]


def test_the_cypress_default_support_file_is_set_up_code(tmp_path):
    files = {
        "cypress.config.js": "module.exports = {};\n",
        "cypress/support/e2e.js": "import '../../setup.js';\n",
        "setup.js": "export const x = 1;\n",
        "test/a.test.js": "it('a', () => {});\n",
    }
    assert _affected(tmp_path, files, "setup.js")["affected_tests"] == ["test/a.test.js"]


@pytest.mark.parametrize(
    ("build", "text", "test"),
    [
        ("build.gradle", "test {\n  include '**/*Check.class'\n}\n", "src/test/java/ACheck.java"),
        (
            "pom.xml",
            "<p><plugin><artifactId>maven-surefire-plugin</artifactId><configuration>"
            "<includes><include>**/*Check.java</include></includes></configuration></plugin></p>",
            "src/test/java/ACheck.java",
        ),
        ("pom.xml", "<p><testSourceDirectory>qa</testSourceDirectory></p>", "qa/ACheck.java"),
        ("Cargo.toml", '[[example]]\nname = "demo"\ntest = true\n', "examples/demo.rs"),
    ],
)
def test_build_files_naming_tests(tmp_path, build, text, test):
    for name, body in {build: text, test: "class ACheck { @Test void a() {} }\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body, encoding="utf-8")
    assert test in custom_tests([test], tmp_path)[0]


# --- commands and configs that name set-up code indirectly


def _recipe(command: str) -> str:
    return f"test:\n\t{command}\n"


def _scripts(**scripts: str) -> str:
    return json.dumps({"scripts": scripts})


@pytest.mark.parametrize(
    "files",
    [
        {"Makefile": _recipe("@A=1 $(BIN)/mocha --require ./s/x.js")},
        {".github/workflows/ci.yml": "steps:\n  - run: |\n      npx mocha -r ./s/x.js\n"},
        {".github/workflows/ci.yml": "steps:\n  - run: mocha -r ./s/x.js\n"},
        {"package.json": _scripts(test="sh -c 'mocha -r ./s/x.js'")},
        {"package.json": _scripts(test="timeout 60 mocha -r ./s/x.js")},
        {"package.json": _scripts(test="npm exec -- mocha -r ./s/x.js")},
        {"package.json": _scripts(test="bunx mocha -r ./s/x.js")},
        {"package.json": _scripts(test="npm run unit -- -r ./s/x.js", unit="mocha")},
        {"package.json": _scripts(test="yarn unit -r ./s/x.js", unit="mocha")},
        {"test/mocha.opts": "--require ./s/x.js\n"},
        {
            "package.json": _scripts(test="mocha --config s/m.json"),
            "s/m.json": '{"require":"./s/x"}',
        },
        {".mocharc.json": '{"node-option": "import=./s/x.js"}'},
        {"playwright.config.js": "export default {webServer: {command: 'node s/x.js'}};\n"},
    ],
)
def test_set_up_code_named_indirectly_is_selected(tmp_path, files):
    files = {"test/a.test.js": "it('a', () => {});\n", "s/x.js": "globalThis.X = 1;\n", **files}
    result = _affected(tmp_path, files, "s/x.js")
    assert "test/a.test.js" in result["affected_tests"] or result["truncated"], result


def test_a_preset_folder_is_read(tmp_path):
    files = {
        "package.json": '{"jest": {"preset": "./s"}}',
        "s/jest-preset.js": "module.exports = {};\n",
        "test/a.test.js": "it('a', () => {});\n",
    }
    result = _affected(tmp_path, files, "s/jest-preset.js")
    assert result["affected_tests"] == ["test/a.test.js"]


def test_the_set_up_keys_of_an_imported_base_config_are_not_lost(tmp_path):
    files = {
        "jest.config.js": "module.exports = {...require('./s/base')};\n",
        "s/base.js": "module.exports = {setupFiles: ['<rootDir>/s/x.js']};\n",
        "s/x.js": "globalThis.X = 1;\n",
        "test/a.test.js": "it('a', () => {});\n",
    }
    result = _affected(tmp_path, files, "s/x.js")
    assert "test/a.test.js" in result["affected_tests"] or result["truncated"], result


@pytest.mark.parametrize(
    "files",
    [
        {"Makefile": _recipe("python3.12 -m pytest -p s.x")},
        {"Makefile": _recipe("rye run pytest -p s.x")},
        {"Makefile": _recipe("pytest --ds=s.x")},
        {"tox.ini": "[testenv]\nsetenv =\n    PYTEST_ADDOPTS = -p s.x\ncommands = pytest\n"},
        {
            "conftest.py": "def pytest_configure(config):\n"
            "    config.pluginmanager.import_plugin('s.x')\n"
        },
    ],
)
def test_a_plugin_named_indirectly_selects_the_tests(tmp_path, files):
    files = {
        "tests/test_a.py": "def test_a():\n    pass\n",
        "s/__init__.py": "",
        "s/x.py": "def f():\n    return 1\n",
        **files,
    }
    assert _affected(tmp_path, files, "s/x.py")["affected_tests"] == ["tests/test_a.py"]


def test_a_recipes_unreadable_options_do_not_flag(tmp_path):
    files = {
        "Makefile": _recipe("pytest $(ARGS) --some-plugin-flag $$EXTRA"),
        "lib.py": "def f():\n    return 1\n",
        "tests/test_a.py": "from lib import f\ndef test_a():\n    f()\n",
    }
    result = _affected(tmp_path, files, "lib.py")
    assert result["affected_tests"] == ["tests/test_a.py"] and not result["truncated"], result


def test_a_commented_mocharc_json_is_read(tmp_path):
    from repo2graph.runner_config import _JsConfig

    (tmp_path / ".mocharc.json").write_text('// c\n{"require": ["./hooks"]}', encoding="utf-8")
    config = _JsConfig(".mocharc.json", tmp_path)
    assert config.values("require") == (["./hooks"], False) and config.bases == [""]


def test_a_broken_runner_config_still_has_a_base(tmp_path):
    from repo2graph.runner_config import _JsConfig

    (tmp_path / "jest.config.json").write_text("{", encoding="utf-8")
    assert _JsConfig("jest.config.json", tmp_path).bases == [""]


@pytest.mark.parametrize(
    "files",
    [
        {"package.json": _scripts(test="sh s/run.sh"), "s/run.sh": "pytest -p s.x \"$@\"\n"},
        {"Makefile": _recipe("./s/run"), "s/run": "#!/usr/bin/env bash\nexec pytest -p s.x\n"},
        {".github/workflows/ci.yml": "steps:\n  - run: bash s/a.sh\n", "s/a.sh": "sh s/b.sh\n",
         "s/b.sh": "python -m pytest -p s.x\n"},
        {"noxfile.py": "def t(session):\n    session.run('pytest', '-p', 's.x', *session.posargs)\n"},
        {"Makefile": _recipe("pytest -c s/custom.ini"), "s/custom.ini": "[pytest]\naddopts = -p s.x\n"},
        {"package.json": _scripts(test="pytest -c s/c.toml"),
         "s/c.toml": "[tool.pytest.ini_options]\naddopts = ['-p', 's.x']\n"},
    ],
)  # fmt: skip
def test_a_plugin_named_in_a_file_a_command_runs_selects_the_tests(tmp_path, files):
    files = {
        "tests/test_a.py": "def test_a():\n    pass\n",
        "s/__init__.py": "",
        "s/x.py": "def f():\n    return 1\n",
        **files,
    }
    result = _affected(tmp_path, files, "s/x.py")
    assert result["affected_tests"] == ["tests/test_a.py"] and not result["truncated"], result


@pytest.mark.parametrize(
    "files",
    [
        {"noxfile.py": "def t(session):\n    session.run('pytest', '-p', PLUGIN)\n"},
        {"noxfile.py": "def t(session):\n    session.run(*CMD)  # pytest\n"},
        {"Makefile": _recipe("pytest -c s/custom.ini")},
        {"package.json": _scripts(test="sh s/run.sh"), "s/run.sh": "pytest -p $PLUGIN\n"},
    ],
)
def test_a_test_command_that_cannot_be_read_is_flagged(tmp_path, files):
    files = {
        "lib.py": "def f():\n    return 1\n",
        "tests/test_a.py": "from lib import f\ndef test_a():\n    f()\n",
        **files,
    }
    result = _affected(tmp_path, files, "lib.py")
    assert result["truncated"], result


def test_a_script_no_test_command_runs_is_not_read(tmp_path):
    files = {
        "lib.py": "def f():\n    return 1\n",
        "tests/test_a.py": "from lib import f\ndef test_a():\n    f()\n",
        "s/deploy.sh": "pytest -p $PLUGIN\n",
        "noxfile.py": "def t(session):\n    session.run(*CMD)\n",
    }
    result = _affected(tmp_path, files, "lib.py")
    assert not result["truncated"], result
