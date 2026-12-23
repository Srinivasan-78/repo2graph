"""Regression tests: one per fixed defect."""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import MINI_QUERY, REPO_ROOT

from repo2graph import answer, fetch, graphdiff, integrity, scip
from repo2graph import export as neo4j
from repo2graph.bindings import extract_pytest_facts
from repo2graph.cli import main
from repo2graph.config import CONFIG_FILE, ConfigError
from repo2graph.config import load as load_config
from repo2graph.discovery import discover, explain_path
from repo2graph.explain import explain_retrieval
from repo2graph.export import endpoint
from repo2graph.graph import Graph, build
from repo2graph.graphdiff import build_changelog_markdown
from repo2graph.integrity import is_foreign_index, verify_artifacts
from repo2graph.lock import BuildLock, LockTimeoutError
from repo2graph.parse import BuildConfig
from repo2graph.query import Index
from repo2graph.security import redact_content, sanitize_url, scan_content_secrets
from repo2graph.store import open_graph_store
from scripts import agent_eval, bench_real_repos, perf_bench
from scripts import generate_language_scorecard as scorecard
from tests.conftest import action_step_by_name, run_body

# ---------- cli ----------


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text(
        '"""A tiny module."""\n\nLIMIT = 10\n\n\ndef f():\n    return g()\n\n\ndef g():\n    return LIMIT\n',
        encoding="utf8",
    )
    return root


@pytest.fixture
def built(tmp_path, capsys):
    repo = _repo(tmp_path / "repo")
    out = tmp_path / "idx"
    assert main(["build", str(repo), "-o", str(out), "--formats", "jsonl,overview"]) == 0
    capsys.readouterr()
    return repo, out


def test_dump_all_removes_its_staging_dir_when_preserving_files_fails(tmp_path, monkeypatch):
    """A failure copying embed's vectors into staging used to leak the staging directory."""
    from repo2graph import export
    from repo2graph.graph import build

    repo = _repo(tmp_path / "repo")
    out = tmp_path / "idx"
    g = build(repo, jobs=1)
    export.dump_all(g, None, out, {"jsonl"})
    (out / "agent" / "vectors.npy").write_bytes(b"not really a vector file")

    def refuse(*_a, **_k):
        raise PermissionError("locked by another process")

    monkeypatch.setattr(export.shutil, "copy2", refuse)
    with pytest.raises(PermissionError):
        export.dump_all(build(repo, jobs=1), None, out, {"jsonl"})
    leftovers = [p.name for p in tmp_path.iterdir() if ".staging." in p.name]
    assert leftovers == []
    assert (out / "agent" / "nodes.jsonl").exists(), "the previous build must survive"


def test_rag_github_target_refuses_a_foreign_out_dir_before_cloning(tmp_path, monkeypatch):
    """`rag owner/repo -o <dir>` ended in dump_all's swap with no outdir check."""
    from repo2graph import fetch

    monkeypatch.chdir(tmp_path)
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("keep me", encoding="utf8")
    cloned = []
    monkeypatch.setattr(fetch, "index_github", lambda *a, **k: cloned.append(a))

    with pytest.raises(SystemExit) as exc:
        main(["rag", "octo/widgets", "what is this", "-o", str(mine)])
    assert "would have been replaced" in str(exc.value)
    assert cloned == []
    assert (mine / "notes.txt").read_text(encoding="utf8") == "keep me"


def test_rag_source_target_validates_out_before_building(tmp_path, monkeypatch):
    """An unusable `-o` is refused before the (possibly long) auto-build, not after it."""
    from repo2graph import cli

    repo = _repo(tmp_path / "repo")

    def no_build(*_a, **_k):
        raise AssertionError("built before validating -o")

    monkeypatch.setattr(cli, "build", no_build)
    with pytest.raises(SystemExit) as exc:
        main(["rag", str(repo), "anything", "-o", str(repo)])
    assert "repository root" in str(exc.value)


def test_demo_out_refuses_a_dot_r2g_that_is_not_an_index(tmp_path):
    """`demo --out DIR` swapped a fresh index over DIR/.r2g, deleting whatever it held."""
    from repo2graph.demo import run_demo

    root = tmp_path / "proj"
    (root / ".r2g").mkdir(parents=True)
    (root / ".r2g" / "precious.txt").write_text("mine", encoding="utf8")

    with pytest.raises(FileExistsError):
        run_demo(outdir=root, emit=lambda _line: None)
    assert (root / ".r2g" / "precious.txt").read_text(encoding="utf8") == "mine"
    assert not (root / "README.md").exists(), "nothing is written before the refusal"


def test_map_survives_a_malformed_index_json(built, capsys):
    """`index.json` holding a JSON array crashed `map` with AttributeError."""
    from repo2graph.viz import LoadedGraph

    _repo_dir, out = built
    (out / "agent" / "index.json").write_text("[1, 2]", encoding="utf8")
    (out / "human" / "overview.md").write_bytes(b"\xff\xfe not utf-8")
    assert isinstance(LoadedGraph(out).name, str)
    assert main(["map", "-o", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["nodes"] > 0


def test_bug_report_edge_quality_skips_non_object_lines(tmp_path):
    """A JSON line that is not an object crashed `bug-report` with AttributeError."""
    from repo2graph.doctor import _edge_quality

    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "edges.jsonl").write_text(
        '[1, 2]\n"text"\n{"type": "CALLS", "confidence": 1.0}\n{"type": ["odd"]}\n',
        encoding="utf8",
    )
    quality = _edge_quality(tmp_path)
    assert quality["available"] is True
    assert quality["total"] == 2
    assert quality["by_type"]["CALLS"] == 1


@pytest.mark.parametrize(
    "message",
    [
        "[Errno 2] No such file or directory: '/home/u/acme/q3 layoffs plan.py'",
        r"[WinError 3] The system cannot find the path specified: 'C:\Users\me\q3 layoffs plan.py'",
        'could not open "/srv/team/q3 layoffs plan.md"',
    ],
)
def test_scrub_redacts_quoted_paths_containing_spaces(message):
    """Only the path's first token used to be redacted; the rest of the filename leaked."""
    from repo2graph.doctor import _scrub

    scrubbed = _scrub(message)
    assert "layoffs" not in scrubbed and "plan" not in scrubbed
    assert "<path redacted>" in scrubbed


def test_freshness_tolerates_non_object_manifest_and_state(built):
    """A manifest or state file holding a JSON array crashed freshness with AttributeError."""
    from repo2graph.status import compute_freshness

    repo, out = built
    agent = out / "agent"
    (agent / "manifest.json").write_text("[]", encoding="utf8")
    (agent / "index.state.json").write_text("[]", encoding="utf8")
    fresh = compute_freshness(repo, out, agent)
    assert fresh.status == "stale"
    assert any("index.state.json is unreadable" in n for n in fresh.notes)


def test_index_status_reports_a_non_object_manifest_cleanly(built):
    _repo_dir, out = built
    (out / "agent" / "manifest.json").write_text('"just a string"', encoding="utf8")
    with pytest.raises(SystemExit) as exc:
        main(["index-status", "-o", str(out)])
    assert "could not read the index" in str(exc.value)


def test_verify_rag_reports_a_missing_graph_file_cleanly(built):
    """`embed --verify-rag` checked only chunks.jsonl, then tracebacked on the others."""
    _repo_dir, out = built
    (out / "agent" / "nodes.jsonl").unlink()
    with pytest.raises(SystemExit) as exc:
        main(["embed", "-o", str(out), "--verify-rag"])
    assert "corrupt index" in str(exc.value)


def test_query_does_not_mistake_a_stray_nested_jsonl_for_a_partial_index(tmp_path):
    """`_require_index` rglob'd all of `-o`: a typo like `-o ~` walked the whole tree,
    and any nested .jsonl made a non-index read as "rebuild with --formats jsonl"."""
    out = tmp_path / "notanindex"
    (out / "data" / "deep").mkdir(parents=True)
    (out / "data" / "deep" / "rows.jsonl").write_text("{}\n", encoding="utf8")
    with pytest.raises(SystemExit) as exc:
        main(["query", "anything", "-o", str(out)])
    assert f"no index at {out}" in str(exc.value)


def test_query_still_names_the_file_a_partial_index_lacks(tmp_path):
    out = tmp_path / "idx"
    (out / "agent").mkdir(parents=True)
    (out / "agent" / "chunks.jsonl").write_text("", encoding="utf8")
    (out / "agent" / "manifest.json").write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit) as exc:
        main(["query", "anything", "-o", str(out)])
    assert "has no nodes.jsonl" in str(exc.value)


