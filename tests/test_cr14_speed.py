"""Speed fixes of the build: what they must not change, and what must stay linear."""

from conftest import assert_linear

from repo2graph.parse import parse_source


def test_ruby_statements_are_found_at_any_depth():
    source = "class A\ndef f\nif x\nhelper\nend\ny if helper\nend\ndef helper\nend\nend\n"
    calls = {s.name: s.calls for s in parse_source(source.encode(), "ruby", "a.rb").symbols}
    assert calls["f"].count("helper") == 1


def test_deeply_nested_ruby_parses_in_linear_time():
    def run(n):
        source = "def f\n" + "if x\n" * n + "helper\n" + "end\n" * n + "end\n"
        parse_source(source.encode(), "ruby", "a.rb")

    assert_linear(run, 6000)
