"""Tests that ran edited code with no call edge to it, which `diff --affected-tests` left out
without saying so. Each project's `tests/test_it.py` (or the named files) fails when its edit
is applied and the project is run."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

from repo2graph.graphdiff import _go_stdlib_shape

TEST = "tests/test_it.py"


def _py(source: str, call: str) -> str:
    return f"{source}\n\n\ndef test_it():\n    assert {call}\n"


def _missed(tmp_path, files, path, old, new, *needed):
    got = _affected(tmp_path, files, path, old, new)
    return set(needed or [TEST]) - set(got["affected_tests"])


@pytest.mark.parametrize(
    "init", ["pkg/__init__.py", "pkg/sub/__init__.py"], ids=["package", "subpackage"]
)
def test_an_edited_package_init_runs_for_every_module_of_the_package(tmp_path, init):
    files = {
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/deep.py": "import os\n\n\ndef mode():\n    return os.environ.get('MODE')\n",
        "pkg/app.py": "from pkg.sub.deep import mode\n\n\ndef f():\n    return mode()\n",
        TEST: _py("from pkg.app import f", "f() == 'a'"),
    }
    files[init] = "import os\nos.environ['MODE'] = 'a'\n"
    assert not _missed(tmp_path, files, init, "'a'", "'b'")


# A unit test calls the method directly; the other test gets it run by a library.
_LIB = {
    "external_base": {
        "lib/m.py": (
            "import json\n\n\nclass Enc(json.JSONEncoder):\n    def default(self, o):\n"
            "        return sorted(o)\n"
        ),
        "lib/app.py": (
            "import json\nfrom lib.m import Enc\n\n\ndef run():\n"
            "    return json.dumps({2, 1}, cls=Enc)\n"
        ),
        "tests/test_unit.py": _py("from lib.m import Enc", "Enc().default({1})"),
    },
    "no_base": {
        "lib/m.py": (
            "class Sink:\n    def __init__(self):\n        self.out = []\n\n"
            "    def write(self, o):\n        self.out += sorted(o)\n"
        ),
        "lib/app.py": (
            "from lib.m import Sink\n\n\ndef run():\n    s = Sink()\n"
            "    print('ab', file=s, end='')\n    return s.out\n"
        ),
        "tests/test_unit.py": _py("from lib.m import Sink", "Sink().write('a') is None"),
    },
}


@pytest.mark.parametrize("case", list(_LIB))
def test_a_method_only_tests_call_by_name_is_reached_through_its_class(tmp_path, case):
    files = {**_LIB[case], TEST: _py("from lib.app import run", "run()")}
    needed = (TEST, "tests/test_unit.py")
    assert not _missed(tmp_path, files, "lib/m.py", "sorted(o)", "sorted(o)[::-1]", *needed)


@pytest.mark.parametrize(
    ("method", "use"),
    [("write", "print('b', file=Res())"), ("close", "contextlib.closing(Res()).__exit__()")],
)
def test_a_protocol_method_also_called_in_its_class_is_reached_through_it(tmp_path, method, use):
    files = {
        "lib/m.py": (
            f"class Res:\n    def {method}(self, s='a'):\n        return s\n\n"
            f"    def show(self):\n        return self.{method}()\n"
        ),
        "lib/app.py": (
            f"import contextlib\nfrom lib.m import Res\n\n\ndef run():\n    {use}\n    return 1\n"
        ),
        TEST: _py("from lib.app import run", "run() == 1"),
        "tests/test_unit.py": _py("from lib.m import Res", "Res().show()"),
    }
    needed = (TEST, "tests/test_unit.py")
    assert not _missed(tmp_path, files, "lib/m.py", "return s", "raise OSError(s)", *needed)


def test_a_mixin_method_overrides_the_other_bases_of_its_class(tmp_path):
    files = {
        "lib/base.py": (
            "class Base:\n    def hook(self):\n        return 0\n\n"
            "    def run(self):\n        return self.hook()\n"
        ),
        "lib/mix.py": (
            "class Mix:\n    def hook(self):\n        return 1\n\n"
            "    def twice(self):\n        return self.hook() * 2\n"
        ),
        "lib/app.py": (
            "from lib.base import Base\nfrom lib.mix import Mix\n\n\nclass App(Mix, Base):\n"
            "    pass\n\n\ndef main():\n    return App().run()\n"
        ),
        TEST: _py("from lib.app import main", "main() == 1"),
        "tests/test_unit.py": _py("from lib.mix import Mix", "Mix().twice() == 2"),
    }
    assert not _missed(tmp_path, files, "lib/mix.py", "return 1", "return 3")


@pytest.mark.parametrize(
    "files",
    [
        {
            "lib/ops.py": "def up(s):\n    return s.upper()\n\n\nOPS = {\n    'u': up,\n}\n",
            "lib/run.py": "from lib.ops import OPS\n\n\ndef run():\n    return OPS['u']('a')\n",
        },
        {
            "lib/ops.py": "def up(s):\n    return s.upper()\n",
            "lib/run.py": "from lib.ops import up\n\n\ndef run():\n    return next(map(up, 'a'))\n",
        },
    ],
    ids=["table", "argument"],
)
def test_a_two_letter_function_used_as_a_value_is_followed(tmp_path, files):
    files = {**files, TEST: _py("from lib.run import run", "run() == 'A'")}
    assert not _missed(tmp_path, files, "lib/ops.py", "s.upper()", "s")


@pytest.mark.parametrize(
    "load",
    [
        "const m = await import('./plug.js');\n  return m.compute();",
        "return import('./plug.js').then((m) => m.compute());",
    ],
    ids=["await", "then"],
)
def test_a_dynamically_imported_module_reaches_its_importer(tmp_path, load):
    files = {
        "lib/plug.js": "export function compute() {\n  return 1;\n}\n",
        "lib/app.js": f"export async function run() {{\n  {load}\n}}\n",
        "tests/run.test.js": "import { run } from '../lib/app.js';\nit('r', () => run());\n",
    }
    needed = "tests/run.test.js"
    assert not _missed(tmp_path, files, "lib/plug.js", "return 1", "return 2", needed)


def _spec(body: str, require: str) -> str:
    return (
        f"require '{require}'\n\nRSpec.describe 'x' do\n  it 'works' do\n    {body}\n  end\nend\n"
    )


@pytest.mark.parametrize(
    "old,new", [("@v = v", "@v = v + 1"), ('"$#{@v}"', '"E#{@v}"')], ids=["initialize", "to_s"]
)
def test_ruby_new_is_a_call_of_the_class(tmp_path, old, new):
    files = {
        "lib/money.rb": (
            "class Money\n  def initialize(v)\n    @v = v\n  end\n\n"
            '  def to_s\n    "$#{@v}"\n  end\nend\n'
        ),
        "lib/receipt.rb": (
            "require 'money'\n\nclass Receipt\n  def line\n"
            '    "total #{Money.new(1)}"\n  end\nend\n'
        ),
        "spec/money_spec.rb": _spec("Money.new(1).to_s", "money"),
        "spec/receipt_spec.rb": _spec("Receipt.new.line", "receipt"),
    }
    needed = ("spec/money_spec.rb", "spec/receipt_spec.rb")
    assert not _missed(tmp_path, files, "lib/money.rb", old, new, *needed)


def test_a_cpp_destructor_runs_where_its_class_is_built(tmp_path):
    files = {
        "include/g.h": "class Guard {\npublic:\n    ~Guard();\n};\n\nvoid work();\n",
        "src/g.cpp": '#include "g.h"\n\nGuard::~Guard() {\n    count += 1;\n}\n',
        "src/w.cpp": '#include "g.h"\n\nvoid work() {\n    Guard g;\n}\n',
        "tests/work_test.cpp": '#include "g.h"\n\nTEST(Work, T) {\n    work();\n}\n',
    }
    needed = "tests/work_test.cpp"
    assert not _missed(tmp_path, files, "src/g.cpp", "count += 1", "count += 2", needed)


@pytest.mark.parametrize(
    "ext,singleton,use,test_dir",
    [
        (
            "kt",
            "object ByLen : Comparator<String> {\n    override fun compare(a: String, b: String): Int {\n"
            "        return a.length - b.length\n    }\n}\n",
            "fun order(xs: List<String>): List<String> {\n    return xs.sortedWith(ByLen)\n}\n",
            "src/test/kotlin",
        ),
        (
            "scala",
            "object ByLen extends Ordering[String] {\n  def compare(a: String, b: String): Int = {\n"
            "    a.length - b.length\n  }\n}\n",
            "object Sorter {\n  def order(xs: List[String]): List[String] = {\n"
            "    xs.sorted(ByLen)\n  }\n}\n",
            "src/test/scala",
        ),
    ],
    ids=["kotlin", "scala"],
)
def test_a_singleton_passed_as_a_value_is_followed(tmp_path, ext, singleton, use, test_dir):
    main_dir = test_dir.replace("test", "main")
    unit, other = f"{test_dir}/ByLenTest.{ext}", f"{test_dir}/SortTest.{ext}"
    call = "Sorter.order(Nil)" if ext == "scala" else "order(listOf())"
    body = "class {0} {{\n    @Test\n    {1} t() {{\n        {2}\n    }}\n}}\n"
    fun = "def" if ext == "scala" else "fun"
    files = {
        f"{main_dir}/ByLen.{ext}": singleton,
        f"{main_dir}/Sort.{ext}": use,
        unit: body.format("ByLenTest", fun, 'ByLen.compare("a", "b")'),
        other: body.format("SortTest", fun, call),
    }
    path = f"{main_dir}/ByLen.{ext}"
    old, new = "a.length - b.length", "b.length - a.length"
    assert not _missed(tmp_path, files, path, old, new, unit, other)


@pytest.mark.parametrize(
    "signature,name",
    [
        ("func (q *PQ) Push(x any)", "Push"),
        ("func (p *Pipe) Push(t string, o *PushOptions) error", "Push"),
        ("func (f File) Stat() (fs.FileInfo, error)", "Stat"),
        ("func (f FS) Stat(name string) (fs.FileInfo, error)", "Stat"),
    ],
)
def test_go_standard_library_signatures(signature, name):
    assert _go_stdlib_shape({"name": name, "signature": signature})
