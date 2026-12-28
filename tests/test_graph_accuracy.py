"""Call and import edges the source itself proves: typed receivers, imported names.

Every expectation is a hand-derived node id. Both halves matter: an edge that
should exist, and the plausible wrong one that should not.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo2graph import bindings as bindings_mod
from repo2graph import parse as parse_mod
from repo2graph.bindings import annotation_type, extract_pytest_facts, extract_url_patterns
from repo2graph.graph import build
from repo2graph.parse import BuildConfig

DECOY = "class Decoy:\n    def run(self):\n        pass\n\n\nclass Other:\n    def run(self):\n        pass\n"
ENGINE = "class Engine:\n    def run(self):\n        pass\n"


def make(root: Path, files: dict[str, str], **kw):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    return build(root, jobs=1, **kw)


def calls(g, src: str) -> set[tuple[str, float]]:
    """(target, confidence) of every call out of `src`, in or out of the repository."""
    return {
        (e["dst"], e["confidence"])
        for e in g.edges
        if e["type"] in ("CALLS", "CALLS_EXTERNAL") and e["src"] == f"sym:{src}"
    }


def targets(g, src: str) -> set[str]:
    return {dst for dst, _conf in calls(g, src)}


ENGINE_RUN = "sym:engine.py::Engine.run"


@pytest.mark.parametrize(
    "body",
    [
        "    x = Engine()\n    x.run()\n",
        "    x: Engine = make()\n    x.run()\n",
        "    Engine().run()\n",
        "    x = y = Engine()\n    x.run()\n",
        "    x = None\n    x = Engine()\n    x.run()\n",
        "    if (x := Engine()):\n        x.run()\n",
        "    x = Engine() if flag else Engine()\n    x.run()\n",
    ],
)
def test_a_constructed_or_annotated_local_reaches_its_class(tmp_path, body):
    g = make(
        tmp_path,
        {
            "engine.py": ENGINE,
            "decoy.py": DECOY,
            "app.py": f"from engine import Engine\nimport decoy\n\n\ndef go(flag):\n{body}",
        },
    )
    runs = {c for c in calls(g, "app.py::go") if c[0].endswith(".run")}
    assert runs == {(ENGINE_RUN, 1.0)}


@pytest.mark.parametrize(
    "param", ["x: Engine", "x: Engine | None = None", 'x: "Engine"', "x: Optional[Engine]"]
)
def test_an_annotated_parameter_reaches_its_class(tmp_path, param):
    g = make(
        tmp_path,
        {
            "engine.py": ENGINE,
            "decoy.py": DECOY,
            "app.py": f"from engine import Engine\n\n\ndef go({param}):\n    x.run()\n",
        },
    )
    assert calls(g, "app.py::go") == {(ENGINE_RUN, 1.0)}


def test_an_attribute_set_in_init_is_typed_in_every_method(tmp_path):
    g = make(
        tmp_path,
        {
            "engine.py": ENGINE,
            "decoy.py": DECOY,
            "app.py": (
                "from engine import Engine\n\n\n"
                "class App:\n"
                "    late: Engine\n\n"
                "    def __init__(self, given: Engine):\n"
                "        self.made = Engine()\n"
                "        self.given = given\n\n"
                "    def a(self):\n        self.made.run()\n\n"
                "    def b(self):\n        self.given.run()\n\n"
                "    def c(self):\n        self.late.run()\n\n\n"
                "class Sub(App):\n"
                "    def d(self):\n        self.made.run()\n"
            ),
        },
    )
    for method in ("App.a", "App.b", "App.c", "Sub.d"):
        assert calls(g, f"app.py::{method}") == {(ENGINE_RUN, 1.0)}, method


@pytest.mark.parametrize(
    "body",
    [
        "    x = Engine()\n    x = Decoy()\n    x.run()\n",
        "    x = Engine()\n    for x in things:\n        x.run()\n",
        "    x = Engine()\n    with thing as x:\n        x.run()\n",
        "    x = Engine()\n    x, y = thing\n    x.run()\n",
        "    Engine = thing\n    x = Engine()\n    x.run()\n",
    ],
)
def test_a_reassigned_name_is_not_typed(tmp_path, body):
    g = make(
        tmp_path,
        {
            "engine.py": ENGINE,
            "decoy.py": DECOY,
            "app.py": (
                "from engine import Engine\nfrom decoy import Decoy\n\n\n"
                f"def go(thing, things):\n{body}"
            ),
        },
    )
    runs = {c for c in calls(g, "app.py::go") if c[0].endswith(".run")}
    assert (ENGINE_RUN, 1.0) not in runs
    assert not [e for e in g.edges if e.get("resolution_kind") == "receiver_typed"]


def test_a_return_annotation_types_the_call(tmp_path):
    g = make(
        tmp_path,
        {
            "engine.py": ENGINE
            + "\n    @classmethod\n    def load(cls) -> 'Engine':\n        return cls()\n\n\n"
            "def make() -> Engine:\n    return Engine()\n",
            "decoy.py": DECOY,
            "app.py": (
                "import engine\nfrom engine import Engine, make\n\n\n"
                "def a():\n    x = make()\n    x.run()\n\n\n"
                "def b():\n    Engine.load().run()\n\n\n"
                "def c():\n    e = engine.make()\n    e.run()\n"
            ),
        },
    )
    for fn in "abc":
        assert (ENGINE_RUN, 1.0) in calls(g, f"app.py::{fn}"), fn
        assert not any("decoy" in t for t in targets(g, f"app.py::{fn}")), fn


def test_a_declared_type_keeps_the_overrides_as_candidates(tmp_path):
    g = make(
        tmp_path,
        {
            "app.py": (
                "class Base:\n    def run(self):\n        pass\n\n\n"
                "class Child(Base):\n    def run(self):\n        pass\n\n\n"
                "class Unrelated:\n    def run(self):\n        pass\n\n\n"
                "def declared(x: Base):\n    x.run()\n\n\n"
                "def made():\n    x = Base()\n    x.run()\n"
            )
        },
    )
    assert calls(g, "app.py::declared") == {
        ("sym:app.py::Base.run", 0.5),
        ("sym:app.py::Child.run", 0.5),
    }
    assert ("sym:app.py::Base.run", 1.0) in calls(g, "app.py::made")
    assert "sym:app.py::Child.run" not in targets(g, "app.py::made")


def test_a_protocol_reaches_the_classes_that_satisfy_it(tmp_path):
    g = make(
        tmp_path,
        {
            "app.py": (
                "from typing import Protocol\n\n\n"
                "class Sink(Protocol):\n"
                "    def open(self): ...\n    def emit(self): ...\n\n\n"
                "class Opens:\n    def open(self):\n        pass\n\n\n"
                "class File(Opens):\n    def emit(self):\n        pass\n\n\n"
                "class Half:\n    def emit(self):\n        pass\n\n\n"
                "def go(s: Sink):\n    s.emit()\n"
            )
        },
    )
    assert targets(g, "app.py::go") == {"sym:app.py::Sink.emit", "sym:app.py::File.emit"}
    assert {e["resolution_kind"] for e in g.edges if e["src"] == "sym:app.py::go"} == {
        "protocol_member"
    }


def test_an_outside_module_never_calls_into_the_repository(tmp_path):
    """`json.load()` in a class with a `load` of its own used to be a self-call at 1.0."""
    g = make(
        tmp_path,
        {
            "app.py": (
                "import json\nimport subprocess\nfrom pathlib import Path\n\n\n"
                "class Store:\n"
                "    def load(self):\n        pass\n\n"
                "    def run(self):\n        pass\n\n"
                "    def resolve(self):\n        pass\n\n"
                "    def go(self, p: Path):\n"
                "        json.load(p)\n"
                "        subprocess.run([])\n"
                "        p.resolve()\n"
            )
        },
    )
    assert targets(g, "app.py::Store.go") == {
        "external:load",
        "external:run",
        "external:resolve",
    }


def test_a_module_that_could_be_in_the_repository_is_left_to_the_tiers(tmp_path):
    """No import rule reaches `lib/store.py`, but it is named like the module."""
    g = make(
        tmp_path,
        {
            "lib/store.py": "def get_all():\n    pass\n",
            "app/main.py": "import store.x\n\n\ndef go():\n    store.x.get_all()\n",
        },
    )
    assert targets(g, "app/main.py::go") == {"sym:lib/store.py::get_all"}


def test_a_callable_attribute_is_not_ruled_out(tmp_path):
    g = make(
        tmp_path,
        {
            "sec.py": "def is_secret(p):\n    pass\n",
            "app.py": (
                "from sec import is_secret\n\n\n"
                "class Index:\n    is_secret = staticmethod(is_secret)\n\n\n"
                "def go(i: Index):\n    i.is_secret(1)\n"
            ),
        },
    )
    assert targets(g, "app.py::go") == {"sym:sec.py::is_secret"}


def test_a_barrel_reexport_resolves_through_to_the_definition(tmp_path):
    g = make(
        tmp_path,
        {
            "pkg/__init__.py": "from .impl import helper\nfrom .star import *\n",
            "pkg/impl.py": "def helper():\n    pass\n",
            "pkg/star.py": "def starred():\n    pass\n",
            "other/a.py": "def helper():\n    pass\n\n\ndef starred():\n    pass\n",
            "app.py": (
                "import pkg\nfrom pkg import helper, starred\nfrom pkg import helper as h\n\n\n"
                "def go():\n    helper()\n    starred()\n\n\n"
                "def qualified():\n    pkg.helper()\n\n\n"
                "def aliased():\n    h()\n"
            ),
        },
    )
    want = {("sym:pkg/impl.py::helper", 1.0)}
    assert calls(g, "app.py::go") == want | {("sym:pkg/star.py::starred", 1.0)}
    assert calls(g, "app.py::qualified") == want
    assert calls(g, "app.py::aliased") == want


def test_a_reexport_cycle_terminates(tmp_path):
    g = make(
        tmp_path,
        {
            "a.py": "from b import thing\n\n\ndef go():\n    thing()\n",
            "b.py": "from a import thing\n",
        },
    )
    assert targets(g, "a.py::go") == {"external:thing"}


def test_mutually_inheriting_classes_terminate(tmp_path):
    g = make(
        tmp_path,
        {
            "a.py": "class A(B):\n    pass\n\n\nclass B(A):\n    pass\n\n\ndef go(x: A):\n    x.nope()\n"
        },
    )
    assert targets(g, "a.py::go") == {"external:nope"}


def test_an_inherited_self_call_reaches_the_base(tmp_path):
    g = make(
        tmp_path,
        {
            "base.py": "class Base:\n    def setup(self):\n        pass\n",
            "decoy.py": "class Decoy:\n    def setup(self):\n        pass\n",
            "app.py": (
                "from base import Base\nimport decoy\n\n\n"
                "class App(Base):\n    def go(self):\n        self.setup()\n"
            ),
        },
    )
    assert calls(g, "app.py::App.go") == {("sym:base.py::Base.setup", 1.0)}


def test_a_bare_call_is_never_a_method(tmp_path):
    g = make(
        tmp_path,
        {
            "app.py": (
                "class Store:\n"
                "    def load(self):\n        pass\n\n"
                "    def go(self):\n        load()\n\n"
                "    def alias(self):\n        load = self.load\n        load()\n"
            )
        },
    )
    assert targets(g, "app.py::Store.go") == {"external:load"}
    # Through a local name it may well be the method, so the guess stays.
    assert "sym:app.py::Store.load" in targets(g, "app.py::Store.alias")


def test_a_qualified_base_picks_the_module_it_names(tmp_path):
    g = make(
        tmp_path,
        {
            "legacy.py": "class Shape:\n    pass\n",
            "modern.py": "class Shape:\n    pass\n",
            "app.py": "import legacy, modern\n\n\nclass Box(modern.Shape):\n    pass\n",
        },
    )
    bases = [e["dst"] for e in g.edges if e["type"] == "INHERITS"]
    assert bases == ["sym:modern.py::Shape"]


def test_mixed_receivers_of_one_name_keep_their_own_targets_and_counts(tmp_path):
    g = make(
        tmp_path,
        {
            "app.py": (
                "class A:\n    def go(self):\n        pass\n\n\n"
                "class B:\n    def go(self):\n        pass\n\n\n"
                "def f(a: A, b: B):\n    a.go()\n    a.go()\n    b.go()\n"
            )
        },
    )
    got = {
        e["dst"]: (e["count"], e["evidence"]["line"])
        for e in g.edges
        if e["src"] == "sym:app.py::f"
    }
    assert got == {"sym:app.py::A.go": (2, 12), "sym:app.py::B.go": (1, 14)}


def test_annotated_and_injected_this_receivers(tmp_path):
    g = make(
        tmp_path,
        {
            "svc.ts": "export class Svc {\n  run() {}\n}\n",
            "decoy.ts": "export class Decoy {\n  run() {}\n}\n",
            "app.ts": (
                "import { Svc } from './svc';\nimport { Decoy } from './decoy';\n"
                "export class App {\n"
                "  constructor(private svc: Svc) {}\n"
                "  a() { this.svc.run(); }\n"
                "  b() { const s = new Svc(); s.run(); }\n"
                "  c(s: Svc | null) { s?.run(); }\n"
                "}\n"
            ),
        },
    )
    for m in "abc":
        assert ("sym:svc.ts::Svc.run", 1.0) in calls(g, f"app.ts::App.{m}"), m
        assert "sym:decoy.ts::Decoy.run" not in targets(g, f"app.ts::App.{m}"), m


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Foo", "Foo"),
        ("pkg.Foo", "pkg.Foo"),
        ("Foo | None", "Foo"),
        ("Optional['Foo']", "Foo"),
        ("Annotated[Foo, x]", "Foo"),
        ("list[Foo]", "list"),
        ("Foo | Bar", ""),
        ("Union[Foo, Bar]", ""),
        ("Any", ""),
        ("Callable[[int], Foo]", ""),
        ("type[Foo]", ""),
        ("", ""),
        ("Foo[", ""),
    ],
)
def test_annotation_type(text, want):
    assert annotation_type(text) == want


# ---------------------------------------------------------------- imports ----


def imports_of(g, rel: str) -> set[str]:
    return {e["dst"] for e in g.edges if e["type"] == "IMPORTS" and e["src"] == f"file:{rel}"}


def test_an_imported_function_is_not_mistaken_for_a_file_of_its_name(tmp_path):
    """`from pkg.cli import main` used to import whichever `main.py` sorts first."""
    g = make(
        tmp_path,
        {
            "examples/app/main.py": "X = 1\n",
            "pkg/__init__.py": "",
            "pkg/cli.py": "def main():\n    pass\n",
            "app.py": "from pkg.cli import main\n\n\ndef go():\n    main()\n",
        },
    )
    assert imports_of(g, "app.py") == {"file:pkg/cli.py"}
    assert calls(g, "app.py::go") == {("sym:pkg/cli.py::main", 1.0)}


def test_a_standard_module_is_not_mistaken_for_a_file_of_its_name(tmp_path):
    g = make(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/parse.py": "X = 1\n",
            "pkg/sub/queue.py": "X = 1\n",
            "app.py": "import urllib.parse\nimport queue\n",
        },
    )
    assert imports_of(g, "app.py") == {"module:urllib.parse", "module:queue"}


def test_a_package_nested_below_the_root_imports_from_its_own_root(tmp_path):
    g = make(
        tmp_path,
        {
            "svc/app/__init__.py": "",
            "svc/app/models.py": "class A:\n    pass\n",
            "svc/app/api.py": "from app.models import A\n",
            "aaa/models.py": "X = 1\n",
        },
    )
    assert imports_of(g, "svc/app/api.py") == {"file:svc/app/models.py"}


# ------------------------------------------------- caching and degradation ----


def test_a_cached_parse_resolves_exactly_as_a_fresh_one(tmp_path):
    files = {
        "engine.py": ENGINE + "\n\ndef make() -> Engine:\n    return Engine()\n",
        "decoy.py": DECOY,
        "app.py": (
            "from engine import make\n\n\nclass App:\n"
            "    def __init__(self):\n        self.e = make()\n\n"
            "    def go(self):\n        self.e.run()\n"
        ),
    }
    fresh = make(tmp_path, files)
    again = build(tmp_path, jobs=1, cache=json.loads(json.dumps(fresh.parse_cache)))
    assert again.incremental == {"cached": 3, "reparsed": 0}
    assert again.edges == fresh.edges and again.nodes == fresh.nodes
    assert (ENGINE_RUN, 1.0) in calls(again, "app.py::App.go")


def test_a_missing_grammar_yields_no_pytest_or_url_facts(monkeypatch):
    """It used to raise out of `--framework-edges` instead of degrading."""

    def broken(_lang):
        raise RuntimeError("grammar download failed")

    parse_mod.parser_for.cache_clear()
    monkeypatch.setattr(bindings_mod, "_get_parser", broken)
    try:
        src = b"import pytest\n\n\n@pytest.fixture\ndef fx():\n    pass\n"
        assert extract_pytest_facts(src) == {"fixtures": [], "tests": [], "classes": {}}
        assert extract_url_patterns(b"urlpatterns = [path('x', y)]\n") == []
    finally:
        parse_mod.parser_for.cache_clear()


def test_pytest_facts_keep_factory_fixtures_and_skip_nested_test_helpers():
    src = (
        b"import pytest\n\n"
        b"def make_fixture():\n"
        b"    @pytest.fixture\n"
        b"    def dynamic_fx():\n"
        b"        return 1\n"
        b"    return dynamic_fx\n\n"
        b"def test_checkout(db):\n"
        b"    def test_helper(extra):\n"
        b"        return extra\n"
        b"    return test_helper(db)\n"
    )
    facts = extract_pytest_facts(src)
    assert [f["name"] for f in facts["fixtures"]] == ["dynamic_fx"]
    assert [t["name"] for t in facts["tests"]] == ["test_checkout"]


def test_a_framework_build_survives_a_grammar_that_goes_missing_midway(tmp_path, monkeypatch):
    real = parse_mod.parser_for
    (tmp_path / "app.js").write_text("function f() {}\n", encoding="utf8")
    (tmp_path / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf8")
    seen: list[str] = []

    def flaky(lang):
        seen.append(lang)
        return None if lang == "python" and seen.count("python") > 1 else real(lang)

    for mod in (parse_mod, bindings_mod):  # the symbol pass and the pytest-fact pass
        monkeypatch.setattr(mod, "parser_for", flaky)
    g = build(tmp_path, jobs=1, config=BuildConfig(framework_edges=True))
    assert "sym:test_a.py::test_a" in g.nodes
    assert seen.count("python") > 1


# -------------------------------------------------------- framework routes ----


def test_django_url_patterns_reach_their_views(tmp_path):
    g = make(
        tmp_path,
        {
            "site/__init__.py": "",
            "site/urls.py": (
                "from django.urls import include, path\n\n"
                "urlpatterns = [path('api/', include('shop.urls')), path('dyn/', build_view())]\n"
            ),
            "shop/__init__.py": "",
            "shop/urls.py": (
                "from django.urls import path\n\nfrom . import views\n\n"
                "urlpatterns = [\n"
                "    path('items/', views.items),\n"
                "    path('cart/', views.Cart.as_view()),\n"
                "]\n"
            ),
            "shop/views.py": "def items(request):\n    pass\n\n\nclass Cart:\n    pass\n",
            "fake.py": "urlpatterns = [path('no/', items)]\n",
        },
        config=BuildConfig(framework_edges=True),
    )
    routes = {(e["src"], e["dst"]) for e in g.edges if e["type"] == "ROUTES_TO"}
    # Django routes `items/` and `items` apart, so the declared slash stays.
    assert routes == {
        ("route:ANY /api/items/", "sym:shop/views.py::items"),
        ("route:ANY /api/cart/", "sym:shop/views.py::Cart"),
    }


def test_a_router_prefix_is_joined_onto_its_routes(tmp_path):
    g = make(
        tmp_path,
        {
            "api.py": (
                "from fastapi import APIRouter\n\n"
                "router = APIRouter(prefix='/users')\nplain = APIRouter()\n\n\n"
                "@router.get('/{uid}')\ndef show(uid):\n    pass\n\n\n"
                "@plain.get('/ping')\ndef ping():\n    pass\n"
            )
        },
        config=BuildConfig(framework_edges=True),
    )
    routes = {(e["src"], e["dst"]) for e in g.edges if e["type"] == "ROUTES_TO"}
    assert routes == {
        ("route:GET /users/{uid}", "sym:api.py::show"),
        ("route:GET /ping", "sym:api.py::ping"),
    }


def test_a_go_typed_receiver_keeps_its_imported_method_under_the_candidate_cap(tmp_path):
    files = {
        "go.mod": "module example.com/g\n\ngo 1.21\n",
        "zz/alpha.go": "package zz\n\ntype Client struct{}\n\nfunc (c Client) Do(x int) int {\n\treturn x\n}\n",
        "run/run.go": (
            'package run\n\nimport "example.com/g/zz"\n\n'
            "func Typed(x int) int {\n\tvar c zz.Client\n\treturn c.Do(x)\n}\n"
        ),
    }
    for i in range(6):
        files[f"p{i}/p.go"] = (
            f"package p{i}\n\ntype T struct{{}}\n\nfunc (t T) Do(x int) int {{\n\treturn x\n}}\n"
        )
    g = make(tmp_path, files, max_call_candidates=3)
    assert "sym:zz/alpha.go::Client.Do" in targets(g, "run/run.go::Typed")


def test_library_code_is_not_bound_to_a_function_in_a_test_file(tmp_path):
    g = make(
        tmp_path,
        {
            "package.json": '{"name": "tsfix"}\n',
            "src/read.ts": "export async function readBody(r: Response): Promise<string> {\n  return r.text();\n}\n",
            "test/read.test.ts": (
                "import { readBody } from '../src/read.js';\n"
                "const like = { async text() { return 'ok'; } };\n"
                "export async function check() { return readBody(like as unknown as Response); }\n"
            ),
        },
    )
    assert not any(dst.startswith("sym:test/") for dst in targets(g, "src/read.ts::readBody"))


def test_a_name_imported_from_outside_the_repository_stays_external(tmp_path):
    g = make(
        tmp_path,
        {
            "package.json": '{"name": "tsalias"}\n',
            "src/delay.ts": "export function delay(ms: number): number {\n  return ms;\n}\n",
            "src/join.ts": "export function join(a: string, b: string): string {\n  return a + b;\n}\n",
            "src/where.ts": "import {join} from 'node:path';\n\nexport function where() {\n  return join('a', 'b');\n}\n",
            "test/wait.test.ts": (
                "import {setTimeout as delay} from 'node:timers/promises';\n\n"
                "export async function pause() {\n  await delay(1);\n}\n"
            ),
        },
    )
    assert "sym:src/join.ts::join" not in targets(g, "src/where.ts::where")
    assert "sym:src/delay.ts::delay" not in targets(g, "test/wait.test.ts::pause")


def test_a_package_importing_itself_by_name_still_resolves(tmp_path):
    g = make(
        tmp_path,
        {
            "package.json": '{"name": "ky"}\n',
            "source/errors.ts": "export function makeError(m: string): Error {\n  return new Error(m);\n}\n",
            "test-d/use.ts": "import {makeError} from 'ky';\n\nexport function check() {\n  return makeError('x');\n}\n",
        },
    )
    assert "sym:source/errors.ts::makeError" in targets(g, "test-d/use.ts::check")


def test_a_package_subpath_export_resolves_to_its_source_file(tmp_path):
    g = make(
        tmp_path,
        {
            "package.json": '{"name": "@acme/core", "exports": {"./models": "./dist/models/index.js"}}\n',
            "src/models/index.ts": "export function makeUser(n: string) {\n  return n;\n}\n",
            "tests/user.test.ts": "import {makeUser} from '@acme/core/models';\n",
        },
    )
    assert any(
        e["type"] == "IMPORTS"
        and e["src"] == "file:tests/user.test.ts"
        and e["dst"] == "file:src/models/index.ts"
        for e in g.edges
    )


@pytest.mark.parametrize(
    ("files", "caller", "bogus"),
    [
        (
            {
                "src/parser.js": "export class Parser {\n  parse(s) {\n    return s;\n  }\n}\n",
                "src/use.js": "import yaml from 'js-yaml';\n\nexport function g(s) {\n  return [JSON.parse(s), Date.parse(s), yaml.parse(s)];\n}\n",
            },
            "src/use.js::g",
            "sym:src/parser.js::Parser.parse",
        ),
        (
            {
                "go.mod": "module example.com/g\n\ngo 1.21\n",
                "store/codec.go": "package store\n\ntype Codec struct{}\n\nfunc (c Codec) Marshal(v any) []byte {\n\treturn nil\n}\n",
                "svc/enc.go": 'package svc\n\nimport "encoding/json"\n\nfunc Enc(v any) []byte {\n\tb, _ := json.Marshal(v)\n\treturn b\n}\n',
            },
            "svc/enc.go::Enc",
            "sym:store/codec.go::Codec.Marshal",
        ),
    ],
)
def test_a_builtin_or_external_package_receiver_is_not_a_repo_method(
    tmp_path, files, caller, bogus
):
    assert bogus not in targets(make(tmp_path, files), caller)


def test_c_type_uses_are_not_type_definitions(tmp_path):
    """`struct T *x;` and `enum E f()` name a type; they made bogus struct/enum symbols."""
    (tmp_path / "a.c").write_text(
        "struct node { struct node *next; };\nenum color { RED };\n"
        "enum color pick(void) { struct lconv *l = 0; return RED; }\n",
        encoding="utf8",
    )
    nodes = build(tmp_path).nodes
    syms = sorted(
        (n.get("qualname"), n.get("kind"))
        for n in (nodes.values() if isinstance(nodes, dict) else nodes)
        if n.get("type") == "symbol"
    )
    assert syms == [("color", "enum"), ("node", "struct"), ("pick", "function")], syms


@pytest.mark.parametrize(
    ("callee_line", "bogus"),
    [
        ("dataclasses.asdict(obj)", "sym:pkg/util.py::asdict"),
        ("datetime(2021, 7, 26).isoformat()", "sym:pkg/util.py::isoformat"),
        ("urllib.request.urlopen(obj)", "sym:pkg/util.py::urlopen"),
        ("asdict(obj)", "sym:pkg/util.py::asdict"),
    ],
)
def test_a_python_call_through_an_external_import_is_not_a_repo_function(
    tmp_path, callee_line, bogus
):
    files = {
        "pkg/main.py": "import dataclasses\nimport urllib.request\nfrom datetime import datetime\n"
        f"from dataclasses import asdict\n\n\ndef enc(obj):\n    return {callee_line}\n",
        "pkg/util.py": "def asdict(x):\n    return {}\n\n\ndef isoformat(o):\n    return ''\n\n\ndef urlopen(u):\n    return u\n",
    }
    assert bogus not in targets(make(tmp_path, files), "pkg/main.py::enc")


def test_a_dotted_base_through_an_external_import_is_not_a_local_class(tmp_path):
    g = make(
        tmp_path,
        {
            "pkg/main.py": "import urllib.request\n\n\nclass Request:\n    def __init__(self, a=None):\n        self.a = a\n\n\n"
            "class Compat(urllib.request.Request):\n    def __init__(self, r):\n        super().__init__(url=str(r))\n",
        },
    )
    assert not [e for e in g.edges if e["type"] == "INHERITS"]
    assert "sym:pkg/main.py::Request.__init__" not in targets(g, "pkg/main.py::Compat.__init__")


def test_a_unique_global_name_is_the_only_definition_of_it(tmp_path):
    """`session.request()` among same-named definitions only one of which is reachable is a guess."""
    local = "import fs from 'fs';\n\nfunction request(c) {\n  return fs.x(c);\n}\n\nexport function run%s(c) {\n  return request(c);\n}\n"
    g = make(
        tmp_path,
        {
            "lib/core.js": "export class Axios {\n  request(c) {\n    return c;\n  }\n}\n",
            "lib/adapters/http.js": "import http2 from 'http2';\n\nexport function send(h) {\n  const session = http2.connect(h);\n  return session.request(h);\n}\n",
            "lib/a.js": local % "A",
            "lib/b.js": local % "B",
        },
    )
    sent = [
        e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:lib/adapters/http.js::send"
    ]
    assert sent
    assert all(e["confidence"] < 1.0 and e["resolution_kind"] != "unique_global_name" for e in sent)
