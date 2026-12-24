"""Round 12 affected-tests findings (R12T-1..3): a method edit does not select the readers
of its class, module-level calls through dotted paths, Rust associated constants."""

from __future__ import annotations

import time

import pytest
from test_cr7_tw import _affected, _git

from repo2graph.cli import main
from repo2graph.graphdiff import _call_re, find_affected_tests
from repo2graph.query import Index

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
    rx = _call_re(("build_table",))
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


def _new_tree(tmp_path, files, path, new):
    """`_affected` with the index built after the edit, as `diff --affected-tests` often is."""
    repo = tmp_path / "repo"
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / path).write_text(new, encoding="utf8")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl"])
    return find_affected_tests(Index(out), base_commit="HEAD", repo_path=repo)


def _phpunit(name: str, body: str) -> str:
    return f"<?php\nnamespace App;\nclass {name} {{\n{body}}}\n"


# language: (file, class header, field, method, closer, test, other files)
FIELD = {
    "py": (
        "app/l.py",
        "class Logger:\n",
        "    WIDTH = 80\n",
        "    def info(self):\n        n = 1\n        return n\n",
        "",
        "tests/test_fmt.py",
        {
            "app/__init__.py": "",
            "app/fmt.py": "from app.l import Logger\n\ndef width():\n    return Logger.WIDTH\n",
            "tests/test_fmt.py": "from app.fmt import width\ndef test_w():\n    assert width()\n",
        },
    ),
    "java": (
        "src/main/java/p/Logger.java",
        "package p;\npublic class Logger {\n",
        "  public static final int WIDTH = 80;\n",
        "  public static void info() {\n    int n = 1;\n  }\n",
        "}\n",
        "src/test/java/p/FmtTest.java",
        {k: v for k, v in JAVA.items() if not k.endswith("Logger.java")},
    ),
    "php": (
        "src/Logger.php",
        "<?php\nnamespace App;\nclass Logger {\n",
        "  const WIDTH = 80;\n",
        "  public static function info() {\n    $n = 1;\n  }\n",
        "}\n",
        "tests/FmtTest.php",
        {
            "composer.json": '{"require-dev":{"phpunit/phpunit":"10"}}',
            "src/Fmt.php": _phpunit(
                "Fmt", "  public static function width() {\n    return Logger::WIDTH;\n  }\n"
            ),
            "tests/FmtTest.php": (
                "<?php\nuse App\\Fmt;\nclass FmtTest extends \\PHPUnit\\Framework\\TestCase {\n"
                "  public function testW() { Fmt::width(); }\n}\n"
            ),
        },
    ),
    "cs": (
        "src/Logger.cs",
        "namespace A;\npublic class Logger\n{\n",
        "    public const int Width = 80;\n",
        "    public static void Info()\n    {\n        var n = 1;\n    }\n",
        "}\n",
        "tests/FmtTest.cs",
        {
            "a.sln": "",
            "src/A.csproj": "<Project/>\n",
            "src/Fmt.cs": (
                "namespace A;\npublic class Fmt\n{\n    public static int W()\n    {\n"
                "        return Logger.Width;\n    }\n}\n"
            ),
            "tests/FmtTest.cs": (
                "using A;\nusing Xunit;\nnamespace A.Tests;\npublic class FmtTest\n{\n"
                "    [Fact]\n    public void T()\n    {\n        Fmt.W();\n    }\n}\n"
            ),
        },
    ),
    "ts": (
        "src/l.ts",
        "export class Logger {\n",
        "  static WIDTH = 80;\n",
        "  static info() {\n    const n = 1;\n  }\n",
        "}\n",
        "test/fmt.test.ts",
        {
            "package.json": '{"devDependencies":{"jest":"29"}}',
            "src/fmt.ts": (
                "import {Logger} from './l';\nexport function width() {\n"
                "  return Logger.WIDTH;\n}\n"
            ),
            "test/fmt.test.ts": (
                "import {width} from '../src/fmt';\ntest('x',()=>{expect(width()).toBe(80)});\n"
            ),
        },
    ),
    "rs": (
        "src/l.rs",
        "pub struct Logger;\nimpl Logger {\n",
        "    pub const WIDTH: i32 = 80;\n",
        "    pub fn info() {\n        let _n = 1;\n    }\n",
        "}\n",
        "tests/t.rs",
        {
            "Cargo.toml": '[package]\nname="x"\nversion="0.1.0"\n',
            "src/fmt.rs": "use crate::l::Logger;\npub fn width() -> i32 {\n    Logger::WIDTH\n}\n",
            "src/lib.rs": "pub mod l;\npub mod fmt;\n",
            "tests/t.rs": "#[test]\nfn t() {\n    assert_eq!(x::fmt::width(), 80);\n}\n",
        },
    ),
}


@pytest.mark.parametrize("field_first", [True, False], ids=["above", "below"])
@pytest.mark.parametrize("lang", FIELD)
def test_deleted_field_beside_an_edited_method(tmp_path, lang, field_first):
    path, head, field, method, close, test, other = FIELD[lang]
    second = method.replace("info", "zeta").replace("Info", "Zeta").replace("n = 1", "n = 7")
    old = head + (second + field + method if field_first else method + field + second) + close
    new = old.replace(field, "").replace("n = 1", "n = 2")
    res = _new_tree(tmp_path, {**other, path: old}, path, new)
    assert test in res["affected_tests"]


def test_php_constant_edit_read_from_the_same_namespace(tmp_path):
    path, head, field, method, close, test, other = FIELD["php"]
    res = _affected(tmp_path, {**other, path: head + field + method + close}, path, "80", "81")
    assert res["affected_tests"] == [test]


@pytest.mark.parametrize("called", [False, True], ids=["nocaller", "caller"])
@pytest.mark.parametrize("field_first", [True, False], ids=["above", "below"])
def test_deleted_field_merged_into_a_one_line_method_hunk(tmp_path, field_first, called):
    path, head, field, _, close, test, other = FIELD["java"]
    one = "  public static void info() { int n = 1; }\n"
    old = head + (field + one if field_first else one + field) + close
    if called:
        use = "package p;\npublic class Use {\n  void use() {\n    Logger.info();\n  }\n}\n"
        other = {**other, "src/main/java/p/Use.java": use}
    new = old.replace(field, "").replace("n = 1", "n = 2")
    res = _new_tree(tmp_path, {**other, path: old}, path, new)
    assert test in res["affected_tests"]


@pytest.mark.parametrize("where", [0, 100, 200], ids=["first", "middle", "last"])
def test_rust_constant_in_a_split_impl(tmp_path, where):
    fns = [
        f"    pub fn f{i}() -> i32 {{\n        let a = {i};\n        a + 1\n    }}\n"
        for i in range(200)
    ]
    fns.insert(where, "    const TABLE: i32 = 500;\n")
    files = _rust("impl S {\n" + "".join(fns) + "}\npub fn get() -> i32 {\n    S::TABLE\n}\n")
    res = _affected(tmp_path, files, "src/lib.rs", "= 500;", "= 600;")
    assert res["affected_tests"] == ["tests/t.rs"]


@pytest.mark.parametrize("lang", ["java", "py"])
def test_field_in_the_middle_of_a_split_class(tmp_path, lang):
    path, head, field, method, close, test, other = FIELD[lang]
    fns = [method.replace("info", f"f{i}") for i in range(200)]
    fns.insert(100, field)
    res = _affected(tmp_path, {**other, path: head + "".join(fns) + close}, path, "80", "81")
    assert test in res["affected_tests"]
