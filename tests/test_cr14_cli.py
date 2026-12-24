"""Regression tests for the last review of the CLI and MCP surface."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from repo2graph import cli_build
from repo2graph.cli import main
from repo2graph.lock import BuildLock
from repo2graph.mcp import common, retrieval
from repo2graph.mcp.server import run_tool
from repo2graph.query import Index
from repo2graph.tasks import build_index


@pytest.fixture
def served(tmp_path: Path):
    """An auto-built index, its next generation, and a call the server has answered once."""
    repo, later = tmp_path / "repo", tmp_path / "later"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf8", newline="\n")
    out = repo / ".r2g"

    def call() -> str:
        return str(run_tool(out, repo, "repo_find_symbol", {"name": "f"}))

    assert "sym:m.py::f" in call()
    build_index(repo, later)
    return out, later, call


def _during_publish(out: Path, call, breaker, finish) -> str:
    """What `call` answers while a build holds the lock with the index half swapped."""
    half_way = threading.Event()

    def publish() -> None:
        with BuildLock(out):
            try:
                breaker()
            finally:
                half_way.set()
            time.sleep(0.5)
            finish()

    writer = threading.Thread(target=publish)
    writer.start()
    try:
        assert half_way.wait(30)
        return call()
    finally:
        writer.join()


def test_a_half_swapped_index_is_not_called_foreign(served, tmp_path):
    out, later, call = served

    def new_agent() -> None:
        os.rename(out / "agent", tmp_path / "old-agent")
        shutil.copytree(later / "agent", out / "agent")

    def new_local() -> None:
        shutil.copy(later / "local.json", out / "local.json")

    said = _during_publish(out, call, new_agent, new_local)
    assert "sym:m.py::f" in said and "foreign" not in said


def test_a_manifest_mid_swap_is_not_an_interrupted_build(served, tmp_path):
    out, _later, call = served
    manifest, aside = out / "agent" / "manifest.json", tmp_path / "manifest.json"
    said = _during_publish(
        out, call, lambda: os.rename(manifest, aside), lambda: os.rename(aside, manifest)
    )
    assert "sym:m.py::f" in said and "interrupted" not in said


def test_an_index_being_swapped_is_not_reported_gone(served, tmp_path):
    out, _later, call = served
    aside = tmp_path / "aside"
    said = _during_publish(out, call, lambda: os.rename(out, aside), lambda: os.rename(aside, out))
    assert "sym:m.py::f" in said
    assert "gone from disk" not in said and "refreshed while this call ran" in said


def test_a_damaged_index_nobody_is_publishing_is_still_refused(served):
    out, _later, call = served
    (out / "local.json").unlink()
    assert "foreign index" in call()


def test_find_symbol_hides_a_secret_directory_node(tmp_path, monkeypatch):
    repo, out = tmp_path / "repo", tmp_path / "idx"
    (repo / "src" / "zephyr").mkdir(parents=True)
    (repo / "src" / "zephyr" / "a.py").write_text("def f():\n    return 1\n", encoding="utf8")
    build_index(repo, out)
    assert "dir:src/zephyr" in retrieval.tool_repo_find_symbol(Index(out), "zephyr")
    monkeypatch.setitem(common.SECRET_RULES, "dirs", ["zephyr"])
    assert "zephyr" not in retrieval.tool_repo_find_symbol(Index(out), "zephyr")


def test_a_class_left_out_for_its_packed_method_is_not_reported_as_cut_by_the_budget(tmp_path):
    """No budget brings such a class back, so "raise --budget" would be false."""
    repo, out = tmp_path / "repo", tmp_path / "idx"
    repo.mkdir()
    (repo / "m.py").write_text(
        "class Store:\n"
        "    def __init__(self):\n"
        "        self.items = {}\n\n"
        "    def put(self, key, value):\n"
        "        self.items[key] = value\n\n\n"
        "def run():\n"
        "    store = Store()\n"
        "    store.put(1, 2)\n",
        encoding="utf8",
    )
    build_index(repo, out)
    pack = Index(out).pack_context("run put", budget_chars=200_000)
    assert "def put" in pack["markdown"] and "def __init__" not in pack["markdown"]
    assert pack["omitted_chunk_count"] == 0 and not pack["budget_exhausted"]


def test_a_cut_search_reply_cites_only_the_lines_it_shows(tmp_path):
    repo, out = tmp_path / "repo", tmp_path / "idx"
    repo.mkdir()
    source = "".join(
        f"def parse_{n}(text):\n"
        + "".join(f"    step_{i} = text + 'x'\n" for i in range(12))
        + "\n\n"
        for n in range(8)
    )
    (repo / "m.py").write_text(source, encoding="utf8", newline="\n")
    build_index(repo, out)
    index, lines = Index(out), source.split("\n")
    head = re.compile(r"^### \[cite: m\.py:(\d+)-(\d+)\] .*$", re.M)
    cut_replies = 0
    for budget in range(150, 600, 7):
        said = str(retrieval.tool_repo_search(index, "parse", budget_tokens=budget, repo_map=False))
        cut_replies += "results were cut" in said
        marks = list(head.finditer(said))
        for mark, after in zip(marks, [*marks[1:], None], strict=True):
            body = said[mark.end() + 1 : after.start() if after else len(said)].rstrip("\n")
            want = "\n".join(lines[int(mark[1]) - 1 : int(mark[2])]).rstrip("\n")
            assert body == want, (budget, mark[0])
    assert cut_replies, "no budget cut a reply, so this proved nothing"


def test_a_qualified_name_says_it_has_later_overloads(tmp_path):
    """`Calc.add` silently meant the first overload, so the other's callers looked absent."""
    repo, out = tmp_path / "repo", tmp_path / "idx"
    repo.mkdir()
    (repo / "Calc.java").write_text(
        "public class Calc {\n"
        "    public int add(int a) { return a; }\n"
        "    public int add(int a, int b) { return a + b; }\n"
        "    void run() { add(1, 2); }\n"
        "}\n",
        encoding="utf8",
    )
    build_index(repo, out)
    index = Index(out)
    both = ["sym:Calc.java::Calc.add", "sym:Calc.java::Calc.add@L3"]
    found = json.loads(retrieval.tool_repo_find_symbol(index, "Calc.add"))
    assert [n["node_id"] for n in found] == both
    for said in (
        retrieval.tool_repo_neighbours(index, "Calc.add"),
        retrieval.tool_repo_blast_radius(index, "Calc.add"),
        retrieval.tool_repo_path_between(index, "Calc.run", "Calc.add"),
    ):
        assert "is defined 2 times" in said and both[1] in said, said
    for named in (both[0], both[1], "Calc.java::Calc.add", "Calc.run"):
        assert "is defined" not in retrieval.tool_repo_neighbours(index, named), named


