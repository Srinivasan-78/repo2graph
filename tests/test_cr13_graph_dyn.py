"""Graph edges for dynamic languages: shadowed receivers, PHP aliased bases, Ruby `super`,
CommonJS exports, and bare calls of defs that are out of scope."""

import re
import textwrap
from pathlib import Path

import pytest

from repo2graph.graph import build


def edges(root: Path, files: dict[str, str]) -> dict[tuple[str, str, str], float]:
    """(type, caller, callee) -> confidence, ids without their `sym:`/`file:` prefix."""
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(textwrap.dedent(text), encoding="utf-8")
    return {
        (e["type"], e["src"].split(":", 1)[1], e["dst"].split(":", 1)[1]): e.get("confidence", 1.0)
        for e in build(root, jobs=1).edges
        if e["type"] in ("CALLS", "CALLS_EXTERNAL", "INHERITS")
    }


PKG = {"pkg/__init__.py": "", "pkg/config.py": "def load_all():\n    pass\n"}
LOGGER = {"src/logger.js": "export function flush() {}\n"}


@pytest.mark.parametrize(
    "body",
    [
        "def run(config):\n    config.load_all()\n",
        "def run():\n    config = get()\n    config.load_all()\n",
        "def run(xs):\n    for config in xs:\n        config.load_all()\n",
        "def run(xs):\n    return [config.load_all() for config in xs]\n",
    ],
)
def test_a_python_local_named_like_a_module_is_a_guess(tmp_path, body):
    got = edges(tmp_path, {**PKG, "main.py": "from pkg import config\n\n" + body})
    assert got["CALLS", "main.py::run", "pkg/config.py::load_all"] == 0.5


@pytest.mark.parametrize(
    "body",
    [
        "def run():\n    config.load_all()\n",
        "def run():\n    from pkg import config\n    config.load_all()\n",
    ],
)
def test_an_imported_module_receiver_stays_certain(tmp_path, body):
    got = edges(tmp_path, {**PKG, "main.py": "from pkg import config\n\n" + body})
    assert got["CALLS", "main.py::run", "pkg/config.py::load_all"] == 1.0


@pytest.mark.parametrize(
    "body",
    [
        "export function run(api) { api.flush(); }",
        "export function run() { const api = get(); api.flush(); }",
        "export function run(xs) { xs.map(api => api.flush()); }",
        "export function run({api}) { api.flush(); }",
    ],
)
def test_a_js_local_named_like_a_namespace_import_is_a_guess(tmp_path, body):
    main = "import * as api from './logger';\n" + body + "\n"
    got = edges(tmp_path, {**LOGGER, "src/u.js": main})
    assert got["CALLS", "src/u.js::run", "src/logger.js::flush"] == 0.5


@pytest.mark.parametrize(
    "body",
    [
        "export function run() { api.flush(); }",
        "export function run() { const api = require('./logger'); api.flush(); }",
        "export async function run() { const api = await import('./logger'); api.flush(); }",
    ],
)
def test_a_js_import_receiver_stays_certain(tmp_path, body):
    main = "import * as api from './logger';\n" + body + "\n"
    got = edges(tmp_path, {**LOGGER, "src/u.js": main})
    assert got["CALLS", "src/u.js::run", "src/logger.js::flush"] == 1.0


def test_an_exported_body_names_no_import(tmp_path):
    got = edges(
        tmp_path, {**LOGGER, "src/u.js": "export function run(logger) { logger.flush(); }\n"}
    )
    assert got.get(("CALLS", "src/u.js::run", "src/logger.js::flush"), 0) < 1.0


def test_a_parameter_named_like_an_imported_class_is_a_guess(tmp_path):
    got = edges(
        tmp_path,
        {
            "m.py": "class A:\n    @staticmethod\n    def s():\n        pass\n",
            "u.py": "from m import A\n\ndef run(A):\n    A.s()\n\ndef ok():\n    A.s()\n",
        },
    )
    assert got["CALLS", "u.py::run", "m.py::A.s"] == 0.5
    assert got["CALLS", "u.py::ok", "m.py::A.s"] == 1.0


@pytest.mark.parametrize("clause", ["extends", "implements"])
def test_php_aliased_base(tmp_path, clause):
    kind = "class" if clause == "extends" else "interface"
    got = edges(
        tmp_path,
        {
            "src/Lib/Client.php": f"<?php\nnamespace App\\Lib;\n{kind} Client {{}}\n",
            "src/Web/U.php": "<?php\nnamespace App\\Web;\nuse App\\Lib\\Client as Base;\n"
            f"class U {clause} Base {{}}\n",
        },
    )
    assert got["INHERITS", "src/Web/U.php::U", "src/Lib/Client.php::Client"] == 1.0


