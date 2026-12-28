"""Review round 5: files a test-runner config references (R5T-1..R5T-9, R5G-5)."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_cr3_tw import _affected

SPEC = "test('a', () => {});\n"
X1, X2 = "global.X = 1;\n", "global.X = 2;\n"
ADD = "function add(a,b){return a+b}\nmodule.exports={add}\n"
ADD2 = "function add(a,b){return a+b+1}\nmodule.exports={add}\n"
USE = "const {add}=require('../calc');\ndescribe('a',()=>{it('b',()=>add(1,2))});\n"
TS = "export function add(a: number) { return a + 1; }\n"
USE_TS = "import { add } from '../src/calc';\ntest('a', () => { add(1); });\n"
PHP = "<?php\nnamespace App;\nclass Calc { public function add($a) { return $a + 1; } }\n"
PHPT = (
    "<?php\nuse App\\Calc;\nclass CalcCheck extends TestCase "
    "{ public function testAdd() { (new Calc())->add(1); } }\n"
)
MANAGE = "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'proj.settings')\n"

# files before, files changed, a test that must be selected
CASES = {
    "cra": (
        {
            "package.json": '{"dependencies":{"react-scripts":"5"}}',
            "src/setupTests.js": X1,
            "src/a.test.js": SPEC,
        },
        {"src/setupTests.js": X2},
        "src/a.test.js",
    ),
    "django_manage": (
        {
            "manage.py": MANAGE,
            "proj/__init__.py": "",
            "proj/settings.py": "LIMIT = 1\n",
            "app/tests.py": "def test_a():\n    assert 1\n",
        },
        {"proj/settings.py": "LIMIT = 2\n"},
        "app/tests.py",
    ),
    "django_ini": (
        {
            "pytest.ini": "[pytest]\nDJANGO_SETTINGS_MODULE = proj.settings_test\n",
            "proj/__init__.py": "",
            "proj/base.py": "X = 1\n",
            "proj/settings_test.py": "from proj.base import X\n",
            "tests/test_a.py": "def test_a():\n    assert 1\n",
        },
        {"proj/base.py": "X = 2\n"},
        "tests/test_a.py",
    ),
    "playwright_global_setup": (
        {
            "playwright.config.ts": "export default "
            "{ globalSetup: require.resolve('./global-setup') };\n",
            "global-setup.ts": X1,
            "e2e/a.spec.ts": SPEC,
        },
        {"global-setup.ts": X2},
        "e2e/a.spec.ts",
    ),
    "mocha_require_package": (
        {
            "package.json": '{"mocha":{"require":["test/setup.js"]}}',
            "test/setup.js": X1,
            "test/a.test.js": SPEC,
        },
        {"test/setup.js": X2},
        "test/a.test.js",
    ),
    "mocha_require_yml": (
        {".mocharc.yml": "require: hooks.js\n", "hooks.js": X1, "test/a.js": SPEC},
        {"hooks.js": X2},
        "test/a.js",
    ),
    "phpunit_bootstrap": (
        {
            "phpunit.xml": '<phpunit bootstrap="tests/bootstrap.php"/>\n',
            "tests/bootstrap.php": "<?php\ndefine('X', 1);\n",
            "tests/CalcTest.php": "<?php\nclass CalcTest { public function testA() {} }\n",
        },
        {"tests/bootstrap.php": "<?php\ndefine('X', 2);\n"},
        "tests/CalcTest.php",
    ),
    "angular_entry": (
        {"src/test.ts": "import 'zone.js/testing';\n" + X1, "src/a.spec.ts": SPEC},
        {"src/test.ts": "import 'zone.js/testing';\n" + X2},
        "src/a.spec.ts",
    ),
    "phpunit_suffix": (
        {
            "composer.json": '{"autoload":{"psr-4":{"App\\\\":"src/"}}}',
            "phpunit.xml": '<phpunit><testsuites><testsuite name="u"><directory suffix=".phpt.php">'
            "checks</directory></testsuite></testsuites></phpunit>\n",
            "src/Calc.php": PHP,
            "checks/calc.phpt.php": PHPT,
        },
        {"src/Calc.php": PHP.replace("+ 1", "+ 2")},
        "checks/calc.phpt.php",
    ),
    "mocha_spec_json": (
        {".mocharc.json": '{"spec":"checks/**/*.js"}', "calc.js": ADD, "checks/calc.js": USE},
        {"calc.js": ADD2},
        "checks/calc.js",
    ),
    "mocha_spec_package": (
        {"package.json": '{"mocha":{"spec":"suite/*.js"}}', "calc.js": ADD, "suite/calc.js": USE},
        {"calc.js": ADD2},
        "suite/calc.js",
    ),
    "playwright_test_match": (
        {
            "playwright.config.ts": "export default "
            "{ testDir: './e2e', testMatch: '**/*.e2e.ts' };\n",
            "src/calc.ts": TS,
            "e2e/calc.e2e.ts": USE_TS,
        },
        {"src/calc.ts": TS.replace("+ 1", "+ 2")},
        "e2e/calc.e2e.ts",
    ),
}


def _dir(tmp_path: Path, name: str) -> Path:
    (tmp_path / name).mkdir()
    return tmp_path / name


@pytest.mark.parametrize("case", CASES)
def test_runner_referenced(tmp_path: Path, case: str) -> None:
    files, change, expected = CASES[case]
    result = _affected(tmp_path, files, change)
    assert expected in result["affected_tests"], result


def test_load_tests_is_flagged(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/calc.py": "def add(a):\n    return a\n",
        "tests/__init__.py": "from tests import cases\ndef load_tests(a, b, c):\n    return b\n",
        "tests/cases.py": "from pkg.calc import add\n\ndef check():\n    add(1)\n",
    }
    result = _affected(tmp_path, files, {"pkg/calc.py": "def add(a):\n    return a + 1\n"})
    assert result["truncated"] and "load_tests" in result["incomplete_reason"]


def test_unapplied_pattern_is_flagged(tmp_path: Path) -> None:
    files = {
        "playwright.config.ts": "export default { testMatch: /.*\\.e2e\\.ts/ };\n",
        "src/calc.ts": TS,
    }
    result = _affected(tmp_path, files, {"src/calc.ts": TS.replace("+ 1", "+ 2")})
    assert "playwright.config.ts sets test patterns" in result["incomplete_reason"]


@pytest.mark.parametrize(
    "entry",
    [
        '[resolve(__dirname, "scripts/setup.ts")]',
        'path.resolve(__dirname, "scripts/setup.ts")',
        'path.join(__dirname, "scripts", "setup.ts")',
        '[resolve(import.meta.dirname, "scripts/setup.ts")]',
        'fileURLToPath(new URL("./scripts/setup.ts", import.meta.url))',
        '["<rootDir>/scripts/setup.ts"]',
    ],
)
def test_setup_path_expressions_are_read(tmp_path: Path, entry: str) -> None:
    files = {
        "vitest.config.ts": f"export default {{ test: {{ setupFiles: {entry} }} }};\n",
        "scripts/setup.ts": X1,
        "src/calc.ts": TS,
        "test/calc.test.ts": USE_TS,
    }
    unrelated = _affected(_dir(tmp_path, "a"), files, {"src/calc.ts": TS.replace("+ 1", "+ 2")})
    assert not unrelated["truncated"], unrelated["incomplete_reason"]
    setup = _affected(_dir(tmp_path, "b"), files, {"scripts/setup.ts": X2})
    assert setup["affected_tests"] == ["test/calc.test.ts"], setup


def test_plain_repo_and_unrelated_change_stay_complete(tmp_path: Path) -> None:
    esm = "export function add(a, b) { return a + b; }\n"
    files = {
        "package.json": '{"scripts":{"test":"jest"},"jest":{"setupFiles":["./setup.js"]}}',
        "vite.config.js": "export default { build: { lib: { entry: 'calc.js' } }, "
        "resolve: { alias: { '@': './calc.js' } } };\n",
        "setup.js": X1,
        "calc.js": esm,
        "test/calc.test.js": "import { add } from '../calc';\ntest('a', () => add(1, 2));\n",
        "test/other.test.js": SPEC,
    }
    result = _affected(tmp_path, files, {"calc.js": esm.replace("a + b", "a - b")})
    assert result["affected_tests"] == ["test/calc.test.js"]
    assert not result["truncated"], result["incomplete_reason"]


@pytest.mark.parametrize(
    ("holder", "flagged"),
    [
        ({"CHANGELOG.md": "- added LoadConfig() helper\n"}, False),
        ({"notes.txt": "LoadConfig() is new\n"}, False),
        ({"reg.go": "package m\n\nvar Loaded = LoadConfig()\n"}, True),
    ],
    ids=["markdown", "text", "code"],
)
def test_only_code_holds_a_module_value(tmp_path: Path, holder: dict, flagged: bool) -> None:
    func = "package m\n\nfunc LoadConfig() int {\n\treturn 1\n}\n"
    files = {
        "go.mod": "module example.com/m\n",
        "config.go": func,
        "config_test.go": 'package m\n\nimport "testing"\n\n'
        "func TestLoad(t *testing.T) {\n\tLoadConfig()\n}\n",
        "far_test.go": 'package m\n\nimport "testing"\n\nfunc TestFar(t *testing.T) {}\n',
        **holder,
    }
    result = _affected(tmp_path, files, {"config.go": func.replace("return 1", "return 2")})
    # A value may be read anywhere in the package.
    assert result["affected_tests"] == ["config_test.go", "far_test.go"][: 1 + flagged]
    assert not result["truncated"], result["incomplete_reason"]
