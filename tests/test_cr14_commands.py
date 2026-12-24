"""Regression tests for the r14 command-surface review: git history,
network/git/model errors, cut-off answers, watch, shallow clones, names in
Markdown and credentials in URLs."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
from test_answer_limits import PACK, only_provider, serve

import repo2graph.answer as answer
from repo2graph import embed, tasks
from repo2graph.cli import main
from repo2graph.export import make_paths, push, write_overview, write_overview_human
from repo2graph.fetch import index_github
from repo2graph.graph import Graph, build
from repo2graph.graphdiff import build_changelog_markdown
from repo2graph.integrity import get_source_provenance

#: Built at run time: no credential-shaped literal in the file.
PASSWORD = "hun" + "ter2" + "pw"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Ann", "-c", "user.email=a@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        encoding="utf8",
    ).stdout


def commit(repo: Path, message: str, **files: str) -> None:
    for name, text in files.items():
        path = repo / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


def cochange(g: Graph) -> set[tuple[str, str, int]]:
    return {(e["src"], e["dst"], e["count"]) for e in g.edges if e["type"] == "CO_CHANGE"}


# ------------------------------------------------------------------ 1: paths --


def test_history_of_a_subdirectory_uses_its_own_paths(tmp_path):
    git(tmp_path, "init", "-q")
    for i in range(4):
        commit(tmp_path, "root", **{"a.py": f"x={i}\n", "b.py": f"x={i}\n"})
    commit(tmp_path, "sub", **{"sub__a.py": "y=1\n"})
    commit(tmp_path, "sub", **{"sub__b.py": "y=1\n"})
    for i in range(3):
        commit(tmp_path, "pair", **{"sub__c.py": f"z={i}\n", "sub__d.py": f"z={i}\n"})

    g = build(tmp_path / "sub", git_history=100, git_authors=True)

    assert cochange(g) == {("file:c.py", "file:d.py", 3)}
    assert g.nodes["file:a.py"]["authors"] == [{"name": "Ann", "commits": 1}]


@pytest.mark.skipif(sys.platform == "win32", reason='Windows cannot name a file q"x.py')
def test_a_quoted_name_keeps_its_history_whatever_the_log_settings(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "log.showRoot", "false")
    for i in range(3):
        commit(tmp_path, "pair", **{'q"x.py': f"x={i}\n", "b.py": f"x={i}\n"})

    g = build(tmp_path, git_history=100)

    assert cochange(g) == {("file:b.py", 'file:q"x.py', 3)}


def test_an_index_directory_below_the_checkout_root_is_not_dirt(tmp_path):
    git(tmp_path, "init", "-q")
    commit(tmp_path, "one", **{"sub__a.py": "x=1\n"})
    main(["build", str(tmp_path / "sub"), "-o", str(tmp_path / "sub" / ".r2g")])

    assert get_source_provenance(tmp_path / "sub")["dirty"] is False


# ------------------------------------------------------------------- 8: shallow


def test_a_shallow_clone_credits_no_one_for_its_boundary_commit(tmp_path, capsys):
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q")
    commit(src, "one", **{"a.py": "x=1\n", "b.py": "x=1\n"})
    commit(src, "two", **{"a.py": "x=2\n"})
    commit(src, "three", **{"a.py": "x=3\n"})

    for depth, a_commits in ((1, 0), (2, 1)):
        clone = tmp_path / f"d{depth}"
        git(tmp_path, "clone", "-q", "--depth", str(depth), src.as_uri(), str(clone))
        g = build(clone, git_history=100, git_authors=True, cochange_min=1)

        assert not cochange(g)
        assert g.stats["cochange_sampled_commits"] == depth - 1
        assert "authors" not in g.nodes["file:b.py"]
        authors = g.nodes["file:a.py"].get("authors", [])
        assert sum(a["commits"] for a in authors) == a_commits
        assert "is a shallow clone" in capsys.readouterr().err


# ------------------------------------------------------- 3, 4: network answers


def sse(*events: dict) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode("utf8") + b"\n\n" for e in events)


def ndjson(*events: dict) -> bytes:
    return b"".join(json.dumps(e).encode("utf8") + b"\n" for e in events)


OPENAI = {"choices": [{"delta": {"content": "part"}}]}
CLAUDE = {"type": "content_block_delta", "delta": {"text": "part"}}
GEMINI = {"candidates": [{"content": {"parts": [{"text": "part"}]}}]}
OLLAMA = {"message": {"content": "part"}, "done": False}
STOP = {"type": "message_stop"}


def claude_stop(reason: str) -> dict:
    return {"type": "message_delta", "delta": {"stop_reason": reason}}


CUT = {
    "openai-length": (
        "openai",
        sse(OPENAI, {"choices": [{"delta": {}, "finish_reason": "length"}]}),
    ),
    "openai-eof": ("openai", sse(OPENAI)),
    "openai-error": ("openai", sse(OPENAI, {"error": {"message": "overloaded"}})),
    "anthropic-max": ("anthropic", sse(CLAUDE, claude_stop("max_tokens"), STOP)),
    "anthropic-error": (
        "anthropic",
        sse(CLAUDE, {"type": "error", "error": {"type": "overloaded_error"}}),
    ),
    "anthropic-eof": ("anthropic", sse(CLAUDE)),
    "gemini-max": ("gemini", sse(GEMINI, {"candidates": [{"finishReason": "MAX_TOKENS"}]})),
    "gemini-eof": ("gemini", sse(GEMINI)),
    "ollama-length": ("ollama", ndjson(OLLAMA, {"done": True, "done_reason": "length"})),
    "ollama-eof": ("ollama", ndjson(OLLAMA)),
}
WHOLE = {
    "openai": sse(OPENAI, {"choices": [{"delta": {}, "finish_reason": "stop"}]}),
    "anthropic": sse(CLAUDE, claude_stop("end_turn"), STOP),
    "gemini": sse(GEMINI, {"candidates": [{"finishReason": "STOP"}]}),
    "ollama": ndjson(OLLAMA, {"done": True, "done_reason": "stop"}),
}


def use(monkeypatch, provider: str) -> None:
    value = "http://127.0.0.1:11434" if provider == "ollama" else "k" * 24
    only_provider(monkeypatch, answer.PROVIDER_MAP[provider], value)


@pytest.mark.parametrize("case", sorted(CUT))
def test_a_stream_the_provider_did_not_finish_is_incomplete(monkeypatch, capsys, case):
    provider, body = CUT[case]
    use(monkeypatch, provider)
    serve(monkeypatch, body)

    text = answer.stream_answer(PACK, out=io.StringIO())

    assert str(text) == "part" and text.complete is False
    assert "the answer above is incomplete" in capsys.readouterr().err
    serve(monkeypatch, body)
    assert answer.hyde_query("where", provider=provider) == "where"
    assert "the reply was not used" in capsys.readouterr().err


@pytest.mark.parametrize("provider", sorted(WHOLE))
def test_a_finished_stream_is_complete(monkeypatch, provider):
    use(monkeypatch, provider)
    serve(monkeypatch, WHOLE[provider])
    assert answer.stream_answer(PACK, out=io.StringIO()).complete is True
    serve(monkeypatch, WHOLE[provider])
    assert answer.hyde_query("where", provider=provider) == "part"


class Broken(io.BytesIO):
    """A response body that raises `exc` once its bytes are served."""

    def __init__(self, body: bytes, exc: Exception) -> None:
        super().__init__(body)
        self.exc = exc

    def read(self, size=-1):
        block = super().read(size)
        if not block:
            raise self.exc
        return block


class Opener:
    def __init__(self, body: bytes, exc: Exception) -> None:
        self.body, self.exc = body, exc

    def open(self, req, timeout=None):
        if not self.body:
            raise self.exc
        return Broken(self.body, self.exc)


def http_exceptions():
    import http.client

    return [http.client.BadStatusLine("garbage"), http.client.IncompleteRead(b"x")]


@pytest.mark.parametrize("exc", http_exceptions(), ids=lambda e: type(e).__name__)
def test_a_garbled_http_reply_is_a_message(monkeypatch, capsys, tmp_path, exc):
    use(monkeypatch, "ollama")
    monkeypatch.setattr(answer, "_OPENER", Opener(b"", exc))
    with pytest.raises(SystemExit, match=f"ollama request failed: {type(exc).__name__}"):
        answer.stream_answer(PACK, out=io.StringIO())
    assert answer.hyde_query("where") == "where"

    monkeypatch.setattr(answer, "_OPENER", Opener(ndjson(OLLAMA), exc))
    text = answer.stream_answer(PACK, out=io.StringIO())
    assert str(text) == "part" and text.complete is False
    assert "connection failed" in capsys.readouterr().err

    cypher = tmp_path / "graph.cypher"
    cypher.write_text("MERGE (n);\n", encoding="utf8")
    monkeypatch.setattr(answer, "_OPENER", Opener(b"", exc))
    with pytest.raises(RuntimeError, match="neo4j push stopped after 0 of 1"):
        push(cypher, "http://127.0.0.1:7474", env={})


# ----------------------------------------------------------------- 5: github --


@pytest.mark.parametrize("ref", ["HEAD~1", "--upload-pack=x"])
def test_github_refuses_a_ref_in_one_line(tmp_path, ref):
    with pytest.raises(SystemExit, match=r"^error: not a valid git ref"):
        main(["github", "o/r", "-o", str(tmp_path / "out"), f"--ref={ref}"])


def test_github_refuses_an_output_holding_the_kept_clone_in_one_line(tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    with pytest.raises(SystemExit, match=r"^error: Refusing"):
        main(["github", "o/r", "-o", str(keep), "--keep-clone", str(keep)])


def test_github_reports_an_unusable_clone_folder_in_one_line(tmp_path):
    (tmp_path / "file").write_text("x", encoding="utf8")
    with pytest.raises(SystemExit, match=r"^error: "):
        main(["github", "o/r", "-o", str(tmp_path / "o"), "--keep-clone", str(tmp_path / "file")])


def test_github_does_not_hide_a_programming_error(monkeypatch, tmp_path):
    def bug(*_a, **_k):
        raise ValueError("a bug")

    monkeypatch.setattr("repo2graph.fetch.clone", bug)
    with pytest.raises(ValueError, match="a bug"):
        index_github("o/r", tmp_path / "out")
    with pytest.raises(ValueError, match="a bug"):
        main(["github", "o/r", "-o", str(tmp_path / "out")])


# ----------------------------------------------------------------- 6: models --


class Unloadable:
    def __init__(self, *_a, **_k):
        raise OSError("We couldn't connect to the hub")


class Unencodable:
    def __init__(self, *_a, **_k):
        pass

    def encode(self, texts):
        raise RuntimeError("CUDA out of memory")


class WrongCount(Unencodable):
    def encode(self, texts):
        return []


@pytest.mark.parametrize(
    ("model", "message"),
    [
        (Unloadable, "could not load embedding model"),
        (Unencodable, "could not embed with"),
        (WrongCount, "embedder returned 0 vectors"),
    ],
)
def test_a_model_that_fails_is_a_message(monkeypatch, capsys, tmp_path, model, message):
    (tmp_path / "a.py").write_text("def f():\n    pass\n", encoding="utf8")
    out = tmp_path / "idx"
    assert main(["build", str(tmp_path), "-o", str(out)]) == 0
    fake = types.ModuleType("sentence_transformers")
    fake.SentenceTransformer = model  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake)

    # A load failure exits where the model is made; an encode failure in `main`.
    try:
        code, said = main(["embed", "-o", str(out)]), ""
    except SystemExit as exc:
        code, said = 1, str(exc)
    assert code == 1 and message in said + capsys.readouterr().err


def test_a_model_load_failure_is_a_runtime_error(monkeypatch):
    fake = types.ModuleType("sentence_transformers")
    fake.SentenceTransformer = Unloadable  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake)

    with pytest.raises(RuntimeError, match="OSError"):
        embed.default_embedder()


# ------------------------------------------------------------------ 7: watch --


def test_watch_survives_a_failed_rebuild(monkeypatch, tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def a():\n    pass\n", encoding="utf8")
    config = repo / ".repo2graph.toml"
    out = tmp_path / "out"
    seen: list[int] = []

    def watch(take, rebuild, **_kw):
        config.write_text("exclude = [\n", encoding="utf8")
        seen.append(rebuild())
        config.unlink()
        repo.rename(tmp_path / "moved")
        seen.append(rebuild())
        (tmp_path / "moved").rename(repo)
        (repo / "b.py").write_text("def b():\n    pass\n", encoding="utf8")
        seen.append(rebuild())
        raise KeyboardInterrupt

    monkeypatch.setattr(tasks, "watch", watch)
    assert main(["build", str(repo), "-o", str(out), "--watch"]) == 0

    assert seen == [1, 1, 0]
    err = capsys.readouterr().err
    assert "error: rebuild failed" in err and "not valid TOML" in err
    assert "stopped watching" in err
    assert "b.py" in make_paths(out, "nodes.jsonl")[0].read_text(encoding="utf8")


# --------------------------------------------------------------- 9: Markdown --


def test_names_are_written_to_markdown_as_they_are(tmp_path):
    from repo2graph.export import md_name

    assert md_name("src/a_b.py") == "src/a_b.py"
    assert md_name("src/__init__.py") == "`src/__init__.py`"
    assert md_name("a|b.py", cell=True) == "`a\\|b.py`"
    assert md_name("a`b") == "``a`b``"

    g = Graph(tmp_path, "my_*repo*")
    for name in ("__init__.py", "a|b.py"):
        g.add_node(f"file:{name}", type="file", path=name, lang="python")
    g.add_edge("file:__init__.py", "file:a|b.py", "IMPORTS")
    g.add_edge("file:a|b.py", "file:__init__.py", "IMPORTS")
    g.add_edge("file:__init__.py", "file:a|b.py", "CO_CHANGE", count=3)

    write_overview_human(g, tmp_path / "human.md", sha="")
    human = (tmp_path / "human.md").read_text(encoding="utf8")
    assert "# Repo overview: `my_*repo*`" in human
    assert "| `__init__.py` | `a\\|b.py` | 3 |" in human
    assert "| `a\\|b.py` | 2 | IMPORTS |" in human

    write_overview(g, tmp_path / "agent.md")
    agent = (tmp_path / "agent.md").read_text(encoding="utf8")
    assert "- `__init__.py` (in=1)" in agent

    changes = build_changelog_markdown(g, [], [], None, None, "2026-01-01")
    assert "- `file:__init__.py`  (file)" in changes


# ------------------------------------------------------------ 10: credentials --


@pytest.mark.parametrize(
    "url",
    [
        f"http://bob:{PASSWORD}@10.0.0.5:11434",
        f"bob:{PASSWORD}@10.0.0.5:11434",
        f"http://bob:{PASSWORD}/x@10.0.0.5",
        f"http://bob:{PASSWORD}#x@[::1",
    ],
)
def test_ollama_credentials_are_refused_without_being_printed(capsys, url):
    from repo2graph.integrity import hide_userinfo

    with pytest.raises(SystemExit) as err:
        answer._ollama_base(url)
    assert "must not carry credentials" in str(err.value)
    assert PASSWORD not in str(err.value) + capsys.readouterr().err
    assert PASSWORD not in hide_userinfo(url)


def test_a_malformed_ollama_host_is_a_message():
    with pytest.raises(SystemExit, match="must be an http"):
        answer._ollama_base("http://[::1")


@pytest.mark.parametrize("uri", [f"neo4j:{PASSWORD}@db:7474", f"http://neo4j:{PASSWORD}/#@db"])
def test_neo4j_credentials_are_never_printed(tmp_path, uri):
    with pytest.raises(ValueError) as err:
        push(tmp_path / "graph.cypher", uri, env={})
    assert PASSWORD not in str(err.value)


@pytest.mark.parametrize(
    "remote",
    [
        f"https://bob:{PASSWORD}@example.com/o/r.git",
        f"HTTPS://bob:{PASSWORD}@example.com/o/r.git",
        f"//bob:{PASSWORD}@example.com/o/r.git",
        f"https://{PASSWORD}:x-oauth-basic@example.com/o/r.git",
    ],
)
def test_a_stored_remote_url_holds_no_credential(tmp_path, remote):
    git(tmp_path, "init", "-q")
    commit(tmp_path, "one", **{"a.py": "x=1\n"})
    git(tmp_path, "config", "remote.origin.url", remote)

    stored = get_source_provenance(tmp_path)["remote_url"]

    assert PASSWORD not in stored and "example.com/o/r.git" in stored


def test_a_server_url_with_credentials_is_refused(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GITHUB_SERVER_URL", f"http://bob:{PASSWORD}@127.0.0.1:9")
    with pytest.raises(SystemExit, match="must not carry credentials") as err:
        main(["github", "o/r", "-o", str(tmp_path / "out")])
    assert PASSWORD not in str(err.value) + capsys.readouterr().err


def test_history_of_a_subdirectory_counts_only_its_own_commits(tmp_path):
    from repo2graph.cochange import add_cochange
    from repo2graph.graph import Graph

    def git(*args: str) -> None:
        identity = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
        off = ["-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *identity, *off, *args], check=True)

    git("init", "-q")
    sub = tmp_path / "sub"
    sub.mkdir()
    for i in range(3):
        for name in ("a.py", "b.py"):
            (sub / name).write_text(f"x = {i}\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", f"both {i}")
    for i in range(12):
        (tmp_path / "other.py").write_text(f"x = {i}\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", f"other {i}")

    graph = Graph(sub, "x")
    add_cochange(graph, sub, 10, {"a.py", "b.py"}, min_pairs=3)
    assert graph.stats["cochange_sampled_commits"] == 3
    assert [e["type"] for e in graph.edges] == ["CO_CHANGE"]
