"""Regressions from a first-time-user pass over `repo2graph-mcp` (findings 23-53).

Each test names the finding it pins. Handler-level wherever possible, so the
`mcp` SDK is only needed by the tests that exercise its error type.
"""

from __future__ import annotations

import importlib
import io
import json
import shutil
from pathlib import Path

import pytest

from repo2graph.audit import AuditConfig, AuditLogger
from repo2graph.cli import main as cli_main
from repo2graph.mcp import common, retrieval, tools
from repo2graph.mcp.schemas import ToolError
from repo2graph.query import Index

# `repo2graph.mcp.server` the module: the package's `server` attribute is the tool registry.
server = importlib.import_module("repo2graph.mcp.server")

AUTH = '''"""Auth module, with enough module-level text to make a residual chunk."""
import hashlib

GREETING = "hello from the module level of auth"


def hash_password(pw):
    return hashlib.sha256(pw.encode()).hexdigest()


class User:
    def login(self, pw):
        return hash_password(pw)
'''

UTIL = """export function add(a: number, b: number): number {
  return a + b;
}

export class Calc {
  plus(a: number, b: number): number {
    return add(a, b);
  }
}
"""


def _write_repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "web").mkdir()
    (repo / "app" / "auth.py").write_text(AUTH, encoding="utf8", newline="\n")
    (repo / "web" / "util.ts").write_text(UTIL, encoding="utf8", newline="\n")
    return repo


@pytest.fixture
def built(tmp_path):
    repo = _write_repo(tmp_path)
    out = repo / ".r2g"
    cli_main(["build", str(repo), "-o", str(out), "--formats", "jsonl,overview"])
    return repo, out


@pytest.fixture
def idx(built):
    return Index(built[1])


# --- #23: the 12,000-token ceiling is honest against a real tokenizer.


def test_23_search_fills_below_the_budget_by_the_token_margin(idx, monkeypatch):
    seen = {}
    real = idx.pack_context

    def spy(query, **kw):
        seen.update(kw)
        return real(query, **kw)

    monkeypatch.setattr(idx, "pack_context", spy)
    budget = 1200
    retrieval.tool_repo_search(idx, "hash password login add", budget_tokens=budget)
    # Filled to budget / 1.2 estimated tokens, never up to the budget itself.
    assert seen["budget_tokens"] == 1000


# --- #25: the default audit level records refused calls, not only exceptions.


def test_25_errors_level_audits_a_tool_error(built):
    _repo, out = built
    sink = io.StringIO()
    audit = AuditLogger(AuditConfig(level="errors"), stream=sink)
    reply = server.run_tool(out, None, "repo_read", {"path": "../etc/passwd"}, audit=audit)
    assert isinstance(reply, ToolError)
    record = json.loads(sink.getvalue().strip().splitlines()[-1])
    assert record["outcome"] == "error"
    assert record["error"].startswith("ToolError: repo_read refuses")
    sink.truncate(0)
    server.run_tool(out, None, "repo_map", {}, audit=audit)
    assert sink.getvalue() == ""  # a success is still not recorded at `errors`


# --- #26: repo_read widens every citation, a file's residual lines included.


def test_26_read_serves_module_level_lines(idx):
    text = retrieval.tool_repo_read(idx, "app/auth.py")
    assert not isinstance(text, ToolError), text
    assert "### [cite: app/auth.py:1-1]" in text
    assert '"""Auth module' in text
    # Lines 1-6 are the residual (imports, a constant), 7-8 a function.
    whole = retrieval.tool_repo_read(idx, "app/auth.py", start_line=1, end_line=8)
    assert "### [cite: app/auth.py:1-8]" in whole
    assert "_note" not in whole  # no gap where the residual used to be
    assert 'GREETING = "hello' in whole and "def hash_password" in whole


def test_26_read_errors_name_the_indexed_spans_or_the_missing_file(idx):
    missing = retrieval.tool_repo_read(idx, "app/nope.py")
    assert isinstance(missing, ToolError) and "is not a file in this index" in missing
    blank = retrieval.tool_repo_read(idx, "app/auth.py", start_line=500)
    assert isinstance(blank, ToolError)
    assert "It has lines 1-" in blank and "indexing" not in blank


