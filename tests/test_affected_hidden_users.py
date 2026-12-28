"""Tests that run edited code through a use the graph has no edge for, one project per kind of
use. Each was left out with no warning."""

import pytest
from test_cr13_affected import _affected

FMT = "function up(t) {\n  return 1;\n}\nmodule.exports = { up };\n"
NEAR = "const { up } = require('../lib/fmt');\nit('near', () => up('x'));\n"
TABLE = "export const handlers = {\n  %s\n};\n"
GO_NEAR = 'package a\n\nimport "testing"\n\nfunc TestA(t *testing.T) {\n\t_ = %s\n}\n'
GO_FAR = {
    "c/c.go": 'package c\n\nimport "x/b"\n\nfunc Run() int {\n\treturn b.Run()\n}\n',
    "c/c_test.go": 'package c\n\nimport "testing"\n\nfunc TestC(t *testing.T) {\n\t_ = Run()\n}\n',
}
GO_USER = 'package b\n\nimport "x/a"\n\nfunc Run() int {\n\treturn call(%s)\n}\n'
OTHER = "tests/test_other.py"

JS = {
    "test.js": {"test.js": "const { up } = require('./lib/fmt');\nit('far', () => up());\n"},
    "test-far.js": {"test-far.js": "require('assert')(require('./lib/fmt').up());\n"},
    "far-test.js": {"far-test.js": "const test = require('ava');\nrequire('./lib/fmt').up();\n"},
    "build-output": {
        "test/far.js": "const { up } = require('../dist/fmt');\nit('far', () => up());\n"
    },
    "alias": {
        "lib/svc.js": "const { up } = require('util/fmt');\nexports.go = () => up();\n",
        "test/far.js": "const { go } = require('../lib/svc');\nit('far', () => go());\n",
    },
}


@pytest.mark.parametrize("files", JS.values(), ids=JS)
def test_a_js_test_no_import_edge_leads_to_is_selected(tmp_path, files):
    far = [*files][-1]
    base = {"package.json": '{"scripts": {"test": "mocha"}}', "lib/fmt.js": FMT}
    res = _affected(tmp_path, base | {"test/near.test.js": NEAR} | files, "lib/fmt.js", "1", "2")
    assert {far, "test/near.test.js"} <= {*res["affected_tests"]}, res


def test_the_only_test_may_be_called_test_js(tmp_path):
    files = {
        "package.json": '{"name": "x", "scripts": {"test": "ava"}}',
        "index.js": "module.exports = () => 1;\n",
        "test.js": "const f = require('.');\nit('t', () => { f(); });\n",
    }
    assert _affected(tmp_path, files, "index.js", "1", "2")["affected_tests"] == ["test.js"]


def test_a_tool_named_like_a_test_is_no_test(tmp_path):
    files = {
        "lib/fmt.js": FMT,
        "lib/load-test.js": "const { up } = require('./fmt');\nexports.load = () => up();\n",
        "test/far.test.js": "const { load } = require('../lib/load-test');\nit('x', () => load());\n",
    }
    assert _affected(tmp_path, files, "lib/fmt.js", "1", "2")["affected_tests"] == [
        "test/far.test.js"
    ]


def test_a_command_named_test_js_is_no_test(tmp_path):
    files = {
        "package.json": '{"type": "module", "scripts": {"test": "mocha"}}',
        "lib/fmt.js": (
            "export function up() {\n  return 1;\n}\nexport function mid() {\n  return up();\n}\n"
        ),
        "lib/commands/test.js": (
            "import { mid } from '../fmt.js';\nfunction run(a) {\n  test(a);\n  return mid();\n}\n"
            "export default { handler: run };\n"
        ),
        "lib/cli.js": (
            "import cmd from './commands/test.js';\nexport function main(a) {\n"
            "  return Object.values(cmd)[0](a);\n}\n"
        ),
        "test/cli.test.js": "import { main } from '../lib/cli.js';\nit('cli', () => main('a'));\n",
    }
    res = _affected(tmp_path, files, "lib/fmt.js", "return 1", "return 2")
    assert res["affected_tests"] == ["test/cli.test.js"]


@pytest.mark.parametrize("text", ["/x/.test(a)", "a === 'test'"])
def test_a_command_loaded_by_a_computed_name_is_no_test(tmp_path, text):
    files = {
        "lib/fmt.js": FMT,
        "lib/commands/test.js": f"const {{ up }} = require('../fmt');\nexports.run = (a) => {text} && up();\n",
    }
    assert _affected(tmp_path, files, "lib/fmt.js", "1", "2")["affected_tests"] == []


