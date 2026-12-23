"""Round 6: receiver types from other files, PHP properties, wrappers, groups, scopes."""

import json

import pytest

from repo2graph import runner_config
from repo2graph.graph import build
from repo2graph.graphdiff import _ini_list, _source
from repo2graph.security import redact_content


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


GO_DB = "package m\ntype DB struct{}\nfunc (d *DB) Query() {}\nfunc (d *DB) Exec() {}\n"


def test_go_field_declared_in_another_file(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "db.go": GO_DB,
            "server.go": "package m\ntype Server struct {\n\ta, db *DB\n}\n",
            "h.go": "package m\nfunc (s *Server) One() { s.db.Query() }\n"
            "func (s *Server) Two() { s.a.Exec() }\n",
        },
    )
    assert calls["Server.One", "DB.Query"] == 1.0
    assert calls["Server.Two", "DB.Exec"] == 1.0


def test_go_grouped_parameters(tmp_path):
    calls = _calls(
        tmp_path, {"db.go": GO_DB, "h.go": "package m\nfunc two(p, q *DB) { p.Exec() }\n"}
    )
    assert calls["two", "DB.Exec"] == 1.0


def test_cpp_member_declared_in_header(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "repo.h": "class Repo { public: void save() {} void load() {} };\n",
            "svc.h": '#include <memory>\n#include "repo.h"\nclass Svc {\n  Repo* const repo_;\n'
            "  std::unique_ptr<Repo> up_;\n  void one();\n  void two();\n};\n",
            "svc.cc": '#include "svc.h"\nvoid Svc::one() { this->repo_->save(); }\n'
            "void Svc::two() { up_->load(); }\n",
        },
    )
    assert calls["Svc.one", "Repo.save"] == 1.0
    assert calls["Svc.two", "Repo.load"] == 1.0


def test_rust_struct_in_another_file_with_wrappers(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "lib.rs": "mod repo;\nmod m;\npub struct Svc { pub b: Box<Repo>, pub a: Arc<Mutex<Repo>> }\n",
            "repo.rs": "pub struct Repo;\nimpl Repo { pub fn purge(&self) {}\n  pub fn load(&self) {} }\n",
            "m.rs": "impl Svc {\n  pub fn one(&self) { self.b.purge(); }\n"
            "  pub fn two(&self) { self.a.lock().unwrap().load(); }\n}\n",
        },
    )
    assert calls["Svc.one", "Repo.purge"] == 1.0
    assert calls["Svc.two", "Repo.load"] == 1.0


def test_php_typed_and_promoted_properties(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Repo.php": "<?php\nclass Repo { public function save() {} public function load() {} }\n",
            "Svc.php": "<?php\nclass Svc {\n  private ?Repo $repo;\n"
            "  public function __construct(private readonly Repo $promoted) {}\n"
            "  public function one() { $this->repo->save(); }\n"
            "  public function two() { $this->promoted->load(); }\n}\n",
        },
    )
    assert calls["Svc.one", "Repo.save"] == 1.0
    assert calls["Svc.two", "Repo.load"] == 1.0


def test_classmethod_on_a_function_local_class(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "views.py": "class View:\n    @classmethod\n    def as_view(cls, n):\n        pass\n",
            "t.py": "from views import View\n\ndef test_a():\n    class Index(View):\n"
            "        pass\n    Index.as_view('x')\n",
        },
    )
    assert calls["test_a", "View.as_view"] == 1.0


BUILDER = "package m\ntype Builder struct{}\nfunc (b *Builder) Grow() {}\n"


@pytest.mark.parametrize(
    "caller",
    [
        'package m\nimport "strings"\nfunc f() {\n\tvar b strings.Builder\n\tb.Grow()\n}\n',
        "package m\nfunc use(b *Builder) {}\nfunc f() {\n\tb := mystery()\n\tb.Grow()\n}\n",
    ],
    ids=["external-type", "other-function"],
)
def test_receiver_that_is_not_the_repo_type(tmp_path, caller):
    calls = _calls(tmp_path, {"b.go": BUILDER, "o.go": caller})
    assert calls.get(("f", "Builder.Grow"), 0) < 1.0


