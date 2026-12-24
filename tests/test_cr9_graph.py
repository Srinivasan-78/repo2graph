"""Round 9: a receiver type from outside the caller's scope never makes a call certain, and
`x = f()` is typed only through the function that call surely reaches."""

import pytest

from repo2graph.graph import build


def _calls(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    g = build(tmp_path, jobs=1)
    return {
        (e["src"].split("::")[-1], e["dst"].split("::")[-1]): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }


_PY_REPO = "class Repo:\n    def persist(self): pass\n"
_RS = "pub struct Repo;\nimpl Repo {\n    pub fn persist(&self) {}\n}\n"
_RS_SETUP = "fn setup() {\n    let item: Repo = Repo;\n    item.persist();\n}\n"

# R9G-3: `flush` binds the name in a way the scan does not see; `setup` types the same name.
_BORROWED = {
    "ruby_block": (
        "a.rb",
        "class Repo\n  def persist\n  end\nend\ndef setup\n  item = Repo.new\n  item.persist\n"
        "end\ndef flush(items)\n  items.each do |item|\n    item.persist\n  end\nend\n",
    ),
    "rust_if_let": (
        "a.rs",
        _RS + _RS_SETUP + "fn flush(x: Option<ext::Thing>) {\n    if let Some(item) = x {\n"
        "        item.persist();\n    }\n}\n",
    ),
    "rust_closure": (
        "a.rs",
        _RS + _RS_SETUP + "fn flush(v: Vec<ext::Thing>) {\n"
        "    v.iter().for_each(|item| item.persist());\n}\n",
    ),
    "swift_closure": (
        "a.swift",
        "class Repo {\n  func persist() {}\n}\nfunc setup() {\n  let item: Repo = Repo()\n"
        "  item.persist()\n}\nfunc flush(items: [Thing]) {\n  items.forEach { item in\n"
        "    item.persist()\n  }\n}\n",
    ),
    "python_tuple": (
        "a.py",
        _PY_REPO + "def setup():\n    item = Repo()\n    item.persist()\n"
        "def flush(q):\n    (item, other) = q.pop()\n    item.persist()\n",
    ),
    "js_param": (
        "a.js",
        "class Repo {\n  persist() {}\n}\nfunction setup() {\n  const item = new Repo();\n"
        "  item.persist();\n}\nfunction flush(item) {\n  item.persist();\n}\n",
    ),
}


@pytest.mark.parametrize("case", _BORROWED)
def test_a_borrowed_type_never_makes_a_call_certain(tmp_path, case):
    name, text = _BORROWED[case]
    calls = _calls(tmp_path, {name: text})
    assert calls[("setup", "Repo.persist")] == 1.0
    assert calls[("flush", "Repo.persist")] == 0.5


_GO_HTTP = (
    "package http\ntype Request struct{}\nfunc (r *Request) Sign() {}\n"
    "func NewRequest() *Request { return nil }\n"
)


@pytest.mark.parametrize("gomod", [{}, {"go.mod": "module m\n"}])
def test_go_stdlib_qualifier_is_not_the_repo_folder(tmp_path, gomod):
    app = (
        'package app\nimport "net/http"\ntype Jar struct{}\nfunc (j *Jar) Sign() {}\n'
        'func run() {\n\treq, err := http.NewRequest("GET", "u", nil)\n\treq.Sign()\n\t_ = err\n}\n'
    )
    calls = _calls(tmp_path, {**gomod, "internal/http/s.go": _GO_HTTP, "app/a.go": app})
    assert calls.get(("run", "Request.Sign"), 0) < 1.0
    assert ("run", "NewRequest") not in calls


def test_go_imported_repo_package_types_its_result(tmp_path):
    app = (
        'package app\nimport "m/internal/http"\ntype Jar struct{}\nfunc (j *Jar) Sign() {}\n'
        "func run() {\n\treq := http.NewRequest()\n\treq.Sign()\n}\n"
    )
    calls = _calls(
        tmp_path, {"go.mod": "module m\n", "internal/http/s.go": _GO_HTTP, "app/a.go": app}
    )
    assert calls[("run", "Request.Sign")] == 1.0


def test_go_local_named_like_a_folder_is_no_package(tmp_path):
    client = (
        "package client\ntype Result struct{}\nfunc (r *Result) Purge() {}\n"
        "func Lookup() (*Result, error) { return nil, nil }\n"
    )
    app = (
        'package app\nimport "github.com/x/kv"\nfunc run() {\n\tclient := kv.Dial()\n'
        "\tres, err := client.Lookup()\n\tres.Purge()\n\t_ = err\n}\n"
    )
    calls = _calls(tmp_path, {"go.mod": "module m\n", "client/c.go": client, "app/a.go": app})
    assert calls[("run", "Result.Purge")] == 0.5


def test_go_same_package_constructor_types_its_result(tmp_path):
    app = (
        "package a\ntype Router struct{}\nfunc (r *Router) Handle() {}\n"
        "func New() *Router { return nil }\n"
        "func run() {\n\tr := New()\n\tr.Handle()\n}\n"
    )
    assert (
        _calls(tmp_path, {"go.mod": "module a\n", "app.go": app})[("run", "Router.Handle")] == 1.0
    )


# R9G-2: the only function of that name is not what the call reaches.
_W_PY = (
    "class Widget:\n    def present(self): pass\n"
    "class Session:\n    def get(self, url) -> Widget:\n        return Widget()\n"
)
_UNRELATED = {
    "python_external_import": {
        "w.py": _W_PY,
        "s.py": "from requests import get\ndef run(u):\n    w = get(u)\n    w.present()\n",
    },
    "python_external_base": {
        "w.py": _W_PY,
        "s.py": "from ext import Base\nclass Screen(Base):\n    def run(self):\n"
        "        w = self.get(1)\n        w.present()\n",
    },
    "php_external_base": {
        "W.php": "<?php\nclass Widget {\n  function present() {}\n}\nclass Factory {\n"
        "  function make(): Widget {\n    return new Widget();\n  }\n}\n",
        "S.php": "<?php\nclass Screen extends \\Ext\\Base {\n  function run() {\n"
        "    $w = $this->make();\n    $w->present();\n  }\n}\n",
    },
}


@pytest.mark.parametrize("case", _UNRELATED)
def test_a_return_type_needs_the_call_to_reach_its_function(tmp_path, case):
    calls = _calls(tmp_path, _UNRELATED[case])
    [conf] = [c for (src, dst), c in calls.items() if "run" in src and dst == "Widget.present"]
    assert conf == 0.5


def test_an_own_or_repo_base_method_types_its_result(tmp_path):
    app = (
        "class Widget:\n    def present(self): pass\n"
        "class Base:\n    def make(self) -> Widget:\n        return Widget()\n"
        "class Screen(Base):\n    def run(self):\n        w = self.make()\n        w.present()\n"
    )
    assert _calls(tmp_path, {"a.py": app})[("Screen.run", "Widget.present")] == 1.0


def test_untyped_local_is_not_the_type_of_that_name(tmp_path):
    types = (
        "package m\ntype Right struct{}\nfunc (r *Right) Persist() {}\n"
        "type client struct{ conn *Right }\n"
    )
    app = 'package m\nimport "ext"\nfunc run() {\n\tclient := ext.Dial()\n\tclient.conn.Persist()\n}\n'
    calls = _calls(tmp_path, {"go.mod": "module m\n", "t.go": types, "s.go": app})
    assert calls[("run", "Right.Persist")] == 0.5


@pytest.mark.parametrize(
    "body",
    [
        "  void run(Right db) {\n    db.persist();\n  }\n",
        "  Right db;\n  void run() {\n    db.persist();\n  }\n",
    ],
    ids=["parameter", "field"],
)
def test_parameter_and_field_types_stay_certain(tmp_path, body):
    files = {
        "T.java": "class Right { void persist() {} }\n",
        "S.java": "class Screen {\n" + body + "}\n",
    }
    assert _calls(tmp_path, files)[("Screen.run", "Right.persist")] == 1.0
