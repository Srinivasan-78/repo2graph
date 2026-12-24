"""An affected-test answer is marked incomplete only where a test can really be missing:
each narrowed reason keeps the cases it is right about."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

_MAIN = "src/commonMain/kotlin/C.kt"
_SCENARIO = "it/kotlin/Scenario.kt"


def _gradle(tmp_path, statement, extra=None):
    files = {
        "build.gradle.kts": f'sourceSets {{\n    named("androidTest") {{\n{statement}\n    }}\n}}\n',
        _MAIN: "class C {\n    fun f(): Int {\n        return 1\n    }\n}\n",
        _SCENARIO: "class Scenario {\n    fun run() {\n        C().f()\n    }\n}\n",
        **(extra or {}),
    }
    return _affected(tmp_path, files, _MAIN, "return 1", "return 2")


@pytest.mark.parametrize(
    "statement",
    [
        'java.srcDirs(\n    project.file("src/commonMain/kotlin"), // was ) "old/x"\n'
        '    project.file("it/kotlin")\n)',
        "java.srcDirs = [\n    'it/kotlin', /* ) */\n    'other)',\n]",
        'java.srcDirs = listOf(\n    "it/kotlin",\n)',
        'kotlin.setSrcDirs(setOf(\n    "it/kotlin"\n))',
        "java.srcDirs 'other',\n    'it/kotlin'",
        'java.srcDir(\n    "it/kotlin"\n)',
        'kotlin.srcDirs +=\n    "it/kotlin"',
        'kotlin.srcDirs\n    .add("it/kotlin")',
        'java.srcDir("it/kotlin"); java.srcDir("other")',
    ],
)
def test_gradle_source_dirs_over_several_lines(tmp_path, statement):
    res = _gradle(tmp_path, statement)
    # The main folder a test set also compiles holds no tests: `C.kt` is not one.
    assert res["affected_tests"] == [_SCENARIO]
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    "statement",
    [
        'java.srcDirs(\n    sharedTests,\n    "it/kotlin"\n)',
        'java.srcDirs(\n    rootProject.file("it/kotlin")\n)',
        'java.srcDirs(\n    "$shared/kotlin"\n)',
        "java.srcDirs = extraDirs",
        'java.srcDirs(\n    File(rootDir, "it/kotlin")\n)',
    ],
)
def test_gradle_source_dir_that_is_no_literal_stays_flagged(tmp_path, statement):
    res = _gradle(tmp_path, statement)
    assert res["truncated"] and "gradle" in res["incomplete_reason"]


def test_gradle_annotated_test_in_a_main_folder_is_selected(tmp_path):
    path = "src/jvmMain/kotlin/Check.kt"
    check = "class Check {\n    @Test\n    fun run() {\n        C().f()\n    }\n}\n"
    res = _gradle(tmp_path, 'java.srcDirs(\n    "src/jvmMain/kotlin"\n)', {path: check})
    assert path in res["affected_tests"]
