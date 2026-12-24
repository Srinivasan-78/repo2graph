"""CommonJS `obj.prop = function` definitions are symbols (express: `res.send = ...`)."""

from __future__ import annotations

import pytest

from repo2graph.parse import parse_source

SRC = """var res = {}
res.send = function send(body) {
  return stringify(body)
}
exports.compile = (val) => { return helper(val) }
Foo.prototype.bar = async function () { return baz() }
res.count = 5
x = function () {}
this.h = function () {}
"""


@pytest.mark.parametrize("lang", ["javascript", "typescript", "tsx"])
def test_member_assignment_functions(lang: str) -> None:
    pf = parse_source(SRC.encode(), lang)
    assert not pf.grammar_unavailable
    syms = {s.qualname: s for s in pf.symbols}
    assert set(syms) == {"res.send", "exports.compile", "Foo.bar"}
    send = syms["res.send"]
    assert (send.name, send.kind, send.start_line, send.end_line) == ("send", "function", 2, 4)
    assert "stringify" in send.calls
    assert "helper" in syms["exports.compile"].calls
    assert "baz" in syms["Foo.bar"].calls