def test_a_file_of_types_passes_no_constant_on(tmp_path):
    files = {
        "src/config.ts": "export const LIMIT = 1;\n",
        "src/types.ts": "import type { LIMIT } from './config';\nexport type L = typeof LIMIT;\n",
        "src/s.ts": "import type { L } from './types';\nexport function s(a?: L) {\n  return 0;\n}\n",
        "src/use.ts": "import { LIMIT } from './config';\nexport function use() {\n  return LIMIT;\n}\n",
        "test/use.test.ts": "import { use } from '../src/use';\nit('use', () => use());\n",
        "test/s.test.ts": "import { s } from '../src/s';\nit('s', () => s());\n",
    }
    res = _affected(tmp_path, files, "src/config.ts", "= 1", "= 2")
    assert res["affected_tests"] == ["test/use.test.ts"]


@pytest.mark.parametrize("member", ["up: (t) => 1,", "up(t) {\n    return 1;\n  },"])
def test_a_table_of_handlers_is_looked_up_by_key(tmp_path, member):
    files = {
        "package.json": '{"scripts": {"test": "mocha"}}',
        "lib/fmt.js": TABLE % member,
        "lib/go.js": (
            "import { handlers } from './fmt.js';\nexport function go(k) {\n  return handlers[k]();\n}\n"
        ),
        "test/near.test.js": (
            "import { handlers } from '../lib/fmt.js';\nit('near', () => handlers.up());\n"
        ),
        "test/far.test.js": "import { go } from '../lib/go.js';\nit('far', () => go('up'));\n",
    }
    res = _affected(tmp_path, files, "lib/fmt.js", "1", "2")
    assert res["affected_tests"] == ["test/far.test.js", "test/near.test.js"]


def test_a_constant_reaches_its_readers_through_a_file_that_only_passes_it_on(tmp_path):
    files = {
        "lib/limits.js": "export const MAX = 1;\n",
        "lib/api.js": "export { MAX } from './limits.js';\n",
        "lib/use.js": "import { MAX } from './api.js';\nexport function use() {\n  return MAX;\n}\n",
        "test/far.test.js": "import { use } from '../lib/use.js';\nit('far', () => use());\n",
    }
    res = _affected(tmp_path, files, "lib/limits.js", "1", "2")
    assert res["affected_tests"] == ["test/far.test.js"]


FUNC = "package a\n\nfunc Show() int {\n\treturn 1\n}\n"
METHOD = "package a\n\ntype T struct{}\n\nfunc (t *T) %s() int {\n\treturn 1\n}\n"
GO = {
    "pointer-method": (METHOD % "Show", "(&T{}).Show()", GO_USER % "(*a.T).Show"),
    "generic-value": (
        FUNC.replace("Show()", "Show[K any]()"),
        "Show[int]()",
        GO_USER % "a.Show[int]",
    ),
    "marshaler": (METHOD % "MarshalJSON", "(&T{}).MarshalJSON()", GO_USER % "json.Marshal(a.T{})"),
    "constant": (
        "package a\n\nconst Show = 1\n",
        "Show",
        'package b\n\nimport "x/a"\n\nvar limit = a.Show\n',
    ),
}


@pytest.mark.parametrize(("code", "near", "user"), GO.values(), ids=GO)
def test_a_go_use_that_is_no_call_reaches_its_tests(tmp_path, code, near, user):
    files = {
        "go.mod": "module x\n",
        "a/a.go": code,
        "a/a_test.go": GO_NEAR % near,
        "b/b.go": user,
        **GO_FAR,
    }
    if "Run" not in user:
        files["b/run.go"] = "package b\n\nfunc Run() int {\n\treturn limit\n}\n"
    res = _affected(tmp_path, files, "a/a.go", "1", "2")
    assert res["affected_tests"] == ["a/a_test.go", "c/c_test.go"], res


