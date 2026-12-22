"""A question naming `Class.method` ranks that definition above namesakes."""

from __future__ import annotations

from pathlib import Path


def test_exact_qualname_ranks_first(tmp_path: Path) -> None:
    from conftest import build_mini_index

    from repo2graph.query import Index

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "store.py").write_text(
        "class Store:\n    def pack(self, items):\n        return list(items)\n", encoding="utf8"
    )
    # A namesake whose body says "index" over and over, so BM25 alone prefers it.
    (repo / "other.py").write_text(
        "class Other:\n    def pack(self, index):\n"
        "        index = index or {}\n        return [index, index, index]\n",
        encoding="utf8",
    )
    idx = Index(build_mini_index(repo, tmp_path / "idx"))
    top = idx.retrieve("Store.pack index", k=3, hops=0)
    assert top[0]["qualname"] == "Store.pack", [c["qualname"] for c in top]
