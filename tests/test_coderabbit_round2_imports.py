"""Regression tests for CodeRabbit round 2 review fixes in repo2graph.imports."""

from __future__ import annotations

from repo2graph.graph import build


def test_python_package_preferred_over_same_named_module(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("def run():\n    return 1\n", encoding="utf8")
    (tmp_path / "pkg.py").write_text("def run():\n    return 2\n", encoding="utf8")
    (tmp_path / "app.py").write_text(
        "from pkg import run\n\ndef use():\n    return run()\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    imports = [e["dst"] for e in g.edges if e["src"] == "file:app.py" and e["type"] == "IMPORTS"]
    calls = [e["dst"] for e in g.edges if e["src"] == "sym:app.py::use" and e["type"] == "CALLS"]
    assert "file:pkg/__init__.py" in imports
    assert "file:pkg.py" not in imports
    assert calls == ["sym:pkg/__init__.py::run"]


def test_python_module_fallback_when_no_package(tmp_path):
    (tmp_path / "pkg.py").write_text("def run():\n    return 2\n", encoding="utf8")
    (tmp_path / "app.py").write_text(
        "from pkg import run\n\ndef use():\n    return run()\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    imports = [e["dst"] for e in g.edges if e["src"] == "file:app.py" and e["type"] == "IMPORTS"]
    calls = [e["dst"] for e in g.edges if e["src"] == "sym:app.py::use" and e["type"] == "CALLS"]
    assert "file:pkg.py" in imports
    assert calls == ["sym:pkg.py::run"]


def test_cyclic_star_export_misses_not_cached_across_order(tmp_path):
    (tmp_path / "a.ts").write_text(
        "export * from './b';\nexport * from './c';\n",
        encoding="utf8",
    )
    (tmp_path / "b.ts").write_text("export * from './a';\n", encoding="utf8")
    (tmp_path / "c.ts").write_text("export function run() {\n    return 1;\n}\n", encoding="utf8")
    (tmp_path / "app_ab.ts").write_text(
        "import { run as runA } from './a';\n"
        "import { run as runB } from './b';\n"
        "export function main() {\n"
        "    runA();\n"
        "    runB();\n"
        "}\n",
        encoding="utf8",
    )
    (tmp_path / "app_ba.ts").write_text(
        "import { run as runB } from './b';\n"
        "import { run as runA } from './a';\n"
        "export function main() {\n"
        "    runB();\n"
        "    runA();\n"
        "}\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    calls_ab = [
        e["dst"] for e in g.edges if e["src"] == "sym:app_ab.ts::main" and e["type"] == "CALLS"
    ]
    calls_ba = [
        e["dst"] for e in g.edges if e["src"] == "sym:app_ba.ts::main" and e["type"] == "CALLS"
    ]
    assert calls_ab == ["sym:c.ts::run"]
    assert calls_ba == ["sym:c.ts::run"]


def test_python_package_member_not_shadowed_by_builtin_name(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf8")
    (tmp_path / "pkg" / "list.py").write_text("def run():\n    return 1\n", encoding="utf8")
    (tmp_path / "app_from.py").write_text(
        "from pkg import list\n\ndef use():\n    return list.run()\n",
        encoding="utf8",
    )
    (tmp_path / "app_mod.py").write_text(
        "import pkg\n\ndef use():\n    return pkg.list.run()\n",
        encoding="utf8",
    )
    (tmp_path / "app_builtin.py").write_text(
        "def use():\n    return list((1, 2))\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    calls_from = [
        e["dst"] for e in g.edges if e["src"] == "sym:app_from.py::use" and e["type"] == "CALLS"
    ]
    calls_mod = [
        e["dst"] for e in g.edges if e["src"] == "sym:app_mod.py::use" and e["type"] == "CALLS"
    ]
    calls_builtin = [
        e["dst"] for e in g.edges if e["src"] == "sym:app_builtin.py::use" and e["type"] == "CALLS"
    ]
    assert calls_from == ["sym:pkg/list.py::run"]
    assert calls_mod == ["sym:pkg/list.py::run"]
    assert "sym:pkg/list.py::run" not in calls_builtin


def test_explicit_js_esm_specifier_prefers_exact_js_from_js_source(tmp_path):
    (tmp_path / "impl.js").write_text(
        "export function run() {\n    return 1;\n}\n", encoding="utf8"
    )
    (tmp_path / "impl.ts").write_text(
        "export function run() {\n    return 2;\n}\n", encoding="utf8"
    )
    (tmp_path / "app.js").write_text(
        "import { run } from './impl.js';\nexport function main() {\n    return run();\n}\n",
        encoding="utf8",
    )
    (tmp_path / "app.ts").write_text(
        "import { run } from './impl.js';\nexport function main() {\n    return run();\n}\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    js_imports = [e["dst"] for e in g.edges if e["src"] == "file:app.js" and e["type"] == "IMPORTS"]
    js_calls = [
        e["dst"] for e in g.edges if e["src"] == "sym:app.js::main" and e["type"] == "CALLS"
    ]
    ts_imports = [e["dst"] for e in g.edges if e["src"] == "file:app.ts" and e["type"] == "IMPORTS"]
    ts_calls = [
        e["dst"] for e in g.edges if e["src"] == "sym:app.ts::main" and e["type"] == "CALLS"
    ]

    assert "file:impl.js" in js_imports
    assert "file:impl.ts" not in js_imports
    assert js_calls == ["sym:impl.js::run"]

    assert "file:impl.ts" in ts_imports
    assert ts_calls == ["sym:impl.ts::run"]


def test_instance_attribute_shadow_checked_before_ordinary_method(tmp_path):
    (tmp_path / "mod.py").write_text(
        "def alternate():\n"
        "    return 2\n\n"
        "class C:\n"
        "    def __init__(self):\n"
        "        self.run = alternate\n\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "class D:\n"
        "    def __init__(self, fn):\n"
        "        self.run = fn\n\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "def call_inst():\n"
        "    return C().run()\n\n"
        "def call_cls():\n"
        "    return C.run(C())\n\n"
        "def call_unknown(fn):\n"
        "    return D(fn).run()\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    inst_calls = [
        e["dst"] for e in g.edges if e["src"] == "sym:mod.py::call_inst" and e["type"] == "CALLS"
    ]
    cls_calls = [
        e["dst"] for e in g.edges if e["src"] == "sym:mod.py::call_cls" and e["type"] == "CALLS"
    ]
    unknown_calls = [
        e["dst"] for e in g.edges if e["src"] == "sym:mod.py::call_unknown" and e["type"] == "CALLS"
    ]
    assert "sym:mod.py::alternate" in inst_calls
    assert "sym:mod.py::C.run" not in inst_calls
    assert "sym:mod.py::C.run" in cls_calls
    assert "sym:mod.py::alternate" not in cls_calls
    # D(fn).run() is left unsettled by the resolver (falls back to name-based tiers)
    assert {"sym:mod.py::C.run", "sym:mod.py::D.run"} <= set(unknown_calls)


def test_protocol_resolution_includes_inherited_implementations(tmp_path):
    (tmp_path / "mod.py").write_text(
        "from typing import Protocol\n\n"
        "class Sink(Protocol):\n"
        "    def open(self):\n"
        "        ...\n"
        "    def emit(self):\n"
        "        ...\n\n"
        "class Opens:\n"
        "    def open(self):\n"
        "        pass\n\n"
        "class Emits:\n"
        "    def emit(self):\n"
        "        pass\n\n"
        "class Partial(Opens):\n"
        "    def close(self):\n"
        "        pass\n\n"
        "class File(Opens, Emits):\n"
        "    def close(self):\n"
        "        pass\n\n"
        "def send(sink: Sink):\n"
        "    sink.emit()\n",
        encoding="utf8",
    )

    g = build(tmp_path, jobs=1)
    send_calls = {
        e["dst"] for e in g.edges if e["src"] == "sym:mod.py::send" and e["type"] == "CALLS"
    }
    assert send_calls == {"sym:mod.py::Sink.emit", "sym:mod.py::Emits.emit"}
