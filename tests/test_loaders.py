"""A step the walk cannot follow makes the selection incomplete only where a test left out may
load the code it is in. One case per way a test loads a file without an import of it."""

import json
from types import SimpleNamespace

import pytest
from test_cr13_affected import _affected

from repo2graph.graphdiff import _TestWalk, find_affected_tests
from repo2graph.query import Index

FAR = "tests/test_far.py"
#: Python runs an edited `__repr__` with no call to follow. `test_it` is always selected.
PY = {
    "lib/__init__.py": "",
    "lib/name.py": "class Name:\n    def __repr__(self):\n        return 'a'\n",
    "lib/util.py": "def twice(x):\n    return x * 2\n",
    "tests/test_it.py": (
        "from lib.name import Name\n\n\ndef test_it():\n    assert repr(Name())\n"
    ),
    FAR: "from lib.util import twice\n\n\ndef test_far():\n    assert twice(2) == 4\n",
}


#: A test that loads other code of the repository, and then the edit in a way of its own.
UTIL = "from lib.util import twice\n"


def _py(tmp_path, extra):
    return _affected(tmp_path, {**PY, **extra}, "lib/name.py", "return 'a'", "return 'b'")


def test_a_test_that_cannot_load_the_edit_leaves_the_answer_complete(tmp_path):
    res = _py(tmp_path, {})
    assert res["affected_tests"] == ["tests/test_it.py"]
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    "extra",
    [
        {"lib/__init__.py": "from .name import Name\n"},
        {"lib/util.py": "from . import name\n\n\ndef twice(x):\n    return x * 2\n"},
        {"tests/conftest.py": "import lib.name\n"},
        {FAR: UTIL + "import importlib\n\n\ndef test_far(m):\n    importlib.import_module(m)\n"},
        {FAR: UTIL + "\n\ndef test_far(m):\n    __import__ (m)\n"},
        {FAR: UTIL + "\n\ndef test_far(m):\n    eval (m)\n"},
        {FAR: UTIL + "import runpy\n\n\ndef test_far():\n    runpy.run_module('lib.name')\n"},
        {
            FAR: UTIL
            + "\n\ndef test_far(monkeypatch):\n    monkeypatch.setattr('lib.name.Name', 1)\n"
        },
        {FAR: UTIL + "import subprocess\n\n\ndef test_far(cmd):\n    subprocess.run(cmd)\n"},
        {"lib/util.py": "PLUGINS = ['lib.name']\n\n\ndef twice(x):\n    return x * 2\n"},
        {
            "site/urls.py": "urlpatterns = []\n",
            FAR: UTIL + "\n\ndef test_far(client):\n    client.get('/')\n",
        },
        {"pytest.ini": "[pytest]\naddopts = -p lib.name\n"},
        {
            "pytest.ini": "[pytest]\naddopts = -p lib.plug\n",
            "lib/plug.py": "import os\n\n__import__(os.environ['LIB'])\n",
        },
        {"setup.cfg": "[options.entry_points]\npytest11 =\n    x = lib.name\n"},
        {FAR: UTIL + "\n\ndef test_far(n):\n    __import__('lib.' + n)\n"},
        {
            FAR: UTIL
            + "from importlib import import_module as load\n\n\ndef test_far(n):\n    load(n)\n"
        },
        {FAR: UTIL + "\n\ndef test_far(util, p):\n    util.spec_from_file_location('m', p)\n"},
        {
            "lib/util.py": (
                "import importlib\n\n\ndef twice(x):\n"
                "    return importlib.import_module('.name', __package__)\n"
            )
        },
        {
            "app/load.py": "import importlib\n\n\ndef load(n):\n    return importlib.import_module(n)\n",
            FAR: "from app.load import load\n\n\ndef test_far():\n    load('lib.' + 'name')\n",
        },
        {
            "lib/__init__.py": "__all__ = ['name']\n",
            FAR: "from lib import *\n\n\ndef test_far():\n    name.Name()\n",
        },
        {"lib/util.py": "import subprocess\n\n\ndef twice(x):\n    return subprocess.run(x)\n"},
        {
            FAR: UTIL
            + "from selenium import webdriver\n\n\ndef test_far():\n    webdriver.Firefox()\n"
        },
        {FAR: "import requests\n\n\ndef test_far(url):\n    requests.get(url)\n"},
        {FAR: UTIL + "\n\ndef test_far(util, name):\n    util.resolve_name(name)\n"},
        {FAR: UTIL + "\n\ndef test_far(m):\n    pytest.importorskip('lib.' + m)\n"},
        {FAR: UTIL + "\n\ndef test_far(m):\n    assert sys.modules['lib.' + m]\n"},
        {FAR: UTIL + "\n\ndef test_far(m, mocker):\n    mocker.patch(f'lib.{m}.Name')\n"},
        {FAR: UTIL + "\n\ndef test_far(code):\n    assert eval(code)\n"},
        {FAR: UTIL + "\n\ndef test_far(port):\n    get(f'http://localhost:{port}/')\n"},
    ],
    ids="package-init helper conftest computed computed-spaced eval-spaced run-module patched-by-name subprocess "
    "dotted-name django pytest-option pytest-option-computed pytest-plugin half-literal renamed-loader "
    "file-loader relative-name loader-in-another-folder star-import program-in-code browser "
    "loads-nothing resolve-name importorskip sys-modules patched-computed eval server-port".split(),
)
def test_a_test_that_may_load_the_edit_keeps_the_warning(tmp_path, extra):
    res = _py(tmp_path, extra)
    assert res["truncated"] or FAR in res["affected_tests"], res
    if FAR not in res["affected_tests"]:
        assert "implicitly" in res["incomplete_reason"]


