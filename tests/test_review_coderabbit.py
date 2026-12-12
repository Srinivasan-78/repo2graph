"""Regressions for the findings of the pre-release CodeRabbit review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo2graph import demo, graphdiff
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.parse import BuildConfig, component_script
from repo2graph.query import Index, read_bm25


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf8", newline="\n")
    return root


def _routes(g, path: str) -> set[str]:
    return {
        e["dst"] for e in g.edges if e["type"] == "ROUTES_TO" and e["src"].startswith(f"sym:{path}")
    }


DJANGO = {
    "urls.py": (
        "from django.urls import path\nfrom views import with_slash, without_slash\n\n"
        'urlpatterns = [path("items", without_slash), path("items/", with_slash)]\n'
    ),
    "views.py": "def with_slash(request): pass\n\n\ndef without_slash(request): pass\n",
}


def test_django_routes_keep_a_declared_trailing_slash(tmp_path):
    g = build(_write(tmp_path, DJANGO), jobs=1, config=BuildConfig(framework_edges=True))
    ids = {e["dst"] for e in g.edges if e["type"] == "ROUTES_TO"}
    assert len(ids) == 2, ids  # `items` and `items/` are two routes


FASTAPI = {
    "app.py": (
        "from fastapi import APIRouter\n\nrouter = APIRouter(prefix='/public')\n\n\n"
        "@router.get('/items')\ndef public_items(): pass\n\n\n"
        "def make():\n    router = APIRouter(prefix='/private')\n\n"
        "    @router.get('/items')\n    def private_items(): pass\n\n    return router\n"
    )
}


def test_a_router_rebound_in_a_nested_scope_gets_no_module_prefix(tmp_path):
    g = build(_write(tmp_path, FASTAPI), jobs=1, config=BuildConfig(framework_edges=True))
    assert not any("/public/items" in r for r in _routes(g, "app.py::make"))


def test_a_deleted_test_file_is_impact_but_not_a_test_to_run():
    diff = (
        "diff --git a/tests/test old.py b/tests/test old.py\ndeleted file mode 100644\n"
        "--- a/tests/test old.py\t\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-x\n-y\n-z\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert dict(spans) == {"tests/test old.py": [(0, 0)]}
    assert spans.deleted == {"tests/test old.py"}


def test_the_demo_refuses_an_index_dir_holding_other_files(tmp_path):
    out = tmp_path / ".r2g"
    (out / "human").mkdir(parents=True)
    (out / "notes.txt").write_text("keep me", encoding="utf8")
    with pytest.raises(FileExistsError, match=r"notes.txt"):
        demo._check_demo_index_dir(tmp_path)
    (out / "notes.txt").unlink()
    demo._check_demo_index_dir(tmp_path)  # an index alone is fine


@pytest.fixture
def bm25_index(tmp_path):
    root = _write(tmp_path / "src", {"m.py": "def alpha():\n    return 1\n"})
    g = build(root, jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    return out


@pytest.mark.parametrize(
    "mangle",
    [
        lambda meta, post: post.__setitem__(
            0, {"t": "alpha", "p": [[9, 1]]}
        ),  # past the last chunk
        lambda meta, post: post.__setitem__(0, {"t": "alpha", "p": [[0, 0]]}),  # a zero count
        lambda meta, post: meta.__setitem__("lengths", [None] * len(meta["lengths"])),
        lambda meta, post: meta.__setitem__("avgdl", None),
    ],
)
def test_malformed_bm25_data_is_rejected_by_the_shared_reader(bm25_index, mangle):
    meta_p, post_p = bm25_index / "agent" / "bm25.meta.json", bm25_index / "agent" / "bm25.jsonl"
    meta = json.loads(meta_p.read_text(encoding="utf8"))
    postings = [json.loads(ln) for ln in post_p.read_text(encoding="utf8").splitlines() if ln]
    ids = meta["chunk_ids"]
    assert read_bm25(bm25_index, ids) is not None
    mangle(meta, postings)
    meta_p.write_text(json.dumps(meta), encoding="utf8")
    post_p.write_text("".join(json.dumps(p) + "\n" for p in postings), encoding="utf8")
    assert read_bm25(bm25_index, ids) is None
    assert Index(bm25_index).pack_context("alpha")["chunks"]  # rebuilt from the chunks, not crashed


def test_a_closing_script_tag_spelling_script_does_not_open_a_block():
    raw = b'<script>one()</script x="<script>">\n<p>markup</p>\n<script>two()</script>\n'
    _lang, code = component_script(raw)
    assert b"markup" not in code and b"one()" in code and b"two()" in code
    assert code.count(b"\n") == raw.count(b"\n")  # line numbers are preserved