def test_php_parent_call_through_an_alias(tmp_path):
    got = edges(
        tmp_path,
        {
            "Lib/Client.php": "<?php\nnamespace App\\Lib;\n"
            "class Client { public function ping() {} }\n",
            "Web/U.php": "<?php\nnamespace App\\Web;\nuse App\\Lib\\Client as BaseClient;\n"
            "class U extends BaseClient { function run() { parent::ping(); } }\n",
        },
    )
    assert got["CALLS", "Web/U.php::U.run", "Lib/Client.php::Client.ping"] == 1.0


def test_php_alias_of_an_outside_class_is_no_repo_class(tmp_path):
    got = edges(
        tmp_path,
        {
            "Lib/Base.php": "<?php\nnamespace App\\Lib;\nclass Base {}\n",
            "Web/U.php": "<?php\nnamespace App\\Web;\nuse Vendor\\Pkg\\Model as Base;\n"
            "class U extends Base {}\n",
        },
    )
    assert not [k for k in got if k[0] == "INHERITS"]


@pytest.mark.parametrize("call", ["super", "super()", "super(x)", "super x"])
def test_ruby_super_calls_the_base_method(tmp_path, call):
    got = edges(
        tmp_path,
        {
            "a.rb": "class Base\n  def total(x = nil)\n  end\nend\n",
            "b.rb": "require_relative 'a'\nclass Special < Base\n"
            f"  def total(x = nil)\n    {call}\n  end\nend\n",
        },
    )
    assert got["CALLS", "b.rb::Special.total", "a.rb::Base.total"] == 1.0
    assert not [k for k in got if k[0] == "CALLS_EXTERNAL" and k[2] == "super"]


def test_ruby_super_reaches_a_mixin(tmp_path):
    got = edges(
        tmp_path,
        {
            "a.rb": "module M\n  def go\n  end\nend\nclass U\n  include M\n  def go\n    super\n  end\nend\n"
        },
    )
    assert got["CALLS", "a.rb::U.go", "a.rb::M.go"] == 1.0


@pytest.mark.parametrize(
    "mod, main, target",
    [
        ("function f() {}\nmodule.exports = f;", "const f = require('./mod');", "f()"),
        ("function f() {}\nmodule.exports = f;", "const g = require('./mod');", "g()"),
        ("module.exports = function () {};", "const g = require('./mod');", "g()"),
        ("module.exports = () => {};", "const g = require('./mod');", "g()"),
        ("module.exports = function f() {};", "const g = require('./mod');", "g()"),
        ("exports.f = function () {};", "const { f } = require('./mod');", "f()"),
        ("exports.f = () => {};", "const m = require('./mod');", "m.f()"),
        ("module.exports.f = function f() {};", "const m = require('./mod');", "m.f()"),
        ("function f() {}\nexports.g = f;", "const { g } = require('./mod');", "g()"),
        ("function f() {}\nmodule.exports = { g: f };", "const { g } = require('./mod');", "g()"),
        ("function f() {}\nmodule.exports = { f };", "", "require('./mod').f()"),
        (
            "const api = module.exports = {};\napi.f = function () {};",
            "const m = require('./mod');",
            "m.f()",
        ),
        ("function f() {}\nmodule.exports = f;", "import g from './mod';", "g()"),
    ],
)
def test_commonjs_exports(tmp_path, mod, main, target):
    got = edges(
        tmp_path,
        {
            "mod.js": mod + "\n",
            "main.js": f"{main}\nfunction run() {{\n  {target};\n}}\n",
            "other.js": "function f() {}\nfunction g() {}\n",
        },
    )
    found = {k[2]: c for k, c in got.items() if k[:2] == ("CALLS", "main.js::run")}
    assert list(found.values()) == [1.0] and next(iter(found)).startswith("mod.js::"), found


def test_commonjs_exported_class(tmp_path):
    got = edges(
        tmp_path,
        {
            "mod.js": "class A { m() {} static s() {} }\nmodule.exports = A;\n",
            "main.js": "const B = require('./mod');\nfunction run() { new B().m(); B.s(); }\n"
            "class C extends B { go() { this.m(); } }\n",
        },
    )
    assert got["CALLS", "main.js::run", "mod.js::A.m"] == 1.0
    assert got["CALLS", "main.js::run", "mod.js::A.s"] == 1.0
    assert got["CALLS", "main.js::C.go", "mod.js::A.m"] == 1.0
    assert got["INHERITS", "main.js::C", "mod.js::A"] == 1.0


