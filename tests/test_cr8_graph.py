"""Round 8: a local is never typed from another function's local of the same name."""

import pytest

from repo2graph.graph import build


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
