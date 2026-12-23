"""Round 7 affected-tests findings (R7S-8..13): a runner's config or arguments name a
test the path conventions do not."""

from __future__ import annotations

import json
import subprocess

import pytest

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _affected(tmp_path, files, path, old, new):
    repo = tmp_path / "repo"
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl"])
    (repo / path).write_text(files[path].replace(old, new), encoding="utf8")
    return find_affected_tests(Index(out), base_commit="HEAD", repo_path=repo)


JS = {
    "lib/m.js": "function f() {\n  return 1;\n}\nmodule.exports = { f };\n",
    "checks/one.js": "const { f } = require('../lib/m');\nit('f', () => f());\n",
}


def _js(tmp_path, script, extra=None):
    pkg = json.dumps({"scripts": {"test": script}})
    files = {**JS, "package.json": pkg, **(extra or {})}
    return _affected(tmp_path, files, "lib/m.js", "return 1", "return 2")


def test_phpunit_testsuite_file_entry(tmp_path):
    files = {
        "phpunit.xml.dist": (
            '<phpunit><testsuites><testsuite name="a">\n'
            "<file>checks/smoke.php</file>\n"
            "</testsuite></testsuites></phpunit>\n"
        ),
        "src/C.php": "<?php\nclass C {\n    public function a() {\n        return 1;\n    }\n}\n",
        "checks/smoke.php": "<?php\nfunction smoke() {\n    (new C())->a();\n}\n",
    }
    res = _affected(tmp_path, files, "src/C.php", "return 1", "return 2")
    assert res["affected_tests"] == ["checks/smoke.php"]


@pytest.mark.parametrize(
    "script",
    [
        "mocha checks/",
        "mocha --timeout 5000 'checks/**/*.js'",
        "cross-env A=1 nyc mocha -r dotenv/config checks",
        "vitest run 'checks/*.js'",
    ],
)
def test_runner_positional_paths_in_scripts(tmp_path, script):
    res = _js(tmp_path, script)
    assert res["affected_tests"] == ["checks/one.js"]


@pytest.mark.parametrize("script", ["mocha nowhere/", "mocha 'checks/*.@(js|ts)'", "mocha $DIR"])
def test_runner_argument_not_understood_is_flagged(tmp_path, script):
    res = _js(tmp_path, script)
    assert res["truncated"] is True
    assert "could not be applied" in res["incomplete_reason"]


@pytest.mark.parametrize("flag", ["-c cfg/j.json", "--config=cfg/j.json"])
def test_jest_config_passed_in_script(tmp_path, flag):
    config = '{"rootDir": "..", "testMatch": ["<rootDir>/checks/*.js"]}'
    res = _js(tmp_path, f"jest {flag}", {"cfg/j.json": config})
    assert res["affected_tests"] == ["checks/one.js"]


@pytest.mark.parametrize(
    "script", ["jest --testMatch '**/checks/*.js'", "jest --testRegex /checks/"]
)
def test_jest_pattern_in_script(tmp_path, script):
    assert _js(tmp_path, script)["affected_tests"] == ["checks/one.js"]


def test_jest_config_that_is_missing_is_flagged(tmp_path):
    res = _js(tmp_path, "jest -c gen/j.json")
    assert res["truncated"] is True
    assert "gen/j.json" in res["incomplete_reason"]


def test_a_plain_runner_script_is_not_flagged(tmp_path):
    res = _js(tmp_path, "jest --coverage -w 4 --ci > out.txt")
    assert "could not be applied" not in res["incomplete_reason"]


JAVA_MAIN = "package com.x;\n\npublic class C {\n    int f() {\n        return 1;\n    }\n}\n"


def _java(tmp_path, build, test_path, annotation):
    files = {
        "build.gradle.kts": build,
        "src/main/java/com/x/C.java": JAVA_MAIN,
        test_path: (
            "package com.x;\n\npublic class CScenario {\n"
            f"    {annotation}void run() {{\n        new C().f();\n    }}\n}}\n"
        ),
    }
    return _affected(tmp_path, files, "src/main/java/com/x/C.java", "return 1", "return 2")


def test_gradle_custom_source_set_annotated_test(tmp_path):
    path = "src/e2e/java/com/x/CScenario.java"
    res = _java(tmp_path, 'sourceSets { create("e2e") }\n', path, "@Test ")
    assert res["affected_tests"] == [path]


def test_gradle_declared_source_dir(tmp_path):
    path = "it/java/com/x/CScenario.java"
    build = 'sourceSets {\n    integrationTest {\n        java.srcDir("it/java")\n    }\n}\n'
    assert _java(tmp_path, build, path, "")["affected_tests"] == [path]


@pytest.mark.parametrize("addopts", ["-o python_files=check_*.py", "-opython_files=check_*.py -q"])
def test_pytest_python_files_override_in_addopts(tmp_path, addopts):
    files = {
        "pytest.ini": f"[pytest]\naddopts = {addopts}\n",
        "m.py": "def f():\n    return 1\n",
        "checks/check_a.py": "from m import f\n\n\ndef test_f():\n    assert f() == 1\n",
    }
    res = _affected(tmp_path, files, "m.py", "return 1", "return 2")
    assert res["affected_tests"] == ["checks/check_a.py"]


def test_cargo_test_target_path_is_selected(tmp_path):
    files = {
        "Cargo.toml": (
            '[package]\nname = "c"\nversion = "0.1.0"\n\n'
            '[[test]]\nname = "x"\npath = "checks/x.rs"\n'
        ),
        "src/lib.rs": "pub fn f() -> i32 {\n    1\n}\n",
        "checks/x.rs": "use c::f;\n\n#[test]\nfn t() {\n    assert_eq!(f(), 1);\n}\n",
    }
    res = _affected(tmp_path, files, "src/lib.rs", "    1", "    2")
    assert res["affected_tests"] == ["checks/x.rs"]
    assert "inside source files" not in res["incomplete_reason"]