def test_a_limit_on_a_set_up_file_grows_with_each_configuration():
    walk = SimpleNamespace(config_loaded={})
    for only, together in (({"a"}, {"a"}), ({"b"}, {"a", "b"}), (None, None), ({"a"}, None)):
        _TestWalk.loaded_by_config(walk, "setup.js", only)
        assert walk.config_loaded == {"setup.js": together}


def test_a_document_run_as_a_test_may_load_the_edit(tmp_path):
    files = {  # the plug-in gives every test some code of the repository
        "pytest.ini": "[pytest]\naddopts = -p lib.plug --doctest-glob=*.md\n",
        "lib/plug.py": "import lib.other\n",
        "lib/other.py": "",
        "lib/util.py": "from . import name\n\n\ndef twice(x):\n    return x * 2\n",
        "docs/use.md": ">>> import lib.util\n>>> lib.util.twice(1)\n2\n",
    }
    assert "docs/use.md" in _py(tmp_path, files)["affected_tests"]


@pytest.mark.parametrize(
    ("edit", "far"),
    [
        ("lib/name.py", {"test/far.test.js": "require('../dist/x').go();\n"}),
        (
            "lib/fmt.js",
            {"x/x_test.go": 'package x\n\nimport "example.com/y"\n\nvar _ = y.Get()\n'},
        ),
    ],
    ids=("python", "javascript"),
)
def test_an_import_nothing_binds_is_not_of_another_language(tmp_path, edit, far):
    files = {"lib/name.py": "def f():\n    return 1\n", "lib/fmt.js": JS["lib/fmt.js"], **far}
    assert _affected(tmp_path, files, edit, "return 1", "return 2")["affected_tests"] == []


def test_a_module_whose_doc_test_imports_the_edit_is_selected(tmp_path):
    files = {
        "pytest.ini": "[pytest]\naddopts = --doctest-modules\n",
        "app/doc.py": '"""\n>>> from lib import name\n>>> name.Name()\na\n"""\n',
        "tests/test_doc.py": "import app.doc\n\n\ndef test_doc():\n    assert app.doc.__doc__\n",
    }
    res = _py(tmp_path, files)
    assert "app/doc.py" in res["affected_tests"]
    assert "tests/test_doc.py" not in res["affected_tests"]  # importing it runs no doc test


