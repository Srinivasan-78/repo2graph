"""Unit tests for the RAG & retrieval stack improvements."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

from repo2graph import answer, embed
from repo2graph.chunks import _markdown_sections
from repo2graph.mcp.retrieval import tool_repo_search
from repo2graph.query import Index, rrf_weights_for


def _make_index(tmp_path: Path, chunks: list[dict], nodes: list[dict] | None = None) -> Index:
    agent = tmp_path / "agent"
    agent.mkdir(parents=True, exist_ok=True)
    (agent / "chunks.jsonl").write_text(
        "\n".join(json.dumps(c) for c in chunks) + "\n", encoding="utf-8"
    )
    (agent / "nodes.jsonl").write_text(
        "\n".join(json.dumps(n) for n in (nodes or [])) + ("\n" if nodes else ""),
        encoding="utf-8",
    )
    (agent / "edges.jsonl").write_text("", encoding="utf-8")
    return Index(tmp_path)


def test_rrf_weights_for_shapes() -> None:
    assert rrf_weights_for("callers") == (2.0, 0.5)
    assert rrf_weights_for("callees") == (2.0, 0.5)
    assert rrf_weights_for("tests") == (2.0, 0.5)
    assert rrf_weights_for("trace") == (2.0, 0.5)
    assert rrf_weights_for("concept") == (1.0, 1.0)


def test_dense_independent_first_stage_rescues_bm25_miss(tmp_path: Path) -> None:
    chunks = [
        {
            "id": "c0",
            "node_id": "sym:a.py::alpha",
            "path": "a.py",
            "lang": "python",
            "name": "alpha",
            "start_line": 1,
            "end_line": 2,
            "text": "def alpha():\n    return 1",
        },
        {
            "id": "c1",
            "node_id": "sym:b.py::beta",
            "path": "b.py",
            "lang": "python",
            "name": "beta",
            "start_line": 1,
            "end_line": 2,
            "text": "def beta():\n    return 2",
        },
    ]
    idx = _make_index(tmp_path, chunks)
    # Query has zero lexical overlap with c1, but dense vector aligns with c1.
    vectors = {0: [1.0, 0.0], 1: [0.0, 1.0]}
    emb = Mock()
    emb.model_id = "mock-embed"
    emb.encode.return_value = [[0.0, 1.0]]
    ranked = idx.score_rrf("completely unrelated prose", vectors=vectors, embedder=emb)
    assert ranked
    assert ranked[0][1] == 1


def test_pack_context_filters_order_and_timings(tmp_path: Path) -> None:
    chunks = [
        {
            "id": "c0",
            "node_id": "sym:z.py::foo",
            "path": "z.py",
            "lang": "python",
            "name": "foo",
            "start_line": 1,
            "end_line": 2,
            "text": "def foo():\n    return 'token_auth'",
        },
        {
            "id": "c1",
            "node_id": "sym:a.ts::bar",
            "path": "src/a.ts",
            "lang": "typescript",
            "name": "bar",
            "start_line": 1,
            "end_line": 2,
            "text": "function bar() { return 'token_auth'; }",
        },
    ]
    nodes = [
        {"id": "sym:z.py::foo", "type": "symbol", "kind": "function", "path": "z.py"},
        {"id": "sym:a.ts::bar", "type": "symbol", "kind": "function", "path": "src/a.ts"},
    ]
    idx = _make_index(tmp_path, chunks, nodes)

    pack_ts = idx.pack_context(
        "token_auth", path_prefix="src/", lang="typescript", include_timings=True
    )
    assert len(pack_ts["chunks"]) == 1
    assert pack_ts["chunks"][0]["path"] == "src/a.ts"
    assert "timings" in pack_ts
    assert pack_ts["timings"]["total_ms"] >= 0.0

    # Relevance order keeps highest-scoring chunk first even if path sorts later.
    pack_rel = idx.pack_context("foo token_auth", order="relevance")
    assert pack_rel["chunks"][0]["path"] == "z.py"

    # MCP tool_repo_search forwards filters cleanly.
    res = tool_repo_search(idx, "token_auth", path_prefix="src/", lang="typescript")
    assert "src/a.ts" in res
    assert "z.py" not in res


def test_rerank_preserves_container_demotion(tmp_path: Path) -> None:
    big_class = "class AuthManager:\n" + "\n".join(f"    # doc line {i} auth" for i in range(80))
    chunks = [
        {
            "id": "c_cls",
            "node_id": "sym:auth.py::AuthManager",
            "type": "symbol",
            "kind": "class",
            "path": "auth.py",
            "lang": "python",
            "name": "AuthManager",
            "start_line": 1,
            "end_line": 81,
            "text": big_class,
        },
        {
            "id": "c_fn",
            "node_id": "sym:auth.py::verify_token",
            "type": "symbol",
            "kind": "function",
            "path": "auth.py",
            "lang": "python",
            "name": "verify_token",
            "start_line": 90,
            "end_line": 93,
            "text": "def verify_token(tok):\n    return tok == 'ok'",
        },
    ]
    idx = _make_index(tmp_path, chunks)
    reranker = Mock()
    reranker.model_id = "mock-rerank"
    # Cross-encoder scores the huge class slightly higher than the function.
    reranker.score.return_value = [0.9, 0.8]
    pack = idx.pack_context("auth verify_token", rerank=reranker, order="relevance")
    assert pack["chunks"][0]["name"] == "verify_token"


def test_markdown_sections_split_headings() -> None:
    lines = [
        "# Title",
        "Intro text",
        "## Setup",
        "```bash",
        "# not a heading",
        "echo hi",
        "```",
        "## Usage",
        "Run it.",
    ]
    secs = _markdown_sections(lines)
    assert len(secs) == 3
    assert secs[0][0] == "Title"
    assert secs[1][0] == "Title > Setup"
    assert secs[2][0] == "Title > Usage"


def test_embed_compact_view_int8_and_matryoshka(tmp_path: Path) -> None:
    chunk = {
        "id": "c1",
        "text": "# file: a.py\n# function: f\n" + "\n".join(f"line_{i} = {i}" for i in range(40)),
    }
    compact = embed.embed_text(chunk, view="compact", compact_body_lines=5)
    assert "line_4 = 4" in compact
    assert "line_5 = 5" not in compact

    emb = Mock()
    emb.model_id = "mock-mrl"
    emb.encode.return_value = [[3.0, 4.0, 0.0, 0.0]]
    vecs = embed.build_vectors([chunk], emb, view="compact", dim_truncate=2)
    assert len(vecs["c1"]) == 2
    assert abs(vecs["c1"][0] - 0.6) < 1e-6
    assert abs(vecs["c1"][1] - 0.8) < 1e-6

    npy = tmp_path / "vectors.npy"
    embed.write_vectors(
        npy,
        vecs,
        "mock-mrl",
        2,
        ["c1"],
        [embed.text_hash(chunk, view="compact")],
        quantization="int8",
        embed_view="compact",
    )
    loaded, meta = embed.load_vectors(npy)
    assert meta["quantization"] == "int8"
    assert meta["embed_view"] == "compact"
    assert abs(loaded["c1"][0] - 0.6) < 0.02
    assert abs(loaded["c1"][1] - 0.8) < 0.02


def test_query_embedding_lru_cache(tmp_path: Path) -> None:
    chunks = [
        {
            "id": "c0",
            "node_id": "sym:a.py::f",
            "path": "a.py",
            "name": "f",
            "start_line": 1,
            "end_line": 1,
            "text": "def f(): pass",
        }
    ]
    idx = _make_index(tmp_path, chunks)
    emb = Mock()
    emb.model_id = "mock-cache"
    emb.encode.return_value = [[1.0, 0.0]]
    idx.score_rrf("f", vectors={0: [1.0, 0.0]}, embedder=emb)
    idx.score_rrf("f", vectors={0: [1.0, 0.0]}, embedder=emb)
    assert emb.encode.call_count == 1


def test_hyde_and_grounding_fallback(monkeypatch) -> None:
    monkeypatch.setattr(answer, "_complete_prompt", lambda *a, **kw: "def verify(): return True")
    assert answer.hyde_query("how does verify work") == "def verify(): return True"

    monkeypatch.setattr(answer, "_complete_prompt", lambda *a, **kw: "Grounding check: PASS")
    res = answer.verify_grounding("Claim [a.py:1-2]", {"markdown": "### [cite: a.py:1-2]\ncode"})
    assert res == "Grounding check: PASS"
