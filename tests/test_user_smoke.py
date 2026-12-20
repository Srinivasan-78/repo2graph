"""Findings from running the installed CLI on real projects as a user would."""

from __future__ import annotations

import os

import pytest

from repo2graph import security


@pytest.mark.parametrize(
    "text",
    [
        "const env = (token?: string) => ({ GITHUB_TOKEN: token })",
        "export GH_TOKEN=<token with read access to the image>",
    ],
)
def test_a_variable_or_placeholder_after_a_secret_key_is_not_redacted(text):
    assert security.redact_content(text)[0] == text


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("password=hunter2xyz,", ","),
        ("password: CorrectHorseBatteryStaple,", ","),
        ("password: <x9randomSecret", ""),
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
    (tmp_path / "b.py").unlink()
    # Source files inside an index look-alike are still the user's change.
    (tmp_path / ".r2g" / "notes.py").write_text("Z = 3\n", encoding="utf8")
    assert get_source_provenance(tmp_path)["dirty"] is True


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ('export { a } from "./a";', ["./a"]),
        ('export { tag } from "./lib//sum"; // from "./no"', ["./lib//sum"]),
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
    if os.name == "nt":  # PowerShell expands `$` and backticks inside "..."
        assert _shell_arg("C:/a $b's") == "'C:/a $b''s'"
    quoted = _shell_arg("/tmp/My Project (copy)")
    assert quoted != "/tmp/My Project (copy)" and "My Project (copy)" in quoted


def _calls(tmp_path, files: dict[str, str]) -> set[tuple[str, str]]:
    import json

    from repo2graph.cli import main

    for name, text in files.items():
        p = tmp_path / "repo" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")
    out = tmp_path / "idx"
    assert main(["build", str(tmp_path / "repo"), "-o", str(out), "--formats", "jsonl"]) == 0
    edges = (out / "agent" / "edges.jsonl").read_text(encoding="utf8").splitlines()
    return {(e["src"], e["dst"]) for e in map(json.loads, edges) if e["type"] == "CALLS"}


@pytest.mark.parametrize("escapes", [False, True])
def test_a_method_call_does_not_reach_a_function_sealed_in_another_module(tmp_path, escapes):
    a = (
        "// read the rows once\nasync function read(id: string) {\n  return id;\n}\n"
        "export async function load() {\n  return read('x');\n}\n"
    )
    if escapes:
        a += "export { read };\n"
    calls = _calls(
        tmp_path,
        {"a.ts": a, "b.ts": "export function pull(r: any) {\n  return r.read();\n}\n"},
    )
    assert ("sym:a.ts::load", "sym:a.ts::read") in calls  # its own file still resolves
    assert (("sym:b.ts::pull", "sym:a.ts::read") in calls) is escapes


def test_a_bare_call_never_names_an_object_literal_method(tmp_path):
    calls = _calls(
        tmp_path,
        {
            "worker.ts": "const worker = {\n  async fetch(req: Request) {\n    return req;\n  },\n};\nexport default worker;\n",
            "page.ts": "export async function load() {\n  return fetch('/api');\n}\n",
        },
    )
    assert ("sym:page.ts::load", "sym:worker.ts::fetch") not in calls


def test_graph_exports_are_opt_in(tmp_path):
    from repo2graph.cli import main

    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf8")
    plain, full = tmp_path / "plain", tmp_path / "full"
    assert main(["build", str(tmp_path), "-o", str(plain)]) == 0
    assert (plain / "agent" / "chunks.jsonl").is_file() and (
        plain / "human" / "graph.html"
    ).is_file()
    assert not (plain / "human" / "graph.graphml").exists()
    assert not (plain / "agent" / "graph.cypher").exists()
    assert main(["build", str(tmp_path), "-o", str(full), "--formats", "jsonl,graphml,cypher"]) == 0
    assert (full / "human" / "graph.graphml").is_file() and (
        full / "agent" / "graph.cypher"
    ).is_file()


def test_an_empty_node_id_names_what_repo_neighbours_accepts():
    from repo2graph.mcp import retrieval

    msg = str(retrieval.tool_repo_neighbours(None, ""))  # type: ignore[arg-type]
    assert "a symbol name, a file path, or an id" in msg and "repo_find_symbol" in msg


def test_an_alias_takes_the_exact_key_else_the_longest_wildcard():
    from repo2graph.imports import js_alias_paths

    ctx = {
        "js_paths": [
            ("@/lib/x", "", False, ["vendor/x.ts"]),
            ("@/lib/", "", True, ["src/lib/*"]),
            ("cfg/", "", True, ["config/index.ts"]),
            ("@/", "", True, ["src/*", "gen/*"]),
        ]
    }
    assert js_alias_paths("@/lib/x", ctx) == ["vendor/x.ts"]
    assert js_alias_paths("@/lib/a", ctx) == ["src/lib/a"]  # not also src/lib/a via "@/"
    assert js_alias_paths("@/b", ctx) == ["src/b", "gen/b"]
    assert js_alias_paths("cfg/any", ctx) == ["config/index.ts"]  # a wildcard key, fixed target
    assert js_alias_paths("react", ctx) == []
