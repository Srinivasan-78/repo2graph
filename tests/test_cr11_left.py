"""Gaps left by review round 11: C# `using static` bare reads, a deleted Go `init()`, SSM
SecureString through a Java builder and past a nested `Tags` object."""

from __future__ import annotations

import time

import pytest
from test_cr7_tw import _git
from test_cr11_tw import GO, _cs

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index
from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
S = "Zq7" + "mKp2Lw9x" + "Vt4R"


def _run(tmp_path, files, changes, new_index=False):
    """`changes`: path -> new text, or None to delete."""
    repo = tmp_path / "repo"
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    build = ["build", str(repo), "-o", str(tmp_path / "idx"), "--formats", "jsonl"]
    if not new_index:
        main(build)
    for rel, text in changes.items():
        if text is None:
            (repo / rel).unlink()
        else:
            (repo / rel).write_text(text, encoding="utf8", newline="\n")
    if new_index:
        main(build)
    return find_affected_tests(Index(tmp_path / "idx"), base_commit="HEAD", repo_path=repo)


def _static_import(members: str, using: str = "using static A.Sq;") -> dict[str, str]:
    """The test calls `Reader.Read()`, which reads the member bare."""
    files = _cs(members)
    files["src/Reader.cs"] = (
        "namespace B;\n\npublic class Reader\n{\n"
        "    public static int Read()\n    {\n        return Limit;\n    }\n}\n"
    )
    if using.startswith("global "):
        files["src/Usings.cs"] = using + "\n"
    else:
        files["src/Reader.cs"] = using + "\n" + files["src/Reader.cs"]
    files["tests/GetTest.cs"] = (
        "using B;\nusing Xunit;\n\nnamespace B.Tests;\n\npublic class GetTest\n{\n"
        "    [Fact]\n    public void T()\n    {\n        Reader.Read();\n    }\n}\n"
    )
    return files


@pytest.mark.parametrize(
    "member",
    [
        "    public static int Limit = 10;\n",
        "    public static readonly int Other = 1, Limit = 10;\n",
        "    public const int Limit = 10;\n",
        "    public static int Limit { get; } = 10;\n",
        "    public static int Limit => 10;\n",
        "    public static int Limit;\n\n    static Sq()\n    {\n        Limit = 10;\n    }\n",
    ],
)
@pytest.mark.parametrize("using", ["using static A.Sq;", "global using static A.Sq;"])
def test_csharp_using_static_bare_read(tmp_path, member, using):
    files = _static_import(member, using)
    res = _run(tmp_path, files, {"src/Sq.cs": files["src/Sq.cs"].replace("10", "0")})
    assert res["affected_tests"] == ["tests/GetTest.cs"]


def test_csharp_bare_word_without_using_static_is_not_a_read(tmp_path):
    files = _static_import("    public const int Limit = 10;\n", "using A;")
    res = _run(tmp_path, files, {"src/Sq.cs": files["src/Sq.cs"].replace("10", "0")})
    assert res["affected_tests"] == []


INIT = 'func init() {\n\treg.M["d"] = load()\n}\n'
EXTRA = 'package drv\n\nimport "example.com/x/reg"\n\nfunc init() {\n\treg.M["e"] = 1\n}\n'


@pytest.mark.parametrize("new_index", [False, True])
@pytest.mark.parametrize("whole_file", [False, True])
def test_go_deleted_init_selects_the_package_and_its_importers(tmp_path, new_index, whole_file):
    if whole_file:
        files, changes = {**GO, "drv/reg.go": EXTRA}, {"drv/reg.go": None}
    else:
        files, changes = GO, {"drv/drv.go": GO["drv/drv.go"].replace(INIT, "")}
    res = _run(tmp_path, files, changes, new_index)
    assert res["affected_tests"] == ["app/app_test.go", "drv/drv_test.go"]


BUILDER = "PutParameterRequest.builder()"


@pytest.mark.parametrize(
    "code",
    [
        f'{BUILDER}.name("/app/db").value("@").type("SecureString").build();',
        f'{BUILDER}\n    .name("/app/db")\n    .value("@")\n    .type(ParameterType.SECURE_STRING)\n    .build();',
        f'{BUILDER}\n    .type(ParameterType.SECURE_STRING)\n    .name("/app/db")\n    .value("@")\n    .build();',
        f'{BUILDER}.type("SecureString").description("a; b").value("@").build();',
        f'{BUILDER}.value("@").tags(Tag.builder().key("a").build()).type("SecureString")',
        'ssm.put_parameter(Name="/a", Value="@", Tags=[{"Key": "a", "Value": "b"}], '
        'Type="SecureString")',
        'ssm.put_parameter(Name="/a", Type="SecureString", Tags=[{"Key": "a", "Value": "b"}], '
        'Value="@")',
        'new PutParameterCommand({\n  Name: "/a",\n  Value: "@",\n'
        '  Tags: [{ Key: "a", Value: "b" }],\n  Type: "SecureString",\n})',
    ],
)
def test_securestring_value_redacted(code):
    out, _ = redact_content(code.replace("@", S))
    assert S not in out, out


@pytest.mark.parametrize(
    "code",
    [
        f'{BUILDER}.name("/app/db").value("@").type("String").build();',
        f'{BUILDER}.value("@").type("String").build();\n{BUILDER}.type("SecureString").build();',
        'ssm.put_parameter(Name="/a", Value="@", Tags=[{"Key": "a", "Value": "b"}], Type="String")',
        'ssm.put_parameter(Name="/a", Value="@")\nssm.put_parameter(Type="SecureString")',
    ],
)
def test_plain_parameter_kept(code):
    code = code.replace("@", "plain-setting-value")
    assert redact_content(code)[0] == code


@pytest.mark.parametrize(
    "unit",
    [
        '.value("abcdefgh")',
        '.type("SecureString")' + '"a"' * 90,
        '.value("abcdefgh")' + "x" * 290 + ' "SecureString" ',
        'Value="abcdefgh",{' + "x" * 199 + "}" + "{}" * 100 + " SecureString ",
        '{Value="abcdefgh"' + " " * 150 + "}SecureString",
        'Type="SecureString",' + "{}" * 200,
    ],
)
def test_securestring_rules_are_linear(unit):
    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    redact_content(text)
    took = time.perf_counter() - start
    print(f"{took:.2f}s")
    assert took < 20
