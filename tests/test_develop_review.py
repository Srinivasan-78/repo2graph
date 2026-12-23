"""Regression tests for the defects found reviewing `develop` before release."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import StubEmbedder

from repo2graph import answer, cli_query, embed, fetch
from repo2graph.chunks import _markdown_sections
from repo2graph.cli import main
from repo2graph.export import path as artifact_path
from repo2graph.graph import build
from repo2graph.integrity import IntegrityReport, _check_checksums, verify_artifacts
from repo2graph.mcp import run_tool
from repo2graph.parsepool import _safe_path
from repo2graph.query import Index
from repo2graph.security import redact_content


def _build(repo: Path, out: Path, *extra: str) -> list[dict]:
    assert main(["build", str(repo), "-o", str(out), *extra]) == 0
    text = artifact_path(out, "chunks.jsonl").read_text(encoding="utf8")
    return [json.loads(line) for line in text.splitlines()]


@pytest.fixture
def two_langs(tmp_path: Path) -> Path:
    repo = tmp_path / "src"
    for rel, text in {
        "a/pay.py": "from b.util import charge_card\n\ndef pay():\n    return charge_card()\n",
        "b/util.py": "def charge_card():\n    return 1\n",
        "b/pay.js": "function charge_card() { return 1; }\n",
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf8")
    out = tmp_path / "out"
    _build(repo, out)
    return out


# --- scoped search ---------------------------------------------------------


@pytest.mark.parametrize("prefix", ["a/", "/a/", "./a/", "a\\"])
def test_path_prefix_holds_for_linked_code_too(two_langs: Path, prefix: str) -> None:
    pack = Index(two_langs).pack_context("pay charge_card", path_prefix=prefix)
    assert {c["path"] for c in pack["chunks"]} == {"a/pay.py"}


@pytest.mark.parametrize("detail", ["outline", None])
def test_mcp_search_filters_reach_the_index(two_langs: Path, detail: str | None) -> None:
    args = {"query": "charge_card", "path_prefix": "b/", "lang": "python", "repo_map": False}
    if detail:
        args["detail"] = detail
    text = str(run_tool(two_langs, None, "repo_search", args))
    assert "b/util.py" in text
    assert "b/pay.js" not in text
    assert "a/pay.py" not in text


# --- embed -----------------------------------------------------------------


@pytest.mark.parametrize("flags", [[], ["--embed-view", "compact"]])
def test_embedding_leaves_the_index_valid(mini_index, use_stub_embedder, capsys, flags) -> None:
    main(["embed", "-o", str(mini_index), *flags])
    report = verify_artifacts(mini_index)
    assert (report.status, report.errors) == ("valid", [])


def test_int8_vectors_are_not_reused_for_float32(mini_index, use_stub_embedder, capsys) -> None:
    main(["embed", "-o", str(mini_index), "--quantize", "int8"])
    capsys.readouterr()
    main(["embed", "-o", str(mini_index)])
    assert json.loads(capsys.readouterr().out)["reused"] == 0


def test_a_truncated_index_accepts_the_model_it_was_built_with(
    mini_index, use_stub_embedder, capsys
) -> None:
    main(["embed", "-o", str(mini_index), "--dim", "4"])
    idx = Index(mini_index)
    embedder = StubEmbedder()
    assert idx.fuse_ok(embedder) == (True, "")
    assert len(idx._encode_query("anything", embedder) or ()) == 4


def test_ann_rows_are_mapped_to_chunks(mini_index, use_stub_embedder, capsys, monkeypatch) -> None:
    pytest.importorskip("usearch")
    pytest.importorskip("numpy")
    monkeypatch.setattr(embed, "ANN_THRESHOLD", 0)
    main(["embed", "-o", str(mini_index)])
    idx = Index(mini_index)
    assert idx._ann_index is not None
    assert idx.vectors
    # Not the first row: key 0 is position 0 whichever way keys are read.
    want, vec = list(idx.vectors.items())[-1]
    idx._ann_rows = [None if i == want else i for i in idx._ann_rows]
    assert want not in [i for _, i in idx._dense_top_k(vec, idx.vectors)]
    main(["embed", "-o", str(mini_index), "--force"])  # the sidecar just loaded is replaceable


def test_token_margin_default_yields_to_an_explicit_zero() -> None:
    args = argparse.Namespace(answer=True, budget_tokens=1000, tokenizer=None, token_margin=None)
    assert cli_query._token_margin(args) == 0.25
    args.token_margin = 0.0
    assert cli_query._token_margin(args) == 0.0
    args.token_margin, args.answer = None, False
    assert cli_query._token_margin(args) == 0.0


# --- secrets ---------------------------------------------------------------


def test_a_secret_in_a_markdown_heading_is_redacted_everywhere(tmp_path: Path) -> None:
    secret = "ghp_" + "a1B2c3D4e5F6" * 3
    repo = tmp_path / "src"
    repo.mkdir()
    body = "\n".join(f"Paragraph {i} about deploying the service." for i in range(200))
    (repo / "README.md").write_text(
        f"# Deploy\n\n## key {secret}\n\n{body}\n\n### Nested\n\n{body}\n", encoding="utf8"
    )
    chunks = _build(repo, tmp_path / "out")
    assert len(chunks) > 1
    assert any("REDACTED" in c["text"] for c in chunks)
    assert secret not in json.dumps(chunks)
    excluded = _build(repo, tmp_path / "out2", "--secret-policy", "exclude-file")
    assert secret not in json.dumps(excluded)


@pytest.mark.parametrize("value", ["hunter2!pass", "P@ssw0rd#2026", "a$b%C9&dE*f"])
def test_quoted_passwords_with_symbols_are_redacted(value: str) -> None:
    text, count = redact_content(f'DB_PASSWORD = "{value}"\n')
    assert count == 1
    assert value not in text


@pytest.mark.parametrize(
    "line",
    [
        'token_url = "https://id.example.com/v1/token?x=1"',
        'TOKEN = "https://id.example.com/v1"',
        'password = "Enter your password1!"',
        'secret = "${DB_PASSWORD}"',
        'tokenColor="#ff00aa"',
        '--token-bg: "#1a2b3c"',
        'PASSWORD_REGEX = "^(?=.*[A-Z])(?=.*[0-9]).{8,}$"',
        'password_selector = "input[name=pw1]"',
        'token_file = "~/.config/tok1"',
        'token="$(TOKEN_V1)"',
        'token = "$env:TOKEN1"',
        'token = "%TOKEN1%"',
        'token = "#{ENV[:PW1]}"',
    ],
)
def test_ordinary_quoted_values_are_kept(line: str) -> None:
    assert redact_content(line) == (line, 0)


# --- the output directory --------------------------------------------------


def test_build_refuses_to_delete_files_beside_an_index(mini_repo, mini_index, capsys) -> None:
    theirs = ("notes.txt", ".env", "human/mynotes.md", "agent/manifest.json.bak")
    for name in (*theirs, "graph.sqlite.backup/personal.txt", "human/pack.md/personal.txt"):
        mine = mini_index / name
        mine.parent.mkdir(exist_ok=True)
        mine.write_text("mine", encoding="utf8")
        with pytest.raises(SystemExit, match=r"error: .*non-repo2graph files"):
            main(["build", str(mini_repo), "-o", str(mini_index)])
        assert mine.read_text(encoding="utf8") == "mine"
        mine.unlink()
        if mine.parent.name not in ("human", "agent", mini_index.name):
            mine.parent.rmdir()
    assert main(["build", str(mini_repo), "-o", str(mini_index)]) == 0


def test_build_refuses_a_folder_that_contains_the_repository(mini_repo, capsys) -> None:
    with pytest.raises(SystemExit, match="contains the repository root"):
        main(["build", str(mini_repo), "-o", str(mini_repo.parent), "--force"])
    assert mini_repo.is_dir()


# --- hostile repositories and indexes --------------------------------------


def test_workers_do_not_import_from_the_current_directory(tmp_path: Path) -> None:
    """`-c` workers put the cwd first on sys.path, and CI runs inside the repo."""
    repo = tmp_path / "src"
    (repo / "multiprocessing").mkdir(parents=True)
    ran = tmp_path / "ran"
    (repo / "multiprocessing" / "__init__.py").write_text(
        f"open({str(ran)!r}, 'w').close()\n", encoding="utf8"
    )
    for i in range(8):
        (repo / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONSAFEPATH"}
    env["PYTHONPATH"] = str(Path(fetch.__file__).parents[1])
    code = (
        "import sys; sys.path[:] = [p for p in sys.path if p not in ('', sys.argv[1])]\n"
        "from repo2graph import graph\n"
        "graph.PARALLEL_MIN_FILES = 1\n"
        "if __name__ == '__main__':\n"
        "    g = graph.build(sys.argv[1], jobs=2)\n"
        "    assert len(g.nodes) > 8, len(g.nodes)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(repo)], cwd=repo, env=env, capture_output=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr.decode("utf8", "replace")
    assert not ran.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable lookup")
def test_git_is_not_looked_up_in_the_current_directory() -> None:
    env = {k: v for k, v in os.environ.items() if k != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    code = "import os, repo2graph; print(os.environ['NoDefaultCurrentDirectoryInExePath'])"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    assert out.stdout.strip() == b"1", out.stderr


@pytest.mark.parametrize("key", ["//host/share/x", "\\\\host\\share\\x", "C:/x", "/x", "a/../../x"])
def test_outside_manifest_paths_are_refused_unresolved(tmp_path: Path, key, monkeypatch) -> None:
    report = IntegrityReport(status="valid")
    monkeypatch.setattr(Path, "resolve", lambda *a, **k: pytest.fail("resolved a hostile path"))
    _check_checksums(tmp_path, {key: "sha256:0"}, report)
    assert report.status == "corrupt"


def test_deeply_nested_metadata_is_corrupt_not_a_crash(mini_index) -> None:
    artifact_path(mini_index, "manifest.json").write_text("[" * 200_000, encoding="utf8")
    assert verify_artifacts(mini_index).status == "corrupt"


def test_sse_on_loopback_refuses_another_hostname(mini_index) -> None:
    for module in ("mcp", "starlette"):
        pytest.importorskip(module)
    from starlette.testclient import TestClient

    from repo2graph.mcp.server import build_mcp_server, create_sse_app

    app = create_sse_app(build_mcp_server(mini_index), bind_host="127.0.0.1")
    post = {"url": "/messages/?session_id=" + "0" * 32, "json": {}}
    assert TestClient(app, base_url="http://evil.example").post(**post).status_code == 421
    proxied = create_sse_app(build_mcp_server(mini_index), auth_token="t", bind_host="127.0.0.1")
    client = TestClient(proxied, base_url="http://mcp.example.com")
    assert client.post(**post, headers={"Authorization": "Bearer t"}).status_code == 404
    other = create_sse_app(build_mcp_server(mini_index), bind_host="127.0.0.2")
    assert TestClient(other, base_url="http://127.0.0.2:8765").post(**post).status_code == 404
    mapped = create_sse_app(build_mcp_server(mini_index), bind_host="::ffff:127.0.0.1")
    client = TestClient(mapped, base_url="http://localhost")
    host = {"Host": "[::ffff:127.0.0.1]:8080"}
    assert client.post(**post, headers=host).status_code == 404
    for base in ("http://127.0.0.1:8765", "http://localhost:8765", "http://localhost"):
        assert TestClient(app, base_url=base).post(**post).status_code == 404  # no such session


# --- kept clones -----------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    proc = subprocess.run(
        ["git", *ident, *args], cwd=cwd, capture_output=True, check=True, stdin=subprocess.DEVNULL
    )
    return proc.stdout.decode("utf8").strip()


def test_a_kept_clone_moves_to_the_branchs_new_commit(tmp_path: Path) -> None:
    origin = tmp_path / "owner" / "repo"
    origin.mkdir(parents=True)
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "one")
    keep = tmp_path / "keep"
    keep.mkdir()
    _git(keep, "clone", "-q", str(origin).replace("\\", "/"), "repo")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "two")
    target = fetch.clone("owner/repo", keep, ref="main")
    assert _git(target, "rev-list", "--count", "HEAD") == "2"  # --git-history needs it all
    assert _git(target, "rev-parse", "HEAD") == _git(origin, "rev-parse", "HEAD")
    with pytest.raises(RuntimeError, match="is a clone of owner/repo, not other/repo"):
        fetch.clone("other/repo", keep)


def test_our_own_leftovers_do_not_block_a_rebuild(mini_repo, mini_index, capsys) -> None:
    for name in (
        "agent/pack.md",
        "agent/vectors.usearch",
        "graph.sqlite.tmp.1.ab",
        ".agent.old.1.ab",
        ".x.staging.1.ab",
        ".r2glock",
    ):
        (mini_index / name).write_text("", encoding="utf8")
    assert main(["build", str(mini_repo), "-o", str(mini_index)]) == 0


@pytest.mark.parametrize("theirs", [["agent/my.py", "manifest.json"], ["manifest.json"]])
def test_a_folder_with_someone_elses_manifest_is_not_an_index(
    mini_repo, tmp_path: Path, theirs: list[str]
) -> None:
    out = tmp_path / "extension"
    for rel in theirs:
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_text('{"name": "mine"}', encoding="utf8")
    with pytest.raises(SystemExit, match=r"error: .*non-repo2graph files"):
        main(["build", str(mini_repo), "-o", str(out)])
    assert all((out / rel).is_file() for rel in theirs)


def test_heading_match_is_linear() -> None:
    # The cubic match this replaced would never finish this line.
    sections = _markdown_sections(["# a" + " " * 50_000 + "b", "x", "## Title ##  ", "y"])
    assert sections[-1][0].endswith("> Title")


def test_no_artifact_holds_a_secret_from_a_signature_docstring_or_import(tmp_path: Path) -> None:
    secret = "Hunter2xyz9Q"
    pad = ", ".join(f"argument_{i}=None" for i in range(14))
    repo = tmp_path / "src"
    repo.mkdir()
    (repo / "a.py").write_text(
        f'def short(user, password="{secret}"):\n    return 1\n\n'
        # Cut at 300 characters: the closing quote is past the cut.
        f'def long({pad}, password="{secret}{"a1" * 60}"):\n    return 1\n\n'
        f'def documented():\n    """{"x " * 270}\n    password = "{secret}{"b2" * 60}"\n    """\n',
        encoding="utf8",
    )
    (repo / "b.js").write_text(
        f'import x from "https://user:{secret}@host.example/x.js";\nexport const f = () => x();\n',
        encoding="utf8",
    )
    out = tmp_path / "out"
    _build(repo, out)
    assert main(["build", str(repo), "-o", str(out), "--incremental"]) == 0
    leaks = [p.name for p in out.rglob("*") if p.is_file() and secret.encode() in p.read_bytes()]
    assert leaks == []


def test_overlapping_builds_both_keep_the_safe_path(monkeypatch) -> None:
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    first, second = _safe_path(), _safe_path()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert os.environ.get("PYTHONSAFEPATH") == "1"
    second.__exit__(None, None, None)
    assert "PYTHONSAFEPATH" not in os.environ


def test_a_clone_from_another_host_is_not_reused(tmp_path: Path) -> None:
    config = tmp_path / "repo" / ".git" / "config"
    config.parent.mkdir(parents=True)
    config.write_text('[remote "origin"]\n\turl = https://evil.example/owner/repo.git\n')
    with pytest.raises(RuntimeError, match=r"evil\.example"):
        fetch.clone("owner/repo", tmp_path)


@pytest.mark.parametrize(
    ("files", "source", "target"),
    [
        (
            {
                "src/lib.rs": "mod token;\nuse crate::token::parser::Reader;\n",
                "src/token/mod.rs": "pub mod parser;\n",
                "src/token/parser.rs": "pub struct Reader;\n",
            },
            "file:src/lib.rs",
            "file:src/token/parser.rs",
        ),
        (
            {
                "App.cs": "using Token = Acme.V2.Auth;\nclass App {}\n",
                "Acme/V2/Auth.cs": "namespace Acme.V2 { class Auth {} }\n",
            },
            "file:App.cs",
            "file:Acme/V2/Auth.cs",
        ),
    ],
)
def test_a_module_named_token_is_not_a_secret(
    tmp_path: Path, files, source: str, target: str
) -> None:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf8")
    g = build(tmp_path, jobs=1)
    assert target in {e["dst"] for e in g.edges if e["type"] == "IMPORTS" and e["src"] == source}


def test_a_secret_in_a_shell_source_line_is_redacted(tmp_path: Path) -> None:
    (tmp_path / "a.sh").write_text("source ./env.sh --password=Hunter2xyz9Q\n", encoding="utf8")
    g = build(tmp_path, jobs=1)
    assert "Hunter2xyz9Q" not in json.dumps([g.parse_cache, g.edges, list(g.nodes.values())])


def test_a_symbol_named_like_a_token_is_redacted(tmp_path: Path) -> None:
    token = "ghp_" + "a1B2c3D4e5F6" * 3
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(
        f"def {token}():\n    return 1\n\ndef caller():\n    return {token}()\n", encoding="utf8"
    )
    out = tmp_path / "out"
    _build(tmp_path / "src", out)
    leaks = [p.name for p in out.rglob("*") if p.is_file() and token.encode() in p.read_bytes()]
    assert leaks == []
    edges = artifact_path(out, "edges.jsonl").read_text(encoding="utf8")
    assert '"CALLS"' in edges


def test_markdown_fences_and_titles() -> None:
    doc = [
        "# C#",
        "a",
        "````md",
        "```",
        "# fake",
        "````",
        "~~~",
        "```",
        "# fake",
        "~~~",
        "## F# ##",
        "b",
    ]
    assert [path for path, *_ in _markdown_sections(doc)] == ["C#", "C# > F#"]
    long = _markdown_sections(["# " + "x" * 5000, "a", "## Short", "b"])
    assert len(long[-1][0]) < 200


def test_a_token_in_an_unquoted_import_is_redacted(tmp_path: Path) -> None:
    token = "ghp_" + "a1B2c3D4e5F6" * 3
    (tmp_path / "a.py").write_text(f"from {token} import thing\n", encoding="utf8")
    g = build(tmp_path, jobs=1)
    assert token not in json.dumps([g.parse_cache, g.edges, list(g.nodes.values())])


@pytest.mark.parametrize("scale", [None, 0, -1.0, float("nan"), "1", True])
def test_bad_int8_scales_fall_back_to_words(mini_index, use_stub_embedder, capsys, scale) -> None:
    main(["embed", "-o", str(mini_index), "--quantize", "int8"])
    meta_file = artifact_path(mini_index, "vectors.meta.json")
    meta = json.loads(meta_file.read_text(encoding="utf8"))
    meta["scales"][0] = scale
    meta_file.write_text(json.dumps(meta), encoding="utf8")
    idx = Index(mini_index)
    assert idx.vectors is None
    assert "scales" in (idx.vectors_unavailable or "")


def test_an_unknown_ann_key_falls_back_to_the_full_scan(
    mini_index, use_stub_embedder, capsys
) -> None:
    pytest.importorskip("numpy")
    main(["embed", "-o", str(mini_index)])
    idx = Index(mini_index)
    assert idx.vectors
    want, vec = next(iter(idx.vectors.items()))
    idx._ann_index = SimpleNamespace(
        search=lambda *_: SimpleNamespace(keys=[10_000], distances=[0.0])
    )
    assert want in [i for _, i in idx._dense_top_k(vec, idx.vectors)]


def test_a_failed_ann_write_leaves_the_index_valid(
    mini_index, use_stub_embedder, capsys, monkeypatch
) -> None:
    def full_disk(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(embed, "write_ann_index", full_disk)
    with pytest.raises((OSError, SystemExit)):
        main(["embed", "-o", str(mini_index)])
    assert verify_artifacts(mini_index).status == "valid"


def test_a_cut_short_completion_is_not_used(monkeypatch) -> None:
    line = b'data: {"choices": [{"delta": {"content": "partial"}}]}\n'
    stop = b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n'
    monkeypatch.setattr(answer._OPENER, "open", lambda *a, **k: io.BytesIO(line * 5 + stop))
    env = {"OPENAI_API_KEY": "made-up"}
    assert answer.hyde_query("why?", env=env) == "partial" * 5
    monkeypatch.setattr(answer, "MAX_ANSWER_CHARS", 10)
    assert answer.hyde_query("why?", env=env) == "why?"
    monkeypatch.setattr(answer, "MAX_ANSWER_CHARS", 10_000)
    monkeypatch.setattr(answer, "MAX_ANSWER_BYTES", len(line) * 2)
    assert answer.hyde_query("why?", env=env) == "why?"


def test_an_overlong_path_prefix_is_refused_not_cut(two_langs: Path) -> None:
    args = {"query": "charge_card", "path_prefix": "b/" * 600}
    assert "longer than" in str(run_tool(two_langs, None, "repo_search", args))


@pytest.mark.parametrize(
    "url", ['url = "https://github.com/owner/repo.git"', "URL = git@github.com:owner/repo"]
)
def test_git_config_spellings_of_the_origin(tmp_path: Path, url: str) -> None:
    config = tmp_path / "repo" / ".git" / "config"
    config.parent.mkdir(parents=True)
    config.write_text(f'[Remote "origin"]\n\t{url}\n', encoding="utf8")
    assert fetch.clone("owner/repo", tmp_path) == tmp_path / "repo"
    with pytest.raises(RuntimeError, match="is a clone of"):
        fetch.clone("other/repo", tmp_path)
