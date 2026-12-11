"""Call resolution: certain beats ambiguous, unknown is not outside, JS exports."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.graph import build

FOO = "class Foo:\n    def run(self): pass\n\n\nclass Sub(Foo):\n    def run(self): pass\n\n\n"
FOO_RUN, SUB_RUN = "sym:m.py::Foo.run", "sym:m.py::Sub.run"


def make(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    return build(root, jobs=1)


def edges(g, src: str) -> dict[str, dict]:
    kinds = ("CALLS", "CALLS_EXTERNAL")
    found = [e for e in g.edges if e["type"] in kinds and e["src"] == f"sym:{src}"]
    assert len({e["dst"] for e in found}) == len(found)
    return {e["dst"]: e for e in found}


@pytest.mark.parametrize(
    "lines",
    [["x.run()", "y = Foo()", "y.run()"], ["y = Foo()", "y.run()", "x.run()"]],
)
def test_a_certain_call_beats_an_ambiguous_one_in_either_order(tmp_path, lines):
    body = "".join(f"    {line}\n" for line in lines)
    g = make(tmp_path, {"m.py": f"{FOO}def f(x: Foo):\n{body}"})
    got = edges(g, "m.py::f")
    assert (got[FOO_RUN]["confidence"], got[FOO_RUN]["count"]) == (1.0, 1)
    assert not got[FOO_RUN].get("ambiguous")
    assert (got[SUB_RUN]["confidence"], got[SUB_RUN]["ambiguous"]) == (0.5, True)


@pytest.mark.parametrize("lines", [["x.run()", "self.run()"], ["self.run()", "x.run()"]])
def test_a_tier_resolved_call_beats_an_ambiguous_one(tmp_path, lines):
    body = "".join(f"        {line}\n" for line in lines)
    src = FOO.replace("\n\n\nclass Sub", f"\n    def go(self, x: 'Foo'):\n{body}\n\nclass Sub")
    g = make(tmp_path, {"m.py": src})
    got = edges(g, "m.py::Foo.go")
    assert (got[FOO_RUN]["confidence"], got[FOO_RUN]["count"]) == (1.0, 1)
    assert got[SUB_RUN]["confidence"] == 0.5


def test_one_target_settled_two_ways_counts_every_call(tmp_path):
    files = {
        "m.py": "class Foo:\n    @staticmethod\n    def run(): pass\n\n\ndef go(): pass\n",
        "a.py": "import m\nfrom m import go\n\n\ndef f():\n    go()\n    m.go()\n    m.go()\n",
    }
    assert edges(make(tmp_path, files), "a.py::f")["sym:m.py::go"]["count"] == 3


WIDGET = "class Widget({}):\n    pass\n\n\ndef f():\n    w = Widget()\n    w.launch()\n"
LAUNCH = "class Base0:\n    def launch(self): pass\n"


@pytest.mark.parametrize(
    "imports, base",
    [
        ("from pkg.missing import Gone\n", "Gone"),
        ("from pkg import *\n", "Gone"),
        ("", "make_base()"),
        ("from six import with_metaclass\n", "with_metaclass(M, Base0)"),
    ],
)
def test_an_unresolved_base_leaves_the_call_to_the_tiers(tmp_path, imports, base):
    files = {"a.py": imports + WIDGET.format(base), "pkg/__init__.py": "", "pkg/b.py": LAUNCH}
    assert "external:launch" not in edges(make(tmp_path, files), "a.py::f")


def test_a_base_only_guessed_by_name_is_not_a_known_one(tmp_path):
    files = {
        "a.py": "from pkg.missing import Gone\n" + WIDGET.format("Gone"),
        "pkg/__init__.py": "",
        "pkg/b.py": LAUNCH,
        "x/z.py": "class Gone: pass\n",
    }
    assert "external:launch" not in edges(make(tmp_path, files), "a.py::f")


@pytest.mark.parametrize(
    "imports, base",
    [
        ("from threading import Thread\n", "Thread"),
        ("import concurrent.futures\n", "concurrent.futures.Executor"),
        ("", "Exception"),
        ("", "metaclass=abc.ABCMeta"),
        ("from typing import Generic\n", "Generic[T]"),
        ("from collections import namedtuple\n", "namedtuple('P', 'x')"),
        (
            "try:\n    from fast import Gone\nexcept ImportError:\n    from slow import Gone\n",
            "Gone",
        ),
        ("", "WindowsError"),
        ("", "PythonFinalizationError"),
    ],
)
def test_a_base_known_to_be_outside_keeps_the_call_outside(tmp_path, imports, base):
    files = {"a.py": imports + WIDGET.format(base), "pkg/__init__.py": "", "pkg/b.py": LAUNCH}
    got = edges(make(tmp_path, files), "a.py::f")
    assert got["external:launch"]["confidence"] == 1.0
    assert "sym:pkg/b.py::Base0.launch" not in got


HTTP = "export function get() {}\n"


@pytest.mark.parametrize(
    "statement",
    [
        "export * from './http'",
        "export { get } from './http'",
        "export const X = lazy(() => import('./http'))",
    ],
)
def test_an_export_binds_nothing_in_its_own_file(tmp_path, statement):
    files = {
        "src/http.ts": "export * from './impl/get'\n",
        "src/impl/get.ts": HTTP,
        "other/z.ts": HTTP,
        "src/a.ts": f"{statement}\nexport function f() {{ get() }}\n",
    }
    got = edges(make(tmp_path, files), "src/a.ts::f")
    assert {e["confidence"] for e in got.values()} == {0.5}


@pytest.mark.parametrize(
    "barrel, name, used",
    [
        ("export * from './http'", "{ get }", "get()"),
        ("export type * from './t'\nexport * from './http'", "{ get }", "get()"),
        ("export * as ns from './http'", "{ ns }", "ns.get()"),
        ("export { get as take } from './http'", "{ take }", "take()"),
        ("import { get } from './http'\nexport { get }", "{ get }", "get()"),
        ("export { get as default } from './http'", "anything", "anything()"),
        ("export * as default from './http'", "anything", "anything.get()"),
    ],
)
def test_a_reexport_resolves_for_its_importers(tmp_path, barrel, name, used):
    files = {
        "http.ts": HTTP,
        "t.ts": "export interface T {}\n",
        "barrel.ts": barrel + "\n",
        "deep/decoy.ts": HTTP,
        "deep/a.ts": f"import {name} from '../barrel'\nexport function f() {{ {used} }}\n",
    }
    got = edges(make(tmp_path, files), "deep/a.ts::f")
    assert {d: e["confidence"] for d, e in got.items()} == {"sym:http.ts::get": 1.0}


def test_a_lazy_import_is_not_a_star_for_importers(tmp_path):
    files = {
        "page.ts": HTTP,
        "lib.ts": "export const X = lazy(() => import('./page'))\n",
        "d/a.ts": "import * as lib from '../lib'\nexport function f() { lib.get() }\n",
    }
    got = edges(make(tmp_path, files), "d/a.ts::f")
    assert all(e["resolution_kind"] != "module_member" for e in got.values())


@pytest.mark.parametrize(
    "default",
    [
        "export default function main() {}",
        "export default async function main() {}",
        "function main() {}\nexport default main",
        "function main() {}\nexport default main;",
        "const main = () => {}\nexport default main",
        "function main() {}\nexport { main as default }",
        "function main() {}\nfunction b() {}\nexport { b, main as default };",
    ],
)
def test_a_default_import_reaches_the_default_export(tmp_path, default):
    files = {
        "lib/m.ts": f"export function helper() {{}}\n{default}\n",
        "lib/mid.ts": "export { default } from './m'\n",
        "lib/mid2.ts": "export { default as renamed } from './m'\n",
        "a.ts": "import helper from './lib/m'\nexport function f() { helper() }\n",
        "b.ts": "import helper from './lib/mid'\nexport function f() { helper() }\n",
        "c.ts": "import { renamed } from './lib/mid2'\nexport function f() { renamed() }\n",
        "d.ts": "import { default as helper } from './lib/m'\nexport function f() { helper() }\n",
    }
    g = make(tmp_path, files)
    for rel in ("a.ts", "b.ts", "c.ts", "d.ts"):
        got = edges(g, f"{rel}::f")
        assert {d: e["confidence"] for d, e in got.items()} == {"sym:lib/m.ts::main": 1.0}


@pytest.mark.parametrize("default", ["class Svc", "abstract class Svc extends Base"])
def test_a_default_class_types_its_instances(tmp_path, default):
    files = {
        "lib/m.ts": f"export default {default} {{ run() {{}} }}\n",
        "lib/z.ts": "export class Other { run() {} }\n",
        "a.ts": "import S from './lib/m'\nexport function f(s: S) { s.run() }\n",
    }
    got = edges(make(tmp_path, files), "a.ts::f")
    assert {d: e["confidence"] for d, e in got.items()} == {"sym:lib/m.ts::Svc.run": 1.0}


@pytest.mark.parametrize(
    "default",
    [
        "export default function () {}",
        "export default class extends Base {}",
        "export default () => {}",
        "export default { helper }",
        "export default wrap(helper)",
        "",
    ],
)
def test_an_unknown_default_is_not_a_named_export(tmp_path, default):
    files = {
        "lib/m.ts": f"export function helper() {{}}\n{default}\n",
        "a.ts": "import helper from './lib/m'\nexport function f() { helper() }\n",
    }
    got = edges(make(tmp_path, files), "a.ts::f")
    assert all(
        e["resolution_kind"] not in ("import_alias", "imported_symbol") for e in got.values()
    )
