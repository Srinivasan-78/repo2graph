"""Review pass: the MCP server hides --secret-dir content everywhere and keeps repo_read's ceiling."""

import json

from repo2graph.cli import main
from repo2graph.mcp import common
from repo2graph.mcp.server import run_tool
from repo2graph.mcp.tools import read_resource
from repo2graph.query import Index


def _index(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / "private").mkdir(parents=True)
    calls = "\n".join(f"def use{i}():\n    return leak_fn()\n" for i in range(6))
    (repo / "private" / "s.py").write_text("def leak_fn():\n    return 1\n", encoding="utf8")
    (repo / "app.py").write_text(f"from private.s import leak_fn\n\n{calls}", encoding="utf8")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out)])
    capsys.readouterr()
    return repo, out


def test_stats_and_manifest_resources_hide_server_secret_dirs(tmp_path, capsys, monkeypatch):
    _repo, out = _index(tmp_path, capsys)
    index = Index(out)
    assert "private/s.py" in read_resource(index, "repo2graph://stats")[0]  # built before the rule
    monkeypatch.setitem(common.SECRET_RULES, "dirs", ["private"])
    for name in ("stats", "manifest"):
        text, _mime = read_resource(index, f"repo2graph://{name}")
        assert "private/" not in text, name
        json.loads(text)


def test_neighbours_do_not_walk_through_or_start_from_hidden_nodes(tmp_path, capsys, monkeypatch):
    repo, out = _index(tmp_path, capsys)
    monkeypatch.setitem(common.SECRET_RULES, "dirs", ["private"])
    text = run_tool(out, repo, "repo_neighbours", {"node_id": "file:app.py", "hops": 3})
    assert "private" not in text
    assert common._path_secret(Index(out), "dir:private")


def test_repo_read_stays_under_its_ceiling_with_a_stale_note(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    body = "".join(f"def f{i}():\n    return {i}  # {'x' * 60}\n" for i in range(600))
    (repo / "big.py").write_text(body, encoding="utf8")
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out)])
    capsys.readouterr()
    (repo / "new.py").write_text("def g():\n    return 1\n", encoding="utf8")  # index now stale
    text = run_tool(out, None, "repo_read", {"path": "big.py", "start_line": 1, "end_line": 1200})
    assert text.startswith("_note:"), text[:200]
    assert len(text) <= common.MCP_MAX_READ_CHARS
