"""Regression tests for the retrieval findings of the first-time-user pass.

Values are hand-derived from the fixtures written here, never from what the
code under test computed (CONTRIBUTING.md).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo2graph import embed
from repo2graph.cli import main
from repo2graph.demo import _brief, _format_callers
from repo2graph.explain import explain_retrieval
from repo2graph.query import Index


def _make_index(tmp_path: Path, chunks: list[dict]) -> Index:
    agent = tmp_path / "agent"
    agent.mkdir(parents=True, exist_ok=True)
    (agent / "chunks.jsonl").write_text(
        "\n".join(json.dumps(c) for c in chunks) + "\n", encoding="utf-8"
    )
    (agent / "nodes.jsonl").write_text("", encoding="utf-8")
    (agent / "edges.jsonl").write_text("", encoding="utf-8")
    return Index(tmp_path)


def _chunk(cid: str, path: str, name: str, line: int, text: str) -> dict:
    return {
        "id": cid,
        "node_id": f"sym:{path}::{name}",
        "type": "symbol",
        "kind": "function",
        "path": path,
        "lang": "python",
        "name": name,
        "qualname": name,
        "start_line": line,
        "end_line": line + 1,
        "text": text,
    }


def test_pack_leads_with_the_best_match_not_the_first_path(tmp_path: Path) -> None:
    """#7: blocks were sorted by path, so `a.py` led a pack whose answer is in `z.py`."""
    idx = _make_index(
        tmp_path,
        [
            _chunk("a1", "a.py", "noise_one", 1, "def noise_one():\n    return 'ledger'"),
            _chunk("a2", "a.py", "noise_two", 9, "def noise_two():\n    return 'ledger'"),
            _chunk(
                "z1",
                "z.py",
                "reconcile_ledger",
                5,
                "def reconcile_ledger():\n    return 'reconcile ledger reconcile ledger'",
            ),
        ],
    )
    pack = idx.pack_context("reconcile ledger")
    paths = [c["path"] for c in pack["chunks"]]
    assert paths[0] == "z.py"
    # Still grouped by file, in line order within it.
    assert [c["start_line"] for c in pack["chunks"] if c["path"] == "a.py"] == [1, 9]
    assert paths == sorted(paths, key=lambda p: p != "z.py")


def test_demo_preview_shows_the_best_seed_not_the_first_block() -> None:
    """#7: the demo previewed `app/auth.py:1-10` for questions it did not answer."""
    first = {**_chunk("c1", "app/auth.py", "auth", 1, "AUTH"), "why": "seed", "score": 1.0}
    best = {**_chunk("c2", "app/store.py", "insert", 19, "INSERT"), "why": "seed", "score": 9.0}
    pack = {"used_chars": 10, "chunks": [first, best], "seeds": [first, best]}
    out = _brief(pack)
    assert "[cite: app/store.py:19-20]" in out
    assert "| INSERT" in out
    assert "| AUTH" not in out


def test_untyped_receiver_caller_is_not_described_as_a_shared_name() -> None:
    """#9: a 0.20 edge was explained as "name shared by 2 symbols" (that would be 1/2).

    It is an untyped-receiver guess, priced at 0.2/n by graph.py.
    """
    edge = {
        "src": "sym:app/service.py::OrderService.place_order",
        "confidence": 0.2,
        "ambiguous": True,
        "candidate_count": 2,
        "untyped_receiver": True,
        "evidence": {"path": "app/service.py", "line": 34},
    }
    out = _format_callers([edge])
    assert "untyped receiver" in out
    assert "name shared by" not in out
    # A genuinely shared name keeps its note.
    shared = {**edge, "untyped_receiver": False, "confidence": 0.5}
    assert "name shared by 2 symbols" in _format_callers([shared])


def test_make_embedder_follows_the_backend_recorded_in_the_index(monkeypatch) -> None:
    """#22: `rag --vectors` on a static-embedded index asked for the `rag` extra."""
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(embed, "static_embedder", lambda name=None: calls.append(("static", name)))
    monkeypatch.setattr(embed, "default_embedder", lambda name=None: calls.append(("st", name)))

    embed.make_embedder(recorded="static:minishlab/potion-base-8M")
    # The index picks the backend, never the model: it is untrusted input.
    assert calls == [("static", None)]

    calls.clear()
    embed.make_embedder(recorded="evil/model-to-download")
    assert calls == [("st", None)]

    # An explicit choice still wins over what the index recorded.
    calls.clear()
    embed.make_embedder(backend="sentence-transformers", recorded="static:x/y")
    assert calls == [("st", None)]

    # A sidecar's model id is untrusted: a non-string one is ignored, not a crash.
    calls.clear()
    embed.make_embedder(recorded=123)
    assert calls == [("st", None)]


