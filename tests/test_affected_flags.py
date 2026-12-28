"""An affected-test answer is marked incomplete only where a test can really be missing:
each narrowed reason keeps the cases it is right about."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

from repo2graph.graphdiff import _source, _starts_program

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


# --- "tests here start programs": real calls only, per language


@pytest.mark.parametrize(
    "name, code",
    [
        ("t.py", '"""Runs subprocess."""\n\ndef f():\n    """os.system(x)."""\n    return 1\n'),
        ("t.py", "def test_f():\n    pass  # subprocess.run(x)\n"),
        ("t.ts", "const greeting = `hello`;\n"),
        ("t.js", "// require('child_process')\n/* execa('x') */\n"),
        ("t.kt", "val keyword = `in`\n"),
        ("t.java", "class T {\n    @Test\n    void passthru() {}\n}\n"),
        ("t.java", "// new ProcessBuilder(x)\n/*\n * getRuntime().exec(x)\n */\n"),
        ("t.go", "// exec.Command is not used\nvar q = 1\n"),
        ("t.rs", "//! Command::new in a doc comment\nfn f() {}\n"),
        ("t.rb", "# system('x')\n=begin\nOpen3.capture3\n=end\n"),
        ("expected.stderr", "error: subprocess Command::new\n"),
        ("notes.txt", "call subprocess.run\n"),
    ],
)
def test_no_program_is_started_by_prose_or_names(tmp_path, name, code):
    (tmp_path / name).write_text(code, encoding="utf8")
    _source.cache_clear()
    assert not _starts_program(tmp_path, name)


@pytest.mark.parametrize(
    "name, code",
    [
        ("t.py", "def test_f():\n    subprocess.run(['app'])\n"),
        ("t.py", 'def f():\n    """Doc."""\n    os.system("app")\n'),
        ("t.py", 'script = """\nimport subprocess\n"""\n'),
        ("t.py", 'run(\n    """\nimport subprocess\n"""\n)\n'),
        ("t.py", 'url = "#"; subprocess.run([url])\n'),
        ("t.js", "const { exec } = require('node:child_process');\n"),
        ("t.ts", "await execa('node', ['cli.js']);\n"),
        ("t.ts", "const child = spawn('node');\n"),
        ("t.kt", 'val p = ProcessBuilder("app")\n'),
        ("t.java", 'String u = "//x"; new ProcessBuilder(u);\n'),
        ("t.go", 'cmd := exec.CommandContext(ctx, "app") // run it\n'),
        ("t.rs", "fn f<'a>(x: &'a str) { let q = '\"'; Command::new(\"app\"); }\n"),
        ("t.c", 'int main() { return system("./app"); }\n'),
        ("t.cs", 'Process.Start("app");\n'),
        ("t.swift", "let p = Process()\n"),
        ("t.php", "<?php\n$out = `./app`;\n"),
        ("t.rb", "out = `bin/app`\n"),
        ("t.rb", 'system("bin/app") # run\n'),
        ("t.pl", 'system("app");\n'),
        ("run", "#!/bin/sh\nout=`./app`\n"),
        ("t.sh", "./app\n"),
    ],
)
def test_a_program_start_is_still_seen(tmp_path, name, code):
    (tmp_path / name).write_text(code, encoding="utf8")
    _source.cache_clear()
    assert _starts_program(tmp_path, name)


@pytest.mark.parametrize(
    "body, flagged",
    [
        ('    """Not run through subprocess."""\n    assert 1\n', False),
        ("    subprocess.run(['app'])\n", True),
    ],
)
def test_a_test_that_really_starts_a_program_is_selected(tmp_path, body, flagged):
    files = {
        "app.py": "def helper():\n    return 1\n\n\ndef main():\n    print(helper())\n",
        "tests/test_app.py": "from app import helper\n\n\ndef test_h():\n    helper()\n",
        "tests/test_run.py": f"def test_r():\n{body}",
    }
    res = _affected(tmp_path, files, "app.py", "return 1", "return 2")
    assert res["affected_tests"] == ["tests/test_app.py", "tests/test_run.py"][: 1 + flagged]
    assert not res["truncated"], res["incomplete_reason"]


def test_a_helper_that_starts_the_program_for_no_known_test_is_reported(tmp_path):
    files = {
        "app.py": "def helper():\n    return 1\n\n\ndef main():\n    print(helper())\n",
        "tests/test_app.py": "from app import helper\n\n\ndef test_h():\n    helper()\n",
        "tests/run_all.py": "import subprocess\n\nsubprocess.run(['app'])\n",
    }
    res = _affected(tmp_path, files, "app.py", "return 1", "return 2")
    assert res["affected_tests"] == ["tests/test_app.py"]
    assert "tests/run_all.py" in res["incomplete_reason"]


# --- "calls were skipped as builtin names": only where the name is that language's builtin


def _twelve_getters(tmp_path, ext, one, test):
    """Twelve classes with a `get`, and a test calling `get` on a value nothing types."""
    files = {f"src/S{i}.{ext}": one.format(i=i) for i in range(12)}
    path = "tests/GetTest." + ext if ext == "php" else "tests/test_get." + ext
    files[path] = test
    if ext == "py":  # left out, and it may load any of them
        files["tests/test_far.py"] = "def test_far(m):\n    __import__(m)\n"
    res = _affected(tmp_path, files, f"src/S3.{ext}", "return 3", "return 99")
    return path, res


def test_php_get_is_no_builtin(tmp_path):
    path, res = _twelve_getters(
        tmp_path,
        "php",
        "<?php\nclass S{i} {{\n    public function get() {{\n        return {i};\n    }}\n}}\n",
        "<?php\nclass GetTest {\n    public function testGet($x) {\n        $x->get();\n    }\n}\n",
    )
    assert res["affected_tests"] == [path]
    assert "builtin" not in res["incomplete_reason"]


def test_python_get_is_still_skipped_but_for_a_test_that_may_load_it(tmp_path):
    _, res = _twelve_getters(
        tmp_path,
        "py",
        "class S{i}:\n    def get(self):\n        return {i}\n",
        "def test_get(x):\n    x.get()\n",
    )
    assert res["shadowed_builtin_skipped"] and not res["truncated"]
    assert res["affected_tests"] == ["tests/test_far.py", "tests/test_get.py"]


# --- a test that starts a script rests on what the script imports


def _spawned(tmp_path, spelling):
    files = {
        "lib/cmd.js": "function help() {\n  return 1;\n}\nmodule.exports = { help };\n",
        "index.js": "const { help } = require('./lib/cmd.js');\nexports.help = help;\n",
        "tests/fixtures/pm": (
            "#!/usr/bin/env node\nconst { help } = require('../../index.js');\nhelp();\n"
        ),
        "tests/sub.test.js": (
            "const path = require('path');\nconst { execFile } = require('child_process');\n"
            f"const pm = {spelling};\ntest('runs', () => execFile('node', [pm]));\n"
        ),
    }
    return _affected(tmp_path, files, "lib/cmd.js", "return 1", "return 2")


@pytest.mark.parametrize(
    "spelling",
    [
        "path.join(__dirname, './fixtures/pm')",
        "path.join(import.meta.dirname, 'fixtures', 'pm')",
        "`${__dirname}/fixtures/pm`",
        "'tests/fixtures/pm'",
    ],
)
def test_a_started_script_links_its_test_to_what_it_imports(tmp_path, spelling):
    assert _spawned(tmp_path, spelling)["affected_tests"] == ["tests/sub.test.js"]


def test_a_test_that_only_names_a_script_may_load_it(tmp_path):
    files = {
        "lib/cmd.js": "function help() {\n  return 1;\n}\nmodule.exports = { help };\n",
        "scripts/pm.js": "const { help } = require('../lib/cmd.js');\nhelp();\n",
        "lib/util.js": "module.exports = (f) => f;\n",
        "tests/read.test.js": "const f = require('../lib/util');\ntest('reads', () => f('scripts/pm.js'));\n",
    }
    res = _affected(tmp_path, files, "lib/cmd.js", "return 1", "return 2")
    assert res["affected_tests"] == ["tests/read.test.js"]


def test_a_started_python_script_links_its_test(tmp_path):
    files = {
        "lib.py": "def f():\n    return 1\n",
        "scripts/run.py": "from lib import f\n\nf()\n",
        "tests/test_cli.py": (
            "import subprocess\nimport sys\nfrom pathlib import Path\n\n\ndef test_run():\n"
            '    script = Path(__file__).parent.parent / "scripts" / "run.py"\n'
            "    subprocess.run([sys.executable, str(script)], check=True)\n"
        ),
    }
    res = _affected(tmp_path, files, "lib.py", "return 1", "return 2")
    assert res["affected_tests"] == ["tests/test_cli.py"]


# --- "code the graph has no link to names function(s)": only a use nothing else explains


def _unlinked(tmp_path, other):
    files = {
        "src/main/java/p/Alpha.java": (
            "package p;\n\npublic class Alpha {\n    int put() {\n        return 1;\n    }\n}\n"
        ),
        "src/main/java/p/Other.java": f"package p;\n\npublic class Other {{\n{other}\n}}\n",
    }
    return _affected(tmp_path, files, "src/main/java/p/Alpha.java", "return 1", "return 2")


@pytest.mark.parametrize(
    "other",
    [
        '    void log() {\n        // put it back\n        warn("could not put it back");\n    }',
        "    void put(int key) {\n        store(key);\n    }",
        "    int put() {\n        return 2;\n    }\n\n    void use() {\n        this.put();\n    }",
        "    /** put */\n    int size() {\n        return 0; /* put */\n    }",
    ],
)
def test_a_name_in_prose_a_declaration_or_a_bound_call_is_no_missing_link(tmp_path, other):
    res = _unlinked(tmp_path, other)
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    "other",
    [
        '    void use(Object o) {\n        o.getClass().getDeclaredMethod("put");\n    }',
        "    void use(Alpha a) {\n        total(a.put);\n    }",
        "    int put() {\n        return 2;\n    }\n\n"
        "    void use(Object o) {\n        this.put();\n        run(o, put);\n    }",
    ],
)
def test_a_use_nothing_binds_is_still_a_missing_link(tmp_path, other):
    res = _unlinked(tmp_path, other)
    assert res["truncated"] and "no link" in res["incomplete_reason"], res


# --- a vitest set-up file runs for the tests its own `include` names


def _setup(tmp_path, config, extra=None):
    """Two tests; the set-up file imports the edited module, neither test does."""
    files = {
        "src/flag.ts": "export function on() {\n  return 1;\n}\n",
        "setup.ts": "import { on } from './src/flag';\non();\n",
        "compiled/a.test.ts": "import { it } from 'vitest';\nit('a', () => {});\n",
        "src/util.ts": "export const u = 1;\n",
        "package.json": '{"devDependencies": {"vitest": "2"}}\n',
        "plain/b.test.ts": "import { it } from 'vitest';\nimport { u } from '../src/util';\nit('b', () => u);\n",
        "vitest.config.ts": config,
        **(extra or {}),
    }
    res = _affected(tmp_path, files, "src/flag.ts", "return 1", "return 2")
    return res["affected_tests"]


_INCLUDE = "include: ['compiled/**/*.test.ts']"
_EVERY = ["compiled/a.test.ts", "plain/b.test.ts"]


@pytest.mark.parametrize(
    "config",
    [
        f"export default {{ test: {{ {_INCLUDE}, setupFiles: ['./setup.ts'] }} }};\n",
        "export default { test: { projects: [ 'packages/*', { extends: true, test: {\n"
        f"  {_INCLUDE}, setupFiles: [resolve(__dirname, 'setup.ts')] }} }} ],\n"
        "  typecheck: { include: ['**/*.ts'] } } };\n",
    ],
)
def test_set_up_file_is_limited_to_the_include_beside_it(tmp_path, config):
    assert _setup(tmp_path, config) == ["compiled/a.test.ts"]


@pytest.mark.parametrize(
    "config, extra",
    [
        ("export default { test: { setupFiles: ['./setup.ts'] } };\n", None),
        (
            f"export default {{ test: {{ {_INCLUDE} }}, x: {{ setupFiles: './setup.ts' }} }};\n",
            None,
        ),
        (
            f"export default {{ test: {{ ...base, {_INCLUDE}, setupFiles: './setup.ts' }} }};\n",
            None,
        ),
        ("export default { test: { include: patterns, setupFiles: './setup.ts' } };\n", None),
        (
            f"export default {{ test: {{ {_INCLUDE}, setupFiles: './setup.ts' }} }};\n",
            {
                "plain/vitest.config.ts": "import base from '../vitest.config';\nexport default base;\n"
            },
        ),
        (
            f"export default {{ test: {{ {_INCLUDE}, setupFiles: './setup.ts' }} }};\n",
            {"package.json": '{"scripts": {"t": "mocha --require ./setup.ts plain/*.ts"}}\n'},
        ),
    ],
)
def test_set_up_file_that_may_run_for_more_selects_every_test(tmp_path, config, extra):
    assert _setup(tmp_path, config, extra) == _EVERY