#: `reg.js` holds the edited function in a module-level value. `it.test.js` is always selected.
JS = {
    "package.json": json.dumps({"name": "shout", "scripts": {"test": "mocha test"}}),
    "lib/fmt.js": "function up(t) {\n  return 1;\n}\nmodule.exports = { up };\n",
    "lib/reg.js": (
        "const { up } = require('./fmt');\nconst TABLE = { up: up };\nmodule.exports = TABLE;\n"
    ),
    "lib/util.js": "function twice(x) {\n  return x * 2;\n}\nmodule.exports = { twice };\n",
    "test/it.test.js": (
        "const { up } = require('../lib/fmt');\nconst T = require('../lib/reg');\n"
        "it('works', () => { up('a'); T.up('b'); });\n"
    ),
    "test/far.test.js": "const { twice } = require('../lib/util');\nit('far', () => { twice(2); });\n",
}
JS_FAR = "test/far.test.js"
JS_UTIL = "const { twice } = require('../lib/util');\n"


def _js(tmp_path, extra):
    return _affected(tmp_path, {**JS, **extra}, "lib/fmt.js", "return 1", "return 2")


def test_a_js_test_that_cannot_load_the_edit_leaves_the_answer_complete(tmp_path):
    res = _js(tmp_path, {})
    assert res["affected_tests"] == ["test/it.test.js"]
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    "extra",
    [
        {"lib/util.js": "const T = require('./reg');\nexports.twice = (x) => x * T.length;\n"},
        {
            "__mocks__/reg.js": "const { up } = require('../lib/fmt');\nmodule.exports = { up: up };\n"
        },
        {
            JS_FAR: (
                "const { twice } = require('../lib/util');\n"
                "it('far', () => { require (process.env.LIB); });\n"
            )
        },
        {JS_FAR: "const m = require('../dist/bundle.js');\nit('far', () => { m.go(); });\n"},
        {JS_FAR: "const m = require('shout');\nit('far', () => { m.go(); });\n"},
        {JS_FAR: "import m from '@/lib/missing';\nit('far', () => { m.go(); });\n"},
        {
            "package.json": '{"devDependencies": {"proxyquire": "2"}}',
            JS_FAR: JS_UTIL
            + "const p = require('proxyquire');\nit('far', () => { p('../lib/reg', {}); });\n",
        },
        {
            "package.json": '{"name": "shout", "dependencies": {"shout": "link:."}}',
            JS_FAR: JS_UTIL + "const m = require('shout');\nit('far', () => { m.go(); });\n",
        },
        {JS_FAR: "it('far', () => { window.shout.go(); });\n"},
        {
            JS_FAR: JS_UTIL
            + "const c = require('child_process');\nit('far', () => { c.exec(cmd); });\n"
        },
        {"lib/hooks.js": "require('./reg');\n", ".mocharc.json": '{"require": "./lib/hooks.js"}'},
        {
            "lib/hooks.js": "require(process.env.LIB);\n",
            ".mocharc.json": '{"require": "./lib/hooks.js"}',
        },
        {JS_FAR: JS_UTIL + "it('far', () => { require('../lib/' + 'reg').up('x'); });\n"},
        {
            "src/load.js": "module.exports = (n) => require(`../lib/${n}`);\n",
            JS_FAR: "const load = require('../src/load');\nit('far', () => { load('reg'); });\n",
        },
        {
            "src/pool.js": "module.exports = () => new Worker(path.join(__dirname, w));\n",
            JS_FAR: "const start = require('../src/pool');\nit('far', () => { start(); });\n",
        },
        {JS_FAR: JS_UTIL + "const T = require('app/reg');\nit('far', () => { T.up('x'); });\n"},
        {JS_FAR: JS_UTIL + "it('far', () => { boot('lib/reg.js'); });\n"},
        {JS_FAR: JS_UTIL + "const p = require('puppeteer');\nit('far', () => { p.launch(); });\n"},
        {JS_FAR: "const assert = require('assert');\nit('far', () => { fetch(URL); });\n"},
        {
            "package.json": '{"devDependencies": {"unplugin-auto-import": "1"}}',
            "lib/util.js": "module.exports = { twice: () => useReg() };\n",
        },
        {
            "harness/run.js": "module.exports = () => require('child_process').execSync(cmd);\n",
            JS_FAR: "const run = require('../harness/run');\nit('far', () => { run(); });\n",
        },
        {
            "scripts/reset.js": "",
            JS_FAR: (
                JS_UTIL + "const { execSync } = require('child_process');\n"
                "it('far', () => { execSync('node scripts/reset.js'); execSync('npm start'); });\n"
            ),
        },
    ],
    ids="helper mocks computed build-output own-name alias proxyquire own-name-declared page subprocess mocharc mocharc-computed "
    "half-literal loader-in-another-folder own-location plain-alias path-from-the-root browser "
    "loads-nothing auto-import harness two-programs".split(),
)
def test_a_js_test_that_may_load_the_edit_is_not_lost(tmp_path, extra):
    res = _js(tmp_path, extra)
    assert res["truncated"] or JS_FAR in res["affected_tests"], res


