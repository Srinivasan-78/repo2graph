"""Round 14: graph findings from the PR review threads."""

from pathlib import Path

import pytest

from repo2graph.derived import mark_entrypoints
from repo2graph.graph import build
from repo2graph.parse import parse_source


def _build(root: Path, files: dict[str, str]):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text.encode())
    return build(root, jobs=1)


def _edges(g, etype: str = "CALLS") -> dict[tuple[str, str], float]:
    return {
        (e["src"].split(":", 1)[1], e["dst"].split(":", 1)[1]): e.get("confidence", 1.0)
        for e in g.edges
        if e["type"] == etype
    }


@pytest.mark.parametrize(
    "files, edge",
    [
        (
            {"A.java": "class A {\n  void A(){}\n  void run(){ A(); }\n}\n"},
            ("A.java::A.run", "A.java::A.A"),
        ),
        (
            {"a.cpp": "namespace H { int H(int x){return x;} }\nvoid run(){ H::H(1); }\n"},
            ("a.cpp::run", "a.cpp::H.H"),
        ),
        (
            {"a.lua": "function outer()\n  local function inner() end\n  inner()\nend\n"},
            ("a.lua::outer", "a.lua::outer.inner"),
        ),
        (
            {
                "a.js": 'function wrap(){}\nexport const helpers = { label: "}", wrap };\n',
                "m.js": "import {helpers} from './a';\nexport function run(){ helpers.wrap(); }\n",
            },
            ("m.js::run", "a.js::wrap"),
        ),
        (
            {
                "a.rb": "module A\n  class Factory\n    def self.make\n      new()\n    end\n"
                "    def self.new\n    end\n  end\nend\n",
                "b.rb": "module B\n  class Factory\n    def self.new\n    end\n  end\nend\n",
            },
            ("a.rb::A.Factory.make", "a.rb::A.Factory.new"),
        ),
        (
            {
                "Pool.cs": "class Pool { public void Save(){} }\n",
                "x/Other.cs": "class Other { public void Save(){} }\n",
                "x/Run.cs": "class Run : Ext { void Go(){ var p = new Pool(); p.Save(); } }\n",
            },
            ("x/Run.cs::Run.Go", "Pool.cs::Pool.Save"),
        ),
        (
            {
                "Cargo.toml": "[package]\nname='x'\n",
                "src/lib.rs": "mod legacy;\nmod calc { pub fn f(){} }\n"
                "pub use crate::calc::f as alias_f;\npub mod user;\n",
                "src/legacy/mod.rs": "pub mod calc;\n",
                "src/legacy/calc.rs": "pub fn f(){}\n",
                "src/user.rs": "use crate::alias_f;\npub fn run(){ alias_f(); }\n",
            },
            ("src/user.rs::run", "src/lib.rs::calc.f"),
        ),
        (
            {
                "a.rb": "class A\n  def helper\n  end\n  def run\n    helper\n"
                "    [1].each { |helper| helper }\n  end\nend\n"
            },
            ("a.rb::A.run", "a.rb::A.helper"),
        ),
    ],
    ids=["java-method", "cpp-namespace", "lua-local", "quoted-brace", "ruby-new", "csharp-typed",
         "rust-pub-alias", "ruby-block-param"],
)  # fmt: skip
def test_the_call_has_one_certain_target(tmp_path, files, edge):
    got = _edges(_build(tmp_path, files))
    assert got.get(edge) == 1.0
    assert [dst for src, dst in got if src == edge[0] and dst.endswith(edge[1][-2:])] == [edge[1]]


def test_a_method_named_like_its_class_is_no_constructor(tmp_path):
    g = _build(tmp_path, {"Foo.java": "class Foo {\n  public void Foo(){}\n}\n"
                          "class M { void m(){ new Foo(); } }\n"})  # fmt: skip
    mark_entrypoints(g)
    assert g.nodes["sym:Foo.java::Foo.Foo"].get("entrypoint")


def test_a_called_function_does_not_build_an_unrelated_class(tmp_path):
    files = {
        "util.cpp": "void Foo(){}\nvoid run(){ Foo(); }\n",
        "foo.cpp": "class Foo { Foo(){} };\n",
    }
    g = _build(tmp_path, files)
    mark_entrypoints(g)
    assert g.nodes["sym:foo.cpp::Foo.Foo"].get("entrypoint")


def test_a_macro_call_counts_its_candidate(tmp_path):
    g = _build(tmp_path, {"a.rs": "macro_rules! m { () => {} }\nfn run(){ m!(); }\n"})
    assert [e["candidate_count"] for e in g.edges if e["type"] == "CALLS"] == [1]


def test_super_after_a_bodiless_mod_on_the_same_line(tmp_path):
    files = {
        "main.rs": "mod models;\n",
        "models/mod.rs": "pub mod config;\npub mod user;\n",
        "models/config.rs": "pub fn a(){}\n",
        "models/user.rs": "mod child; use super::config;\n",
        "models/user/config.rs": "pub fn a(){}\n",
        "models/user/child.rs": "",
    }
    got = _edges(_build(tmp_path, files), "IMPORTS")
    assert ("models/user.rs", "models/config.rs") in got
    assert ("models/user.rs", "models/user/config.rs") not in got


@pytest.mark.parametrize(
    "body, base",
    [
        ("module Admin\n  class User < Base\n  end\nend\n", "Admin.Base"),
        ("module Admin\n  class User < ::Base\n  end\nend\n", "Base"),
        ("class Admin::User < Base\nend\n", "Base"),
    ],
    ids=["lexical", "rooted", "compact"],
)
def test_a_ruby_superclass_is_looked_up_lexically(tmp_path, body, base):
    defs = "class Base\nend\nmodule Admin\n  class Base\n  end\nend\n"
    got = _edges(_build(tmp_path, {"base.rb": defs, "u.rb": body}), "INHERITS")
    assert [dst for src, dst in got if src.startswith("u.rb")] == [f"base.rb::{base}"]


def test_an_option_under_a_lock_keeps_its_own_take(tmp_path):
    src = (
        "use std::sync::Mutex;\nstruct Config;\nimpl Config { fn take(&self){} }\n"
        "struct S { m: Mutex<Option<Config>> }\n"
        "impl S { fn run(&self){ self.m.lock().unwrap().take(); } }\n"
    )
    got = _edges(_build(tmp_path, {"a.rs": src}))
    assert all(conf < 1.0 for edge, conf in got.items() if edge[1] == "a.rs::Config.take")


def test_a_splatted_alias_method_keeps_the_file(tmp_path):
    g = _build(tmp_path, {"a.rb": "class A\n  def run\n  end\n  alias_method(*[:x, :run])\nend\n"})
    assert "sym:a.rb::A.run" in g.nodes


def test_a_route_path_keeps_its_quote():
    src = b'@app.get("/files/o\'brien")\ndef f():\n    pass\n'
    parsed = parse_source(src, "python", redact=True, frameworks=True)
    assert [f["path"] for s in parsed.symbols for f in s.frameworks] == ["/files/o'brien"]


def test_crlf_signatures_and_docstrings_hold_no_cr(tmp_path):
    files = {
        "a.js": "const x = (a) =>\r\n  new Argument(a);\r\n",
        "b.py": "def f(\r\n    a,\r\n):\r\n    '''d\r\n    e'''\r\n",
    }
    for node in _build(tmp_path, files).nodes.values():
        assert "\r" not in node.get("signature", "") + node.get("docstring", "")
