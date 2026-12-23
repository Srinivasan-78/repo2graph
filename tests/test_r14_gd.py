"""Call links of the last review round: shadowed receivers and TypeScript type imports."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.graph import build


def _calls(tmp_path: Path, files: dict[str, str], caller: str) -> dict[str, float]:
    """CALLS targets of `caller` (`file::qualname`) -> confidence."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf8")
    g = build(str(tmp_path), jobs=1)
    return {
        e["dst"][4:]: e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == f"sym:{caller}"
    }


@pytest.mark.parametrize(
    ("imports", "body"),
    [
        ("from os import path", "def go(path):\n    path.m()\n"),
        ("import re", "def go(items):\n    for re in items:\n        re.m()\n"),
    ],
)
def test_local_named_like_an_external_import_keeps_the_link(
    tmp_path: Path, imports: str, body: str
) -> None:
    files = {"k.py": "class K:\n    def m(self):\n        pass\n", "a.py": f"{imports}\n\n{body}"}
    assert "k.py::K.m" in _calls(tmp_path, files, "a.py::go")


@pytest.mark.parametrize("name", ["path", "console"])
def test_js_parameter_named_like_a_module_or_global_keeps_the_link(
    tmp_path: Path, name: str
) -> None:
    files = {
        "k.mjs": "export class K {\n  join() {}\n}\n",
        "a.mjs": f"import path from 'node:path';\nexport function go({name}) {{ {name}.join(); }}\n",
    }
    assert "k.mjs::K.join" in _calls(tmp_path, files, "a.mjs::go")


_RES = "export class Response {\n  json(): void {}\n}\nexport default class Other {}\n"


@pytest.mark.parametrize(
    "imports",
    [
        "import { type Response } from './res';",
        "import type Response from './res';",
        "import { type Response as R } from './res';",
        "import { Response } from './barrel';",
    ],
)
def test_type_specifier_import_binds_its_name(tmp_path: Path, imports: str) -> None:
    typ = "R" if " as R" in imports else "Response"
    res, cls = _RES, "Response"
    if imports.startswith("import type Response"):  # the default export has another name
        res, cls = "export default class Request {\n  json(): void {}\n}\n", "Request"
    files = {
        "res.ts": res,
        "barrel.ts": "export { type Response } from './res';\n",
        "a.ts": f"{imports}\nexport function go(res: {typ}) {{ res.json(); }}\n",
    }
    assert _calls(tmp_path, files, "a.ts::go") == {f"res.ts::{cls}.json": 1.0}


@pytest.mark.parametrize(
    "imports",
    ["import { type Response } from 'express';", "import type Response from 'express';"],
)
def test_type_import_of_a_package_is_not_a_repo_class(tmp_path: Path, imports: str) -> None:
    files = {
        "res.ts": _RES,
        "a.ts": f"{imports}\nexport function go(res: Response) {{ res.json(); }}\n",
    }
    assert _calls(tmp_path, files, "a.ts::go") == {}


_PHP_P = "<?php\ntrait T {\n    protected function f() {}\n}\nabstract class P {\n    use T;\n}\n"
_PHP_C = "<?php\nclass C extends P {\n    public function f() {}\n}\n"


@pytest.mark.parametrize(
    "body",
    ["$x = new C(); $x->f();", "(new C())->f();", "C::f();"],
)
def test_php_override_hides_the_inherited_method(tmp_path: Path, body: str) -> None:
    files = {"p.php": _PHP_P, "c.php": _PHP_C, "a.php": f"<?php\nfunction go() {{ {body} }}\n"}
    assert _calls(tmp_path, files, "a.php::go")["c.php::C.f"] == 1.0
    assert "p.php::T.f" not in _calls(tmp_path, files, "a.php::go")


@pytest.mark.parametrize(
    ("child", "certain"),
    [
        ("class C < P\n  def f; end\nend\n", True),
        ("class C < P\n  prepend M\n  def f; end\nend\n", False),
        ("class C < P\n  class << self\n    def f; end\n  end\nend\n", False),
    ],
)
def test_ruby_override_hides_the_inherited_method_only_when_sure(
    tmp_path: Path, child: str, certain: bool
) -> None:
    files = {
        "p.rb": "class P\n  def f; end\nend\n",
        "c.rb": "require_relative 'p'\n" + child,
        "a.rb": "require_relative 'c'\ndef go\n  C.new.f\nend\n",
    }
    calls = _calls(tmp_path, files, "a.rb::go")
    assert ("p.rb::P.f" not in calls) is certain
    assert "c.rb::C.f" in calls


@pytest.mark.parametrize(
    "module",
    [
        "module.exports = {\n  f: function () {},\n  h: () => {},\n};\n",
        "const api = {\n  f: function () {},\n  h: () => {},\n};\nmodule.exports = api;\n",
    ],
)
def test_destructured_require_reaches_an_object_property_function(
    tmp_path: Path, module: str
) -> None:
    files = {
        "m.js": module,
        "decoy/other.js": "function f() {}\nmodule.exports = { f };\n",
        "a.js": "const { f, h } = require('./m');\nfunction go() {\n  f();\n  h();\n}\n",
    }
    assert _calls(tmp_path, files, "a.js::go") == {"m.js::f": 1.0, "m.js::h": 1.0}


