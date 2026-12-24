"""Round 11 affected-tests findings (R11T-1..3): Go `init()`, C# static members and
static constructors read from another folder."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

GO = {
    "go.mod": "module example.com/x\n\ngo 1.22\n",
    "reg/reg.go": "package reg\n\nvar M = map[string]int{}\n\nfunc Get(n string) int { return M[n] }\n",
    "drv/drv.go": (
        'package drv\n\nimport "example.com/x/reg"\n\nfunc load() int {\n\treturn 3\n}\n\n'
        'func init() {\n\treg.M["d"] = load()\n}\n'
    ),
    "drv/drv_test.go": 'package drv\n\nimport "testing"\n\nfunc TestNothing(t *testing.T) {}\n',
    "mid/mid.go": 'package mid\n\nimport _ "example.com/x/drv"\n\nfunc M() {}\n',
    "app/app.go": 'package app\n\nimport "example.com/x/mid"\n\nfunc Use() { mid.M() }\n',
    "app/app_test.go": 'package app\n\nimport "testing"\n\nfunc TestUse(t *testing.T) { Use() }\n',
    "other/other.go": "package other\n\nfunc O() {}\n",
    "other/other_test.go": 'package other\n\nimport "testing"\n\nfunc TestO(t *testing.T) { O() }\n',
}


@pytest.mark.parametrize("old, new", [("return 3", "return 4"), ("= load()", "= load() + 1")])
def test_go_init_selects_the_package_and_its_importers(tmp_path, old, new):
    res = _affected(tmp_path, GO, "drv/drv.go", old, new)
    assert res["affected_tests"] == ["app/app_test.go", "drv/drv_test.go"]


def _cs(members: str) -> dict[str, str]:
    return {
        "a.sln": "",
        "src/A.csproj": "<Project/>\n",
        "src/Sq.cs": (
            "namespace A;\n\npublic class Sq\n{\n" + members + "\n"
            "    public static int Get(int n)\n    {\n        return n;\n    }\n}\n"
        ),
        "src/Other.cs": "namespace A;\n\npublic class Other\n{\n    public static int N = 1;\n}\n",
        "tests/GetTest.cs": (
            "using A;\nusing Xunit;\n\nnamespace A.Tests;\n\npublic class GetTest\n{\n"
            "    [Fact]\n    public void T()\n    {\n        Sq.Get(1);\n    }\n}\n"
        ),
    }


@pytest.mark.parametrize(
    "member",
    [
        "    private static readonly int Limit = 10;\n",
        "    private const int Limit = 10;\n",
        "    private static int Limit { get; } = 10;\n",
    ],
)
def test_csharp_static_member_read_from_another_folder(tmp_path, member):
    res = _affected(tmp_path, _cs(member), "src/Sq.cs", "= 10", "= 0")
    assert res["affected_tests"] == ["tests/GetTest.cs"]


def test_csharp_static_field_when_a_method_constructs_the_type(tmp_path):
    member = "    public static int Limit = 10;\n\n    public static Sq Make() => new Sq();\n"
    res = _affected(tmp_path, _cs(member), "src/Sq.cs", "= 10", "= 0")
    assert res["affected_tests"] == ["tests/GetTest.cs"]


def test_csharp_static_constructor_selects_static_users(tmp_path):
    files = _cs("    static int X;\n\n    static Sq()\n    {\n        X = 2;\n    }\n")
    res = _affected(tmp_path, files, "src/Sq.cs", "X = 2", "X = 3")
    assert res["affected_tests"] == ["tests/GetTest.cs"]


def test_csharp_unrelated_edit_does_not_select_the_test(tmp_path):
    files = _cs("    private const int Limit = 10;\n")
    res = _affected(tmp_path, files, "src/Other.cs", "N = 1", "N = 2")
    assert res["affected_tests"] == []
