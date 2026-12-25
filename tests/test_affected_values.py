"""A function used as a value (`x ? work : spare`, `array_map('work', $xs)`) is run by whoever
holds it, with no call to show for it. `work` has another, tested caller in every case here, so
nothing else marks the selection incomplete."""

from __future__ import annotations

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

from repo2graph.graphdiff import _function_value_line, _TestWalk, _value_line, _value_ref_re

#: extension -> lines that use function `work` as a value.
USES = {
    "py": [
        "f = work if x else spare",
        "f = spare if x else work",
        "f = x or work",
        "f = x and work",
        "    yield work",
        "        work",
        "        else work",
        "    if f := work:",
        "    for f in work, spare:",
        "    x.cb = work",
        "    return max([x], key=work)",
    ],
    "ts": [
        "const g = x ? work : spare;",
        "const g = x ? spare : work;",
        "    ? work",
        "const g = work || x;",
        "const g = x && work;",
        "const g = x.cb ?? work;",
        "x.cb ??= work;",
        "const pick = () => work;",
        "  work,",
        "const g = work as any;",
        "const g = work!;",
        "const g = work satisfies Fn;",
        "return work.call(null, x);",
        "const o = { cb: work };",
        "x.map(foo?.work);",
    ],
    "cc": [
        "Fn f = x ? work : spare;",
        "Fn f = x ? &work : &spare;",
        "Fn f = (Fn)work;",
        "Fn f = static_cast<Fn>(&work);",
        "out << work;",
        "auto v = xs | work;",
        "    work,",
        "  S() : f(work) {}",
        "Fn f = work<int>;",
    ],
    "rs": [
        "let f = if x > 0 { work } else { spare };",
        "let f = work as fn(i32) -> i32;",
        "        1 => work,",
        "    work",
        "let f = &work;",
        "let f = crate::foo::work;",
    ],
    "kt": [
        "val f = if (x > 0) ::work else ::spare",
        "        1 -> ::work",
        "val f = pick() ?: ::work",
    ],
    "swift": ["let f = x > 0 ? work : spare", "let f = pick() ?? work", "    work"],
    "php": [
        "return array_map('work', [$x]);",
        'return usort($a, "work");',
        "$f = $x ? 'work' : 'spare';",
        "$f = 'App\\work';",
    ],
    "go": ["\tf := foo.work", "\treturn apply(foo.work, x)", "\t1: work,", "\t\tfoo.work,"],
}
#: extension -> lines that name `work` without using the function's value.
OTHERS = {
    "py": ["y = work(1)", "# x or work", "work = 1", "The work or the rest", "f(work=1)"],
    "ts": ["const g = work(1);", "// x || work", "const o = { work: 1 };", "x.work = 1;"],
    "cc": ["int work(int x);", "return work(1);", "p->work;", "s.work = 1;"],
    "kt": ["val y = price(work)", "import a.work"],
    "php": ["$x = work(1);", "$a['work'] = 1;", "echo 'the work';"],
}
#: The same for method `Foo.work`.
METHOD_USES = {
    "java": [
        "f = x > 0 ? Foo::work : Foo::spare;",
        "    case 1 -> Foo::work;",
        "((Fn) Foo::work).run(x);",
        "new Task(foo::work)",
    ],
    "cs": [
        "f = x > 0 ? Foo.work : Foo.spare;",
        "    1 => Foo.work,",
        "Changed += Foo.work;",
        "typeof(Foo).GetMethod(nameof(Foo.work));",
        "xs.Select(work);",
    ],
    "scala": [
        "val f = if (x > 0) work else spare",
        "(List(x) map work).head",
        "val f = work _",
        "  case 1 => work",
        "List(x).map(Foo.work)",
        "def all: List[Int] = List(1).map(work)",
        "def pick: Int => Int = work",
    ],
    "rb": [
        "[x].map(&Foo.method(:work))",
        "Foo.public_send('work', x)",
        "before_action :work",
        "xs.each(&:work)",
    ],
}


