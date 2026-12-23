"""Past the clean-digest cap a build keeps a sealed subset, not nothing; the cap fits local.json."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from repo2graph import security, status
from repo2graph.cli import main


@pytest.fixture(autouse=True)
def _no_ci(monkeypatch):
    monkeypatch.delenv("CI", raising=False)


@pytest.fixture
def scanned(monkeypatch):
    seen: list[str] = []
    real = security.scan_content_secrets
    monkeypatch.setattr(
        security, "scan_content_secrets", lambda text, *a: seen.append(text) or real(text, *a)
    )
    return seen


def _build(repo: Path, out: Path, *flags: str) -> None:
    assert main(["build", str(repo), "-o", str(out), "--jobs", "1", *flags]) == 0


def _repo(root: Path) -> Path:
    root.mkdir()
    for i in range(4):
        (root / f"m{i}.py").write_text(f"def f{i}():\n    return 'ordinary text {i}'\n")
    return root


def _rescanned(tmp_path: Path, scanned: list[str], cap: int, monkeypatch, capsys) -> int:
    monkeypatch.setattr(status, "_MAX_CLEAN_TEXTS", cap)
    repo, out = _repo(tmp_path / f"repo{cap}"), tmp_path / f"idx{cap}"
    _build(repo, out)
    capsys.readouterr()
    clean = json.loads((out / "local.json").read_text(encoding="utf8"))[status.RECORD]["scan"]
    assert len(clean["clean"]) == cap and clean["clean"] == sorted(clean["clean"])
    (repo / "other.py").write_text("def new():\n    return 'something to rebuild for'\n")
    scanned.clear()
    _build(repo, out, "--incremental")
    capsys.readouterr()
    return len(scanned)


def test_over_the_cap_a_subset_is_kept_and_reused(tmp_path, scanned, monkeypatch, capsys):
    none_kept = _rescanned(tmp_path, scanned, 0, monkeypatch, capsys)
    some_kept = _rescanned(tmp_path, scanned, 3, monkeypatch, capsys)
    assert some_kept < none_kept


def test_the_cap_fits_under_the_local_json_read_limit():
    digests = sorted(
        hashlib.blake2b(str(i).encode(), digest_size=16).hexdigest()
        for i in range(status._MAX_CLEAN_TEXTS)
    )
    local = {"machine_marker": "0" * 64, status.RECORD: {"scan": {"clean": digests}}}
    assert len(json.dumps(local, indent=2)) + 64 * 1024 < status._MAX_LOCAL_BYTES
    assert status._MAX_CLEAN_TEXTS >= 100_000
