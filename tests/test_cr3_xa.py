"""Review round 3 extraction fixes: JS/TS, PHP, Ruby, Python."""

from pathlib import Path

from repo2graph.graph import build


def _build(root: Path, files: dict[str, str]):
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    g = build(root, jobs=1)
    symbols = {(a["kind"], n[4:]) for n, a in g.nodes.items() if a.get("type") == "symbol"}
    calls = {
        (e["src"][4:], e["dst"][4:])
        for e in g.edges
        if e["type"] == "CALLS" and e["confidence"] == 1.0
    }
    return symbols, calls


def test_wrapped_function_const_is_called_in_its_file(tmp_path):
    _, calls = _build(
        tmp_path,
        {
            "a.js": "const a = debounce(() => 1, 5);\nfunction t() { a() }\n",
            "b.tsx": "export const Btn = forwardRef((p, r) => <b/>);\n"
            "export function App() { return <Btn/> }\n",
        },
    )
    assert calls == {("a.js::t", "a.js::a"), ("b.tsx::App", "b.tsx::Btn")}


def test_anonymous_default_export_is_a_symbol(tmp_path):
    _, calls = _build(
        tmp_path,
        {
            "a.js": "export default function () {}\n",
            "c.js": "export default () => 2;\n",
            "d.js": "export default memo(function Card() {});\n",
            "e.js": "export default class { m() {} }\n",
            "main.js": "import a from './a';\nimport c from './c';\nimport K from './d';\n"
            "import E from './e';\n"
            "function t() { a(); c(); K(); new E().m() }\n"
            "function u(z) { z.default() }\n",
        },
    )
    assert calls == {
        ("main.js::t", "a.js::default"),
        ("main.js::t", "c.js::default"),
        ("main.js::t", "d.js::Card"),
        ("main.js::t", "e.js::default"),
        ("main.js::t", "e.js::default.m"),
    }


def test_ts_ambient_declarations(tmp_path):
    symbols, calls = _build(
        tmp_path,
        {
            "a.d.ts": "export declare function amb(): void;\n"
            "export declare class Amb { m(): void; m(a: string): void }\n"
            "declare module 'foo' { export function bar(): void }\n"
            "declare function glob(): void;\n",
            "b.ts": "import {amb, Amb} from './a';\nfunction t(x: Amb) { amb(); x.m(); glob() }\n",
            "c.ts": "export function f(a: string): void;\nexport function f(a: any) {}\n"
            "function g() { f(1) }\ninterface I { h(): void }\n",
        },
    )
    assert {
        ("signature", "a.d.ts::amb"),
        ("signature", "a.d.ts::Amb.m"),
        ("signature", "a.d.ts::bar"),
        ("function", "c.ts::f"),
    } <= symbols
    assert not {s for _, s in symbols if "@L" in s}
    # An interface member is a signature that calls never target (R3X-13).
    assert ("method_signature", "c.ts::I.h") in symbols
    # `glob` is reachable by name only, so it gets no edge.
    assert calls == {
        ("b.ts::t", "a.d.ts::amb"),
        ("b.ts::t", "a.d.ts::Amb.m"),
        ("c.ts::g", "c.ts::f"),
    }


def test_php_nullsafe_call(tmp_path):
    _, calls = _build(
        tmp_path,
        {"a.php": "<?php class A { function help() {} }\nfunction t(?A $a) { $a?->help(); }\n"},
    )
    assert calls == {("a.php::t", "a.php::A.help")}


def test_ruby_bare_call_of_a_same_class_method(tmp_path):
    _, calls = _build(
        tmp_path,
        {
            "a.rb": "class A\n  def helper\n  end\n"
            "  def go\n    helper\n  end\n"
            "  def cond(x)\n    helper if x\n  end\n"
            "  def param(helper)\n    helper\n  end\n"
            "  def local\n    helper = 1\n    helper\n  end\n"
            "  def block\n    [1].each { |helper| helper }\n  end\n"
            "  def self.cls\n    helper\n  end\n"
            "end\nclass B\n  def go\n    helper\n  end\nend\n"
        },
    )
    assert calls == {("a.rb::A.go", "a.rb::A.helper"), ("a.rb::A.cond", "a.rb::A.helper")}


def test_ruby_definitions_without_def(tmp_path):
    symbols, calls = _build(
        tmp_path,
        {
            "a.rb": "class A\n  attr_accessor :name\n  attr_writer :w\n"
            "  define_method(:dyn) { run }\n  def run\n  end\n"
            "  alias run2 run\n  alias_method :run3, :run\nend\n"
            "S = Struct.new(:a) do\n  def total\n  end\nend\n"
        },
    )
    assert {
        ("property", "a.rb::A.name"),
        ("property", "a.rb::A.w="),
        ("method", "a.rb::A.dyn"),
        ("class", "a.rb::S"),
        ("method", "a.rb::S.total"),
    } <= symbols
    assert calls == {(f"a.rb::A.{n}", "a.rb::A.run") for n in ("dyn", "run2", "run3")}


def test_python_overload_stubs_do_not_split_calls(tmp_path):
    symbols, calls = _build(
        tmp_path,
        {
            "a.py": "from typing import overload\n"
            "@overload\ndef parse(x: int) -> int: ...\n"
            "@overload\ndef parse(x: str) -> str: ...\n"
            "def parse(x): return x\n",
            "b.py": "from a import parse\ndef t():\n    parse(1)\n",
            "s.pyi": "from typing import overload\n"
            "@overload\ndef q(a: int): ...\n@overload\ndef q(a: str): ...\n",
        },
    )
    assert symbols == {
        ("function", "a.py::parse"),
        ("function", "b.py::t"),
        ("function", "s.pyi::q"),
    }
    assert calls == {("b.py::t", "a.py::parse")}


def test_lua_table_field_is_called_only_through_its_table(tmp_path):
    _, calls = _build(
        tmp_path,
        {
            "a.lua": "local t = { insert = function() end, format = function() end }\n"
            'function std() table.insert(x, 1); string.format("a") end\n'
            "function bare() insert() end\n"
            "function own() t.insert() end\n"
        },
    )
    assert calls == {("a.lua::own", "a.lua::t.insert")}
