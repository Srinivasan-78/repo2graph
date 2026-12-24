"""A member call on an unknown receiver is a guess; typed receivers win (review round 6)."""

from repo2graph.graph import build
from repo2graph.parse import parse_source


def _graph(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return build(tmp_path)


def _edges(g, etype="CALLS"):
    """(caller qualname, target qualname) -> edge."""
    name = lambda nid: g.nodes[nid].get("qualname") or g.nodes[nid].get("name")
    return {(name(e["src"]), name(e["dst"])): e for e in g.edges if e["type"] == etype}


def _guess(e):
    return e["confidence"] <= 0.5 and e.get("ambiguous")


def test_go_unknown_receiver_is_a_guess_typed_and_bare_stay_certain(tmp_path):
    g = _graph(
        tmp_path,
        {
            "gin.go": "package gin\ntype Engine struct{}\nfunc (e *Engine) Launch() {}\n"
            "func helper() {}\n",
            "gin_test.go": 'package gin\nimport "testing"\n'
            "func TestA(t *testing.T) { t.Launch() }\n"
            "func typed(e *Engine) { e.Launch(); helper() }\n"
            "func built() { x := &Engine{}; x.Launch() }\n",
        },
    )
    edges = _edges(g)
    assert _guess(edges["TestA", "Engine.Launch"])
    for pair in (("typed", "Engine.Launch"), ("typed", "helper"), ("built", "Engine.Launch")):
        assert edges[pair]["confidence"] == 1.0, pair


def test_js_dom_method_is_a_guess_and_this_stays_certain(tmp_path):
    g = _graph(
        tmp_path,
        {
            "ui/nav.js": "export default {\n  methods: {\n    scrollIntoView() {},\n"
            "    go() { this.scrollIntoView(); },\n  },\n};\n",
            "app/tab.js": "export function tab(el) { el.scrollIntoView(); }\n",
        },
    )
    edges = _edges(g)
    assert _guess(edges["tab", "scrollIntoView"])
    assert edges["go", "scrollIntoView"]["confidence"] == 1.0


def test_csharp_constructed_type_beats_a_same_file_method(tmp_path):
    g = _graph(
        tmp_path,
        {
            "Pool.cs": "class Pool<T> { public void Return(T o) {} }\n",
            "PoolTests.cs": "class PoolTests {\n"
            "  void Run() { var pool = new Pool<object>(); pool.Return(1); }\n"
            "  class ListPolicy { public void Return(object o) {} }\n}\n",
        },
    )
    edges = _edges(g)
    assert edges["PoolTests.Run", "Pool.Return"]["confidence"] == 1.0
    assert ("PoolTests.Run", "PoolTests.ListPolicy.Return") not in edges


def test_csharp_member_call_never_targets_a_class(tmp_path):
    g = _graph(
        tmp_path,
        {
            "Retry.cs": "class Retry { public Retry() {} }\n",
            "B.cs": "class B { void F(Policy p) { p.Handle().Retry(); } "
            "void G() { new Retry(); } }\n",
        },
    )
    edges = _edges(g)
    assert not any(src == "B.F" for src, _ in edges)
    assert any(src == "B.G" for src, _ in edges)


def test_kotlin_bare_call_needs_the_package_or_an_import(tmp_path):
    g = _graph(
        tmp_path,
        {
            "a/Helpers.kt": "package a\nfun assertFailsWith() {}\n",
            "a/Same.kt": "package a\nfun same() { assertFailsWith() }\n",
            "b/Other.kt": "package b\nimport kotlin.test.*\nfun other() { assertFailsWith() }\n",
            "c/Named.kt": "package c\nimport a.assertFailsWith\nfun named() { assertFailsWith() }\n",
            "d/Star.kt": "package d\nimport a.*\nfun star() { assertFailsWith() }\n",
        },
    )
    callers = {src for src, dst in _edges(g) if dst == "assertFailsWith"}
    assert callers == {"same", "named", "star"}


def test_kotlin_delegating_object_literals_keep_the_class():
    src = (
        b"class T {\n  fun a() {\n"
        b"    val x = object : K<Unit> by Unit.serializer() {\n    }\n"
        b"    val y = object : K<Unit> by Unit.serializer() {\n    }\n  }\n}\n"
    )
    assert {s.qualname for s in parse_source(src, "kotlin").symbols} >= {"T", "T.a"}


def test_ruby_compact_superclass_and_dynamic_superclass(tmp_path):
    g = _graph(
        tmp_path,
        {
            "base.rb": "class Admin::BaseController\n  def require_admin\n  end\nend\n",
            "users.rb": "class Admin::UsersController < Admin::BaseController\n"
            "  def index\n    require_admin()\n  end\nend\n",
            "conf.rb": "class Configuration\n  def parent_controller\n  end\nend\n"
            "class Dyn < Clearance.configuration.parent_controller\nend\n",
        },
    )
    inherits = set(_edges(g, "INHERITS"))
    assert inherits == {("Admin::UsersController", "Admin::BaseController")}
    assert _edges(g)["Admin::UsersController.index", "Admin::BaseController.require_admin"]


def test_ruby_new_binds_only_its_own_class(tmp_path):
    g = _graph(
        tmp_path,
        {
            "token.rb": "class Token\n  def self.new(x = nil)\n  end\n  def self.make\n"
            "    new\n  end\nend\n",
            "session.rb": "class Guard\nend\nclass Session\n  def call(klass)\n"
            "    Guard.new(self)\n    klass.to_s.constantize.new(self)\n  end\n"
            "  def self.build\n    new(1)\n  end\nend\n",
        },
    )
    callers = {src for src, dst in _edges(g) if dst == "Token.new"}
    assert callers == {"Token.make"}


def test_declared_interface_keeps_the_same_file_implementation(tmp_path):
    g = _graph(
        tmp_path,
        {
            "IStore.cs": "interface IStore { void Save(); }\n",
            "Store.cs": "class Disk : IStore { public void Save() {} }\n"
            "class User { void F(IStore s) { s.Save(); } }\n",
        },
    )
    assert ("User.F", "Disk.Save") in _edges(g)
