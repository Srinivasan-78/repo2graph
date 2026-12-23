"""The Action's inputs, and the registries every edge type has to be listed in."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from repo2graph import mcp, viz
from repo2graph.cli import RAG_EDGE_TYPES, main
from repo2graph.derived import REFERENCE_EDGES
from repo2graph.export import path as artifact_path
from repo2graph.mcp.retrieval import _NEIGHBOUR_EDGES
from repo2graph.query import Index
from tests.conftest import action_step_by_name, run_body

ROOT = Path(__file__).resolve().parents[1]
ACTION = (ROOT / "action.yml").read_text(encoding="utf8")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(
    not BASH or sys.platform == "win32", reason="the composite step's shell is bash"
)

ALL_TYPES = {*viz.EDGE_TYPES, *viz.REFERENCE_EDGE_TYPES, *viz.FRAMEWORK_EDGE_TYPES}


def _defaults() -> dict:
    block = ACTION.split("\ninputs:\n", 1)[1].split("\noutputs:\n", 1)[0]
    out, name = {}, ""
    for line in block.split("\n"):
        if m := re.match(r"^  ([\w-]+):\s*$", line):
            name = m.group(1)
        elif m := re.match(r'^    default:\s*"(.*)"\s*$', line):
            out[name] = m.group(1)
    return out


def _build_step(tmp_path: Path, root: Path, stub: bool = False, **inputs: str):
    """Run the "Build the graph" step as the Action would, inputs filled with defaults."""
    step = action_step_by_name(ACTION, "Build the graph")
    values = {**_defaults(), **{k.replace("_", "-"): v for k, v in inputs.items()}}
    env = dict(os.environ)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
    for name, source in re.findall(r"^\s+(\w+): \$\{\{ inputs\.([\w-]+) \}\}$", step, re.M):
        env[name] = values[source]
    env.update(SUMMARY_FILE=str(tmp_path / "summary.json"), GITHUB_OUTPUT=str(tmp_path / "gh"))
    script = run_body(step)
    if stub:
        script = (
            'repo2graph() { printf "%s\\n" "$@" > argv; echo \'{"nodes": 1, "chunks": 1}\'; }\n'
            + script
        )
    return subprocess.run(
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _repo(tmp_path: Path, config: str = "") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "def helper():\n    return 1\n\ndef main():\n    return helper()\n", encoding="utf8"
    )
    # Built at run time, so no token literal sits in this file.
    (repo / "c.py").write_text('API_KEY = "' + "sk_live_" + "abcd1234" * 4 + '"\n', "utf8")
    if config:
        (repo / ".repo2graph.toml").write_text(config, encoding="utf8")
    git = ["git", "-c", "user.email=a@example.com", "-c", "user.name=a"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run([*git, *args], cwd=repo, check=True)
    for n in range(3):
        for name in ("m.py", "c.py"):
            with (repo / name).open("a", encoding="utf8") as fh:
                fh.write(f"# {n}\n")
        subprocess.run([*git, "commit", "-qam", str(n)], cwd=repo, check=True)
    return repo


def _built(repo: Path) -> tuple[dict, str, str]:
    index = repo / ".r2g"
    manifest = json.loads(artifact_path(index, "manifest.json").read_text(encoding="utf8"))
    chunks = artifact_path(index, "chunks.jsonl").read_text(encoding="utf8")
    edges = artifact_path(index, "edges.jsonl").read_text(encoding="utf8")
    return manifest, chunks, edges


@needs_bash
@pytest.mark.parametrize("inputs", [{}, {"limit_policy": "fail"}])
def test_the_default_limit_policy_fails_on_a_truncated_index(tmp_path, inputs):
    proc = _build_step(tmp_path, _repo(tmp_path), max_chunks="1", **inputs)
    assert proc.returncode != 0
    assert "Chunk limit exceeded" in proc.stderr


@needs_bash
@pytest.mark.parametrize(
    ("config", "inputs", "leaked"),
    [
        ('secret-policy = "off"\n', {"secret_policy": "redact-match"}, False),
        ('secret-policy = "off"\n', {}, False),
        ('secret-policy = "warn-only"\n', {}, False),
        ("", {"secret_policy": "off"}, True),
    ],
)
def test_the_config_file_cannot_silently_turn_redaction_off(tmp_path, config, inputs, leaked):
    repo = _repo(tmp_path, config)
    proc = _build_step(tmp_path, repo, **inputs)
    assert proc.returncode == 0, proc.stderr
    assert ("sk_live_" + "abcd1234" in _built(repo)[1]) is leaked


@needs_bash
def test_an_unset_secret_policy_keeps_the_config_files_stricter_one(tmp_path):
    repo = _repo(tmp_path, 'secret-policy = "exclude-file"\n')
    proc = _build_step(tmp_path, repo)
    assert proc.returncode == 0, proc.stderr
    assert "API_KEY" not in _built(repo)[1]


@needs_bash
def test_unset_inputs_leave_the_config_file_in_charge(tmp_path):
    repo = _repo(tmp_path, "git-history = 500\nmax-call-candidates = 1\n")
    proc = _build_step(tmp_path, repo)
    assert proc.returncode == 0, proc.stderr
    manifest, _chunks, edges = _built(repo)
    assert "CO_CHANGE" in edges
    assert manifest["max_call_candidates"] == 1


@needs_bash
def test_set_inputs_beat_the_config_file_even_at_their_default(tmp_path):
    repo = _repo(tmp_path, "git-history = 500\nmax-call-candidates = 1\n")
    proc = _build_step(tmp_path, repo, git_history="0", max_call_candidates="5")
    assert proc.returncode == 0, proc.stderr
    manifest, _chunks, edges = _built(repo)
    assert "CO_CHANGE" not in edges
    assert manifest["max_call_candidates"] == 5


@needs_bash
@pytest.mark.parametrize(("target", "passed"), [("owner/name", False), ("", True)])
def test_incremental_is_only_passed_to_build(tmp_path, target, passed):
    repo = _repo(tmp_path)
    proc = _build_step(tmp_path, repo, stub=True, repo=target, incremental="true")
    assert proc.returncode == 0, proc.stderr
    argv = (repo / "argv").read_text(encoding="utf8").split("\n")
    assert ("--incremental" in argv) is passed
    assert ("::notice::" in proc.stdout) is not passed
    assert argv[argv.index("--parse-policy") + 1] == "best-effort"


def _emitted_edge_types() -> tuple[set[str], set[str]]:
    """Every edge type literal the graph code emits, and where the type is computed."""
    types, computed = set(REFERENCE_EDGES.values()), set()
    for source in (ROOT / "repo2graph").rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            found = [k.value for k in node.keywords if k.arg == "etype"]
            if name == "add_edge" and len(node.args) > 2:
                found.append(node.args[2])
            elif name == "_emit" and len(node.args) > 4:
                found.append(node.args[4])
            for arg in found:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    types.add(arg.value)
                else:
                    computed.add(f"{source.name}:{ast.unparse(arg)}")
    return types, computed


def test_every_edge_type_the_graph_emits_is_in_every_registry():
    emitted, computed = _emitted_edge_types()
    # A new computed type needs its values collected above.
    assert computed == {"derived.py:etype"}
    assert emitted == ALL_TYPES
    assert set(RAG_EDGE_TYPES) == ALL_TYPES
    assert set(mcp.PATH_EDGE_TYPES) == ALL_TYPES
    assert set(_NEIGHBOUR_EDGES) == ALL_TYPES - {"TESTS", "CALLS_EXTERNAL"}
    assert set(viz.AGG_EDGE_TYPES) == ALL_TYPES - {"CONTAINS", "DEFINES", "CALLS_EXTERNAL"}


def test_fixture_edges_reach_the_manifest_and_the_mcp_tools(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef db():\n    return 1\n\n"
        "def test_a(db):\n    assert db\n",
        encoding="utf8",
    )
    out = tmp_path / "out"
    assert main(["build", str(root), "-o", str(out), "--framework-edges"]) == 0
    manifest = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))
    assert "USES_FIXTURE" in manifest["edge_types"]
    index = Index(out)
    test, fixture = "sym:tests/test_a.py::test_a", "sym:tests/test_a.py::db"
    for cursor in (None, ""):
        reply = mcp.tool_repo_neighbours(index, test, cursor=cursor, format="json")
        rows = json.loads(reply[reply.index("{") :])["neighbours"]
        assert ("USES_FIXTURE", fixture) in {(r["edge"], r["node_id"]) for r in rows}
    reply = mcp.tool_repo_path_between(index, test, fixture, edge_types=["USES_FIXTURE"])
    assert "_note:" not in reply
    assert json.loads(reply)["paths"]


def test_the_npm_readme_states_the_launchers_pin():
    launcher = (ROOT / "npm" / "bin" / "repo2graph-mcp.js").read_text(encoding="utf8")
    assert re.search(r'PACKAGE_SPEC = "repo2graph\[mcp\]==[\d.]+"', launcher)
    spec = "repo2graph[mcp]==X.Y.Z"
    readme = (ROOT / "npm" / "README.md").read_text(encoding="utf8")
    assert f'uvx --from "{spec}"' in readme
    assert f'pipx run --spec "{spec}"' in readme
    assert "No version pin" not in readme
