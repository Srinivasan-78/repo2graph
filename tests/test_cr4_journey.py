"""Review round 4: first-user journey fixes."""

from __future__ import annotations

import argparse

import pytest

from repo2graph import cli_query, fetch
from repo2graph.cli import main
from repo2graph.doctor import run_doctor


def _fail(argv: list[str]) -> str:
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code not in (0, None)
    return str(info.value.code)


@pytest.mark.parametrize(
    ("target", "typo"), [("scr/core", True), ("https://github.com/nosuch/repo", False)]
)
def test_rag_clone_failure_is_one_line(tmp_path, monkeypatch, target, typo):
    def boom(*_a, **_k):
        raise RuntimeError("git clone failed: remote: Repository not found.\nfatal: nope")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fetch, "index_github", boom)
    message = _fail(["rag", target, "q", "-o", str(tmp_path / "out")])
    assert "git clone failed" in message
    assert "\n" not in message
    assert ("does not exist" in message) is typo


def test_query_before_build_suggests_commands_that_work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    message = _fail(["query", ".r2g", "f"])
    assert "repo2graph build . -o .r2g" in message
    assert "rag" not in message


def test_doctor_fails_on_a_missing_path(tmp_path):
    missing = tmp_path / "not" / "here"
    report = run_doctor(missing)
    check = next(c for c in report.checks if c.name == "Permissions")
    assert check.status == "fail"
    assert "does not exist" in check.summary
    assert not (tmp_path / "not").exists()
    assert main(["doctor", str(missing)]) != 0


@pytest.mark.parametrize("fmt", ["json", "text"])
@pytest.mark.parametrize("body", ["garbage{", "[]"])
def test_stats_rejects_corrupt_json(tmp_path, capsys, fmt, body):
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "manifest.json").write_text("{}", encoding="utf8")
    (agent / "stats.json").write_text(body, encoding="utf8")
    assert "corrupt index" in _fail(["stats", "-o", str(tmp_path), "--format", fmt])
    assert capsys.readouterr().out == ""


def test_index_status_doctor_hint_is_quoted(tmp_path, monkeypatch):
    from repo2graph import status
    from repo2graph.events import shell_arg

    def boom(*_a, **_k):
        raise ValueError("bad manifest")

    monkeypatch.setattr(status, "index_status", boom)
    out = str(tmp_path / "sp c")
    with pytest.raises(SystemExit) as info:
        cli_query.cmd_index_status(argparse.Namespace(out=out))
    assert f"repo2graph doctor {shell_arg(out)}`" in str(info.value.code)
    assert shell_arg(out) != out