@pytest.mark.parametrize(
    ("line", "selected"),
    [("new Builder().build().addError('x');", True), ("log('addError', new Builder());", False)],
    ids="called named".split(),
)
def test_a_method_called_only_in_a_test_callback_selects_the_test(tmp_path, line, selected):
    """The graph has no symbol for `it('..', () => { .. })`, so no edge for the calls in it."""
    files = {
        "lib/check.js": (  # a caller the graph does know
            "const { Context } = require('./context');\nfunction check() {\n"
            "  const c = new Context();\n  c.addError('x');\n}\nmodule.exports = { check };\n"
        ),
        "lib/context.js": (
            "class Context {\n  addError(e) {\n    return 1;\n  }\n}\nmodule.exports = { Context };\n"
        ),
        "lib/builder.js": (
            "const { Context } = require('./context');\nclass Builder {\n  build() {\n"
            "    return new Context();\n  }\n}\nmodule.exports = { Builder };\n"
        ),
        "test/it.test.js": (
            f"const {{ Builder }} = require('../lib/builder');\nit('works', () => {{ {line} }});\n"
        ),
        "test/apart.test.js": (  # `check` is reached too, but no such test loads its file
            "const { Builder } = require('../lib/builder');\n"
            "it('x', () => { other.check(Builder); });\n"
        ),
    }
    res = _affected(tmp_path, files, "lib/context.js", "return 1", "return 2")
    assert res["affected_tests"] == (["test/it.test.js"] if selected else []), res


#: Go runs `String` through `fmt`, with no call to follow.
GO = {
    "go.mod": "module example.com/x\n",
    "name/name.go": (
        'package name\n\ntype Name struct{}\n\nfunc (n Name) String() string {\n\treturn "a"\n}\n'
    ),
    "name/name_test.go": (
        'package name\n\nimport (\n\t"fmt"\n\t"testing"\n)\n\n'
        "func TestName(t *testing.T) {\n\t_ = fmt.Sprint(Name{}.String())\n}\n"
    ),
    "util/util.go": "package util\n\nfunc Twice(x int) int {\n\treturn x * 2\n}\n",
    "util/util_test.go": (
        'package util\n\nimport "testing"\n\nfunc TestTwice(t *testing.T) {\n\t_ = Twice(2)\n}\n'
    ),
}


