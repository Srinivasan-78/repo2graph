"""Round 8: a local is never typed from another function's local of the same name."""

import pytest

from repo2graph.graph import _CallResolver, build


def _calls(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    g = build(tmp_path, jobs=1)
    return {
        (e["src"].split("::")[-1], e["dst"].split("::")[-1]): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }


# Per language: the files, with `{factory}` as the factory's declared return type and
# `{make}` as the expression `serve` assigns, then the caller and the two methods.
_CASES = {
    "go": (
        {
            "go.mod": "module a\n",
            "router.go": "package a\ntype Router struct{{}}\nfunc (x *Router) Handle() {{}}\n"
            "func NewRouter() {factory} {{ return nil }}\n",
            "app.go": "package a\ntype Request struct{{}}\nfunc (x *Request) Handle() {{}}\n"
            "func serve() {{\n\tr := {make}\n\tr.Handle()\n}}\n"
            "func other() {{\n\tr := &Request{{}}\n\tr.Handle()\n}}\n",
        },
        ("serve", "Router.Handle", "Request.Handle"),
        ("*Router", "NewRouter()"),
    ),
    "java": (
        {
            "Router.java": "class Router {{ void handle() {{}} }}\n",
            "App.java": "class Request {{ void handle() {{}} }}\nclass App {{\n  Request r;\n  static {factory} newRouter() {{ return null; }}\n"
            "  void serve() {{\n    var r = {make};\n    r.handle();\n  }}\n"
            "  void other() {{\n    var r = new Request();\n    r.handle();\n  }}\n}}\n",
        },
        ("App.serve", "Router.handle", "Request.handle"),
        ("Router", "newRouter()"),
    ),
    "php": (
        {
            "Router.php": "<?php class Router {{ function handle() {{}} }}\n",
            "app.php": "<?php\nclass Request {{ function handle() {{}} }}\nfunction new_router(){factory} {{ return null; }}\n"
            "function serve() {{\n  $r = {make};\n  $r->handle();\n}}\n"
            "function other() {{\n  $r = new Request();\n  $r->handle();\n}}\n",
        },
        ("serve", "Router.handle", "Request.handle"),
        (": ?Router", "new_router()"),
    ),
    "kotlin": (
        {
            "Router.kt": "class Router {{ fun handle() {{}} }}\n",
            "app.kt": "class Request {{ fun handle() {{}} }}\nfun newRouter(){factory} = TODO()\n"
            "fun serve() {{\n  val r = {make}\n  r.handle()\n}}\n"
            "fun other() {{\n  val r: Request = Request()\n  r.handle()\n}}\n",
        },
        ("serve", "Router.handle", "Request.handle"),
        (": Router", "newRouter()"),
    ),
    "csharp": (
        {
            "Router.cs": "class Router {{ public void Handle() {{}} }}\n",
            "App.cs": "class Request {{ public void Handle() {{}} }}\nclass App {{\n  static {factory} NewRouter() {{ return null; }}\n"
            "  void Serve() {{\n    var r = {make};\n    r.Handle();\n  }}\n"
            "  void Other() {{\n    var r = new Request();\n    r.Handle();\n  }}\n}}\n",
        },
        ("App.Serve", "Router.Handle", "Request.Handle"),
        ("Router", "NewRouter()"),
    ),
}

_UNTYPED = {"go": "", "java": "Object", "php": "", "kotlin": "", "csharp": "object"}


def _run(tmp_path, lang, factory, make=None):
    files, names, (_, call) = _CASES[lang]
    files = {n: t.format(factory=factory, make=make or call) for n, t in files.items()}
    caller, right, wrong = names
    calls = _calls(tmp_path, files)
    return calls.get((caller, right)), calls.get((caller, wrong))


@pytest.mark.parametrize("lang", _CASES)
def test_an_untyped_result_does_not_borrow_another_functions_type(tmp_path, lang):
    _, wrong = _run(tmp_path, lang, _UNTYPED[lang])
    assert wrong != 1.0


@pytest.mark.parametrize("lang", _CASES)
def test_a_declared_return_type_types_the_local(tmp_path, lang):
    right, wrong = _run(tmp_path, lang, _CASES[lang][2][0])
    assert right == 1.0
    assert wrong != 1.0


@pytest.mark.parametrize("lang", _CASES)
@pytest.mark.parametrize("make", ["external()", "pool.take()", None])
def test_an_external_or_unread_value_stays_untyped(tmp_path, lang, make):
    if lang == "php" and make == "pool.take()":
        make = "$pool->take()"
    # `None`: the factory's result is chained on, so its return type is not the local's.
    make = make or _CASES[lang][2][1] + ("->next()" if lang == "php" else ".next()")
    _, wrong = _run(tmp_path, lang, _CASES[lang][2][0], make)
    assert wrong != 1.0


def test_two_factories_of_one_name_type_nothing(tmp_path):
    files, (caller, _, wrong), _ = _CASES["go"]
    files = {n: t.format(factory="*Router", make="NewRouter()") for n, t in files.items()}
    files["more.go"] = "package a\ntype P struct{}\nfunc (p P) NewRouter() *P { return nil }\n"
    calls = _calls(tmp_path, files)
    assert calls.get((caller, wrong)) != 1.0


def test_a_go_pair_is_a_local_too(tmp_path):
    files, (caller, _, wrong), _ = _CASES["go"]
    files = {n: t.format(factory="*Router", make="open()") for n, t in files.items()}
    files["app.go"] = files["app.go"].replace("r := open()", "r, err := open()")
    assert _calls(tmp_path, files).get((caller, wrong)) != 1.0


def test_a_go_pair_takes_the_first_result(tmp_path):
    files, (caller, right, _), _ = _CASES["go"]
    factory = "(r *Router, err error)"
    files = {n: t.format(factory=factory, make="NewRouter()") for n, t in files.items()}
    files["app.go"] = files["app.go"].replace("r := NewRouter()", "r, err := NewRouter()")
    assert _calls(tmp_path, files).get((caller, right)) == 1.0


def test_a_go_type_assertion_types_the_local(tmp_path):
    files, (caller, right, _), _ = _CASES["go"]
    files = {n: t.format(factory="*Router", make="in.(*Router)") for n, t in files.items()}
    assert _calls(tmp_path, files).get((caller, right)) == 1.0


def test_a_php_this_call_reads_the_callers_own_factory(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Router.php": "<?php class Router { function handle() {} }\n",
            "a.php": "<?php\nclass Request { function handle() {} }\nclass A {\n"
            "  function make(): Router { return new Router(); }\n"
            "  function serve() {\n    $r = $this->make();\n    $r->handle();\n  }\n}\n",
            "b.php": "<?php\nclass B { function make() {} }\n",
        },
    )
    assert calls["A.serve", "Router.handle"] == 1.0