# --- #27: annotations say read-only once the index exists.


def _capture_server(monkeypatch):
    mcp = pytest.importorskip("mcp")
    import mcp.server as mcp_server

    captured: dict = {}

    class Capture:
        def __init__(self, name, version=None, **handlers):
            captured.update(handlers)

    monkeypatch.setattr(mcp_server, "Server", Capture)
    return mcp, captured


def _read_only(tools_list, name):
    tool = next(t for t in tools_list if t.name == name)
    return tool.annotations.read_only_hint


def test_27_annotations_follow_whether_an_index_exists(built, monkeypatch, tmp_path):
    import asyncio

    _mcp, captured = _capture_server(monkeypatch)
    repo, out = built
    server.build_mcp_server(out, repo)
    listed = asyncio.run(captured["on_list_tools"](None, None)).tools
    assert _read_only(listed, "repo_search") is True

    server.build_mcp_server(tmp_path / "no-index-yet", repo)
    listed = asyncio.run(captured["on_list_tools"](None, None)).tools
    assert _read_only(listed, "repo_search") is False
    assert _read_only(listed, "repo_build_status") is True


def test_27_an_index_the_server_built_stays_write_capable(built, monkeypatch, tmp_path):
    """The server refreshes its own index on disk after a source edit, so it is not read-only."""
    import asyncio

    from repo2graph import tasks

    _mcp, captured = _capture_server(monkeypatch)
    repo, _out = built
    auto = tmp_path / "auto"
    tasks.build_index(repo, auto)
    server.build_mcp_server(auto, repo)
    listed = asyncio.run(captured["on_list_tools"](None, None)).tools
    assert _read_only(listed, "repo_search") is False


# --- #28: a bad resource URI or prompt is invalid params with its reason.