@pytest.mark.parametrize(
    ("extra", "doubtful"),
    [
        ({}, []),
        (
            {"name/far_test.go": GO["util/util_test.go"].replace("util", "name", 1)},
            ["name/far_test.go"],
        ),
        (
            {
                "util/util.go": (
                    'package util\n\nimport (\n\t"fmt"\n\n\t"example.com/x/name"\n)\n\n'
                    "func Twice(x int) string {\n\treturn fmt.Sprint(name.Name{})\n}\n"
                )
            },
            ["util/util_test.go"],
        ),
        (
            {
                "util/util_test.go": (
                    'package util\n\nimport (\n\t"os/exec"\n\t"testing"\n)\n\n'
                    "func TestTwice(t *testing.T) {\n\t_ = exec.Command(bin).Run()\n}\n"
                )
            },
            ["util/util_test.go"],
        ),
        (
            {  # a module of its own, whose path does not end like its folder's
                "name/go.mod": "module example.com/people\n",
                "util/util.go": (
                    'package util\n\nimport (\n\t"fmt"\n\n\t"example.com/people"\n)\n\n'
                    "func Twice(x int) string {\n\treturn fmt.Sprint(name.Name{})\n}\n"
                ),
            },
            ["util/util_test.go"],
        ),
    ],
    ids="apart same-package importer subprocess second-module".split(),
)
def test_go_interface_method_selects_only_the_tests_of_code_that_loads_it(
    tmp_path, extra, doubtful
):
    res = _affected(tmp_path, {**GO, **extra}, "name/name.go", 'return "a"', 'return "b"')
    assert res["affected_tests"] == sorted(["name/name_test.go", *doubtful])
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    ("extra", "flagged"),
    [
        ({}, False),  # no module that says `len` can load the edited one
        (
            {  # its test calls it, and so does code that no test left out loads
                "mod0.py": "import shadow\n\n\ndef use0(xs):\n    return len(xs)\n",
                "apart.py": "from mod0 import use0\n\n\ndef run():\n    return use0([1])\n",
            },
            True,
        ),
        (
            {  # the skipped call is in code whose own users have no edge
                "mod0.py": "import shadow\n\n\ndef use0(xs):\n    return len(xs)\n",
                "app.py": "import mod0\n\n\ndef run(name, xs):\n    return getattr(mod0, name)(xs)\n",
                "tests/test_m0.py": (
                    "from app import run\n\n\ndef test_m0():\n    assert run('use0', [1])\n"
                ),
            },
            True,
        ),
        (
            {
                "app.py": "import shadow\n\n\ndef two():\n    return 2\n",
                "tests/test_app.py": "from app import two\n\n\ndef test_a():\n    assert two()\n",
            },
            False,
        ),
    ],
    ids="cannot-load loads loads-and-hides loaded-by-another-test".split(),
)
def test_a_call_taken_for_a_builtin_is_a_doubt_only_where_it_can_be_ours(tmp_path, extra, flagged):
    files = {"shadow.py": "def len(x):\n    return 42\n"}
    for i in range(3):
        files[f"mod{i}.py"] = f"def use{i}(xs):\n    return len(xs)\n"
        files[f"tests/test_m{i}.py"] = (
            f"from mod{i} import use{i}\n\n\ndef test_m{i}():\n    assert use{i}([1]) == 1\n"
        )
    res = _affected(tmp_path, {**files, **extra}, "shadow.py", "return 42", "return 43")
    assert res["shadowed_builtin_skipped"] == 3
    assert ("tests/test_m0.py" in res["affected_tests"]) is flagged
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    ("far", "conftest", "flagged"),
    [
        ("def test_far():\n    assert 1\n", "", False),
        ("def test_far(request):\n    request.getfixturevalue('conn')\n", "", True),
        ("def test_far(request):\n    request.getfixturevalue('named')\n", '(name="named")', True),
        ("def test_far(named):\n    assert named\n", '(name="named")', True),
        ("def test_far():\n    assert 1\n", "(autouse=True)", True),
        ("def test_far(session):\n    assert session\n", "", True),
        ("def test_far(request):\n    request.getfixturevalue('session')\n", "", True),
        ("def test_far(request, n):\n    request.getfixturevalue(n)\n", "", True),
        ("def test_far(from_plugin):\n    assert from_plugin\n", "", True),
        ("def test_far(any_conn):\n    assert any_conn\n", "", True),
    ],
    ids="apart by-name renamed renamed-argument autouse argument-built-on-it built-on-it computed "
    "plugin asked-for-in-conftest".split(),
)
def test_a_fixture_is_a_doubt_only_for_tests_that_may_receive_it(tmp_path, far, conftest, flagged):
    files = {
        "db.py": "def connect():\n    return 1\n",
        "tests/conftest.py": (
            f"import pytest\nfrom db import connect\n\n\n@pytest.fixture{conftest}\n"
            "def conn():\n    return connect()\n\n\n@pytest.fixture\n"
            "def session(conn):\n    return conn\n"
        ),
        "tests/test_far.py": far,
    }
    fixture = "import pytest\n\n\n@pytest.fixture\n"
    if "plugin" in far:
        files["plugin.py"] = fixture + "def from_plugin(conn):\n    return conn\n"
        files["pytest.ini"] = "[pytest]\naddopts = -p plugin\n"
    if "any_conn" in far:
        files["tests/conftest.py"] += (
            "\n\n@pytest.fixture\ndef any_conn(request):\n    return request.getfixturevalue('conn')\n"
        )
    res = _affected(tmp_path, files, "db.py", "return 1", "return 2")
    assert (FAR in res["affected_tests"]) is flagged, res
    assert not res["truncated"], res["incomplete_reason"]