@pytest.mark.parametrize(
    "name, text",
    [
        ("a.py", "def a():\n    def f():\n        pass\n    f()\n\ndef run():\n    f()\n"),
        ("a.js", "function a() { function f() {} f(); }\nfunction run() { f(); }\n"),
        ("a.ts", "function a() { const f = () => {}; f(); }\nfunction run() { f(); }\n"),
    ],
)
def test_a_nested_function_is_visible_only_inside(tmp_path, name, text):
    got = edges(tmp_path, {name: text})
    assert got["CALLS", f"{name}::a", f"{name}::a.f"] == 1.0
    assert ("CALLS", f"{name}::run", f"{name}::a.f") not in got


def test_a_nested_sibling_stays_visible(tmp_path):
    text = "def run():\n    def f():\n        pass\n    def g():\n        f()\n    g()\n"
    got = edges(tmp_path, {"a.py": text})
    assert got["CALLS", "a.py::run.g", "a.py::run.f"] == 1.0


def test_a_function_local_import_beats_the_module_def(tmp_path):
    got = edges(
        tmp_path,
        {
            "b.py": "def pack():\n    pass\n",
            "a.py": """\
            def dumps():
                pass

            def pack():
                pass

            def run():
                from json import dumps
                dumps()

            def own():
                from b import pack
                pack()

            def plain():
                dumps()
            """,
        },
    )
    assert ("CALLS", "a.py::run", "a.py::dumps") not in got
    assert got["CALLS", "a.py::own", "b.py::pack"] == 1.0
    assert ("CALLS", "a.py::own", "a.py::pack") not in got
    assert got["CALLS", "a.py::plain", "a.py::dumps"] == 1.0


def test_ruby_super_keeps_another_call_of_the_same_name(tmp_path):
    got = edges(
        tmp_path,
        {
            "a.rb": "class Base\n  def call(env)\n  end\nend\n"
            "class Log < Base\n  def call(env)\n    env ? @app.call(env) : super\n  end\nend\n"
            "class App\n  def call(env)\n  end\nend\n"
        },
    )
    assert got["CALLS", "a.rb::Log.call", "a.rb::Base.call"] == 1.0
    assert ("CALLS", "a.rb::Log.call", "a.rb::App.call") in got


def test_a_member_assigned_on_a_parameter_stays_certain(tmp_path):
    text = (
        "make((inst) => {\n  inst.check = (x) => x;\n"
        "  inst.parse = (x) => {\n    return inst.check(x);\n  };\n});\n"
    )
    got = edges(tmp_path, {"a.js": text})
    assert got["CALLS", "a.js::inst.parse", "a.js::inst.check"] == 1.0


# ---- an imported name whose definition is no symbol ----

PY_USE = "from .mod import f\n\ndef run():\n    f()\n"
JS_USE = "import {f} from '../lib/mod';\nexport function run() { f(); }\n"


def _calls(got: dict[tuple[str, str, str], float]) -> dict[str, float]:
    return {k[2]: c for k, c in got.items() if k[0] == "CALLS" and k[1].endswith("::run")}


@pytest.mark.parametrize(
    "mod",
    [
        "f = partial(g, 1)",
        "f = inst.run",
        "f = lambda: 1",
        "f = lru_cache(None)(g)",
        "f, g = make()",
        "from json import dumps as f",
        "from .v import *",
    ],
)
def test_a_python_imported_value_is_no_namesake(tmp_path, mod):
    files = {
        "z.py": "def f():\n    pass\n",
        "pkg/__init__.py": "",
        "pkg/v.py": "f = make()\n",
        "pkg/mod.py": mod + "\n",
        "pkg/main.py": PY_USE,
    }
    assert _calls(edges(tmp_path, files)) == {}


@pytest.mark.parametrize(
    "mod",
    [
        "export const f = wrap(impl);",
        "export const { f } = makeApi();",
        "export const {\n  a,\n  f,\n} = makeApi();",
        "export { f } from 'pkg';",
        "import { f } from 'pkg';\nexport { f };",
        "export * from './v';",
        "exports.f = wrap(impl);",
    ],
)
def test_a_js_imported_value_is_no_namesake(tmp_path, mod):
    files = {
        "zzz/other.js": "export function f() {}\n",
        "lib/v.js": "export const f = wrap(x);\n",
        "lib/mod.js": mod + "\n",
        "app/main.js": JS_USE,
    }
    assert _calls(edges(tmp_path, files)) == {}