def test_28_resource_and_prompt_errors_are_invalid_params(built, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    mcp, captured = _capture_server(monkeypatch)
    _repo, out = built
    server.build_mcp_server(out)
    with pytest.raises(mcp.MCPError) as bad_uri:
        asyncio.run(captured["on_read_resource"](None, SimpleNamespace(uri="repo2graph://zzz")))
    assert bad_uri.value.error.code == -32602
    assert "unknown resource" in bad_uri.value.error.message
    with pytest.raises(mcp.MCPError) as bad_prompt:
        asyncio.run(captured["on_get_prompt"](None, SimpleNamespace(name="nope", arguments={})))
    assert bad_prompt.value.error.code == -32602
    assert "unknown prompt" in bad_prompt.value.error.message


# --- #44: repo_find_symbol takes what repo_neighbours takes; kinds line up.


def _found(text):
    return [r["node_id"] for r in json.loads(text)]


def test_44_find_symbol_takes_qualified_names_ids_and_paths(idx):
    assert _found(retrieval.tool_repo_find_symbol(idx, "User.login")) == [
        "sym:app/auth.py::User.login"
    ]
    assert _found(retrieval.tool_repo_find_symbol(idx, "app/auth.py")) == ["file:app/auth.py"]
    assert _found(retrieval.tool_repo_find_symbol(idx, "./web/util.ts")) == ["file:web/util.ts"]
    assert _found(retrieval.tool_repo_find_symbol(idx, "sym:app/auth.py::hash_password")) == [
        "sym:app/auth.py::hash_password"
    ]


def test_44_kind_filter_is_case_insensitive_and_method_means_method(idx):
    py = retrieval.tool_repo_find_symbol(idx, "login", kind="METHOD")
    assert _found(py) == ["sym:app/auth.py::User.login"]  # Python says `function`
    ts = retrieval.tool_repo_find_symbol(idx, "plus", kind="function")
    assert _found(ts) == ["sym:web/util.ts::Calc.plus"]  # TypeScript says `method`
    assert _found(retrieval.tool_repo_find_symbol(idx, "hash_password", kind="method")) == []


# --- #45: arguments the tool could not use are noted, not swallowed.


def test_45_wrong_and_unknown_arguments_are_noted(idx):
    text = tools.dispatch(
        idx,
        "repo_search",
        {"query": "login", "detail": "bogus", "repo_map": "yes", "qury": 1},
    )
    assert "_note: ignored unknown argument(s) qury" in text
    assert "_note: detail='bogus' is not one of code, outline; used code._" in text
    assert "_note: repo_map='yes' is not true or false" in text
    text = tools.dispatch(idx, "repo_neighbours", {"node_id": "add", "min_confidence": "high"})
    assert "_note: min_confidence='high' is not a number" in text
    text = tools.dispatch(idx, "repo_search", {"query": 123, "detail": "outline"})
    assert "_note: query=123 is not a string; read it as '123'._" in text
    refused = tools.dispatch(idx, "repo_neighbours", {"nodeid": "x"})
    assert isinstance(refused, ToolError) and refused.startswith("_note: ignored unknown")


def test_45_long_query_is_noted_and_no_match_is_not_blamed_on_budget(idx):
    text = retrieval.tool_repo_search(idx, "zzqx" * 1500, repo_map=False)
    assert text.startswith("_note: query is longer than 4000 characters")
    assert "No matches" in text and "budget" not in text.split("._\n\n")[-1]


# --- #46: language aliases and one path form across tools.


def test_46_lang_aliases_and_unknown_language_note(idx):
    assert "auth.py" in retrieval.tool_repo_search(idx, "login", lang="py", detail="outline")
    assert "util.ts" in retrieval.tool_repo_search(idx, "add", lang="TS", detail="outline")
    cobol = retrieval.tool_repo_search(idx, "login", lang="cobol", detail="outline")
    assert "it holds python, typescript" in cobol


def test_46_dot_slash_paths_work_everywhere(idx):
    found = retrieval.tool_repo_find_symbol(idx, "add", path_prefix="./web")
    assert _found(found) == ["sym:web/util.ts::add"]
    read = retrieval.tool_repo_read(idx, "./web/util.ts", start_line=1, end_line=3)
    assert "### [cite: web/util.ts:1-3]" in read


# --- #47: index-free tools never build; build_status keeps its shape.


def test_47_cache_stats_does_not_build(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path)
    out = tmp_path / "idx"

    def no_build(*_a, **_k):
        raise AssertionError("repo_cache_stats started a build")

    monkeypatch.setattr("repo2graph.mcp._build_index", no_build, raising=False)
    monkeypatch.setattr(common, "_build_index", no_build)
    text = server.run_tool(out, repo, "repo_cache_stats", {})
    assert json.loads(text)["hits"] == 0
    assert not out.exists()


def test_47_build_status_without_async_keeps_the_documented_shape():
    reply = tools.tool_build_status(None, "x" * 300)
    assert isinstance(reply, ToolError)
    body = json.loads(reply)
    assert set(body) == {"task_id", "status", "error"}
    assert body["status"] == "unknown" and len(body["task_id"]) <= 64


# --- #48: a build past its estimate says so instead of sitting at eta 0.


def test_48_overrun_build_reports_overrun_not_eta_zero(monkeypatch):
    from repo2graph.tasks import BuildTask

    task = BuildTask(estimated_s=1.0)
    monkeypatch.setattr(task, "_elapsed", lambda: 31.0)
    snap = common.build_snapshot(task)
    assert snap["progress_pct"] == 99 and snap["eta_s"] is None
    assert snap["overrun_s"] == 30
    fresh = BuildTask(estimated_s=100.0)
    monkeypatch.setattr(fresh, "_elapsed", lambda: 0.0)
    snap = common.build_snapshot(fresh)
    assert snap["overrun_s"] is None and snap["eta_s"] > 0


# --- #49: the --no-auto-build hint is a command you can paste.


def test_49_missing_index_hint_quotes_a_real_path(tmp_path):
    out = tmp_path / "sp ace" / ".r2g"
    out.parent.mkdir()
    with pytest.raises(SystemExit) as exc:
        common.open_index(out)
    message = str(exc.value)
    assert "<path>" not in message
    assert f'repo2graph build "{out.parent}" -o "{out}"' in message


# --- #50: nonsense flag values are refused; --version exists.


@pytest.mark.parametrize(
    "argv",
    [["--cache-size", "-5"], ["--cache-ttl", "-1"], ["--port", "99999"], ["--port", "0"]],
)
def test_50_out_of_range_flags_are_refused(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        server.main(argv)
    assert exc.value.code == 2
    assert "must be" in capsys.readouterr().err


def test_50_version_flag(capsys):
    from repo2graph import __version__

    with pytest.raises(SystemExit) as exc:
        server.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"repo2graph-mcp {__version__}"


# --- #51: an index deleted under a running server is noted.


def test_51_deleted_index_is_noted(tmp_path):
    repo = _write_repo(tmp_path)
    out = tmp_path / "idx"
    cli_main(["build", str(repo), "-o", str(out), "--formats", "jsonl,overview"])
    assert "GONE" not in server.run_tool(out, None, "repo_find_symbol", {"name": "add"})
    shutil.rmtree(out)
    text = server.run_tool(out, None, "repo_find_symbol", {"name": "add"})
    assert text.startswith(server.GONE_NOTE)


# --- #52: resources before a build, non-ASCII JSON, repo_read's own cap.


def test_52_every_resource_is_listed_before_the_first_build(tmp_path):
    names = [r["name"] for r in tools.list_resources(tmp_path / "not-built")]
    assert names == ["map", "stats", "manifest"]


def test_52_json_replies_keep_non_ascii():
    assert common.dumps({"name": "café_überprüfen"}) == '{"name":"café_überprüfen"}'


def test_52_repo_read_cap_includes_its_notes(idx, monkeypatch):
    monkeypatch.setattr(retrieval, "MCP_MAX_READ_CHARS", 300)
    text = retrieval.tool_repo_read(idx, "app/auth.py", start_line="one", end_line=13)
    assert "_note: start_line='one'" in text and "ceiling; truncated" in text
    assert len(text) <= 300


def test_repo_read_of_a_residual_never_serves_a_key_body(tmp_path):
    """A range inside a module-level PEM literal must not leak its base64 lines,
    even from an index built with redaction off."""
    from repo2graph.cli import main
    from repo2graph.mcp.tools import dispatch
    from repo2graph.query import Index

    src = tmp_path / "src"
    src.mkdir()
    (src / "k.py").write_text(
        'KEY = """-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAsecretbody\n'
        'QWERTYUIOPsecretbody2\n-----END RSA PRIVATE KEY-----"""\n\n\n'
        "def f():\n    return KEY\n",
        encoding="utf-8",
    )
    out = tmp_path / "idx"
    assert main(["build", str(src), "-o", str(out), "--secret-policy", "off"]) == 0
    reply = dispatch(Index(out), "repo_read", {"path": "k.py", "start_line": 2, "end_line": 3})
    assert "secretbody" not in reply


def test_a_string_boolean_the_handler_accepts_gets_no_default_note():
    from repo2graph.mcp.tools import _arg_notes

    assert _arg_notes("repo_blast_radius", {"node_id": "x", "include_cochange": "false"}) == ""
    # The handler notes a non-boolean itself, naming the default it used; a
    # generic note on top contradicted it (test_self_checked_arguments_get_one_true_note).
    assert _arg_notes("repo_blast_radius", {"node_id": "x", "include_cochange": "maybe"}) == ""


def test_repo_read_ceiling_counts_the_dispatch_notes(built):
    from repo2graph.mcp.common import MCP_MAX_READ_CHARS
    from repo2graph.mcp.retrieval import tool_repo_read

    _repo, out = built
    from repo2graph.query import Index

    idx = Index(out)
    path = next(c["path"] for c in idx.chunks if c.get("path"))
    text = tool_repo_read(idx, path, 1, 100000, reserve_chars=MCP_MAX_READ_CHARS - 50)
    assert len(str(text)) <= 50 + 400  # the truncation note itself may exceed a tiny room
