"""Regressions for the findings of the pre-release CodeRabbit review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo2graph import demo, graphdiff
from repo2graph.chunks import iter_chunks
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.parse import BuildConfig, component_script
from repo2graph.query import Index, read_bm25


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf8", newline="\n")
    return root


def _routes(g, path: str) -> set[str]:
    """The route ids whose handler lives at `sym:<path>`."""
    return {
        e["src"] for e in g.edges if e["type"] == "ROUTES_TO" and e["dst"].startswith(f"sym:{path}")
    }


DJANGO = {
    "urls.py": (
        "from django.urls import path\nfrom views import with_slash, without_slash\n\n"
        'urlpatterns = [path("items", without_slash), path("items/", with_slash)]\n'
    ),
    "views.py": "def with_slash(request): pass\n\n\ndef without_slash(request): pass\n",
}


def test_django_routes_keep_a_declared_trailing_slash(tmp_path):
    g = build(_write(tmp_path, DJANGO), jobs=1, config=BuildConfig(framework_edges=True))
    routes = {(e["src"], e["dst"]) for e in g.edges if e["type"] == "ROUTES_TO"}
    assert routes == {
        ("route:ANY /items", "sym:views.py::without_slash"),
        ("route:ANY /items/", "sym:views.py::with_slash"),
    }


FASTAPI = {
    "app.py": (
        "from fastapi import APIRouter\n\nrouter = APIRouter(prefix='/public')\n\n\n"
        "@router.get('/items')\ndef public_items(): pass\n\n\n"
        "def make():\n    router = APIRouter(prefix='/private')\n\n"
        "    @router.get('/items')\n    def private_items(): pass\n\n    return router\n"
    )
}


def test_a_router_rebound_in_a_nested_scope_gets_no_module_prefix(tmp_path):
    g = build(_write(tmp_path, FASTAPI), jobs=1, config=BuildConfig(framework_edges=True))
    assert _routes(g, "app.py::make") == {"route:GET /items"}


def test_a_deleted_test_file_is_impact_but_not_a_test_to_run():
    diff = (
        "diff --git a/tests/test old.py b/tests/test old.py\ndeleted file mode 100644\n"
        "--- a/tests/test old.py\t\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-x\n-y\n-z\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert dict(spans) == {"tests/test old.py": [(0, 0)]}
    assert spans.deleted == {"tests/test old.py"}


def test_the_demo_refuses_an_index_dir_holding_other_files(tmp_path):
    out = tmp_path / ".r2g"
    (out / "human").mkdir(parents=True)
    (out / "notes.txt").write_text("keep me", encoding="utf8")
    with pytest.raises(FileExistsError, match=r"notes.txt"):
        demo._check_demo_index_dir(tmp_path)
    (out / "notes.txt").unlink()
    demo._check_demo_index_dir(tmp_path)  # an index alone is fine


@pytest.fixture
def bm25_index(tmp_path):
    root = _write(tmp_path / "src", {"m.py": "def alpha():\n    return 1\n"})
    g = build(root, jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    return out


@pytest.mark.parametrize(
    "mangle",
    [
        lambda meta, post: post.__setitem__(
            0, {"t": "alpha", "p": [[9, 1]]}
        ),  # past the last chunk
        lambda meta, post: post.__setitem__(0, {"t": "alpha", "p": [[0, 0]]}),  # a zero count
        lambda meta, post: meta.__setitem__("lengths", [None] * len(meta["lengths"])),
        lambda meta, post: meta.__setitem__("avgdl", None),
    ],
)
def test_malformed_bm25_data_is_rejected_by_the_shared_reader(bm25_index, mangle):
    meta_p, post_p = bm25_index / "agent" / "bm25.meta.json", bm25_index / "agent" / "bm25.jsonl"
    meta = json.loads(meta_p.read_text(encoding="utf8"))
    postings = [json.loads(ln) for ln in post_p.read_text(encoding="utf8").splitlines() if ln]
    ids = meta["chunk_ids"]
    assert read_bm25(bm25_index, ids) is not None
    mangle(meta, postings)
    meta_p.write_text(json.dumps(meta), encoding="utf8")
    post_p.write_text("".join(json.dumps(p) + "\n" for p in postings), encoding="utf8")
    assert read_bm25(bm25_index, ids) is None
    assert Index(bm25_index).pack_context("alpha")["chunks"]  # rebuilt from the chunks, not crashed


def test_a_closing_script_tag_spelling_script_does_not_open_a_block():
    raw = b'<script>one()</script x="<script>">\n<p>markup</p>\n<script>two()</script>\n'
    _lang, code = component_script(raw)
    assert b"markup" not in code and b"one()" in code and b"two()" in code
    assert code.count(b"\n") == raw.count(b"\n")  # line numbers are preserved


# --- round two: the tests the first review round asked for ---------------------

import subprocess  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from repo2graph import doctor, export, fetch, status  # noqa: E402
from repo2graph.discovery import discover  # noqa: E402
from repo2graph.graphdiff import find_affected_tests  # noqa: E402
from repo2graph.integrity import compute_file_checksum  # noqa: E402
from repo2graph.mcp.server import _generation_moved  # noqa: E402
from repo2graph.security import redact_content, scan_content_secrets  # noqa: E402
from repo2graph.tasks import snapshot  # noqa: E402


@pytest.mark.parametrize(
    ("current", "expected_changes"),
    [("def value():\n    return 1\n", 0), ("def value():\n    return 2\n", 1)],
)
def test_chunk_reads_record_source_drift(tmp_path, current, expected_changes):
    source = tmp_path / "m.py"
    source.write_text("def value():\n    return 1\n", encoding="utf8")
    graph = build(tmp_path, jobs=1)
    source.write_text(current, encoding="utf8")
    list(iter_chunks(graph))
    assert graph.stats["files_changed_during_build"] == expected_changes


@pytest.mark.parametrize("pattern", ["vendor/**", "**/vendor/**"])
def test_included_vendor_is_indexed_and_watched(tmp_path, monkeypatch, pattern):
    from repo2graph import discovery

    monkeypatch.setattr(discovery, "_git_files", lambda root: None)
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "a.py").write_text("value = 1\n", encoding="utf8")
    assert [rel for rel, _ in discover(tmp_path, include_globs=[pattern])] == ["vendor/a.py"]
    assert sorted(snapshot(tmp_path, {"vendor"}, include_globs=[pattern])) == ["vendor/a.py"]
    assert list(discover(tmp_path)) == []
    assert snapshot(tmp_path, {"vendor"}) == {}


def test_missing_index_summary_does_not_include_exception_paths(tmp_path, monkeypatch):
    def missing(*_args, **_kwargs):
        raise FileNotFoundError("/private/My Project/confidential/index")

    monkeypatch.setattr(status, "index_status", missing)
    assert doctor._index_summary(tmp_path, None, False) == {
        "available": False,
        "error": "no repo2graph index at the output directory",
    }


def test_edge_quality_continues_after_a_deeply_nested_record(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "edges.jsonl").write_text(
        "[" * 10000 + "0" + "]" * 10000 + '\n{"type":"CALLS","confidence":1.0}\n',
        encoding="utf8",
    )
    quality = doctor._edge_quality(tmp_path)
    assert quality["available"] is True
    assert quality["total"] == 1
    assert quality["by_type"] == {"CALLS": 1}


def test_a_failed_rollback_is_reported_on_the_swap_error(tmp_path, monkeypatch):
    staging, target = tmp_path / "staging", tmp_path / "target"
    for d, text in ((staging, "new"), (target, "old")):
        (d / "agent").mkdir(parents=True)
        (d / "agent" / "manifest.json").write_text(text)
        (d / "local.json").write_text(text)
    real = export._rename

    def busy(src, dst):
        if src == staging / "local.json":
            raise PermissionError("in use")
        if src.name.startswith(".agent.old."):
            raise PermissionError("cannot restore")
        real(src, dst)

    monkeypatch.setattr(export, "_rename", busy)
    with pytest.raises(OSError) as info:
        export._swap_entries(staging, target)
    assert any("rollback failed" in n for n in getattr(info.value, "__notes__", []))


def test_index_github_rechecks_output_after_clone(tmp_path, monkeypatch):
    keep = tmp_path / "keep"
    out = keep / "repo" / "generated"

    def cloned(_spec, workdir, **_kwargs):
        src = workdir / "repo"
        out.mkdir(parents=True)
        (out / "notes.txt").write_text("keep me", encoding="utf8")
        return src

    def unexpected_build(*_args, **_kwargs):
        pytest.fail("build started before post-clone output validation")

    monkeypatch.setattr(fetch, "clone", cloned)
    monkeypatch.setattr(fetch, "head_sha", lambda _src: "test")
    monkeypatch.setattr("repo2graph.graph.build", unexpected_build)
    with pytest.raises(ValueError, match="non-repo2graph files"):
        fetch.index_github("owner/repo", out, keep_clone=keep)
    assert (out / "notes.txt").read_text(encoding="utf8") == "keep me"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def test_a_deleted_test_is_excluded_and_marks_the_selection_incomplete(tmp_path):
    root = _write(
        tmp_path / "repo",
        {
            "m.py": "def f():\n    return 1\n",
            "tests/test_old.py": "from m import f\n\ndef test_f():\n    assert f()\n",
        },
    )
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c")
    (root / "tests" / "test_old.py").unlink()
    g = build(root, jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    result = find_affected_tests(Index(out), base_commit="HEAD", repo_path=root)
    assert result["affected_tests"] == []
    assert result["truncated"] is True
    assert result["incomplete_reason"] == (
        "1 deleted file(s) whose former callers and tests this index cannot see; run the full suite"
    )


def test_a_moved_generation_is_seen_even_when_the_manifest_was_never_needed(bm25_index):
    (bm25_index / "agent" / "bm25.meta.json").unlink()  # the manifest is not read for BM25
    index = Index(bm25_index)
    assert not _generation_moved(index, bm25_index)
    manifest_p = bm25_index / "agent" / "manifest.json"
    manifest = json.loads(manifest_p.read_text(encoding="utf8"))
    manifest["build_id"] = "another-build"
    manifest_p.write_text(json.dumps(manifest), encoding="utf8")
    assert _generation_moved(index, bm25_index)


def test_jwt_segments_above_previous_limits_are_redacted():
    for value, end in (
        ("eyJ" + "a" * 4097 + ".eyJ" + "b" * 10 + ".c", 4125),
        ("eyJ" + "a" * 10 + ".eyJ" + "b" * 65537 + ".c", 65565),
    ):
        text = f'value = "{value}"'
        assert scan_content_secrets(text) == [("jwt", 9, end)]
        assert redact_content(text) == ('value = "[REDACTED:jwt]"', 1)


def test_basic_auth_url_respects_authority_boundaries():
    for text in ("https://host:443?contact=a@b", "https://host:443#contact=a@b"):
        assert scan_content_secrets(text) == []
    assert scan_content_secrets("https://alice:p@ss@x@host/path") == [("basic_auth_url", 0, 21)]


def test_a_scip_file_the_resolver_did_not_read_records_no_reuse(bm25_index, tmp_path):
    scip = tmp_path / "index.scip"
    scip.write_bytes(b"A")
    status._SCIP_DIGEST_OF_KEY["k"] = compute_file_checksum(scip)
    g = SimpleNamespace(
        limits_hit={},
        stats={},
        config=SimpleNamespace(scip_index=str(scip)),
        scip_digest="sha256:another",
        clean_texts=SimpleNamespace(digests=set()),
    )
    local_p = bm25_index / "local.json"
    before = local_p.read_text(encoding="utf8")
    status.record(bm25_index, "k", g, {})
    assert local_p.read_text(encoding="utf8") == before, "a mismatched SCIP digest must not record"
    g.scip_digest = compute_file_checksum(scip)
    status.record(bm25_index, "k", g, {})
    assert status.RECORD in json.loads(local_p.read_text(encoding="utf8"))
