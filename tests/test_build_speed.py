"""Cheap startup, skipped no-op builds, and what both must never get wrong."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import repo2graph
from repo2graph import cli, discovery, export
from repo2graph import status as unchanged
from repo2graph.cli import main
from repo2graph.export import path as artifact_path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "pkg/__init__.py": "VERSION = '1.0'\n",
    "pkg/a.py": "from pkg.b import helper\n\n\ndef run():\n    return helper()\n",
    "pkg/b.py": "def helper():\n    return 1\n",
    "README.md": "# A small repository with enough prose to make a chunk of its own.\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    _write(root, FILES)
    return root


@pytest.fixture
def build(repo, tmp_path, capsys):
    """build(*flags) -> the JSON report of an incremental build into one index."""
    out = tmp_path / "idx"

    def run(*flags, incremental=True):
        capsys.readouterr()
        inc = ["--incremental"] if incremental else []
        assert main(["build", str(repo), "-o", str(out), "--jobs", "1", *inc, *flags]) == 0
        return json.loads(capsys.readouterr().out)

    run.out = out
    return run


def _snapshot(out: Path) -> dict[str, bytes]:
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}


# ---------- skipping a build that would change nothing ----------


def test_an_unchanged_build_is_skipped_and_says_so(build):
    first = build()
    assert "unchanged" not in first
    before = _snapshot(build.out)
    second = build()
    assert second["unchanged"] is True
    assert second["incremental"] == {"cached": len(FILES), "reparsed": 0}
    for same in ("out", "written", "stats", "chunks"):
        assert second[same] == first[same], same
    assert second["performance"].keys() == first["performance"].keys()
    assert second["build_id"] == json.loads(before["agent/manifest.json"])["build_id"]
    assert _snapshot(build.out) == before


def test_a_full_build_is_never_skipped(build):
    build()
    assert "unchanged" not in build(incremental=False)


def test_a_skipped_build_matches_what_a_full_one_would_write(build, repo, tmp_path, capsys):
    build()
    assert build()["unchanged"]
    fresh = tmp_path / "fresh"
    main(["build", str(repo), "-o", str(fresh), "--jobs", "1"])
    capsys.readouterr()
    a, b = _snapshot(build.out), _snapshot(fresh)
    assert a.keys() == b.keys()
    for name in a.keys() - {"agent/manifest.json", "local.json", "agent/bm25.meta.json"}:
        assert a[name] == b[name], name


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda r: (r / "pkg/b.py").write_text("def helper():\n    return 2\n"), id="edit"
        ),
        pytest.param(lambda r: (r / "pkg/c.py").write_text("C = 1\n"), id="add"),
        pytest.param(lambda r: (r / "README.md").unlink(), id="delete"),
        pytest.param(lambda r: (r / "README.md").rename(r / "READYOU.md"), id="rename"),
        pytest.param(lambda r: (r / "logo.bin").write_bytes(b"\0\0"), id="newly-skipped-file"),
        pytest.param(lambda r: (r / "go.mod").write_text("module example.com/x\n"), id="go-module"),
        pytest.param(
            lambda r: (r / ".repo2graph.toml").write_text("max-call-candidates = 2\n"), id="config"
        ),
    ],
)
def test_any_source_change_rebuilds(build, repo, change):
    build()
    change(repo)
    assert "unchanged" not in build()


def test_a_module_file_outside_the_indexed_set_still_rebuilds(build, repo):
    """repo_context reads it whether or not --include lets it in."""
    build("--include", "*.py")
    assert build("--include", "*.py")["unchanged"]
    (repo / "go.mod").write_text("module example.com/x\n", encoding="utf8")
    assert "unchanged" not in build("--include", "*.py")


@pytest.mark.parametrize(
    "flags",
    [
        ["--formats", "jsonl"],
        ["--viz-nodes", "5"],
        ["--max-edges", "1000"],
        ["--max-chunks", "1000"],
        ["--no-chunks"],
        ["--secret-policy", "exclude-file"],
        ["--secret-keyword", "zebra"],
        ["--exclude-dir", "nothing_here"],
        ["--reference-edges"],
        ["--max-call-candidates", "3"],
    ],
)
def test_any_output_flag_rebuilds_then_settles(build, flags):
    build()
    changed = build(*flags)
    assert "unchanged" not in changed
    if "parse_cache_invalidated" in changed["stats"]:
        build(*flags)  # stats.json names the discarded cache, which the next build will not
    assert build(*flags)["unchanged"]


@pytest.mark.parametrize(
    "flags",
    [
        ["--secret-policy", "warn-only"],
        ["--secret-policy", "off"],
        ["--include-secrets"],
        ["--max-build-seconds", "600"],
        ["--max-memory-mb", "4000"],
        ["--parse-policy", "warn"],
        ["--git-history", "5"],
        ["--max-files", "2"],
        ["--max-nodes", "3", "--limit-policy", "warn"],
    ],
)
def test_builds_that_cannot_be_proved_repeatable_are_never_skipped(build, flags):
    for _ in range(3):
        assert "unchanged" not in build(*flags)


@pytest.mark.parametrize("name", sorted(export.SECTIONS))
def test_a_missing_or_tampered_artifact_rebuilds(build, name):
    for wreck in (
        lambda p: p.unlink(),
        lambda p: p.write_bytes(p.read_bytes() + b" "),
    ):
        build()
        assert build()["unchanged"]
        targets = [p for p in export.paths(build.out, name) if p.exists()]
        if not targets:
            return  # written by `embed` or `github` only
        wreck(targets[-1])
        assert "unchanged" not in build()


def test_a_missing_or_foreign_local_json_rebuilds(build):
    build()
    (build.out / "local.json").unlink()
    assert "unchanged" not in build()
    local = build.out / "local.json"
    data = json.loads(local.read_text(encoding="utf8"))
    data["machine_marker"] = "0" * 64
    local.write_text(json.dumps(data), encoding="utf8")
    assert "unchanged" not in build()


@pytest.mark.parametrize("noise", [[], None, {"key": 1}, "x"])
def test_a_malformed_record_rebuilds(build, noise):
    build()
    local = build.out / "local.json"
    data = json.loads(local.read_text(encoding="utf8"))
    data[unchanged.RECORD] = noise
    local.write_text(json.dumps(data), encoding="utf8")
    assert "unchanged" not in build()


def test_a_new_tool_version_or_edited_code_rebuilds(build, monkeypatch):
    build()
    with monkeypatch.context() as m:
        m.setattr(repo2graph, "__version__", "99.0.0")
        assert "unchanged" not in build()
    build()
    monkeypatch.setattr(unchanged, "_code_fingerprint", lambda: [("graph.py", 1, 1)])
    assert "unchanged" not in build()


def test_git_state_is_part_of_the_answer(build, repo):
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "one")
    build()
    assert build()["unchanged"]
    _git(repo, "commit", "-qm", "two", "--allow-empty")  # HEAD moves, no file does
    assert "unchanged" not in build()
    assert build()["unchanged"]
    (repo / "junk.bin").write_bytes(b"\0")  # dirty, and still nothing indexed
    assert "unchanged" not in build()


def test_a_changed_scip_index_rebuilds(build, tmp_path):
    index = tmp_path / "index.scip"
    index.write_bytes(b"")
    key = ["--scip", str(index)]
    build(*key)
    settled = build(*key).get("unchanged")
    index.write_bytes(b"\x0a\x00")
    assert "unchanged" not in build(*key)
    assert settled in (True, None)


def test_a_timed_out_parse_is_retried_not_skipped(build, monkeypatch):
    from repo2graph import graph

    monkeypatch.setattr(
        graph, "_read_and_parse", lambda item: graph._abandoned(item, graph.TIMEOUT)
    )
    build()
    assert "unchanged" not in build()


def test_every_build_flag_is_in_the_key_or_listed_as_neutral(repo, tmp_path, monkeypatch):
    """A flag added later is in the key unless someone decides otherwise."""
    seen = {}
    monkeypatch.setattr(cli, "cmd_build", lambda args: seen.update(vars(args)) or 0)
    main(["build", str(repo)])
    stale = unchanged._NEUTRAL_FLAGS - set(seen)
    assert not stale, f"neutral flags that no longer exist: {stale}"
    assert {"formats", "viz_nodes", "git_history", "secret_policy"} <= (
        set(seen) - unchanged._NEUTRAL_FLAGS
    )


def test_a_watched_rebuild_of_an_untouched_tree_is_skipped(build, monkeypatch, capsys):
    from repo2graph import tasks as watch_mod

    monkeypatch.setattr(watch_mod, "watch", lambda take, rebuild, **kw: rebuild())
    capsys.readouterr()
    main(["build", str(build.out.parent / "repo"), "-o", str(build.out), "--jobs", "1", "--watch"])
    reports = capsys.readouterr().out
    assert reports.count('"unchanged": true') == 1


def test_discovery_notes_are_not_said_twice(build, repo, capsys):
    (repo / "secrets").mkdir()
    (repo / "secrets" / "loader.py").write_text("X = 1\n", encoding="utf8")
    build()
    capsys.readouterr()
    (repo / "pkg/b.py").write_text("def helper():\n    return 9\n", encoding="utf8")
    main(["build", str(repo), "-o", str(build.out), "--jobs", "1", "--incremental"])
    assert capsys.readouterr().err.count("secret-named directories") == 1


# ---------- rescans in a process that keeps rebuilding ----------


# ---------- startup ----------


def _modules_after(code: str) -> set[str]:
    out = subprocess.run(
        [sys.executable, "-c", f"import sys\n{code}\nprint('\\n'.join(sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        timeout=60,
    )
    return set(out.stdout.split())


HEAVY = {
    "tree_sitter",
    "concurrent.futures",
    "multiprocessing",
    "sqlite3",
    "repo2graph.graph",
    "repo2graph.query",
    "repo2graph.parsepool",
}


@pytest.mark.parametrize(
    "code",
    [
        "import repo2graph",
        "import repo2graph.cli",
        "from repo2graph.cli import main\ntry: main(['--version'])\nexcept SystemExit: pass",
        "from repo2graph.cli import main\ntry: main(['build', '--help'])\nexcept SystemExit: pass",
    ],
)
def test_startup_does_not_import_what_it_does_not_use(code):
    assert not HEAVY & _modules_after(code)


def test_a_query_does_not_import_the_parser(build):
    build()
    code = (
        "from repo2graph.cli import main\n"
        f"main(['query', 'helper', '-o', {str(build.out)!r}])\n"
        f"main(['rag', 'helper', '-o', {str(build.out)!r}])"
    )
    assert not {"tree_sitter", "repo2graph.graph", "multiprocessing"} & _modules_after(code)


@pytest.mark.parametrize("flag", ["--version", "-v"])
def test_the_version_shortcut_prints_what_argparse_would(flag, capsys):
    with pytest.raises(SystemExit) as exc:
        main([flag])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"repo2graph {repo2graph.__version__}\n"


def test_the_defaults_the_parser_states_are_the_real_ones():
    from repo2graph import cli_common as defaults
    from repo2graph import embed, parsepool, store, viz
    from repo2graph import embed as rerank

    assert defaults.STORE_KINDS == store.STORE_KINDS
    assert defaults.EMBED_DEFAULT_MODEL == embed.DEFAULT_MODEL
    assert defaults.EMBED_BACKENDS == embed.EMBED_BACKENDS
    assert defaults.RERANK_DEFAULT_MODEL == rerank.DEFAULT_RERANK_MODEL
    assert defaults.MAX_NODES == viz.MAX_NODES
    assert defaults.PARSE_TIMEOUT_S == parsepool.PARSE_TIMEOUT_S


def test_lazy_names_resolve_and_unknown_ones_do_not():
    from repo2graph.graph import build as real_build

    assert repo2graph.build is real_build
    assert all(hasattr(repo2graph, n) for n in (*repo2graph.__all__, *repo2graph._SUBMODULES))
    assert set(repo2graph.__all__) <= set(dir(repo2graph))
    for name in cli._HOME_OF:
        assert getattr(cli, name) is not None, name
    for module in (repo2graph, cli):
        with pytest.raises(AttributeError):
            module.no_such_name  # noqa: B018


@pytest.mark.parametrize(
    "name, home", [(n, h) for n, h in sorted(cli._HOME_OF.items()) if h.startswith("cli_")]
)
def test_a_patch_on_cli_reaches_the_module_that_uses_the_name(name, home):
    import importlib

    module = importlib.import_module(f"repo2graph.{home}")
    original = getattr(module, name)
    with pytest.MonkeyPatch.context() as m:
        fake = object()
        m.setattr(cli, name, fake)
        assert getattr(module, name) is fake and getattr(cli, name) is fake
    assert getattr(module, name) is original and getattr(cli, name) is original


def test_the_dist_info_beside_the_package_answers_only_when_it_is_unambiguous(tmp_path):
    read = repo2graph._sibling_dist_info_version
    assert read(tmp_path) is None
    (tmp_path / "repo2graph-1.2.3.dist-info").mkdir()
    assert read(tmp_path) == "1.2.3"
    (tmp_path / "repo2graph-1.2.4.dist-info").mkdir()
    assert read(tmp_path) is None


# ---------- worker pool ----------


def test_an_unguarded_script_does_not_run_the_build_in_every_worker(tmp_path):
    """A spawned worker re-imports the parent script, module-level build() and all."""
    src = tmp_path / "repo"
    src.mkdir()
    (src / "big.py").write_text("def f():\n    return 1\n" * 2000, encoding="utf8")
    script = tmp_path / "unguarded.py"
    script.write_text(
        "import multiprocessing\n"
        "multiprocessing.set_start_method('spawn', force=True)\n"
        "from pathlib import Path\n"
        "from repo2graph import parsepool\n"
        "parsepool._context = lambda: multiprocessing.get_context('spawn')\n"
        "from repo2graph.graph import build\n"
        f"g = build(Path({str(src)!r}), jobs=1)\n"
        "print('BUILT', len(g.nodes), flush=True)\n",
        encoding="utf8",
    )
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.count("BUILT") == 1, done.stdout
    assert "__main__" in done.stderr


# ---------- reliability ----------


def test_the_rag_auto_build_takes_the_build_lock(repo, tmp_path, monkeypatch, capsys):
    from repo2graph import lock

    out = tmp_path / "auto"
    held = []
    real = export.dump_all

    def dump(*a, **k):
        other = lock.BuildLock(out, timeout=0)
        with pytest.raises(lock.LockTimeoutError):
            other.acquire()
        held.append(True)
        return real(*a, **k)

    monkeypatch.setattr(cli, "dump_all", dump)
    assert main(["rag", str(repo), "helper", "-o", str(out)]) == 0
    assert held == [True]


def test_one_short_sha_lookup_per_set_of_artifacts(build, monkeypatch):
    calls = []
    monkeypatch.setattr(export, "_git_short_sha", lambda root: calls.append(root) or "abc1234")
    build()
    assert len(calls) == 1
    assert json.loads(artifact_path(build.out, "stats.json").read_text("utf8"))[
        "built_at_commit"
    ] == ("abc1234")


@pytest.mark.parametrize("name", [".idx.staging.12.0a1b2c3d", ".idx.backup.12"])
def test_explain_path_knows_a_swap_directory(repo, name):
    _write(repo, {f"{name}/agent/x.py": "X = 1\n"})
    rel = f"{name}/agent/x.py"
    assert rel not in dict(discovery.discover(repo))
    verdict = discovery.explain_path(repo, rel)
    assert (verdict["included"], verdict["rule"]) == (False, "swap_dir")


def test_explain_path_knows_the_loser_of_a_case_collision(repo, monkeypatch):
    monkeypatch.setattr(discovery.sys, "platform", "darwin")
    listed = [repo / "pkg" / "A.py", repo / "pkg" / "a.py"]
    monkeypatch.setattr(
        discovery, "_git_files", lambda root: [root / p.relative_to(repo) for p in listed]
    )
    # On a case-insensitive disk both names already open the one file.
    if not (repo / "pkg/A.py").exists():
        (repo / "pkg/A.py").write_text("A = 1\n", encoding="utf8")
    indexed = dict(discovery.discover(repo))
    assert "pkg/A.py" in indexed and "pkg/a.py" not in indexed
    assert discovery.explain_path(repo, "pkg/A.py")["included"]
    verdict = discovery.explain_path(repo, "pkg/a.py")
    assert (verdict["included"], verdict["rule"]) == (False, "case_collision")
