"""Regression tests: patterns that were quadratic on crafted input."""

from __future__ import annotations

import re
import time

import pytest
from conftest import assert_linear

from repo2graph import graph, graphdiff, imports, parse, runner_config
from repo2graph.parse import _C_MACRO_RES, parse_source


def test_a_pragma_call_line_of_quotes_is_matched_in_linear_time():
    def run(n):
        line = b"FMT_PRAGMA(" + b'"' * n
        for pattern in _C_MACRO_RES:
            pattern.sub(b"", line)

    assert_linear(run, 32_000)


@pytest.mark.parametrize("unit", [b"by ", b"object : "])
def test_a_kotlin_delegate_header_is_read_once(unit):
    from repo2graph.parse import _blank_delegates

    assert_linear(lambda n: _blank_delegates(b"// object : K " + unit * n), 32_000)


def test_a_kotlin_delegate_body_is_still_parsed():
    from repo2graph.parse import _blank_delegates

    source = b"class A {\n    fun f() = object : X by make(a = 1) {\n        fun g() {}\n    }\n}\n"
    assert _blank_delegates(source) == source.replace(b"by make(a = 1)", b" " * 14)
    assert "A" in {s.name for s in parse_source(source, "kotlin").symbols}


def test_the_scaling_check_fails_on_quadratic_work(monkeypatch):
    # A clock of its own: one 1/64 s step of the real one on Windows decided this test.
    clock = [0.0]
    monkeypatch.setattr(time, "process_time", lambda: clock[0])

    def work(power):
        def run(n):
            clock[0] += (n / 4000) ** power

        return run

    assert_linear(work(1), 4000)
    with pytest.raises(AssertionError):
        assert_linear(work(2), 4000)


# Each was quadratic on its input: a fresh scan to the end from every start.
SLOW_PATTERNS = {
    "literal": (parse._LITERAL_RE, "", '"\\'),
    "rust-literal": (parse._RUST_LITERAL_RE, "", '"\\'),
    "js-string": (parse._JS_STRING_OR_COMMENT_RE, "", '"\\'),
    "js-text": (graph._JS_TEXT_OR_COMMENT_RE, "", '"\\'),
    "js-template": (imports._JS_CODE_OR_COMMENT_RE, "", "`\\"),
    "js-regex": (imports._JS_CODE_OR_COMMENT_RE, "", "=/a"),
    "js-regex-class": (imports._JS_CODE_OR_COMMENT_RE, "", "=/["),
    "js-load": (imports._JS_LOAD_RE, "", "require( "),
    "value-regex-class": (graphdiff._NO_CODE_RES["//"], "", "=/["),
    "jsonc-string": (imports._JSONC_RE, "", '"\\'),
    "jsonc-comment": (imports._JSONC_RE, "", "/* "),
    "js-comment": (parse._JS_COMMENT_RE, "", "/* "),
    "rust-comment": (imports._RUST_COMMENT_RE, "", "/* "),
    "js-named": (parse._JS_NAMED_RE, "", "{"),
    "go-import": (parse._GO_IMPORT_RE, "", "a"),
    "c-include": (parse._C_INCLUDE_RE, "", "<"),
    "c-target": (imports._IMPORT_RE["c"], "", "<"),
    "py-from": (parse.PY_FROM_IMPORT_RE, "from", " "),
    "py-from-dots": (parse.PY_FROM_IMPORT_RE, "from .", "."),
    "ruby-require": (parse.RUBY_REQUIRE_RE, "require", " "),
    "django": (runner_config._DJANGO_RE, "--ds", " "),
    "string": (runner_config._STRING_RE, "", '\\"'),
}


@pytest.mark.parametrize("name", SLOW_PATTERNS)
def test_a_pattern_reads_its_text_once(name):
    pattern, head, unit = SLOW_PATTERNS[name]
    assert_linear(lambda n: list(pattern.finditer(head + unit * (n // len(unit)))), 16_000)


@pytest.mark.parametrize("lang", ["go", "rust", "python", "kotlin"])
def test_a_local_declaration_search_is_linear(lang):
    pattern = re.compile(graph._declaration_re(lang, "app"))
    for unit in ("var(", "let ", "for(", "var$", "app,"):
        assert_linear(lambda n, unit=unit: pattern.search(unit * (n // len(unit))), 16_000)


def test_unclosed_block_comments_are_stripped_in_linear_time():
    def strip(text):
        return graph._sub_comments(
            graph._COMMENT_OR_STRING_RE, graph._NO_BLOCK_OR_STRING_RE, lambda m: " ", text
        )

    assert_linear(lambda n: strip("/* " * (n // 3)), 30_000)
    assert_linear(lambda n: list(graph._object_literals("/* " * (n // 3), ["a"])), 30_000)
    # as `re.sub` did it: what follows an unclosed `/*` is still read
    assert strip('a /* b */ c /* "d" // e\nf') == "a   c /*    \nf"


def test_a_run_of_capitals_is_no_exponential_type_name():
    from repo2graph.security import _LISTED_TYPE_RE

    # Small on purpose: each further letter used to double the time.
    assert_linear(lambda n: _LISTED_TYPE_RE.fullmatch("A" * n + ","), 25)
    assert _LISTED_TYPE_RE.fullmatch("HTTPToken,") and not _LISTED_TYPE_RE.fullmatch("Correct,")