@pytest.mark.parametrize(
    "barrel",
    [
        "module.exports = require('./m');\n",
        "module.exports = { ...require('./m') };\n",
        "Object.assign(module.exports, require('./m'));\n",
        "module.exports = { f: require('./m').f };\n",
    ],
)
def test_commonjs_barrel_forwards_names(tmp_path: Path, barrel: str) -> None:
    files = {
        "lib/m.js": "function f() {}\nmodule.exports = { f };\n",
        "lib/index.js": barrel,
        "decoy/other.js": "function f() {}\nmodule.exports = { f };\n",
        "a.js": "const { f } = require('./lib');\nconst r = require('./lib');\n"
        "function destructured() {\n  f();\n}\nfunction member() {\n  r.f();\n}\n",
    }
    assert _calls(tmp_path, files, "a.js::destructured") == {"lib/m.js::f": 1.0}
    assert _calls(tmp_path, files, "a.js::member") == {"lib/m.js::f": 1.0}


_RB_DECOY = "module Other\n  class K\n    def self.s; end\n  end\nend\n"


@pytest.mark.parametrize(
    ("lib", "target"),
    [
        ("class B\n  def self.s; end\nend\nclass K < B\nend\n", "lib/x.rb::B.s"),
        ("module T\n  def s; end\nend\nclass K\n  extend T\nend\n", "lib/x.rb::T.s"),
    ],
)
def test_ruby_constant_is_not_a_nested_namesake(tmp_path: Path, lib: str, target: str) -> None:
    files = {
        "lib/x.rb": lib,
        "decoy/other.rb": _RB_DECOY,
        "a.rb": "require_relative 'lib/x'\ndef go\n  K.s\nend\n",
    }
    assert _calls(tmp_path, files, "a.rb::go") == {target: 1.0}


def test_ruby_method_only_a_namesake_has_is_a_guess(tmp_path: Path) -> None:
    files = {
        "lib/x.rb": "class Inner\n  def self.s; end\nend\nclass K\nend\n",
        "decoy/other.rb": _RB_DECOY,
        "a.rb": "require_relative 'lib/x'\ndef go\n  K.s\nend\n",
    }
    calls = _calls(tmp_path, files, "a.rb::go")
    assert set(calls) == {"lib/x.rb::Inner.s", "decoy/other.rb::Other.K.s"}
    assert max(calls.values()) < 1.0


def test_ruby_constant_inside_a_module_is_the_nested_one(tmp_path: Path) -> None:
    files = {
        "lib/x.rb": "class K\n  def self.s; end\nend\n",
        "a.rb": "module A\n  class B\n    def self.s; end\n  end\n  class K < B\n  end\n"
        "  def self.go\n    K.s\n  end\nend\n",
    }
    assert _calls(tmp_path, files, "a.rb::A.go") == {"a.rb::A.B.s": 1.0}


@pytest.mark.parametrize(
    "export",
    [
        "export default memo(B);",
        "export default React.memo(B);",
        "export default connect(mapState)(B);",
        "export default withA(withB(B));",
        "export default memo(B, areEqual);",
        "export default memo<Props>(B);",
        "export default B as FC;",
        "const W = memo(B);\nexport default W;",
        "export default Object.assign(B, { displayName: 'B' });",
    ],
)
def test_wrapped_default_export_still_reaches_the_component(tmp_path: Path, export: str) -> None:
    files = {
        "B.tsx": "import React, { memo } from 'react';\n"
        "import { connect, withA, withB } from 'hocs';\n"
        "function mapState() {}\nfunction areEqual() {}\n"
        f"const B = () => null;\n{export}\n",
        "x/other.tsx": "export function B() {}\n",
        "a.tsx": "import B from './B';\nexport function go() {\n  return <B />;\n}\n",
    }
    assert _calls(tmp_path, files, "a.tsx::go") == {"B.tsx::B": 1.0}


@pytest.mark.parametrize(
    ("lib", "imports"),
    [
        ("const api = { f };\nexport const { f: g } = api;\n", "import { g as f } from './m';"),
        ("const list = [f];\nexport const [g] = list;\n", "import { g as f } from './m';"),
        ("export const g = true ? f : null;\n", "import { g as f } from './m';"),
        (
            "function make() {\n  return { f };\n}\nexport const { f: g } = make();\n",
            "import { g as f } from './m';",
        ),
    ],
)
def test_value_made_of_repository_names_keeps_the_link(
    tmp_path: Path, lib: str, imports: str
) -> None:
    files = {
        "m.js": "function f() {}\n" + lib,
        "a.js": imports + "\nfunction go() {\n  f();\n}\n",
    }
    assert "m.js::f" in _calls(tmp_path, files, "a.js::go")


def test_package_call_given_a_repository_name_stays_outside(tmp_path: Path) -> None:
    files = {
        "api.js": "import axios from 'axios';\nconst BASE = '/v1';\n"
        "export const request = axios.create({ baseURL: BASE });\n",
        "x/other.js": "export function request() {}\n",
        "a.js": "import { request } from './api';\nfunction go() {\n  request();\n}\n",
    }
    assert _calls(tmp_path, files, "a.js::go") == {}


def test_arrow_parameter_in_a_wrapper_is_not_what_it_hands_out(tmp_path: Path) -> None:
    files = {
        "log.js": "export default function log() {}\n",
        "m.js": "import log from './log';\nimport { wrap } from 'hocs';\n"
        "export const handler = wrap({}, (log) => log());\n",
        "a.js": "import { handler } from './m';\nfunction go() {\n  handler();\n}\n",
    }
    assert "log.js::log" not in _calls(tmp_path, files, "a.js::go")


def test_chained_method_assignment_answers_to_every_name(tmp_path: Path) -> None:
    files = {
        "r.js": "var res = {};\nres.set =\nres.header = function header() {};\n"
        "res.type = res.contentType = function () {\n  this.set('a');\n};\n"
        "res.send = function () {\n  this.type('c');\n};\n",
    }
    assert _calls(tmp_path, files, "r.js::res.contentType") == {"r.js::res.header": 1.0}
    assert "r.js::res.contentType" in _calls(tmp_path, files, "r.js::res.send")
