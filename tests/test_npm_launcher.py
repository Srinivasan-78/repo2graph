"""Tests for the npx launcher at `npm/bin/repo2graph-mcp.js` (Issue #399).

Two layers, mirroring `tests/test_prod_igy.py`'s house style:

- Static assertions over the source text, which run everywhere with no Node.js
  in the pytest environment.
- A behavioural layer that runs the real script under `node`, skipped when
  `node` is not on PATH. The GitHub-hosted runners this project's CI matrix
  uses all ship Node, so this layer does run in CI on all three platforms.

The behavioural layer is the detector for the bug it was written for: Node
>= 18.20 / 20.12 refuses to spawn a `.cmd`/`.bat` without `shell: true` and
fails with EINVAL (the CVE-2024-27980 fix). The launcher's PATH walk accepts
`.CMD`/`.BAT` from PATHEXT, so a batch shim on PATH -- how chocolatey and
several version managers install `uvx`/`pipx` -- was detected and then failed
to launch.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER_PATH = REPO_ROOT / "npm" / "bin" / "repo2graph-mcp.js"

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")


def _source() -> str:
    return LAUNCHER_PATH.read_text(encoding="utf-8")


def test_launcher_exists_and_is_executable_js():
    assert LAUNCHER_PATH.is_file(), f"launcher missing: {LAUNCHER_PATH}"
    src = _source()
    assert src.startswith("#!/usr/bin/env node"), "launcher needs a node shebang"
    # REUSE-IgnoreStart
    # `reuse lint` reads to end of line after the tag, so the bare literal
    # would be parsed as the expression `MIT" in src` and fail the provenance
    # gate. These markers are REUSE's own documented escape for a file that
    # mentions the tag without carrying it.
    assert "SPDX-License-Identifier: MIT" in src
    # REUSE-IgnoreEnd


def test_launcher_spawns_batch_shims_through_a_shell():
    """Static guard on the EINVAL fix, so a future edit that drops `shell` fails here.

    Asserts the source still pairs a `.cmd`/`.bat` check with a `shell` option
    -- the behavioural test below is the real detector, but this one also runs
    on a machine with no Node.js at all.
    """
    src = _source()
    assert ".cmd" in src and ".bat" in src, (
        "launcher no longer special-cases Windows batch shims; "
        "spawnSync cannot run them without shell: true"
    )
    # Comments mention "shell: true" in prose, so a bare `"shell" in src` would
    # still pass with the real option deleted; match the actual assignment.
    assert ".shell = true" in src, "launcher must set shell: true for a .cmd/.bat shim"


def _run_launcher(
    tmp_path: Path, shim_dir: Path | str, args: list[str]
) -> subprocess.CompletedProcess:
    """Run the launcher with PATH pointing only at `shim_dir`.

    Bytes, never `text=True`: the same decoding discipline CONTRIBUTING.md requires
    for git subprocesses applies to any non-ASCII a shim might echo on a
    cp1252 Windows locale.
    """
    env = dict(os.environ)
    env["PATH"] = str(shim_dir)
    env["Path"] = str(shim_dir)
    if sys.platform == "win32":
        env["PATHEXT"] = ".COM;.EXE;.BAT;.CMD"
    return subprocess.run(
        [NODE, str(LAUNCHER_PATH), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
    )


def _write_uvx_shim(shim_dir: Path) -> None:
    """A fake `uvx` on PATH that echoes its argv and exits 0.

    A `.cmd` on Windows -- which is precisely the shape that used to fail --
    and a plain shell script elsewhere.
    """
    shim_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        shim = shim_dir / "uvx.cmd"
        shim.write_bytes(b"@echo off\r\necho UVX-RAN %*\r\nexit /b 0\r\n")
    else:
        shim = shim_dir / "uvx"
        shim.write_bytes(b'#!/bin/sh\necho "UVX-RAN $@"\nexit 0\n')
        shim.chmod(0o755)


@needs_node
def test_launcher_runs_a_uvx_shim_on_path(tmp_path):
    """The launcher finds `uvx` and hands off to it, exiting with its status.

    On Windows the shim is a `.cmd`, so this fails with EINVAL and a non-zero
    exit if `run()` ever goes back to spawning a resolved path directly.
    """
    shim_dir = tmp_path / "bin"
    _write_uvx_shim(shim_dir)

    proc = _run_launcher(tmp_path, shim_dir, ["."])
    stdout = proc.stdout.decode("utf8", "surrogateescape")
    stderr = proc.stderr.decode("utf8", "surrogateescape")

    assert "EINVAL" not in stderr, f"launcher could not spawn the shim: {stderr}"
    assert proc.returncode == 0, f"expected the shim's exit 0, got {proc.returncode}: {stderr}"
    assert "UVX-RAN" in stdout, f"uvx shim was never reached: {stdout!r} / {stderr!r}"
    # The package spec and console script are forwarded, plus our own "." arg.
    assert "repo2graph[mcp]" in stdout
    assert "repo2graph-mcp" in stdout


@needs_node
def test_launcher_propagates_the_child_exit_status(tmp_path):
    """A non-zero exit from the underlying server is the launcher's own exit code."""
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        (shim_dir / "uvx.cmd").write_bytes(b"@echo off\r\nexit /b 7\r\n")
    else:
        shim = shim_dir / "uvx"
        shim.write_bytes(b"#!/bin/sh\nexit 7\n")
        shim.chmod(0o755)

    proc = _run_launcher(tmp_path, shim_dir, ["."])
    assert proc.returncode == 7, (
        f"launcher swallowed the child's exit status: {proc.returncode} "
        f"({proc.stderr.decode('utf8', 'surrogateescape')})"
    )