def test_a_js_default_value_is_no_namesake(tmp_path):
    files = {
        "zzz/other.js": "export function make() {}\n",
        "lib/mod.js": "export default makeApi();\n",
        "app/main.js": "import make from '../lib/mod';\nexport function run() { make(); }\n",
    }
    assert _calls(edges(tmp_path, files)) == {}


@pytest.mark.parametrize(
    "mod",
    [
        "def __getattr__(name):\n    return load(name)",
        "f = _fast.f",
        "if FAST:\n    f = make()",
        "install(__name__)",
    ],
)
def test_a_python_import_of_an_unclear_name_is_a_guess(tmp_path, mod):
    files = {
        "z.py": "def f():\n    pass\n",
        "pkg/__init__.py": "",
        "pkg/mod.py": mod + "\n",
        "pkg/main.py": PY_USE,
    }
    assert _calls(edges(tmp_path, files)) == {"z.py::f": 0.5}


@pytest.mark.parametrize(
    "files, target",
    [
        (
            {"lib/index.js": "export * from './a';", "lib/a.js": "export function f() {}"},
            "lib/a.js::f",
        ),
        (
            {"lib/index.js": "export {g as f} from './a';", "lib/a.js": "export function g() {}"},
            "lib/a.js::g",
        ),
    ],
)
def test_a_js_barrel_keeps_its_edge(tmp_path, files, target):
    files = {
        **files,
        "zzz/other.js": "export function f() {}",
        "app/main.js": "import {f} from '../lib';\nexport function run() { f(); }\n",
    }
    assert _calls(edges(tmp_path, files)) == {target: 1.0}


@pytest.mark.parametrize(
    "mod",
    [
        "from .impl import f",
        "from .impl import *",
        "try:\n    from .impl import f\nexcept ImportError:\n    f = None",
    ],
)
def test_a_python_reexport_keeps_its_edge(tmp_path, mod):
    files = {
        "z.py": "def f():\n    pass\n",
        "pkg/__init__.py": "",
        "pkg/impl.py": "def f():\n    pass\n",
        "pkg/mod.py": mod + "\n",
        "pkg/main.py": PY_USE,
    }
    assert _calls(edges(tmp_path, files)) == {"pkg/impl.py::f": 1.0}


def test_a_commonjs_forward_keeps_its_edge(tmp_path):
    files = {
        "index.js": "module.exports = require('./lib/impl');\n",
        "lib/impl.js": "module.exports = create;\nfunction create() {}\n",
        "zzz/other.js": "function app() {}\n",
        "app/main.js": "const app = require('../');\nfunction run() { app(); }\n",
    }
    assert _calls(edges(tmp_path, files)) == {"lib/impl.js::create": 1.0}


def test_each_function_keeps_its_own_require(tmp_path):
    files = {
        "a.js": "module.exports = function f() {};\n",
        "b.js": "module.exports = function f() {};\n",
        "main.js": "function run() { const m = require('./a'); m(); }\n"
        "function other() { const m = require('./b'); m(); }\n",
    }
    got = edges(tmp_path, files)
    calls = {(k[1], k[2]) for k, c in got.items() if k[0] == "CALLS" and c == 1.0}
    assert calls == {
        ("main.js::run", "a.js::module.exports"),
        ("main.js::other", "b.js::module.exports"),
    }


def test_a_function_local_alias_is_not_another_functions(tmp_path):
    files = {
        "impl.py": "def one():\n    pass\n\ndef two():\n    pass\n",
        "main.py": "def a():\n    from impl import one as f\n    f()\n\n"
        "def run():\n    from impl import two as f\n    f()\n",
    }
    assert _calls(edges(tmp_path, files)) == {"impl.py::two": 1.0}


def test_php_an_interface_does_not_dilute_the_inherited_method(tmp_path):
    files = {
        "L/Iface.php": "<?php\nnamespace L;\ninterface Iface { public function m(); }\n",
        "L/A.php": "<?php\nnamespace L;\nclass A { public function m() {} }\n",
        "L/B.php": "<?php\nnamespace L;\nclass B extends A {}\n",
        "W/C.php": "<?php\nnamespace W;\nuse L\\B;\nuse L\\Iface as Contract;\n"
        "class C extends B implements Contract { function run() { $this->m(); } }\n",
    }
    got = edges(tmp_path, files)
    assert {k[2]: c for k, c in got.items() if k[0] == "CALLS"} == {"L/A.php::A.m": 1.0}


