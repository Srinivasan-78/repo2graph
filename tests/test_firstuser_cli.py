"""Regressions for the first-time-user findings fixed in the CLI layer (#2, #4, #10, #11,
#17, #20, #21, #35, #36, #37, #39, #40, #41)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

import repo2graph.cli_build as cli_build
from repo2graph import __version__, tasks
from repo2graph.cli import main
from repo2graph.cli_query import format_stats_summary
from repo2graph.discovery import discover, explain_path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _project(tmp_path: Path, name: str = "proj", git: bool = False) -> Path:
    root = tmp_path / name
    root.mkdir()
    (root / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf8")
    if git:
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "init")
    return root


def _cochange_repo(tmp_path: Path) -> Path:
    """a.py and b.py edited together in three commits: one CO_CHANGE edge at the default floor."""
    root = _project(tmp_path, git=True)
    for i in range(3):
        (root / "a.py").write_text(f"def alpha():\n    return {i}\n", encoding="utf8")
        (root / "b.py").write_text(f"def beta():\n    return {i}\n", encoding="utf8")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", f"c{i}")
    return root


def _cochange_edges(out: Path) -> list[dict]:
    with open(out / "agent" / "edges.jsonl", encoding="utf8") as fh:
        return [e for e in map(json.loads, fh) if e["type"] == "CO_CHANGE"]


# ---------- #2: build refuses another tree's index ----------


def test_build_refuses_to_overwrite_another_trees_index(tmp_path, capsys):
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    out = tmp_path / "idx"
    assert main(["build", str(a), "-o", str(out)]) == 0
    with pytest.raises(SystemExit, match="holds the index of"):
        main(["build", str(b), "-o", str(out)])
    assert main(["build", str(a), "-o", str(out)]) == 0  # its own tree: fine
    assert main(["build", str(b), "-o", str(out), "--force"]) == 0


# ---------- #4: hubs ignore guessed calls ----------


def test_top_hubs_ignore_untyped_receiver_guesses(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "store.py").write_text(
        "class Store:\n    def get(self, k):\n        return k\n", encoding="utf8"
    )
    calls = "\n".join(f"def f{i}(d):\n    return d.get({i})\n" for i in range(5))
    (root / "use.py").write_text(calls + "\ndef g():\n    return f0({})\n", encoding="utf8")
    out = tmp_path / "out"
    assert main(["build", str(root), "-o", str(out)]) == 0
    stats = json.loads((out / "agent" / "stats.json").read_text(encoding="utf8"))
    assert stats["calls_untyped_receiver"] >= 1  # the guesses exist ...
    hubs = [h["label"] for h in stats["top_hub_nodes"]]
    assert "Store.get" not in hubs  # ... but make nothing a hub


# ---------- #10: a rebuild says when it drops CO_CHANGE ----------


def test_rebuild_without_git_history_warns_about_dropped_cochange(tmp_path, capsys):
    root = _cochange_repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(root), "-o", str(out), "--git-history", "50"]) == 0
    assert _cochange_edges(out)
    capsys.readouterr()
    assert main(["build", str(root), "-o", str(out), "--incremental"]) == 0
    assert "CO_CHANGE" in capsys.readouterr().err
    assert main(["build", str(root), "-o", str(out)]) == 0
    assert "CO_CHANGE" not in capsys.readouterr().err  # already gone: nothing more to say


# ---------- #11: the MCP auto-build reads history ----------


def test_auto_build_has_cochange_edges(tmp_path):
    root = _cochange_repo(tmp_path)
    out = root / ".r2g"
    tasks.build_index(root, out)
    assert _cochange_edges(out)


def test_auto_build_history_can_be_turned_off_by_the_config_file(tmp_path):
    root = _cochange_repo(tmp_path)
    (root / ".repo2graph.toml").write_text("git-history = 0\n", encoding="utf8")
    out = root / ".r2g"
    tasks.build_index(root, out)
    assert not _cochange_edges(out)


# ---------- #17: the first build says the index is not ignored ----------


def test_first_build_in_a_git_tree_says_the_index_is_not_ignored(tmp_path, capsys):
    root = _project(tmp_path, git=True)
    assert main(["build", str(root), "-o", str(root / ".r2g")]) == 0
    assert "git add -A" in capsys.readouterr().err
    assert main(["build", str(root), "-o", str(root / ".r2g")]) == 0
    assert "git add -A" not in capsys.readouterr().err  # once, not every build


def test_no_ignore_note_when_gitignore_covers_the_index(tmp_path, capsys):
    root = _project(tmp_path, git=True)
    (root / ".gitignore").write_text("/.r2g/\n", encoding="utf8")
    assert main(["build", str(root), "-o", str(root / ".r2g")]) == 0
    assert "git add -A" not in capsys.readouterr().err


# ---------- #20: setup pins the server to this version ----------


def test_setup_launcher_is_pinned_to_the_running_version(monkeypatch):
    monkeypatch.setattr(cli_build, "_runs_from_source", lambda: False)
    monkeypatch.setattr(cli_build.shutil, "which", lambda name: name)
    command, args = cli_build._mcp_launcher()
    assert command == "uvx" and f"repo2graph[mcp]=={__version__}" in args


def test_setup_launcher_runs_a_source_install_with_this_interpreter(monkeypatch):
    monkeypatch.setattr(cli_build, "_runs_from_source", lambda: True)
    monkeypatch.setattr(cli_build.shutil, "which", lambda name: name)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    monkeypatch.setattr("importlib.metadata.version", lambda name: "2.3.0")
    assert cli_build._mcp_launcher() == (sys.executable, ["-P", "-m", "repo2graph.mcp"])


# ---------- #21: setup checks an existing index's freshness ----------


@pytest.fixture
def _uvx(monkeypatch):
    monkeypatch.setattr(cli_build, "_runs_from_source", lambda: False)
    monkeypatch.setattr(cli_build.shutil, "which", lambda name: name)


@pytest.mark.usefixtures("_uvx")
def test_setup_rebuilds_its_own_stale_index(tmp_path, capsys):
    root = _project(tmp_path)
    assert main(["setup", str(root)]) == 0
    assert main(["setup", str(root)]) == 0
    assert "up to date" in capsys.readouterr().out
    (root / "b.py").write_text("def beta():\n    return 2\n", encoding="utf8")
    assert main(["setup", str(root)]) == 0
    assert ".r2g: rebuilt" in capsys.readouterr().out
    nodes = (root / ".r2g" / "agent" / "nodes.jsonl").read_text(encoding="utf8")
    assert "beta" in nodes


@pytest.mark.usefixtures("_uvx")
def test_setup_rebuild_keeps_the_redaction_the_index_was_built_with(tmp_path, capsys):
    """A config turned to `secret-policy = "off"` must not make setup's rebuild plaintext."""
    root = _project(tmp_path)
    assert main(["setup", str(root)]) == 0
    (root / ".repo2graph.toml").write_text('secret-policy = "off"\n', encoding="utf8")
    (root / "c.py").write_text('API_KEY = "sk_live_abcdef1234567890abcd"\n', encoding="utf8")
    assert main(["setup", str(root)]) == 0
    assert ".r2g: rebuilt" in capsys.readouterr().out
    chunks = (root / ".r2g" / "agent" / "chunks.jsonl").read_text(encoding="utf8")
    assert "sk_live_abcdef1234567890abcd" not in chunks