def test_an_index_whose_sources_cannot_be_read_selects_every_test_in_doubt(tmp_path):
    _py(tmp_path, {})
    index = Index(next(p.parent for p in tmp_path.rglob("agent")))
    res = find_affected_tests(
        index, repo_path=tmp_path / "gone", modified_spans={"lib/name.py": [(3, 3)]}
    )
    assert FAR in res["affected_tests"]


@pytest.mark.parametrize(
    ("files", "edit"),
    [
        (
            {  # the raw string's second line starts at the margin
                "go.mod": "module x\n",
                "a.go": (
                    "package x\n\nfunc One() int {\n\treturn 1\n}\n\nfunc Use(n int) int {\n"
                    "\tif n > 0 {\n\t\tprint(`first\nOne, two`)\n\t}\n\treturn One()\n}\n"
                ),
                "a_test.go": (
                    'package x\n\nimport "testing"\n\nfunc TestUse(t *testing.T) {\n\tUse(1)\n}\n'
                ),
                "b_test.go": 'package x\n\nimport "testing"\n\nfunc TestB(t *testing.T) {}\n',
            },
            "a.go",
        ),
        (
            {
                "go.mod": "module x\n",
                "a.go": (
                    "package x\n\nfunc One() int {\n\treturn 1\n}\n\n"
                    "func Two() int {\n\treturn One()\n}\n"
                ),
                "doc.go": (
                    "package x\n\n/*\nThree is {One, two}\n*/\nfunc Three() int {\n\treturn 3\n}\n"
                ),
                "a_test.go": (
                    'package x\n\nimport "testing"\n\nfunc TestUse(t *testing.T) {\n\tOne()\n}\n'
                ),
                "b_test.go": 'package x\n\nimport "testing"\n\nfunc TestB(t *testing.T) {}\n',
            },
            "a.go",
        ),
        (
            {
                "package.json": '{"scripts": {"test": "mocha"}}',
                "a.js": (
                    "function one() {\n  return 1\n}\nfunction use() {\n  log(`first\n[one]`);\n"
                    "  return one();\n}\nmodule.exports = { use };\n"
                ),
                "test/a.test.js": "const { use } = require('../a');\nit('a', () => { use(); });\n",
                "test/b.test.js": "it('b', () => { require(process.env.LIB); });\n",
            },
            "a.js",
        ),
    ],
    ids="go-raw-string go-comment js-template".split(),
)
def test_text_at_the_margin_is_no_module_level_value(tmp_path, files, edit):
    res = _affected(tmp_path, files, edit, "return 1", "return 2")
    assert len(res["affected_tests"]) == 1, res


