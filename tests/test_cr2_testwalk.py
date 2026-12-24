"""A test that exercises changed code is selected, or the selection says it is incomplete."""

from __future__ import annotations

import subprocess

import pytest

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _affected(tmp_path, base, change):
    root, out = tmp_path / "repo", tmp_path / "idx"
    for files in (base, change):
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf8", newline="\n")
        if files is base:
            _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "c")
    main(["build", str(root), "-o", str(out), "--formats", "jsonl"])
    return find_affected_tests(Index(out), base_commit="HEAD~1", repo_path=root)


PY = {
    "app/__init__.py": "",
    "app/core.py": "def price(x):\n    return x * 2\n",
}
PY_EDIT = {"app/core.py": "def price(x):\n    return x * 3\n"}
PY_TEST = "from app.core import price\n\n\ndef test_a():\n    assert price(1) == 2\n"


def test_an_ordinary_change_stays_complete(tmp_path):
    res = _affected(tmp_path, {**PY, "tests/test_core.py": PY_TEST}, PY_EDIT)
    assert res["affected_tests"] == ["tests/test_core.py"]
    assert res["truncated"] is False, res["incomplete_reason"]


LIB = "pub fn price(x: i32) -> i32 {\n    x * 2\n}\n"
CARGO = {"Cargo.toml": '[package]\nname = "ex"\nversion = "0.1.0"\nedition = "2021"\n'}


@pytest.mark.parametrize(
    "tail",
    [
        "\n#[cfg(test)]\nmod checks {\n    use super::*;\n    #[test]\n    fn it() { price(1); }\n}\n",
        "\n#[tokio::test]\nasync fn works() { price(1); }\n",
        "\n#[cfg(test)]\nmod tests {\n    use super::*;\n    proptest! {\n        #[test]\n"
        "        fn any(x in 0..3) { price(x); }\n    }\n}\n",
    ],
)
def test_rust_in_source_tests_are_reported(tmp_path, tail):
    edit = {"src/lib.rs": LIB.replace("* 2", "* 3") + tail}
    res = _affected(tmp_path, {**CARGO, "src/lib.rs": LIB + tail}, edit)
    assert res["truncated"] is True
    assert "cannot select" in res["incomplete_reason"]


@pytest.mark.parametrize(
    "decl",
    ["const Rate = 2\n", "var Rate = 2\n", "const (\n\tZero = iota + 2\n\tRate\n)\n"],
)
def test_go_package_value_selects_sibling_test(tmp_path, decl):
    base = {
        "go.mod": "module ex\n\ngo 1.22\n",
        "core/c.go": "package core\n\n" + decl,
        "core/core.go": "package core\n\nfunc Price(x int) int {\n\treturn x * Rate\n}\n",
        "core/core_test.go": 'package core\n\nimport "testing"\n\n'
        "func TestX(t *testing.T) { Price(1) }\n",
    }
    res = _affected(tmp_path, base, {"core/c.go": "package core\n\n" + decl.replace("2", "3")})
    assert "core/core_test.go" in res["affected_tests"], res


def test_an_unused_package_value_is_reported(tmp_path):
    base = {"go.mod": "module ex\n\ngo 1.22\n", "core/c.go": "package core\n\nconst Rate = 2\n"}
    res = _affected(tmp_path, base, {"core/c.go": "package core\n\nconst Rate = 3\n"})
    assert "Rate" in res["incomplete_reason"]


def test_each_package_has_its_own_pytest_config(tmp_path):
    base = {
        "svc/pytest.ini": "[pytest]\npython_files = check_*.py\n",
        "svc/a.py": "def price(x):\n    return x * 2\n",
        "svc/check_a.py": "from a import price\n\n\ndef test_a():\n    assert price(1) == 2\n",
    }
    res = _affected(tmp_path, base, {"svc/a.py": "def price(x):\n    return x * 3\n"})
    assert res["affected_tests"] == ["svc/check_a.py"], res


@pytest.mark.parametrize("spec", ["cypress/e2e/a.cy.js", "e2e/app.e2e-spec.ts"])
def test_cypress_and_e2e_specs_are_tests(tmp_path, spec):
    base = {
        "src/core.js": "export function price(x) {\n  return x * 2;\n}\n",
        "src/page.js": "import { price } from './core.js';\n"
        "export class Page {\n  open() {\n    return price(1);\n  }\n}\n",
        spec: f"import {{ Page }} from '../{'../' if spec.count('/') > 1 else ''}src/page.js';\n"
        "it('p', () => new Page().open());\n",
    }
    edit = {"src/core.js": "export function price(x) {\n  return x * 3;\n}\n"}
    res = _affected(tmp_path, base, edit)
    assert spec in res["affected_tests"], res


@pytest.mark.parametrize(
    "name, text",
    [
        ("jest.config.js", "module.exports = { testMatch: ['**/*.check.js'] };\n"),
        ("vitest.config.ts", "export default { test: { include: ['**/*.check.js'] } };\n"),
        ("package.json", '{"jest": {"testRegex": "check"}}\n'),
    ],
)
def test_custom_js_patterns_are_reported(tmp_path, name, text):
    base = {name: text, "src/core.js": "export function price(x) {\n  return x * 2;\n}\n"}
    edit = {"src/core.js": "export function price(x) {\n  return x * 3;\n}\n"}
    res = _affected(tmp_path, base, edit)
    assert "test patterns" in res["incomplete_reason"], res


CHECK = "from app.core import price\n\n\ndef test_a():\n    assert price(1) == 2\n"


@pytest.mark.parametrize(
    "config, text, test_file, test",
    [
        (".pytest.ini", "[pytest]\npython_files = check_*.py\n", "app/check_core.py", CHECK),
        ("pytest.toml", "[pytest]\npython_files = ['check_*.py']\n", "app/check_core.py", CHECK),
        (
            "pyproject.toml",
            "[tool.pytest]\npython_files = ['check_*.py']\n",
            "app/check_core.py",
            CHECK,
        ),
        ("pytest.ini", "[pytest]\npython_files = checks/*.py\n", "checks/core.py", CHECK),
        (
            "pytest.ini",
            "[pytest]\npython_files = check_*.py\npython_functions = check_*\n",
            "app/check_core.py",
            CHECK.replace("def test_a", "def check_a"),
        ),
    ],
)
def test_pytest_collection_settings(tmp_path, config, text, test_file, test):
    res = _affected(tmp_path, {**PY, config: text, test_file: test}, PY_EDIT)
    assert test_file in res["affected_tests"], res


def test_a_doctest_module_is_selected(tmp_path):
    doc = 'def price(x):\n    """\n    >>> price(1)\n    2\n    """\n    return x * 2\n'
    base = {"app/core.py": doc, "pytest.ini": "[pytest]\naddopts = --doctest-modules\n"}
    res = _affected(tmp_path, base, {"app/core.py": doc.replace("x * 2", "x * 3")})
    assert res["affected_tests"] == ["app/core.py"], res
