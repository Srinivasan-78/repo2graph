"""Review round 4: tests reached only through runner configuration."""

from __future__ import annotations

import json

import pytest
from test_cr3_tw import _affected

PY = "def add(a, b):\n    return a + b\n"
PY_EDIT = {"app/calc.py": "def add(a, b):\n    return b + a\n"}
FIXTURES = (
    "import pytest\nfrom app.calc import add\n\n\n@pytest.fixture\ndef total():\n"
    "    return add(1, 2)\n"
)
USES = "def test_x(total):\n    assert total == 3\n"
BASE = {"app/__init__.py": "", "app/calc.py": PY, "testing/__init__.py": ""}


@pytest.mark.parametrize(
    "files",
    [
        {"conftest.py": "pytest_plugins = ['testing.fixtures']\n", "tests/test_x.py": USES},
        {"tests/test_x.py": "pytest_plugins = 'testing.fixtures'\n\n\n" + USES},
        {"pytest.ini": "[pytest]\naddopts = -p testing.fixtures\n", "tests/test_x.py": USES},
    ],
)
def test_a_pytest_plugin_module_selects_the_tests_it_serves(tmp_path, files):
    base = {**BASE, "testing/fixtures.py": FIXTURES, **files}
    res = _affected(tmp_path, base, PY_EDIT)
    assert res["affected_tests"] == ["tests/test_x.py"], res["incomplete_reason"]


def test_editing_the_plugin_module_itself_selects_its_tests(tmp_path):
    base = {
        **BASE,
        "testing/fixtures.py": FIXTURES,
        "tests/conftest.py": "pytest_plugins = ('testing.fixtures',)\n",
        "tests/test_x.py": USES,
    }
    res = _affected(tmp_path, base, {"testing/fixtures.py": FIXTURES.replace("1, 2", "2, 1")})
    assert res["affected_tests"] == ["tests/test_x.py"], res["incomplete_reason"]


JS = "export function add(a, b) { return a + b }\n"
JS_EDIT = {"src/calc.js": "export function add(a, b) { return b + a }\n"}
SETUP = "const { add } = require('../src/calc')\nbeforeEach(() => add(1, 2))\n"


def _pkg(**kw):
    return json.dumps({"name": "x", **kw})


@pytest.mark.parametrize(
    "config",
    [
        {"package.json": _pkg(jest={"setupFilesAfterEnv": ["<rootDir>/test/setup.js"]})},
        {
            "package.json": _pkg(),
            "jest.config.js": "module.exports = { setupFiles: ['./test/setup'] }\n",
        },
    ],
)
def test_a_jest_setup_file_selects_the_project_tests_not_itself(tmp_path, config):
    base = {**config, "src/calc.js": JS, "test/setup.js": SETUP}
    base["test/a.test.js"] = "test('a', () => {})\n"
    res = _affected(tmp_path, base, JS_EDIT)
    assert res["affected_tests"] == ["test/a.test.js"], res["incomplete_reason"]


def _imports(module):
    return f"import {{ add }} from '{module}'\ntest('a', () => {{ add(1, 2) }})\n"


@pytest.mark.parametrize(
    "key,value",
    [("modulePaths", ["<rootDir>/src"]), ("moduleDirectories", ["node_modules", "src"])],
)
def test_a_jest_module_path_import_is_selected_and_flagged(tmp_path, key, value):
    base = {
        "package.json": _pkg(jest={key: value}),
        "src/util/calc.js": JS,
        "test/a.test.js": _imports("util/calc"),
    }
    res = _affected(tmp_path, base, {"src/util/calc.js": JS_EDIT["src/calc.js"]})
    assert res["affected_tests"] == ["test/a.test.js"]
    assert "unresolved" in res["incomplete_reason"]


@pytest.mark.parametrize(
    "alias,module",
    [
        ("{ utils: '/src' }", "utils/calc"),
        ("{ '#lib': '/src' }", "#lib/calc"),
        ("[{ find: 'lib', replacement: '/src' }]", "lib/calc"),
    ],
)
def test_a_vite_alias_of_any_key_flags_the_selection(tmp_path, alias, module):
    base = {
        "package.json": _pkg(),
        "vite.config.js": f"export default {{ resolve: {{ alias: {alias} }} }}\n",
        "src/calc.js": JS,
        "test/a.test.js": _imports(module),
    }
    res = _affected(tmp_path, base, JS_EDIT)
    assert res["truncated"] and module in res["incomplete_reason"]


def test_an_alias_config_with_only_packages_and_relative_imports_stays_complete(tmp_path):
    base = {
        "package.json": _pkg(devDependencies={"vitest": "1"}),
        "vite.config.js": "export default { resolve: { alias: { '@': '/src' } } }\n",
        "src/calc.js": JS,
        "test/a.test.js": "import { test } from 'vitest'\nimport 'node:fs'\n"
        + _imports("../src/calc"),
    }
    res = _affected(tmp_path, base, JS_EDIT)
    assert res["affected_tests"] == ["test/a.test.js"]
    assert not res["truncated"], res["incomplete_reason"]


def test_a_doctest_glob_document_importing_the_change_is_selected(tmp_path):
    base = {
        "app/__init__.py": "",
        "app/calc.py": PY,
        "pytest.ini": "[pytest]\naddopts = --doctest-glob='*.md'\n",
        "docs/usage.md": ">>> from app.calc import add\n>>> add(1, 2)\n3\n",
        "docs/other.md": ">>> import json\n",
    }
    res = _affected(tmp_path, base, PY_EDIT)
    assert res["affected_tests"] == ["docs/usage.md"], res["incomplete_reason"]