GO_OWN = {
    "generic-value-of-a-slice": {
        "a/a.go": FUNC.replace("Show()", "Show[K any]()"),
        "a/a_test.go": GO_NEAR % "Show[[]byte]()",
        "b/b.go": GO_USER % "a.Show[[]byte]",
    },
    "generic-value-in-its-own-file": {
        "a/a.go": (
            "package a\n\nfunc show[T any](v T) int {\n\treturn 1\n}\n\n"
            "func apply(f func(int) int) int {\n\treturn f(5)\n}\n\n"
            "func Run() int {\n\treturn apply(show[int])\n}\n"
        ),
        "a/a_test.go": GO_NEAR % "show(5)",
        "b/b.go": 'package b\n\nimport "x/a"\n\nfunc Run() int {\n\treturn a.Run()\n}\n',
    },
    "marshaler-of-a-field": {
        "a/a.go": METHOD.replace("*T", "T") % "MarshalJSON",
        "a/a_test.go": GO_NEAR % "T{}.MarshalJSON()",
        "b/b.go": (
            'package b\n\nimport "x/a"\n\ntype Order struct {\n\tTotal a.T\n}\n\n'
            "func Run() int {\n\treturn json.Marshal(Order{})\n}\n"
        ),
    },
    "constant-in-a-struct": {
        "a/a.go": "package a\n\nconst Size = 1\n",
        "a/a_test.go": GO_NEAR % "Size",
        "b/client.go": (
            'package b\n\nimport "x/a"\n\ntype Client struct{ n int }\n\n'
            "var client = &Client{n: a.Size}\n"
        ),
        "b/run.go": "package b\n\nfunc Run() int {\n\treturn client.n\n}\n",
        "b/run_test.go": GO_NEAR.replace("package a", "package b") % "Run()",
    },
}


@pytest.mark.parametrize("files", GO_OWN.values(), ids=GO_OWN)
def test_a_go_use_beside_a_direct_test_of_the_code(tmp_path, files):
    files = {"go.mod": "module x\n", **files, **GO_FAR}
    res = _affected(tmp_path, files, "a/a.go", "1", "2")
    assert res["affected_tests"] == sorted(f for f in files if f.endswith("_test.go")), res


@pytest.mark.parametrize(
    ("name", "interface", "selected"),
    [
        ("Area", "Area() int", True),
        ("Area", "Put(v interface{})\n\tArea() int", True),
        ("Close", "io.Closer", True),
        ("Area", "Volume() int", False),
    ],
    ids="own beside-empty-interface embedded none".split(),
)
def test_a_go_interface_call_may_run_an_implementation_of_another_package(
    tmp_path, name, interface, selected
):
    impl = f"package %s\n\ntype %s struct{{}}\n\nfunc (x %s) {name}() int {{\n\treturn %d\n}}\n"
    files = {
        "go.mod": "module x\n",
        "a/a.go": impl % ("a", "Far", "Far", 1),
        "a/a_test.go": GO_NEAR % f"Far{{}}.{name}()",
        "b/near.go": impl % ("b", "Near", "Near", 5),
        "b/b.go": (
            f"package b\n\ntype Shape interface {{\n\t{interface}\n}}\n\n"
            f"func Sum(s Shape) int {{\n\treturn s.{name}()\n}}\n"
        ),
        "c/c.go": (
            'package c\n\nimport (\n\t"x/a"\n\t"x/b"\n)\n\n'
            "func Run() int {\n\treturn b.Sum(a.Far{})\n}\n"
        ),
        "c/c_test.go": GO_FAR["c/c_test.go"],
    }
    res = _affected(tmp_path, files, "a/a.go", "return 1", "return 2")
    assert res["affected_tests"] == ["a/a_test.go", "c/c_test.go"][: 1 + selected]


def test_test_main_runs_for_its_whole_package_and_no_other(tmp_path):
    files = {
        "go.mod": "module x\n",
        "a/a.go": "package a\n\nfunc Up() int {\n\treturn 1\n}\n",
        "b/main_test.go": (
            'package b\n\nimport (\n\t"testing"\n\n\t"x/a"\n)\n\n'
            "func TestMain(m *testing.M) {\n\ta.Up()\n\tm.Run()\n}\n"
        ),
        "b/b_test.go": 'package b\n\nimport "testing"\n\nfunc TestB(t *testing.T) {}\n',
        "b/b.go": "package b\n\nfunc Run() int {\n\treturn 5\n}\n",
        **GO_FAR,
    }
    res = _affected(tmp_path, files, "a/a.go", "return 1", "return 2")
    assert res["affected_tests"] == ["b/b_test.go", "b/main_test.go"]