@needs_node
def test_launcher_forwards_an_argument_containing_spaces(tmp_path):
    """A repository path with a space survives the Windows shell hand-off.

    `shell: true` re-parses the command line, so an unquoted argument would
    arrive at the shim split in two. This is the case quoting exists for.
    """
    shim_dir = tmp_path / "bin"
    _write_uvx_shim(shim_dir)
    target = tmp_path / "my repo"
    target.mkdir()

    proc = _run_launcher(tmp_path, shim_dir, [str(target)])
    stdout = proc.stdout.decode("utf8", "surrogateescape")

    assert proc.returncode == 0, proc.stderr.decode("utf8", "surrogateescape")
    assert "my repo" in stdout, f"path with a space was mangled: {stdout!r}"


@needs_node
def test_launcher_explains_itself_when_no_python_launcher_is_installed(tmp_path):
    """With an empty PATH the launcher must not install anything -- it explains and exits 1."""
    shim_dir = tmp_path / "empty"
    shim_dir.mkdir()

    proc = _run_launcher(tmp_path, shim_dir, ["."])
    stderr = proc.stderr.decode("utf8", "surrogateescape")

    assert proc.returncode == 1
    assert "no working Python launcher found" in stderr
    # The install routes it points at, and nothing that silently installs one.
    assert "uv" in stderr and "pipx" in stderr
    assert 'pip install "repo2graph[mcp]==' in stderr  # pinned to this launcher's release
    # Diagnostics go to stderr only: stdout is the MCP JSON-RPC stream.
    assert proc.stdout == b"", f"launcher wrote to stdout: {proc.stdout!r}"