def _uses(line: str, ext: str, owner: str = "") -> bool:
    rx = _value_ref_re(
        {
            "name": "work",
            "qualname": f"{owner}work",
            "path": f"src/foo.{ext}",
            "kind": "method" if owner else "function",
        },
        through=("", "foo") if ext == "go" else (),
    )
    return rx is not None and _value_line(rx, line, ("work",)) is not None


@pytest.mark.parametrize(("ext", "line"), [(e, ln) for e, lines in USES.items() for ln in lines])
def test_a_function_is_seen_in_every_value_position(ext, line):
    assert _uses(line, ext)


@pytest.mark.parametrize(
    ("ext", "line"), [(e, ln) for e, lines in METHOD_USES.items() for ln in lines]
)
def test_a_method_is_seen_in_every_value_position(ext, line):
    assert _uses(line, ext, "Foo.")


@pytest.mark.parametrize(("ext", "line"), [(e, ln) for e, lines in OTHERS.items() for ln in lines])
def test_a_call_a_key_a_declaration_or_a_comment_is_no_value(ext, line):
    assert not _uses(line, ext)


@pytest.mark.parametrize(
    "unit", ["a.", "(a", "a ", "? ", "[", '"', "<a", "send ", "::", "x method"]
)
@pytest.mark.parametrize("ext", ["py", "ts", "cc", "scala", "php", "rb", "java"])
def test_the_value_patterns_stay_linear_on_one_long_line(ext, unit):
    for owner in ("", "Foo."):
        assert_linear(lambda n, owner=owner: _uses(unit * n + "work", ext, owner), 20_000)


def _python(run: str) -> dict[str, str]:
    return {
        "app/__init__.py": "",
        "app/foo.py": "def work(x):\n    return x  # OLD\n\n\ndef spare(x):\n    return x\n",
        "app/chain.py": "from app.foo import work\n\n\ndef one(x):\n    return work(x)\n\n\n"
        "def two(x):\n    return one(x)\n\n\ndef three(x):\n    return two(x)\n",
        "app/other.py": "from app.chain import three\nfrom app.foo import work\n\n\n"
        "def other():\n    return work(2) + three(1)\n",
        "app/run.py": run,
        "tests/test_other.py": "from app.other import other\n\n\ndef test_other():\n    assert other() == 3\n",
        "tests/test_run.py": "from app.run import run\n\n\ndef test_run():\n    assert run(1) == 1\n",
    }


@pytest.mark.parametrize(
    "run",
    [
        "from app.foo import spare, work\n\n\ndef run(x):\n    f = work if x else spare\n    return f(x)\n",
        # `three` reaches `work` through two other functions.
        "from app.chain import three\n\n\ndef run(x):\n    return max([x], key=three)\n",
    ],
    ids=["conditional", "far-up"],
)
def test_the_test_of_code_holding_a_function_that_others_call_is_selected(tmp_path, run):
    result = _affected(tmp_path, _python(run), "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py", "tests/test_run.py"]


def test_a_word_of_a_docstring_is_no_value(tmp_path):
    run = 'from app.foo import work\n\n\ndef run(x):\n    """Do the rest or work"""\n    return x\n'
    result = _affected(tmp_path, _python(run), "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py"]


