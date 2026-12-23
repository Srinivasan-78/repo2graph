"""Round 12 affected-tests findings (R12T-1..3): a method edit does not select the readers
of its class, module-level calls through dotted paths, Rust associated constants."""

from __future__ import annotations

import time

import pytest
from test_cr7_tw import _affected

from repo2graph.graphdiff import _call_re

JAVA = {
    "src/main/java/p/Logger.java": (
        "package p;\npublic class Logger {\n  public static final int WIDTH = 80;\n  int n;\n"
        "  public void info(String m) {\n    n++;\n  }\n}\n"
    ),
    "src/main/java/p/Fmt.java": (
        "package p;\npublic class Fmt {\n  public static int width() {\n"
        "    return Logger.WIDTH;\n  }\n}\n"
    ),
    "src/test/java/p/FmtTest.java": (
        "package p;\nimport org.junit.jupiter.api.Test;\nclass FmtTest {\n"
        "  @Test void t() { assert Fmt.width() == 80; }\n}\n"
    ),
}


def test_method_edit_does_not_select_readers_of_the_class(tmp_path):
    res = _affected(tmp_path, JAVA, "src/main/java/p/Logger.java", "n++", "n--")
    assert res["affected_tests"] == []


def test_field_and_method_edit_still_selects_readers_of_the_class(tmp_path):
    path = "src/main/java/p/Logger.java"
    old = JAVA[path][JAVA[path].index("80;") : JAVA[path].index("n++") + 3]
    new = old.replace("80;", "81;").replace("n++", "n--")
    res = _affected(tmp_path, JAVA, path, old, new)
    assert res["affected_tests"] == ["src/test/java/p/FmtTest.java"]


def test_module_level_call_through_a_dotted_path(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/u.py": "def build_table():\n    return 1\n",
        "app/c.py": "import app.u\nTABLE = app.u.build_table()\n\ndef get():\n    return TABLE\n",
        "tests/test_a.py": "from app.c import get\ndef test_g():\n    assert get() == 1\n",
    }
    res = _affected(tmp_path, files, "app/u.py", "return 1", "return 2")
    assert res["affected_tests"] == ["tests/test_a.py"]


def _cpu(text: str) -> float:
    rx = _call_re(["build_table"])
    start = time.process_time()
    rx.search(text)
    return time.process_time() - start


def test_dotted_call_search_is_linear():
    small, large = _cpu("a." * 100_000), _cpu("a." * 400_000)
    assert large < 1 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x


def _rust(lib: str) -> dict[str, str]:
    return {
        "Cargo.toml": '[package]\nname="x"\nversion="0.1.0"\n',
        "src/u.rs": "pub const fn build_table() -> i32 {\n    1\n}\n",
        "src/lib.rs": "pub mod u;\npub struct S;\n" + lib,
        "tests/t.rs": "#[test]\nfn t() {\n    assert_eq!(x::get(), 1);\n}\n",
    }


@pytest.mark.parametrize(
    "lib",
    [
        "impl S {\n    const TABLE: i32 = u::build_table();\n}\n"
        "pub fn get() -> i32 {\n    S::TABLE\n}\n",
        "pub trait T {\n    const TABLE: i32 = crate::u::build_table();\n}\nimpl T for S {}\n"
        "pub fn get() -> i32 {\n    S::TABLE\n}\n",
        "pub trait T {\n    const TABLE: i32;\n}\n"
        "impl T for S {\n    const TABLE: i32 = u::build_table();\n}\n"
        "fn g<X: T>() -> i32 {\n    X::TABLE\n}\npub fn get() -> i32 {\n    g::<S>()\n}\n",
    ],
    ids=["impl", "trait-default", "generic-reader"],
)
def test_rust_associated_const_initialised_by_a_call(tmp_path, lib):
    res = _affected(tmp_path, _rust(lib), "src/u.rs", "    1", "    2")
    assert res["affected_tests"] == ["tests/t.rs"]