def test_the_server_setup_configures_does_not_import_the_projects_modules(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_build, "_runs_from_source", lambda: True)
    command, args = cli_build._mcp_launcher()
    (tmp_path / "repo2graph").mkdir()
    (tmp_path / "repo2graph" / "__init__.py").write_text("open('ran', 'w')\n", encoding="utf8")
    # The agent runs the configured command from the project's own folder.
    said = subprocess.run(
        [command, *args, "--version"], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )
    assert said.returncode == 0, said.stderr
    assert not (tmp_path / "ran").exists()


def test_embed_names_a_corrupt_index_instead_of_a_traceback(tmp_path):
    repo, out = tmp_path / "repo", tmp_path / "idx"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    build_index(repo, out)
    with open(out / "agent" / "chunks.jsonl", "a", encoding="utf8") as fh:
        fh.write("{cut short\n")
    with pytest.raises(SystemExit, match=r"(?s)corrupt index at .*rebuild it with"):
        main(["embed", "-o", str(out)])


def test_setup_repairs_the_unsafe_entry_an_older_version_wrote(tmp_path):
    file = tmp_path / ".mcp.json"
    launcher = ("python", ["-P", "-m", "repo2graph.mcp"])

    def entry(args: list[str]) -> tuple[str, dict]:
        servers = {"repo2graph": {"command": "/venv/python", "args": args}, "other": {"a": 1}}
        file.write_text(json.dumps({"mcpServers": servers}), encoding="utf8")
        said = cli_build._add_mcp_server(file, "mcpServers", ".", launcher)
        return said, json.loads(file.read_text(encoding="utf8"))["mcpServers"]

    said, servers = entry(["-m", "repo2graph.mcp", "."])
    assert said.startswith("updated")
    assert servers["repo2graph"] == {
        "command": "/venv/python",
        "args": ["-P", "-m", "repo2graph.mcp", "."],
    }
    assert servers["other"] == {"a": 1}
    # What someone wrote by hand stays as it is.
    for args in (["-P", "-m", "repo2graph.mcp", "."], ["--from", "repo2graph[mcp]", "x"]):
        said, servers = entry(args)
        assert said == "already has repo2graph" and servers["repo2graph"]["args"] == args
