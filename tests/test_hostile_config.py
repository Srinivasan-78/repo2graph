"""Every config, manifest and index file may be anything at all: no traceback, no hang."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import pytest

from repo2graph import safeio
from repo2graph.cli import main

MANIFESTS = (
    "go.mod go.work Cargo.toml package.json tsconfig.json jsconfig.json tsconfig.base.json "
    "pyproject.toml setup.cfg setup.py tox.ini pytest.ini pytest.toml .pytest.ini conftest.py "
    "composer.json pom.xml app.csproj app.sln build.gradle build.gradle.kts settings.gradle "
    "Gemfile Package.swift compile_commands.json .rspec .gitignore .repo2graphignore CODEOWNERS "
    "jest.config.js jest.config.json vitest.config.ts .mocharc.json requirements.txt phpunit.xml"
).split()
SOURCES = {
    "m.py": "def f():\n    return 1\n",
    "m.go": 'package m\nimport "x/y"\nfunc F() {}\n',
    "a.ts": "import {b} from '@/b'\nexport function a() { b() }\n",
    "b.ts": "export function b() {}\n",
    "t.rs": "use crate::x;\nfn main() {}\n",
    "test_m.py": "from m import f\n\ndef test_f():\n    assert f()\n",
    "sub/c.ts": "import {b} from '../b'\n",
}


def _text(text: str) -> Callable[[Path], None]:
    return lambda p: p.write_bytes(text.encode("utf-8"))


KINDS: dict[str, Callable[[Path], object]] = {
    "directory": lambda p: p.mkdir(),
    "fifo": lambda p: os.mkfifo(p),
    "dangling": lambda p: os.symlink("/nonexistent/x", p),
    "loop": lambda p: os.symlink(p.name, p),
    "device": lambda p: os.symlink("/dev/zero", p),
    "empty": _text(""),
    "nul": _text("\0" * 100),
    "bad-utf8": lambda p: p.write_bytes(b"\xff\xfemodule \x80\n[package]\nname = '\x80'\n"),
    "bare-keys": _text("module \n[package]\nname\n[workspace]\nmembers = 5\n"),
    "deep-json": _text('{"compilerOptions":' + "[" * 100_000 + "]" * 100_000 + "}"),
    "deep-toml": _text("a = " + "[" * 100_000 + "]" * 100_000),
    "list-top": _text("[1, 2, 3]"),
    "wrong-types": _text(
        '{"name":[1],"compilerOptions":[1],"references":{"a":1},"imports":[],"exports":3,'
        '"main":{},"jest":[1],"scripts":[],"dependencies":[],"extends":5}'
    ),
    "wrong-nested": _text(
        '{"compilerOptions":{"paths":{"@/*":5},"baseUrl":[]},"references":[1,{"path":5}],'
        '"name":"x","exports":{".":5},"imports":{"#a":5},"jest":{"testMatch":5,"roots":{}}}'
    ),
    "huge-int": _text('{"name": ' + "9" * 10_000 + "}"),
    "toml-types": _text("package = 5\ntool = 5\ntest = 5\nbin = 'x'\n[workspace]\nmembers=[1]\n"),
}
posix_only = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs and symlinks")


def _cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "repo2graph", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=600,  # a hang guard, not a speed limit
    )


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(k, marks=posix_only if k in ("fifo", "dangling", "loop", "device") else ())
        for k in KINDS
    ],
)
def test_build_survives_every_manifest(tmp_path: Path, kind: str) -> None:
    repo, out = tmp_path / "repo", tmp_path / "out"
    for name, body in SOURCES.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body, encoding="utf-8")
    subprocess.run(
        "git init -q . && git add -A && git -c user.name=t -c user.email=t@t commit -qm x",
        shell=True,
        cwd=repo,
        check=True,
    )
    for folder in ("", "sub"):
        for name in MANIFESTS:
            path = repo / folder / name
            # git itself blocks opening a FIFO or device .gitignore
            if not os.path.lexists(path) and not (name == ".gitignore" and kind in ("fifo",)):
                KINDS[kind](path)
    build = ("build", str(repo), "-o", str(out), "--jobs", "1")
    for extra in ((), ("--incremental",)):
        done = _cli(repo, *build, *extra)
        assert "Traceback" not in done.stderr, done.stderr
        # A settings file that cannot be read is refused by name, never ignored.
        assert done.returncode == 0 or "pyproject" in done.stderr, done.stderr
    (repo / "m.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    done = _cli(repo, "diff", "--affected-tests", "--base-commit", "HEAD", "-o", str(out))
    assert "Traceback" not in done.stderr, done.stderr


@contextmanager
def _no_hang() -> object:
    def fail(*_: object) -> None:
        raise AssertionError("blocked on a file")

    before = signal.signal(signal.SIGALRM, fail)
    signal.alarm(60)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


@posix_only
@pytest.mark.parametrize("kind", ["directory", "fifo", "device", "deep-json", "list-top"])
def test_commands_survive_a_damaged_index(
    tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, good = tmp_path / "repo", tmp_path / "good"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert main(["build", str(repo), "-o", str(good), "--jobs", "1", "--incremental"]) == 0
    artifacts = sorted(p.relative_to(good) for p in good.rglob("*") if p.is_file())
    out = tmp_path / "out"
    commands = (
        ["index-status", str(out), "--repo", str(repo)],
        ["stats", str(out)],
        ["query", "f", "-o", str(out)],
        ["map", str(out)],
        ["diff", str(out), str(good)],
        ["build", str(repo), "-o", str(out), "--jobs", "1", "--incremental"],
    )
    for artifact in artifacts:
        for command in commands:
            shutil.rmtree(out, ignore_errors=True)
            shutil.copytree(good, out, symlinks=True)
            (out / artifact).unlink()
            KINDS[kind](out / artifact)
            with _no_hang():
                try:
                    main(command)
                except SystemExit:
                    pass
                except Exception as exc:  # name the case
                    raise AssertionError(f"{artifact} as {kind}: {command[0]}") from exc
        capsys.readouterr()


@posix_only
def test_shared_reader_reads_only_regular_files(tmp_path: Path) -> None:
    for name, make in (("d", KINDS["directory"]), ("f", KINDS["fifo"]), ("z", KINDS["device"])):
        make(tmp_path / name)
        with _no_hang():
            assert safeio.read_text(tmp_path / name) is None
    (tmp_path / "crlf").write_bytes(b"\xef\xbb\xbfmodule a\r\n")
    assert safeio.read_text(tmp_path / "crlf") == "module a\n"
    assert safeio.read_text(tmp_path / "missing") is None
    assert safeio.read_bytes(tmp_path / "crlf", limit=3) is None


@pytest.mark.parametrize("opening, closing", [("[", "]"), ('{"a":', "}")])
def test_json_that_nests_too_deeply_is_refused_on_every_python(opening: str, closing: str) -> None:
    """3.14 parsed 100,000 levels, and writing them back indented took 10 GB."""

    def nested(levels: int) -> str:
        return opening * levels + "1" + closing * levels

    safeio.loads(nested(safeio.MAX_JSON_DEPTH))
    for levels in (safeio.MAX_JSON_DEPTH + 1, 100_000):
        with pytest.raises(ValueError, match="nested too deeply"):
            safeio.loads(nested(levels))


def test_no_module_reads_json_around_the_depth_limit() -> None:
    package = Path(safeio.__file__).parent
    direct = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "json.load" in path.read_text(encoding="utf-8")
    }
    # parse.py reads one JSON string; mcp/common.py reads a cursor this server signed.
    assert direct == {"safeio.py", "parse.py", "mcp/common.py"}