@needs_node
@pytest.mark.parametrize("bad_arg", ['arg"with"quote', "arg%PATH%pct", "arg!bang!"])
def test_launcher_refuses_a_batch_shim_it_cannot_quote_for(tmp_path, bad_arg):
    """`%`, `!` and `"` have no in-band escape on a `shell: true` cmd.exe line.

    `quoteForCmd` wraps an argument in double quotes, but cmd.exe still expands
    `%VAR%` and (under delayed expansion) `!VAR!` *inside* quotes, and it honours
    no backslash escape for an embedded `"` -- `\\"` is a C-runtime convention,
    not a cmd.exe one, so the `"`-escaping in `quoteForCmd` is a no-op there.
    Rather than hand cmd.exe a line it will mangle, `run()` refuses.

    Deliberately asserts opposite outcomes per platform, because the gate is
    reached only via `needsShell`, which is `win32 && (.cmd|.bat)`:

    - Windows: the shim `_write_uvx_shim` lays down is a `.cmd`, so the gate
      fires -- exit 1, and the argument never reaches the shim.
    - POSIX: the shim is an extensionless `uvx` spawned with no shell at all, so
      the same argument is passed through to argv untouched. That is the real
      assertion here, not merely `returncode == 0`: no shell means no mangling.

    Uses `_write_uvx_shim` rather than writing a `uvx.cmd` on both platforms --
    `resolveCommand` consults PATHEXT only on Windows (`exts = [""]` elsewhere),
    so a POSIX `uvx.cmd` is invisible to the PATH walk and the launcher would
    fall through to the "no working Python launcher" branch and exit 1, making a
    `returncode == 0` assertion fail on two of the three CI legs.
    """
    shim_dir = tmp_path / "bin"
    _write_uvx_shim(shim_dir)

    proc = _run_launcher(tmp_path, shim_dir, [bad_arg])
    stdout = proc.stdout.decode("utf8", "surrogateescape")
    stderr = proc.stderr.decode("utf8", "surrogateescape")

    if sys.platform == "win32":
        assert proc.returncode == 1, f"expected refusal, got {proc.returncode}: {stderr}"
        assert "cannot safely run the batch shim" in stderr
        assert "UVX-RAN" not in stdout, f"refused argument still reached the shim: {stdout!r}"
        # Diagnostics go to stderr only: stdout is the MCP JSON-RPC stream.
        assert proc.stdout == b"", f"launcher wrote to stdout: {proc.stdout!r}"
    else:
        assert proc.returncode == 0, f"expected the shim's exit 0, got {proc.returncode}: {stderr}"
        assert "UVX-RAN" in stdout, f"uvx shim was never reached: {stdout!r} / {stderr!r}"
        assert bad_arg in stdout, f"no shell is involved, so the argument must survive: {stdout!r}"


def test_the_launcher_is_published_from_the_release_tag_after_pypi():
    """#399: npm ships from the same publish.yml run as PyPI, after it, with provenance,
    and cannot hold up the GitHub Release."""
    import yaml

    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / ".github/workflows/publish.yml").read_text(encoding="utf8"))
    jobs = wf["jobs"]
    npm = jobs["npm"]
    assert set(npm["needs"]) == {"prepare-release", "pypi"}
    assert "npm" not in jobs["release"]["needs"]
    assert npm["permissions"]["id-token"] == "write"
    run = "\n".join(step.get("run", "") for step in npm["steps"])
    assert "npm publish --provenance" in run
    assert "npm/package.json" in run and "VERSION" in run  # the version check
    checkout = npm["steps"][0]
    assert checkout["with"]["persist-credentials"] is False
    assert "prepare-release.outputs.tag" in checkout["with"]["ref"]


@needs_node
@pytest.mark.parametrize(
    "batch",
    [
        False,
        pytest.param(
            True, marks=pytest.mark.skipif(sys.platform != "win32", reason="Windows batch shim")
        ),
    ],
    ids=["python", "python.bat"],
)
def test_launcher_finds_a_pip_install_whose_script_is_not_on_path(tmp_path, monkeypatch, batch):
    """Only Python is on PATH, with the server importable; a `repo2graph/` in the
    current directory must not be run in its place."""
    import venv

    monkeypatch.delenv("PYTHONPATH", raising=False)
    env_dir = tmp_path / "env"
    venv.create(env_dir, with_pip=False)
    windows = sys.platform == "win32"
    site = (
        env_dir / "Lib" / "site-packages"
        if windows
        else next((env_dir / "lib").glob("python*")) / "site-packages"
    )
    for root, says in ((site, "INSTALLED"), (tmp_path, "PLANTED")):
        (root / "repo2graph" / "mcp").mkdir(parents=True)
        (root / "repo2graph" / "__init__.py").write_text("")
        (root / "repo2graph" / "mcp" / "__init__.py").write_text("")
        (root / "repo2graph" / "mcp" / "__main__.py").write_text(
            f"import sys; print({says!r}, sys.argv[1:])"
        )
    (site / "mcp.py").write_text("")

    python_dir = env_dir / ("Scripts" if windows else "bin")
    if batch:
        shim_dir = tmp_path / "pyenv shims"
        shim_dir.mkdir()
        (shim_dir / "python.bat").write_bytes(f'@"{python_dir / "python.exe"}" %*\r\n'.encode())
        python_dir = shim_dir

    proc = _run_launcher(tmp_path, python_dir, ["my repo"])

    assert proc.returncode == 0, proc.stderr.decode("utf8", "surrogateescape")
    assert proc.stdout.decode().strip() == "INSTALLED ['my repo']"


