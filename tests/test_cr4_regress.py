"""Regressions from review rounds 3 and 4."""

import pytest
from conftest import assert_linear

from repo2graph.cli import main
from repo2graph.graph import build
from repo2graph.graphdiff import find_affected_tests
from repo2graph.parse import parse_source
from repo2graph.query import Index


def _write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return root


def _targets(tmp_path, files, caller):
    g = build(_write(tmp_path, files))
    return {
        (e["type"], e["dst"].rpartition("::")[2], e["confidence"])
        for e in g.edges
        if e["type"] in ("CALLS", "CALLS_EXTERNAL") and e["src"].endswith("::" + caller)
    }


def _affected(tmp_path, files, path, line):
    work, out = _write(tmp_path / "repo", files), tmp_path / "idx"
    main(["build", str(work), "-o", str(out), "--formats", "jsonl"])
    return find_affected_tests(Index(out), modified_spans={path: [(line, line)]})


def test_kotlin_same_package_base_with_a_stdlib_like_name_is_bound(tmp_path):
    got = _targets(
        tmp_path,
        {
            "a/Base.kt": "package a\nopen class Base {\n  fun make(): Int = 1\n}\n",
            "a/Sub.kt": "package a\nclass Sub : Base() {\n  fun run(): Int = make()\n}\n",
        },
        "Sub.run",
    )
    assert {(t, d) for t, d, _ in got} == {("CALLS", "Base.make")}


def test_kotlin_unresolved_base_never_makes_the_call_external(tmp_path):
    got = _targets(
        tmp_path,
        {
            "a/Other.kt": "package a\nclass Other {\n  fun make(): Int = 1\n}\n",
            "b/Sub.kt": "package b\nclass Sub : Base() {\n  fun run(): Int = make()\n}\n",
        },
        "Sub.run",
    )
    assert {(t, d) for t, d, _ in got} == {("CALLS", "Other.make")}


@pytest.mark.parametrize(
    "files, edited, line, test",
    [
        (
            {
                "Cargo.toml": '[package]\nname="c"\nversion="0.1.0"\n',
                "src/lib.rs": "pub mod types;\npub mod calc;\n",
                "src/types.rs": "pub type Money = u32;\npub fn other() {}\n",
                "src/calc.rs": "use crate::types::Money;\npub fn total(a: Money) -> Money { a }\n",
                "tests/calc_test.rs": "use c::calc::total;\n#[test]\nfn t() { total(1); }\n",
            },
            "src/types.rs",
            1,
            "tests/calc_test.rs",
        ),
        (
            {
                "src/main/scala/a/Givens.scala": "package a\nobject Givens {\n"
                "  given ord: Ordering[Int] with {\n  }\n  given scale: Int = 2\n}\n",
                "src/main/scala/a/Calc.scala": "package a\nimport a.Givens.given\nobject Calc {\n"
                "  def total(x: Int)(using s: Int): Int = x * s\n  def run(): Int = total(1)\n}\n",
                "src/test/scala/a/CalcSpec.scala": "package a\nclass CalcSpec {\n"
                "  def t(): Unit = assert(Calc.run() == 2)\n}\n",
            },
            "src/main/scala/a/Givens.scala",
            5,
            "src/test/scala/a/CalcSpec.scala",
        ),
    ],
)
def test_edit_to_a_definition_used_by_name_selects_its_users(tmp_path, files, edited, line, test):
    assert _affected(tmp_path, files, edited, line)["affected_tests"] == [test]


def test_edited_macro_with_no_traceable_test_is_incomplete(tmp_path):
    res = _affected(
        tmp_path,
        {
            "src/lib.rs": "#[macro_use]\nmod macros;\npub mod calc;\n",
            "src/macros.rs": "macro_rules! two { () => { 2 }; }\n",
            "src/calc.rs": "pub fn total() -> u32 { two!() }\nmake!(one);\n",
            "tests/calc_test.rs": "#[test]\nfn t() {}\n",
        },
        "src/macros.rs",
        1,
    )
    assert res["affected_tests"] or res["truncated"]


@pytest.mark.parametrize(
    "source, lang",
    [
        (
            lambda n: "".join(f"declare function f{i}(a: number): void;\n" for i in range(n)),
            "typescript",
        ),
        (
            lambda n: "interface I {\n" + "".join(f"  m{i}(): void;\n" for i in range(n)) + "}\n",
            "typescript",
        ),
        (
            lambda n: (
                "class C:\n"
                + "".join(f"    @overload\n    def m{i}(self): ...\n" for i in range(n))
            ),
            "python",
        ),
    ],
)
def test_stub_dedup_is_linear(source, lang):
    def run(n):
        text = source(n).encode()
        assert len(parse_source(text, lang).symbols) >= n

    assert_linear(run, 4000)


@pytest.mark.parametrize("receiver", ["c", "copy.copy(self)", "self_ref()"])
def test_opaque_receiver_keeps_the_own_method_as_a_guess(tmp_path, receiver):
    got = _targets(
        tmp_path,
        {
            "node.py": "import copy\n\n\nclass Node:\n    def size(self):\n        return 1\n\n"
            f"    def total(self, c, self_ref):\n        c = {receiver}\n        return c.size()\n",
            "other.py": "class Blob:\n    def size(self):\n        return 2\n",
        },
        "Node.total",
    )
    sizes = {d: conf for _, d, conf in got if d.endswith(".size")}
    assert "Node.size" in sizes and max(sizes.values()) < 1


def test_c_macro_ends_on_its_own_line():
    parsed = parse_source(b"#define SQ(x) ((x)*(x))\nint g_counter = 3;\n", "c")
    assert [(s.name, s.start_line, s.end_line) for s in parsed.symbols] == [("SQ", 1, 1)]
