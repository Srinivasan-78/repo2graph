"""Defects found reviewing PR 558, each with the case that showed it."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time

import pytest

import repo2graph.export as export
from repo2graph import cli
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.imports import resolve_import
from repo2graph.integrity import get_source_provenance, is_foreign_index
from repo2graph.parse import parse_source
from repo2graph.query import Index
from repo2graph.security import scan_content_secrets
from repo2graph.store import SqliteGraphStore, open_graph_store, refresh_cache


def _index(root, files, chunks=True):
    src, out = root / "src", root / "out"
    src.mkdir()
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf8", newline="\n")
    g = build(src, jobs=1)
    dump_all(g, iter_chunks(g) if chunks else None, out, {"jsonl"})
    return out


def test_a_cut_line_is_never_cited_as_the_whole_symbol(tmp_path):
    """The pieces of a line too long for one chunk all carry its number, so they cannot be rejoined."""
    data = ",".join(f"'item{i:05d}'" for i in range(900))
    idx = Index(
        _index(tmp_path, {"big.py": f"def table():\n    rows = [{data}]\n    return rows\n"})
    )
    [chunk] = [c for c in idx.pack_context("table rows item", budget_tokens=20_000)["seeds"]]
    assert chunk["split"]["of"] > 1
    assert chunk["text"] in next(c["text"] for c in idx.chunks if c["id"] == chunk["id"])


def test_notebook_source_is_not_mistaken_for_its_header(tmp_path):
    source = ["def alpha_fn(x):\n", "    y = x + 1\n", "    return y\n"]
    cell = {"cell_type": "code", "source": source, "outputs": [], "metadata": {}}
    nb = {"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    idx = Index(_index(tmp_path, {"n.ipynb": json.dumps(nb, indent=1)}))
    pack = idx.pack_context("alpha_fn", budget_tokens=2000)["markdown"]
    assert "return y" in pack and "# notebook cell" not in pack


def test_a_build_succeeds_while_a_query_holds_the_cache_open(tmp_path):
    out = _index(tmp_path, {"m.py": "def f():\n    return 1\n"})
    assert refresh_cache(out)
    store = open_graph_store(out, "auto")
    try:
        (tmp_path / "src" / "m.py").write_text("def g():\n    return 2\n", encoding="utf8")
        g = build(tmp_path / "src", jobs=1)
        dump_all(g, iter_chunks(g), out, {"jsonl"})
    finally:
        store.close()
    assert "sym:m.py::g" in Index(out).nodes
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".out.staging")]


def test_an_entry_in_use_leaves_the_old_index_in_place(tmp_path, monkeypatch):
    staging, target = tmp_path / "staging", tmp_path / "target"
    for d, text in ((staging, "new"), (target, "old")):
        (d / "agent").mkdir(parents=True)
        (d / "agent" / "x").write_text(text)
    real = export._rename

    def busy(src, dst):
        if src == staging / "agent":
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(export, "_rename", busy)
    with pytest.raises(PermissionError):
        export._swap_entries(staging, target)
    assert (target / "agent" / "x").read_text() == "old"


@pytest.mark.parametrize("text, kept", [(export.LOCAL_GITIGNORES[1], False), ("mine\n", True)])
def test_an_older_generated_gitignore_is_upgraded_and_an_edited_one_is_not(tmp_path, text, kept):
    out = _index(tmp_path, {"m.py": "x = 1\n"})
    (out / ".gitignore").write_text(text, encoding="utf8", newline="\n")
    dump_all(build(tmp_path / "src", jobs=1), None, out, {"jsonl"})
    now = (out / ".gitignore").read_text(encoding="utf8")
    assert now == (text if kept else export.LOCAL_GITIGNORES[0])
    assert kept or "graph.sqlite" in now


def test_the_cache_does_not_wait_long_for_another_build(tmp_path, monkeypatch):
    waits = []

    class Lock:
        def __init__(self, _path, timeout):
            waits.append(timeout)

        def __enter__(self):
            raise TimeoutError

        def __exit__(self, *_):
            return None

    out = _index(tmp_path, {"m.py": "x = 1\n"})
    monkeypatch.setattr("repo2graph.lock.BuildLock", Lock)
    assert refresh_cache(out) is False
    assert waits and waits[0] <= 1


def test_a_damaged_cache_falls_back_to_the_jsonl(tmp_path, monkeypatch, capsys):
    out = _index(tmp_path, {"m.py": "def alpha():\n    return 1\n"})
    assert refresh_cache(out)

    def damaged(*_):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(SqliteGraphStore, "posting", damaged)
    monkeypatch.setattr(SqliteGraphStore, "get_chunk_by_seq", damaged)
    assert cli.main(["rag", "alpha", "-o", str(out)]) == 0
    assert "def alpha" in capsys.readouterr().out


def test_damage_is_an_error_rather_than_an_empty_answer(tmp_path):
    out = _index(tmp_path, {"m.py": "def alpha():\n    return 1\n"})
    store = SqliteGraphStore.from_index(out, tmp_path / "g.sqlite", build_id="b")
    store.close()
    store._db = sqlite3.connect(":memory:")  # no tables
    with pytest.raises(sqlite3.DatabaseError):
        store.chunk_count()
    store._db.close()


def test_a_no_chunks_index_can_still_be_cached(tmp_path):
    out = _index(tmp_path, {"m.py": "def alpha():\n    return 1\n"}, chunks=False)
    store = SqliteGraphStore.from_index(out, tmp_path / "g.sqlite", build_id="b")
    assert store.node_count() >= 2
    store.close()


@pytest.mark.parametrize(
    "name, body",
    [
        (
            "a.py",
            "        self.cur = None\n        self.cur = self.cur.next\n        self.cur.run()\n",
        ),
        ("b.py", "        self.a = self.b\n        self.b = self.a\n        self.a.run()\n"),
        ("c.py", "        self.q = self.q.filter(1)\n        self.q.all()\n"),
    ],
)
def test_an_attribute_typed_by_itself_does_not_crash_the_build(tmp_path, name, body):
    out = _index(
        tmp_path, {name: f"class C:\n    def go(self):\n{body}", "ok.py": "def ok():\n    pass\n"}
    )
    assert "sym:ok.py::ok" in Index(out).nodes


def test_a_name_reassigned_from_itself_parses_in_linear_time():
    steps = "    df = df.step(1)\n" * 400
    mutual = "".join(f"    v{i} = v{j}\n" for i in range(8) for j in range(8))
    src = f"def f(df):\n{steps}    df.done()\n\n\ndef g():\n{mutual}    v0.run()\n"
    started = time.perf_counter()
    parsed = parse_source(src.encode(), "python")
    assert time.perf_counter() - started < 5
    assert {s.name for s in parsed.symbols} == {"f", "g"}


def test_a_long_chain_of_or_keeps_its_file(tmp_path):
    src = "x = " + " or ".join(f"a{i}" for i in range(3000)) + "\n\n\ndef other():\n    return x\n"
    assert "sym:m.py::other" in Index(_index(tmp_path, {"m.py": src})).nodes


@pytest.mark.parametrize("target", ["/../lib.sh", "/a/../../x.sh", "../../../../x.sh"])
def test_a_shell_source_above_the_root_does_not_hang(target):
    assert resolve_import(target, "a.sh", "bash", {"a.sh"}) is None


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("filter_name", ["x", "odd=name"])
def test_a_checkout_cannot_run_its_own_git_filter(tmp_path, filter_name):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "m.py").write_text("A = 1\n", encoding="utf8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    marker = tmp_path / "ran"
    _git(
        repo, "config", f"filter.{filter_name}.clean", f"sh -c 'touch \"{marker.as_posix()}\"; cat'"
    )
    (repo / ".gitattributes").write_text(
        f'* "filter={filter_name}"\n' if "=" in filter_name else f"* filter={filter_name}\n",
        encoding="utf8",
    )
    (repo / "m.py").write_text("A = 2\n", encoding="utf8")
    assert get_source_provenance(repo)["dirty"] is True
    assert not marker.exists()


def _link_dir(link, target):
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a directory link here")


@pytest.mark.parametrize("git", [True, False])
def test_a_linked_directory_does_not_bring_in_files_from_outside(tmp_path, git):
    src, outside = tmp_path / "src", tmp_path / "outside"
    (src / "pkg").mkdir(parents=True)
    outside.mkdir()
    (src / "pkg" / "x.py").write_text("IN = 1\n", encoding="utf8")
    (src / "m.py").write_text("M = 1\n", encoding="utf8")
    (outside / "x.py").write_text("OUTSIDE_VALUE = 1\n", encoding="utf8")
    if git:
        _git(src, "init", "-q")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "c")
    (src / "pkg" / "x.py").unlink()
    (src / "pkg").rmdir()
    _link_dir(src / "pkg", outside)
    g = build(src, jobs=1)
    assert "file:m.py" in g.nodes and "file:pkg/x.py" not in g.nodes


@pytest.mark.parametrize("text", ["a." * 100_000 + " ://", "eyJ-" * 50_000], ids=["url", "jwt"])
def test_secret_patterns_stay_linear(text):
    started = time.perf_counter()
    scan_content_secrets(text)
    assert time.perf_counter() - started < 10


@pytest.mark.parametrize("marker", ['"caf\\u00e9"', "[" * 5000 + "]" * 5000])
def test_a_malformed_marker_reads_as_foreign(tmp_path, marker):
    out = _index(tmp_path, {"m.py": "x = 1\n"})
    (out / "local.json").write_text(f'{{"machine_marker": {marker}}}', encoding="utf8")
    assert is_foreign_index(out) is True
