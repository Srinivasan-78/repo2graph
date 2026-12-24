"""Round 8 affected-tests findings (R8T-1..8): the script-argument reader, a test
classification that hid real tests, and configs that name sources as tests."""

from __future__ import annotations

import json

import pytest
from test_cr7_tw import _affected, _git

from repo2graph.cli import main

OPS = {
    "src/calc.js": "export function add(a, b) {\n  return a + b;\n}\n",
    "src/registry.js": "import { add } from './calc.js';\nexport const OPS = { up: add };\n",
    "src/use.js": (
        "import { OPS } from './registry.js';\n"
        "export function run(n) {\n  return OPS[n](1, 2);\n}\n"
    ),
    "test/use.test.js": "import { run } from '../src/use.js';\nit('u', () => run('up'));\n",
    "test/calc.test.js": "import { add } from '../src/calc.js';\nit('a', () => add(1, 2));\n",
}
BOTH = ["test/calc.test.js", "test/use.test.js"]


def _ops(tmp_path, scripts):
    files = {**OPS, "package.json": json.dumps({"scripts": scripts})}
    return _affected(tmp_path, files, "src/calc.js", "a + b", "a - b")


@pytest.mark.parametrize(
    "scripts",
    [
        {"lint": "eslint --env mocha src test", "test": "mocha"},
        {"lint": "eslint --plugin mocha .", "test": "mocha"},
        {"test": "jest --collectCoverageFrom 'src/**/*.js'"},
        {"test": "vitest run --coverage --coverage.include 'src/**'"},
    ],
)
def test_sources_are_not_read_as_test_arguments(tmp_path, scripts):
    assert _ops(tmp_path, scripts)["affected_tests"] == BOTH


def test_a_source_wrongly_called_a_test_hides_nothing(tmp_path):
    res = _ops(tmp_path, {"test": "mocha 'src/**/*.js' 'test/**/*.js'"})
    assert set(BOTH) <= set(res["affected_tests"])


def test_a_word_an_unknown_flag_may_take_is_flagged(tmp_path):
    res = _ops(tmp_path, {"test": "mocha --brand-new test/"})
    assert res["truncated"] is True
    assert "could not be applied" in res["incomplete_reason"]


@pytest.mark.parametrize(
    "script",
    [
        "mocha --loader ts-node/esm 'test/**/*.test.js'",
        "mocha --import tsx/esm 'test/**/*.test.js'",
        "jest 'calc|use'",
        "jest --testMatch '**/*.test.js' 2>&1 | tee out.log",
        "nyc --reporter lcov mocha --exit test/ && echo 'a;b'",
    ],
)
def test_ordinary_scripts_are_read_without_a_flag(tmp_path, script):
    res = _ops(tmp_path, {"test": script})
    assert res["affected_tests"] == BOTH
    assert "could not be applied" not in res["incomplete_reason"]


def test_quoted_extglob_testmatch_is_reported_whole(tmp_path):
    res = _ops(tmp_path, {"test": "jest --testMatch '**/*.(spec|test).js'"})
    assert "(`**/*.(spec|test).js`)" in res["incomplete_reason"]


def test_karma_global_script_is_flagged(tmp_path):
    files = {
        "karma.conf.js": (
            "module.exports = (c) => c.set({ files: ['src/**/*.js', 'test/**/*.js'] });\n"
        ),
        "src/calc.js": "function add(a, b) {\n  return a + b;\n}\n",
        "test/calc.spec.js": "describe('a', () => { it('b', () => { add(1, 2); }); });\n",
    }
    res = _affected(tmp_path, files, "src/calc.js", "a + b", "a - b")
    assert res["truncated"] is True
    assert "global script" in res["incomplete_reason"]


def test_phpunit_coverage_directory_is_not_a_test_directory(tmp_path):
    files = {
        "phpunit.xml.dist": (
            '<phpunit><testsuites><testsuite name="a"><directory>tests</directory>'
            "</testsuite></testsuites>\n"
            '<source><include><directory suffix=".php">src</directory></include></source>'
            "</phpunit>\n"
        ),
        "src/C.php": "<?php\nclass C {\n    public function a() {\n        return 1;\n    }\n}\n",
    }
    res = _affected(tmp_path, files, "src/C.php", "return 1", "return 2")
    assert res["affected_tests"] == []


@pytest.mark.parametrize(
    "block",
    [
        'val commonMain by getting { kotlin.srcDir("src/shared/kotlin") }',
        'commonMain {\n    kotlin.srcDir("src/shared/kotlin")\n}',
        'getByName("debug") { java.srcDirs("src/shared/kotlin") }',
        'val main by getting { kotlin.srcDir("src/shared/kotlin") }',
    ],
)
def test_gradle_production_source_set_is_not_a_test(tmp_path, block):
    path = "src/shared/kotlin/C.kt"
    files = {
        "build.gradle.kts": f"sourceSets {{\n{block}\n}}\n",
        path: "class C {\n    fun f(): Int {\n        return 1\n    }\n}\n",
    }
    assert _affected(tmp_path, files, path, "return 1", "return 2")["affected_tests"] == []


@pytest.mark.parametrize(
    "build",
    [
        'sourceSets {\n val jvmTest by getting { kotlin.srcDir("it/kotlin") }\n}\n',
        "testing { suites { val e2e by registering(JvmTestSuite::class) } }\n"
        'sourceSets {\n named("e2e") { java.srcDir("it/kotlin") }\n}\n',
    ],
)
def test_gradle_test_sets_still_count(tmp_path, build):
    files = {
        "build.gradle.kts": build,
        "src/main/kotlin/C.kt": "class C {\n    fun f(): Int {\n        return 1\n    }\n}\n",
        "it/kotlin/Scenario.kt": "class Scenario {\n    fun run() {\n        C().f()\n    }\n}\n",
    }
    res = _affected(tmp_path, files, "src/main/kotlin/C.kt", "return 1", "return 2")
    assert res["affected_tests"] == ["it/kotlin/Scenario.kt"]


def test_index_status_rejects_the_format_query_rejects(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl"])
    path = out / "agent" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf8"))
    manifest["format"] = "repo2graph/999"
    path.write_text(json.dumps(manifest), encoding="utf8")
    capsys.readouterr()
    try:
        rc = main(["index-status", "-r", str(repo), "-o", str(out), "--check"])
    except SystemExit as exc:
        rc = exc.code
    out_text = capsys.readouterr().out
    assert rc == 1
    assert "Unsupported index format" in out_text
