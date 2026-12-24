"""Review round 3: a test exercising changed code is selected, or the result says incomplete."""

from __future__ import annotations

import subprocess

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _write(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf8", newline="\n")


def _affected(tmp_path, base, change, *build):
    root, out = tmp_path / "repo", tmp_path / "idx"
    root.mkdir()
    _git(root, "init", "-q")
    for files in (base, change):
        _write(root, files)
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "c")
    main(["build", str(root), "-o", str(out), "--formats", "jsonl", *build])
    return find_affected_tests(Index(out), base_commit="HEAD~1", repo_path=root)


def _two_dir(tmp_path, base, change, *build):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    for files, out in ((base, "a"), (change, "b")):
        _write(root, files)
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "c")
        main(["build", str(root), "-o", str(tmp_path / out), "--formats", "jsonl", *build])
    return find_affected_tests(Index(tmp_path / "b"), old_index_dir=tmp_path / "a", repo_path=root)


PY = {
    "calc.py": "def add(a, b):\n    return a + b\n",
    "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
}
PY_EDIT = {"calc.py": "def add(a, b):\n    return b + a\n"}

CALC = "package a;\n\npublic class Calc {\n    public int add(int x, int y) {\n        return x + y;\n    }\n}\n"
MAIN = "src/main/java/a/Calc.java"
SHOULD = "src/test/java/a/CalcShould.java"
SHOULD_SRC = (
    "package a;\n\nimport org.junit.jupiter.api.Test;\n\nclass CalcShould {\n    @Test\n"
    "    void adds() {\n        new Calc().add(1, 2);\n    }\n}\n"
)
JAVA_EDIT = {MAIN: CALC.replace("x + y", "y + x")}


def test_gradle_runs_an_annotated_class_of_any_name(tmp_path):
    res = _affected(tmp_path, {"build.gradle": "", MAIN: CALC, SHOULD: SHOULD_SRC}, JAVA_EDIT)
    assert res["affected_tests"] == [SHOULD], res["incomplete_reason"]


def test_maven_says_it_left_an_annotated_class_out(tmp_path):
    res = _affected(
        tmp_path, {"pom.xml": "<project/>\n", MAIN: CALC, SHOULD: SHOULD_SRC}, JAVA_EDIT
    )
    assert res["affected_tests"] == []
    assert "Surefire" in res["incomplete_reason"]


SVC = (
    "package a;\n\n@org.springframework.stereotype.Service\npublic class Greet {\n"
    '    public String greet() {\n        return "hi";\n    }\n}\n'
)
CTX = (
    "package a;\n\n@org.springframework.boot.test.context.SpringBootTest\nclass AppTest {\n"
    "    @org.junit.jupiter.api.Test\n    void contextLoads() {}\n}\n"
)


def test_a_changed_spring_bean_selects_the_context_tests(tmp_path):
    bean = "src/main/java/a/Greet.java"
    res = _affected(
        tmp_path,
        {bean: SVC, "src/test/java/a/AppTest.java": CTX},
        {bean: SVC.replace('"hi"', '"yo"')},
    )
    assert res["affected_tests"] == ["src/test/java/a/AppTest.java"]


def test_an_excluded_test_is_reported(tmp_path):
    res = _affected(tmp_path, PY, PY_EDIT, "--exclude", "tests/*")
    assert "tests/test_calc.py" in res["incomplete_reason"]


def test_two_dir_mode_says_excluded_source_is_unseen(tmp_path):
    res = _two_dir(tmp_path, PY, PY_EDIT, "--exclude", "calc.py")
    assert res["truncated"] is True


def test_two_dir_mode_says_skipped_files_are_unseen(tmp_path):
    res = _two_dir(tmp_path, {**PY, "vendor/lib.py": "V = 1\n"}, {"vendor/lib.py": "V = 2\n"})
    assert "skipped_vendor" in res["incomplete_reason"]


def test_a_cpp_global_change_is_reported(tmp_path):
    g = '#include "g.h"\nconst int kMax = 3;\n'
    res = _affected(
        tmp_path,
        {
            "src/g.h": "extern const int kMax;\n",
            "src/g.cpp": g,
            "tests/g_test.cpp": '#include "g.h"\nTEST(G, M) { EXPECT_EQ(kMax, 3); }\n',
        },
        {"src/g.cpp": g.replace("3", "4")},
    )
    assert "g.cpp" in res["incomplete_reason"]


def test_a_shell_script_change_selects_the_bats_test_that_runs_it(tmp_path):
    res = _affected(
        tmp_path,
        {"deploy.sh": "#!/bin/sh\necho hi\n", "test/d.bats": '@test "t" {\n  run ./deploy.sh\n}\n'},
        {"deploy.sh": "#!/bin/sh\necho yo\n"},
    )
    assert res["affected_tests"] == ["test/d.bats"], res["incomplete_reason"]


def test_a_shell_script_no_bats_test_names_is_reported(tmp_path):
    res = _affected(
        tmp_path,
        {"deploy.sh": "#!/bin/sh\necho hi\n", "test/d.bats": '@test "t" {\n  run "$TOOL"\n}\n'},
        {"deploy.sh": "#!/bin/sh\necho yo\n"},
    )
    assert "bats" in res["incomplete_reason"]


def test_a_singular_unittest_folder_is_a_dotnet_test_project(tmp_path):
    calc = (
        "public class Calc {\n    public int Add(int a, int b) {\n        return a + b;\n    }\n}\n"
    )
    res = _affected(
        tmp_path,
        {
            "App/Calc.cs": calc,
            "UnitTest/CalcChecks.cs": "public class CalcChecks {\n    [Test]\n"
            "    public void Adds() {\n        new Calc().Add(1, 2);\n    }\n}\n",
        },
        {"App/Calc.cs": calc.replace("a + b", "b + a")},
    )
    assert res["affected_tests"] == ["UnitTest/CalcChecks.cs"], res["incomplete_reason"]
