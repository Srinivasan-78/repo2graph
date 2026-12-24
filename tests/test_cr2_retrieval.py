"""Regression tests for the second review round's retrieval findings (RT-1..RT-5)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repo2graph.cli import main
from repo2graph.query import TOKEN_RE, Index, tokenize


def _index(tmp_path: Path, files: dict[str, str]) -> Path:
    src, out = tmp_path / "src", tmp_path / "idx"
    src.mkdir()
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf8", newline="\n")
    assert main(["build", str(src), "-o", str(out)]) in (0, None)
    return out


def test_rt1_named_constant_and_class_escape_the_container_penalty(tmp_path):
    filler = "".join(f"# note {i}: seeds and defaults explained at length\n" for i in range(40))
    methods = "".join(f"    attr_{i} = 'a long class attribute value {i}'\n" for i in range(40))
    out = _index(
        tmp_path,
        {"conf.py": f"{filler}DEFAULT_SEEDS = 8\n\n\nclass Widget:\n{methods}"},
    )
    idx = Index(out)
    for query, start in (
        ("where is DEFAULT_SEEDS defined", "DEFAULT_SEEDS"),
        ("where is class Widget defined", "Widget"),
    ):
        chunk = next(c for c in idx.chunks if start in c["text"].split("\n", 2)[-1])
        terms = idx.query_content_terms(query)
        assert idx._answerability(terms, chunk, query=query) == 2.0
        assert idx._answerability(terms, chunk, query="how are defaults explained") < 1.0
        assert idx._demote_containers([(1.0, idx.chunks.index(chunk))], query)[0][0] == 1.0


def test_rt2_combining_marks_stay_inside_tokens(tmp_path):
    assert tokenize("नाम") == ["नाम"]
    assert "किताब_सूची" in tokenize("किताब_सूची")
    assert tokenize("மதிப்பு") == ["மதிப்பு"]
    assert TOKEN_RE.findall("a1 foo_bar 9x.y_z") == ["a1", "foo_bar", "y_z"]
    out = _index(tmp_path, {"m.py": "def नाम():\n    return 1\n"})
    pack = Index(out).pack_context("where is नाम defined")
    assert any(c["qualname"] == "नाम" for c in pack["chunks"])


def test_rt3_index_flag_honours_edge_type(tmp_path, capsys):
    code = "def alpha_target():\n    return beta()\n\n\ndef beta():\n    return 2\n"
    out = _index(tmp_path, {"m.py": code})
    capsys.readouterr()

    def run(*extra: str) -> str:
        main(["rag", "--index", str(out), "alpha_target", "-k", "1", *extra])
        return capsys.readouterr().out

    assert "def beta" in run()
    assert "def beta" not in run("--edge-type", "CO_CHANGE")


@pytest.mark.parametrize(
    "argv",
    [
        ["rag", "IDX", "beta"],
        ["rag", "--index", "IDX", "beta"],
        ["query", "--index", "IDX", "beta"],
    ],
)
def test_rt4_stale_index_warns(tmp_path, capsys, argv):
    out = _index(tmp_path, {"m.py": "def beta():\n    return 2\n"})
    source = tmp_path / "src" / "m.py"
    source.write_text("\n\n\ndef beta():\n    return 3\n", encoding="utf8")
    later = source.stat().st_mtime + 5  # a coarse filesystem may not move it by itself
    os.utime(source, (later, later))
    capsys.readouterr()
    main([str(out) if a == "IDX" else a for a in argv])
    assert "stale" in capsys.readouterr().err


def test_rt5_piece_of_a_long_line_is_marked(tmp_path):
    items = ",".join(f'"item{i:04d}"' for i in range(900))
    out = _index(tmp_path, {"a.js": f"function bigTable(){{ var t=[{items}]; return t; }}\n"})
    pack = Index(out).pack_context("bigTable item0450", budget_chars=6000)
    assert pack["chunks"]
    assert "[fragment: part " in pack["markdown"]
    assert "cut inside a long line]" in pack["markdown"]
    assert pack["truncated"] is False  # the cite marks the fragment; a bigger budget would not help