def test_control_local_of_the_repo_type(tmp_path):
    caller = "package m\nfunc f() {\n\tvar a, b Builder\n\ta.Grow()\n}\n"
    calls = _calls(tmp_path, {"b.go": BUILDER, "o.go": caller})
    assert calls["f", "Builder.Grow"] == 1.0


ODD = [None, 1, True, "x", [], ["test"], [[{}]], {}, {"test": "x"}, {"test": ["options"]}]
ODD += [{"a": v} for v in (1, "x", None, ["y"])]


def _shapes():
    for v in ODD:
        yield v
        yield {"projects": v}
        yield {"projects": {"a": v}}
        for key in ("architect", "targets"):
            yield {"projects": {"a": {key: v}}}
            yield {"projects": {"a": {key: {"test": v}}}}
            yield {"projects": {"a": {key: {"test": {"options": v}}}}}
        yield {"jest": v, "mocha": v, "scripts": v, "dependencies": v, "rootDir": v}
        yield {"mocha": {"spec": v}, "jest": {"rootDir": v, "setupFiles": v}}


def test_every_config_reader_takes_any_json_shape(tmp_path):
    names = ["angular.json", "package.json", "jest.config.json", ".mocharc.json"]
    for data in _shapes():
        _source.cache_clear()
        for name in names:
            (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
        for name in names:
            _folder, exts, refs = runner_config._config_refs(name, tmp_path, set(names), names)
            assert refs <= set(names) and all(isinstance(e, str) for e in exts), data
            found, unsure = runner_config._config_patterns("jest", name, tmp_path, names)
            assert found <= set(names) and isinstance(unsure, bool), data
        assert all(isinstance(p, str) for p in runner_config._declared_packages(names, tmp_path))
        for key in runner_config._SETUP_KEYS:
            values, unsure = runner_config._JsConfig("jest.config.json", tmp_path).values(key)
            assert all(isinstance(v, str) for v in values), data
            assert isinstance(unsure, bool), data


def test_the_config_readers_of_the_shape_test_read_a_well_formed_one(tmp_path):
    names = ["package.json", "jest.config.json", "setup.js"]
    (tmp_path / "package.json").write_text('{"dependencies": {"left-pad": "1"}}', encoding="utf-8")
    config = '{"setupFiles": ["<rootDir>/setup.js"]}'
    (tmp_path / "jest.config.json").write_text(config, encoding="utf-8")
    (tmp_path / "setup.js").write_text("", encoding="utf-8")
    _source.cache_clear()
    assert "left-pad" in runner_config._declared_packages(names, tmp_path)
    assert (
        "setup.js" in runner_config._config_refs("jest.config.json", tmp_path, set(names), names)[2]
    )
    values = runner_config._JsConfig("jest.config.json", tmp_path).values("setupFiles")
    assert values == (["<rootDir>/setup.js"], False)


@pytest.mark.parametrize("value", ["5", "true", "{a = 1}"])
def test_pytest_settings_of_the_wrong_type(tmp_path, value):
    (tmp_path / "pytest.toml").write_text(f"[pytest]\naddopts = {value}\n", encoding="utf-8")
    assert list(runner_config._addopts(tmp_path, ["pytest.toml"])) == [("", [])]
    assert _ini_list(5) == ()


def test_secret_context_ends_at_the_next_assignment():
    php = "f($token = 'myToken1', $channel = 'channel12')"
    assert "channel12" in redact_content(php)[0]
    # control: the secret-named operand's own literal still goes
    assert "Zq8vN2kLp0x" not in redact_content("f($channel = 'a', $token = 'Zq8vN2kLp0x')")[0]
