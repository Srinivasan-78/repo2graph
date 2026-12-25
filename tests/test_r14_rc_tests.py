"""Affected-test selection: recheck of the round 14 merge."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

from repo2graph.graph import build
from repo2graph.graphdiff import _holder_readers
from repo2graph.parse import sniff_header_lang


def test_reading_holder_modules_is_linear() -> None:
    """Every chunk of the index was scanned once per module holding a value."""

    def run(size: int) -> None:
        files = [f"m{i}.py" for i in range(size)]
        chunks = [{"node_id": f"sym:{f}::read", "path": f, "text": "return X"} for f in files]
        index = SimpleNamespace(
            chunks=chunks, store=SimpleNamespace(node=lambda _: {"kind": "function"})
        )
        walk = SimpleNamespace(
            holder_lines={f: {"X = load"} for f in files},
            by_path={c["path"]: [c] for c in chunks},
        )
        assert len(_holder_readers(index, walk, set(files))) == size

    assert_linear(run, 8000)


CJS = "function add(a, b) {\n  return a + b;\n}\n"


@pytest.mark.parametrize(
    ("export", "flagged"),
    [
        ("module.exports = { add };\n", False),
        ("module.exports = {\n  add: add,\n};\n", False),
        ("exports.add = add;\n", False),
        ("module.exports = { add };\nconst table = { plus: add };\n", True),
        ("module.exports = { run: add };\n", True),
    ],
    ids=["shorthand", "pair", "exports", "also-held", "renamed"],
)
def test_a_commonjs_export_is_no_module_level_value(tmp_path, export, flagged) -> None:
    """Every body edit of an exported function was reported as held in a value."""
    files = {
        "package.json": '{"scripts":{"test":"jest"}}',
        "src/math.js": CJS + export,
        "src/math.test.js": "const m = require('./math');\ntest('x', () => m.add(1, 2));\n",
        "src/far.test.js": "test('far', () => require(process.env.LIB));\n",
    }
    res = _affected(tmp_path, files, "src/math.js", "a + b", "a - b")
    assert ("src/far.test.js" in res["affected_tests"]) is flagged, res
    assert "src/math.test.js" in res["affected_tests"] and not res["truncated"]


GO_T = """package {pkg}

type T struct{{ n int }}

func (t *T) {run}() int {{
	return 1
}}

func (t *T) Show() int {{
	return t.{run}()
}}
"""
GO_APP = """package x
{imp}
type runner interface {{
	{run}() int
}}

type O struct{{}}

func (o *O) {run}() int {{
	return 2
}}

func use(r runner) int {{
	return r.{run}()
}}