# ---------- core ----------


def test_extract_pytest_facts_survives_deeply_nested_source():
    """A deeply nested expression must not raise RecursionError (it crashed --framework-edges)."""
    src = ("x = " + "[" * 3000 + "]" * 3000 + "\ndef test_a(fx):\n    pass\n").encode()
    facts = extract_pytest_facts(src)
    assert [t["name"] for t in facts["tests"]] == ["test_a"]


def test_framework_build_survives_a_deeply_nested_file(tmp_path):
    (tmp_path / "test_deep.py").write_text(
        "x = " + "[" * 3000 + "]" * 3000 + "\ndef test_a():\n    pass\n", encoding="utf8"
    )
    g = build(tmp_path, jobs=1, config=BuildConfig(framework_edges=True))
    assert any(n.get("name") == "test_a" for n in g.nodes.values())


def test_explain_path_honours_include_rescue_of_skip_dirs(tmp_path):
    """`discover` indexes a skip-dir file an include glob names; explain-path must agree."""
    (tmp_path / "vendor" / "lib").mkdir(parents=True)
    (tmp_path / "vendor" / "lib" / "a.py").write_text("def f():\n    pass\n", encoding="utf8")
    include = ["vendor/**"]
    found = [rel for rel, _ in discover(tmp_path, include_globs=include)]
    assert found == ["vendor/lib/a.py"]
    res = explain_path(tmp_path, "vendor/lib/a.py", include_globs=include)
    assert res["included"] is True, res
    # Without the include glob the skip dir still excludes it.
    assert explain_path(tmp_path, "vendor/lib/a.py")["rule"] == "skip_dir"


_FIXTURE_REPO = {
    "conftest.py": (
        "import pytest\n\n"
        + "".join(f"@pytest.fixture\ndef fx{i}():\n    return {i}\n\n" for i in range(12))
    ),
    "test_mod.py": (
        "import pytest\n\n"
        "@pytest.mark.usefixtures("
        + ", ".join(f'"fx{i}"' for i in range(12))
        + ")\ndef test_uses():\n    pass\n"
    ),
}

_EDGE_ORDER_SCRIPT = """
import json, sys
from pathlib import Path
from repo2graph.graph import build
from repo2graph.parse import BuildConfig
g = build(Path(sys.argv[1]), jobs=1, config=BuildConfig(framework_edges=True))
print(json.dumps([[e["src"], e["dst"]] for e in g.edges if e["type"] == "USES_FIXTURE"]))
"""


def test_uses_fixture_edge_order_is_independent_of_hash_seed(tmp_path):
    """`usefixtures` edges were emitted in set() order, which varies with PYTHONHASHSEED."""
    for name, text in _FIXTURE_REPO.items():
        (tmp_path / name).write_text(text, encoding="utf8")
    outputs = set()
    for seed in ("1", "2", "3", "4"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(REPO_ROOT), env.get("PYTHONPATH", "")) if p
        )
        out = subprocess.run(
            [sys.executable, "-c", _EDGE_ORDER_SCRIPT, str(tmp_path)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            check=True,
            timeout=120,
        ).stdout.decode("utf8")
        edges = json.loads(out.strip().splitlines()[-1])
        assert len(edges) == 12
        outputs.add(json.dumps(edges))
    assert len(outputs) == 1
    (edges,) = (json.loads(o) for o in outputs)
    # First-occurrence order of the decorator's arguments.
    assert [dst.rsplit("::", 1)[1] for _src, dst in edges] == [f"fx{i}" for i in range(12)]


# ---------- hygiene ----------

sys.path.insert(0, str(REPO_ROOT))


def test_llm_agent_eval_builds_the_checkout_root_once(tmp_path, monkeypatch):
    """`checkout()` already joins the repo's `root`; joining it again indexed
    `<clone>/src/src`, which does not exist. A failed build must also stop the
    run instead of querying a missing index."""
    import repo2graph.cli
    import scripts.llm_agent_eval as lae

    clone_root = tmp_path / "cache" / "flask" / "src"
    monkeypatch.setattr(lae, "checkout", lambda repo, cache: clone_root)
    built: list[str] = []

    def fake_cli_main(argv):
        built.append(argv[1])
        return 3

    monkeypatch.setattr(repo2graph.cli, "main", fake_cli_main)
    repos = tmp_path / "repos.json"
    repos.write_text(json.dumps({"repos": [{"name": "flask", "root": "src"}]}), encoding="utf8")
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps({"tasks": [{"id": "t1", "repo": "flask"}]}), encoding="utf8")

    with pytest.raises(SystemExit, match="exit code 3"):
        lae.main(
            [
                "--dry-run",
                "--tasks",
                str(tasks),
                "--repos",
                str(repos),
                "--cache",
                str(tmp_path / "cache"),
            ]
        )
    assert built == [str(clone_root)]