# `db` has no visible field type; only another function's local says `Wrong`.
_FIELDS = {
    "java": {
        "Wrong.java": "class Wrong { void handle() {} }\n",
        "App.java": "class App {\n  void serve(External h) { h.db.handle(); }\n"
        "  void other() {\n    Wrong db = new Wrong();\n  }\n}\n",
    },
    "java-constructor": {
        "Wrong.java": "class Wrong { void handle() {} }\n",
        "App.java": "class App {\n  App() {\n    Wrong db = new Wrong();\n  }\n"
        "  void serve(App a) { a.db.handle(); }\n}\n",
    },
    "php": {
        "Wrong.php": "<?php class Wrong { function handle() {} }\n",
        "App.php": "<?php\nclass App extends External {\n"
        "  function serve() { $this->db->handle(); }\n"
        "  function other() {\n    $db = new Wrong();\n  }\n}\n",
    },
    "go": {
        "go.mod": "module a\n",
        "wrong.go": "package a\ntype Wrong struct{}\nfunc (w *Wrong) Handle() {}\n",
        "app.go": 'package a\nimport "ext"\ntype App struct{ ext.Base }\n'
        "func (c *App) serve() { c.db.Handle() }\n"
        "func other() {\n\tdb := &Wrong{}\n\t_ = db\n}\n",
    },
    "python": {
        "wrong.py": "class Wrong:\n    def handle(self):\n        pass\n",
        "app.py": "from wrong import Wrong\n\nclass App:\n    def __init__(self):\n"
        "        self.db = None\n\n    def serve(self):\n        self.db.handle()\n\n"
        "def other():\n    db = Wrong()\n",
    },
}


_HEADS = {
    "java": ("App.java", "h.db"),
    "java-constructor": ("App.java", "a.db"),
    "php": ("App.php", "$this->db"),
    "go": ("app.go", "c.db"),
    "python": ("app.py", "self.db"),
}


@pytest.mark.parametrize("case", _FIELDS)
def test_a_field_is_not_typed_by_a_functions_local(tmp_path, monkeypatch, case):
    resolvers = []
    init = _CallResolver.__init__

    def spy(self, *args, **kwargs):
        init(self, *args, **kwargs)
        resolvers.append(self)

    monkeypatch.setattr(_CallResolver, "__init__", spy)
    calls = _calls(tmp_path, _FIELDS[case])
    edges = [c for (src, dst), c in calls.items() if src.endswith("serve") and "Wrong." in dst]
    assert len(edges) == 1 and edges[0] <= 0.5
    # Java's dotted receivers are 0.2 whatever they are typed as, so ask for the type too.
    rel, head = _HEADS[case]
    sym = next(s for s in resolvers[0].parsed[rel].symbols if s.name == "serve")
    assert resolvers[0]._receiver_types(rel, head, sym)[0] == set()


def test_a_static_field_is_still_typed_by_its_class(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "s.py": "class Pool:\n    def take(self):\n        pass\n\n"
            "class Registry:\n    pool: Pool = None\n",
            "a.py": "from s import Registry\n\ndef serve():\n    Registry.pool.take()\n",
        },
    )
    assert calls["serve", "Pool.take"] == 1.0


def test_a_promoted_constructor_property_with_a_default_is_still_a_field(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Level.php": "<?php class Level { function isLower() {} }\n",
            "a.php": "<?php\nclass Record {\n"
            "  function __construct(\n    public Level $level = new Level(),\n  ) {}\n"
            "  function check() { $this->level->isLower(); }\n}\n",
        },
    )
    assert calls["Record.check", "Level.isLower"] == 1.0


def test_a_constructor_parameter_with_a_default_still_types_the_field(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Grammar.php": "<?php class Grammar { function compile() {} }\n",
            "a.php": "<?php\nclass Builder {\n  public $grammar;\n"
            "  function __construct(\n    $db,\n    ?Grammar $grammar = null\n  ) {\n"
            "    $this->grammar = $grammar;\n  }\n"
            "  function get() { $this->grammar->compile(); }\n}\n",
        },
    )
    assert calls["Builder.get", "Grammar.compile"] == 1.0
