"""Types and members survive preprocessor blocks and export macros."""

import pytest

from repo2graph.parse import parse_source


def _names(source: str, lang: str) -> list[tuple[str, str]]:
    return [(s.kind, s.qualname) for s in parse_source(source.encode(), lang).symbols]


def test_swift_conditional_in_type_body_keeps_owner() -> None:
    src = (
        "final class D: @unchecked Sendable {\n  func z() {}\n"
        "#if canImport(F)\n  public func a() {}\n#else\n  func a() {}\n#endif\n"
        "  func b() {}\n}\n"
    )
    assert _names(src, "swift") == [
        ("class", "D"),
        ("method", "D.z"),
        ("method", "D.a"),
        ("method", "D.a"),
        ("method", "D.b"),
    ]


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("FMT_BEGIN_EXPORT\nenum class color : uint32_t { a };\n", ("enum", "color")),
        ("FMT_EXPORT enum class color { a };\n", ("enum", "color")),
        ("FMT_BEGIN_EXPORT\nstruct rgb{int r;};\n", ("struct", "rgb")),
        (
            "FMT_EXPORT\ntemplate<typename T>\nstruct join_view : detail::view{T b;};\n",
            ("struct", "join_view"),
        ),
        ("class FMT_API err : public std::runtime_error {};\n", ("class", "err")),
    ],
)
def test_cpp_export_macro_keeps_type(src: str, expected: tuple[str, str]) -> None:
    assert _names(src, "cpp") == [expected]


def test_cpp_macro_before_constructor_and_in_if() -> None:
    src = (
        "struct join_view {\n"
        "  FMT_CONSTEXPR join_view(It b) : begin(std::move(b)) {}\n"
        "  void f() { if FMT_CONSTEXPR20 (x) {} }\n};\n"
    )
    assert ("method", "join_view.join_view") in _names(src, "cpp")
    assert ("method", "join_view.f") in _names(src, "cpp")


def test_cpp_keyword_is_never_a_symbol_name() -> None:
    # No underscore, so not blanked: the misparse must not surface as `struct`.
    assert "struct" not in [n for _, n in _names("EXPORT\nstruct rgb{int r;};\n", "cpp")]


@pytest.mark.parametrize("other", ["", "#else\n        ;\n"])
def test_csharp_conditional_method_body_keeps_interface(other: str) -> None:
    member = "    void {}()\n#if X\n        => Expr()\n{}#endif\n{}"
    tail = "" if other else "        ;\n"
    body = "".join(member.format(n, other, tail) for n in "MN")
    src = "public interface ILogger\n{\n" + body + "}\n"
    assert _names(src, "csharp") == [
        ("interface", "ILogger"),
        ("method", "ILogger.M"),
        ("method", "ILogger.N"),
    ]
