"""Round 9: without go.mod, a Go standard-library import links no repo namesake."""

from repo2graph.graph import build


def test_go_stdlib_import_links_no_repo_folder_without_go_mod(tmp_path):
    (tmp_path / "internal/http").mkdir(parents=True)
    (tmp_path / "internal/json").mkdir()
    (tmp_path / "internal/http/s.go").write_text("package http\n", encoding="utf-8")
    (tmp_path / "internal/json/j.go").write_text("package json\n", encoding="utf-8")
    (tmp_path / "a.go").write_text(
        'package a\nimport (\n\t"net/http"\n\t"encoding/json"\n)\n', encoding="utf-8"
    )
    g = build(tmp_path, jobs=1)
    assert not [e for e in g.edges if e["type"] == "IMPORTS" and "internal/" in e["dst"]]
