"""Round 6 retrieval review: an oversized graph neighbour is compressed, not packed whole."""

from __future__ import annotations

from repo2graph.query import _fit_pack


def _rec(rid: str, path: str, text: str) -> dict:
    lines = text.count("\n") + 1
    return {
        "id": rid,
        "node_id": rid,
        "type": "symbol",
        "path": path,
        "start_line": 1,
        "end_line": lines,
        "text": text,
    }


def test_an_oversized_neighbour_is_compressed_not_packed_whole() -> None:
    seed = _rec(
        "sym:u.ts::union", "u.ts", "function union(options) {\n  return options.find(Boolean);\n}"
    )
    big_text = (
        "export function convertBaseSchema(s) {\n"
        + "".join(f"  if (s.kind === 'k{i}') return union([s.a{i}, s.b{i}]);\n" for i in range(70))
        + "}"
    )
    big = _rec("sym:c.ts::convertBaseSchema", "c.ts", big_text)
    small = _rec("sym:h.ts::helper", "h.ts", "function helper(x) {\n  return union([x]);\n}")
    budget = 6000
    picked, _fitted, truncated = _fit_pack(
        "", [[seed]], [[big], [small]], [], False, budget, len, False
    )
    texts = {rec["id"]: text for rec, text in picked}
    assert "sym:u.ts::union" in texts and "sym:h.ts::helper" in texts
    # The caller bigger than half the budget is shown compressed, and says so.
    big_shown = [t for rid, t in texts.items() if rid.startswith("sym:c.ts")]
    assert big_shown and all(len(t) <= budget // 2 for t in big_shown)
    assert truncated
