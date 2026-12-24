"""Regressions from the first-time-user test: local-binding calls, route citations,
test entry points and method kinds."""

from pathlib import Path

from repo2graph.chunks import build_chunks
from repo2graph.edgemeta import describe
from repo2graph.graph import build
from repo2graph.parse import BuildConfig


def _calls(g, src):
    return {e["dst"]: e for e in g.edges if e["src"] == src and e["type"].startswith("CALLS")}


def test_call_through_a_local_binding_never_resolves_to_a_sibling_module(tmp_path: Path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "config.py").write_text("def render(x):\n    return x\n", encoding="utf8")
    (pkg / "native.py").write_text(
        "def _native(n):\n    return None\n\n"
        "def assigned(chunks):\n    render = _native('x')\n    return render(chunks)\n\n"
        "def param(render):\n    return render(1)\n\n"
        "def loop(xs):\n    for render in xs:\n        render()\n\n"
        "def outer():\n    def inner():\n        return 1\n    return inner()\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    for fn in ("assigned", "param", "loop"):
        assert "sym:pkg/config.py::render" not in _calls(g, f"sym:pkg/native.py::{fn}"), fn
    # A nested `def` is a local binding too, and still resolves to itself.
    assert "sym:pkg/native.py::outer.inner" in _calls(g, "sym:pkg/native.py::outer")


def test_scope_pick_among_several_candidates_is_not_called_unambiguous():
    picked = {"confidence": 1.0, "candidate_count": 6, "resolution_kind": "same_file"}
    assert "unambiguous" not in describe(picked)
    assert "6 same-named" in describe(picked)
    assert "unambiguous" in describe({"confidence": 1.0, "candidate_count": 1})


def test_route_node_has_a_location_and_decorators_are_not_calls(tmp_path: Path):
    (tmp_path / "api.py").write_text(
        "from fastapi import FastAPI\n\napp = FastAPI()\n\n\n"
        "def load(uid):\n    return uid\n\n"
        "@app.get('/users/{uid}')\ndef get_user(uid: int):\n    return load(uid)\n",
        encoding="utf8",
    )
    g = build(tmp_path, config=BuildConfig(framework_edges=True))
    route = g.nodes["route:GET /users/{uid}"]
    assert (route["path"], route["start_line"], route["end_line"]) == ("api.py", 9, 9)
    handler = g.nodes["sym:api.py::get_user"]
    # The span stays the def: the route reaches the reader as `[handles ...]` instead.
    assert (handler["start_line"], handler["end_line"]) == (10, 11)
    chunk = next(c for c in build_chunks(g) if c.get("name") == "get_user")
    assert "# decorated by: get" in chunk["text"]
    assert "outside the repo" not in chunk["text"]  # `get` is not a call the body makes


def test_tests_and_fixtures_are_not_entry_points(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "app.py").write_text("def main():\n    return 1\n", encoding="utf8")
    (tmp_path / "tests" / "test_app.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef built():\n    return 1\n\n"
        "def test_main(built):\n    assert built\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    roots = {nid for nid, n in g.nodes.items() if n.get("entrypoint")}
    assert roots == {"sym:app.py::main"}
    assert g.stats["entrypoints"] == 1


def test_a_function_defined_in_a_class_is_kind_method_everywhere(tmp_path: Path):
    (tmp_path / "a.py").write_text(
        "class A:\n    def m(self):\n        def inner():\n            return 1\n"
        "        return inner()\n\ndef f():\n    return 1\n",
        encoding="utf8",
    )
    (tmp_path / "b.ts").write_text("class B {\n  m(): number { return 1; }\n}\n", encoding="utf8")
    g = build(tmp_path)
    assert g.nodes["sym:a.py::A.m"]["kind"] == "method"
    assert g.nodes["sym:b.ts::B.m"]["kind"] == "method"
    assert g.nodes["sym:a.py::f"]["kind"] == "function"
    assert g.nodes["sym:a.py::A.m.inner"]["kind"] == "function"  # nested in a method, not a type


def test_a_decorator_argument_string_does_not_name_the_call(tmp_path):
    """`@m.parametrize(.."a@b.com")` is a call to `parametrize`, not to `com")...`."""
    from repo2graph.graph import build

    (tmp_path / "t.py").write_text(
        "import pytest\n\n\n"
        '@pytest.mark.parametrize(\n    "x",\n    ["me@example.com"],\n)\n'
        "def test_x(x):\n    pass\n",
        encoding="utf-8",
    )
    g = build(tmp_path)
    names = {n.get("name", "") for n in g.nodes.values()}
    assert "parametrize" in names
    assert not any("\n" in name or '"' in name for name in names)


def test_a_typed_module_level_arrow_function_is_still_called(tmp_path):
    from repo2graph.graph import build

    (tmp_path / "r.ts").write_text(
        "type Render = () => number;\nconst render: Render = () => 1;\n"
        "function caller() { return render(); }\n",
        encoding="utf-8",
    )
    g = build(tmp_path)
    assert any(
        e["type"] == "CALLS" and e["src"].endswith("::caller") and e["dst"].endswith("::render")
        for e in g.edges
    )