func Start() int {{
	return use(&{t}{{}})
}}
"""
GO_TEST = 'package {pkg}\n\nimport "testing"\n\nfunc Test{n}(t *testing.T) {{\n\t{call}\n}}\n'
HPP = '#include "r.h"\nstruct T : Runner {\n  int run() override;\n  int show();\n};\n'
DISPATCH = {
    "go-package": (
        {
            "go.mod": "module x\n\ngo 1.21\n",
            "m.go": GO_T.format(pkg="x", run="run"),
            "app.go": GO_APP.format(imp="", run="run", t="T"),
            "m_test.go": GO_TEST.format(pkg="x", n="Show", call="(&T{}).Show()"),
            "app_test.go": GO_TEST.format(pkg="x", n="Start", call="Start()"),
        },
        "m.go",
        "app_test.go",
    ),
    "go-import": (
        {
            "go.mod": "module x\n\ngo 1.21\n",
            "m/m.go": GO_T.format(pkg="m", run="Run"),
            "app.go": GO_APP.format(imp='\nimport "x/m"\n', run="Run", t="m.T"),
            "m/m_test.go": GO_TEST.format(pkg="m", n="Show", call="(&T{}).Show()"),
            "app_test.go": GO_TEST.format(pkg="x", n="Start", call="Start()"),
        },
        "m/m.go",
        "app_test.go",
    ),
    "cpp": (
        {
            "include/r.h": "struct Runner {\n  virtual int run() = 0;\n};\nint start();\n",
            "include/t.h": HPP,
            "src/t.cpp": '#include "t.h"\nint T::run() {\n  return 1;\n}\n'
            "int T::show() {\n  return run();\n}\n",
            "src/app.cpp": '#include "t.h"\nstruct O : Runner {\n  int run() override {\n'
            "    return 2;\n  }\n};\nstatic int use(Runner& r) {\n  return r.run();\n}\n"
            "int start() {\n  T t;\n  return use(t);\n}\n",
            "tests/t_test.cpp": '#include "t.h"\nTEST(T, S) {\n  T t;\n  t.show();\n}\n',
            "tests/app_test.cpp": '#include "r.h"\nTEST(App, S) {\n  start();\n}\n',
        },
        "src/t.cpp",
        "tests/app_test.cpp",
    ),
}


@pytest.mark.parametrize("case", DISPATCH)
def test_a_call_through_an_interface_reaches_every_implementation(tmp_path, case) -> None:
    """It was linked to the one in the caller's own file alone, so the others' tests were missed."""
    files, edited, needed = DISPATCH[case]
    res = _affected(tmp_path, files, edited, "return 1", "return 3")
    assert needed in res["affected_tests"], res


def test_a_virtual_call_is_no_certain_call_of_one_override(tmp_path) -> None:
    files = {
        "env.h": "class Env {\n public:\n  virtual void Go() = 0;\n};\n"
        "class Wrapper : public Env {\n public:\n  void Go() override { target_->Go(); }\n"
        "  Env* target_;\n};\n",
        "posix.cc": '#include "env.h"\nclass Posix : public Env {\n public:\n'
        "  void Go() override { int x = 1; }\n};\n",
        "use.cc": '#include "env.h"\nvoid Use(Env* env) { env->Go(); }\n',
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    got = {
        e["dst"].partition(":")[2]: e["confidence"]
        for e in build(tmp_path, jobs=1).edges
        if e["type"] == "CALLS" and e["src"] == "sym:use.cc::Use"
    }
    assert set(got) == {"env.h::Wrapper.Go", "posix.cc::Posix.Go"}
    assert max(got.values()) < 1.0


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        (HPP, "cpp"),
        ("struct A final : B, C\n{\n};\n", "cpp"),
        ("struct A {\n  virtual int f() = 0;\n};\n", "cpp"),
        ("struct Guard {\n  Guard();\n  ~Guard();\n};\n", "cpp"),
        ("struct a {\n  unsigned x : 3;\n};\n", "c"),
        ("#define INV(x) \\\n  (~mask(x) & \\\n  ~(x))\n", "c"),
        ("/* virtual memory (vm) */\nint f(struct a *x);\n", "c"),
        ("int c = d ? e : f;\nstruct a x = { 1 };\n", "c"),
    ],
)
def test_a_header_with_struct_bases_is_cpp(text, lang) -> None:
    assert sniff_header_lang(text.encode()) == lang


def test_telling_a_cpp_header_is_linear() -> None:
    assert_linear(lambda n: sniff_header_lang(b"virtual a\nstruct b:\n" * n), 20_000)


LUA = {
    "m.lua": "local T = {}\nfunction T:run()\n  return 1\nend\n"
    "function T:show()\n  return self:run()\nend\nreturn T\n",
    "app.lua": "local O = {}\nfunction O:run()\n  return 2\nend\n"
    "local function use(r)\n  return r:run()\nend\nreturn { use = use }\n",
}


def test_lua_method_calls_are_linked(tmp_path) -> None:
    """`self:run()` was looked up as `self:run`, a name no function has."""
    for name, text in LUA.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    got = {
        (e["src"].partition("::")[2], e["dst"].partition(":")[2], e["confidence"])
        for e in build(tmp_path, jobs=1).edges
        if e["type"] == "CALLS"
    }
    assert ("T:show", "m.lua::T:run", 1.0) in got
    guesses = {dst for src, dst, conf in got if src == "use" and conf < 1.0}
    assert guesses == {"m.lua::T:run", "app.lua::O:run"}


def test_a_lua_change_is_never_a_silent_miss(tmp_path) -> None:
    spec = "local T = require('m')\ndescribe('m', function()\n  it('s', function() T:show() end)\nend)\n"
    res = _affected(tmp_path, {**LUA, "spec/m_spec.lua": spec}, "m.lua", "return 1", "return 3")
    assert "spec/m_spec.lua" in res["affected_tests"] or "Lua" in res["incomplete_reason"], res
