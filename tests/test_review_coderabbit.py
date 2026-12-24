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
    _write(out, {"agent/nodes.jsonl": "", "human/overview.md": ""})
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
            "-c",
            "core.quotepath=false",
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
        timeout=60,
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


# --- round three -----------------------------------------------------------------

from repo2graph.mcp.tools import dispatch  # noqa: E402


def test_an_unreadable_source_during_chunking_withholds_reuse(tmp_path, monkeypatch):
    source = tmp_path / "m.py"
    source.write_text("def value():\n    return 1\n", encoding="utf8")
    graph = build(tmp_path, jobs=1)
    source.unlink()
    list(iter_chunks(graph))
    assert graph.stats["files_changed_during_build"] >= 1


@pytest.mark.parametrize(
    "layout, stranger",
    [
        (
            {"manifest.json": '{"format": "repo2graph/1"}', "nodes.jsonl": ""},
            "notes.txt",
        ),  # the old flat layout
        (
            {"agent/manifest.json": '{"format": "repo2graph/1"}'},
            ".notes",
        ),  # a dotfile is not the exporter's
    ],
)
def test_the_demo_refuses_strangers_in_every_layout(tmp_path, layout, stranger):
    out = tmp_path / ".r2g"
    _write(out, layout)
    demo._check_demo_index_dir(tmp_path)  # a legacy or current index alone is fine
    (out / stranger).write_text("mine", encoding="utf8")
    with pytest.raises(FileExistsError, match=stranger.replace(".", r"\.")):
        demo._check_demo_index_dir(tmp_path)


def test_a_jwt_whose_signature_ends_in_a_dash_is_redacted():
    token = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + ".c-"
    assert scan_content_secrets(f'"{token}"') == [("jwt", 1, 1 + len(token))]
    assert redact_content(f'"{token}"') == ('"[REDACTED:jwt]"', 1)


def test_a_compact_generator_export_is_an_explicit_export(tmp_path):
    files = {
        "api.js": "export function run() {}\n",
        "barrel.js": "export function*run() { yield 1 }\nexport * from './api.js'\n",
        "a.js": "import { run } from './barrel.js'\nexport function f() { run() }\n",
    }
    g = build(_write(tmp_path, files), jobs=1)
    calls = {
        e["dst"]: e["confidence"]
        for e in g.edges
        if e["src"] == "sym:a.js::f" and e["type"] == "CALLS"
    }
    assert calls == {"sym:barrel.js::run": 1.0}


