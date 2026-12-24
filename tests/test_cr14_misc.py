"""Regression tests for the CodeRabbit findings on hints, integrity, MCP and packs."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from repo2graph import cli_build
from repo2graph.cli import main
from repo2graph.events import shell_arg
from repo2graph.integrity import verify_artifacts
from repo2graph.mcp import common, tools
from repo2graph.query import Index


def _index(tmp_path: Path, files: dict[str, str]) -> Path:
    src, out = tmp_path / "src", tmp_path / "idx"
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text, encoding="utf8", newline="\n")
    assert main(["build", str(src), "-o", str(out)]) in (0, None)
    return out


def test_a_whole_line_that_fills_a_part_is_not_a_fragment(tmp_path):
    from repo2graph.chunks import MAX_CHARS

    line = ("alpha " * MAX_CHARS)[:MAX_CHARS]
    out = _index(tmp_path, {"README.md": line + "\n"})
    pack = Index(out).pack_context("alpha", budget_chars=20000)
    assert "alpha" in pack["markdown"]
    assert "cut inside a long line" not in pack["markdown"]


def test_a_cut_line_is_still_marked(tmp_path):
    out = _index(tmp_path, {"README.md": "alpha " * 2000 + "\n"})
    pack = Index(out).pack_context("alpha", budget_chars=40000)
    assert "cut inside a long line" in pack["markdown"]


def test_a_split_caller_shows_the_part_that_fits(tmp_path):
    body = "".join(
        f"    step_{i} = 'filler value number {i:05d} of the caller'\n" for i in range(140)
    )
    code = f"def leaf_target():\n    return 1\n\n\ndef caller():\n{body}    return leaf_target()\n"
    out = _index(tmp_path, {"m.py": code})
    idx = Index(out)
    assert sum(c.get("qualname") == "caller" for c in idx.chunks) > 1
    pack = idx.pack_context("leaf_target", k=1, budget_chars=10000)
    assert "step_0 = " in pack["markdown"]


def test_shell_arg_quotes_a_backslash_outside_windows():
    got = shell_arg("a\\b")
    assert got == ("a\\b" if os.name == "nt" else "'a\\b'")


def test_index_status_corrupt_hint_names_the_index(tmp_path, capsys):
    out = _index(tmp_path, {"m.py": "def f():\n    return 1\n"})
    (out / "agent" / "nodes.jsonl").write_text("garbage\n", encoding="utf8")
    capsys.readouterr()
    main(["index-status", "-o", str(out)])
    assert f"run `repo2graph doctor {shell_arg(out.resolve())}`" in capsys.readouterr().out


def test_a_deleted_artifact_without_its_checksum_is_still_missed(tmp_path):
    out = _index(tmp_path, {"m.py": "def f():\n    return 1\n"})
    manifest = out / "agent" / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf8"))
    del data["checksums"]["agent/nodes.jsonl"]
    manifest.write_text(json.dumps(data), encoding="utf8")
    (out / "agent" / "nodes.jsonl").unlink()
    assert "Missing critical artifact: nodes.jsonl" in verify_artifacts(out).errors


def test_a_build_without_jsonl_rechecks_the_index_under_the_lock(tmp_path, monkeypatch):
    src, out = tmp_path / "src", tmp_path / "idx"
    src.mkdir()
    (src / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    real = cli_build._build_lock
    raced = []

    @contextmanager
    def another_build_finishes_first(outdir, args):
        if not raced:
            raced.append(1)
            assert main(["build", str(src), "-o", str(out)]) in (0, None)
        with real(outdir, args):
            yield

    monkeypatch.setattr(cli_build, "_build_lock", another_build_finishes_first)
    with pytest.raises(SystemExit, match="has no jsonl"):
        main(["build", str(src), "-o", str(out), "--formats", "html"])
    assert (out / "agent" / "nodes.jsonl").is_file()


def test_setup_names_the_stale_index_built_by_hand(tmp_path, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    assert main(["build", str(root), "-o", str(root / ".r2g")]) in (0, None)
    (root / "m.py").write_text("def f():\n    return 2 + 2\n", encoding="utf8")
    capsys.readouterr()
    main(["setup", str(root)])
    said = capsys.readouterr().out
    built = f"repo2graph build {shell_arg(root.resolve())} -o {shell_arg(root.resolve() / '.r2g')}"
    assert "stale (" in said and "1 modified" in said
    assert f"`{built} --incremental` and your usual flags" in said


def test_a_secret_keyword_hides_the_directory_node_too(tmp_path, monkeypatch):
    out = _index(tmp_path, {"src/zephyr/a.py": "def f():\n    return 1\n"})
    monkeypatch.setitem(common.SECRET_RULES, "keywords", ["zephyr"])
    idx = Index(out)
    assert idx.store.has("dir:src/zephyr")
    assert common._path_secret(idx, "dir:src/zephyr")
    assert not common._path_secret(idx, "dir:src")


def test_a_hub_the_held_index_cannot_classify_is_dropped(tmp_path):
    out = _index(tmp_path, {"m.py": "def f():\n    return 1\n"})
    hubs = [{"node_id": "file:m.py"}, {"node_id": "file:only-in-a-newer-build.py"}]
    got = json.loads(tools._hide_secrets(Index(out), json.dumps({"top_hub_nodes": hubs})))
    assert got["top_hub_nodes"] == [{"node_id": "file:m.py"}]
