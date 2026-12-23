"""Graph edges for dynamic languages: shadowed receivers, PHP aliased bases, Ruby `super`,
CommonJS exports, and bare calls of defs that are out of scope."""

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


def test_two_requires_of_one_name_are_not_certain(tmp_path):
    files = {
        "a.js": "module.exports = function f() {};\n",
        "b.js": "module.exports = function f() {};\n",
        "main.js": "function run() { const m = require('./a'); m(); }\n"
        "function other() { const m = require('./b'); m(); }\n",
    }
    assert 1.0 not in _calls(edges(tmp_path, files)).values()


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