FIXTURE = "import pytest\n%s\n\n@pytest.fixture\ndef limit():\n    return %s\n"
USES = "def test_far(limit):\n    assert limit\n"
VALUE = "MAX = 1\n\n\ndef build():\n    return 3\n"
REGISTRY = (
    "REG = []\n\n\nclass Base:\n    def __init_subclass__(cls):\n        REG.append(cls)\n\n\n"
    "def register(cls):\n    REG.append(cls)\n    return cls\n"
)
MAKE = {
    "app/base.py": REGISTRY,
    "app/main.py": (
        "from app import x  # noqa\nfrom app.base import REG\n\n\n"
        "def make():\n    return [c() for c in REG]\n"
    ),
    "tests/test_far.py": "from app.main import make\n\n\ndef test_far():\n    assert make()\n",
}
INIT = ":\n    def __init__(self):\n        self.n = 1\n"
PY = {
    "fixture-reads-a-constant": (
        VALUE,
        "MAX = 1",
        {
            "tests/conftest.py": FIXTURE % ("from app.x import MAX\n", "MAX"),
            "tests/test_far.py": USES,
        },
    ),
    "fixture-reads-an-attribute": (
        VALUE,
        "MAX = 1",
        {
            "tests/conftest.py": FIXTURE % ("from app import x\n", "x.MAX"),
            "tests/test_far.py": USES,
        },
    ),
    "conftest-value": (
        VALUE,
        "return 3",
        {
            "tests/conftest.py": FIXTURE
            % ("from app.x import build\n\nBUILT = build()\n", "BUILT"),
            "tests/test_far.py": USES,
        },
    ),
    "settings-chain": (
        VALUE,
        "MAX = 1",
        {
            "app/settings.py": "from app.x import *\n",
            "app/use.py": "from app.settings import MAX\n\n\ndef use():\n    return MAX\n",
            "tests/test_far.py": "from app.use import use\n\n\ndef test_far():\n    assert use()\n",
        },
    ),
    "command": (
        "from app.cli import cli\n\n\n@cli.command()\ndef up():\n    print(1)\n",
        "print(1)",
        {
            "app/cli.py": "import click\n\n\n@click.group()\ndef cli():\n    pass\n",
            "app/main.py": "from app import x\nfrom app.cli import cli\n\n\ndef main():\n    cli()\n",
            "tests/test_far.py": (
                "from app.main import main\n\n\ndef test_far(runner):\n    runner.invoke(main, ['up'])\n"
            ),
        },
    ),
    "subclass-registry": (
        "from app.base import Base\n\n\nclass One(Base)" + INIT,
        "self.n = 1",
        MAKE,
    ),
    "decorator-registry": (
        "from app.base import register\n\n\n@register\nclass One" + INIT,
        "self.n = 1",
        MAKE,
    ),
    "named-in-a-string-with-a-colon": (
        VALUE,
        "return 3",
        {
            "app/conf.py": "BUILDER = 'app.x:build'\n",
            "app/use.py": "from app import conf\n\n\ndef use():\n    return load(conf.BUILDER)\n",
            "tests/test_far.py": "from app.use import use\n\n\ndef test_far():\n    assert use()\n",
        },
    ),
    "named-in-a-string": (
        VALUE,
        "return 3",
        {
            "app/conf.py": "BUILDER = 'app.x.build'\n",
            "app/use.py": (
                "from app import conf\nfrom django.utils.module_loading import import_string\n\n\n"
                "def use():\n    return import_string(conf.BUILDER)()\n"
            ),
            "tests/test_far.py": "from app.use import use\n\n\ndef test_far():\n    assert use()\n",
        },
    ),
}


@pytest.mark.parametrize(("code", "line", "files"), PY.values(), ids=PY)
def test_a_python_use_that_is_no_call_reaches_its_tests(tmp_path, code, line, files):
    apart = {
        "other.py": "def f():\n    return 1\n",
        OTHER.replace("tests", "apart"): "import other\n\n\ndef test_o():\n    other.f()\n",
    }
    files = {"app/__init__.py": "", "app/x.py": code, **files, **apart}
    edited = line.replace("1", "2").replace("3", "4")
    res = _affected(tmp_path, files, "app/x.py", line, edited)
    assert res["affected_tests"] == ["tests/test_far.py"], res


