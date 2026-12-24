"""Speed fixes of the build: what they must not change, and what must stay linear."""

import re

from conftest import assert_linear

from repo2graph.graph import _line_hits
from repo2graph.parse import parse_source


def test_line_hits_finds_what_finditer_finds():
    pattern = r"(?<![\w$])(\w+)[ \t]+user\b|\buser[ \t]*=[ \t]*(\w+)"
    text = "A user; user = b\r\nnothing here\nuser\n= c\nx.user = d, E user\n\nF user"
    want = [(m.span(), m.groups()) for m in re.finditer(pattern, text)]
    assert [(m.span(), m.groups()) for m in _line_hits(pattern, text, "user")] == want
    assert list(_line_hits(pattern, "", "user")) == []
    assert len(list(_line_hits(r"x*", "ab", ""))) == 3


def test_ruby_statements_are_found_at_any_depth():
    source = "class A\ndef f\nif x\nhelper\nend\ny if helper\nend\ndef helper\nend\nend\n"
    calls = {s.name: s.calls for s in parse_source(source.encode(), "ruby", "a.rb").symbols}
    assert calls["f"].count("helper") == 1


def test_deeply_nested_ruby_parses_in_linear_time():
    def run(n):
        source = "def f\n" + "if x\n" * n + "helper\n" + "end\n" * n + "end\n"
        parse_source(source.encode(), "ruby", "a.rb")

    assert_linear(run, 6000)