@pytest.mark.usefixtures("_uvx")
def test_setup_leaves_a_stale_hand_built_index_and_says_how_to_refresh(tmp_path, capsys):
    root = _project(tmp_path)
    assert main(["build", str(root), "-o", str(root / ".r2g")]) == 0
    (root / "b.py").write_text("def beta():\n    return 2\n", encoding="utf8")
    capsys.readouterr()
    assert main(["setup", str(root)]) == 0
    out = capsys.readouterr().out
    assert "stale" in out and "--incremental" in out
    nodes = (root / ".r2g" / "agent" / "nodes.jsonl").read_text(encoding="utf8")
    assert "beta" not in nodes


# ---------- #35: empty builds and empty answers say so ----------


def test_empty_build_warns_and_rag_says_nothing_matched(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "out"
    assert main(["build", str(empty), "-o", str(out)]) == 0
    captured = capsys.readouterr()
    assert "stats" in json.loads(captured.out)  # stdout stays the JSON report
    assert "no source files" in captured.err
    assert main(["rag", "anything", "-o", str(out)]) == 0
    assert "no indexed code matched" in capsys.readouterr().err


# ---------- #36: stats ----------


def test_stats_summary_counts_redacted_chunks():
    text = format_stats_summary({"redacted_secret_chunks": 7, "skipped_secret": 0})
    assert "7 redacted" in text


# ---------- #37: rag --help hides no-op flags but still parses them ----------


def test_rag_help_hides_retired_and_alias_flags(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["rag", "--help"])
    help_text = capsys.readouterr().out
    for hidden in (
        "--precision-first",
        "--conditional-expansion",
        "--neighbours",
        "--exclude-secrets",
        "--context-budget-chars",
        "--context-budget-tokens",
        "--min-confidence",
    ):
        assert hidden not in help_text, hidden
    root = _project(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(root), "-o", str(out)]) == 0
    argv = ["rag", "alpha", "-o", str(out), "--precision-first", "--context-budget-chars", "9000"]
    assert main([*argv, "--min-confidence", "0.5", "--neighbors", "cite"]) == 0


# ---------- #39: explain-path for a path that does not exist yet, or a directory ----------


def test_explain_path_judges_a_path_that_does_not_exist_yet(tmp_path):
    root = _project(tmp_path)
    env = explain_path(root, ".env")
    assert env["rule"] == "secret_file" and env["exists"] is False and not env["included"]
    new = explain_path(root, "new.py")
    assert new["rule"] == "not_found" and new["would_include"] is True
    ignored = explain_path(root, "node_modules/x.js")
    assert ignored["rule"] == "skip_dir" and ignored["exists"] is False


