"""A function used as a value (`x ? work : spare`, `array_map('work', $xs)`) is run by whoever
holds it, with no call to show for it. `work` has another, tested caller in every case here, so
nothing else marks the selection incomplete."""

from __future__ import annotations

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

from repo2graph.graphdiff import _value_line, _value_ref_re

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
        }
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
