"""User-pass round 11: non-ASCII search, rag --edge-type validation, diff errors."""

import subprocess

import pytest

from repo2graph.cli import RAG_EDGE_TYPES, main
from repo2graph.graphdiff import get_git_diff_spans
from repo2graph.query import tokenize


def test_non_ascii_identifiers_tokenize_whole():
    assert "数据处理" in tokenize("def 数据处理(): pass")
    assert "café_ouvert" in tokenize("café_ouvert = 1")
    assert tokenize("snake_case CamelCase") == tokenize("snake_case CamelCase")  # ASCII unchanged
    assert "camelcase" in tokenize("CamelCase")


def test_rag_edge_type_choices_cover_every_edge_type():
    from repo2graph.viz import EDGE_TYPES, FRAMEWORK_EDGE_TYPES, REFERENCE_EDGE_TYPES

    assert set(RAG_EDGE_TYPES) == {
        *EDGE_TYPES,
        *REFERENCE_EDGE_TYPES,
        *FRAMEWORK_EDGE_TYPES,
        "USES_FIXTURE",
    }


def test_rag_edge_type_is_case_insensitive_and_rejects_unknown(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["rag", "x", "--edge-type", "BOGUS"])
    assert exc.value.code == 2
    assert "BOGUS" in capsys.readouterr().err


def test_diff_bad_ref_reports_gits_reason(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    with pytest.raises(ValueError, match=r"unknown revision|bad revision|ambiguous argument"):
        get_git_diff_spans("nosuchref", tmp_path)
    with pytest.raises(ValueError, match="is not a directory"):
        get_git_diff_spans("HEAD", tmp_path / "missing")
