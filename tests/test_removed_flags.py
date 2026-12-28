"""Flags removed in 6.0 fail with the usage error, and no prefix match picks up another flag."""

from __future__ import annotations

import pytest

from repo2graph.cli import main

REMOVED = [
    ["query", "--index", ".r2g", "x"],
    ["rag", "--index", ".r2g", "x"],
    ["rag", "x", "--answer", "--hyde"],
    ["rag", "x", "--answer", "--verify-answer"],
    ["embed", "--verify-rag"],
    ["query", "x", "--exclude-secrets"],
    ["rag", "x", "--exclude-secrets"],
    ["query", "x", "--neighbours", "cite"],
    ["rag", "x", "--neighbors", "cite"],
    ["query", "x", "--conditional-expansion"],
    ["rag", "x", "--conditional-expansion"],
    ["rag", "x", "--precision-first"],
    ["query", "x", "--retrieve-budget-chars", "9"],
    ["rag", "x", "--context-budget-chars", "9"],
    ["rag", "x", "--context-budget-tokens", "9"],
]


@pytest.mark.parametrize("argv", REMOVED, ids=[" ".join(a) for a in REMOVED])
def test_a_removed_flag_is_a_usage_error(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
