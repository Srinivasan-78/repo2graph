"""Costs that must not grow with the repository: counted, never timed."""

from __future__ import annotations

from pathlib import Path

from repo2graph import graph as graph_mod
from repo2graph.graph import build


def _shared_names(root: Path, n: int) -> None:
    for i in range(n):
        (root / f"m{i}.py").write_text(
            "def run(x):\n    return x\n\n\ndef go(x):\n    return run(x)\n", encoding="utf8"
        )


def test_resolving_a_bare_call_does_not_walk_every_symbol_of_that_name(tmp_path, monkeypatch):
    """A name defined in every file must not make resolution quadratic (#456)."""
    _shared_names(tmp_path, 40)
    checks = []
    real = graph_mod._FreeNames.__contains__

    def counted(self, item):
        checks.append(item)
        return real(self, item)

    monkeypatch.setattr(graph_mod._FreeNames, "__contains__", counted)
    g = build(tmp_path, jobs=1)
    calls = [e for e in g.edges if e["type"] == "CALLS"]
    assert len(calls) == 40 and all(e["confidence"] == 1.0 for e in calls)
    # One same-file candidate per call site; a full walk would be 40 * 40.
    assert len(checks) == 40


def test_import_candidates_are_not_normalised_through_path(tmp_path, monkeypatch):
    """`Path()` per candidate was most of the cost of resolving an import."""
    from repo2graph import imports

    files = {"pkg/a.py", "pkg/b.py"}
    ctx = imports.path_index(files)
    made = []

    class CountingPath(type(Path())):
        def __init__(self, *args):
            made.append(args)
            super().__init__(*args)

    monkeypatch.setattr(imports, "Path", CountingPath)
    assert imports.resolve_import("pkg.b", "pkg/a.py", "python", files, ctx) == "pkg/b.py"
    # The importing file's own, and none per candidate.
    assert [m for m in made if m[0].endswith(".py")] == [("pkg/a.py",)]