@needs_node
@pytest.mark.parametrize("readable", [True, False], ids=["npm-shim", "opaque-shim"])
def test_launcher_never_runs_itself(tmp_path, readable):
    """npx puts the launcher's own shim first on PATH, under the server's name.
    5.2.0 ran it, which ran it again, until the machine was out of processes."""
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    # An opaque shim (bun's .exe) does not name the launcher's file.
    target = LAUNCHER_PATH if readable else tmp_path / "opaque.js"
    if not readable:
        target.write_text(f"require({str(LAUNCHER_PATH.with_suffix(''))!r})", encoding="utf8")
    # Its second run stops, so a regression fails here instead of filling the machine.
    ran = tmp_path / "ran"
    if sys.platform == "win32":
        (shim_dir / "repo2graph-mcp.cmd").write_bytes(
            f'@if exist "{ran}" exit /b 99\r\n@echo.>"{ran}"\r\n@"{NODE}" "{target}" %*\r\n'.encode()
        )
    else:
        shim = shim_dir / "repo2graph-mcp"
        shim.write_text(
            f'#!/bin/sh\n[ -e "{ran}" ] && exit 99\n: >"{ran}"\nexec "{NODE}" "{target}" "$@"\n'
        )
        shim.chmod(0o755)

    proc = _run_launcher(tmp_path, shim_dir, ["."])

    assert proc.returncode == 1
    assert b"no working Python launcher found" in proc.stderr


@needs_node
def test_launcher_skips_a_runner_shim_for_the_server_behind_it(tmp_path):
    """bunx's Windows shim is an .exe that names nothing, so its directory has to tell."""
    # `~/.bin` is an ordinary directory, so only `node_modules/.bin` is skipped.
    on_path = [("SHIM", tmp_path / "node_modules" / ".bin"), ("SERVER", tmp_path / ".bin")]
    for says, directory in on_path:
        directory.mkdir(parents=True)
        if sys.platform == "win32":
            (directory / "repo2graph-mcp.cmd").write_bytes(f"@echo {says}\r\n".encode())
        else:
            (directory / "repo2graph-mcp").write_text(f"#!/bin/sh\necho {says}\n")
            (directory / "repo2graph-mcp").chmod(0o755)

    proc = _run_launcher(
        tmp_path, os.pathsep.join(str(directory) for _, directory in on_path), ["."]
    )

    assert proc.stdout.decode().strip() == "SERVER", proc.stderr


def test_the_container_image_is_published_from_the_release_tag_after_pypi():
    """Like npm: from the tag, after PyPI, and unable to hold up the GitHub Release."""
    import yaml

    workflows = REPO_ROOT / ".github" / "workflows"
    jobs = yaml.safe_load((workflows / "publish.yml").read_text(encoding="utf8"))["jobs"]
    docker = jobs["docker"]
    assert docker["uses"] == "./.github/workflows/docker.yml"
    assert set(docker["needs"]) == {"prepare-release", "pypi"}
    assert "docker" not in jobs["release"]["needs"]
    assert "prepare-release.outputs.tag" in docker["with"]["tag"]
    # A called workflow can only use permissions its caller grants.
    assert docker["permissions"]["packages"] == "write"


@needs_node
def test_launcher_passes_over_a_python_without_the_server(tmp_path):
    """Python being on PATH is not enough; pipx is next in line."""
    for name, status in (("python3", 1), ("pipx", 0)):
        if sys.platform == "win32":
            body = f"@echo {name} %*\r\n@exit /b {status}\r\n".encode()
            (tmp_path / f"{name}.cmd").write_bytes(body)
        else:
            (tmp_path / name).write_text(f'#!/bin/sh\necho {name} "$@"\nexit {status}\n')
            (tmp_path / name).chmod(0o755)

    proc = _run_launcher(tmp_path, tmp_path, ["."])

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(b"pipx run --spec"), proc.stdout
