"""Findings from running the installed CLI on real projects as a user would."""

from __future__ import annotations

import pytest

from repo2graph import security


@pytest.mark.parametrize(
    "text",
    [
        "const env = (token?: string) => ({ GITHUB_TOKEN: token, RUNS: 1 })",
        "export GH_TOKEN=<token with read access to the image>",
    ],
)
def test_a_variable_or_placeholder_after_a_secret_key_is_not_redacted(text):
    assert security.redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("password=hunter2xyz,", ","),
        ("token: tok_9f8e7d6c5b,", ","),
        ("API_KEY=sk_live_abc123def456;", ";"),
    ],
)
def test_a_real_secret_before_a_separator_is_still_redacted(text, kept):
    out = security.redact_content(text)[0]
    assert "[REDACTED:" in out and out.endswith(kept)


def test_an_untracked_index_dir_does_not_make_the_tree_dirty(tmp_path):
    import subprocess

    from repo2graph.cli import main
    from repo2graph.integrity import get_source_provenance

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, timeout=60
        )

    (tmp_path / "a.py").write_text("X = 1\n", encoding="utf8")
    git("init", "-q")
    git("-c", "user.email=a@b", "-c", "user.name=a", "add", "-A")
    git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "init")
    assert main(["build", str(tmp_path), "-o", str(tmp_path / ".r2g"), "--formats", "jsonl"]) == 0
    assert get_source_provenance(tmp_path)["dirty"] is False
    (tmp_path / "b.py").write_text("Y = 2\n", encoding="utf8")
    assert get_source_provenance(tmp_path)["dirty"] is True  # a real untracked file still counts


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ('export { a } from "./a";', ["./a"]),
        ('export * as ns from "./c";', ["./c"]),
        ('export /* note */ { a } from "./d";', ["./d"]),
        ('export const MODE = "failed";', []),
        ('export default function F() { return fetch("/api/x"); }', []),
        ("export { a };", []),
        ('import x from "./x";', ["./x"]),
    ],
)
def test_only_an_export_from_names_a_module(raw, want):
    from repo2graph.imports import import_targets

    assert import_targets(raw, "typescript") == want


def _git_repo(root, files: dict[str, str]) -> None:
    import subprocess

    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=a", "-C", str(root), *args],
            check=True,
            capture_output=True,
            timeout=60,
        )


def test_a_test_importing_through_a_tsconfig_alias_is_selected(tmp_path):
    from repo2graph.cli import main
    from repo2graph.graphdiff import find_affected_tests

    _git_repo(
        tmp_path,
        {
            # JSONC, as tsc reads it: a URL in a string, comments, trailing commas.
            "tsconfig.json": (
                '{\n  "$schema": "https://json.schemastore.org/tsconfig", // schema\n'
                '  /* aliases */ "compilerOptions": { "paths": { "@/*": ["./*"], }, },\n}\n'
            ),
            "lib/sum.ts": "export function total(xs: number[]): number {\n  return xs.reduce((a, b) => a + b, 0);\n}\n",
            "tests/sum.test.ts": (
                'import { total } from "@/lib/sum";\nimport { test } from "node:test";\n\n'
                'test("total", () => {\n  if (total([1, 2]) !== 3) throw new Error("bad");\n});\n'
            ),
        },
    )
    out = tmp_path / ".r2g"
    assert main(["build", str(tmp_path), "-o", str(out), "--formats", "jsonl"]) == 0
    (tmp_path / "lib/sum.ts").write_text(
        "export function total(xs: number[]): number {\n  return xs.reduce((a, b) => b + a, 0);\n}\n",
        encoding="utf8",
    )
    res = find_affected_tests(out, base_commit="HEAD", repo_path=tmp_path)
    assert "tests/sum.test.ts" in res["affected_tests"], res


def test_the_index_may_be_given_as_a_positional(tmp_path, capsys):
    from repo2graph.cli import main

    (tmp_path / "a.py").write_text("X = 1\n", encoding="utf8")
    out = tmp_path / "idx"
    assert main(["build", str(tmp_path), "-o", str(out), "--formats", "jsonl"]) == 0
    capsys.readouterr()
    assert main(["index-status", str(out), "--json"]) == 0
    assert '"freshness"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["index-status", str(out), "-o", str(tmp_path / "other")])


def test_a_read_command_finds_the_index_from_a_subdirectory(tmp_path, monkeypatch, capsys):
    from repo2graph.cli import main

    (tmp_path / "pkg" / "deep").mkdir(parents=True)
    (tmp_path / "pkg" / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf8")
    assert main(["build", str(tmp_path), "-o", str(tmp_path / ".r2g"), "--formats", "jsonl"]) == 0
    capsys.readouterr()
    monkeypatch.chdir(tmp_path / "pkg" / "deep")
    assert main(["index-status", "--json"]) == 0
    assert '"freshness"' in capsys.readouterr().out
    # An explicit -o is never redirected.
    with pytest.raises((SystemExit, FileNotFoundError)):
        if main(["index-status", "-o", ".r2g"]) != 0:
            raise SystemExit(1)


def test_the_refresh_hint_quotes_a_path_with_spaces():
    from repo2graph.status import _shell_arg

    assert _shell_arg(".r2g") == ".r2g"
    quoted = _shell_arg("/tmp/My Project (copy)")
    assert quoted != "/tmp/My Project (copy)" and "My Project (copy)" in quoted