def _fake_server(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "server.py"
    script.write_text(textwrap.dedent(body), encoding="utf8")
    return [sys.executable, str(script)]


def test_mcp_roundtrip_times_out_instead_of_hanging(tmp_path, monkeypatch):
    import scripts.mcp_roundtrip as rt

    monkeypatch.setattr(rt, "TIMEOUT", 1)
    exe, script = _fake_server(tmp_path, "import time\ntime.sleep(30)\n")
    session = rt.Session([exe, script])
    try:
        with pytest.raises(SystemExit, match="no reply"):
            session.send("initialize")
    finally:
        session.close()


def test_mcp_roundtrip_skips_a_notification_sent_before_the_reply(tmp_path):
    import scripts.mcp_roundtrip as rt

    exe, script = _fake_server(
        tmp_path,
        """
        import json, sys
        req = json.loads(sys.stdin.readline())
        for frame in ({"jsonrpc": "2.0", "method": "notifications/message", "params": {}},
                      {"jsonrpc": "2.0", "id": req["id"], "result": {"ok": True}}):
            sys.stdout.write(json.dumps(frame) + "\\n")
        sys.stdout.flush()
        """,
    )
    session = rt.Session([exe, script])
    try:
        assert session.send("ping") == {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    finally:
        session.close()


@pytest.mark.parametrize("argv", [["--only", "tiny"], ["--scale", "0.5"]])
def test_perf_bench_refuses_a_partial_baseline(argv, monkeypatch):
    """A partial `--update-baseline` used to overwrite the whole baseline, and
    `--check` then silently skipped every fixture the new file lacked."""
    import scripts.perf_bench as pb

    monkeypatch.setattr(pb, "measure", lambda *a: pytest.fail("measured before refusing"))
    with pytest.raises(SystemExit) as exc:
        pb.main([*argv, "--update-baseline"])
    assert exc.value.code == 2


def test_npm_launcher_quoting_keeps_a_trailing_backslash_inside_its_argument():
    """`"C:\\My Repo\\"` reads as an escaped quote to the C runtime, merging the
    argument with the next one; trailing backslashes must be doubled."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    probe = (
        'const src = require("fs").readFileSync(process.argv[1], "utf8");'
        "const fn = src.match(/function quoteForCmd[\\s\\S]*?\\n}\\n/)[0];"
        "eval(fn);"
        'process.stdout.write(JSON.stringify([quoteForCmd("C:\\\\My Repo\\\\"),'
        ' quoteForCmd("a b"), quoteForCmd("")]));'
    )
    out = subprocess.run(
        [node, "-e", probe, str(REPO_ROOT / "npm" / "bin" / "repo2graph-mcp.js")],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    assert json.loads(out) == ['"C:\\My Repo\\\\"', '"a b"', '""']


# ---------- infra ----------

# --- security.sanitize_url ----------------------------------------------------


@pytest.mark.parametrize(
    ("url", "want"),
    [
        (
            "https://user:p@ss@example.com/repo.git",
            "https://user:[redacted:password]@example.com/repo.git",
        ),
        ("https://user:a@b@c@example.com/x", "https://user:[redacted:password]@example.com/x"),
        ("https://tok@en@example.com/o/r.git", "https://[redacted:userinfo]@example.com/o/r.git"),
        (
            "postgres://app:hun@ter2@db.internal/prod",
            "postgres://app:[redacted:password]@db.internal/prod",
        ),
    ],
)
def test_sanitize_url_redacts_a_credential_containing_at_signs(url: str, want: str) -> None:
    """The userinfo ends at the last `@` of the authority, not the first."""
    assert sanitize_url(url) == want


@pytest.mark.parametrize(
    ("url", "want"),
    [
        ("https://user:pw@host/path", "https://user:[redacted:password]@host/path"),
        ("https://ghp_x@github.com/o/r.git", "https://[redacted:userinfo]@github.com/o/r.git"),
        ("ssh://git@github.com/o/r.git", "ssh://git@github.com/o/r.git"),
        (
            "https://user:pw@host/p?email=a@b.c",
            "https://user:[redacted:password]@host/p?email=a@b.c",
        ),
        ("https://u:pa#ss@host/x", "https://u:[redacted:password]@host/x"),
    ],
)
def test_sanitize_url_ordinary_shapes_are_unchanged(url: str, want: str) -> None:
    assert sanitize_url(url) == want


# --- integrity ----------------------------------------------------------------


def _index_with_manifest(tmp_path: Path, manifest: str) -> Path:
    agent = tmp_path / "idx" / "agent"
    agent.mkdir(parents=True)
    (agent / "manifest.json").write_text(manifest, encoding="utf8")
    for name in ("nodes.jsonl", "edges.jsonl", "chunks.jsonl"):
        (agent / name).write_text("", encoding="utf8")
    return tmp_path / "idx"


@pytest.mark.parametrize("manifest", ["[]", '"text"', "3", "null"])
def test_verify_artifacts_reports_a_non_object_manifest_as_corrupt(
    tmp_path: Path, manifest: str
) -> None:
    report = verify_artifacts(_index_with_manifest(tmp_path, manifest))
    assert report.status == "corrupt"


def test_verify_artifacts_reports_non_object_checksums_as_corrupt(tmp_path: Path) -> None:
    out = _index_with_manifest(tmp_path, json.dumps({"checksums": ["nodes.jsonl"]}))
    assert verify_artifacts(out).status == "corrupt"


def test_verify_artifacts_survives_a_nul_in_a_checksum_key(tmp_path: Path) -> None:
    out = _index_with_manifest(tmp_path, json.dumps({"checksums": {"agent/a\u0000b": "x"}}))
    assert verify_artifacts(out).status in ("partial", "corrupt")


@pytest.mark.parametrize(
    "line",
    ['{"id": ["a"], "text": "x"}', '{"id": "a", "text": 5}', '{"id": {"k": 1}}'],
)
def test_verify_artifacts_survives_malformed_chunk_records(tmp_path: Path, line: str) -> None:
    out = _index_with_manifest(tmp_path, "{}")
    (out / "agent" / "chunks.jsonl").write_text(line + "\n", encoding="utf8")
    # Rejection, not merely survival: a verifier that skipped these would pass "valid".
    assert verify_artifacts(out).status == "corrupt"


@pytest.mark.parametrize(
    "meta",
    [
        "[]",
        json.dumps({"chunk_ids": [["a"]], "text_hashes": ["h"]}),
        json.dumps({"chunk_ids": "ab", "text_hashes": "cd"}),
    ],
)
def test_verify_artifacts_survives_a_malformed_vectors_meta(tmp_path: Path, meta: str) -> None:
    out = _index_with_manifest(tmp_path, "{}")
    (out / "agent" / "chunks.jsonl").write_text('{"id": "a", "text": "x"}\n', encoding="utf8")
    (out / "agent" / "vectors.npy").write_bytes(b"")
    (out / "agent" / "vectors.meta.json").write_text(meta, encoding="utf8")
    report = verify_artifacts(out)
    assert report.status == "corrupt"


@pytest.mark.parametrize("local", ["[]", '"x"', "1"])
def test_is_foreign_index_treats_a_non_object_local_json_as_foreign(
    tmp_path: Path, local: str
) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "manifest.json").write_text('{"build_id": "b"}', encoding="utf8")
    (tmp_path / "local.json").write_text(local, encoding="utf8")
    assert is_foreign_index(tmp_path) is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_machine_key_is_created_private_not_narrowed_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key must never exist on disk with the umask's default mode."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(integrity.os, "chmod", lambda *a, **k: None)
    old = os.umask(0o022)
    try:
        key = integrity.get_machine_key()
    finally:
        os.umask(old)
    path = tmp_path / integrity.MACHINE_KEY_FILE
    assert len(key) == 32
    assert path.read_bytes() == key
    assert path.stat().st_mode & 0o077 == 0


def test_machine_key_is_reused_and_replaced_when_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    path = tmp_path / integrity.MACHINE_KEY_FILE
    path.write_bytes(b"short")
    key = integrity.get_machine_key()
    assert len(key) == 32 and path.read_bytes() == key
    assert integrity.get_machine_key() == key
    assert [p.name for p in tmp_path.iterdir()] == [integrity.MACHINE_KEY_FILE]


@pytest.mark.parametrize("hard_links", [True, False])
def test_the_first_process_to_make_the_machine_key_wins(tmp_path, monkeypatch, hard_links):
    """Two servers starting on a new machine each made a key. The second replaced
    the first, whose index was then refused as foreign."""
    from repo2graph import integrity

    monkeypatch.setattr(integrity.Path, "home", lambda: tmp_path)
    real, first = integrity.secrets.token_bytes, b"f" * 32

    def while_another_process_finishes(size):
        (tmp_path / integrity.MACHINE_KEY_FILE).write_bytes(first)
        return real(size)

    monkeypatch.setattr(integrity.secrets, "token_bytes", while_another_process_finishes)
    if not hard_links:

        def refuse(*_args):
            raise OSError("no hard links here")

        monkeypatch.setattr(integrity.os, "link", refuse)

    assert integrity.get_machine_key() == first
    assert [p.name for p in tmp_path.iterdir()] == [integrity.MACHINE_KEY_FILE]


def test_a_stored_machine_key_survives_a_failed_cleanup(tmp_path, monkeypatch):
    """Antivirus can hold the temporary file open on Windows."""
    from repo2graph import integrity

    monkeypatch.setattr(integrity.Path, "home", lambda: tmp_path)

    def refuse(*_args, **_kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(integrity.Path, "unlink", refuse)

    assert integrity.get_machine_key() == (tmp_path / integrity.MACHINE_KEY_FILE).read_bytes()


# --- store --------------------------------------------------------------------


def test_open_graph_store_tolerates_a_non_object_manifest(
    mini_index: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REPO2GRAPH_CACHE_DIR", raising=False)
    (mini_index / "agent" / "manifest.json").write_text("[]", encoding="utf8")
    store = open_graph_store(mini_index, "sqlite")
    assert store is not None
    try:
        assert store.node_count() > 0
    finally:
        store.close()


# --- lock ---------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
def test_build_lock_never_writes_through_a_planted_symlink(tmp_path: Path) -> None:
    """A lock path pre-planted as a symlink must not truncate its target."""
    victim = tmp_path / "victim.txt"
    victim.write_text("precious\n", encoding="utf8")
    out = tmp_path / "out"
    lock = BuildLock(out, timeout=0.3)
    lock.lock_file.symlink_to(victim)
    with pytest.raises(LockTimeoutError):
        lock.acquire()
    assert victim.read_text(encoding="utf8") == "precious\n"


def test_build_lock_still_acquires_and_cleans_up(tmp_path: Path) -> None:
    out = tmp_path / "out"
    with BuildLock(out, timeout=1) as lock:
        assert lock.lock_file.exists()
        with pytest.raises(LockTimeoutError):
            BuildLock(out, timeout=0.2).acquire()
    assert not lock.lock_file.exists()


# --- scip ---------------------------------------------------------------------


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _len_field(number: int, payload: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _peak_bytes(expr: str, data: bytes) -> int:
    """Peak bytes `expr` (over `data`) allocates, measured in a fresh interpreter.

    In-process, an earlier tracemalloc session would count its own allocations
    into the peak and be stopped by this one; a child process has neither.
    """
    code = (
        "import sys, tracemalloc\n"
        "from repo2graph import scip\n"
        "data = sys.stdin.buffer.read()\n"
        "tracemalloc.start()\n"
        "try:\n"
        f"    {expr}\n"
        "except scip.ScipError as exc:\n"
        "    print('error', exc, file=sys.stderr)\n"
        "print(tracemalloc.get_traced_memory()[1])\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        input=data,
        capture_output=True,
        check=True,
        timeout=120,
        cwd=REPO_ROOT,
    )
    peak = int(proc.stdout.decode().strip())
    _peak_bytes.stderr = proc.stderr.decode()  # type: ignore[attr-defined]
    return peak


def test_scip_oversized_packed_range_is_refused_without_buffering_it() -> None:
    packed = b"\x01" * 2_000_000
    occurrence = _len_field(1, packed) + _len_field(2, b"sym")
    doc = _len_field(1, b"a.py") + _len_field(2, occurrence)
    data = _len_field(2, doc)
    assert _peak_bytes("scip.decode_index(data)", data) < 4_000_000
    assert "more than four" in _peak_bytes.stderr  # type: ignore[attr-defined]


def test_scip_unwanted_document_occurrences_are_not_buffered() -> None:
    doc = _len_field(1, b"other.py") + _len_field(2, b"") * 500_000
    data = _len_field(2, doc)
    assert _peak_bytes("scip.decode_index(data, wanted={'a.py'})", data) < 4_000_000
    assert not _peak_bytes.stderr  # type: ignore[attr-defined]


def test_scip_wanted_document_still_decodes() -> None:
    occurrence = _len_field(1, b"\x02\x03\x07") + _len_field(2, b"local 1") + b"\x18\x01"
    info = _len_field(1, b"local 1") + _len_field(6, b"x")
    doc = _len_field(2, occurrence) + _len_field(1, b"./a.py") + _len_field(3, info)
    index = scip.decode_index(_len_field(2, doc), wanted={"a.py"})
    assert index.paths == ["a.py"]
    d = index.documents["a.py"]
    assert d.occurrences == [(3, 3, "local 1", 1)]
    assert d.display_names == {"local 1": "x"}
    assert index.occurrence_count == 1


# --- graphdiff ----------------------------------------------------------------


def test_git_diff_spans_refuses_an_option_shaped_base(monkeypatch: pytest.MonkeyPatch) -> None:
    def tripwire(*a, **k):  # type: ignore[no-untyped-def]
        raise AssertionError("git must not be spawned")

    monkeypatch.setattr(graphdiff.subprocess, "run", tripwire)
    with pytest.raises(ValueError, match="--output"):
        graphdiff.get_git_diff_spans("--output=/tmp/pwned")


def test_git_diff_spans_runs_a_hardened_git(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class Done:
        returncode = 0
        stdout = b"diff --git a/x.py b/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n"
        stderr = b""

    def record(argv, **kw):  # type: ignore[no-untyped-def]
        if "diff" not in argv:  # the `rev-parse --show-prefix` that follows: the root
            return subprocess.CompletedProcess(argv, 0, b"\n", b"")
        seen["argv"], seen["kw"] = argv, kw
        return Done()

    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setattr(graphdiff.subprocess, "run", record)
    assert graphdiff.get_git_diff_spans("HEAD~1", "repo") == {"x.py": [(1, 2)]}
    argv = seen["argv"]
    assert isinstance(argv, list)
    assert argv[: 1 + len(integrity.GIT_HARDENING_ARGS)] == ["git", *integrity.GIT_HARDENING_ARGS]
    assert argv[-2:] == ["HEAD~1", "--"]
    env = seen["kw"]["env"]  # type: ignore[index]
    assert "GIT_DIR" not in env


def test_diff_graphs_skips_edges_missing_endpoints() -> None:
    nodes = [{"id": "a"}, {"id": "b"}]
    d = graphdiff.diff_graphs(nodes, [{"type": "CALLS", "src": "a"}], nodes, [{"type": "CALLS"}])
    assert d["callers_changed"] == []


# --- neo4j --------------------------------------------------------------------


class _Reply:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Reply:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        return self.body


@pytest.mark.parametrize(
    "errors", [{"code": "Neo.X", "message": "m"}, "boom", [["nested"]]], ids=str
)
def test_neo4j_push_reports_any_errors_shape_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, errors: object
) -> None:
    import repo2graph.answer as answer

    class Opener:
        def open(self, req, timeout):  # type: ignore[no-untyped-def]
            return _Reply(json.dumps({"errors": errors}).encode())

    monkeypatch.setattr(answer, "_OPENER", Opener())
    cypher = tmp_path / "graph.cypher"
    cypher.write_text("CREATE CONSTRAINT x;\nMERGE (n);\n", encoding="utf8")
    with pytest.raises(neo4j.PushError, match="stopped after 0 of 2"):
        neo4j.push(cypher, "http://localhost:7474", env={})


# ---------- query ----------


def _secretful_index(tmp_path):
    """An index whose stored chunks are unredacted, so serving them grows them."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for i in range(8):
        (repo / f"settings{i}.py").write_text(
            f'TOKEN_{i} = "s3cr3tValue{i}9"\n'
            f'API_KEY_{i} = "Zm9vYmFy{i}23456"\n\n'
            f"def load_settings_{i}():\n"
            f'    """Return the configured token and api key."""\n'
            f"    return TOKEN_{i}, API_KEY_{i}\n",
            encoding="utf8",
            newline="\n",
        )
    out = tmp_path / "idx"
    main(
        [
            "build",
            str(repo),
            "-o",
            str(out),
            "--formats",
            "jsonl,overview",
            "--include-secrets",
            "--secret-policy",
            "warn-only",
        ]
    )
    return out


def test_explain_retrieval_seeds_match_retrieve_after_redaction_growth(tmp_path):
    """`explain` must pick the seeds `retrieve` picks, measured on served (redacted) text.

    It measured the stored text while `retrieve` measures the redacted one, so
    a budget between the two lengths made the trace name a seed the answer
    never contained.
    """
    out = _secretful_index(tmp_path)
    idx = Index(out)
    query = "configured token and api key"
    ranked = [idx.chunks[i] for _s, i in idx.score(query)]
    stored = [len(c["text"]) for c in ranked]
    served = [len(idx._served(c)["text"]) for c in ranked]
    # The first seed whose served text is longer than its stored text; a budget
    # that fits it stored but not served is where the two used to disagree.
    n = next(i for i, (a, b) in enumerate(zip(stored, served, strict=True)) if b > a)
    budget = sum(served[:n]) + stored[n]
    data = explain_retrieval(out, query, k=20, hops=0, budget_chars=budget)
    hits = idx.retrieve(query, k=20, hops=0, budget_chars=budget, exclude_secrets=True)
    seeds = [c["node_id"] for c in hits if c["why"] == "lexical"]
    assert len(seeds) == n
    assert data["primary_seeds"] == seeds


class _HugeErrorBody(io.BytesIO):
    """An error body far larger than anything worth echoing; records each read size."""

    def __init__(self) -> None:
        super().__init__(b'{"error": "' + b"x" * (64 << 20) + b'"}')
        self.sizes: list[int | None] = []

    def read(self, size=-1):  # type: ignore[override]
        self.sizes.append(size)
        return super().read(size)


def test_http_error_body_read_is_bounded():
    """A provider error body is read up to a ceiling, never whole.

    OLLAMA_HOST makes the endpoint operator-chosen, so an unbounded `read()` of
    a 4xx/5xx body was the one network read with no size limit.
    """
    body = _HugeErrorBody()
    exc = urllib.error.HTTPError("http://127.0.0.1:11434/api/chat", 500, "boom", {}, body)  # type: ignore[arg-type]
    spec = {"name": "ollama", "env": "OLLAMA_HOST", "value": "http://127.0.0.1:11434"}
    msg = answer._http_error(spec, exc)
    assert msg.startswith("ollama returned HTTP 500: ")
    assert body.sizes and all(s is not None and 0 < s <= 1 << 16 for s in body.sizes)
    assert len(msg) <= len("ollama returned HTTP 500: ") + answer.ERROR_SNIPPET


@pytest.mark.parametrize("precision_first", [False, True])
def test_max_neighbours_zero_admits_no_neighbour(mini_index, precision_first):
    """`max_neighbours=0` means none, in both expansion modes.

    The shared-walk mode checked the cap only after appending, so 0 admitted one
    neighbour while precision-first admitted none.
    """
    idx = Index(mini_index)
    unbounded = idx.pack_context(MINI_QUERY, k=1, budget_chars=0, precision_first=precision_first)
    assert unbounded["neighbors"], "the fixture must have neighbours for this to bind"
    pack = idx.pack_context(
        MINI_QUERY, k=1, budget_chars=0, max_neighbours=0, precision_first=precision_first
    )
    assert pack["neighbors"] == []
    assert pack["seeds"] == unbounded["seeds"]


# ---------- secure ----------

# --- machine key --------------------------------------------------------------


def _no_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = tmp_path / "file"
    missing.write_text("a file, so nothing can be created under it", encoding="utf8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: missing / "home"))


def test_machine_key_without_a_home_is_not_a_known_constant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_home(monkeypatch, tmp_path)
    key = integrity.get_machine_key()
    assert key != b"repo2graph-fallback-machine-key"
    assert len(key) == 32
    # Stable within the process: an MCP server must recognise its own build.
    assert integrity.get_machine_key() == key


def test_machine_key_differs_between_processes_without_a_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_home(monkeypatch, tmp_path)
    before = integrity.compute_machine_marker("build")
    monkeypatch.setattr(integrity, "_PROCESS_KEY", b"x" * 32)  # what another process holds
    assert integrity.compute_machine_marker("build") != before


def test_machine_key_survives_an_undeterminable_home(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_home(cls: type[Path]) -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", classmethod(no_home))
    assert len(integrity.get_machine_key()) == 32


# --- URL passwords ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("url = https://user:p@ss@example.com/x", "ss@"),
        ("DSN = postgres://user:p@ss@db.example.com/app", "ss@"),
        ("DSN = postgres://user:a@b@c@db/app", "c@"),
        ("REDIS = redis://:p@ss@cache:6379/0", "ss@"),
        ("M = mongodb+srv://u:p@@ss@h/x", "ss@"),
    ],
)
def test_a_password_holding_an_at_sign_is_redacted_whole(text: str, leak: str) -> None:
    redacted, n = redact_content(text)
    assert n >= 1
    assert leak not in redacted, redacted


def test_every_database_url_on_a_line_is_reported() -> None:
    text = "postgres://u:one@h1,postgres://u:two@h2"
    found = [text[s:e] for t, s, e in scan_content_secrets(text) if t == "DATABASE_PASSWORD"]
    assert found == ["one", "two"]


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/@scope/pkg@1.2.3",
        "see https://example.com:8080/a?user=b@c.d",
        "git@github.com:owner/repo.git",
        "postgres://localhost:5432/app",
        "ssh://git@host:22/x",
        "redis://:6379",
    ],
)
def test_ordinary_urls_are_not_credentials(text: str) -> None:
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ('a = "https://u:pw@host", b = "me@example.com"', "me@example.com"),
        ('["https://u:pw@host","me@example.com"]', "me@example.com"),
        ("https://u:pw@host?to=me@example.com", "me@example.com"),
        ("<https://u:pw@host><me@example.com>", "me@example.com"),
    ],
)
def test_url_redaction_stops_at_the_end_of_its_url(text: str, kept: str) -> None:
    redacted, _ = redact_content(text)
    assert "pw" not in redacted
    assert kept in redacted


