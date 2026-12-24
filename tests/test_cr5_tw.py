"""Review round 5: affected-tests speed, macro-included Rust tests, constructors."""

from __future__ import annotations

import pytest
from conftest import assert_linear
from test_cr3_tw import _affected

from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def test_many_edited_ts_types_are_not_scanned_once_per_importing_symbol(tmp_path):
    def run(n):
        types = "".join(f"export interface T{i} {{\n  a: number\n}}\n" for i in range(n))
        pad = "// " + "x" * 150 + "\n"
        users = "import { T0 } from './types'\n" + "".join(
            f"export function f{i}() {{\n  {pad}  return {i}\n}}\n" for i in range(n)
        )
        base = {"src/types.ts": types, "src/users.ts": users}
        base["test/users.test.ts"] = (
            "import { f1 } from '../src/users'\ntest('f', () => { f1() })\n"
        )
        root = tmp_path / str(n)
        root.mkdir()
        res = _affected(root, base, {"src/types.ts": types.replace("number", "string")})
        assert res["affected_tests"] == ["test/users.test.ts"]
        find_affected_tests(Index(root / "idx"), base_commit="HEAD~1", repo_path=root / "repo")

    assert_linear(run, 300)  # one regex per (type, symbol) takes minutes


CASE = "#[test]\nfn issue() {\n    assert_eq!(1, 1);\n}\n"
CASE_EDIT = {"tests/regression/issue1.rs": CASE.replace("1, 1", "2, 2")}
CARGO = {"Cargo.toml": '[package]\nname = "x"\nversion = "0.1.0"\n', "src/lib.rs": ""}


@pytest.mark.parametrize(
    "loader",
    [
        'mod regression {\n    automod::dir!("tests/regression");\n}\n',
        'include!("regression/issue1.rs");\n',
        '#[path = "regression/issue1.rs"]\nmod one;\n',
    ],
)
def test_a_macro_included_rust_test_selects_its_target(tmp_path, loader):
    base = {**CARGO, "tests/regression.rs": loader, "tests/regression/issue1.rs": CASE}
    res = _affected(tmp_path, base, CASE_EDIT)
    assert res["affected_tests"] == ["tests/regression.rs"], res["incomplete_reason"]


def test_a_rust_file_under_tests_that_nothing_reaches_is_incomplete(tmp_path):
    base = {**CARGO, "tests/other.rs": CASE, "tests/regression/issue1.rs": CASE}
    res = _affected(tmp_path, base, CASE_EDIT)
    assert res["truncated"] and "no `mod` or include" in res["incomplete_reason"]


def test_a_mod_declared_rust_helper_is_not_flagged(tmp_path):
    helper = "pub fn two() -> u32 {\n    2\n}\n"
    base = {**CARGO, "tests/common/mod.rs": helper}
    base["tests/a.rs"] = "mod common;\n#[test]\nfn t() {\n    common::two();\n}\n"
    res = _affected(tmp_path, base, {"tests/common/mod.rs": helper.replace("    2", "    3")})
    assert res["affected_tests"] == ["tests/a.rs"]
    assert "no `mod` or include" not in res["incomplete_reason"]


UTIL = (
    "package a;\n\npublic class Util {\n    public static String clean(String s) {\n"
    "        return s.trim();\n    }\n}\n"
)
FOO = (
    "package a;\n\npublic class Foo {\n    String v;\n\n    public Foo(String s) {\n"
    '        v = Util.clean(s);\n    }\n\n    public Foo(int n) {\n        v = "" + n;\n    }\n}\n'
)
FOO_TEST = (
    "package a;\n\nimport org.junit.jupiter.api.Test;\n\nclass FooTest {\n    @Test\n"
    '    void builds() {\n        new Foo(" x ");\n    }\n}\n'
)
MAIN, TEST = "src/main/java/a/", "src/test/java/a/"
JAVA = {MAIN + "Util.java": UTIL, MAIN + "Foo.java": FOO, TEST + "FooTest.java": FOO_TEST}


def test_a_java_constructor_is_reached_through_its_class(tmp_path):
    res = _affected(tmp_path, JAVA, {MAIN + "Util.java": UTIL.replace("s.trim()", "s.strip()")})
    assert res["affected_tests"] == [TEST + "FooTest.java"]
    assert not res["truncated"], res["incomplete_reason"]
    nodes = Index(tmp_path / "idx").nodes.values()
    assert not [n["id"] for n in nodes if n.get("entrypoint") and n["id"].count("Foo.Foo")]


def test_editing_a_java_constructor_selects_the_tests_that_instantiate(tmp_path):
    res = _affected(tmp_path, JAVA, {MAIN + "Foo.java": FOO.replace('"" + n', '"0" + n')})
    assert res["affected_tests"] == [TEST + "FooTest.java"], res["incomplete_reason"]


def test_an_out_of_line_cpp_constructor_is_reached_through_its_class(tmp_path):
    base = {
        "foo.h": "class Foo {\n public:\n  Foo(int n);\n  int v;\n};\n",
        "foo.cpp": '#include "foo.h"\n\nFoo::Foo(int n) {\n  v = n;\n}\n',
        "main.cpp": '#include "foo.h"\n\nint main() {\n  return Foo(1).v;\n}\n',
    }
    base["foo_test.cpp"] = '#include "foo.h"\n\nvoid check() {\n  Foo(2);\n}\n'
    res = _affected(tmp_path, base, {"foo.cpp": base["foo.cpp"].replace("v = n", "v = n + 1")})
    assert "foo_test.cpp" in res["affected_tests"], res["incomplete_reason"]
    nodes = Index(tmp_path / "idx").nodes.values()
    assert not [n["id"] for n in nodes if n.get("entrypoint") and n.get("name") == "Foo"]


def test_dollar_prefixed_names_are_found_after_a_space_or_dot(tmp_path):
    """`import { $ZodType }` / `core.$ZodType` name `$ZodType`; `\\b` cannot bound it."""
    from repo2graph.graphdiff import _names_any

    (tmp_path / "a.ts").write_text(
        "import { $ZodType } from './core';\nlet t: core.$ZodType;\n", encoding="utf8"
    )
    (tmp_path / "b.ts").write_text("let x: $ZodTypeDef;\n", encoding="utf8")
    assert _names_any(tmp_path, "a.ts", {"$ZodType"})
    assert not _names_any(tmp_path, "b.ts", {"$ZodType"})