@pytest.mark.parametrize(
    ("use", "flagged"),
    [
        ("", False),  # nothing in the repository names it
        ("// Get is exported.\ntype T struct{}\n\nfunc (t T) Get() int {\n\treturn 3\n}\n", False),
        ('var table = map[string]func() int{"get": Get}\n', True),
        ("func Table() int {\n\treturn run(Get)\n}\n", True),
        ("//export Get\nvar exported int\n", True),  # C code calls it
        ("//go:linkname Get runtime.get\n", True),
    ],
    ids="unnamed method-of-that-name value argument cgo linkname".split(),
)
def test_a_go_function_no_code_names_has_no_hidden_user(tmp_path, use, flagged):
    files = {
        "go.mod": "module x\n",
        "a.go": "package x\n\nfunc Get() int {\n\treturn one()\n}\n\nfunc one() int {\n\treturn 1\n}\n",
        "b.go": "package x\n\n" + use,
        "a_test.go": 'package x\n\nimport "testing"\n\nfunc TestOne(t *testing.T) {\n\tone()\n}\n',
        "b_test.go": 'package x\n\nimport "testing"\n\nfunc TestB(t *testing.T) {}\n',
    }
    res = _affected(tmp_path, files, "a.go", "return 1", "return 2")
    assert "a_test.go" in res["affected_tests"]
    assert ("b_test.go" in res["affected_tests"]) is flagged, res
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize("module", ["example.com/x", None])
def test_a_go_function_only_an_external_test_package_passes_on(tmp_path, module):
    """`package x_test` says `x.Get`, through an import that resolves to nothing without go.mod."""
    files = {
        "a.go": "package x\n\nfunc Get() int {\n\treturn 1\n}\n",
        "a_test.go": (
            'package x_test\n\nimport (\n\t"testing"\n\n\t"example.com/x"\n)\n\n'
            "func TestA(t *testing.T) {\n\trun(x.Get)\n}\n"
        ),
    }
    files["far/far.go"] = "package far\n"
    files["far/far_test.go"] = files["a_test.go"].replace("x_test", "far", 1)
    if module:
        files["go.mod"] = f"module {module}\n"
    res = _affected(tmp_path, files, "a.go", "return 1", "return 2")
    assert res["affected_tests"] == ["a_test.go", "far/far_test.go"]


@pytest.mark.parametrize(
    "line",
    [
        "import x from 'virtual:pwa-register';",
        "import x from '$app/environment';",
        "import x from './logo.svg?url';",
        "import x from './real?raw';",
        "import x from './font.woff2';",
        "import type { x } from './generated/api';",
    ],
)
def test_an_import_of_no_code_does_not_make_a_test_of_every_edit(tmp_path, line):
    files = {
        "package.json": '{"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "1"}}',
        "lib/fmt.ts": "export function up() {\n  return 1;\n}\n",
        "other/widget.ts": line + "\nexport function widget() {\n  return 5;\n}\n",
        "test/fmt.test.ts": "import { up } from '../lib/fmt';\nit('near', () => up());\n",
        "test/widget.test.ts": "import { widget } from '../other/widget';\nit('w', () => widget());\n",
    }
    res = _affected(tmp_path, files, "lib/fmt.ts", "return 1", "return 2")
    assert res["affected_tests"] == ["test/fmt.test.ts"]


def test_a_build_output_is_a_test_of_the_edit_where_loads_cannot_be_told(tmp_path):
    files = {
        "package.json": '{"dependencies": {"nuxt": "3"}}',
        JS_FAR: "const m = require('../dist/bundle.js');\nit('far', () => { m.go(); });\n",
    }
    assert JS_FAR in _js(tmp_path, files)["affected_tests"]


@pytest.mark.parametrize(
    ("conftest", "selected"),
    [
        ("from db import connect\n\nSTATE = connect()\n", True),
        ("import db\n\nSTATE = db.connect()\n", True),
        ("from db import LIMIT\n\nSIZE = LIMIT * 2\n", True),
        (
            "import pytest\nfrom db import connect\n\nSIZE = 2\n\n\n@pytest.fixture\n"
            "def conn():\n    return connect()\n",
            False,
        ),
    ],
    ids="name module constant fixture-only".split(),
)
def test_the_module_code_of_a_conftest_runs_for_every_test_below_it(tmp_path, conftest, selected):
    files = {
        "db.py": "LIMIT = 1\n\n\ndef connect():\n    return 1\n",
        "other.py": "def f():\n    return 5\n",
        "tests/conftest.py": conftest,
        FAR: "from other import f\n\n\ndef test_far():\n    assert f()\n",
    }
    old = "LIMIT = 1" if "LIMIT" in conftest else "return 1"
    res = _affected(tmp_path, files, "db.py", old, old.replace("1", "2"))
    assert res["affected_tests"] == [FAR] * selected
    assert not res["truncated"], res["incomplete_reason"]