@pytest.mark.parametrize(
    "text",
    [
        "https://u:p" + "@" * 200_000,
        "postgres://u:p" + "@a" * 100_000,
        "postgres://u:p" + "@" * 200_000 + '"',
        "redis://:" + ":@" * 100_000,
    ],
    ids=["at-signs", "at-a", "at-quote", "colon-at"],  # the text itself is too long for an id
)
def test_url_patterns_stay_linear(text: str) -> None:
    started = time.perf_counter()
    scan_content_secrets(text)
    # Quadratic takes minutes at this size; linear takes well under a second.
    assert time.perf_counter() - started < 20


def test_sanitize_url_keeps_the_host() -> None:
    assert sanitize_url("postgres://u:p@ss@db/x") == "postgres://u:[redacted:password]@db/x"


def test_a_refused_neo4j_uri_does_not_print_its_password() -> None:
    with pytest.raises(ValueError, match="http") as err:
        endpoint("bolt://neo4j:hunter2@db:7687", "neo4j")
    assert "hunter2" not in str(err.value)


# --- git diff parsing ---------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "path"),
    [
        ("diff --git a/a b.py b/a b.py\n--- a/a b.py\t\n+++ b/a b.py\t\n", "a b.py"),
        # Mode-only and binary changes have no ---/+++ lines.
        ("diff --git a/a b.sh b/a b.sh\nold mode 100644\nnew mode 100755\n", "a b.sh"),
        ('diff --git "a/q\\"x.py" "b/q\\"x.py"\n--- "a/q\\"x.py"\n+++ "b/q\\"x.py"\n', 'q"x.py'),
        (
            'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n'
            '--- "a/caf\\303\\251.py"\n+++ "b/caf\\303\\251.py"\n',
            "café.py",
        ),
        (
            "diff --git a/old name.py b/new name.py\nsimilarity index 100%\n"
            "rename from old name.py\nrename to new name.py\n",
            "new name.py",
        ),
        ("diff --git a/x b/y.py b/x b/y.py\n--- a/x b/y.py\t\n+++ b/x b/y.py\t\n", "x b/y.py"),
        (
            "diff --git a/gone x.py b/gone x.py\ndeleted file mode 100644\n"
            "--- a/gone x.py\t\n+++ /dev/null\n",
            "gone x.py",
        ),
    ],
)
def test_diff_ranges_read_any_file_name(header: str, path: str) -> None:
    assert graphdiff.parse_git_diff_ranges(header) == {path: []}
    assert graphdiff.parse_git_diff_ranges(header + "@@ -1 +3,2 @@\n+x\n+y\n") == {path: [(3, 4)]}