def test_php_and_ruby_code_that_no_line_ties_to_the_file_is_searched(tmp_path):
    """Both load a file by name or through Composer, so nothing imports it."""
    php = {
        "composer.json": '{"autoload":{"files":["lib/foo.php"]}}',
        "lib/foo.php": "<?php\nfunction work(int $x): int {\n    return $x; // OLD\n}\n",
        "src/Other.php": "<?php\nclass Other {\n    public function go(): int {\n"
        "        return work(2);\n    }\n}\n",
        "src/Run.php": "<?php\nclass Run {\n    public function go(int $x): array {\n"
        "        return array_map('work', [$x]);\n    }\n}\n",
        "tests/RunTest.php": "<?php\nuse PHPUnit\\Framework\\TestCase;\n\n"
        "class RunTest extends TestCase {\n    public function testWorks(): void {\n"
        "        $this->assertSame([1], (new Run())->go(1));\n    }\n}\n",
    }
    result = _affected(tmp_path, php, "lib/foo.php", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/RunTest.php"]


def _held(ext: str, code: str, owner: str = "", bound: tuple[str, ...] | None = None) -> bool:
    """Whether the function `run`, or `Run`, with this `code` holds `work` as a value."""
    node = {
        "name": "work",
        "qualname": f"{owner}work",
        "path": f"src/foo.{ext}",
        "kind": "method" if owner else "function",
    }
    rx = _value_ref_re(node, local=bool(owner), through=("foo",) if ext == "go" else ())
    assert rx
    names = frozenset(bound) if bound is not None else None
    holder = "Run" if ext in ("go", "cs") else "run"
    return (
        _function_value_line(node, ("work",), [rx], code, holder, f"src/run.{ext}", names)
        is not None
    )


@pytest.mark.parametrize(
    ("ext", "owner", "code"),
    [
        # A `) {` further down is no end of the parameters.
        (
            "go",
            "",
            "func Run(x int) int {\n\tf := foo.work\n\tif ready() {\n\t\treturn f(x)\n\t}\n}",
        ),
        ("go", "", "func Run(x int) int {\n\tn := apply(foo.work, x)\n\tdone := func() {\n\t}\n}"),
        ("ts", "", "const run = (x) => {\n  const g = work;\n  if (x) {\n    g(x);\n  }\n};"),
        ("ts", "", "const run = useMemo(() => pick(work, x), [x]);"),
        (
            "cc",
            "",
            "int S::run(int x) noexcept {\n  Fn f = work;\n  if (ok(x)) {\n    f(x);\n  }\n}",
        ),
        (
            "java",
            "Foo.",
            "int run(int x) throws E {\n  Op f = Foo::work;\n  if (ready()) {\n  }\n}",
        ),
        ("py", "", "    def run(self, xs):\n        return list(map(work, xs))"),
        # A keyword argument on its own line assigns nothing.
        ("py", "", "def run(x):\n    return call(\n        work=work,\n    )"),
        ("py", "", "def run(x):\n    return call(\n        work=other,\n        cb=work,\n    )"),
        ("tsx", "", "function run(x) {\n  return (\n    <List\n      work={work}\n    />\n  );\n}"),
        ("kt", "", "fun run(x: Int): Int {\n    return apply1(\n        work = ::work,\n    )\n}"),
        # A default in the signature.
        ("py", "", "def run(x, fns=(work,)):\n    return fns[0](x)"),
        ("py", "", "def run(\n    x,\n    fns=[spare, work],\n):\n    return fns[1](x)"),
        ("kt", "", "fun run(x: Int, f: (Int) -> Int = ::work): Int = f(x)"),
        # Not a comment, an import or a string.
        ("rs", "", "struct Cfg {\n    #[arg(value_parser = work)]\n    port: i32,\n}"),
        ("rs", "", 'struct Cfg {\n    #[serde(default = "work")]\n    port: i32,\n}'),
        ("rs", "", 'fn run() {\n    let f: (&\'static str, F) = ("a", work);\n}'),
        ("c", "", "void run(Fn *out) {\n  *out = work;\n}"),
        ("cs", "Foo.", "int Run(int x) {\n  using var t = new Timer(Foo.work);\n}"),
        ("cs", "Foo.", "int Run(int x) {\n  using (var t = new Timer(Foo.work)) {\n  }\n}"),
        ("js", "", "function run(x) {\n  ;[work, spare].forEach((g) => g(x))\n}"),
        ("js", "", "function run(xs) {\n  return (\n  from(xs).pipe(map(work))\n  )\n}"),
        ("py", "", 'def run(xs):\n    return f"{list(map(work, xs))}"'),
        # Through the class, however it is written.
        ("rs", "Foo.", "fn run(xs: V) -> V {\n    xs.map(Self::work)\n}"),
        ("py", "Foo.", "def run(cls, xs):\n    return map(cls.work, xs)"),
        ("php", "Foo.", "function run($xs) {\n    return array_map('self::work', $xs);\n}"),
        ("php", "Foo.", "function run($xs) {\n    return array_map('\\\\A\\\\Foo::work', $xs);\n}"),
        # A local hides the bare name only.
        ("java", "Foo.", "int run(int x) {\n  int work = 1;\n  return go(Foo::work);\n}"),
    ],
)
def test_a_function_held_in_ordinary_code_is_seen(ext, owner, code):
    assert _held(ext, code, owner)


@pytest.mark.parametrize(
    ("ext", "code", "bound"),
    [
        ("py", "def run(work):\n    return [work]", None),
        ("py", "def run(rows):\n    for title, work in rows:\n        x = title or work", None),
        ("py", "def run(p):\n    with open(p) as work:\n        return list(work)", None),
        ("py", "def run(rows):\n    a, work = rows\n    return [work]", None),
        ("py", "def run(rows):\n    x = 1  # fetch and work\n    return x", None),
        # The file imports no `work`, so neither a bare name nor a field is the function.
        ("py", "def run(rows):\n    return [row.work, work]", ("foo",)),
        ("ts", "function run(row) {\n  return row.work;\n}", ("spare",)),
        ("go", "func Run(u U) string {\n\treturn (u.work)\n}", None),
        ("go", "func (work T) Run() string {\n\treturn show(foo.x, work)\n}", None),
        (
            "cc",
            "int run(int x) {\n  std::vector<int> work = pick(x);\n  return sum(work);\n}",
            None,
        ),
        ("cc", "int run(const T& work) {\n  return sum(work);\n}", None),
    ],
)
def test_a_local_or_a_field_of_the_same_name_is_no_value(ext, code, bound):
    assert not _held(ext, code, bound=bound)


WORK_PY = _python("def run(x):\n    return x\n")
WORK_TS = "export function work(x) {\n  return x; // OLD\n}\n\nexport function spare(x) {\n  return x;\n}\n"
OTHER_TS = "import { work } from './foo';\n\nexport function other() {\n  return work(2);\n}\n"


def _typescript(run: str, foo: str = WORK_TS, other: str = OTHER_TS) -> dict[str, str]:
    test = "import {{ {0} }} from '../src/{0}';\n\ntest('{0}', () => {{\n  {0}(1);\n}});\n"
    return {
        "package.json": '{"name": "a", "devDependencies": {"vitest": "1"}}',
        "src/foo.ts": foo,
        "src/other.ts": other,
        "src/run.ts": run,
        "test/other.test.ts": test.format("other"),
        "test/run.test.ts": test.format("run"),
    }


@pytest.mark.parametrize(
    ("foo", "other", "run"),
    [
        (
            "class Service:\n    def work(self, x):\n        return x  # OLD\n\n\nservice = Service()\n",
            "from app.foo import Service\n\n\ndef other():\n    return Service().work(3)\n",
            "from app.foo import service\n\n\ndef run(x):\n    return list(map(service.work, [x]))[0]\n",
        ),
        (
            "class Base:\n    def work(self, x):\n        return x  # OLD\n",
            "from app.foo import Base\n\n\ndef other():\n    return Base().work(3)\n",
            "from app.foo import Base\n\n\nclass Child(Base):\n    def go(self, xs):\n"
            "        return list(map(self.work, xs))\n\n\ndef run(x):\n    return Child().go([x])[0]\n",
        ),
        (
            "def work(x):\n    return x  # OLD\n",
            "from app.foo import work\n\n\ndef other():\n    return work(3)\n",
            "from app import do_work\n\n\ndef run(x):\n    return list(map(do_work, [x]))[0]\n",
        ),
    ],
    ids=["instance", "subclass", "renamed-by-the-package"],
)
def test_a_python_method_or_alias_held_as_a_value_selects_its_test(tmp_path, foo, other, run):
    files = {**WORK_PY, "app/foo.py": foo, "app/other.py": other, "app/run.py": run}
    del files["app/chain.py"]
    if "do_work" in run:
        files["app/__init__.py"] = "from app.foo import work as do_work\n"
    result = _affected(tmp_path, files, "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py", "tests/test_run.py"]


@pytest.mark.parametrize(
    ("foo", "other", "run"),
    [
        (
            "export class Ctrl {\n  work(x) {\n    return x; // OLD\n  }\n}\n\nexport default new Ctrl();\n",
            "import { Ctrl } from './foo';\n\nexport function other() {\n  return new Ctrl().work(2);\n}\n",
            "import routes from './foo';\n\nexport function run(x) {\n  return [x].map(routes.work)[0];\n}\n",
        ),
        (
            "export default function work(x) {\n  return x; // OLD\n}\n",
            "import work from './foo';\n\nexport function other() {\n  return work(2);\n}\n",
            "import handler from './foo';\n\nexport function run(x) {\n  return [x].map(handler)[0];\n}\n",
        ),
    ],
    ids=["instance", "default-export"],
)
def test_a_js_method_or_default_export_held_as_a_value_selects_its_test(tmp_path, foo, other, run):
    result = _affected(tmp_path, _typescript(run, foo, other), "src/foo.ts", "OLD", "NEW")
    assert result["affected_tests"] == ["test/other.test.ts", "test/run.test.ts"]


@pytest.mark.parametrize(
    "run",
    [
        "import { work } from './foo';\n\nfunction apply(f, x) {\n  return f(x);\n}\n\n"
        "export const run = x => apply(work, x);\n",
        "import * as foo from './foo';\n\nfunction apply(lib, x) {\n  return [x].map(lib.work)[0];\n}\n\n"
        "export function run(x) {\n  return apply(foo, x);\n}\n",
        "import {\n  spare,\n  // the helpers below don't tree-shake\n  work,\n} from './foo';\n\n"
        "export function run(x) {\n  return [x].map(work)[0];\n}\n",
        "import { work } from './barrel';\n\nexport function run(x) {\n  return [x].map(work)[0];\n}\n",
        "import { work } from './foo';\n\nexport function run(x) {\n"
        "  return String(x).split(/\\//).map(work)[0];\n}\n",
        "import { work } from './foo';\n\nexport function run(x) {\n"
        '  return String(x).replace(/"/g, work);\n}\n',
        "import { work } from './foo';\n\nexport function run(x) {\n  const total = x;\n"
        "  return total! / [x].map(work)[0] / 100;\n}\n",
        "import * as foo from './foo';\n\nclass Store {\n  run(x) {\n    return [x].map(this.work)[0];\n  }\n}\n\n"
        "Object.assign(Store.prototype, foo);\n\nexport function run(x) {\n  return new Store().run(x);\n}\n",
        "import * as actions from './foo';\n\nfunction Bar(props) {\n  return on(props.work);\n}\n\n"
        "export function run(x) {\n  return Bar({ ...actions, x });\n}\n",
        "import { work } from './foo';\n\nexport function run(x) {\n"
        "  return <p>{x} / <button onClick={work}>{x}</button></p>;\n}\n",
    ],
    ids=[
        "bare-arrow",
        "module-passed-on",
        "quote-in-import",
        "barrel",
        "slash-regex",
        "quote-regex",
        "division",
        "module-mixed-in",
        "module-spread",
        "jsx-slash",
    ],
)
def test_a_ts_function_held_in_any_form_selects_its_test(tmp_path, run):
    files = {**_typescript(run), "src/barrel.ts": "export {\n  work,\n  spare,\n} from './foo';\n"}
    if "<p>" in run:
        files["src/run.tsx"] = files.pop("src/run.ts")
    result = _affected(tmp_path, files, "src/foo.ts", "OLD", "NEW")
    assert result["affected_tests"] == ["test/other.test.ts", "test/run.test.ts"]


@pytest.mark.parametrize(
    "run",
    [
        "from app import foo\n\n\ndef apply(mod, x):\n    return list(map(mod.work, [x]))[0]\n\n\n"
        "def run(x):\n    return apply(foo, x)\n",
        "from app import foo\n\n\nclass R:\n    def __init__(self):\n        self.impl = foo\n\n"
        "    def go(self, x):\n        return list(map(self.impl.work, [x]))[0]\n\n\n"
        "def run(x):\n    return R().go(x)\n",
        "from app.foo import (\n    spare,  # padding (legacy)\n    work,\n)\n\n\n"
        "def run(x):\n    return list(map(work, [x]))[0]\n",
        "import app.foo as f\n\n\ndef apply(mod, x):\n    return list(map(mod.work, [x]))[0]\n\n\n"
        "def run(x):\n    return apply(f, x)\n",
        "from app import (\n    foo as f,\n)\n\n\ndef apply(mod, x):\n    return list(map(mod.work, [x]))[0]\n\n\n"
        "def run(x):\n    return apply(f, x)\n",
    ],
    ids=["module-parameter", "module-field", "bracket-in-import", "module-alias", "alias-in-list"],
)
def test_a_python_function_held_in_any_form_selects_its_test(tmp_path, run):
    result = _affected(tmp_path, _python(run), "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py", "tests/test_run.py"]


@pytest.mark.parametrize("names", ["work, spare", "\n  work,\n  spare,\n"])
def test_a_re_export_is_no_use_of_the_function(tmp_path, names):
    run = "import { unrelated } from './util';\n\nexport function run(x) {\n  return unrelated(x);\n}\n"
    util = f"export {{{names}}} from './foo';\n\nexport function unrelated(x) {{\n  return x;\n}}\n"
    files = {**_typescript(run), "src/util.ts": util}
    result = _affected(tmp_path, files, "src/foo.ts", "OLD", "NEW")
    assert result["affected_tests"] == ["test/other.test.ts"]


def test_a_field_named_like_a_function_of_a_held_module_is_no_use_of_it(tmp_path):
    run = (
        "from app import foo\n\n\nclass R:\n    def __init__(self, x):\n        self.work = x\n\n"
        "    def go(self):\n        return str(self.work)\n\n\ndef run(x):\n    return R(x).go()\n"
    )
    result = _affected(tmp_path, _python(run), "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py"]


def test_a_go_function_with_a_short_name_held_through_its_package_selects_its_test(tmp_path):
    def test(name: str) -> str:
        return (
            f'package {name.lower()}\n\nimport "testing"\n\n'
            f"func Test{name}(t *testing.T) {{\n\t{name}(1)\n}}\n"
        )

    files = {
        "go.mod": "module a\n",
        "foo/foo.go": "package foo\n\nfunc Up(x int) int {\n\treturn x // OLD\n}\n",
        "other/other.go": 'package other\n\nimport "a/foo"\n\nfunc Other(x int) int {\n\treturn foo.Up(x)\n}\n',
        "run/run.go": 'package run\n\nimport "a/foo"\n\nfunc apply(f func(int) int, x int) int {\n\treturn f(x)\n}\n\n'
        "func Run(x int) int {\n\treturn apply(foo.Up, x)\n}\n",
        "other/other_test.go": test("Other"),
        "run/run_test.go": test("Run"),
    }
    result = _affected(tmp_path, files, "foo/foo.go", "OLD", "NEW")
    assert result["affected_tests"] == ["other/other_test.go", "run/run_test.go"]


def _walk(root, chunks: dict[str, list[dict[str, str]]]) -> _TestWalk:
    walk = _TestWalk.__new__(_TestWalk)
    walk.root, walk.by_path, walk._held_words = root, chunks, {}
    return walk


def test_a_call_and_an_import_need_no_pattern(tmp_path):
    """A pattern for each function and file made one edit of this repository take 8 seconds."""
    (tmp_path / "a.py").write_text(
        "from b import work, held\n# work\nx = work(1)\ny = [held]\n", encoding="utf8"
    )
    walk = _walk(tmp_path, {})
    assert walk.may_hold("a.py", ("held",))
    assert not walk.may_hold("a.py", ("work",))


@pytest.mark.parametrize(
    "imports",
    [
        "from app.foo import spare, work\n",
        "from app.foo import (\n    spare,\n    work,\n)\n",
        "from .foo import spare, work\n",
    ],
)
def test_an_import_is_no_use_of_the_function(tmp_path, imports):
    run = "from app.util import unrelated\n\n\ndef run(x):\n    return unrelated(x)\n"
    util = "\n\ndef uses(x):\n    return work(x)\n\n\ndef unrelated(x):\n    return spare(x)\n"
    files = {**_python(run), "app/util.py": imports + util}
    result = _affected(tmp_path, files, "app/foo.py", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/test_other.py"]
    assert not result["truncated"], result["incomplete_reason"]


@pytest.mark.parametrize("starts", [False, True])
def test_a_main_guard_runs_only_when_a_test_starts_the_program(tmp_path, starts):
    """Importing `app.tool` does not run its `if __name__ == "__main__":`."""
    run = "from app.tool import helper\n\n\ndef run(x):\n    return helper(x)\n"
    tool = (
        "from app.foo import work\n\n\ndef helper(x):\n    return x\n\n\n"
        'if __name__ == "__main__":\n    print(work(1))\n'
    )
    files = {**_python(run), "app/tool.py": tool}
    if starts:
        files["tests/test_cli.py"] = (
            "import subprocess\nimport sys\n\n\ndef test_cli():\n"
            '    subprocess.run([sys.executable, "-m", "app.tool"], check=True)\n'
        )
    result = _affected(tmp_path, files, "app/foo.py", "OLD", "NEW")
    assert "tests/test_run.py" not in result["affected_tests"]
    assert ("tests/test_cli.py" in result["affected_tests"]) is starts
    assert not result["truncated"], result["incomplete_reason"]


def test_a_go_field_of_the_same_name_selects_nothing(tmp_path):
    files = {
        "go.mod": "module a\n",
        "p/foo.go": 'package p\n\nfunc Name() string {\n\treturn "x" // OLD\n}\n\n'
        "func Direct() string {\n\treturn Name()\n}\n",
        "p/user.go": "package p\n\ntype U struct {\n\tName string\n}\n\n"
        "func User(u U) string {\n\treturn (u.Name)\n}\n",
        "p/direct_test.go": 'package p\n\nimport "testing"\n\n'
        "func TestDirect(t *testing.T) {\n\tDirect()\n}\n",
        "p/user_test.go": 'package p\n\nimport "testing"\n\n'
        "func TestUser(t *testing.T) {\n\tUser(U{})\n}\n",
    }
    result = _affected(tmp_path, files, "p/foo.go", "OLD", "NEW")
    assert result["affected_tests"] == ["p/direct_test.go"]


def test_a_rust_serde_default_selects_the_tests_that_read_the_type(tmp_path):
    files = {
        "Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n',
        "src/lib.rs": "pub mod foo;\npub mod other;\npub mod run;\n",
        "src/foo.rs": "pub fn work() -> i32 {\n    1 // OLD\n}\n",
        "src/other.rs": "use crate::foo::work;\n\npub fn other() -> i32 {\n    work()\n}\n",
        "src/run.rs": "use crate::foo::work;\n\n#[derive(serde::Deserialize)]\npub struct Cfg {\n"
        '    #[serde(default = "work")]\n    pub port: i32,\n}\n\npub fn run() -> i32 {\n'
        '    serde_json::from_str::<Cfg>("{}").unwrap().port\n}\n',
        "tests/other.rs": "#[test]\nfn others() {\n    assert_eq!(a::other::other(), 1);\n}\n",
        "tests/run.rs": "#[test]\nfn runs() {\n    assert_eq!(a::run::run(), 1);\n}\n",
    }
    result = _affected(tmp_path, files, "src/foo.rs", "OLD", "NEW")
    assert result["affected_tests"] == ["tests/other.rs", "tests/run.rs"]


@pytest.mark.parametrize("unit", ["run(", "run ", "work, ", "a = ", "(x: work, ", "work=", "'work"])
@pytest.mark.parametrize("ext", ["py", "ts", "go", "cc", "cs", "rs"])
def test_reading_a_function_for_a_value_stays_linear(ext, unit):
    assert_linear(lambda n: _held(ext, f"def run({unit * n}work"), 20_000)


@pytest.mark.parametrize(("unit", "end"), [("x", "("), ("\n", "x"), (" ", "x"), ("import ", "x")])
def test_looking_for_a_held_name_stays_linear(tmp_path, unit, end):
    def look(n: int) -> None:
        _walk(tmp_path, {"a.js": [{"text": unit * n + end}]}).may_hold("a.js", ("work",))

    assert_linear(look, 20_000)
