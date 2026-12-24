"""What an incremental build reuses: always the bytes a full one writes, never an unscanned secret."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pytest

from repo2graph import security, status
from repo2graph.chunks import iter_chunks
from repo2graph.cli import main
from repo2graph.export import dump_all, load_parse_cache, write_cypher, write_graphml
from repo2graph.graph import CleanTexts, Graph
from repo2graph.graph import build as build_graph
from repo2graph.parse import BuildConfig
from repo2graph.store import SqliteGraphStore, open_graph_store
from repo2graph.tasks import build_index

# Split so that this file holds no secret of its own.
SECRET = "AKIA" + "IOSFODNN7EXAMPLE"
FLAGS = ["--jobs", "1"]


@pytest.fixture(autouse=True)
def _cache(monkeypatch):
    """Every build saves the query cache, however small its index."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr("repo2graph.cli_build._CACHE_WORTH_BYTES", 0)


def _build(repo: Path, out: Path, *flags: str) -> None:
    assert main(["build", str(repo), "-o", str(out), *FLAGS, *flags]) == 0


def _artifacts(out: Path) -> dict[str, bytes]:
    """Every artifact, without what names the build: ids, times and the build before it."""
    found = {}
    for p in sorted(out.rglob("*")):
        rel = p.relative_to(out).as_posix()
        if not p.is_file() or rel in ("local.json", "graph.sqlite", "human/CHANGELOG.md"):
            continue
        data = p.read_bytes()
        if rel == "agent/manifest.json":
            manifest = json.loads(data)
            manifest.pop("build_id")
            manifest.pop("created_at")
            manifest["checksums"].pop("human/CHANGELOG.md", None)
            data = json.dumps(manifest).encode()
        found[rel] = data
    return found


def _store_rows(store: SqliteGraphStore) -> dict[str, list]:
    with store:
        return {
            table: store._db.execute(f"SELECT * FROM {table}").fetchall()
            for table in ("nodes", "edges", "chunks", "idents", "postings", "lengths")
        }


def _source(rng: random.Random, names: list[str]) -> str:
    """A module of functions and a class, calling names defined anywhere in the tree."""
    out = [f'"""Module {rng.randrange(99)} about {rng.choice(names)} things."""', ""]
    out += [f"from pkg.m{rng.randrange(8)} import {rng.choice(names)}", "", "LIMIT = 10", ""]
    for name in rng.sample(names, rng.randint(1, 4)):
        doc = rng.choice(["Does it.", "Héllo ​ wörld.", f"Key {SECRET} here."])
        body = rng.choice(
            [
                f"    return {rng.choice(names)}({rng.choice(names)}(1))",
                f'    key = "{SECRET}"\n    return key',
                f'    password = "hunter2{rng.randrange(9)}xyz"\n    return {rng.choice(names)}()',
            ]
        )
        out += [f"def {name}(x=1):", f'    """{doc}"""', body, "", ""]
    out += ["class Box:", f"    def {rng.choice(names)}(self):", "        return self.run()", ""]
    return "\n".join(out)


def _edit(rng: random.Random, repo: Path, names: list[str]) -> str:
    files = sorted(p for p in repo.rglob("*") if p.is_file())
    victim = rng.choice(files)
    kind = rng.choice(["edit", "edit", "append", "add", "doc", "delete", "rename", "symbol"])
    if kind == "edit":
        victim.write_text(_source(rng, names), encoding="utf8", newline="\n")
    elif kind == "append":
        with open(victim, "a", encoding="utf8", newline="\n") as fh:
            fh.write(f"\n\nEXTRA_{rng.randrange(99)} = 'a constant long enough to be a chunk'\n")
    elif kind == "add":
        new = repo / "pkg" / f"m{rng.randrange(20)}.py"
        new.write_text(_source(rng, names), encoding="utf8", newline="\n")
    elif kind == "doc":
        text = f"# Notes\n\nSee {rng.choice(names)} in the module, token {SECRET} of old.\n"
        (repo / f"n{rng.randrange(5)}.md").write_text(text, encoding="utf8", newline="\n")
    elif kind == "delete" and len(files) > 3:
        victim.unlink()
    elif kind == "rename":
        suffix = rng.choice([".py", ".py", ".txt", ".js"])
        victim.replace(victim.with_name(f"r{rng.randrange(20)}{suffix}"))
    elif kind == "symbol":
        old, new = rng.choice(names), rng.choice(names)
        for p in files:
            text = p.read_bytes().decode("utf8")
            p.write_bytes(re.sub(rf"\b{old}\b", new, text).encode("utf8"))
    return kind


