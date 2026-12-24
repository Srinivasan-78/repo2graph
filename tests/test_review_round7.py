"""Calls the stricter resolution rules must keep (or drop) — review round 7."""

from repo2graph.graph import build


def _calls(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    g = build(tmp_path)
    return {(e["src"], e["dst"]) for e in g.edges if e["type"] == "CALLS"}


def test_java_static_import_of_a_repo_method_binds(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "p/Util.java": "package p;\nclass Util {\n  static int helper() { return 1; }\n}\n",
            "q/User.java": "package q;\nimport static p.Util.helper;\n"
            "class User {\n  int a() { return helper(); }\n}\n",
        },
    )
    assert ("sym:q/User.java::User.a", "sym:p/Util.java::Util.helper") in calls


def test_java_own_method_shadows_an_external_static_import(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "T.java": "import static org.junit.Assert.assertEquals;\nclass T {\n"
            "  void assertEquals(int a, int b) {}\n  void t() { assertEquals(1, 1); }\n}\n"
        },
    )
    assert ("sym:T.java::T.t", "sym:T.java::T.assertEquals") in calls


def test_rust_alias_falls_back_and_std_path_stays_external(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "lib.rs": "mod w;\nuse crate::w::Walker as W2;\n"
            'fn a() { W2::new(); }\nfn b() { std::fs::File::open("x"); }\n',
            "w.rs": "pub struct Walker;\nimpl Walker { pub fn new() -> Walker { Walker } }\n"
            "pub struct File;\nimpl File { pub fn open(p: &str) {} }\n",
        },
    )
    assert ("sym:lib.rs::a", "sym:w.rs::Walker.new") in calls
    assert not [c for c in calls if c[0] == "sym:lib.rs::b"]


def test_java_inherited_static_call_through_an_unresolved_base_falls_back(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Base.java": "public class Base {\n  public static int make() { return 1; }\n}\n",
            "Child.java": "public class Child extends Base {\n}\n",
            "Use.java": "class Use {\n  int f() { return Child.make(); }\n}\n",
        },
    )
    assert ("sym:Use.java::Use.f", "sym:Base.java::Base.make") in calls


def test_csharp_inherited_pascal_case_member_receiver_still_binds(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "Ctx.cs": "class Ctx { public void Run() {} }\n",
            "B.cs": "class B { protected Ctx Context { get; } }\n",
            "D.cs": "class D : B { void F() { Context.Run(); } }\n",
        },
    )
    assert ("sym:D.cs::D.F", "sym:Ctx.cs::Ctx.Run") in calls


def test_attribute_call_with_only_nested_namesakes_stays_unique(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "app.py": "class Flask:\n    def before_request(self, f):\n        return f\n",
            "test_a.py": "def test_x(app):\n    @app.before_request\n    def before_request():\n"
            "        pass\n    app.before_request(1)\n",
        },
    )
    assert ("sym:test_a.py::test_x", "sym:app.py::Flask.before_request") in calls


def test_a_receiver_declared_or_built_with_a_type_is_no_guess(tmp_path):
    from repo2graph.graph import build

    for name, text in {
        "src/status.ts": "export class ParseStatus {\n  dirty() {}\n}\n",
        "src/other.ts": "export class Other {\n  dirty() {}\n}\n",
        "src/use.ts": "import { ParseStatus } from './status';\nexport function f() {\n"
        "  const status = new ParseStatus();\n  status.dirty();\n}\n",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    g = build(tmp_path)
    e = [x for x in g.edges if x["type"] == "CALLS" and x["src"] == "sym:src/use.ts::f"]
    sure = {x["dst"] for x in e if x["confidence"] == 1.0}
    assert "sym:src/status.ts::ParseStatus.dirty" in sure
    assert "sym:src/other.ts::Other.dirty" not in sure


def test_rust_std_module_path_and_same_file_type(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "lib.rs": "mod a;\nuse std::io;\nstruct Error;\nimpl Error { fn new() -> Error { Error } }\n"
            "struct Config;\nimpl Config { fn default() -> Config { Config } }\n"
            "fn f() { io::Error::new(); Config::default(); }\n",
            "a.rs": "pub struct Config;\nimpl Config { pub fn default() -> Config { Config } }\n",
        },
    )
    out = {d for s, d in calls if s == "sym:lib.rs::f"}
    assert out == {"sym:lib.rs::Config.default"}


def test_affected_tests_from_a_stale_index_is_marked_truncated(tmp_path, capsys):
    import json
    import subprocess

    from repo2graph.cli import main

    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "m.py").write_text("def f():\n    return 1\n")
    (repo / "tests" / "test_m.py").write_text("from m import f\n\ndef test_f():\n    assert f()\n")
    for cmd in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
    ):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    main(["build", str(repo), "-o", str(repo / ".r2g")])
    (repo / "m.py").write_text("def f():\n    return 2\n\n\ndef g():\n    return 3\n")
    capsys.readouterr()
    main(
        [
            "diff",
            "-r",
            str(repo),
            "-o",
            str(repo / ".r2g"),
            "--base-commit",
            "HEAD",
            "--affected-tests",
            "--format",
            "json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert out["truncated"] is True and "older than the working tree" in out["incomplete_reason"]


def test_builtin_named_member_calls_are_no_confident_repo_calls(tmp_path):
    from repo2graph.graph import build

    for name, text in {
        "src/runtime.js": "export function get(k) {\n  return k;\n}\nexport function other() {}\n",
        "src/builders.js": "export function call(f) {\n  return f;\n}\n",
        "src/context.js": "import { other } from './runtime.js';\nconst m = new Map();\n"
        "export function read(key) {\n  other();\n  Object.prototype.hasOwnProperty.call(m, key);\n"
        "  return m.get(key);\n}\n",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    g = build(tmp_path)
    sure = {
        e["dst"]
        for e in g.edges
        if e["type"] == "CALLS"
        and e["src"] == "sym:src/context.js::read"
        and e["confidence"] == 1.0
    }
    assert sure == {"sym:src/runtime.js::other"}