def test_diff_ranges_are_not_fooled_by_the_changed_lines() -> None:
    diff = (
        "diff --git a/real.py b/real.py\n--- a/real.py\n+++ b/real.py\n"
        "@@ -1 +1,3 @@\n"
        "--- a/fake.py\n"  # the removed line "-- a/fake.py"
        "+++ b/fake.py\n"  # the added line "++ b/fake.py"
        "+form\x0cdiff --git a/fake.py b/fake.py\n"
        "+sep @@ -9 +9 @@\n"
        "@@ -20 +22 @@\n+x\n"
    )
    assert graphdiff.parse_git_diff_ranges(diff) == {"real.py": [(1, 3), (22, 22)]}


def test_diff_spans_from_a_real_checkout(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.com",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            timeout=60,
        )

    git("init", "-q")
    body = "".join(f"def f{i}():\n    return {i}\n" for i in range(20))
    (tmp_path / "has space.py").write_text(body, encoding="utf8", newline="\n")
    (tmp_path / "old name.py").write_text(body + "# two\n", encoding="utf8", newline="\n")
    (tmp_path / "café.py").write_text(body + "# three\n", encoding="utf8", newline="\n")
    git("add", "-A")
    git("commit", "-qm", "one")
    # Settings a user may have globally, which change the diff's own format.
    git("config", "diff.noprefix", "true")
    git("config", "color.ui", "always")
    with open(tmp_path / "has space.py", "a", encoding="utf8", newline="\n") as fh:
        fh.write("x = 1\n")
    with open(tmp_path / "café.py", "a", encoding="utf8", newline="\n") as fh:
        fh.write("x = 1\n")
    git("mv", "old name.py", "new name.py")
    assert graphdiff.get_git_diff_spans("HEAD", tmp_path) == {
        "has space.py": [(41, 41)],
        "café.py": [(42, 42)],
        "new name.py": [],
    }