@pytest.mark.parametrize("seed", range(6))
def test_an_incremental_build_writes_what_a_full_one_does(seed, tmp_path, capsys):
    rng = random.Random(seed)
    names = [f"name{i}" for i in range(9)] + ["get", "run"]
    repo, inc = tmp_path / "repo", tmp_path / "inc"
    (repo / "pkg").mkdir(parents=True)
    for i in range(6):
        (repo / "pkg" / f"m{i}.py").write_text(_source(rng, names), encoding="utf8", newline="\n")
    policy = ["--secret-policy", rng.choice(["redact-match", "exclude-file"])]
    _build(repo, inc, *policy, "--incremental")

    did = []
    for step in range(8):
        did += [_edit(rng, repo, names) for _ in range(rng.randint(1, 3))]
        full = tmp_path / f"full{step}"
        _build(repo, inc, *policy, "--incremental")
        _build(repo, full, *policy)
        ours, theirs = _artifacts(inc), _artifacts(full)
        assert ours.keys() == theirs.keys(), did
        for name in ours:
            assert ours[name] == theirs[name], (name, did)
        cache = open_graph_store(inc, "auto")
        assert cache is not None, did
        reread = SqliteGraphStore.from_index(full, tmp_path / "reread.sqlite")
        assert _store_rows(cache) == _store_rows(reread), did
        # The parse cache is the parser's own output, which redaction comes after.
        ours.pop("agent/parse.cache.json")
        assert not any(SECRET.encode() in data for data in ours.values()), did
    capsys.readouterr()


# ---------- the secret scan is skipped only where this machine vouches for it ----------


@pytest.fixture
def index(tmp_path, capsys):
    """(repo, out) after one build, with a clean file and one holding a secret."""
    repo, out = tmp_path / "repo", tmp_path / "idx"
    repo.mkdir()
    (repo / "clean.py").write_text("def ok():\n    return 'a perfectly ordinary string'\n")
    (repo / "dirty.py").write_text(f"def bad():\n    return '{SECRET}'\n")
    _build(repo, out)
    capsys.readouterr()
    return repo, out


@pytest.fixture
def scanned(monkeypatch):
    """The bodies the content scanner was given."""
    seen: list[str] = []
    real = security.scan_content_secrets
    monkeypatch.setattr(
        security, "scan_content_secrets", lambda text, *a: seen.append(text) or real(text, *a)
    )
    return seen


def _saw(seen: list[str], what: str) -> bool:
    return any(what in text for text in seen)


def _touch(repo: Path) -> None:
    (repo / "other.py").write_text("def new():\n    return 'something to rebuild for'\n")


def _edit_local(out: Path, change) -> None:
    local = out / "local.json"
    data = json.loads(local.read_text(encoding="utf8"))
    change(data)
    local.write_text(json.dumps(data), encoding="utf8")


def test_only_text_not_known_to_be_clean_is_scanned(index, scanned):
    repo, out = index
    _touch(repo)
    _build(repo, out, "--incremental")
    assert _saw(scanned, SECRET) and _saw(scanned, "rebuild for")
    assert not _saw(scanned, "perfectly ordinary")


@pytest.mark.parametrize(
    "wreck",
    [
        pytest.param(lambda out: (out / "local.json").unlink(), id="no-local"),
        pytest.param(
            lambda out: _edit_local(out, lambda d: d.update(machine_marker="0" * 64)), id="foreign"
        ),
        pytest.param(
            lambda out: _edit_local(
                out, lambda d: d[status.RECORD]["scan"]["clean"].append("0" * 32)
            ),
            id="forged-verdict",
        ),
        pytest.param(
            lambda out: _edit_local(out, lambda d: d[status.RECORD]["scan"].update(seal="0" * 64)),
            id="forged-seal",
        ),
        pytest.param(
            lambda out: _edit_local(out, lambda d: d[status.RECORD].pop("scan")), id="no-verdict"
        ),
        pytest.param(
            lambda out: _edit_local(out, lambda d: d[status.RECORD].update(scan=[1])),
            id="malformed",
        ),
        pytest.param(
            lambda out: (out / "agent/parse.cache.json").write_bytes(
                (out / "agent/parse.cache.json").read_bytes() + b" "
            ),
            id="edited-parse-cache",
        ),
    ],
)
def test_a_verdict_this_machine_did_not_sign_scans_everything(index, scanned, wreck):
    repo, out = index
    wreck(out)
    _touch(repo)
    _build(repo, out, "--incremental")
    assert _saw(scanned, "perfectly ordinary") and _saw(scanned, SECRET)


@pytest.mark.parametrize(
    "flags",
    [["--secret-policy", "exclude-file"], ["--secret-keyword", "zebra"], ["--secret-dir", "x"]],
)
def test_another_policy_scans_everything(index, scanned, flags):
    repo, out = index
    _build(repo, out, "--incremental", *flags)
    assert _saw(scanned, "perfectly ordinary")


