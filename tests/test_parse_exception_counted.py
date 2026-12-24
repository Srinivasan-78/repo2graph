"""A parser exception must not drop a file's symbols without a word.

`_read_and_parse` caught any exception from `parse_source` and set the result
to None, so the file was indexed with no symbols, no counter and no warning --
unlike a timed-out or crashed worker, which is counted as `skipped_parse_*`
and warned about. It now takes that same path as a crash.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import repo2graph.graph as graph_mod
from repo2graph.graph import build


def _boom(*_a, **_k):
    raise RuntimeError("parser blew up")


def test_a_parser_exception_is_counted_and_warned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    monkeypatch.setattr(graph_mod, "parse_source", _boom)
    g = build(tmp_path, git_history=0, jobs=1)
    assert g.stats.get("skipped_parse_crash") == 1
    assert "file:m.py" in g.nodes
    assert "'m.py' indexed without symbols" in capsys.readouterr().err


def test_strict_policy_still_raises_on_a_parser_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repo2graph.parse import BuildConfig, ParseError

    (tmp_path / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    monkeypatch.setattr(graph_mod, "parse_source", _boom)
    with pytest.raises(ParseError):
        build(tmp_path, git_history=0, jobs=1, config=BuildConfig(parse_policy="strict"))