def test_paths_include_every_meeting_node(tmp_path):
    root = _write(
        tmp_path / "project",
        {
            "diamond.py": (
                "def target():\n    return 1\n\n"
                "def left():\n    return target()\n\n"
                "def right():\n    return target()\n\n"
                "def start():\n    return left() + right()\n"
            )
        },
    )
    g = build(root, jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    index = Index(out)
    args = {
        "from_id": "sym:diamond.py::start",
        "to_id": "sym:diamond.py::target",
        "edge_types": ["CALLS"],
        "max_hops": 2,
        "max_paths": 2,
    }
    reply = json.loads(dispatch(index, "repo_path_between", args))
    paths = {tuple(step["node_id"] for step in path) for path in reply["paths"]}
    assert paths == {
        ("sym:diamond.py::start", "sym:diamond.py::left", "sym:diamond.py::target"),
        ("sym:diamond.py::start", "sym:diamond.py::right", "sym:diamond.py::target"),
    }
    args["max_paths"] = 1
    limited = json.loads(dispatch(index, "repo_path_between", args))
    assert len(limited["paths"]) == 1
    assert tuple(step["node_id"] for step in limited["paths"][0]) in paths


def test_direct_neighbour_totals_are_not_samples(tmp_path):
    src = "def hub():\n    return 1\n\n\n" + "".join(
        f"def caller_{i}():\n    return hub()\n\n\n" for i in range(1001)
    )
    g = build(_write(tmp_path / "project", {"wide.py": src}), jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    index = Index(out)
    reply = json.loads(
        dispatch(
            index,
            "repo_neighbours",
            {"node_id": "sym:wide.py::hub", "hops": 2, "format": "json", "limit": 5},
        )
    )
    assert reply["counts"]["CALLS in"] == 1001
    text = dispatch(
        index, "repo_neighbours", {"node_id": "sym:wide.py::hub", "hops": 2, "limit": 5}
    )
    # A counted direct caller is never reported again as "further" (the one
    # further node is the repository the file belongs to, two hops away).
    assert "CALLS in 1001" in text and "further 1." in text


def test_blast_radius_counts_every_cochange_partner_and_still_reports_the_cut(tmp_path):
    root = _write(tmp_path / "repo", {f"{n}.py": f"{n} = 1\n" for n in ("hub", "p1", "p2", "p3")})
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c0")
    for i in range(3):
        for n in ("hub", "p1", "p2", "p3"):
            (root / f"{n}.py").write_text(f"{n} = {i + 2}\n", encoding="utf8")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", f"c{i + 1}")
    g = build(root, jobs=1, git_history=10)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    reply = json.loads(
        dispatch(Index(out), "repo_blast_radius", {"node_id": "file:hub.py", "limit": 1})
    )
    assert len(reply["cochange"]) == 1
    assert reply["summary"]["files_affected"] == 3
    assert reply["summary"]["truncated"] is True


@pytest.mark.parametrize("policy", ["off", "warn-only"])
def test_refresh_keeps_an_exclude_file_floor(tmp_path, policy):
    from repo2graph import tasks

    project = _write(
        tmp_path / "project",
        {
            "m.py": 'def f():\n    return "AKIAABCDEFGHIJKLMNOP"\n',
            ".repo2graph.toml": 'secret-policy = "exclude-file"\n',
        },
    )
    out = project / ".r2g"
    tasks.build_index(project, out)
    (project / ".repo2graph.toml").write_text(f'secret-policy = "{policy}"\n', encoding="utf8")
    tasks.build_index(project, out, refresh=True)
    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert manifest["secret_filter_policy"] == "exclude-file"
    assert "AKIAABCDEFGHIJKLMNOP" not in (out / "agent" / "chunks.jsonl").read_text(encoding="utf8")


# --- round four ------------------------------------------------------------------

import os  # noqa: E402
import sys  # noqa: E402


def test_status_artifact_readers_reject_an_idle_fifo(tmp_path):
    if sys.platform == "win32" or not hasattr(os, "mkfifo"):
        pytest.skip("requires POSIX FIFOs")
    agent = tmp_path / "agent"
    agent.mkdir()
    artifact = agent / "nodes.jsonl"
    artifact.write_bytes(b"{}")
    assert status._read_regular(artifact) == b"{}"
    artifact.unlink()
    os.mkfifo(artifact)
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from repo2graph.status import _artifacts_intact, _read_regular\n"
        "path = Path(sys.argv[1])\n"
        "try:\n"
        "    _read_regular(path)\n"
        "except ValueError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('accepted a FIFO')\n"
        "manifest = {'written': ['agent/nodes.jsonl'], 'checksums': {'agent/nodes.jsonl': 'x'}}\n"
        "assert _artifacts_intact(path.parent.parent, manifest) is False\n"
        "print('rejected')\n"
    )
    # In a child with a deadline: a blocking open would otherwise hang the suite.
    result = subprocess.run(
        [sys.executable, "-c", code, str(artifact)], capture_output=True, check=True, timeout=10
    )
    assert result.stdout == b"rejected\n"


def test_an_export_clause_without_a_source_beats_a_star(tmp_path):
    files = {
        "api.js": "export function run() {}\n",
        "barrel.js": "function run() {}\nexport { run };\nexport * from './api.js'\n",
        "a.js": "import { run } from './barrel.js'\nexport function f() { run() }\n",
    }
    g = build(_write(tmp_path, files), jobs=1)
    calls = {
        e["dst"]: e["confidence"]
        for e in g.edges
        if e["src"] == "sym:a.js::f" and e["type"] == "CALLS"
    }
    assert calls == {"sym:barrel.js::run": 1.0}


def test_a_jwt_after_a_hyphen_is_still_found():
    token = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + ".sig"
    text = f'url = "https://example.test/session-{token}"'
    assert [kind for kind, _s, _e in scan_content_secrets(text)] == ["jwt"]
    assert token not in redact_content(text)[0]


# --- round five ------------------------------------------------------------------


def test_a_hostile_line_range_does_not_allocate_per_line(bm25_index):
    """A billion-line residual record is counted by interval arithmetic, not a set."""
    index = Index(bm25_index)
    chunk = {
        "id": "x",
        "node_id": "file:demo.py",
        "type": "file",
        "path": "demo.py",
        "start_line": 1,
        "end_line": 1_000_000_000,
        "text": "# file: demo.py (python, 1000000000 lines)\nneedle",
    }
    index.by_node["file:demo.py"] = [chunk]
    assert index._holds_code(chunk) is True  # returned, rather than exhausting memory


def test_a_password_holding_a_hash_or_query_mark_is_still_a_credential():
    for text in ("https://u:pa#ss@host/x", "https://u:pa?ss@host/x"):
        assert [k for k, _s, _e in scan_content_secrets(text)] == ["basic_auth_url"]
    assert scan_content_secrets("https://host:443?contact=a@b") == []


def test_a_quoted_comment_is_not_an_export_source(tmp_path):
    files = {
        "other.js": "export function run() {}\n",
        "barrel.js": "function run() {}\nexport { run /* './other.js' */ };\n",
        "a.js": "import { run } from './barrel.js'\nexport function f() { run() }\n",
    }
    g = build(_write(tmp_path, files), jobs=1)
    calls = {
        e["dst"]: e["confidence"]
        for e in g.edges
        if e["src"] == "sym:a.js::f" and e["type"] == "CALLS"
    }
    assert calls == {"sym:barrel.js::run": 1.0}


# --- round six -------------------------------------------------------------------


def _calls_of_f(tmp_path: Path, files: dict[str, str]) -> dict[str, float]:
    g = build(_write(tmp_path, files), jobs=1)
    return {
        e["dst"]: e["confidence"]
        for e in g.edges
        if e["src"] == "sym:a.js::f" and e["type"] == "CALLS"
    }


IMPORTER = {"a.js": "import { run } from './barrel.js'\nexport function f() { run() }\n"}
OTHER = {"api.js": "export function run() {}\n"}


@pytest.mark.parametrize(
    "barrel",
    [
        "export /* note */ function run() {}\nexport * from './api.js'\n",
        "export const first = 0, run = () => {};\nexport * from './api.js'\n",
    ],
)
def test_every_explicit_export_form_beats_a_star(tmp_path, barrel):
    files = {**OTHER, **IMPORTER, "barrel.js": barrel}
    assert _calls_of_f(tmp_path, files) == {"sym:barrel.js::run": 1.0}


def test_an_unterminated_comment_opener_is_stripped_in_linear_time():
    """A child with a generous deadline, not a wall-clock assertion: quadratic
    stripping of 64,000 openers would take minutes, linear a moment."""
    code = (
        "from repo2graph.parse import parse_import_details\n"
        "raw = 'export const sample = `' + '/*x ' * 64000 + '`;'\n"
        "assert parse_import_details(raw, 'javascript') == []\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, timeout=30)


def test_a_router_passed_as_a_parameter_shadows_the_module_router(tmp_path):
    src = (
        "from fastapi import APIRouter\n\nif True:\n    router = APIRouter(prefix='/public')\n\n\n"
        "def make(router):\n    @router.get('/items')\n    def items(): pass\n\n    return router\n"
    )
    g = build(_write(tmp_path, {"app.py": src}), jobs=1, config=BuildConfig(framework_edges=True))
    assert _routes(g, "app.py::make") == {"route:GET /items"}


def test_a_path_deleted_then_added_again_is_not_deleted():
    diff = (
        "diff --git a/t.py b/t.py\ndeleted file mode 120000\n--- a/t.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
        "diff --git a/t.py b/t.py\nnew file mode 100644\n--- /dev/null\n+++ b/t.py\n@@ -0,0 +1 @@\n+y\n"
    )
    spans = graphdiff.parse_git_diff_ranges(diff)
    assert spans.deleted == set()
    assert "t.py" in spans


def test_cited_neighbours_suppress_an_identical_copy():
    body = "def helper(x):\n    return x + 1  # " + "same body " * 10
    seed = {
        "id": "s",
        "node_id": "sym:m.py::alpha",
        "type": "symbol",
        "path": "m.py",
        "start_line": 1,
        "end_line": 2,
        "text": "def alpha():\n    return 1",
        "why": "seed",
    }

    def twin(i: int) -> dict:
        return {
            "id": f"n{i}",
            "node_id": f"sym:{i}.py::helper",
            "type": "symbol",
            "path": f"{i}.py",
            "start_line": 1,
            "end_line": 2,
            "text": body,
            "why": "CALLS",
        }

    from repo2graph.query import _fit_pack

    picked, _fitted, _cut = _fit_pack("", [[seed]], [[twin(1)], [twin(2)]], [], True, 0, len, False)
    assert [p["id"] for p, _t in picked] == ["s", "n1"]


# --- round seven -----------------------------------------------------------------


def test_scip_leaves_a_line_the_receiver_pass_changed_to_the_tiers():
    """Two SCIP references for a line of three calls: once receiver settlement
    removes one call, the two references must not be paired with the two left."""
    from collections import Counter

    from repo2graph.scip import ScipResolver, _Covered

    g = build.__globals__["Graph"](Path("."), "t")
    g.add_node("sym:m.py::A.run", type="symbol", name="run", path="m.py")
    g.add_node("sym:m.py::B.run", type="symbol", name="run", path="m.py")
    g.add_node("sym:m.py::f", type="symbol", name="f", path="m.py")
    r = ScipResolver.__new__(ScipResolver)
    r.g, r.stats, r.defined = g, Counter(), set()
    r.mapping = {"A#run().": "sym:m.py::A.run", "B#run().": "sym:m.py::B.run"}
    r.emit_call = lambda sid, target, **attrs: g.add_edge(sid, target, "CALLS", **attrs)
    r.covered = {
        "m.py": _Covered(
            refs={5: [(4, "A#run().", "run"), (14, "B#run().", "run")]},
            relationships={},
            def_lines=set(),
        )
    }
    remaining = [{"name": "run", "line": 5}, {"name": "run", "line": 5}]
    original = [*remaining, {"name": "run", "line": 5}]
    count, _first = r.calls("m.py", "sym:m.py::f", "run", 2, "method", remaining, None, original)
    assert count == 2 and not [e for e in g.edges if e["type"] == "CALLS"]
    # The unchanged group pairs as before.
    count, _first = r.calls("m.py", "sym:m.py::f", "run", 2, "method", remaining)
    assert count == 0 and {e["dst"] for e in g.edges} == {"sym:m.py::A.run", "sym:m.py::B.run"}


def test_each_swap_attempt_uses_its_own_backup_name(tmp_path, monkeypatch):
    """A backup a failed rollback left behind must not block the next attempt."""
    staging, target = tmp_path / "staging", tmp_path / "target"
    for d, text in ((staging, "new"), (target, "old")):
        (d / "agent").mkdir(parents=True)
        (d / "agent" / "manifest.json").write_text(text)
    stale = target / f".agent.old.{os.getpid()}"
    stale.mkdir()
    (stale / "manifest.json").write_text("stale")
    export._swap_entries(staging, target)
    assert (target / "agent" / "manifest.json").read_text() == "new"
    assert (stale / "manifest.json").read_text() == "stale"  # the recovery copy stays


# --- round eight -----------------------------------------------------------------


def test_source_matching_ignores_only_export_time_skip_counts(tmp_path, monkeypatch):
    from repo2graph import discovery

    source = tmp_path / "m.py"
    source.write_bytes(b"")

    def rediscover(*_args, stats, **_kwargs):
        stats["discovery"] = "walk"
        return iter([("m.py", source)])

    monkeypatch.setattr(discovery, "discover", rediscover)
    hashes = {"m.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}
    counts = {"discovery": "walk", "skipped_secret_chunks": 1}
    assert status._sources_match(tmp_path, hashes, counts, None, None, BuildConfig())
    rejected = {**counts, "skipped_secret": 1}  # a discovery counter rediscovery did not see
    assert not status._sources_match(tmp_path, hashes, rejected, None, None, BuildConfig())


def test_an_export_clause_holding_a_comment_beats_a_star(tmp_path):
    files = {
        **OTHER,
        **IMPORTER,
        "barrel.js": "function run() {}\nexport /* note */ { run };\nexport * from './api.js'\n",
    }
    assert _calls_of_f(tmp_path, files) == {"sym:barrel.js::run": 1.0}


@pytest.mark.parametrize("setting", ["", 'secret-policy = "redact-match"\n'])
def test_refresh_keeps_exclude_file_when_the_config_falls_back(tmp_path, setting):
    from repo2graph import tasks

    project = _write(
        tmp_path / "project",
        {
            "m.py": 'def f():\n    return "AKIAABCDEFGHIJKLMNOP"\n',
            ".repo2graph.toml": 'secret-policy = "exclude-file"\n',
        },
    )
    out = project / ".r2g"
    tasks.build_index(project, out)
    (project / ".repo2graph.toml").write_text(setting, encoding="utf8")
    tasks.build_index(project, out, refresh=True)
    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert manifest["secret_filter_policy"] == "exclude-file"


def test_a_router_bound_by_a_loop_shadows_the_module_router(tmp_path):
    src = (
        "from fastapi import APIRouter\n\nif True:\n    router = APIRouter(prefix='/public')\n\n\n"
        "def make(routers):\n    for router in routers:\n        @router.get('/items')\n"
        "        def items(): pass\n    return routers\n"
    )
    g = build(_write(tmp_path, {"app.py": src}), jobs=1, config=BuildConfig(framework_edges=True))
    assert _routes(g, "app.py::make") == {"route:GET /items"}


# --- round ten -------------------------------------------------------------------


@pytest.mark.parametrize(
    "literal",
    ['"/*x " * 64000', "'\\\\\"' * 22000"],
    ids=["comment-openers", "escaped-quotes"],
)
def test_the_import_matcher_is_linear_on_hostile_literals(literal):
    """A child with a generous deadline: quadratic scanning would take minutes."""
    code = (
        "from repo2graph.parse import parse_import_details\n"
        f"raw = 'export const sample = `' + {literal} + '`;'\n"
        "parse_import_details(raw, 'javascript')\n"  # no import to find; it must simply return
    )
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, timeout=30)


def test_a_router_destructured_in_a_factory_shadows_the_module_router(tmp_path):
    src = (
        "from fastapi import APIRouter\n\nif True:\n    router = APIRouter(prefix='/public')\n\n\n"
        "def make(pair):\n    router, other = pair\n\n    @router.get('/items')\n"
        "    def items(): pass\n\n    return router\n"
    )
    g = build(_write(tmp_path, {"app.py": src}), jobs=1, config=BuildConfig(framework_edges=True))
    assert _routes(g, "app.py::make") == {"route:GET /items"}


def test_a_declaration_export_behind_a_long_comment_still_beats_a_star(tmp_path):
    barrel = "export /*" + "x" * 320 + "*/ function run() {}\nexport * from './api.js'\n"
    files = {**OTHER, **IMPORTER, "barrel.js": barrel}
    assert _calls_of_f(tmp_path, files) == {"sym:barrel.js::run": 1.0}


def test_a_reindented_copy_is_still_a_copy():
    from repo2graph.query import _fit_pack

    body = "def helper(x):\n    return x + 1  # " + "same body " * 10
    seed = {
        "id": "s",
        "node_id": "sym:m.py::alpha",
        "type": "symbol",
        "path": "m.py",
        "start_line": 1,
        "end_line": 2,
        "text": "def alpha():\n    return 1",
        "why": "seed",
    }

    def twin(i: int, indent: str) -> dict:
        return {
            "id": f"n{i}",
            "node_id": f"sym:{i}.py::helper",
            "type": "symbol",
            "path": f"{i}.py",
            "start_line": 1,
            "end_line": 2,
            "text": body.replace("\n    ", f"\n{indent}"),
            "why": "CALLS",
        }

    picked, _f, _c = _fit_pack(
        "", [[seed]], [[twin(1, "    ")], [twin(2, "        ")]], [], False, 0, len, False
    )
    assert [p["id"] for p, _t in picked] == ["s", "n1"]


def test_index_status_reports_the_submodule_scope(tmp_path):
    src = _write(tmp_path / "src", {"m.py": "x = 1\n"})
    g = build(src, jobs=1)
    out = tmp_path / "out"
    dump_all(g, iter_chunks(g), out, {"jsonl"})
    assert "submodules_checked" in status.index_status(out, repo=src)["source"]


def test_an_index_opened_mid_publish_is_not_taken_for_the_new_generation(bm25_index, monkeypatch):
    """Opened while manifest.json was unreadable, the instance used to read the
    *new* manifest later and so never looked moved: a stale reply with no note."""
    real = Index._load_manifest
    monkeypatch.setattr(Index, "_load_manifest", lambda self: {})
    index = Index(bm25_index)  # the old generation's data, its manifest unseen
    monkeypatch.setattr(Index, "_load_manifest", real)
    assert index.opened_build_id is None
    assert _generation_moved(index, bm25_index)


def test_a_neighbour_of_a_seed_the_budget_cut_is_left_out():
    """The budget cut seed b; its callee used to fill the room b left, as context
    for code the pack never showed."""
    from repo2graph.query import _fit_pack

    def rec(name: str, text: str, why: str) -> dict:
        return {
            "id": name,
            "node_id": name,
            "type": "symbol",
            "path": f"{name}.py",
            "start_line": 1,
            "end_line": 1,
            "text": text,
            "why": why,
        }

    seeds = [[rec("a", "def a(): pass", "seed")], [rec("b", "def b(): " + "x" * 900, "seed")]]
    hood = [
        [rec("a_callee", "def a_callee(): pass", "CALLS")],
        [rec("b_callee", "def b_callee(): pass", "CALLS")],
    ]
    roots = {"a_callee": "a", "b_callee": "b"}
    picked, fitted, cut = _fit_pack("", seeds, hood, [], False, 400, len, False, roots)
    assert [p["id"] for p, _t in picked] == ["a", "a_callee"] and fitted == 1 and cut


def test_a_seed_inside_a_packed_class_is_not_packed_again():
    from repo2graph.query import _fit_pack

    cls = {
        "id": "c",
        "node_id": "c",
        "type": "symbol",
        "path": "m.py",
        "start_line": 1,
        "end_line": 9,
        "text": "class C:\n    def m(self):\n        return 1",
        "why": "seed",
    }
    meth = {
        **cls,
        "id": "m",
        "node_id": "m",
        "start_line": 2,
        "end_line": 3,
        "text": "def m(self):\n    return 1",
    }
    picked, fitted, _cut = _fit_pack("", [[cls], [meth]], [], [], False, 10_000, len, False)
    assert [p["id"] for p, _t in picked] == ["c"] and fitted == 2


def test_a_function_local_to_another_function_is_not_a_global_callee(tmp_path):
    """click: 345 `echo(...)` calls bound to a test's nested `echo` at 1.0."""
    src = _write(
        tmp_path / "src",
        {
            "app.py": 'def cli():\n    log("x")\n',
            "tests/test_a.py": "def test_x():\n    def log(m):\n        return m\n    log(1)\n",
        },
    )
    g = build(src, jobs=1)
    calls = {(e["src"], e["dst"]) for e in g.edges if e["type"] == "CALLS"}
    assert ("sym:app.py::cli", "sym:tests/test_a.py::test_x.log") not in calls
    assert ("sym:tests/test_a.py::test_x", "sym:tests/test_a.py::test_x.log") in calls


def test_a_binary_document_without_a_nul_byte_is_not_indexed(tmp_path):
    """ky's `media/logo.ai` opens as PostScript text and was served as 81 chunks."""
    src = _write(
        tmp_path / "src", {"m.py": "x = 1\n", "logo.ai": "%!PS-Adobe-3.0\n" + "\xe9" * 200}
    )
    g = build(src, jobs=1)
    assert not any(n.get("path") == "logo.ai" for n in g.nodes.values())


def test_max_files_keeps_source_before_dotfiles_and_docs(tmp_path):
    src = _write(
        tmp_path / "src", {".a.md": "x\n", "README.md": "x\n", "z.py": "def f():\n    pass\n"}
    )
    g = build(src, jobs=1, max_files=1, limit_policy="truncate")
    assert {n.get("path") for n in g.nodes.values() if n.get("type") == "file"} == {"z.py"}


def test_a_class_coming_after_its_method_is_not_packed_again():
    """httpx: `GZipDecoder.decode` 95-99 then `GZipDecoder` 85-105 printed 5 lines twice."""
    from repo2graph.query import _fit_pack

    meth = {
        "id": "m",
        "node_id": "m",
        "type": "symbol",
        "path": "m.py",
        "start_line": 2,
        "end_line": 3,
        "text": "def m(self):\n    return 1",
        "why": "seed",
    }
    cls = {
        **meth,
        "id": "c",
        "node_id": "c",
        "start_line": 1,
        "end_line": 9,
        "text": "class C:\n    def m(self):\n        return 1",
        "why": "DEFINES in of m",
    }
    picked, fitted, _cut = _fit_pack("", [[meth]], [[cls]], [], False, 10_000, len, False)
    assert [p["id"] for p, _t in picked] == ["m"] and fitted == 1


def test_max_files_keeps_library_code_before_examples_and_tests(tmp_path):
    src = _write(
        tmp_path / "src",
        {
            "docs/conf.py": "x = 1\n",
            "examples/demo.py": "x = 1\n",
            "tests/test_a.py": "x = 1\n",
            "src/lib/core.py": "def f():\n    pass\n",
        },
    )
    g = build(src, jobs=1, max_files=1, limit_policy="truncate")
    assert {n.get("path") for n in g.nodes.values() if n.get("type") == "file"} == {
        "src/lib/core.py"
    }
