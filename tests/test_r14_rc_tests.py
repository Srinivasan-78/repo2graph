"""Affected-test selection: recheck of the round 14 merge."""

from __future__ import annotations

from types import SimpleNamespace

from conftest import assert_linear

from repo2graph.graphdiff import _holder_readers


def test_reading_holder_modules_is_linear() -> None:
    """Every chunk of the index was scanned once per module holding a value."""

    def run(size: int) -> None:
        files = [f"m{i}.py" for i in range(size)]
        chunks = [{"node_id": f"sym:{f}::read", "path": f, "text": "return X"} for f in files]
        index = SimpleNamespace(
            chunks=chunks, store=SimpleNamespace(node=lambda _: {"kind": "function"})
        )
        walk = SimpleNamespace(
            holder_lines={f: {"X = load"} for f in files},
            by_path={c["path"]: [c] for c in chunks},
        )
        assert len(_holder_readers(index, walk, set(files))) == size

    assert_linear(run, 8000)