def test_git_diff_timeout_is_a_clean_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The timeout handler of `git diff` itself, not of the config probe before it."""
    reached: list[list[str]] = []

    def slow(argv: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        assert kw["timeout"]
        if "diff" in argv and "--no-ext-diff" in argv:
            reached.append(argv)
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, b"", b"")  # the config probe: no filters

    monkeypatch.setattr(graphdiff.subprocess, "run", slow)
    monkeypatch.setattr(integrity.subprocess, "run", slow)
    with pytest.raises(ValueError, match="failed to run git diff"):
        graphdiff.get_git_diff_spans("HEAD")
    assert reached, "the stub never reached git diff"


def test_pr_summary_names_cannot_break_out_of_their_code_span() -> None:
    md = graphdiff.render_pr_summary_markdown(
        {"affected_tests": ["tests/test_`x\n# injected.py"], "modified_symbols": ["a`b"]}
    )
    assert "\n# injected" not in md
    assert "- `a'b`" in md


# --- fetch --------------------------------------------------------------------


@pytest.fixture
def no_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    def tripwire(*a: object, **k: object) -> None:
        raise AssertionError("cloned before the output directory was checked")

    monkeypatch.setattr(fetch, "clone", tripwire)


def test_index_github_refuses_a_directory_of_other_files(tmp_path: Path, no_clone: None) -> None:
    (tmp_path / "thesis.txt").write_text("mine", encoding="utf8")
    with pytest.raises(ValueError, match="non-repo2graph files"):
        fetch.index_github("owner/repo", tmp_path)
    assert (tmp_path / "thesis.txt").read_text(encoding="utf8") == "mine"
    with pytest.raises(AssertionError, match="cloned"):
        fetch.index_github("owner/repo", tmp_path, force=True)


@pytest.mark.parametrize("out", ["keep/repo", "keep", "."])
def test_index_github_refuses_to_replace_the_kept_clone(
    tmp_path: Path, no_clone: None, out: str
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(ValueError, match=r"clone|repository root"):
        fetch.index_github("owner/repo", base / out, keep_clone=base / "keep", force=True)


# --- changelog ----------------------------------------------------------------


def test_changelog_hotspot_ids_are_escaped(tmp_path: Path) -> None:
    g = Graph(tmp_path, "repo")
    edges = [{"src": f"file:{i}.py", "dst": "sym:a.py::x`|y", "type": "IMPORTS"} for i in range(3)]
    g.edges = edges  # type: ignore[assignment]
    md = build_changelog_markdown(g, [], [], None, None, "2026-01-01")
    hotspots = md[md.index("### New hotspots") :]
    # A code span longer than any backtick run inside, so the id cannot close it.
    assert "- ``sym:a.py::x`|y``  (was 0, now 3)" in hotspots


# --- config -------------------------------------------------------------------


def test_an_unreadable_config_file_is_an_error_not_ignored(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILE).write_bytes(b'secret-dirs = ["\xff\xfe"]\n')
    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(tmp_path)


def test_a_config_file_with_a_byte_order_mark_is_read(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILE).write_bytes(b"\xef\xbb\xbfgit-history = 7\n")
    assert load_config(tmp_path).values == {"git_history": 7}


# ---------- tooling ----------

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SUMMARY = ROOT / ".github" / "scripts" / "summary.py"
NODE = shutil.which("node")

BASH = shutil.which("bash")
if sys.platform == "win32":
    _git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
    BASH = str(_git_bash) if _git_bash.is_file() else None


# --- workflows ----------------------------------------------------------------


def test_lockfile_workflow_runs_only_by_hand_and_never_with_a_fork_s_token() -> None:
    text = (WORKFLOWS / "lockfile.yml").read_text(encoding="utf8")
    wf = yaml.safe_load(text)
    # YAML 1.1 reads the bare key `on` as the boolean True.
    triggers = wf.get("on", wf.get(True))
    assert list(triggers) == ["workflow_dispatch"], "lockfile.yml is dispatch-only"
    steps = wf["jobs"]["check-lockfile"]["steps"]
    checkout = next(s for s in steps if "actions/checkout@" in s.get("uses", ""))
    # A fork's head branch does not exist in this repository.
    assert "head_ref" not in str(checkout["with"].get("ref", ""))
    # A fork's code still never runs with a write token.
    assert "pull_request_target" not in text
    assert checkout["with"]["persist-credentials"] == (
        "${{ github.event.inputs.auto_commit == 'true' }}"
    )


def test_every_workflow_pins_the_uv_it_installs() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf8").split("\n"):
            code = line.split("#")[0].split()
            if "install" in code and any(w.strip("\"'") == "uv" for w in code):
                raise AssertionError(f"{path.name}: unpinned uv: {line.strip()}")


# --- npm launcher -------------------------------------------------------------


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no catchable SIGTERM")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_launcher_forwards_a_signal_and_waits_for_the_server(
    tmp_path: Path, sig: signal.Signals
) -> None:
    import shlex

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    server = tmp_path / "server.py"
    server.write_text(
        "import signal, sys, time\n"
        "def stop(n, f):\n"
        f"    open({str(tmp_path / 'stopped')!r}, 'w').close()\n"
        "    sys.exit(5)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "signal.signal(signal.SIGINT, stop)\n"
        f"open({str(tmp_path / 'ready')!r}, 'w').close()\n"
        "time.sleep(60)\n",
        encoding="utf8",
    )
    # A shell shim: a shebang cannot carry an interpreter path with a space in it.
    shim = bin_dir / "uvx"
    shim.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(server))} "$@"\n',
        encoding="utf8",
    )
    shim.chmod(0o755)
    proc = subprocess.Popen(
        [NODE, str(ROOT / "npm/bin/repo2graph-mcp.js"), "."],
        env={**os.environ, "PATH": str(bin_dir)},
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "ready").exists():
            assert time.monotonic() < deadline, "the shim never started"
            time.sleep(0.05)
        proc.send_signal(sig)
        assert proc.wait(timeout=30) == 5
    finally:
        # The whole process group: on a failure the shim would otherwise sleep
        # on for a minute after the launcher is gone.
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the pid is the group id (start_new_session)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=10)
    assert (tmp_path / "stopped").exists()


# --- VS Code tables -----------------------------------------------------------


def test_vscode_tables_hold_every_node_and_edge_type() -> None:
    from repo2graph import viz
    from scripts.generate_vscode_tables import render

    text = render()
    labels = (ROOT / "editors/vscode/src/core/neighbourhood.ts").read_text(encoding="utf8")
    for name in viz.FRAMEWORK_EDGE_TYPES:
        assert f'  "{name}":' in text
        assert f'["{name}", "in",' in labels and f'["{name}", "out",' in labels
    for name in viz.FRAMEWORK_NODE_TYPES:
        assert f'  "{name}":' in text


# --- job summary --------------------------------------------------------------


def _summary(*argv: str, cwd: Path) -> str:
    proc = subprocess.run(
        [sys.executable, str(SUMMARY), *argv], cwd=cwd, capture_output=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.decode("utf8")


def test_summary_without_arguments_still_renders(tmp_path: Path) -> None:
    out = _summary(cwd=tmp_path)
    assert out.startswith("## repo2graph")
    assert "| Files indexed  | N/A    |" in out
    assert "Could not render" not in out


def test_summary_survives_bytes_that_are_not_utf8(tmp_path: Path) -> None:
    (tmp_path / "stats.json").write_bytes(b'{"files": 3, "note": "\xff", "symbol:function": "bad"}')
    (tmp_path / "nodes.jsonl").write_bytes(
        b'{"type": "file", "id": "file:\xff.py", "lang": ["x"]}\n'
        b'{"type": "file", "id": ["not a string"], "lang": "python"}\n'
    )
    (tmp_path / "edges.jsonl").write_bytes(
        b'{"src": "a", "dst": "file:\xff.py", "type": "IMPORTS"}\n{"dst": {"a": 1}}\n'
    )
    (tmp_path / "CHANGELOG.md").write_bytes(b"## Graph delta \xff\n\n### New nodes (+2)\n- a\n")
    out = _summary(
        "--stats=stats.json",
        "--nodes=nodes.jsonl",
        "--edges=edges.jsonl",
        "--changelog=CHANGELOG.md",
        cwd=tmp_path,
    )
    assert "Could not render" not in out
    assert "| Files indexed  | 3    |" in out
    assert "python" in out
    assert "- New nodes (+2)" in out


# --- language scorecard -------------------------------------------------------


def test_every_language_has_an_import_probe() -> None:
    from repo2graph.parse import LANG_CFG

    assert set(scorecard.IMPORT_PROBES) == set(LANG_CFG)


def test_import_probes_measure_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    assert scorecard.probe_imports("go") == (True, True)
    assert scorecard.probe_imports("lua") == (False, False)
    # Wrapping the function hides its source, but not what it does.
    real = scorecard.imports_mod.resolve_import
    monkeypatch.setattr(scorecard.imports_mod, "resolve_import", lambda *a, **k: real(*a, **k))
    assert scorecard.probe_imports("go") == (True, True)
    monkeypatch.setattr(scorecard.imports_mod, "resolve_import", lambda *a, **k: None)
    assert scorecard.probe_imports("go") == (True, False)


# --- perf_bench ---------------------------------------------------------------


def test_warm_and_median_metrics_are_gated() -> None:
    base = {"m": {"warm_build_seconds": 2.0, "query_p50_ms": 8.0, "mcp_p50_ms": 8.0}}
    ok = {"m": {"warm_build_seconds": 3.9, "query_p50_ms": 23.0, "mcp_p50_ms": 23.0}}
    bad = {"m": {"warm_build_seconds": 4.1, "query_p50_ms": 25.0, "mcp_p50_ms": 25.0}}
    assert perf_bench.regressions(ok, base) == []
    found = perf_bench.regressions(bad, base)
    assert [f.split()[1] for f in found] == ["warm_build_seconds", "query_p50_ms", "mcp_p50_ms"]
    assert perf_bench.regressions(bad, base, machine=2.0) == []


def test_an_older_baseline_without_the_new_metrics_still_gates_the_old_ones() -> None:
    base = {"m": {"build_seconds": 2.0}}
    got = {"m": {"build_seconds": 9.0, "warm_build_seconds": 9.0, "query_p50_ms": 900.0}}
    (line,) = perf_bench.regressions(got, base)
    assert "build_seconds" in line


def test_the_first_build_can_be_left_out_of_the_gate() -> None:
    base = {"m": {"build_seconds": 2.0, "warm_build_seconds": 2.0}}
    got = {"m": {"build_seconds": 9.0, "warm_build_seconds": 9.0}}
    (line,) = perf_bench.regressions(got, base, cold=False)
    assert "warm_build_seconds" in line


# --- agent_eval ---------------------------------------------------------------


class _FakeIndex:
    """Answers the first task from its pack and finds nothing for the second."""

    def pack_context(self, query: str, **_kw: Any) -> dict[str, Any]:
        text = "def a():\n    return 1" if query == "easy" else ""
        chunks = [{"path": "a.py", "start_line": 1, "end_line": 2, "text": text}] if text else []
        return {"tokens_used": 100 if query == "easy" else 900, "chunks": chunks}


def test_agent_eval_reports_the_cost_of_the_tasks_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text("def a():\n    return 1\n", encoding="utf8")
    monkeypatch.setattr(agent_eval, "ranked_hits", lambda *a: [])
    evidence = [{"path": "a.py", "symbol": "a", "lines": [1, 2]}]
    tasks = [{"id": q, "repo": "r", "query": q, "evidence": evidence} for q in ("easy", "hard")]
    res = agent_eval._simulate_agent_loop(
        tasks,
        {"r": {"language": "python"}},
        {"r": _FakeIndex()},  # type: ignore[dict-item]
        {"r": tmp_path},
        ["rg"],
    )["repo2graph"]
    assert res["solved"] == 1
    assert res["mean_tokens_to_answer"] == 100  # the solved task alone, as published
    assert res["all_tasks"]["mean_tokens"] == 500
    assert res["all_tasks"]["tokens_per_solved_task"] == 1000
    assert res["all_tasks"]["precision_per_read"] < res["precision_per_read"]


def test_benchmarks_rebuild_an_index_that_is_already_there(tmp_path: Path) -> None:
    src, out = tmp_path / "src", tmp_path / "r.r2g"
    src.mkdir()
    (src / "a.py").write_text("def first():\n    return 1\n", encoding="utf8")
    bench_real_repos.build_index(src, out)
    (src / "a.py").write_text("def second():\n    return 2\n", encoding="utf8")
    index = bench_real_repos.build_index(src, out)
    assert "sym:a.py::second" in index.nodes and "sym:a.py::first" not in index.nodes
    assert agent_eval.build_index is bench_real_repos.build_index


# --- the Action's pull request summary ----------------------------------------


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return proc.stdout.decode("utf8").strip()


def _pr_step(repo: Path, tmp_path: Path, **env: str) -> tuple[str, str]:
    """(job summary, log) of the Action's own step, run in `repo`."""
    body = run_body(
        action_step_by_name(
            (ROOT / "action.yml").read_text(encoding="utf8"), "Summarise the pull request"
        )
    )
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf8")
    python = Path(sys.executable).as_posix()
    script = f'repo2graph() {{ "{python}" -m repo2graph.cli "$@"; }}\n' + body
    proc = subprocess.run(
        [BASH, "-c", script],
        cwd=repo,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "GITHUB_STEP_SUMMARY": summary.as_posix(),
            "GITHUB_SHA": "",
            "R2G_PR_SUMMARY": "true",
            "R2G_REPO": "",
            "R2G_PATH": ".",
            "R2G_OUT": ".r2g",
            "R2G_BASE_SHA": "",
            **env,
        },
        capture_output=True,
        timeout=120,
    )
    log = (proc.stdout + proc.stderr).decode("utf8", "replace")
    assert proc.returncode == 0, log
    return summary.read_text(encoding="utf8"), log


