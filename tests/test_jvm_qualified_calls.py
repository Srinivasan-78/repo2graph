"""Java/Kotlin/C# calls: a named type, a static import and an untyped receiver bind no namesake."""

from __future__ import annotations

import json
from pathlib import Path

from repo2graph.cli import main


def _edges(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, str, str, float]]:
    repo = tmp_path / "repo"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out), "--jobs", "1"]) == 0
    rows = (out / "agent" / "edges.jsonl").read_text().splitlines()
    return [
        (e["type"], e["src"].removeprefix("sym:"), e["dst"].removeprefix("sym:"), e["confidence"])
        for e in map(json.loads, rows)
        if e["type"] in ("CALLS", "CALLS_EXTERNAL", "INHERITS")
    ]


def test_type_qualifier_beats_same_class(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "Response.java": "class Response { static Response success(int c) { return null; } }",
            "ResponseTest.java": "class ResponseTest {\n"
            "  void t() { Response.success(1); Missing.go(); }\n"
            "  Response success() { return null; }\n}",
        },
    )
    assert (
        "CALLS",
        "ResponseTest.java::ResponseTest.t",
        "Response.java::Response.success",
        1.0,
    ) in edges
    assert not any(d.endswith("ResponseTest.success") for _, _, d, _ in edges)


def test_type_without_member_is_external(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "Net.java": "class Net { static Net make() { return null; } }",
            "T.java": "class T { void t() { Net.create(); } void create() {} }",
        },
    )
    assert not any(t == "CALLS" and d.endswith("T.create") for t, _, d, _ in edges)


def test_csharp_bcl_type_is_external(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "Outcome.cs": "class Outcome { public static Outcome FromResult(int x) { return null; } }",
            "U.cs": "class U { void M() { Task.FromResult(1); } }",
        },
    )
    assert not any(d.endswith("Outcome.FromResult") for _, _, d, _ in edges)


def test_static_import_of_external_package_is_external(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "Subject.java": "class Subject { static Subject assertThat(int x) { return null; } }",
            "T.java": "import static com.google.common.truth.Truth.assertThat;\n"
            "class T { void t() { assertThat(1); } }",
        },
    )
    assert ("CALLS_EXTERNAL", "T.java::T.t", "external:assertThat", 1.0) in edges
    assert not any(d.endswith("Subject.assertThat") for _, _, d, _ in edges)


def test_untyped_receiver_same_directory_method_is_a_guess(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "A.kt": "class A { fun use(c: Client) { c.newBuilder() } }",
            "B.kt": "class B { fun newBuilder() {} }",
        },
    )
    (conf,) = [c for t, _, d, c in edges if t == "CALLS" and d.endswith("B.newBuilder")]
    assert conf < 1.0


def test_class_never_inherits_itself(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "a/HttpException.java": "class HttpException extends RuntimeException {}",
            "b/HttpException.java": "class HttpException extends a.HttpException {}",
        },
    )
    assert all(s != d for t, s, d, _ in edges if t == "INHERITS")


def test_untyped_receiver_lone_repo_method_is_a_guess(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "S.kt": "class S { fun init(k: Int) {} }",
            "A.kt": "class A { fun use(f: Factory) { f.init(1) } }",
        },
    )
    (conf,) = [c for t, _, d, c in edges if t == "CALLS" and d.endswith("S.init")]
    assert conf < 1.0


def test_java_inherited_static_call_through_a_subclass_name(tmp_path):
    from repo2graph.graph import build

    (tmp_path / "Parent.java").write_text("class Parent { static int make() { return 1; } }\n")
    (tmp_path / "Child.java").write_text("class Child extends Parent { }\n")
    (tmp_path / "Use.java").write_text("class Use { int f() { return Child.make(); } }\n")
    g = build(tmp_path)
    dsts = {e["dst"] for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:Use.java::Use.f"}
    assert dsts == {"sym:Parent.java::Parent.make"}