# ---- review round 14 ----


def _edges_of(got, kind="CALLS", src=""):
    return {(k[1], k[2]): c for k, c in got.items() if k[0] == kind and k[1].startswith(src)}


@pytest.mark.parametrize(
    "main",
    [
        "const express = require('express');\nfunction run() { express(); }\n",
        "const express = require('express');\nfunction run() { new express(); }\n",
        "function run() { const express = require('express'); express(); }\n",
        "const express = require('./missing');\nfunction run() { express(); }\n",
    ],
)
def test_a_required_package_is_no_namesake(tmp_path, main):
    got = edges(tmp_path, {"z.js": "export function express() {}\n", "a.js": main})
    assert got.get(("CALLS", "a.js::run", "z.js::express"), 0) < 1.0


@pytest.mark.parametrize(
    "files",
    [
        {
            "db.py": "Widget = declarative_base()\n",
            "other.py": "class Widget:\n    def save(self):\n        pass\n",
            "a.py": "from db import Widget\n\nclass User(Widget):\n    def run(self):\n        self.save()\n",
        },
        {
            "lib/mod.js": "export const Widget = make();\n",
            "z/o.js": "export class Widget { save() {} }\n",
            "a.js": "import {Widget} from './lib/mod';\n"
            "export class User extends Widget { run() { this.save(); } }\n",
        },
        {
            "lib/mod.py": "Widget = make()\n",
            "lib/__init__.py": "",
            "z.py": "class Widget:\n    def save(self):\n        pass\n",
            "a.py": "from lib.mod import Widget\n\nclass User:\n    def run(self):\n        Widget.save(None)\n",
        },
        {
            "lib/mod.js": "export const Widget = make();\n",
            "z/o.js": "export class Widget { save() {} }\n",
            "a.js": "import {Widget} from './lib/mod';\n"
            "export function run() { new Widget().save(); Widget.save(); }\n",
        },
    ],
)
def test_an_imported_value_is_no_namesake_as_base_or_receiver(tmp_path, files):
    got = edges(tmp_path, files)
    assert not [k for k, c in got.items() if k[0] == "INHERITS" and c == 1.0]
    assert not [k for k, c in got.items() if "save" in k[2] and k[0] == "CALLS" and c == 1.0]


def test_a_function_local_external_base_is_no_module_class(tmp_path):
    text = (
        "class Base:\n    pass\n\ndef make():\n    from ext import Base\n\n"
        "    class K(Base):\n        pass\n"
    )
    assert not _edges_of(edges(tmp_path, {"a.py": text}), "INHERITS")


@pytest.mark.parametrize(
    "body",
    [
        "export const api = { save(x) { return save(x); } };",
        "export const api = { save: (x) => save(x) };",
        "const inst = {};\ninst.save = function (c) { return save(c); };",
    ],
)
def test_a_js_property_is_not_what_a_bare_name_calls(tmp_path, body):
    files = {"db.js": "export function save(x) {}\n", "a.js": "import {save} from './db';\n" + body}
    got = _edges_of(edges(tmp_path, files), src="a.js")
    assert set(got.values()) == {1.0} and {k[1] for k in got} == {"db.js::save"}, got


def test_a_js_object_method_does_not_make_an_export_ambiguous(tmp_path):
    files = {
        "s.ts": "export const proto = { array() {} };\nexport function array(x) { return x; }\n",
        "main.ts": "import * as z from './s';\nimport {array} from './s';\n"
        "export function run() { z.array(); }\nexport function two() { array(); }\n",
    }
    got = _edges_of(edges(tmp_path, files), src="main.ts")
    assert set(got.values()) == {1.0} and len(got) == 2, got


