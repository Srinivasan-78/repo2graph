"""Round 13: edits to functions run through a value, an instance or an attribute, which a
comparison with per-test coverage showed `diff --affected-tests` silently missing."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

from repo2graph.imports import import_targets
from repo2graph.parse import parse_import_details

TEST = ["tests/test_it.py"]

CALLBACK = {
    "cli/__init__.py": "from cli._main import main\n",
    "cli/_main.py": (
        "import click\n\n\ndef show_help(ctx, param, value):\n    print('help')\n\n\n"
        "@click.command()\n@click.option('--hi', callback=show_help)\ndef main(hi):\n"
        "    print(hi)\n"
    ),
    "tests/test_it.py": (
        "import cli\nfrom click.testing import CliRunner\n\n\ndef test_help():\n"
        "    CliRunner().invoke(cli.main, ['--hi'])\n"
    ),
}

# Nothing the tests touch names `Provider`: only the attribute leads to `response`.
PROVIDER = {
    "lib/provider.py": (
        "class Provider:\n    mimetype = 'application/json'\n\n"
        "    def response(self):\n        return self.mimetype\n"
    ),
    "lib/app.py": "def jsonify(app):\n    return app.json.response()\n",
    "tests/test_it.py": (
        "from lib.app import jsonify\n\n\ndef test_it():\n    assert jsonify(make_app())\n"
    ),
}

MIDDLEWARE = {
    "web/errors.py": (
        "class ErrorMiddleware:\n    def __init__(self, app):\n        self.app = app\n\n"
        "    def __call__(self, scope):\n        return self.app(scope)\n"
    ),
    "web/app.py": (
        "from web.errors import ErrorMiddleware\n\n\ndef build(app):\n"
        "    for cls in [ErrorMiddleware]:\n        app = cls(app)\n    return app\n"
    ),
    "tests/test_it.py": (
        "from web.app import build\n\n\ndef test_it():\n    assert build(len)('a') == 1\n"
    ),
}

# The class attribute holding the class sits far below the `class` line.
STORED = {
    "lib/config.py": "class Config:\n    def __init__(self):\n        self.x = 1\n",
    "lib/app.py": (
        "from lib.config import Config\n\n\nclass App:\n"
        + "".join(
            f"    def m{i}(self):\n        return 'padding padding {i}'\n\n" for i in range(300)
        )
        + "    config_class = Config\n\n    def make(self):\n        return self.config_class()\n"
    ),
    "lib/run.py": "def run(app):\n    return app.make()\n",
    "tests/test_it.py": "from lib.run import run\n\n\ndef test_it():\n    assert run(fake())\n",
}

ALIAS = {
    "lib/box.py": (
        "class Box:\n    def _get(self):\n        return 1\n\n    value = property(_get)\n"
    ),
    "lib/use.py": "def read(box):\n    return box.value\n",
    "tests/test_it.py": "from lib.use import read\n\n\ndef test_it():\n    assert read(fake())\n",
}

# `report = _aborted` far enough down `main` to be in a later chunk of it.
LATE = {
    "lib/core.py": (
        "def _aborted():\n    print('a')\n\n\ndef main(flag):\n"
        + "".join(f"    value_{i} = str({i}) + 'padding padding padding'\n" for i in range(400))
        + "    try:\n        pass\n    except (OSError, ValueError) as e:\n"
        "        report = _aborted\n    if flag in (1, 2):\n        report()\n"
    ),
    "lib/run.py": "from lib.core import main\n\n\ndef run():\n    main(1)\n",
    "tests/test_it.py": "from lib.run import run\n\n\ndef test_it():\n    run()\n",
}

LOCAL_IMPORT = {
    "lib/__init__.py": "from lib.ui import pager as pager\n",
    "lib/_impl.py": "def pager():\n    return 1\n",
    "lib/ui.py": "def pager():\n    from ._impl import pager\n\n    return pager()\n",
    "tests/test_it.py": "import lib\n\n\ndef test_it():\n    assert lib.pager() == 1\n",
}

# Only a test calls `dumps` by name; the app hands the module's instance to a library.
INSTANCE = {
    "lib/tag.py": "class Serializer:\n    def dumps(self, v):\n        return str(v)\n",
    "lib/sessions.py": (
        "from lib.tag import Serializer\n\nserializer = Serializer()\n\n\n"
        "def save(sign, v):\n    return sign(serializer, v)\n"
    ),
    "tests/test_it.py": (
        "from lib.sessions import save\n\n\ndef test_it():\n    assert save(sign, 1)\n"
    ),
    "tests/test_tag.py": (
        "from lib.tag import Serializer\n\n\ndef test_it():\n    s = Serializer()\n"
        "    assert s.dumps(1)\n"
    ),
}


@pytest.mark.parametrize(
    ("files", "path", "old", "new", "expected"),
    [
        (CALLBACK, "cli/_main.py", "print('help')", "print('usage')", TEST),
        (PROVIDER, "lib/provider.py", "application/json", "text/json", TEST),
        (MIDDLEWARE, "web/errors.py", "return self.app(scope)", "return self.app(scope[:])", TEST),
        (STORED, "lib/config.py", "self.x = 1", "self.x = 2", TEST),
        (ALIAS, "lib/box.py", "return 1", "return 2", TEST),
        (LATE, "lib/core.py", "print('a')", "print('b')", TEST),
        (LOCAL_IMPORT, "lib/_impl.py", "return 1", "return 2", TEST),
        (INSTANCE, "lib/tag.py", "str(v)", "repr(v)", [*TEST, "tests/test_tag.py"]),
    ],
    ids=[
        "decorator-callback-then-value",
        "class-attribute-read-through-self",
        "call-dunder-of-a-listed-class",
        "class-stored-late-in-a-class-body",
        "property-bound-in-class-body",
        "value-use-in-a-later-chunk",
        "local-import-with-the-callers-name",
        "module-level-instance",
    ],
)
def test_edit_selects_the_tests_that_run_it(tmp_path, files, path, old, new, expected):
    res = _affected(tmp_path, files, path, old, new)
    assert set(expected) <= set(res["affected_tests"])


def test_an_implicit_protocol_method_selects_the_tests_that_may_run_it(tmp_path):
    files = {
        "lib/name.py": "class Name:\n    def __repr__(self):\n        return 'a'\n",
        "tests/test_it.py": (
            "from lib.name import Name\n\n\ndef test_it():\n    assert repr(Name())\n"
        ),
        "tests/test_far.py": "def test_far(m):\n    __import__(m)\n",  # left out, may load it
    }
    res = _affected(tmp_path, files, "lib/name.py", "return 'a'", "return 'b'")
    assert "tests/test_far.py" in res["affected_tests"]


def test_an_ordinary_edit_stays_complete(tmp_path):
    res = _affected(tmp_path, PROVIDER, "lib/provider.py", "return self.mimetype", "return 'x'")
    assert res["affected_tests"] == TEST
    assert not res["truncated"]


BARREL = {
    "lib/command.js": "export function cfg(k) {\n  return k;\n}\n",
    "index.js": (
        "import { cfg } from './lib/command.js';\nexport { cfg as configure };\nexport const make = () => 1;\n"
    ),
    "tests/a.test.js": (
        "import * as commander from '../index.js';\ntest('t', () => {\n  commander.configure('a');\n});\n"
    ),
}


def test_an_imported_name_exported_again_is_followed_to_its_importers(tmp_path):
    res = _affected(tmp_path, BARREL, "lib/command.js", "return k", "return [k]")
    assert res["affected_tests"] == ["tests/a.test.js"]


def test_go_stdlib_interface_method_with_only_a_guessed_caller_selects_its_package(tmp_path):
    files = {
        "go.mod": "module x\n",
        "e.go": (
            'package x\n\ntype E struct{ err error }\n\nfunc (e E) Error() string { return "e" }\n\n'
            "func (e E) Unwrap() error {\n\treturn e.err\n}\n"
        ),
        "errors_test.go": (
            'package x\n\nimport (\n\t"errors"\n\t"io"\n\t"testing"\n)\n\n'
            "func TestIs(t *testing.T) {\n\terrors.Is(E{io.EOF}, io.EOF)\n}\n"
        ),
        "w_test.go": (
            'package x\n\nimport "testing"\n\n'
            "func TestW(t *testing.T) {\n\tvar w interface{ Unwrap() error }\n\tw.Unwrap()\n}\n"
        ),
        "far_test.go": 'package x\n\nimport "testing"\n\nfunc TestFar(t *testing.T) {}\n',
    }
    res = _affected(tmp_path, files, "e.go", "return e.err", "return nil")
    assert {"errors_test.go", "w_test.go"} <= {*res["affected_tests"]}  # `errors.Is` unwraps


@pytest.mark.parametrize(
    "text",
    [
        lambda n: "import" + " " * n + "x",
        lambda n: "import a " * (n // 9),
        lambda n: "import {" + " a," * (n // 3),
        lambda n: "export default " + "a" * n + "(",
        lambda n: "export {" * (n // 8),
    ],
    ids=["spaces", "imports", "clause", "name", "braces"],
)
def test_reading_a_js_files_exports_is_linear(text):
    import time

    from repo2graph.graphdiff import _JS_BOUND_RE, _JS_OUT_RE

    def cpu(n: int) -> float:
        src, start = text(n), time.process_time()
        for rx in (_JS_BOUND_RE, _JS_OUT_RE):
            list(rx.finditer(src))
        return time.process_time() - start

    small, large = cpu(4000), cpu(16000)
    assert large < 0.2 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x


@pytest.mark.parametrize(
    "src, names",
    [
        ("import {A, b as c} from './x'", "{A, b as c}"),
        ("import type {\n  A,\n  B\n} from './x'", "{\n  A,\n  B\n}"),
        ("import * as ns from './x'", "* as ns"),
        ("import d, {e} from './x'", "d, {e}"),
    ],
)
def test_import_clauses_are_read_whole(src, names):
    from repo2graph.graphdiff import _JS_BOUND_RE

    assert next(_JS_BOUND_RE.finditer(src))["clause"] == names


JEST = {
    "jest.config.js": "module.exports = { testRegex: 'checks/.*\\\\.ts$' };\n",
    "src/core.ts": "export function price(x: number) {\n  return x * 2;\n}\n",
    "checks/core.ts": ("import { price } from '../src/core';\nit('p', () => {\n  price(1);\n});\n"),
}


def test_a_jest_test_regex_that_can_be_read_is_applied(tmp_path):
    res = _affected(tmp_path, JEST, "src/core.ts", "x * 2", "x * 3")
    assert res["affected_tests"] == ["checks/core.ts"]
    assert "test patterns" not in res["incomplete_reason"]


def test_an_import_attribute_names_no_module():
    raw = "import p from './package.json' with { type: 'json' };"
    assert import_targets(raw, "typescript") == ["./package.json"]
    assert [d.module for d in parse_import_details(raw, "typescript")] == ["./package.json"]


def test_a_skipped_guess_from_a_reached_caller_does_not_flag(tmp_path):
    files = {
        "lib/bag.py": (
            "class Bag:\n    def get(self, k):\n        return k\n\n\n"
            "class Box:\n    def get(self, k):\n        return k\n"
            + "".join(
                f"\n\nclass C{i}:\n    def get(self, k):\n        return k\n" for i in range(12)
            )
        ),
        "lib/use.py": (
            "from lib.bag import Bag\n\n\ndef read(d):\n    Bag().get(1)\n    return d.get(2)\n"
        ),
        "tests/test_it.py": "from lib.use import read\n\n\ndef test_it():\n    read({})\n",
    }
    res = _affected(
        tmp_path, files, "lib/bag.py", "return k\n\n\nclass Box", "return [k]\n\n\nclass Box"
    )
    assert res["affected_tests"] == TEST
    assert "shadowed builtin" not in res["incomplete_reason"]


def test_a_test_file_the_index_does_not_hold_is_selected(tmp_path):
    files = {
        "lib/core.js": "export function price(x) {\n  return x * 2;\n}\n",
        # A dotenv-like name: discovery keeps it out of the index as a secret file.
        "tests/options.env.test.js": (
            "import { price } from '../lib/core.js';\ntest('p', () => {\n  price(1);\n});\n"
        ),
        "tests/test_other.py": "def test_other():\n    pass\n",
    }
    res = _affected(tmp_path, files, "lib/core.js", "x * 2", "x * 3")
    assert res["affected_tests"] == ["tests/options.env.test.js"]


@pytest.mark.parametrize(
    "files, edited",
    [
        (
            {
                "pkg/__init__.py": "",
                "pkg/core.py": "class Box:\n    def size(self):\n        return 1\n",
                "tests/helpers.py": (
                    "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
                    "    from pkg.core import Box\n\n\ndef helper():\n    return 0\n"
                ),
                "tests/test_it.py": (
                    "from pkg.core import Box\n\n\ndef test_it():\n    Box().size()\n"
                ),
                "tests/test_other.py": (
                    "from tests.helpers import helper\n\n\ndef test_other():\n    helper()\n"
                ),
            },
            ("pkg/core.py", "return 1", "return 2"),
        ),
        (
            {
                "src/core.ts": "export function size() {\n  return 1;\n}\n",
                "tests/helpers.ts": (
                    "import type { size } from '../src/core';\nexport function helper() {}\n"
                ),
                "tests/it.test.ts": (
                    "import { size } from '../src/core';\ntest('a', () => {\n  size();\n});\n"
                ),
                "tests/other.test.ts": (
                    "import { helper } from './helpers';\ntest('b', () => {\n  helper();\n});\n"
                ),
            },
            ("src/core.ts", "return 1", "return 2"),
        ),
    ],
)
def test_nothing_is_forwarded_through_a_type_only_import(tmp_path, files, edited):
    res = _affected(tmp_path, files, *edited)
    assert [t for t in res["affected_tests"] if "other" in t] == []
    assert len(res["affected_tests"]) == 1


def test_a_function_held_under_an_alias_as_a_parameter_default_is_followed(tmp_path):
    files = {
        "src/utils.ts": "export function toString(v: any) {\n  return String(v);\n}\n",
        "src/item.ts": (
            "import { toString as toStringImpl } from './utils';\n\nexport class Item {\n"
            "  constructor(\n"
            "    // Not `toString`: that would override `Object.prototype.toString`.\n"
            "    private readonly stringify = toStringImpl,\n  ) {}\n\n"
            "  run(v: any) {\n    return this.stringify(v);\n  }\n}\n"
        ),
        "src/chain.ts": (
            "import { Item } from './item';\n\nexport function chain(v: any) {\n"
            "  return new Item().run(v);\n}\n"
        ),
        "tests/chain.test.ts": (
            "import { chain } from '../src/chain';\ntest('a', () => {\n  chain(1);\n});\n"
        ),
    }
    res = _affected(tmp_path, files, "src/utils.ts", "String(v)", "`${v}`")
    assert res["affected_tests"] == ["tests/chain.test.ts"]


@pytest.mark.parametrize(
    "binding",
    [
        "var up = require('./util').up;\n",
        "const shout = require('./util').up;\n",
        "var up = require('./util').up, down = require('./util').down;\n",
    ],
    ids=["same-name", "renamed", "two-declarators"],
)
def test_a_commonjs_function_bound_from_a_require_member_is_followed(tmp_path, binding):
    name = "shout" if "shout" in binding else "up"
    files = {
        "lib/util.js": (
            "exports.up = function (s) {\n  return s.toUpperCase();\n};\n\n"
            "exports.down = function (s) {\n  return s.toLowerCase();\n};\n"
        ),
        "lib/app.js": f"{binding}\nexports.go = function (s) {{\n  return {name}(s);\n}};\n",
        "test/app.js": (
            "var app = require('../lib/app');\nit('goes', function () {\n  app.go('a');\n});\n"
        ),
        "test/util.js": (
            "var util = require('../lib/util');\nit('ups', function () {\n  util.up('a');\n});\n"
        ),
    }
    res = _affected(tmp_path, files, "lib/util.js", "toUpperCase", "toLocaleUpperCase")
    assert {"test/app.js", "test/util.js"} <= set(res["affected_tests"])


def test_a_test_many_calls_away_is_selected_by_default(tmp_path):
    files = {
        "lib/chain.py": "def f0():\n    return 1\n"
        + "".join(f"\n\ndef f{i}():\n    return f{i - 1}()\n" for i in range(1, 12)),
        "tests/test_it.py": "from lib.chain import f11\n\n\ndef test_it():\n    assert f11()\n",
    }
    res = _affected(tmp_path, files, "lib/chain.py", "return 1", "return 2")
    assert res["affected_tests"] == TEST
    assert "max_hops" not in res["incomplete_reason"]


def test_go_constructors_of_a_stdlib_interface_implementation_are_followed(tmp_path):
    files = {
        "go.mod": "module x\n",
        "vfs/fs.go": (
            "package vfs\n\ntype FS struct{ dir string }\n\n"
            "func (f FS) Open(name string) (int, error) {\n\treturn 1, nil\n}\n"
        ),
        "render/render.go": (
            'package render\n\nimport (\n\t"html/template"\n\n\t"x/vfs"\n)\n\n'
            'func Load() {\n\ttemplate.ParseFS(vfs.FS{}, "*")\n}\n'
        ),
        "render/render_test.go": (
            'package render\n\nimport "testing"\n\nfunc TestLoad(t *testing.T) {\n\tLoad()\n}\n'
        ),
        "vfs/fs_test.go": (
            'package vfs\n\nimport "testing"\n\n'
            'func TestOpen(t *testing.T) {\n\tf := FS{}\n\tf.Open("a")\n}\n'
        ),
    }
    res = _affected(tmp_path, files, "vfs/fs.go", "return 1", "return 2")
    assert {"render/render_test.go", "vfs/fs_test.go"} <= set(res["affected_tests"])


def test_go_type_whose_getter_is_called_directly_does_not_pull_in_every_builder(tmp_path):
    files = {
        "go.mod": "module x\n",
        "v/v.go": (
            "package v\n\ntype V struct{}\n\nfunc New() *V {\n\treturn &V{}\n}\n\n"
            "func (v *V) Get(k string) int {\n\treturn 1\n}\n\n"
            "func (v *V) Other() int {\n\treturn 3\n}\n\n"
            'func (v *V) Sum() int {\n\treturn v.Get("a")\n}\n'
        ),
        "v/a_test.go": (
            'package v\n\nimport "testing"\n\nfunc TestSum(t *testing.T) {\n\tNew().Sum()\n}\n'
        ),
        "v/b_test.go": (
            'package v\n\nimport "testing"\n\nfunc TestOther(t *testing.T) {\n\tNew().Other()\n}\n'
        ),
    }
    res = _affected(tmp_path, files, "v/v.go", "return 1", "return 2")
    assert res["affected_tests"] == ["v/a_test.go"]


GO_MAIN = (
    'package main\n\nimport "fmt"\n\nfunc helper(x int) int {\n\treturn x + 1\n}\n\n'
    "func main() {\n\tfmt.Println(helper(1))\n}\n"
)
GO_RUN = 'import "os/exec"\n\nfunc RunApp() error {\n\treturn exec.Command("app").Run()\n}\n'
RUST_TEST = (
    "use std::process::Command;\n\n#[test]\nfn prints() {\n"
    '    Command::new(env!("CARGO_BIN_EXE_app")).output().unwrap();\n}\n'
)
RUST_MAIN = (
    'fn helper(x: i32) -> i32 {\n    x + 1\n}\n\nfn main() {\n    println!("{}", helper(1));\n}\n'
)
C_MAIN = (
    "int helper(int x) {\n  return x + 1;\n}\n\n"
    "int main(int argc, char** argv) {\n  return helper(argc);\n}\n"
)
PY_CLI = "def helper(x):\n    return x + 1\n\n\ndef start():\n    print(helper(1))\n"
PY_TEST = "import subprocess\n\n\ndef test_prints():\n    subprocess.run(['app'], check=True)\n"
JAVA_MAIN = (
    "package app;\n\npublic class App {\n    static int helper(int x) {\n        return x + 1;\n"
    "    }\n\n    public static void main(String[] args) {\n"
    "        System.out.println(helper(1));\n    }\n}\n"
)
JAVA_TEST = (
    "package e2e;\n\nimport org.junit.jupiter.api.Test;\n\nclass CliTest {\n    @Test\n"
    "    void prints() throws Exception {\n"
    '        new ProcessBuilder("java", "-jar", "app.jar").start();\n    }\n}\n'
)


@pytest.mark.parametrize(
    ("files", "edited"),
    [
        ({"src/main.rs": RUST_MAIN, "tests/cli.rs": RUST_TEST}, "src/main.rs"),
        ({"main.go": GO_MAIN, "e2e/cli_test.go": "package e2e\n\n" + GO_RUN}, "main.go"),
        # The test calls a helper, which starts the program.
        ({"main.go": GO_MAIN, "internal/testutil/run.go": "package testutil\n\n" + GO_RUN}, "main.go"),
        ({"main.go": GO_MAIN, "test/cli_test.sh": "#!/bin/sh\n./app | grep 2\n"}, "main.go"),
        ({"src/main/java/app/App.java": JAVA_MAIN, "src/test/java/e2e/CliTest.java": JAVA_TEST},
         "src/main/java/app/App.java"),
        ({"pyproject.toml": '[project.scripts]\napp = "app.cli:start"\n', "app/__init__.py": "",
          "app/cli.py": PY_CLI, "tests/test_cli.py": PY_TEST}, "app/cli.py"),
        ({"pyproject.toml": '[project.scripts]\napp = "app:start"\n', "app/__init__.py": PY_CLI,
          "tests/test_cli.py": PY_TEST}, "app/__init__.py"),
        # No folder or file name says that the helper is for tests.
        ({"go.mod": "module a\n", "main.go": GO_MAIN,
          "internal/harness/run.go": "package harness\n\n" + GO_RUN,
          "cli_test.go": 'package main\n\nimport (\n\t"testing"\n\n\t"a/internal/harness"\n)\n\n'
          "func TestPrints(t *testing.T) {\n\tif harness.RunApp() != nil {\n\t\tt.Fatal()\n\t}\n}\n"},
         "main.go"),
        ({"src/main.c": C_MAIN, "CMakeLists.txt": "add_executable(app src/main.c)\n"
          "add_test(NAME cli COMMAND $<TARGET_FILE:app> 1)\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "meson.build": "exe = executable('app', 'src/main.c')\n"
          "test('cli', exe, args: ['1'])\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "Makefile": "app: src/main.c\n\tcc -o app src/main.c\n\n"
          "check: app\n\t./app 1 | diff - expected\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "Makefile": "check: app\n\t$(BIN)/app 1 | diff - expected\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "CMakeLists.txt": "project(app)\nadd_executable(${PROJECT_NAME} src/main.c)\n"
          "add_test(NAME cli COMMAND ${PROJECT_NAME})\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "src/CMakeLists.txt": "add_executable(app main.c)\n",
          "test/CMakeLists.txt": "add_test(NAME cli COMMAND app 1)\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "CMakeLists.txt": "set(SRCS src/main.c)\n"
          "add_executable(app ${SRCS} src/version.c)\nadd_test(NAME cli COMMAND app)\n"}, "src/main.c"),
        ({"src/main.c": C_MAIN, "CMakeLists.txt": "add_executable(app src/version.c)\n"
          "target_sources(app PRIVATE src/main.c)\nadd_test(NAME cli COMMAND app)\n"}, "src/main.c"),
    ],
    ids=["rust", "go", "go-testutil", "shell", "java", "python-script", "python-package-script",
         "go-harness", "cmake", "meson", "make", "make-variable", "cmake-variable", "cmake-folders",
         "cmake-sources", "cmake-target-sources"],
)  # fmt: skip
def test_code_a_test_runs_by_starting_the_program_selects_it_or_is_flagged(tmp_path, files, edited):
    result = _affected(tmp_path, files, edited, "x + 1", "x + 2")
    # In Go and Python what loads the code that starts it can be told.
    tests = [f for f in files if f.endswith(("_test.go", "test_cli.py"))]
    assert result["affected_tests"] == tests
    assert result["truncated"] is not bool(tests)
    assert tests or "start programs" in result["incomplete_reason"]


@pytest.mark.parametrize(
    "files",
    [
        # Nothing starts a program.
        {"main.go": GO_MAIN, "main_test.go": 'package main\n\nimport "testing"\n\n'
         "func TestHelper(t *testing.T) {\n\tif helper(1) != 2 {\n\t\tt.Fatal()\n\t}\n}\n"},
        # A test starts one, but the edit does not reach `main`.
        {"main.go": GO_MAIN.replace("func main()", "func Show()"), "main_test.go": "package main\n\n"
         'import (\n\t"os/exec"\n\t"testing"\n)\n\nfunc TestHelper(t *testing.T) {\n'
         '\t_ = exec.Command("git")\n\tif helper(1) != 2 {\n\t\tt.Fatal()\n\t}\n\tShow()\n}\n'},
        # The program itself starts another one, and the only program CMake tests is a test.
        {"go.mod": "module a\n", "main.go": GO_MAIN.replace('import "fmt"', 'import (\n\t"fmt"\n\n\t"a/vcs"\n)')
         .replace("func main() {\n", "func main() {\n\tvcs.RunApp()\n"),
         "vcs/run.go": "package vcs\n\n" + GO_RUN,
         "CMakeLists.txt": "add_executable(unit_test t.c)\nadd_test(NAME unit COMMAND unit_test)\n",
         "main_test.go": 'package main\n\nimport (\n\t"testing"\n\n\t"a/vcs"\n)\n\n'
         "func TestHelper(t *testing.T) {\n\tvcs.RunApp()\n\tif helper(1) != 2 {\n\t\tt.Fatal()\n\t}\n}\n"},
    ],
    ids=["no-process", "no-main", "own-process"],
)  # fmt: skip
def test_starting_a_program_alone_or_main_alone_does_not_flag(tmp_path, files):
    result = _affected(tmp_path, files, "main.go", "x + 1", "x + 2")
    assert result["affected_tests"] == ["main_test.go"]
    assert not result["truncated"], result["incomplete_reason"]