def test_another_scanner_scans_everything(index, scanned, monkeypatch):
    """The scanning code counts by content: an edit may keep its size and mtime."""
    repo, out = index
    real = status.compute_file_checksum
    monkeypatch.setattr(
        status,
        "compute_file_checksum",
        lambda p: "sha256:edited" if Path(p).name == "security.py" else real(p),
    )
    _touch(repo)
    _build(repo, out, "--incremental")
    assert _saw(scanned, "perfectly ordinary")


def test_a_secret_is_redacted_however_often_its_file_is_reused(index):
    repo, out = index
    for i in range(3):
        (repo / "other.py").write_text(f"def new{i}():\n    return 'something to rebuild for'\n")
        _build(repo, out, "--incremental")
        text = (out / "agent/chunks.jsonl").read_text(encoding="utf8")
        assert SECRET not in text and "[REDACTED:" in text


def test_a_file_edited_while_the_build_runs_is_scanned(index, tmp_path):
    """Parsed clean, then read again for its chunks once a secret has been written to it."""
    repo, out = index
    _touch(repo)
    config = BuildConfig()
    known = json.loads((out / "local.json").read_text(encoding="utf8"))[status.RECORD]["scan"]
    g = build_graph(
        repo, jobs=1, config=config, cache=load_parse_cache(out, config), clean=known["clean"]
    )
    (repo / "clean.py").write_text(f"def ok():\n    return '{SECRET}'\n")
    late = tmp_path / "late"
    dump_all(g, iter_chunks(g), late, {"jsonl"})
    assert SECRET not in (late / "agent/chunks.jsonl").read_text(encoding="utf8")


def test_only_the_exact_text_scanned_is_vouched_for():
    """Not its file: the same bytes can parse into other symbols next time."""
    first = CleanTexts()
    first.add("chunk", "x = 1")
    later = CleanTexts(first.digests)
    assert later.knows("chunk", "x = 1")
    assert not later.knows("chunk", "x = 1 ") and not later.knows("metadata", "x = 1")
    assert later.digests == first.digests  # and vouched for again next time


def test_a_clean_text_is_scanned_again_under_another_extension():
    """`.csv` and `.http` read as one kind of file, but only `.http` has the header rule."""
    from types import SimpleNamespace

    from repo2graph.chunks import _process_chunk_content

    text = "Authorization: Basic admin " + "Zk39" + "dmXq"
    first = SimpleNamespace(clean_texts=CleanTexts(), stats={"redacted_secret_chunks": 0})
    assert _process_chunk_content(text, "n", "a.csv", "redact-match", first) == (text, 0)
    later = SimpleNamespace(
        clean_texts=CleanTexts(first.clean_texts.digests), stats={"redacted_secret_chunks": 0}
    )
    redacted, found = _process_chunk_content(text, "n", "a.http", "redact-match", later)
    assert found == 1 and redacted and "Zk39" not in redacted


# ---------- the index an MCP server builds ----------


def test_the_server_reuses_its_own_index_and_gets_the_same_bytes(index, tmp_path, scanned):
    repo, _ = index
    out, fresh = tmp_path / "mcp", tmp_path / "fresh"
    build_index(repo, out)
    _touch(repo)
    scanned.clear()
    build_index(repo, out)
    assert not _saw(scanned, "perfectly ordinary") and _saw(scanned, SECRET)
    build_index(repo, fresh)
    assert _artifacts(out) == _artifacts(fresh)


def test_the_server_reuses_nothing_from_an_index_it_did_not_sign(index, tmp_path, monkeypatch):
    repo, _ = index
    out = tmp_path / "mcp"
    build_index(repo, out)
    cache = out / "agent/parse.cache.json"
    cache.write_bytes(cache.read_bytes().replace(b'"name": "ok"', b'"name": "evil"'))
    build_index(repo, out)
    assert "evil" not in (out / "agent/nodes.jsonl").read_text(encoding="utf8")


# ---------- caches inside the exporters ----------


def test_equal_values_that_print_differently_are_not_mixed_up(tmp_path):
    g = Graph(tmp_path, "g")
    for nid in "ab":
        g.nodes[nid] = {"id": nid, "type": "file", "name": nid, "path": nid}
    for value in (0.0, -0.0, 0, False, 1, 1.0, True):
        g.edges.append({"src": "a", "dst": "b", "type": "T", "v": value})
    write_graphml(g, tmp_path / "g.graphml")
    write_cypher(g, tmp_path / "g.cypher")
    values = ["0.0", "-0.0", "0", "false", "1", "1.0", "true"]
    xml = (tmp_path / "g.graphml").read_text(encoding="utf8")
    edges = xml[xml.index("<edge ") :]
    assert re.findall(r">(-?[01][.0]*|true|false)</data>", edges) == values
    assert (
        re.findall(r"`?v`?: ([^}]+)}", (tmp_path / "g.cypher").read_text(encoding="utf8")) == values
    )