@pytest.mark.parametrize(
    "ext, wrapper",
    [
        ("py", "def pager():\n    from pkg.impl import pager\n    return pager()\n"),
        (
            "js",
            "export function pager() { const pager = require('./impl').pager; return pager(); }",
        ),
    ],
)
def test_a_function_local_import_is_not_the_modules(tmp_path, ext, wrapper):
    use = {
        "py": "from pkg.termui import pager\n\ndef run():\n    pager()\n",
        "js": "import {pager} from './termui';\nexport function run() { pager(); }\n",
    }[ext]
    impl = {"py": "def pager():\n    pass\n", "js": "exports.pager = function () {};\n"}[ext]
    files = {
        "pkg/__init__.py": "",
        f"pkg/impl.{ext}": impl,
        f"pkg/termui.{ext}": wrapper,
        f"pkg/t.{ext}": use,
    }
    got = _edges_of(edges(tmp_path, files), src="pkg/t.")
    assert got == {(f"pkg/t.{ext}::run", f"pkg/termui.{ext}::pager"): 1.0}


@pytest.mark.parametrize(
    "view",
    [
        "function View(o) { this.engine = o.e; }\n"
        "View.prototype.render = function () { this.engine(); };\n",
        "class View { constructor(h) { this.engine = h; }\n  render() { this.engine(); } }\n",
    ],
)
def test_a_data_property_call_is_only_a_guess(tmp_path, view):
    app = "var app = module.exports = {};\napp.engine = function engine() {};\n"
    got = _edges_of(edges(tmp_path, {"app.js": app, "view.js": view}), src="view.js")
    assert all(c < 1.0 for c in got.values()), got


LUA_M = "local M = {}\nfunction M.go() end\nreturn M\n"


def test_a_lua_required_module_call(tmp_path):
    main = "local M = require('lib.m')\nlocal function run()\n  M.go()\nend\n"
    got = edges(tmp_path, {"lib/m.lua": LUA_M, "z.lua": "function go() end\n", "a.lua": main})
    assert _edges_of(got) == {("a.lua::run", "lib/m.lua::M.go"): 1.0}


@pytest.mark.parametrize(
    "main",
    [
        "local go = require('ext').go\nlocal function run() go() end\n",
        "local function run(go) go() end\n",
        "local go = ngx.log\nlocal function run() go() end\n",
    ],
)
def test_a_lua_local_is_not_another_files_function(tmp_path, main):
    got = edges(tmp_path, {"z.lua": "function go() end\n", "a.lua": main})
    assert not _edges_of(got)


def test_a_lua_local_function_is_its_files_own(tmp_path):
    files = {"z.lua": "local function go() end\n", "a.lua": "local function run() go() end\n"}
    assert not _edges_of(edges(tmp_path, files))


@pytest.mark.parametrize(
    "start, end",
    [
        ("import {", "} from './x';"),
        ("export {", "} from './x';"),
        ("const {", "} = require('./x');"),
    ],
)
def test_a_long_js_import_keeps_its_specifier(tmp_path, start, end):
    names = [f"someExportedName{i}" for i in range(20)]
    listed = ",\n  ".join(names)
    files = {
        "x.js": "".join(f"export const {n} = 1;\n" for n in names),
        "t.js": f"{start}\n  {listed}\n{end}\n",
    }
    for path, text in files.items():
        (tmp_path / path).write_text(text, encoding="utf-8")
    found = {(e["src"], e["dst"]) for e in build(tmp_path, jobs=1).edges if e["type"] == "IMPORTS"}
    assert ("file:t.js", "file:x.js") in found


@pytest.mark.parametrize("command", ["install", "test", "git"])
def test_a_shell_command_is_no_unsourced_function(tmp_path, command):
    files = {"z.sh": f"{command}() {{ :; }}\n", "a.sh": f"run() {{ {command} x; }}\n"}
    assert not _edges_of(edges(tmp_path, files), src="a.sh")


def test_an_unsourced_shell_function_is_a_guess(tmp_path):
    files = {"z.sh": "deploy() { :; }\n", "a.sh": "run() { deploy; }\n"}
    assert _edges_of(edges(tmp_path, files)) == {("a.sh::run", "z.sh::deploy"): 0.5}
    files["a.sh"] = ". ./z.sh\nrun() { deploy; }\n"
    assert _edges_of(edges(tmp_path, files)) == {("a.sh::run", "z.sh::deploy"): 1.0}


@pytest.mark.parametrize(
    "mixin, target",
    [("include T", "a.rb::Base.run"), ("prepend T", "a.rb::Job.run")],
)
def test_ruby_super_in_a_module(tmp_path, mixin, target):
    own = "  def run\n  end\n" if "prepend" in mixin else ""
    text = (
        "module T\n  def run\n    super\n  end\nend\nclass Base\n  def run\n  end\nend\n"
        f"class Job < Base\n  {mixin}\n{own}end\n"
    )
    assert _edges_of(edges(tmp_path, {"a.rb": text}), src="a.rb::T") == {
        ("a.rb::T.run", target): 1.0
    }


