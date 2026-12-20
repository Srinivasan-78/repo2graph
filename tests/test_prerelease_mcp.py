"""Auth throttling, node lookup and neighbour counts over MCP."""

from __future__ import annotations

import json
import sys

import pytest

import repo2graph.tasks as tasks
from repo2graph.mcp.retrieval import resolve_node
from repo2graph.mcp.schemas import ToolError
from repo2graph.mcp.tools import dispatch
from repo2graph.query import Index

FILES = {
    "src/b.py": "def save():\n    return 1\n",
    "src/bars.py": (
        "class BarFoo:\n    def run(self):\n        return 1\n\n\n"
        "class Outer:\n    class Inner:\n        def go(self):\n            return 2\n"
    ),
    "src/over.py": (
        "class Dup:\n    def twice(self):\n        return 1\n\n    def twice(self):\n        return 2\n"
    ),
    "chain.py": (
        "def last():\n    return 1\n\n\n"
        "def middle():\n    return last()\n\n\n"
        "def first():\n    return middle()\n"
    ),
    "wide.py": (
        "".join(f"def leaf{i}():\n    return {i}\n\n\n" for i in range(9))
        + "".join(f"def mid{i}():\n    return leaf{i}()\n\n\n" for i in range(9))
        + "def top():\n    return ["
        + ", ".join(f"mid{i}()" for i in range(9))
        + "]\n"
    ),
}


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    root = tmp_path_factory.mktemp("project")
    for name, text in FILES.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf8", newline="\n")
    tasks.build_index(root, root / ".r2g")
    return Index(root / ".r2g")


@pytest.mark.parametrize(
    "given", ["sym:src/a.py::save", "src/a.py::save", "a.py::save", "b.py::save"]
)
def test_a_symbol_of_another_file_is_only_suggested(index, given):
    found = resolve_node(index, given)
    assert isinstance(found, ToolError)
    assert "node not found" in found and "sym:src/b.py::save" in found


@pytest.mark.parametrize(
    "given", ["Foo.run", "Foo::run", "src/bars.py::Foo.run", "sym:src/bars.py::Foo.run"]
)
def test_a_class_name_is_matched_whole(index, given):
    found = resolve_node(index, given)
    assert isinstance(found, ToolError) and "sym:src/bars.py::BarFoo.run" in found


@pytest.mark.parametrize(
    "given, want",
    [
        ("save", "sym:src/b.py::save"),
        ("SAVE", "sym:src/b.py::save"),
        ("src/b.py::SAVE", "sym:src/b.py::save"),
        ("./src/b.py::save", "sym:src/b.py::save"),
        ("src\\b.py::save", "sym:src/b.py::save"),
        ("src/b.py", "file:src/b.py"),
        ("BarFoo.run", "sym:src/bars.py::BarFoo.run"),
        ("BarFoo::run", "sym:src/bars.py::BarFoo.run"),
        ("Inner.go", "sym:src/bars.py::Outer.Inner.go"),
        ("Outer.Inner::go", "sym:src/bars.py::Outer.Inner.go"),
        ("src/bars.py::Inner.go", "sym:src/bars.py::Outer.Inner.go"),
        ("Dup.twice", "sym:src/over.py::Dup.twice"),
        ("src/over.py::Dup.twice@L5", "sym:src/over.py::Dup.twice@L5"),
    ],
)
def test_names_still_find_their_symbol(index, given, want):
    found = resolve_node(index, given)
    assert not isinstance(found, ToolError) and found == want


def _neighbours(index, node_id, **args):
    reply = dispatch(index, "repo_neighbours", {"node_id": node_id, "format": "json", **args})
    return json.loads(reply)


def test_further_neighbours_count_when_direct_ones_fill_the_limit(index):
    # `first` is called by nobody: its file and `middle` are its direct neighbours.
    node = "sym:chain.py::first"
    full = _neighbours(index, node, hops=1, limit=2)
    assert {r["node_id"] for r in full["neighbours"]} == {"sym:chain.py::middle", "file:chain.py"}
    assert full["truncated"] is False and full["hops"] == 1
    assert _neighbours(index, node, hops=2, limit=2)["truncated"] is True
    assert _neighbours(index, node, hops=99, limit=2)["hops"] == 4  # the clamped budget
    page = _neighbours(index, node, hops=2, limit=1, cursor="")
    assert page["hops"] == 2 and page["next_cursor"]
    everything = _neighbours(index, node, hops=2, limit=4)
    assert "sym:chain.py::last" in {r["node_id"] for r in everything["neighbours"]}
    assert everything["truncated"] is False
    text = dispatch(index, "repo_neighbours", {"node_id": node, "hops": 2, "limit": 2})
    assert "... (truncated at 2 neighbours) In all: CALLS out 1" in text
    assert "further 2." in text


def test_every_further_neighbour_is_reached_or_reported(index):
    """More than the walk's usual six neighbours per node."""
    out = _neighbours(index, "sym:wide.py::top", hops=2, limit=50)
    names = {r["node_id"] for r in out["neighbours"]}
    assert {f"sym:wide.py::leaf{i}" for i in range(9)} <= names
    assert out["truncated"] is False
    assert _neighbours(index, "sym:wide.py::top", hops=2, limit=18)["truncated"] is True


def test_wrong_tokens_never_lock_out_the_right_one(index, monkeypatch, capsys):
    pytest.importorskip("mcp")  # the lookup and neighbour tests above need no MCP extra
    from starlette.testclient import TestClient

    from repo2graph.mcp.server import build_mcp_server, create_sse_app

    class Clock:
        now = 1000.0

        @classmethod
        def monotonic(cls):
            return cls.now

    monkeypatch.setattr(sys.modules[create_sse_app.__module__], "time", Clock)
    app = create_sse_app(build_mcp_server(index.dir), auth_token="right")
    client = TestClient(app)

    def send(token):
        return client.post("/messages?session_id=123", headers={"Authorization": f"Bearer {token}"})

    assert [send("wrong").status_code for _ in range(7)] == [401] * 5 + [429] * 2
    assert "5 wrong auth tokens" in capsys.readouterr().err
    assert 1 <= int(send("wrong").headers["retry-after"]) <= 61
    assert send("right").status_code not in (401, 429)
    # A neighbour's success gives whoever is guessing no fresh attempts.
    assert send("wrong").status_code == 429
    Clock.now += 60
    assert send("wrong").status_code == 401


def test_the_file_qualifier_is_applied_before_the_next_name_tier(tmp_path):
    """`a.py::save` reaches `a.py`'s `Save`, past the exact `save` in `b.py`."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text("def Save():\n    return 1\n", encoding="utf8")
    (root / "b.py").write_text("def save():\n    return 2\n", encoding="utf8")
    tasks.build_index(root, root / ".r2g")
    assert resolve_node(Index(root / ".r2g"), "a.py::save") == "sym:a.py::Save"


@pytest.mark.parametrize("kwargs", [{"cursor": ""}, {"budget_tokens": 100}])
def test_outline_rejects_paging_and_budget(index, kwargs):
    from repo2graph.mcp.retrieval import tool_repo_search

    result = tool_repo_search(index, "save", detail="outline", **kwargs)
    assert isinstance(result, ToolError)
    assert result == (
        "detail='outline' is one unpaged list of up to 20 locations: it takes no "
        "`cursor` or `budget_tokens`. Drop them, or use the default detail."
    )
    assert not isinstance(tool_repo_search(index, "save", detail="outline"), ToolError)
