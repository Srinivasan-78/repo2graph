"""Regressions from the CLI / MCP contract sweep."""

import json
import shutil

import pytest

from repo2graph import cli, cli_query
from repo2graph.mcp.common import open_index
from repo2graph.mcp.retrieval import (
    _cited_text,
    tool_repo_blast_radius,
    tool_repo_neighbours,
    tool_repo_read,
)
from repo2graph.query import Index


def _build(repo, files, *extra):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf8", newline="\n")
    out = repo / ".r2g"
    assert cli.main(["build", str(repo), "-o", str(out), *extra]) == 0
    return out


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A small index with a mutual call pair; copy it before damaging it."""
    repo = tmp_path_factory.mktemp("climcp")
    return _build(
        repo,
        {
            "m.py": (
                "def is_even(n):\n    return n == 0 or is_odd(n - 1)\n\n\n"
                "def is_odd(n):\n    return n != 0 and is_even(n - 1)\n"
            )
        },
    )


@pytest.fixture
def copy(built, tmp_path):
    out = tmp_path / "idx"
    shutil.copytree(built, out)
    (out / "graph.sqlite").unlink(missing_ok=True)
    return out


SECRET_LIKE = ("app/password.py", "compass.py", "auth_token.py", "apikey.py")


def test_repo_read_keeps_its_cite_header(tmp_path):
    body = "\n" * 119 + "def check(user):\n    value = user.name\n    return value\n"
    out = _build(tmp_path, dict.fromkeys(SECRET_LIKE, body))
    idx = Index(out)
    for path in SECRET_LIKE:
        text = tool_repo_read(idx, path, start_line=120, end_line=122)
        assert f"### [cite: {path}:120-122]\n\n" in text, text


def test_repo_read_still_redacts_path_and_multiline_bodies():
    # An index from elsewhere may hold what a build here would have excluded.
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
    kind = "PRIVATE " + "KEY-----"
    pem = f"-----BEGIN {kind}\nMIIEvQIBADANBgkqhkiG9w0BAQ\n-----END {kind}"
    text = _cited_text(f"notes/{token}.py", [(5, 7, pem), (20, 20, "x = 1")])
    assert token not in text and "MIIEvQ" not in text, text
    assert "[REDACTED:" in text.split("\n", 1)[0]
    assert text.endswith(":20-20]\n\nx = 1")


def _rows(reply):
    return [(r["edge"], r["direction"], r["name"]) for r in json.loads(reply)["neighbours"]]


def test_mutual_calls_show_both_directions(built):
    idx = Index(built)
    unpaged = _rows(tool_repo_neighbours(idx, "is_even", format="json"))
    assert {("CALLS", "out", "is_odd"), ("CALLS", "in", "is_odd")} <= set(unpaged)
    for limit in (1, 2, 5):
        cursor, paged = "", []
        while cursor is not None:
            reply = tool_repo_neighbours(idx, "is_even", limit=limit, cursor=cursor, format="json")
            paged += _rows(reply)
            cursor = json.loads(reply)["next_cursor"]
        assert sorted(paged) == sorted(unpaged)


def test_paged_rows_are_labelled_as_unpaged_ones(tmp_path):
    # `main` defines `helper` (1.0) and calls it; `send` has a sure call one way
    # and only a guess the other, met first in adjacency order.
    files = {
        "a.py": "from b import send\n\n\ndef auth(x):\n    return x.send()\n",
        "b.py": "from a import auth\n\n\ndef send():\n    return auth(None)\n",
        "c.py": "def send():\n    return 1\n",
        "d.py": "def main():\n    def helper():\n        return 1\n\n    return helper()\n",
    }
    idx = Index(_build(tmp_path, files))
    for node in ("sym:a.py::auth", "sym:b.py::send", "sym:d.py::main"):
        for hops in (1, 2):
            unpaged = json.loads(tool_repo_neighbours(idx, node, hops=hops, format="json"))
            paged = json.loads(tool_repo_neighbours(idx, node, hops=hops, cursor="", format="json"))
            key = lambda r: (r["edge"], r["direction"], r["node_id"], r["confidence"])
            assert sorted(map(key, unpaged["neighbours"]), key=str) == sorted(
                map(key, paged["neighbours"]), key=str
            )


def _lines(path, fn):
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    path.write_text("".join(json.dumps(fn(r)) + "\n" for r in rows), encoding="utf8")


def _as_directory(path):
    path.unlink()
    path.mkdir()


DAMAGE = {
    "nodes-gone": lambda a: (a / "nodes.jsonl").unlink(),
    "edges-gone": lambda a: (a / "edges.jsonl").unlink(),
    "nodes-dir": lambda a: _as_directory(a / "nodes.jsonl"),
    "chunks-dir": lambda a: _as_directory(a / "chunks.jsonl"),
    "nodes-number": lambda a: (a / "nodes.jsonl").write_text("5\n"),
    "edges-array": lambda a: (a / "edges.jsonl").write_text("[1]\n"),
    "chunks-array": lambda a: (a / "chunks.jsonl").write_text("[1]\n"),
    "node-list-name": lambda a: _lines(a / "nodes.jsonl", lambda r: {**r, "name": ["n"]}),
    "node-list-id": lambda a: _lines(a / "nodes.jsonl", lambda r: {**r, "id": [r["id"]]}),
    "edge-list-type": lambda a: _lines(a / "edges.jsonl", lambda r: {**r, "type": ["CALLS"]}),
    "chunk-int-text": lambda a: _lines(a / "chunks.jsonl", lambda r: {**r, "text": 5}),
}


@pytest.mark.parametrize("damage", DAMAGE)
def test_damaged_index_is_reported_not_raised(damage, copy, built, capsys):
    DAMAGE[damage](copy / "agent")
    commands = [["query", "is_even"], ["rag", "is_even"], ["map"], ["diff", str(built)]]
    commands += [["explain", "node", "is_even"], ["explain", "retrieval", "is_even"]]
    for argv in commands:
        argv = [*argv, str(copy)] if argv[0] == "diff" else [*argv, "-o", str(copy)]
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = exc.code
        said = f"{code} {capsys.readouterr().err}"
        assert "Traceback" not in said, (argv, said)


@pytest.mark.parametrize("damage", DAMAGE)
def test_mcp_calls_name_the_rebuild(damage, copy):
    pytest.importorskip("mcp")
    from repo2graph.mcp.server import ToolError, run_tool

    DAMAGE[damage](copy / "agent")
    calls = [("repo_search", {"query": "is_even"}), ("repo_neighbours", {"node_id": "is_even"})]
    calls.append(("repo_read", {"path": "m.py"}))
    failed = 0
    for name, args in calls:
        reply = run_tool(copy, None, name, args)
        assert "foreign" not in reply
        if isinstance(reply, ToolError) and "rebuild" in reply:
            failed += 1
    assert failed, "no call noticed the damage"


@pytest.mark.parametrize("content", [None, "{x", "[1]", "{}"])
def test_damaged_manifest_is_not_called_foreign(content, copy):
    manifest = copy / "agent" / "manifest.json"
    if content is None:
        manifest.unlink()
    else:
        manifest.write_text(content)
    with pytest.raises(ValueError, match="rebuild") as exc:
        open_index(copy)
    assert "foreign" not in str(exc.value)


def test_index_from_elsewhere_is_still_foreign(copy):
    local = copy / "local.json"
    data = json.loads(local.read_text())
    data["machine_marker"] = "0" * 64
    local.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="foreign"):
        open_index(copy)


@pytest.mark.parametrize("artifact", ["stats", "manifest"])
def test_damaged_resource_is_an_error(artifact, copy):
    from repo2graph.mcp.tools import read_resource

    idx = Index(copy)
    for content in ("[1]", "{x", "[" * 200_000):
        (copy / "agent" / f"{artifact}.json").write_text(content)
        with pytest.raises(ValueError, match="rebuild"):
            read_resource(idx, f"repo2graph://{artifact}")


@pytest.mark.parametrize("argv", [["stats"], ["query", "q"], ["map"], ["doctor"]])
def test_unusable_path_is_one_line(argv, capsys):
    where = "x" * 300  # ENAMETOOLONG, for root too
    argv = [*argv, where] if argv[0] == "doctor" else [*argv, "-o", where]
    try:
        code = cli.main(argv)
    except SystemExit as exc:  # Windows: such a path is only absent
        code, message = 1, str(exc)
    else:
        out, err = capsys.readouterr()
        message = err.strip()
        if not message and argv[0] == "doctor":  # Windows: a failed line of the report
            message = next(line for line in out.splitlines() if line.startswith("[FAIL]"))
    assert code == 1
    assert "\n" not in message and where in message


def test_a_bug_on_a_healthy_index_still_raises(copy, monkeypatch):
    def broken(*args, **kwargs):
        raise TypeError("a bug")

    monkeypatch.setattr(cli_query, "_open_index", broken)
    with pytest.raises(TypeError, match="a bug"):
        cli.main(["query", "is_even", "-o", str(copy)])


@pytest.mark.parametrize("dirs", [["nope"], ["nope", "IDX"]])
def test_affected_tests_refuses_a_mistyped_index(dirs, built, tmp_path):
    dirs = [str(built) if d == "IDX" else str(tmp_path / d) for d in dirs]
    with pytest.raises(SystemExit, match="no index at"):
        cli.main(["diff", *dirs, "--affected-tests", "--repo", str(built.parent)])


def test_blast_radius_lists_the_tests_of_a_fixture(tmp_path):
    files = {
        "app.py": "def make():\n    return 1\n",
        "tests/conftest.py": (
            "import pytest\n\nfrom app import make\n\n\n"
            "@pytest.fixture\ndef thing():\n    return make()\n\n\n"
            "@pytest.fixture\ndef wrapper(thing):\n    return thing\n"
        ),
        "tests/test_app.py": "def test_it(wrapper):\n    assert wrapper\n",
    }
    idx = Index(_build(tmp_path, files, "--framework-edges"))
    out = json.loads(tool_repo_blast_radius(idx, "thing"))
    users = {r["node_id"].split("::")[1]: r for r in out["fixture_users"]}
    assert users["wrapper"]["hop"] == 1 and users["test_it"]["hop"] == 2
    assert users["test_it"]["via"].endswith("::wrapper")
    assert users["test_it"]["confidence"] == 1.0
    assert out["summary"]["symbols_affected"] >= 2 and not out["summary"]["truncated"]
    # A change to what a fixture calls reaches the fixture's users too.
    deeper = json.loads(tool_repo_blast_radius(idx, "make"))
    assert "test_it" in str(deeper["fixture_users"]) and "test_it" in str(deeper["fixture_users"])
    cut = json.loads(tool_repo_blast_radius(idx, "thing", limit=1))
    assert len(cut["fixture_users"]) == 1 and cut["summary"]["truncated"]


def test_blast_radius_lists_readers_and_writers(tmp_path):
    files = {
        "m.py": (
            "LIMIT = 3\n\n\ndef read():\n    return LIMIT\n\n\n"
            "def write():\n    global LIMIT\n    LIMIT = 4\n"
        )
    }
    idx = Index(_build(tmp_path, files, "--reference-edges"))
    out = json.loads(tool_repo_blast_radius(idx, "LIMIT"))
    assert [r["node_id"] for r in out["readers"]] == ["sym:m.py::read"]
    assert [r["node_id"] for r in out["writers"]] == ["sym:m.py::write"]
    assert "routes" not in out and out["callers"] == []