@pytest.fixture(scope="module")
def pr_repo(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """A checkout whose last commit changes `helper`, its index, and the base commit."""
    from repo2graph.cli import main

    repo = tmp_path_factory.mktemp("pr") / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "app.py").write_text("def helper():\n    return 1\n", encoding="utf8")
    (repo / "tests" / "test_app.py").write_text(
        "from app import helper\n\n\ndef test_it():\n    assert helper()\n", encoding="utf8"
    )
    (repo / ".gitignore").write_text(".r2g/\n", encoding="utf8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("def helper():\n    return 2\n", encoding="utf8")
    _git(repo, "commit", "-qam", "change")
    assert main(["build", str(repo), "-o", str(repo / ".r2g"), "--formats", "jsonl"]) == 0
    return repo, base


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_summarises_the_pull_request(pr_repo: tuple[Path, str], tmp_path: Path) -> None:
    repo, base = pr_repo
    for env in ({"R2G_BASE_SHA": base}, {"GITHUB_SHA": _git(repo, "rev-parse", "HEAD")}):
        text, log = _pr_step(repo, tmp_path, **env)
        assert "`app.py::helper`" in text, log
        assert "`tests/test_app.py`" in text, log


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"R2G_BASE_SHA": "0" * 40}, "fetch-depth"),
        ({"R2G_PR_SUMMARY": "False"}, ""),
        ({"R2G_REPO": "owner/repo"}, ""),
        ({"R2G_PATH": "tests"}, ""),
    ],
)
def test_action_pull_request_summary_never_fails_the_job(
    pr_repo: tuple[Path, str], tmp_path: Path, env: dict[str, str], said: str
) -> None:
    repo, base = pr_repo
    text, log = _pr_step(repo, tmp_path, **{"R2G_BASE_SHA": base, **env})
    assert text == ""
    assert said in log


