"""Round 10: PHP aliased bases off PSR-4 roots, Rust sibling impls, Go without go.mod."""

from repo2graph.graph import build


def _write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _calls(root):
    g = build(root, jobs=1)
    return {
        (e["src"].split("::")[1], e["dst"].split("::", 1)[1]): e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS"
    }


def _php(namespace):
    return {
        "src/Model.php": f"<?php\nnamespace {namespace};\nclass Model {{ public function save() {{}} }}\n",
        "src/User.php": "<?php\nnamespace Acme\\Lib\\Auth;\n"
        "use Acme\\Lib\\Model as BaseModel;\n"
        "class User extends BaseModel { public function go() { $this->save(); } }\n",
    }


def test_php_aliased_base_is_found_by_its_declared_namespace(tmp_path):
    _write(tmp_path, _php("Acme\\Lib"))
    assert _calls(tmp_path)[("User.go", "Model.save")] == 1.0


def test_php_aliased_base_of_another_namespace_stays_external(tmp_path):
    _write(tmp_path, _php("App\\Models"))
    assert _calls(tmp_path)[("User.go", "Model.save")] == 0.5


_GREET = "pub trait Greet { fn hello(&self) {} }\n"
_DISPLAY = (
    "impl std::fmt::Display for Foo {\n"
    "    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result { self.hello(); Ok(()) }\n"
    "}\n"
)


def test_rust_default_method_of_another_impl_of_the_type(tmp_path):
    src = "pub struct Foo;\n" + _GREET + "impl Greet for Foo {}\n" + _DISPLAY
    _write(tmp_path, {"src/lib.rs": src})
    assert _calls(tmp_path)[("Foo.fmt", "Greet.hello")] == 1.0


def test_rust_namesake_types_impl_is_not_borrowed(tmp_path):
    _write(
        tmp_path,
        {
            "src/a.rs": "pub struct Foo;\nuse crate::g::Greet;\nimpl Greet for Foo {}\n",
            "src/b.rs": "pub struct Foo;\n" + _DISPLAY,
            "src/g.rs": _GREET,
        },
    )
    assert _calls(tmp_path).get(("Foo.fmt", "Greet.hello"), 0.0) < 1.0


_GO = {
    "util/u.go": "package util\n\nfunc Do() int { return 1 }\n",
    "app/a.go": 'package app\n\nimport "myproj/util"\n\nfunc Run() int { return util.Do() }\n',
    "app/a_test.go": 'package app\n\nimport "testing"\n\nfunc TestRun(t *testing.T) { Run() }\n',
}


def test_go_in_repo_dotless_import_without_go_mod(tmp_path):
    _write(tmp_path, _GO)
    g = build(tmp_path, jobs=1)
    assert [e for e in g.edges if e["type"] == "IMPORTS" and e["dst"] == "file:util/u.go"]
    assert _calls(tmp_path)[("Run", "Do")] == 1.0
