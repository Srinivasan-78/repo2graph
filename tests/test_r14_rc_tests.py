"""Affected-test selection: recheck of the round 14 merge."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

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


CJS = "function add(a, b) {\n  return a + b;\n}\n"


@pytest.mark.parametrize(
    ("export", "flagged"),
    [
        ("module.exports = { add };\n", False),
        ("module.exports = {\n  add: add,\n};\n", False),
        ("exports.add = add;\n", False),
        ("module.exports = { add };\nconst table = { plus: add };\n", True),
        ("module.exports = { run: add };\n", True),
    ],
    ids=["shorthand", "pair", "exports", "also-held", "renamed"],
)
def test_a_commonjs_export_is_no_module_level_value(tmp_path, export, flagged) -> None:
    """Every body edit of an exported function was reported as held in a value."""
    files = {
        "package.json": '{"scripts":{"test":"jest"}}',
        "src/math.js": CJS + export,
        "src/math.test.js": "const m = require('./math');\ntest('x', () => m.add(1, 2));\n",
    }
    res = _affected(tmp_path, files, "src/math.js", "a + b", "a - b")
    assert res["affected_tests"] == ["src/math.test.js"]
    assert ("module-level value" in res["incomplete_reason"]) is flagged, res