_API_PY = """\
from fastapi import FastAPI, Depends

app = FastAPI()


def get_db():
    return {"users": {}}


@app.get("/users/{uid}")
def read_user(uid: int, db=Depends(get_db)):
    return db["users"].get(uid)


@app.post("/users")
def create_user(name: str, db=Depends(get_db)):
    db["users"][name] = name
    return name
"""


@pytest.fixture(scope="module")
def route_index(tmp_path_factory) -> Path:
    repo = tmp_path_factory.mktemp("routes")
    (repo / "api.py").write_text(_API_PY, encoding="utf8")
    out = repo / ".r2g"
    assert main(["build", str(repo), "-o", str(out), "--framework-edges"]) == 0
    return out


def test_a_route_in_the_question_surfaces_its_handler(route_index: Path) -> None:
    """#13: `rag "GET /users/{uid}"` never named the route or its handler."""
    idx = Index(route_index)
    assert idx.route_handlers("GET /users/{uid}") == {"sym:api.py::read_user": "GET /users/{uid}"}
    # No method: every method's route at that path; trailing punctuation dropped.
    assert idx.route_handlers("what serves /users?") == {"sym:api.py::create_user": "POST /users"}
    assert idx.route_handlers("GET /nowhere") == {}
    assert idx.route_handlers("/users") == {"sym:api.py::create_user": "POST /users"}

    pack = idx.pack_context("GET /users/{uid}")
    seed = next(c for c in pack["seeds"] if c["node_id"] == "sym:api.py::read_user")
    assert seed["route"] == "GET /users/{uid}"
    assert "`read_user` [handles GET /users/{uid}]" in pack["markdown"]
    # Ranked first by score(), so `query` gets it too.
    top = idx.chunks[idx.score("POST /users")[0][1]]
    assert top["node_id"] == "sym:api.py::create_user"


def test_explain_retrieval_lists_only_the_terms_that_are_scored(route_index: Path) -> None:
    """#5: explain showed "where"/"is" as scored terms; score() drops the question frame."""
    data = explain_retrieval(route_index, "where is the user database read")
    assert "where" not in data["query_tokens"]
    assert "is" not in data["query_tokens"]
    assert {"user", "database", "read"} <= set(data["query_tokens"])


def test_a_plain_word_naming_a_test_fixture_gets_no_identifier_boost(tmp_path: Path) -> None:
    """#5: "where is the BM25 index built" ranked pytest fixtures named `built` first."""
    from repo2graph.query import IDENT_BOOST

    def top_score(path: str, query: str) -> float:
        text = "def built():\n    return index"
        idx = _make_index(tmp_path / path.replace("/", "_"), [_chunk("c", path, "built", 1, text)])
        return idx.score(query)[0][0]

    q = "where is the index built"
    assert top_score("pkg/fixtures.py", q) == pytest.approx(
        top_score("tests/test_x.py", q) * IDENT_BOOST
    )
    # Asked about tests, the fixture keeps the boost.
    q = "which tests use the index built"
    assert top_score("tests/test_y.py", q) == pytest.approx(top_score("pkg/other.py", q))


def test_the_fill_spends_no_budget_on_tests(tmp_path: Path) -> None:
    """#6: test bodies took half of a pack's fill for a question not about tests."""
    chunks = [
        _chunk(f"s{n}", f"pkg/m{n}.py", f"redact_{n}", 1, "def f():\n    redact()")
        for n in range(3)
    ]
    chunks += [
        _chunk(f"t{n}", f"tests/test_{n}.py", f"test_redact_{n}", 1, "def t():\n    redact()")
        for n in range(20)
    ]
    idx = _make_index(tmp_path, chunks)
    pack = idx.pack_context("how is redact done")
    fill = [c for c in pack["chunks"] if c["path"].startswith("tests/")]
    assert len(fill) <= 8  # at most the primary seeds; none from the fill
    assert {c["path"] for c in pack["chunks"]} >= {f"pkg/m{n}.py" for n in range(3)}


def test_a_trace_question_walks_callees_first() -> None:
    """#8: demo question 5 lost `OrderService.place_order` to callers of its seeds."""
    from repo2graph.demo import DEMO_BUDGET_CHARS, DEMO_HOPS, DEMO_K, run_demo
    from repo2graph.query import CALLEE_EDGE_DIRS, classify_query, edge_dirs_for

    q5 = "Trace an order request from route to persistence."
    assert classify_query(q5) == "trace"
    assert edge_dirs_for("trace") is CALLEE_EDGE_DIRS
    assert (DEMO_K, DEMO_HOPS, DEMO_BUDGET_CHARS) == (8, 1, 6000)
    lines: list[str] = []
    run_demo(emit=lines.append)
    q5_out = "\n".join(lines).split("--- 5/5")[1]
    assert "OrderService.place_order       CALLS out of create_order" in q5_out
