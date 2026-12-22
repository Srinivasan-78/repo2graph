"""What an agent pays for, and how few steps it needs."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import repo2graph.tasks as tasks
from repo2graph import cli
from repo2graph.graph import build
from repo2graph.mcp import schemas
from repo2graph.mcp.schemas import ToolError
from repo2graph.mcp.tools import dispatch
from repo2graph.query import Index

FILES = {
    "billing.py": (
        "class Gateway:\n    def charge(self, amount):\n        return amount\n\n\n"
        "class Refunds:\n    def settle(self):\n        return 1\n"
    ),
    "orders.py": (
        "from billing import Gateway\n\n\n"
        "def checkout(cart):\n    return Gateway().charge(cart)\n\n\n"
        "def settle():\n    return 2\n"
    ),
    ".env": "SECRET_KEY=hunter2hunter2\n",
}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text, encoding="utf8", newline="\n")
    return root


@pytest.fixture
def index(project):
    tasks.build_index(project, project / ".r2g")
    return Index(project / ".r2g")


def test_the_tool_list_stays_cheap():
    """Every agent pays for this in every session, before asking anything."""
    chars = sum(
        len(n) + len(schemas.TOOL_DESCRIPTIONS[n]) + len(json.dumps(schemas.TOOL_SCHEMAS[n]))
        for n in schemas.TOOL_SCHEMAS
    )
    assert chars // 4 < 1500


@pytest.mark.parametrize(
    "name", ["checkout", "CHECKOUT", "orders.py::checkout", "sym:orders.py::checkout"]
)
def test_a_symbol_can_be_named_the_way_a_person_would(index, name):
    reply = dispatch(index, "repo_neighbours", {"node_id": name})
    assert not isinstance(reply, ToolError) and "Gateway.charge" in reply


@pytest.mark.parametrize("name", ["Gateway.charge", "charge", "billing.py"])
def test_every_tool_takes_a_name(index, name):
    assert not isinstance(dispatch(index, "repo_blast_radius", {"node_id": name}), ToolError)


def test_a_path_can_be_asked_for_by_name(index):
    reply = dispatch(index, "repo_path_between", {"from_id": "checkout", "to_id": "Gateway.charge"})
    assert json.loads(reply)["paths"]


def test_an_ambiguous_name_lists_the_choices(index):
    reply = dispatch(index, "repo_neighbours", {"node_id": "settle"})
    assert isinstance(reply, ToolError)
    assert "sym:orders.py::settle" in reply and "sym:billing.py::Refunds.settle" in reply


def test_a_misspelt_name_gets_the_right_one(index):
    reply = dispatch(index, "repo_neighbours", {"node_id": "chekout"})
    assert isinstance(reply, ToolError) and "checkout" in reply
    found = dispatch(index, "repo_find_symbol", {"name": "chekout"})
    assert "checkout" in found and found.endswith("[]")


def test_a_secret_file_is_never_suggested(index):
    for tool, arg in (("repo_neighbours", "node_id"), ("repo_find_symbol", "name")):
        assert "file:.env" not in dispatch(index, tool, {arg: ".env"})


def test_an_outline_locates_code_cheaply(index):
    outline = dispatch(index, "repo_search", {"query": "checkout cart", "detail": "outline"})
    full = dispatch(index, "repo_search", {"query": "checkout cart"})
    assert outline.splitlines()[0].startswith("orders.py:4-5 checkout: def checkout(cart):")
    assert len(outline) < len(full)
    assert "hunter2" not in outline


def test_json_replies_carry_no_padding(index):
    reply = dispatch(index, "repo_find_symbol", {"name": "checkout"})
    assert json.loads(reply) and "\n" not in reply


def test_a_read_past_the_end_returns_what_there_is(index):
    reply = dispatch(index, "repo_read", {"path": "orders.py", "start_line": 4, "end_line": 5})
    assert "def checkout" in reply and "_note" not in reply
    reply = dispatch(index, "repo_read", {"path": "orders.py", "start_line": 8, "end_line": 400})
    assert "def settle" in reply and "holds only the lines shown" in reply


def test_a_standard_library_method_is_not_a_confident_call(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("class Doc:\n    def write_text(self, t):\n        return t\n")
    (src / "b.py").write_text("def save(p):\n    p.write_text('x')\n")
    edges = [
        e for e in build(src, jobs=1).edges if e["src"] == "sym:b.py::save" and e["type"] == "CALLS"
    ]
    assert [e["confidence"] for e in edges] == [0.2]


# ---------- a self-refreshing index ----------


def _wait(check):
    for _ in range(100):
        if check():
            return True
        time.sleep(0.05)
    return False


def test_an_index_the_server_built_refreshes_itself(project, index, monkeypatch):
    monkeypatch.setattr(tasks, "_next_refresh", {})
    (project / "new.py").write_text("def brand_new():\n    return 1\n", encoding="utf8")
    out = project / ".r2g"
    assert tasks.refresh_in_background(project, out)
    # Wait for the background refresh to finish before opening Index(out) so we don't
    # race with Windows file replacement inside .r2g/agent/.
    assert _wait(lambda: tasks._next_refresh.get(out.resolve()) != float("inf"))
    assert Index(out).store.has("sym:new.py::brand_new")


def test_an_index_the_user_built_is_left_alone(project):
    assert cli.main(["build", str(project), "-o", str(project / ".r2g"), "--jobs", "1"]) == 0
    assert not tasks.refresh_in_background(project, project / ".r2g")


def test_one_refresh_runs_at_a_time(project, index, monkeypatch):
    monkeypatch.setattr(tasks, "_next_refresh", {})
    started, entered, release = [], threading.Event(), threading.Event()

    def slow(repo, out, **_kw):
        started.append(out)
        entered.set()
        release.wait()  # event-controlled: a slow host must not expire it mid-assertion

    monkeypatch.setattr(tasks, "build_index", slow)
    try:
        assert all(tasks.refresh_in_background(project, project / ".r2g") for _ in range(5))
        assert entered.wait(5), "the refresh worker never started"
        assert len(started) == 1
    finally:
        # Release and join: the worker's cleanup must not write to restored globals.
        release.set()
        for t in threading.enumerate():
            if t.name == "r2g-refresh":
                t.join(5)


def test_a_finished_refresh_is_not_reported_as_running(project, index, monkeypatch):
    from types import SimpleNamespace

    # A frozen clock: the cooldown must not expire because the host paused.
    monkeypatch.setattr(tasks, "time", SimpleNamespace(monotonic=lambda: 1.0))
    monkeypatch.setattr(tasks, "_next_refresh", {})
    monkeypatch.setattr(tasks, "build_index", lambda repo, out, **_kw: None)
    out = project / ".r2g"
    assert tasks.refresh_in_background(project, out)
    assert _wait(lambda: tasks._next_refresh.get(out.resolve()) != float("inf"))
    assert not tasks.refresh_in_background(project, out), "cooling down, nothing is running"


def test_a_refresh_is_only_for_the_repository_the_index_was_built_from(project, index, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.py").write_text("x = 1\n", encoding="utf8")
    assert not tasks.refresh_in_background(other, project / ".r2g")


def test_a_failed_refresh_is_reported_and_does_not_retry_at_once(
    project, index, monkeypatch, capsys
):
    monkeypatch.setattr(tasks, "_next_refresh", {})
    calls = []

    def broken(repo, out, **_kw):
        calls.append(out)
        raise RuntimeError("no disk")

    monkeypatch.setattr(tasks, "build_index", broken)
    tasks.refresh_in_background(project, project / ".r2g")
    assert _wait(lambda: "no disk" in capsys.readouterr().err)
    tasks.refresh_in_background(project, project / ".r2g")
    assert len(calls) == 1


# ---------- setup ----------


@pytest.fixture(autouse=True)
def _uvx(monkeypatch):
    """Whatever this machine has installed, `setup` finds uvx.

    And runs as a PyPI install would: a source checkout's own setup now
    points agents at this interpreter, never at PyPI's different copy.
    """
    monkeypatch.setattr("repo2graph.cli_build.shutil.which", lambda name: name)
    monkeypatch.setattr("repo2graph.cli_build._runs_from_source", lambda: False)


@pytest.mark.parametrize(
    "found, command", [({"uvx", "pipx"}, "uvx"), ({"pipx"}, "pipx"), (set(), sys.executable)]
)
def test_setup_uses_a_command_that_exists(project, monkeypatch, found, command):
    if not found:
        pytest.importorskip("mcp")  # the python fallback needs the SDK in this interpreter
    monkeypatch.setattr(
        "repo2graph.cli_build.shutil.which", lambda name: name if name in found else None
    )
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    cli.main(["setup", str(project)])
    server = json.loads((project / ".mcp.json").read_text())["mcpServers"]["repo2graph"]
    assert server["command"] == command and server["args"][-1] == "."


def test_setup_with_nothing_to_run_says_what_to_install(project, monkeypatch):
    monkeypatch.setattr("repo2graph.cli_build.shutil.which", lambda name: None)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    with pytest.raises(SystemExit, match="Install uv"):
        cli.main(["setup", str(project)])
    assert not (project / ".mcp.json").exists()


def test_the_package_runs_as_a_module():
    done = subprocess.run(
        [sys.executable, "-m", "repo2graph", "--version"], capture_output=True, text=True
    )
    assert done.returncode == 0 and done.stdout.startswith("repo2graph ")


def test_setup_indexes_and_connects(project, capsys):
    (project / ".cursor").mkdir()
    assert cli.main(["setup", str(project)]) == 0
    assert (project / ".r2g" / "agent" / "manifest.json").is_file()
    for file in (".mcp.json", ".cursor/mcp.json"):
        server = json.loads((project / file).read_text())["mcpServers"]["repo2graph"]
        assert server["command"] == "uvx" and "repo2graph-mcp" in server["args"]
    assert not (project / ".vscode").exists()
    assert "Restart your agent" in capsys.readouterr().out


def test_a_project_just_set_up_is_not_stale(project):
    cli.main(["setup", str(project)])
    assert cli.main(["index-status", "-o", str(project / ".r2g"), "--check"]) == 0


def test_setup_keeps_what_a_config_file_already_holds(project):
    file = project / ".mcp.json"
    file.write_text('{"mcpServers": {"other": {"command": "x"}}, "kept": 1}')
    cli.main(["setup", str(project)])
    once = file.read_text()
    config = json.loads(once)
    assert config["kept"] == 1 and set(config["mcpServers"]) == {"other", "repo2graph"}
    cli.main(["setup", str(project)])
    assert file.read_text() == once


@pytest.mark.parametrize("text", ["{ // a comment\n}", "[]", '{"mcpServers": []}', "[" * 5000])
def test_setup_leaves_a_config_it_cannot_read_alone(project, text, capsys):
    (project / ".mcp.json").write_text(text)
    assert cli.main(["setup", str(project)]) == 1  # no agent connected: not a success
    assert (project / ".mcp.json").read_text() == text
    out = capsys.readouterr().out
    assert "by hand" in out and "Restart your agent" not in out


@pytest.mark.parametrize("text", ["", " \n"])
def test_setup_fills_an_empty_config(project, text):
    (project / ".mcp.json").write_text(text)
    assert cli.main(["setup", str(project)]) == 0
    assert "repo2graph" in json.loads((project / ".mcp.json").read_text())["mcpServers"]


def test_setup_does_not_write_through_a_link(project, tmp_path):
    victim = tmp_path / "victim.json"
    victim.write_text("{}")
    try:
        (project / ".mcp.json").symlink_to(victim)
    except OSError:
        pytest.skip("cannot create a symlink here")
    cli.main(["setup", str(project)])
    assert victim.read_text() == "{}"


def test_setup_takes_named_clients(project):
    cli.main(["setup", str(project), "--client", "vscode"])
    assert "repo2graph" in json.loads((project / ".vscode/mcp.json").read_text())["servers"]
    assert not (project / ".mcp.json").exists()


def test_setup_refuses_a_missing_folder(tmp_path):
    with pytest.raises(SystemExit, match="not a directory"):
        cli.main(["setup", str(Path(tmp_path) / "nope")])


def test_what_calls_this_is_answered_before_anything_else(tmp_path):
    """Six links in file order once listed a function's own helpers and none of its callers."""
    src = tmp_path / "src"
    src.mkdir()
    helpers = "".join(f"    def helper{i}():\n        return {i}\n\n" for i in range(12))
    (src / "a.py").write_text(f"def hub():\n{helpers}    return helper0()\n", encoding="utf8")
    (src / "b.py").write_text("from a import hub\n\n\ndef caller():\n    return hub()\n")
    tasks.build_index(src, src / ".r2g")
    reply = dispatch(Index(src / ".r2g"), "repo_neighbours", {"node_id": "hub", "limit": 4})
    rows = reply.splitlines()
    assert rows[1].startswith("- CALLS in: `caller`")
    assert rows[2].startswith("- CALLS out: `hub.helper0`")
    assert "DEFINES out 11" in rows[-1]


def test_the_repo_map_is_about_the_code_not_its_tests(tmp_path):
    src = tmp_path / "src"
    (src / "tests").mkdir(parents=True)
    (src / "core.py").write_text("def run():\n    return 1\n", encoding="utf8")
    (src / "tests" / "test_core.py").write_text(
        "def shared():\n    return 1\n\n\n"
        + "".join(f"def test_{i}():\n    shared()\n\n\n" for i in range(5)),
        encoding="utf8",
    )
    tasks.build_index(src, src / ".r2g")
    overview = dispatch(Index(src / ".r2g"), "repo_map", {})
    assert "core.py" in overview and "test_core.py" not in overview


@pytest.mark.parametrize("policy", ["off", "warn-only"])
def test_refresh_retains_redaction_policy(project, policy):
    out = project / ".r2g"
    tasks.build_index(project, out)
    (project / ".repo2graph.toml").write_text(f'secret-policy = "{policy}"\n', encoding="utf8")
    tasks.build_index(project, out, refresh=True)
    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert manifest["secret_filter_policy"] == "redact-match"