def test_a_registered_class_that_code_builds_has_no_hidden_user(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/base.py": REGISTRY,
        "app/x.py": (
            "from app.base import Base\n\n\nclass One(Base)"
            + INIT
            + "\n\ndef two():\n    return 2\n"
        ),
        "app/use.py": "from app.x import One\n\n\ndef use():\n    return One()\n",
        "app/kind.py": "from app.x import two\n\n\ndef kind():\n    return two()\n",
        "tests/test_use.py": "from app.use import use\n\n\ndef test_use():\n    assert use()\n",
        "tests/test_kind.py": "from app.kind import kind\n\n\ndef test_kind():\n    assert kind()\n",
    }
    res = _affected(tmp_path, files, "app/x.py", "self.n = 1", "self.n = 2")
    assert res["affected_tests"] == ["tests/test_use.py"]


def test_a_typed_constant_is_no_member_of_an_object(tmp_path):
    files = {
        "package.json": '{"scripts": {"test": "mocha"}}',
        "lib/fmt.ts": "export const up: Up = (t) => 1;\nexport const two = 2;\n",
        "lib/go.ts": "import { up } from './fmt';\nexport function go() {\n  return up();\n}\n",
        "lib/kind.ts": "import { two } from './fmt';\nexport function kind() {\n  return two;\n}\n",
        "test/go.test.ts": "import { go } from '../lib/go';\nit('go', () => go());\n",
        "test/kind.test.ts": "import { kind } from '../lib/kind';\nit('is', () => kind());\n",
    }
    res = _affected(tmp_path, files, "lib/fmt.ts", "=> 1", "=> 3")
    assert res["affected_tests"] == ["test/go.test.ts"]


def test_a_string_names_a_function_by_its_whole_path(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/x.py": VALUE,
        "app/conf.py": (
            "from app.x import MAX\n\nBUILDER = 'other.x.build'\n\n\ndef conf():\n    return MAX\n"
        ),
        "tests/test_x.py": "from app.x import build\n\n\ndef test_x():\n    assert build()\n",
        "tests/test_conf.py": "from app.conf import conf\n\n\ndef test_c():\n    assert conf()\n",
    }
    res = _affected(tmp_path, files, "app/x.py", "return 3", "return 4")
    assert res["affected_tests"] == ["tests/test_x.py"]


@pytest.mark.parametrize("new", ['os.environ["MODE"] = "new"\n', ""], ids=["edited", "removed"])
def test_module_code_of_an_edited_conftest_runs_for_every_test_below_it(tmp_path, new):
    test = "from app.%s import run\n\n\ndef test_x():\n    assert run()\n"
    old = 'os.environ["MODE"] = "old"\n'
    files = {
        "app/__init__.py": "",
        "app/a.py": "import os\n\n\ndef run():\n    return os.environ['MODE']\n",
        "tests/conftest.py": f"import os\n\n{old}\nLIMIT = 3\n",
        "tests/deep/test_a.py": test % "a",
        "other/test_b.py": test % "a",
    }
    res = _affected(tmp_path, files, "tests/conftest.py", old, new)
    assert res["affected_tests"] == ["tests/deep/test_a.py"], res


def test_a_call_in_a_template_that_looks_like_a_comment_runs(tmp_path):
    files = {
        "lib/fmt.js": "export function up() {\n  return 1;\n}\n",
        "lib/msg.js": "import { up } from './fmt.js';\nconst msg = `\n/*\n${up()}\n*/\n`;\n"
        "export function read() {\n  return msg;\n}\n",
        "test/far.test.js": "import { read } from '../lib/msg.js';\nit('far', () => read());\n",
    }
    res = _affected(tmp_path, files, "lib/fmt.js", "return 1", "return 2")
    assert res["affected_tests"] == ["test/far.test.js"]


def test_a_patched_name_is_replaced_and_not_run(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/x.py": "def send():\n    return 1\n\n\ndef total():\n    return 2\n",
        "app/use.py": "from app.x import send\n\n\ndef use():\n    return send()\n",
        "app/other.py": "from app.x import total\n\n\ndef other():\n    return total()\n",
        "tests/conftest.py": (
            "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef no_mail(mocker, monkeypatch):\n"
            "    mocker.patch('app.x.send')\n    monkeypatch.setattr('app.x.send', None)\n"
        ),
        "tests/test_use.py": "from app.use import use\n\n\ndef test_use():\n    assert use()\n",
        "tests/test_o.py": "from app.other import other\n\n\ndef test_o():\n    assert other()\n",
    }
    res = _affected(tmp_path, files, "app/x.py", "return 1", "return 3")
    assert res["affected_tests"] == ["tests/test_use.py"]
