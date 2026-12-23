"""discovery's git calls go through `integrity.run_git`, its one hardened path.

Each must keep the answers it gave when it ran git by hand: a list, a count
or a bool when git answers, and None / 0 / False when it does not.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from repo2graph import discovery


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("build/\n*.log\n", encoding="utf8")
    (tmp_path / " lead.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "debug.log").write_text("", encoding="utf8")
    _git(tmp_path, "add", "a.py", ".gitignore")
    return tmp_path


def test_git_answers(repo: Path) -> None:
    names = sorted(p.name for p in discovery._git_files(repo) or [])
    # A leading space belongs to the path: `-z` output is never stripped.
    assert names == [" lead.py", ".gitignore", "a.py"]
    assert discovery._count_gitignored(repo) == 2  # build/ and debug.log
    assert discovery._git_ignores(repo, repo / "debug.log") is True
    assert discovery._git_ignores(repo, repo / "a.py") is False


def test_not_a_checkout(tmp_path: Path) -> None:
    assert discovery._git_files(tmp_path) is None
    assert discovery._count_gitignored(tmp_path) == 0
    assert discovery._git_ignores(tmp_path, tmp_path / "x") is False


def test_git_missing_or_timing_out(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(subprocess, "run", boom)
    assert discovery._git_files(repo) is None
    assert discovery._count_gitignored(repo) == 0
    assert discovery._git_ignores(repo, repo / "debug.log") is False


def test_stdin_closed_and_env_cleaned(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict] = []
    real = subprocess.run

    def spy(cmd, **kwargs):
        seen.append(kwargs)
        return real(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    discovery._git_files(repo)
    discovery._count_gitignored(repo)
    discovery._git_ignores(repo, repo / "a.py")
    assert len(seen) == 3
    assert all(k["stdin"] is subprocess.DEVNULL and k["env"] is not None for k in seen)


def test_no_local_git_call_gives_up_early(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from repo2graph import integrity, status

    limits: list[float] = []
    real = subprocess.run

    def spy(args, *rest, **kwargs):
        if args[0] == "git":
            limits.append(kwargs["timeout"])
        return real(args, *rest, **kwargs)

    _git(repo, "commit", "-qm", "one")
    old = integrity.get_source_provenance(repo)["commit"]
    _git(repo, "commit", "-qm", "two", "--allow-empty")
    monkeypatch.setattr(subprocess, "run", spy)
    assert discovery._git_files(repo)
    assert discovery._count_gitignored(repo)
    assert discovery._git_ignores(repo, repo / "debug.log")
    assert integrity.get_source_provenance(repo)["commit"] != old
    fresh = status.Freshness(indexed_commit=old)
    assert status._check_head(fresh, repo, repo / "idx") == []  # an empty commit
    assert len(limits) >= 8
    assert min(limits) >= 60