@pytest.mark.parametrize(
    "mod, main, ext",
    [
        (
            "export function f() {}",
            "import {f} from './mod.mjs';\nexport function run() { f(); }",
            "mts",
        ),
        (
            "export function f() {}",
            "import {f} from './mod.cjs';\nexport function run() { f(); }",
            "cts",
        ),
        (
            "function f() {}\nexport = f;",
            "import g = require('./mod');\nexport function run() { g(); }",
            "ts",
        ),
        (
            "function f() {}\nmodule.exports = f;",
            "let x;\nx = require('./mod');\nfunction run() { x(); }",
            "js",
        ),
        (
            "const impl = require('./impl');\nmodule.exports = { g: impl.f };",
            "const {g} = require('./mod');\nfunction run() { g(); }",
            "js",
        ),
    ],
)
def test_more_module_forms(tmp_path, mod, main, ext):
    files = {
        f"mod.{ext}": mod,
        f"main.{ext}": main,
        "impl.js": "exports.f = function () {};\n",
        "zzz.js": "function g() {}\nfunction x() {}\n",
    }
    got = _edges_of(edges(tmp_path, files), src="main.")
    assert list(got.values()) == [1.0], got
    assert next(iter(got))[1].partition("::")[0] in (f"mod.{ext}", "impl.js"), got


def test_a_required_member_is_that_export(tmp_path):
    files = {
        "u.js": "exports.f = function (v) {};\n",
        "a.js": "var f = require('./u').f;\nfunction run() { f(1); }\n",
    }
    assert _edges_of(edges(tmp_path, files)) == {("a.js::run", "u.js::exports.f"): 1.0}


def test_php_used_function_alias(tmp_path):
    files = {
        "y.php": "<?php\nnamespace Y;\nfunction collect() {}\n",
        "z.php": "<?php\nnamespace Z;\nfunction collect() {}\n",
        "u.php": "<?php\nnamespace App;\nuse function Y\\collect as c;\n"
        "class U { function run() { c(); } }\n",
    }
    assert _edges_of(edges(tmp_path, files)) == {("u.php::U.run", "y.php::collect"): 1.0}


@pytest.mark.parametrize(
    "main",
    [
        "const u = require('./u');\nconst up = u.up;\nfunction run() { up(); }\n",
        "const u = require('./u');\nconst { up } = u;\nfunction run() { up(); }\n",
        "import * as u from './u';\nconst { up: go } = u;\nexport function run() { go(); }\n",
    ],
)
def test_a_name_taken_from_a_module_object_is_that_export(tmp_path, main):
    files = {"u.js": "exports.up = function () {};\n", "a.js": main}
    assert _edges_of(edges(tmp_path, files)) == {("a.js::run", "u.js::exports.up"): 1.0}


VIEW = "function View() {}\nView.prototype.paint = function (o) {};\nmodule.exports = View;\n"


def test_a_prototype_method_is_reachable_from_another_file(tmp_path):
    files = {"view.js": VIEW, "a.js": "function run(view) { view.paint(1); }\n"}
    got = _edges_of(edges(tmp_path, files))
    assert set(got) == {("a.js::run", "view.js::View.paint")}, got


@pytest.mark.parametrize("ext", ["ts", "py"])
def test_a_same_file_namesake_does_not_take_an_unknown_receiver(tmp_path, ext):
    view, app = {
        "ts": (
            "export class View { paint(o: any) { return o } }\n",
            "export function paint(o: any) { return o }\n"
            "export function run(view: any) { return view.paint(1) }\n",
        ),
        "py": (
            "class View:\n    def paint(self, o):\n        pass\n",
            "def paint(o):\n    pass\n\ndef run(view):\n    view.paint(1)\n",
        ),
    }[ext]
    got = _edges_of(edges(tmp_path, {f"view.{ext}": view, f"app.{ext}": app}))
    assert set(got) == {
        ("app." + ext + "::run", f"app.{ext}::paint"),
        ("app." + ext + "::run", f"view.{ext}::View.paint"),
    }, got
    assert max(got.values()) < 1.0


