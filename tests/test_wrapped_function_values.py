"""Functions wrapped in a type assertion or memo()/forwardRef() are symbols (zustand `create`)."""

from __future__ import annotations

import pytest

from repo2graph.parse import parse_source

TS = """export const create = ((createState) => { return make(createState) }) as Create
export const createStore = (createState => { return build(createState) }) satisfies X
const fn = (() => helper())!
export const Button = React.memo((props) => { return render(props) })
const Input = forwardRef(function Input(p, ref) { return draw(p) })
function Comp() {
  const cb = useCallback(() => 1, [])
  const ys = arr.map(x => x)
  return cb
}
const x = foo(1)
const y = foo(bar, () => 1)
"""
JS = "\n".join(
    ln for ln in TS.splitlines() if " as " not in ln and "satisfies" not in ln and "!" not in ln
)


@pytest.mark.parametrize(
    ("lang", "src", "expect"),
    [
        ("typescript", TS, {"create", "createStore", "fn", "Button", "Input", "Comp"}),
        ("tsx", TS, {"create", "createStore", "fn", "Button", "Input", "Comp"}),
        ("javascript", JS, {"Button", "Input", "Comp"}),
    ],
)
def test_wrapped_function_values(lang: str, src: str, expect: set[str]) -> None:
    pf = parse_source(src.encode(), lang)
    assert not pf.grammar_unavailable
    syms = {s.name: s for s in pf.symbols}
    assert set(syms) == expect
    assert "Input" not in syms or "draw" in syms["Input"].calls
    assert "render" in syms["Button"].calls
    if lang != "javascript":
        assert "make" in syms["create"].calls and "build" in syms["createStore"].calls