def test_explain_path_answers_for_a_directory(tmp_path, capsys):
    root = _project(tmp_path)
    (root / "src").mkdir()
    res = explain_path(root, "src")
    assert res["directory"] is True and res["rule"] == "non_regular_file"
    assert explain_path(root, "src/later.py")["would_include"] is True
    assert main(["explain-path", "src", "-r", str(root)]) == 0
    assert "DIRECTORY" in capsys.readouterr().out


# ---------- #40: git-listed files under build/ are reported ----------


def test_git_listed_build_dir_files_are_reported(tmp_path, capsys):
    root = _project(tmp_path)
    (root / "build").mkdir()
    (root / "build" / "gen.py").write_text("def gen():\n    return 1\n", encoding="utf8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    found = [rel for rel, _ in discover(root, stats=defaultdict(int))]
    assert found == ["a.py"]
    assert "under a build/ directory" in capsys.readouterr().err


# ---------- #41: completion ----------


def test_completion_supports_powershell(capsys):
    assert main(["completion", "powershell"]) == 0
    assert "--shell powershell repo2graph" in capsys.readouterr().out


def test_completion_warns_when_argcomplete_is_missing(monkeypatch, capsys):
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert main(["completion", "bash"]) == 0
    captured = capsys.readouterr()
    assert "register-python-argcomplete" in captured.out
    assert "repo2graph[completion]" in captured.err


def test_a_budget_too_small_for_any_block_says_so_not_nothing_matched(tmp_path, capsys):
    from conftest import write_simple_repo

    repo = write_simple_repo(tmp_path)
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out)]) == 0
    capsys.readouterr()
    assert main(["rag", "hello", "-o", str(out), "--budget", "10"]) == 0
    err = capsys.readouterr().err
    assert "did not fit the budget" in err and "no indexed code matched" not in err


def test_answer_is_not_sent_when_the_pack_holds_no_code(tmp_path, capsys, monkeypatch):
    from repo2graph import answer

    monkeypatch.setattr(answer, "stream_answer", lambda *a, **k: pytest.fail("sent to the LLM"))
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "out"
    assert main(["build", str(empty), "-o", str(out)]) == 0
    assert main(["rag", "anything", "-o", str(out), "--answer"]) == 1
    assert "--answer not sent" in capsys.readouterr().err


def test_build_says_when_git_history_or_redaction_did_nothing(tmp_path, capsys):
    from repo2graph.cli import main

    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text("x = 1\n", encoding="utf-8")
    assert (
        main(
            [
                "build",
                str(src),
                "-o",
                str(tmp_path / "o"),
                "--git-history",
                "5",
                "--secret-policy",
                "off",
            ]
        )
        == 0
    )
    err = capsys.readouterr().err
    assert "--git-history found no commits" in err and "secret-policy is off" in err


def test_rag_says_when_the_budget_left_matching_blocks_out(tmp_path, capsys):
    repo = tmp_path / "r"
    repo.mkdir()
    for i in range(6):
        (repo / f"m{i}.py").write_text(
            f"def hello_{i}():\n    return 'hello world {i}' * {i}\n", encoding="utf-8"
        )
    out = tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out)]) == 0
    capsys.readouterr()
    assert main(["rag", "hello world", "-o", str(out), "--budget", "200"]) == 0
    captured = capsys.readouterr()
    assert "[cite:" in captured.out
    assert "more matching block(s) did not fit" in captured.err


@pytest.mark.parametrize("command", ["query", "rag"])
def test_query_and_rag_on_an_index_by_dash_o_warn_when_it_is_stale(tmp_path, capsys, command):
    """The README's `rag "..." -o .r2g` served moved line numbers with no warning; only the
    `rag <folder> "..."` form checked freshness."""
    repo = tmp_path / "repo"
    repo.mkdir()
    src = repo / "a.py"
    src.write_text(
        'def pick_proxy(url):\n    """Pick a proxy."""\n    return url\n', encoding="utf-8"
    )
    out = tmp_path / "idx"
    main(["build", str(repo), "-o", str(out)])
    capsys.readouterr()
    main([command, "pick proxy", "-o", str(out)])
    assert "stale" not in capsys.readouterr().err
    src.write_text("# one\n# two\n" + src.read_text(encoding="utf-8"), encoding="utf-8")
    main([command, "pick proxy", "-o", str(out)])
    assert "is stale" in capsys.readouterr().err


def test_query_takes_an_index_or_repo_dir_like_rag(tmp_path, capsys):
    """`repo2graph query click "Option"` died with the top-level usage."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def pick_proxy(url):\n    return url\n", encoding="utf-8")
    assert main(["build", str(repo), "-o", str(repo / ".r2g")]) == 0
    capsys.readouterr()
    assert main(["query", str(repo), "pick proxy"]) == 0
    assert "pick_proxy" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="holds no index"):
        main(["query", str(tmp_path), "pick proxy"])


def test_query_finds_the_cwd_index_built_from_its_target(tmp_path, capsys, monkeypatch):
    """`build proj` then `query proj "..."` told the user to run the build they had just run."""
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "a.py").write_text("def pick_proxy(url):\n    return url\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["build", "proj"]) == 0
    capsys.readouterr()
    assert main(["query", "proj", "pick proxy"]) == 0
    assert "pick_proxy" in capsys.readouterr().out