@pytest.mark.parametrize(
    "files",
    [
        {
            "lib/m.lua": LUA_M,
            "z.lua": "function go() end\n",
            "a.lua": "local M = require('lib.m')\nlocal function run()\n  M.go()\nend\n",
        },
        {
            "lib/a.rb": "class A\n  def m\n  end\nend\n",
            "lib/z.rb": "class Z\n  def m\n  end\nend\n",
            "u.rb": "class U\n  def a\n    @a ||= A.new\n  end\n  def run\n    a.m\n  end\nend\n",
        },
    ],
    ids=["lua", "ruby"],
)
def test_crlf_line_endings_give_the_same_edges(tmp_path, files):
    got = []
    for eol in (b"\n", b"\r\n"):
        root = tmp_path / str(len(eol)) / "r"
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(text.encode().replace(b"\n", eol))
        got.append(
            sorted((e["src"], e["dst"], e.get("confidence")) for e in build(root, jobs=1).edges)
        )
    assert got[0] == got[1]


@pytest.mark.parametrize(
    "name, text",
    [
        (
            "a.php",
            "<?php\nfunction run($args) {\n  $h = new class(Level::Debug, false) extends Base {\n"
            "    public function w($r) { return $r->data; }\n  };\n  $args[0]($h);\n"
            "  (function () { $this->format = 1; })();\n}\n",
        ),
        (
            "a.go",
            "package a\nfunc run(cmdVar string) {\n\tfunc() {\n\t\tcmd.Hidden = false\n\t}()\n"
            "\ttable[cmd.Name](1)\n}\n",
        ),
        ("a.js", "function run(app, key) {\n  app[key]('/x');\n  app['a.b'](1);\n}\n"),
        ("a.py", "def run(filters):\n    filters['my.reverse']('a')\n    f('a.b')()\n"),
    ],
    ids=["php", "go", "js", "py"],
)
def test_an_external_name_is_never_source_text(tmp_path, name, text):
    names = {dst for _, dst in _edges_of(edges(tmp_path, {name: text}), "CALLS_EXTERNAL")}
    assert not [n for n in names if re.search(r"""[\s"'()\[\]{}]""", n.removeprefix("external:"))]


def test_a_python_generic_call_calls_the_class(tmp_path):
    files = {
        "m.py": "class Box:\n    pass\n",
        "a.py": "from m import Box\ndef run():\n    Box[int]()\n",
    }
    assert _edges_of(edges(tmp_path, files)) == {("a.py::run", "m.py::Box"): 1.0}


def test_an_external_call_is_no_evidence_for_the_local_one_beside_it(tmp_path):
    files = {
        "z/Model.php": "<?php namespace Z;\nclass Client { public static function build(){} }\n",
        "a.php": "<?php namespace App;\nuse Ext\\{Client, Log};\n"
        "function run(Client $c) { $c->build(); Client::build(); }\n",
    }
    assert all(conf < 1.0 for conf in _edges_of(edges(tmp_path, files)).values())


@pytest.mark.parametrize(
    "body",
    ["(new Client)->m();", "$this->make()->m();"],
    ids=["new-without-parentheses", "factory-chain"],
)
def test_a_php_receiver_built_in_place_is_typed(tmp_path, body):
    files = {
        "lib/Client.php": "<?php namespace App;\nclass Client { public function m(){} }\n",
        "lib/Z.php": "<?php namespace Zed;\nclass Z { public function m(){} }\n",
        "a.php": "<?php namespace App;\nclass U {\n  function make(): Client {\n"
        "    return new Client();\n  }\n  function run() {\n    " + body + "\n  }\n}\n",
    }
    got = _edges_of(edges(tmp_path, files))
    assert got[("a.php::U.run", "lib/Client.php::Client.m")] == 1.0
    assert ("a.php::U.run", "lib/Z.php::Z.m") not in got


def test_members_assigned_before_the_object_is_exported(tmp_path):
    files = {
        "lib/mod.js": "var api = {};\napi.f = function(){};\nmodule.exports = api;\n",
        "main.js": "const m = require('./lib/mod');\nfunction run(){ m.f() }\n",
        "zz/o.js": "export function f(){}\n",
    }
    assert _edges_of(edges(tmp_path, files)) == {("main.js::run", "lib/mod.js::api.f"): 1.0}


def test_a_ruby_operator_method_called_by_name(tmp_path):
    files = {"a.rb": "class A\n  def [](k)\n  end\n  def run\n    self.[](1)\n  end\nend\n"}
    assert _edges_of(edges(tmp_path, files)) == {("a.rb::A.run", "a.rb::A.[]"): 1.0}