@pytest.mark.skipif(not BASH, reason="the composite step's shell is bash")
def test_action_pull_request_summary_survives_a_missing_index(
    pr_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, base = pr_repo
    text, log = _pr_step(repo, tmp_path, R2G_BASE_SHA=base, R2G_OUT="nowhere")
    assert text == ""
    assert "could not be computed" in log


def test_action_pull_request_summary_asks_for_no_permission() -> None:
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf8"))
    (step,) = [s for s in action["runs"]["steps"] if s.get("name") == "Summarise the pull request"]
    assert "token" not in json.dumps(step).lower()
    assert step["if"] == "${{ github.event_name == 'pull_request' }}"


def test_explain_and_map_name_a_missing_or_corrupt_index(built, tmp_path: Path) -> None:
    """`explain` and `map` tracebacked where `query` names the problem."""
    with pytest.raises(SystemExit) as exc:
        main(["explain", "node", "x", "-o", str(tmp_path / "nowhere")])
    assert "index" in str(exc.value)
    _repo_dir, out = built
    (out / "agent" / "nodes.jsonl").write_text("{not json\n", encoding="utf8")
    for argv in (["explain", "node", "x", "-o", str(out)], ["map", "-o", str(out)]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert "corrupt index" in str(exc.value)


def test_github_clone_failure_is_a_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*a: object, **k: object) -> None:
        raise RuntimeError("git clone failed: repository not found")

    monkeypatch.setattr(fetch, "clone", fail)
    with pytest.raises(SystemExit, match="error: git clone failed"):
        main(["github", "owner/nope", "-o", str(tmp_path / "out")])


def test_empty_formats_is_refused(tmp_path: Path) -> None:
    """`--formats ''` published an artifact-less index over a good one."""
    with pytest.raises(SystemExit, match="--formats is empty"):
        main(["build", str(tmp_path), "-o", str(tmp_path / "out"), "--formats", ""])


def test_a_no_chunks_index_is_a_readable_graph_only_index(tmp_path: Path) -> None:
    """`--no-chunks` wrote no chunks.jsonl, so query failed and doctor called it corrupt."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf8")
    out = tmp_path / "out"
    main(["build", str(repo), "-o", str(out), "--no-chunks"])
    assert (out / "agent" / "chunks.jsonl").read_text(encoding="utf8") == ""
    assert main(["query", "-o", str(out), "f"]) in (0, None)


def test_blank_lines_around_an_added_function_are_no_module_code():
    from repo2graph import graphdiff

    diff = (
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
        "@@ -9,0 +10,6 @@ def f1():\n+def newf():\n+    pass\n+\n+\n+def g():\n+    pass\n"
    )
    assert graphdiff.parse_git_diff_ranges(diff)["x.py"] == [(10, 11), (14, 15)]


def test_python_unimported_bare_name_and_member_call_on_a_free_function(tmp_path):
    from repo2graph.graph import build

    (tmp_path / "b.py").write_text(
        "def dup():\n    pass\n\ndef other_b():\n    pass\n\ndef solo():\n    pass\n"
    )
    (tmp_path / "c.py").write_text("def dup():\n    pass\n")
    (tmp_path / "d.py").write_text(
        "from b import other_b\n\ndef c1():\n    dup()\n\ndef c3(x):\n    x.solo()\n"
    )
    g = build(tmp_path)
    calls = {(e["src"], e["dst"]): e for e in g.edges if e["type"] == "CALLS"}
    c1 = [e for (s, _), e in calls.items() if s == "sym:d.py::c1"]
    assert c1 and all(e["resolution_kind"] != "imported_symbol" and e["confidence"] < 1 for e in c1)
    assert not [d for s, d in calls if s == "sym:d.py::c3"]


def test_minified_line_is_redacted_once_not_per_symbol(tmp_path, monkeypatch):
    from repo2graph import chunks, security
    from repo2graph.cli import main

    line = ";".join(f"function f{i}(a){{return a+{i}}}" for i in range(30))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.js").write_text(line + "\n")
    calls = []
    real = security.redact_content
    monkeypatch.setattr(security, "redact_content", lambda t, **k: calls.append(t) or real(t, **k))
    chunks._redact.cache_clear()
    main(["build", str(tmp_path / "src"), "-o", str(tmp_path / "o"), "--force"])
    assert calls.count(line) == 1


def test_rust_type_path_calls_bind_to_that_type_or_stay_external(tmp_path):
    from repo2graph.graph import build

    (tmp_path / "lib.rs").write_text(
        "struct MmapChoice;\nimpl MmapChoice {\n    fn open(&self) {}\n"
        '    fn go(&self) { File::open("x"); Walker::new(); }\n}\n'
        "struct Walker;\nimpl Walker { fn new() -> Walker { Walker } }\n"
        "struct State;\nimpl State { fn new() -> State { State } }\n"
    )
    g = build(tmp_path)
    dsts = {
        e["dst"] for e in g.edges if e["type"] == "CALLS" and e["src"].endswith("MmapChoice.go")
    }
    assert dsts == {"sym:lib.rs::Walker.new"}


def test_go_member_call_never_binds_to_a_type(tmp_path):
    from repo2graph.graph import build

    (tmp_path / "go.mod").write_text("module ex\n\ngo 1.21\n")
    (tmp_path / "a.go").write_text(
        "package m\n\ntype Context struct{}\n\nfunc H(r *Req) {\n\tr.Context()\n}\n"
    )
    g = build(tmp_path)
    assert not [e for e in g.edges if e["type"] == "CALLS" and e["dst"].endswith("::Context")]
