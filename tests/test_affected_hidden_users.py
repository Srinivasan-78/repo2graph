"""Tests that run edited code through a use the graph has no edge for, one project per kind of
use. Each was left out with no warning."""

import pytest
from test_cr13_affected import _affected

FMT = "function up(t) {\n  return 1;\n}\nmodule.exports = { up };\n"
NEAR = "const { up } = require('../lib/fmt');\nit('near', () => up('x'));\n"
TABLE = "export const handlers = {\n  %s\n};\n"
GO_NEAR = 'package a\n\nimport "testing"\n\nfunc TestA(t *testing.T) {\n\t_ = %s\n}\n'
GO_FAR = 'package c\n\nimport (\n\t"testing"\n\n\t"x/b"\n)\n\nfunc TestC(t *testing.T) {\n\t_ = b.Run()\n}\n'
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


def test_a_tool_named_like_a_test_is_no_test(tmp_path):
    files = {
        "lib/fmt.js": FMT,
        "lib/load-test.js": "const { up } = require('./fmt');\nexports.load = () => up();\n",
        "test/far.test.js": "const { load } = require('../lib/load-test');\nit('x', () => load());\n",
    }
    assert _affected(tmp_path, files, "lib/fmt.js", "1", "2")["affected_tests"] == [
        "test/far.test.js"
    ]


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
        "c/c_test.go": GO_FAR,
    }
    if "Run" not in user:
        files["b/run.go"] = "package b\n\nfunc Run() int {\n\treturn limit\n}\n"
    res = _affected(tmp_path, files, "a/a.go", "1", "2")
    assert res["affected_tests"] == ["a/a_test.go", "c/c_test.go"], res


def test_a_go_interface_call_may_run_an_implementation_of_another_package(tmp_path):
    impl = "package %s\n\ntype %s struct{}\n\nfunc (x %s) Area() int {\n\treturn %d\n}\n"
    files = {
        "go.mod": "module x\n",
        "a/a.go": impl % ("a", "Far", "Far", 1),
        "b/near.go": impl % ("b", "Near", "Near", 5),
        "b/b.go": (
            "package b\n\ntype Shape interface{ Area() int }\n\n"
            "func Sum(s Shape) int {\n\treturn s.Area()\n}\n"
        ),
        "c/c_test.go": (
            'package c\n\nimport (\n\t"testing"\n\n\t"x/a"\n\t"x/b"\n)\n\n'
            "func TestC(t *testing.T) {\n\t_ = b.Sum(a.Far{})\n}\n"
        ),
    }
    res = _affected(tmp_path, files, "a/a.go", "return 1", "return 2")
    assert res["affected_tests"] == ["c/c_test.go"]


def test_test_main_runs_for_its_whole_package(tmp_path):
    files = {
        "go.mod": "module x\n",
        "a/a.go": "package a\n\nfunc Up() int {\n\treturn 1\n}\n",
        "b/main_test.go": (
            'package b\n\nimport (\n\t"testing"\n\n\t"x/a"\n)\n\n'
            "func TestMain(m *testing.M) {\n\ta.Up()\n\tm.Run()\n}\n"
        ),
        "b/b_test.go": 'package b\n\nimport "testing"\n\nfunc TestB(t *testing.T) {}\n',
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
